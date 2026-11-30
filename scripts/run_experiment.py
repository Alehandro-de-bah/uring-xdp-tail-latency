#!/usr/bin/env python3
"""Run a repeatable HTTP open-loop experiment with wrk2."""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import re
import resource
import signal
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone

if __package__:
    from .experiment_telemetry import (
        ProcTelemetrySampler,
        WindowsHostTelemetrySampler,
        collect_environment,
    )
else:
    from experiment_telemetry import (
        ProcTelemetrySampler,
        WindowsHostTelemetrySampler,
        collect_environment,
    )


ROOT = Path(__file__).resolve().parents[1]
SPECTRUM = re.compile(r"^\s*([0-9.]+)\s+([0-9.]+)\s+(\d+)\s+[0-9.]+\s*$")
XDP_COUNTERS = re.compile(
    r"XDP counters: passed=(\d+) dropped=(\d+) aborted=(\d+)"
)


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
            latency_ms, _percentile, total_count = match.groups()
            count = int(total_count)
            delta = count - last_count
            if delta > 0:
                rows.append((round(float(latency_ms) * 1_000_000), delta))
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


def read_xdp_counters(server_log: Path) -> dict[str, int]:
    with server_log.open(encoding="utf-8", errors="replace") as log:
        for line in log:
            match = XDP_COUNTERS.search(line)
            if match:
                passed, dropped, aborted = (int(value) for value in match.groups())
                return {"passed": passed, "dropped": dropped, "aborted": aborted}
    raise ValueError(f"server log does not contain final XDP counters: {server_log}")


def parse_udp_protocol_counters(snmp_text: str) -> dict[str, int]:
    lines = [line.split() for line in snmp_text.splitlines()]
    for index, header in enumerate(lines[:-1]):
        values = lines[index + 1]
        if header[0:1] == ["Udp:"] and values[0:1] == ["Udp:"]:
            if len(header) != len(values):
                raise ValueError("/proc/net/snmp UDP header and values have different lengths")
            return {name: int(value) for name, value in zip(header[1:], values[1:])}
    raise ValueError("/proc/net/snmp does not contain UDP counters")


def read_server_udp_counters(server_netns: str) -> dict[str, int]:
    ip_executable = shutil.which("ip")
    if ip_executable is None:
        raise FileNotFoundError("reading server namespace counters requires iproute2")
    result = subprocess.run(
        [ip_executable, "netns", "exec", server_netns, "cat", "/proc/net/snmp"],
        check=True,
        capture_output=True,
        text=True,
    )
    return parse_udp_protocol_counters(result.stdout)


def stop_process(process: subprocess.Popen[str] | None, signum: int, timeout: int,
                 name: str) -> str | None:
    if process is None or process.poll() is not None:
        return None
    process.send_signal(signum)
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        return f"{name} did not stop gracefully and was killed"
    return None


def write_metadata(path: Path, metadata: dict[str, object]) -> None:
    temporary_path = path.with_name(path.name + ".tmp")
    with temporary_path.open("w", encoding="utf-8") as output:
        json.dump(metadata, output, indent=2, ensure_ascii=False)
        output.write("\n")
    temporary_path.replace(path)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "build/latency_lab")
    parser.add_argument("--wrk2", default="wrk2",
                        help="wrk2 executable name or path (default: wrk2)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument(
        "--server-netns",
        help="run latency_lab inside this Linux network namespace",
    )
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
    parser.add_argument(
        "--xdp-mode", choices=("generic", "native", "hardware"), default="generic"
    )
    parser.add_argument("--xdp-port", action="append", default=[])
    parser.add_argument("--xdp-ip", action="append", default=[])
    parser.add_argument("--response-body-size", type=int, default=64)
    parser.add_argument("--perf-stat", action="store_true",
                        help="collect perf stat counters for the server process")
    parser.add_argument("--bpftrace", type=Path, metavar="SCRIPT",
                        help="run a bpftrace script during the measurement interval")
    parser.add_argument(
        "--windows-host-telemetry",
        action="store_true",
        help="sample Windows host CPU, disk, and WSL VM counters via powershell.exe",
    )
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
    if sys.platform != "linux":
        raise RuntimeError("open-loop experiments and system telemetry require Linux")
    reject_windows_filesystem(ROOT)
    reject_windows_filesystem(args.output_dir)
    args.output_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    stem = f"{args.run_name}-{stamp}"
    raw_path = args.output_dir / f"{stem}.wrk2.txt"
    csv_path = args.output_dir / f"{stem}.csv"
    server_log = args.output_dir / f"{stem}.server.log"
    metadata_path = args.output_dir / f"{stem}.meta.json"
    perf_path = args.output_dir / f"{stem}.perf.stat.txt"
    perf_log = args.output_dir / f"{stem}.perf.log"
    bpftrace_log = args.output_dir / f"{stem}.bpftrace.txt"
    metadata: dict[str, object] = {
        "schema_version": 1,
        "run_id": stamp,
        "run_name": args.run_name,
        "status": "running",
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "environment": None,
        "configuration": {
            "load": {
                "target_rps": args.rps,
                "threads": args.threads,
                "connections": args.connections,
                "warmup_seconds": args.warmup_seconds,
                "duration_seconds": args.duration_seconds,
                "host": args.host,
                "bind_address": args.bind,
                "port": args.port,
                "noise_rate_bps": args.noise_bps,
                "noise_host": args.noise_host or args.host,
                "noise_port": args.noise_port,
            },
            "server": {
                "binary": str(args.binary.resolve()),
                "protocol": "http",
                "response_body_size": args.response_body_size,
                "network_namespace": args.server_netns,
            },
            "io_uring": {
                "queue_depth": args.queue_depth,
                "batch_size": args.batch_size,
                "sqpoll": args.sqpoll,
                "sq_thread_idle_ms": args.sq_thread_idle,
                "fixed_buffers": args.fixed_buffers,
                "fixed_files": args.fixed_files,
            },
            "xdp": {
                "enabled": bool(args.xdp_interface),
                "interface": args.xdp_interface,
                "network_namespace": args.server_netns if args.xdp_interface else None,
                "mode": args.xdp_mode if args.xdp_interface else None,
                "port_rules": args.xdp_port,
                "ip_rules": args.xdp_ip,
            },
        },
        "phases": {},
        "telemetry": {
            "process_system": None,
            "load_generator": None,
            "windows_host": None,
            "server_udp_counters": None,
            "xdp_counters": {
                "enabled": bool(args.xdp_interface),
                "scope": "server_lifetime_including_startup_and_warmup",
                "values": None,
            },
        },
        "profiles": {},
        "artifacts": {
            "latency_csv": str(csv_path),
            "wrk2_output": str(raw_path),
            "server_log": str(server_log),
            "metadata": str(metadata_path),
            "windows_host_telemetry": (
                str(args.output_dir / f"{stem}.windows-host.jsonl")
                if args.windows_host_telemetry else None
            ),
        },
    }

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
    if args.server_netns:
        ip_executable = shutil.which("ip")
        if ip_executable is None:
            raise FileNotFoundError("--server-netns requires the iproute2 'ip' command")
        server_cmd = [ip_executable, "netns", "exec", args.server_netns, *server_cmd]

    metadata["configuration"]["server"]["command"] = server_cmd
    metadata["profiles"] = {
        "perf_stat": {
            "enabled": args.perf_stat,
            "output": str(perf_path) if args.perf_stat else None,
            "log": str(perf_log) if args.perf_stat else None,
        },
        "bpftrace": {
            "enabled": args.bpftrace is not None,
            "script": str(args.bpftrace.resolve()) if args.bpftrace else None,
            "output": str(bpftrace_log) if args.bpftrace else None,
        },
    }

    server: subprocess.Popen[str] | None = None
    load_generator: subprocess.Popen[str] | None = None
    noise: subprocess.Popen[str] | None = None
    profile_processes: dict[str, subprocess.Popen[str]] = {}
    sampler: ProcTelemetrySampler | None = None
    load_sampler: ProcTelemetrySampler | None = None
    windows_sampler: WindowsHostTelemetrySampler | None = None
    failure: BaseException | None = None
    cleanup_errors: list[str] = []
    try:
        metadata["environment"] = collect_environment(
            args.host, args.xdp_interface if not args.server_netns else None
        )
        metadata["environment"]["network"]["server_network_namespace"] = args.server_netns
        if args.server_netns and args.noise_bps:
            metadata["telemetry"]["server_udp_counters"] = {
                "scope": "server network namespace /proc/net/snmp over the experiment",
                "network_namespace": args.server_netns,
                "before": read_server_udp_counters(args.server_netns),
            }
        if not args.binary.is_file():
            raise FileNotFoundError(f"latency_lab binary not found: {args.binary}")
        wrk2_path = shutil.which(args.wrk2)
        if wrk2_path is None:
            raise FileNotFoundError(
                f"wrk2 executable not found: {args.wrk2!r}; install wrk2 or pass --wrk2 /path/to/wrk2"
            )
        perf_executable = shutil.which("perf") if args.perf_stat else None
        if args.perf_stat and perf_executable is None:
            raise FileNotFoundError("--perf-stat was requested but perf was not found in PATH")
        bpftrace_executable = shutil.which("bpftrace") if args.bpftrace else None
        if args.bpftrace and bpftrace_executable is None:
            raise FileNotFoundError("--bpftrace was requested but bpftrace was not found in PATH")
        if args.bpftrace and not args.bpftrace.is_file():
            raise FileNotFoundError(f"bpftrace script not found: {args.bpftrace}")
        if args.xdp_interface and os.geteuid() != 0:
            raise PermissionError("XDP attach needs privileges; run the experiment with sudo")

        with server_log.open("w", encoding="utf-8") as log:
            server = subprocess.Popen(server_cmd, stdout=log, stderr=subprocess.STDOUT, text=True)
            wait_for_server(args.bind, args.port, server)
            metadata["phases"]["server_ready_at_utc"] = datetime.now(timezone.utc).isoformat()
            sampler = ProcTelemetrySampler(server.pid)
            sampler.start()
            if args.windows_host_telemetry:
                host_sampler = WindowsHostTelemetrySampler(
                    args.output_dir / f"{stem}.windows-host.jsonl",
                    args.output_dir / f"{stem}.windows-host.log",
                    args.warmup_seconds + args.duration_seconds + 5,
                )
                host_sampler.start()
                windows_sampler = host_sampler
            url = f"http://{args.host}:{args.port}/"
            common = [wrk2_path, "-t", str(args.threads), "-c", str(args.connections),
                      "-R", str(args.rps)]
            if args.warmup_seconds:
                metadata["phases"]["warmup_started_at_utc"] = datetime.now(timezone.utc).isoformat()
                subprocess.run([*common, "-d", f"{args.warmup_seconds}s", url], check=True,
                               stdout=subprocess.DEVNULL)
                metadata["phases"]["warmup_completed_at_utc"] = datetime.now(timezone.utc).isoformat()

            if args.perf_stat:
                with perf_log.open("w", encoding="utf-8") as log:
                    profile_processes["perf_stat"] = subprocess.Popen(
                        [
                            perf_executable,
                            "stat",
                            "-p",
                            str(server.pid),
                            "-o",
                            str(perf_path),
                            "-e",
                            "task-clock,context-switches,cpu-migrations,page-faults",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=log,
                        text=True,
                    )
            if args.bpftrace:
                with bpftrace_log.open("w", encoding="utf-8") as log:
                    profile_processes["bpftrace"] = subprocess.Popen(
                        [bpftrace_executable, str(args.bpftrace.resolve())],
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
            if profile_processes:
                time.sleep(0.2)
                for name, process in profile_processes.items():
                    if process.poll() is not None:
                        raise RuntimeError(
                            f"{name} exited before measurement started; see its profile log"
                        )

            if args.noise_bps:
                noise = subprocess.Popen([sys.executable, str(ROOT / "scripts/generate_background_noise.py"),
                                          "--host", args.noise_host or args.host,
                                          "--port", str(args.noise_port), "--rate-bps", str(args.noise_bps),
                                          "--duration", str(args.duration_seconds)])
                time.sleep(0.1)
                if noise.poll() is not None:
                    raise RuntimeError("background traffic generator failed to start")
            metadata["phases"]["measurement_started_at_utc"] = datetime.now(timezone.utc).isoformat()
            with raw_path.open("w", encoding="utf-8") as raw:
                child_usage_before = resource.getrusage(resource.RUSAGE_CHILDREN)
                measurement_started = time.monotonic()
                try:
                    load_generator = subprocess.Popen(
                        [*common, "-d", f"{args.duration_seconds}s", "--latency", url],
                        stdout=raw,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
                    load_sampler = ProcTelemetrySampler(load_generator.pid)
                    load_sampler.start()
                    load_generator_return_code = load_generator.wait()
                finally:
                    measurement_wall_seconds = time.monotonic() - measurement_started
                    child_usage_after = resource.getrusage(resource.RUSAGE_CHILDREN)
                    user_cpu_seconds = (
                        child_usage_after.ru_utime - child_usage_before.ru_utime
                    )
                    system_cpu_seconds = (
                        child_usage_after.ru_stime - child_usage_before.ru_stime
                    )
                    metadata["telemetry"]["load_generator"] = {
                        "process": "wrk2",
                        "scope": "measurement_only",
                        "wall_seconds": measurement_wall_seconds,
                        "user_cpu_seconds": user_cpu_seconds,
                        "system_cpu_seconds": system_cpu_seconds,
                        "cpu_percent_of_one_logical_cpu": (
                            (user_cpu_seconds + system_cpu_seconds)
                            / measurement_wall_seconds
                            * 100
                            if measurement_wall_seconds > 0
                            else 0.0
                        ),
                        "source": "resource.getrusage(RUSAGE_CHILDREN) delta",
                    }
                if load_sampler is not None:
                    metadata["telemetry"]["load_generator"]["per_second"] = (
                        load_sampler.stop()
                    )
                    load_sampler = None
                if load_generator_return_code != 0:
                    raise subprocess.CalledProcessError(
                        load_generator_return_code,
                        [*common, "-d", f"{args.duration_seconds}s", "--latency", url],
                    )
            metadata["phases"]["measurement_completed_at_utc"] = datetime.now(timezone.utc).isoformat()
            if sampler is not None:
                metadata["telemetry"]["process_system"] = sampler.stop()
                sampler = None
        run_id = stamp
        samples = convert_spectrum(raw_path, csv_path, run_id, args.response_body_size,
                                   args.rps, args.duration_seconds)
        metadata["result"] = {
            "csv_observations": samples,
            "latency_source": (
                "wrk2 detailed percentile spectrum; histogram bucket upper bounds "
                "converted from milliseconds to nanoseconds"
            ),
        }
        print(f"CSV: {csv_path} ({samples} weighted histogram observations)")
        print(f"wrk2 output: {raw_path}")
        print(f"Server log: {server_log}")
    except BaseException as error:
        failure = error
        metadata["error"] = {"type": type(error).__name__, "message": str(error)}
    finally:
        error = stop_process(noise, signal.SIGTERM, 5, "background traffic generator")
        if error:
            cleanup_errors.append(error)
        server_udp_counters = metadata["telemetry"]["server_udp_counters"]
        if isinstance(server_udp_counters, dict):
            try:
                after = read_server_udp_counters(args.server_netns)
                before = server_udp_counters["before"]
                server_udp_counters["after"] = after
                server_udp_counters["delta"] = {
                    key: after[key] - before[key]
                    for key in before
                    if key in after
                }
            except (OSError, ValueError, subprocess.CalledProcessError) as error:
                server_udp_counters["error"] = str(error)
                cleanup_errors.append(f"failed to read server UDP counters: {error}")
        for name, process in profile_processes.items():
            profile_error = stop_process(process, signal.SIGINT, 10, name)
            if profile_error:
                cleanup_errors.append(profile_error)
            return_code = process.poll()
            metadata["profiles"][name]["exit_code"] = return_code
            metadata["profiles"][name]["stopped_by_runner"] = True
            if return_code not in (0, -signal.SIGINT, 128 + signal.SIGINT):
                cleanup_errors.append(f"{name} exited with status {return_code}")
        if load_generator is not None:
            load_error = stop_process(load_generator, signal.SIGTERM, 5, "wrk2")
            if load_error:
                cleanup_errors.append(load_error)
        if load_sampler is not None:
            try:
                metadata["telemetry"]["load_generator"]["per_second"] = load_sampler.stop()
            except RuntimeError as error:
                cleanup_errors.append(str(error))
        if sampler is not None:
            try:
                metadata["telemetry"]["process_system"] = sampler.stop()
            except RuntimeError as error:
                cleanup_errors.append(str(error))
        if windows_sampler is not None:
            try:
                metadata["telemetry"]["windows_host"] = windows_sampler.stop()
            except (OSError, RuntimeError, ValueError) as error:
                metadata["telemetry"]["windows_host"] = {"error": str(error)}
                cleanup_errors.append(str(error))
        server_error = stop_process(server, signal.SIGTERM, 10, "latency_lab server")
        if server_error:
            cleanup_errors.append(server_error)
        if args.xdp_interface:
            try:
                metadata["telemetry"]["xdp_counters"]["values"] = read_xdp_counters(server_log)
            except (OSError, ValueError) as error:
                metadata["telemetry"]["xdp_counters"]["error"] = str(error)
                cleanup_errors.append(str(error))
        metadata["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        if cleanup_errors:
            metadata["cleanup_errors"] = cleanup_errors
        metadata["status"] = "completed" if failure is None and not cleanup_errors else "failed"
        metadata["artifacts"]["present"] = {
            "latency_csv": csv_path.is_file(),
            "wrk2_output": raw_path.is_file(),
            "server_log": server_log.is_file(),
            "perf_stat": perf_path.is_file() if args.perf_stat else False,
            "bpftrace": bpftrace_log.is_file() if args.bpftrace else False,
            "windows_host_telemetry": (
                (args.output_dir / f"{stem}.windows-host.jsonl").is_file()
                if args.windows_host_telemetry else False
            ),
        }
        write_metadata(metadata_path, metadata)

    if failure is not None:
        raise failure
    if cleanup_errors:
        raise RuntimeError(f"telemetry cleanup failed; details saved in {metadata_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, TimeoutError, subprocess.CalledProcessError,
            PermissionError) as error:
        print(f"experiment failed: {error}", file=sys.stderr)
        raise SystemExit(1)
