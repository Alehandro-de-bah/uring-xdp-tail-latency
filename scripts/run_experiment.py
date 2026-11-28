#!/usr/bin/env python3
"""Run a repeatable HTTP open-loop experiment with wrk2."""

from __future__ import annotations

import argparse
import csv
import os
from pathlib import Path
import re
import signal
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone


ROOT = Path(__file__).resolve().parents[1]
SPECTRUM = re.compile(r"^\s*([0-9.]+)\s+([0-9.]+)\s+(\d+)\s+[0-9.]+\s*$")


def reject_windows_filesystem(path: Path) -> None:
    resolved = path.resolve()
    if resolved == Path("/mnt/c") or Path("/mnt/c") in resolved.parents:
        raise ValueError("experiment directory is on /mnt/c; use the Linux filesystem")
    best_mount = "/"
    best_type = ""
    try:
        with open("/proc/mounts", encoding="utf-8") as mounts:
            for line in mounts:
                fields = line.split()
                mountpoint = fields[1].replace("\\040", " ")
                if str(resolved) == mountpoint or str(resolved).startswith(mountpoint.rstrip("/") + "/"):
                    if len(mountpoint) > len(best_mount):
                        best_mount, best_type = mountpoint, fields[2]
    except OSError:
        return
    if best_type.lower() in {"9p", "drvfs", "cifs", "ntfs", "ntfs3", "fuseblk"}:
        raise ValueError(f"experiment directory uses Windows/shared filesystem {best_type} ({best_mount})")


def wait_for_server(host: str, port: int, process: subprocess.Popen[str]) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("latency_lab server exited before becoming ready")
        try:
            with socket.create_connection((host, port), timeout=0.25):
                return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError(f"server did not listen on {host}:{port} within 20 seconds")


def convert_spectrum(raw_path: Path, csv_path: Path, run_id: str, payload_bytes: int,
                     target_rps: int, duration: int) -> int:
    rows: list[tuple[int, int]] = []
    in_spectrum = False
    last_count = 0
    with raw_path.open(encoding="utf-8", errors="replace") as raw:
        for line in raw:
            if "Detailed Percentile spectrum:" in line:
                in_spectrum = True
                continue
            if not in_spectrum:
                continue
            match = SPECTRUM.match(line)
            if not match:
                continue
            latency_us, _percentile, total_count = match.groups()
            count = int(total_count)
            delta = count - last_count
            if delta > 0:
                rows.append((round(float(latency_us) * 1000), delta))
                last_count = count
    if not rows:
        raise ValueError(f"could not parse wrk2 detailed percentile spectrum from {raw_path}")

    # wrk2 prints cumulative percentile buckets, not per-request samples. Expand each
    # bucket by its count so the existing notebook's row-based percentile calculation
    # has the same approximate distribution and schema.
    sequence = 0
    with csv_path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(["run_id", "sequence", "elapsed_ns", "latency_ns", "payload_bytes"])
        for latency_ns, count in rows:
            for _ in range(count):
                sequence += 1
                elapsed_ns = min(duration * 1_000_000_000,
                                 round(sequence * 1_000_000_000 / max(target_rps, 1)))
                writer.writerow([run_id, sequence, elapsed_ns, latency_ns, payload_bytes])
    return sequence


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "build/latency_lab")
    parser.add_argument("--wrk2", default="wrk2",
                        help="wrk2 executable name or path (default: wrk2)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--rps", type=int, required=True)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--connections", type=int, default=50)
    parser.add_argument("--warmup-seconds", type=int, default=10)
    parser.add_argument("--duration-seconds", type=int, default=30)
    parser.add_argument("--noise-bps", type=int, default=0,
                        help="background UDP traffic rate in bits/sec; 0 disables it")
    parser.add_argument("--noise-host", help="UDP destination; defaults to --host")
    parser.add_argument("--noise-port", type=int, default=9001)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "results")
    parser.add_argument("--run-name", default="wrk2")
    parser.add_argument("--queue-depth", type=int, default=256)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--sqpoll", action="store_true")
    parser.add_argument("--sq-thread-idle", type=int, default=0)
    parser.add_argument("--fixed-buffers", action="store_true")
    parser.add_argument("--fixed-files", action="store_true")
    parser.add_argument("--xdp-interface")
    parser.add_argument("--xdp-mode", choices=("generic", "native"), default="generic")
    parser.add_argument("--xdp-port", action="append", default=[])
    parser.add_argument("--xdp-ip", action="append", default=[])
    parser.add_argument("--response-body-size", type=int, default=64)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if min(args.rps, args.threads, args.connections, args.duration_seconds) <= 0:
        raise ValueError("RPS, threads, connections and duration must be positive")
    if not (1 <= args.port <= 65535 and 1 <= args.noise_port <= 65535):
        raise ValueError("server and noise ports must be between 1 and 65535")
    if args.warmup_seconds < 0 or args.noise_bps < 0:
        raise ValueError("warmup and noise rate cannot be negative")
    if args.sq_thread_idle and not args.sqpoll:
        raise ValueError("--sq-thread-idle requires --sqpoll")
    if (args.xdp_port or args.xdp_ip) and not args.xdp_interface:
        raise ValueError("--xdp-port and --xdp-ip require --xdp-interface")
    reject_windows_filesystem(ROOT)
    reject_windows_filesystem(args.output_dir)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    if not args.binary.is_file():
        raise FileNotFoundError(f"latency_lab binary not found: {args.binary}")
    wrk2_path = shutil.which(args.wrk2)
    if wrk2_path is None:
        raise FileNotFoundError(
            f"wrk2 executable not found: {args.wrk2!r}; install wrk2 or pass --wrk2 /path/to/wrk2"
        )
    if args.xdp_interface and os.geteuid() != 0:
        raise PermissionError("XDP attach needs privileges; run the experiment with sudo")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stem = f"{args.run_name}-{stamp}"
    raw_path = args.output_dir / f"{stem}.wrk2.txt"
    csv_path = args.output_dir / f"{stem}.csv"
    server_log = args.output_dir / f"{stem}.server.log"
    server_cmd = [str(args.binary), "serve", "--bind", args.bind, "--port", str(args.port),
                  "--protocol", "http", "--response-body-size", str(args.response_body_size),
                  "--queue-depth", str(args.queue_depth), "--batch-size", str(args.batch_size)]
    if args.sqpoll:
        server_cmd.append("--sqpoll")
    if args.sq_thread_idle:
        server_cmd += ["--sq-thread-idle", str(args.sq_thread_idle)]
    if args.fixed_buffers:
        server_cmd.append("--fixed-buffers")
    if args.fixed_files:
        server_cmd.append("--fixed-files")
    if args.xdp_interface:
        server_cmd += ["--xdp", "--xdp-interface", args.xdp_interface, "--xdp-mode", args.xdp_mode]
        for rule in args.xdp_port:
            server_cmd += ["--xdp-port", rule]
        for rule in args.xdp_ip:
            server_cmd += ["--xdp-ip", rule]

    server = noise = None
    try:
        with server_log.open("w", encoding="utf-8") as log:
            server = subprocess.Popen(server_cmd, stdout=log, stderr=subprocess.STDOUT, text=True)
            wait_for_server(args.bind, args.port, server)
            url = f"http://{args.host}:{args.port}/"
            common = [wrk2_path, "-t", str(args.threads), "-c", str(args.connections),
                      "-R", str(args.rps)]
            if args.warmup_seconds:
                subprocess.run([*common, "-d", f"{args.warmup_seconds}s", url], check=True,
                               stdout=subprocess.DEVNULL)
            if args.noise_bps:
                noise = subprocess.Popen([sys.executable, str(ROOT / "scripts/generate_background_noise.py"),
                                          "--host", args.noise_host or args.host,
                                          "--port", str(args.noise_port), "--rate-bps", str(args.noise_bps),
                                          "--duration", str(args.duration_seconds)])
                time.sleep(0.1)
                if noise.poll() is not None:
                    raise RuntimeError("background traffic generator failed to start")
            with raw_path.open("w", encoding="utf-8") as raw:
                subprocess.run([*common, "-d", f"{args.duration_seconds}s", "--latency", url], check=True,
                               stdout=raw, stderr=subprocess.STDOUT)
        run_id = stamp
        samples = convert_spectrum(raw_path, csv_path, run_id, args.response_body_size,
                                   args.rps, args.duration_seconds)
        print(f"CSV: {csv_path} ({samples} weighted histogram observations)")
        print(f"wrk2 output: {raw_path}")
        print(f"Server log: {server_log}")
    finally:
        if noise is not None and noise.poll() is None:
            noise.send_signal(signal.SIGTERM)
            noise.wait(timeout=5)
        if server is not None and server.poll() is None:
            server.send_signal(signal.SIGTERM)
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, TimeoutError, subprocess.CalledProcessError) as error:
        print(f"experiment failed: {error}", file=sys.stderr)
        raise SystemExit(1)
