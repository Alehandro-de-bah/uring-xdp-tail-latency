#!/usr/bin/env python3
"""Execute the randomized experiment matrix from a JSON plan."""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
import re
import subprocess
import sys
import time
from datetime import datetime, timezone


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts" / "run_experiment.py"
REQUESTS_PER_SECOND = re.compile(r"^\s*Requests/sec:\s*([0-9]+(?:\.[0-9]+)?)\s*$", re.MULTILINE)
SOCKET_ERRORS = re.compile(
    r"Socket errors:\s*connect\s+(\d+),\s*read\s+(\d+),\s*write\s+(\d+),\s*timeout\s+(\d+)"
)
HTTP_ERRORS = re.compile(r"Non-2xx or 3xx responses:\s*(\d+)")


def load_plan(path: Path) -> dict[str, object]:
    with path.open(encoding="utf-8") as source:
        plan = json.load(source)
    required = {
        "seed",
        "replicates",
        "max_attempts",
        "minimum_observations",
        "minimum_throughput_fraction",
        "common",
        "scenarios",
        "loads",
    }
    missing = required - plan.keys()
    if missing:
        raise ValueError(f"matrix is missing fields: {', '.join(sorted(missing))}")
    for field in ("replicates", "max_attempts", "minimum_observations"):
        if not isinstance(plan[field], int) or plan[field] <= 0:
            raise ValueError(f"{field} must be a positive integer")
    throughput_fraction = plan["minimum_throughput_fraction"]
    if (
        isinstance(throughput_fraction, bool)
        or not isinstance(throughput_fraction, (int, float))
        or not 0 < throughput_fraction <= 1
    ):
        raise ValueError("minimum_throughput_fraction must be a number in (0, 1]")
    if not isinstance(plan["scenarios"], dict) or not isinstance(plan["loads"], dict):
        raise ValueError("scenarios and loads must be objects")
    for load_name, load in plan["loads"].items():
        if not isinstance(load, dict):
            raise ValueError(f"load {load_name!r} must be an object")
        if not isinstance(load.get("rps"), int) or not isinstance(load.get("duration_seconds"), int):
            raise ValueError(f"load {load_name!r} must define integer rps and duration_seconds")
        if load["rps"] <= 0 or load["duration_seconds"] <= 0:
            raise ValueError(f"load {load_name!r} must use positive rps and duration_seconds")
        selected_scenarios = load.get("scenarios", list(plan["scenarios"]))
        if (
            not isinstance(selected_scenarios, list)
            or not selected_scenarios
            or any(not isinstance(name, str) for name in selected_scenarios)
            or len(set(selected_scenarios)) != len(selected_scenarios)
            or any(name not in plan["scenarios"] for name in selected_scenarios)
        ):
            raise ValueError(
                f"load {load_name!r} scenarios must be unique names from the scenario matrix"
            )
        observations = load["rps"] * load["duration_seconds"]
        if observations < plan["minimum_observations"]:
            raise ValueError(
                f"load {load_name!r} has only {observations} planned observations; "
                f"need {plan['minimum_observations']}"
            )
    return plan


def expand_plan(plan: dict[str, object]) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for scenario_name in plan["scenarios"]:
        for load_name in plan["loads"]:
            load = plan["loads"][load_name]
            if scenario_name not in load.get("scenarios", plan["scenarios"]):
                continue
            for replicate in range(1, plan["replicates"] + 1):
                entries.append(
                    {
                        "scenario": scenario_name,
                        "load": load_name,
                        "replicate": replicate,
                        "attempts": [],
                    }
                )
    random.Random(plan["seed"]).shuffle(entries)
    for index, entry in enumerate(entries, start=1):
        entry["sequence"] = index
    return entries


def _add_option(command: list[str], option: str, value: object) -> None:
    if isinstance(value, bool):
        if value:
            command.append(option)
    else:
        command.extend((option, str(value)))


def build_command(plan: dict[str, object], entry: dict[str, object], args: argparse.Namespace,
                  output_dir: Path) -> list[str]:
    common = plan["common"]
    scenario = plan["scenarios"][entry["scenario"]]
    load = plan["loads"][entry["load"]]
    run_name = (
        f"{entry['sequence']:03d}-{entry['scenario']}-{entry['load']}"
        f"-r{entry['replicate']}-a{entry['attempt']}"
    )
    command = [sys.executable, str(RUNNER), "--output-dir", str(output_dir),
               "--run-name", run_name]
    for option, key in (("--binary", "binary"), ("--wrk2", "wrk2"), ("--host", "host"),
                        ("--bind", "bind"), ("--port", "port")):
        value = getattr(args, key.replace("-", "_"), None)
        if value is not None:
            command.extend((option, str(value)))
    if args.server_netns:
        command.extend(("--server-netns", args.server_netns))
    if args.windows_host_telemetry:
        command.append("--windows-host-telemetry")
    for option, key in (("--rps", "rps"), ("--threads", "threads"),
                        ("--connections", "connections"), ("--warmup-seconds", "warmup_seconds"),
                        ("--duration-seconds", "duration_seconds"), ("--noise-bps", "noise_bps")):
        value = load[key] if key in load else common.get(key)
        command.extend((option, str(value)))
    noise_host = load.get("noise_host") or args.noise_host
    if load["noise_bps"] and not noise_host:
        raise ValueError("--noise-host is required for load profiles with background traffic")
    if load["noise_bps"] and noise_host:
        command.extend(("--noise-host", str(noise_host)))
    _add_option(command, "--response-body-size", common["response_body_size"])
    _add_option(command, "--queue-depth", scenario["queue_depth"])
    _add_option(command, "--batch-size", scenario["batch_size"])
    _add_option(command, "--fixed-buffers", scenario["fixed_buffers"])
    _add_option(command, "--fixed-files", scenario["fixed_files"])
    if scenario["xdp"]:
        if not args.xdp_interface:
            raise ValueError("--xdp-interface is required for XDP scenarios")
        command.extend(("--xdp-interface", args.xdp_interface, "--xdp-mode", common["xdp_mode"]))
        for rule in common.get("xdp_port", []):
            command.extend(("--xdp-port", rule))
        for rule in common.get("xdp_ip", []):
            command.extend(("--xdp-ip", rule))
    return command


def validate_run(output_dir: Path, run_name: str, minimum_observations: int,
                 target_rps: int, minimum_throughput_fraction: float,
                 expected_io_uring: dict[str, object],
                 expected_xdp: dict[str, object]) -> str | None:
    metadata_paths = sorted(output_dir.glob(f"{run_name}-*.meta.json"))
    if not metadata_paths:
        return "runner did not create a metadata file"
    metadata_path = metadata_paths[-1]
    with metadata_path.open(encoding="utf-8") as source:
        metadata = json.load(source)
    if metadata.get("status") != "completed":
        return f"metadata status is {metadata.get('status')!r}"
    if metadata.get("cleanup_errors"):
        return "runner reported cleanup errors"

    configuration = metadata.get("configuration")
    if not isinstance(configuration, dict):
        return "experiment configuration is missing from metadata"
    io_uring = configuration.get("io_uring")
    if not isinstance(io_uring, dict) or any(
        io_uring.get(key) != value for key, value in expected_io_uring.items()
    ):
        return "io_uring configuration does not match the matrix"
    xdp = configuration.get("xdp")
    if not isinstance(xdp, dict) or any(
        xdp.get(key) != value for key, value in expected_xdp.items()
    ):
        return "XDP configuration does not match the matrix"

    result = metadata.get("result")
    observations = result.get("csv_observations") if isinstance(result, dict) else None
    if not isinstance(observations, int) or observations < minimum_observations:
        return (
            f"only {observations!r} observations; "
            f"need at least {minimum_observations}"
        )
    artifacts = metadata.get("artifacts", {}).get("present", {})
    required_artifacts = ("latency_csv", "wrk2_output", "server_log")
    missing = [name for name in required_artifacts if not artifacts.get(name)]
    if missing:
        return f"missing required artifacts: {', '.join(missing)}"

    environment = metadata.get("environment")
    network = environment.get("network") if isinstance(environment, dict) else None
    telemetry = metadata.get("telemetry")
    process_system = telemetry.get("process_system") if isinstance(telemetry, dict) else None
    if not isinstance(environment, dict) or not environment.get("execution_environment"):
        return "environment metadata is missing"
    if not isinstance(network, dict) or not network.get("selected_interface"):
        return "network interface metadata is missing"
    if not isinstance(process_system, dict) or not isinstance(
        process_system.get("sample_count"), int
    ) or process_system["sample_count"] <= 0:
        return "process/system telemetry is missing"
    for metric_name in ("process_cpu_percent", "system_cpu_percent"):
        metric = process_system.get(metric_name)
        if not isinstance(metric, dict) or not isinstance(metric.get("mean"), (int, float)):
            return f"{metric_name} telemetry is missing"

    wrk2_path_value = metadata.get("artifacts", {}).get("wrk2_output")
    if not isinstance(wrk2_path_value, str):
        return "wrk2 output path is missing from metadata"
    wrk2_path = Path(wrk2_path_value)
    if not wrk2_path.is_absolute():
        wrk2_path = ROOT / wrk2_path
    if not wrk2_path.is_file():
        return "wrk2 output file is missing"
    wrk2_output = wrk2_path.read_text(encoding="utf-8", errors="replace")
    rate_match = REQUESTS_PER_SECOND.search(wrk2_output)
    if rate_match is None:
        return "wrk2 output does not report Requests/sec"
    achieved_rps = float(rate_match.group(1))
    minimum_rps = target_rps * minimum_throughput_fraction
    if achieved_rps < minimum_rps:
        return (
            f"throughput {achieved_rps:.2f} RPS is below "
            f"{minimum_throughput_fraction:.0%} of target {target_rps} RPS"
        )

    socket_errors_match = SOCKET_ERRORS.search(wrk2_output)
    if "Socket errors:" in wrk2_output and socket_errors_match is None:
        return "could not parse wrk2 socket error summary"
    if socket_errors_match and any(int(value) for value in socket_errors_match.groups()):
        return "wrk2 reported socket errors"
    http_errors_match = HTTP_ERRORS.search(wrk2_output)
    if "Non-2xx or 3xx responses:" in wrk2_output and http_errors_match is None:
        return "could not parse wrk2 HTTP error summary"
    if http_errors_match and int(http_errors_match.group(1)) > 0:
        return "wrk2 reported non-2xx/3xx HTTP responses"

    if expected_xdp["enabled"]:
        counters = metadata.get("telemetry", {}).get("xdp_counters", {}).get("values")
        if not isinstance(counters, dict):
            return "XDP counters are missing from metadata"
        if any(not isinstance(counters.get(key), int) for key in ("passed", "dropped", "aborted")):
            return "XDP counters are incomplete in metadata"
        if counters["passed"] <= 0:
            return "XDP did not record any passed packets"
        drop_rules = expected_xdp.get("port_rules", []) + expected_xdp.get("ip_rules", [])
        expects_drops = any(rule.rsplit(":", 1)[-1] == "drop" for rule in drop_rules)
        if counters["aborted"]:
            return "XDP recorded aborted packets"
        if expects_drops and counters["dropped"] <= 0:
            return "configured XDP DROP rules did not drop any packets"
        if not expects_drops and counters["dropped"]:
            return "XDP recorded unexpected dropped packets"
        load_config = configuration.get("load")
        server_config = configuration.get("server")
        if (
            expects_drops
            and isinstance(load_config, dict)
            and load_config.get("noise_rate_bps", 0) > 0
            and isinstance(server_config, dict)
            and server_config.get("network_namespace")
        ):
            udp_stats = metadata.get("telemetry", {}).get("server_udp_counters")
            udp_delta = udp_stats.get("delta") if isinstance(udp_stats, dict) else None
            if not isinstance(udp_delta, dict):
                return "server namespace UDP counters are missing for the XDP noise-drop run"
            if udp_delta.get("NoPorts") != 0:
                return "dropped UDP noise reached the server network stack"
    else:
        load_config = configuration.get("load")
        server_config = configuration.get("server")
        if (
            isinstance(load_config, dict)
            and load_config.get("noise_rate_bps", 0) > 0
            and isinstance(server_config, dict)
            and server_config.get("network_namespace")
        ):
            udp_stats = metadata.get("telemetry", {}).get("server_udp_counters")
            udp_delta = udp_stats.get("delta") if isinstance(udp_stats, dict) else None
            if not isinstance(udp_delta, dict):
                return "server namespace UDP counters are missing for the baseline noise run"
            if udp_delta.get("NoPorts", 0) <= 0:
                return "baseline UDP noise did not reach the server network stack"
    return None


def write_manifest(path: Path, manifest: dict[str, object]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", type=Path, default=ROOT / "experiments/issue-9-matrix.json")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "results/issue-9")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--wrk2")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--server-netns")
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--xdp-interface")
    parser.add_argument("--noise-host")
    parser.add_argument("--windows-host-telemetry", action="store_true")
    parser.add_argument("--cooldown-seconds", type=int)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--continue-on-error", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    plan = load_plan(args.matrix)
    common = plan["common"]
    if args.cooldown_seconds is not None and args.cooldown_seconds < 0:
        raise ValueError("--cooldown-seconds cannot be negative")
    entries = expand_plan(plan)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = args.output_dir / "series-manifest.json"
    manifest: dict[str, object] = {
        "schema_version": 1,
        "issue": plan.get("issue"),
        "matrix": str(args.matrix.resolve()),
        "seed": plan["seed"],
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "dry-run" if args.dry_run else "running",
        "entries": entries,
    }
    write_manifest(manifest_path, manifest)
    cooldown = plan.get("cooldown_seconds", 0) if args.cooldown_seconds is None else args.cooldown_seconds
    if not args.dry_run and cooldown:
        time.sleep(cooldown)
    for entry in entries:
        if args.dry_run:
            entry["command"] = build_command(plan, {**entry, "attempt": 1}, args, args.output_dir)
            entry["status"] = "planned"
            write_manifest(manifest_path, manifest)
            continue

        scenario = plan["scenarios"][entry["scenario"]]
        load = plan["loads"][entry["load"]]
        for attempt in range(1, plan["max_attempts"] + 1):
            attempt_entry = {**entry, "attempt": attempt}
            command = build_command(plan, attempt_entry, args, args.output_dir)
            run_name = command[command.index("--run-name") + 1]
            print(" ".join(command))
            result = subprocess.run(command, cwd=ROOT, check=False)
            validation_error = (
                "runner exited with status " + str(result.returncode)
                if result.returncode != 0
                else validate_run(
                    args.output_dir,
                    run_name,
                    plan["minimum_observations"],
                    load["rps"],
                    plan["minimum_throughput_fraction"],
                    {
                        key: scenario[key]
                        for key in ("queue_depth", "batch_size", "fixed_buffers", "fixed_files")
                    },
                    {
                        "enabled": scenario["xdp"],
                        "interface": args.xdp_interface if scenario["xdp"] else None,
                        "mode": common["xdp_mode"] if scenario["xdp"] else None,
                        "port_rules": common.get("xdp_port", []) if scenario["xdp"] else [],
                        "ip_rules": common.get("xdp_ip", []) if scenario["xdp"] else [],
                    },
                )
            )
            attempt_result = {
                "attempt": attempt,
                "run_name": run_name,
                "command": command,
                "returncode": result.returncode,
                "status": "completed" if validation_error is None else "invalid",
                "validation_error": validation_error,
            }
            entry["attempts"].append(attempt_result)
            entry["status"] = "completed" if validation_error is None else "retrying"
            write_manifest(manifest_path, manifest)
            wait_seconds = (
                plan.get("peak_cooldown_seconds", cooldown)
                if load["noise_bps"] > 0
                else cooldown
            )
            if wait_seconds:
                time.sleep(wait_seconds)
            if validation_error is None:
                break

        if entry["status"] != "completed":
            entry["status"] = "failed"
            write_manifest(manifest_path, manifest)
            if not args.continue_on_error:
                manifest["status"] = "failed"
                manifest["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
                write_manifest(manifest_path, manifest)
                return 1

    failed_entries = [entry for entry in entries if entry.get("status") == "failed"]
    manifest["status"] = (
        "planned" if args.dry_run else "failed" if failed_entries else "completed"
    )
    manifest["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    write_manifest(manifest_path, manifest)
    return 1 if failed_entries else 0


if __name__ == "__main__":
    raise SystemExit(main())
