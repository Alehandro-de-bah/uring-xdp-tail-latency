#!/usr/bin/env python3
"""Analyze the issue 9 factorial series and rank measured configurations."""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import re
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MATRIX = ROOT / "experiments" / "issue-9-matrix.json"
REQUESTS_PER_SECOND = re.compile(
    r"^\s*Requests/sec:\s*([0-9]+(?:\.[0-9]+)?)\s*$", re.MULTILINE
)
REQUIRED_CSV_COLUMNS = {"run_id", "sequence", "elapsed_ns", "latency_ns", "payload_bytes"}
IO_URING_FACTORS = (
    "queue_depth",
    "batch_size",
    "sqpoll",
    "sq_thread_idle_ms",
    "fixed_buffers",
    "fixed_files",
)


def _nearest_rank(histogram: Counter[int], quantile: float) -> int:
    count = sum(histogram.values())
    if count == 0:
        raise ValueError("cannot calculate a percentile from an empty histogram")
    rank = max(math.ceil(quantile * count), 1)
    cumulative = 0
    for value, frequency in sorted(histogram.items()):
        cumulative += frequency
        if cumulative >= rank:
            return value
    raise ValueError("histogram counts are inconsistent")


def _replicate_summary(run: dict[str, Any], profile: str) -> dict[str, Any]:
    return {
        "profile": profile,
        "scenario": run["scenario"],
        "run_name": run["run_name"],
        "observations": run["observations"],
        "p95_ms": run["p95_ns"] / 1_000_000,
        "p99_ms": run["p99_ns"] / 1_000_000,
        "p99_9_ms": run["p99_9_ns"] / 1_000_000,
        "throughput_rps": run["throughput_rps"],
        "process_cpu_percent": run["process_cpu_percent"],
    }


def _read_latency_histogram(path: Path) -> Counter[int]:
    histogram: Counter[int] = Counter()
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        missing = REQUIRED_CSV_COLUMNS - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path}: missing CSV columns: {', '.join(sorted(missing))}")
        for line_number, row in enumerate(reader, start=2):
            try:
                latency_ns = int(row["latency_ns"])
            except (TypeError, ValueError) as error:
                raise ValueError(f"{path}:{line_number}: invalid latency_ns") from error
            if latency_ns <= 0:
                raise ValueError(f"{path}:{line_number}: latency_ns must be positive")
            histogram[latency_ns] += 1
    return histogram


def _load_plan(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as source:
        plan = json.load(source)
    if not isinstance(plan, dict):
        raise ValueError("experiment matrix must be a JSON object")
    for field in ("replicates", "minimum_observations", "minimum_throughput_fraction",
                  "scenarios", "loads"):
        if field not in plan:
            raise ValueError(f"experiment matrix is missing {field!r}")
    if (
        isinstance(plan["replicates"], bool)
        or not isinstance(plan["replicates"], int)
        or plan["replicates"] < 2
    ):
        raise ValueError("matrix replicates must be an integer of at least two")
    if (
        isinstance(plan["minimum_observations"], bool)
        or not isinstance(plan["minimum_observations"], int)
        or plan["minimum_observations"] <= 0
    ):
        raise ValueError("matrix minimum_observations must be a positive integer")
    fraction = plan["minimum_throughput_fraction"]
    if (
        isinstance(fraction, bool)
        or not isinstance(fraction, (int, float))
        or not 0 < fraction <= 1
    ):
        raise ValueError("matrix minimum_throughput_fraction must be in (0, 1]")
    if not isinstance(plan["scenarios"], dict) or not isinstance(plan["loads"], dict):
        raise ValueError("matrix scenarios and loads must be JSON objects")
    if "baseline" not in plan["scenarios"]:
        raise ValueError("experiment matrix must define a baseline scenario")
    for name, scenario in plan["scenarios"].items():
        if not isinstance(scenario, dict) or any(
            key not in scenario
            for key in ("queue_depth", "batch_size", "fixed_buffers", "fixed_files", "xdp")
        ):
            raise ValueError(f"scenario {name!r} is missing required settings")
    for name, load in plan["loads"].items():
        if (
            not isinstance(load, dict)
            or not isinstance(load.get("rps"), int)
            or isinstance(load.get("rps"), bool)
            or load["rps"] <= 0
            or not isinstance(load.get("noise_bps"), int)
            or isinstance(load.get("noise_bps"), bool)
            or load["noise_bps"] < 0
        ):
            raise ValueError(f"load profile {name!r} must define valid rps and noise_bps")
    return plan


def _selected_runs(results_dir: Path, profile: str) -> tuple[list[dict[str, Any]], int]:
    manifest_path = results_dir / "series-manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"series manifest not found: {manifest_path}")
    with manifest_path.open(encoding="utf-8") as source:
        manifest = json.load(source)
    if not isinstance(manifest, dict):
        raise ValueError(f"{manifest_path}: manifest must be a JSON object")
    if manifest.get("status") != "completed":
        raise ValueError(f"experiment series is not completed: {manifest.get('status')!r}")
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        raise ValueError(f"{manifest_path}: entries must be a JSON array")

    selected: list[dict[str, Any]] = []
    excluded = 0
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"{manifest_path}: manifest entry must be an object")
        if entry.get("load") != profile:
            continue
        attempts = entry.get("attempts", [])
        if not isinstance(attempts, list):
            raise ValueError(f"{manifest_path}: run attempts must be a JSON array")
        excluded += sum(
            1 for attempt in attempts
            if not isinstance(attempt, dict) or attempt.get("status") != "completed"
        )
        successful_attempts = [
            attempt for attempt in entry.get("attempts", [])
            if isinstance(attempt, dict)
            and attempt.get("status") == "completed"
            and attempt.get("run_name")
        ]
        if entry.get("status") == "completed" and successful_attempts:
            selected.append({**entry, **successful_attempts[-1]})
        else:
            excluded += 1
    if not selected:
        raise ValueError(f"series manifest contains no completed runs for profile {profile!r}")
    return selected, excluded


def _load_run(
    results_dir: Path,
    selected: dict[str, Any],
    plan: dict[str, Any],
    profile: str,
) -> dict[str, Any]:
    run_name = selected["run_name"]
    metadata_paths = sorted(results_dir.glob(f"{run_name}-*.meta.json"))
    if len(metadata_paths) != 1:
        raise ValueError(
            f"{run_name}: expected one metadata file, found {len(metadata_paths)}"
        )
    metadata_path = metadata_paths[0]
    with metadata_path.open(encoding="utf-8") as source:
        metadata = json.load(source)
    if metadata.get("status") != "completed":
        raise ValueError(f"{metadata_path}: manifest-selected run is not completed")
    if metadata.get("run_name") != run_name:
        raise ValueError(f"{metadata_path}: run_name does not match the manifest")

    load = plan["loads"][profile]
    configuration = metadata.get("configuration")
    if not isinstance(configuration, dict):
        raise ValueError(f"{metadata_path}: configuration is missing")
    load_configuration = configuration.get("load")
    if not isinstance(load_configuration, dict):
        raise ValueError(f"{metadata_path}: load configuration is missing")
    if (
        load_configuration.get("target_rps") != load["rps"]
        or load_configuration.get("noise_rate_bps") != load["noise_bps"]
    ):
        raise ValueError(f"{metadata_path}: run load does not match profile {profile!r}")

    scenario_name = selected.get("scenario")
    scenario = plan["scenarios"].get(scenario_name)
    io_uring = configuration.get("io_uring")
    xdp = configuration.get("xdp")
    if (
        not isinstance(scenario, dict)
        or not isinstance(io_uring, dict)
        or not isinstance(xdp, dict)
    ):
        raise ValueError(f"{metadata_path}: scenario configuration is incomplete")
    for key in ("queue_depth", "batch_size", "fixed_buffers", "fixed_files"):
        if io_uring.get(key) != scenario[key]:
            raise ValueError(f"{metadata_path}: io_uring setting {key!r} does not match matrix")
    if xdp.get("enabled") != scenario["xdp"]:
        raise ValueError(f"{metadata_path}: XDP setting does not match matrix")
    common = plan.get("common", {})
    if scenario["xdp"]:
        expected_mode = common.get("xdp_mode")
        if expected_mode is not None and xdp.get("mode") != expected_mode:
            raise ValueError(f"{metadata_path}: XDP mode does not match matrix")
        for metadata_key, plan_key in (("port_rules", "xdp_port"), ("ip_rules", "xdp_ip")):
            expected_rules = common.get(plan_key)
            if expected_rules is not None and xdp.get(metadata_key, []) != expected_rules:
                raise ValueError(f"{metadata_path}: XDP rules do not match matrix")

    result = metadata.get("result")
    observations = result.get("csv_observations") if isinstance(result, dict) else None
    if not isinstance(observations, int) or observations < plan["minimum_observations"]:
        raise ValueError(f"{metadata_path}: observation count is below the matrix minimum")
    artifacts = metadata.get("artifacts")
    if not isinstance(artifacts, dict):
        raise ValueError(f"{metadata_path}: artifact paths are missing")

    def artifact_path(name: str) -> Path:
        value = artifacts.get(name)
        if not isinstance(value, str):
            raise ValueError(f"{metadata_path}: artifact path {name!r} is missing")
        path = Path(value)
        recorded_path = path if path.is_absolute() else ROOT / path
        if recorded_path.is_file():
            return recorded_path
        copied_path = results_dir / path.name
        if copied_path.is_file():
            return copied_path
        raise FileNotFoundError(
            f"{metadata_path}: artifact {name!r} is missing at "
            f"{recorded_path} and {copied_path}"
        )

    histogram = _read_latency_histogram(artifact_path("latency_csv"))
    if sum(histogram.values()) != observations:
        raise ValueError(f"{metadata_path}: CSV row count does not match metadata")

    telemetry = metadata.get("telemetry")
    process_system = telemetry.get("process_system") if isinstance(telemetry, dict) else None
    process_cpu = (
        process_system.get("process_cpu_percent", {}).get("mean")
        if isinstance(process_system, dict)
        else None
    )
    if isinstance(process_cpu, bool) or not isinstance(process_cpu, (int, float)):
        raise ValueError(f"{metadata_path}: process CPU telemetry is missing")
    if not math.isfinite(process_cpu) or process_cpu < 0:
        raise ValueError(f"{metadata_path}: process CPU telemetry is invalid")

    wrk2_path = artifact_path("wrk2_output")
    wrk2_output = wrk2_path.read_text(encoding="utf-8", errors="replace")
    throughput_match = REQUESTS_PER_SECOND.search(wrk2_output)
    if throughput_match is None:
        raise ValueError(f"{wrk2_path}: Requests/sec is missing")
    throughput = float(throughput_match.group(1))
    if not math.isfinite(throughput) or throughput <= 0:
        raise ValueError(f"{wrk2_path}: throughput is invalid")

    expected_xdp = scenario["xdp"]
    if expected_xdp:
        xdp_telemetry = telemetry.get("xdp_counters") if isinstance(telemetry, dict) else None
        counters = xdp_telemetry.get("values") if isinstance(xdp_telemetry, dict) else None
        if (
            not isinstance(counters, dict)
            or any(
                not isinstance(counters.get(key), int)
                or isinstance(counters.get(key), bool)
                for key in ("passed", "dropped", "aborted")
            )
        ):
            raise ValueError(f"{metadata_path}: XDP counters are missing or incomplete")
        if counters["passed"] <= 0:
            raise ValueError(f"{metadata_path}: XDP did not pass any packets")
        if counters["aborted"] != 0:
            raise ValueError(f"{metadata_path}: XDP recorded aborted packets")
        port_rules = xdp.get("port_rules", [])
        ip_rules = xdp.get("ip_rules", [])
        if (
            not isinstance(port_rules, list)
            or not isinstance(ip_rules, list)
            or any(not isinstance(rule, str) for rule in port_rules + ip_rules)
        ):
            raise ValueError(f"{metadata_path}: XDP rules are invalid")
        expects_drops = any(
            rule.rsplit(":", 1)[-1] == "drop" for rule in port_rules + ip_rules
        )
        if expects_drops and counters["dropped"] <= 0:
            raise ValueError(f"{metadata_path}: configured XDP DROP rules dropped no packets")
        if not expects_drops and counters["dropped"] != 0:
            raise ValueError(f"{metadata_path}: XDP recorded unexpected dropped packets")

    server = configuration.get("server")
    server_namespace = server.get("network_namespace") if isinstance(server, dict) else None
    if load["noise_bps"] > 0 and server_namespace:
        udp_telemetry = telemetry.get("server_udp_counters") if isinstance(telemetry, dict) else None
        udp_delta = udp_telemetry.get("delta") if isinstance(udp_telemetry, dict) else None
        if not isinstance(udp_delta, dict) or not isinstance(udp_delta.get("NoPorts"), int):
            raise ValueError(f"{metadata_path}: server namespace UDP counters are missing")
        if expected_xdp and expects_drops and udp_delta["NoPorts"] != 0:
            raise ValueError(f"{metadata_path}: dropped UDP noise reached the server stack")
        if not expected_xdp and udp_delta["NoPorts"] <= 0:
            raise ValueError(f"{metadata_path}: baseline UDP noise missed the server stack")

    minimum_throughput = load["rps"] * plan["minimum_throughput_fraction"]
    if throughput < minimum_throughput:
        raise ValueError(f"{metadata_path}: throughput is below the matrix threshold")

    return {
        "scenario": scenario_name,
        "io_uring": io_uring,
        "xdp": xdp,
        "xdp_enabled": expected_xdp,
        "p95_ns": _nearest_rank(histogram, 0.95),
        "p99_ns": _nearest_rank(histogram, 0.99),
        "p99_9_ns": _nearest_rank(histogram, 0.999),
        "observations": observations,
        "throughput_rps": throughput,
        "process_cpu_percent": float(process_cpu),
        "run_name": run_name,
    }


def _bootstrap_interval(
    cells: dict[str, list[float]],
    contrast: tuple[tuple[str, float], ...],
    seed: int,
    iterations: int = 4000,
) -> tuple[float, float]:
    rng = random.Random(seed)
    estimates: list[float] = []
    for _ in range(iterations):
        medians = {
            name: statistics.median(rng.choices(values, k=len(values)))
            for name, values in cells.items()
        }
        estimates.append(sum(medians[name] * weight for name, weight in contrast))
    estimates.sort()
    low = estimates[max(math.ceil(0.025 * iterations) - 1, 0)]
    high = estimates[max(math.ceil(0.975 * iterations) - 1, 0)]
    return low, high


def analyze_series(
    results_dir: Path,
    matrix_path: Path,
    profile: str,
    max_process_cpu_percent: float,
) -> dict[str, Any]:
    plan = _load_plan(matrix_path)
    if profile not in plan["loads"]:
        raise ValueError(
            f"unknown profile {profile!r}; choose from {', '.join(plan['loads'])}"
        )
    if not math.isfinite(max_process_cpu_percent) or max_process_cpu_percent <= 0:
        raise ValueError("maximum process CPU percent must be finite and positive")

    selected, excluded = _selected_runs(results_dir, profile)
    observations = [_load_run(results_dir, run, plan, profile) for run in selected]

    baseline_scenario = plan["scenarios"]["baseline"]
    baseline_signature = tuple(baseline_scenario[key] for key in IO_URING_FACTORS
                               if key in baseline_scenario)
    scenario_signatures = {
        name: tuple(scenario[key] for key in IO_URING_FACTORS if key in scenario)
        for name, scenario in plan["scenarios"].items()
    }
    if len(set(scenario_signatures.values())) != 2:
        raise ValueError("matrix must compare exactly two io_uring profiles")
    io_profiles = {signature: signature != baseline_signature
                   for signature in scenario_signatures.values()}
    if set(io_profiles.values()) != {False, True}:
        raise ValueError("matrix has no distinct tuned io_uring profile")
    if {scenario["xdp"] for scenario in plan["scenarios"].values()} != {False, True}:
        raise ValueError("matrix must compare XDP disabled and enabled")

    cells: dict[str, list[dict[str, Any]]] = {}
    for run in observations:
        scenario = plan["scenarios"][run["scenario"]]
        signature = tuple(scenario[key] for key in IO_URING_FACTORS if key in scenario)
        factor_name = "tuned" if io_profiles[signature] else "baseline"
        xdp_name = "on" if run["xdp_enabled"] else "off"
        cells.setdefault(f"io_uring_{factor_name}_xdp_{xdp_name}", []).append(run)

    cell_names = (
        "io_uring_baseline_xdp_off",
        "io_uring_tuned_xdp_off",
        "io_uring_baseline_xdp_on",
        "io_uring_tuned_xdp_on",
    )
    expected_replicates = plan["replicates"]
    for scenario_name in plan["scenarios"]:
        scenario_replicates = sum(
            1 for run in observations if run["scenario"] == scenario_name
        )
        if scenario_replicates != expected_replicates:
            raise ValueError(
                f"{scenario_name}: expected {expected_replicates} valid replicates, "
                f"found {scenario_replicates}"
            )
    for name in cell_names:
        if len(cells.get(name, [])) != expected_replicates:
            raise ValueError(
                f"{name}: expected {expected_replicates} valid replicates, "
                f"found {len(cells.get(name, []))}"
            )

    cell_p99_us = {
        name: [run["p99_ns"] / 1000 for run in cells[name]]
        for name in cell_names
    }
    contrasts = {
        "io_uring": (
            ("io_uring_tuned_xdp_off", 0.5),
            ("io_uring_tuned_xdp_on", 0.5),
            ("io_uring_baseline_xdp_off", -0.5),
            ("io_uring_baseline_xdp_on", -0.5),
        ),
        "xdp": (
            ("io_uring_baseline_xdp_on", 0.5),
            ("io_uring_tuned_xdp_on", 0.5),
            ("io_uring_baseline_xdp_off", -0.5),
            ("io_uring_tuned_xdp_off", -0.5),
        ),
        "interaction": (
            ("io_uring_tuned_xdp_on", 1.0),
            ("io_uring_tuned_xdp_off", -1.0),
            ("io_uring_baseline_xdp_on", -1.0),
            ("io_uring_baseline_xdp_off", 1.0),
        ),
    }
    effects = {}
    for index, (name, contrast) in enumerate(contrasts.items()):
        estimate = sum(statistics.median(cell_p99_us[key]) * weight
                       for key, weight in contrast)
        low, high = _bootstrap_interval(cell_p99_us, contrast, seed=20261129 + index)
        effects[name] = {
            "effect_p99_us": estimate,
            "bootstrap_95_percent_interval_us": [low, high],
            "interpretation": "negative values indicate lower P99",
        }

    summaries = {}
    p99_by_scenario = {}
    for scenario_name, scenario in plan["scenarios"].items():
        runs = [run for run in observations if run["scenario"] == scenario_name]
        p99_values_us = [run["p99_ns"] / 1000 for run in runs]
        p99_by_scenario[scenario_name] = p99_values_us
        quartiles = statistics.quantiles(p99_values_us, n=4, method="inclusive")
        summaries[scenario_name] = {
            "replicates": len(runs),
            "median_p99_us": statistics.median(p99_values_us),
            "p99_iqr_us": quartiles[2] - quartiles[0],
            "median_process_cpu_percent": statistics.median(
                run["process_cpu_percent"] for run in runs
            ),
            "maximum_process_cpu_percent": max(
                run["process_cpu_percent"] for run in runs
            ),
            "median_throughput_rps": statistics.median(
                run["throughput_rps"] for run in runs
            ),
            "minimum_throughput_rps": min(run["throughput_rps"] for run in runs),
            "io_uring": runs[0]["io_uring"],
            "xdp": runs[0]["xdp"],
            "xdp_enabled": scenario["xdp"],
        }
    baseline_p99 = summaries["baseline"]["median_p99_us"]
    baseline_values = p99_by_scenario["baseline"]
    comparisons = {}
    for index, (scenario_name, values) in enumerate(p99_by_scenario.items()):
        median_difference = statistics.median(values) - baseline_p99
        if scenario_name == "baseline":
            interval = (0.0, 0.0)
        else:
            interval = _bootstrap_interval(
                {"candidate": values, "baseline": baseline_values},
                (("candidate", 1.0), ("baseline", -1.0)),
                seed=20261200 + index,
            )
        comparisons[scenario_name] = {
            "median_p99_difference_vs_baseline_us": median_difference,
            "bootstrap_95_percent_interval_us": list(interval),
            "improvement_supported": interval[1] < 0,
        }
    minimum_throughput = plan["loads"][profile]["rps"] * plan["minimum_throughput_fraction"]
    feasible = [
        name for name, summary in summaries.items()
        if summary["maximum_process_cpu_percent"] <= max_process_cpu_percent
        and summary["minimum_throughput_rps"] >= minimum_throughput
    ]
    feasible.sort(key=lambda name: (summaries[name]["median_p99_us"], name))

    def candidate_result(name: str) -> dict[str, Any]:
        selected_p99 = summaries[name]["median_p99_us"]
        comparison = comparisons[name]
        return {
            "scenario": name,
            "configuration": {
                "io_uring": summaries[name]["io_uring"],
                "xdp": summaries[name]["xdp"],
            },
            "xdp_enabled": summaries[name]["xdp_enabled"],
            "median_p99_us": selected_p99,
            "p99_reduction_vs_baseline_percent": (
                (baseline_p99 - summaries[name]["median_p99_us"]) / baseline_p99 * 100
                if baseline_p99
                else None
            ),
            "p99_difference_95_percent_interval_us": (
                comparison["bootstrap_95_percent_interval_us"]
            ),
            "confidence_supported_improvement": comparison["improvement_supported"],
            "improves_over_baseline": summaries[name]["median_p99_us"] < baseline_p99,
        }
    best_observed = candidate_result(feasible[0]) if feasible else None
    supported = [
        name for name in feasible
        if name != "baseline" and comparisons[name]["improvement_supported"]
    ]
    recommendation = candidate_result(supported[0]) if supported else None
    if not feasible:
        recommendation_reason = (
            "no measured configuration satisfies the CPU and throughput constraints"
        )
    elif recommendation is None:
        recommendation_reason = (
            "no feasible non-baseline configuration has a bootstrap interval wholly "
            "below the baseline P99"
        )
    else:
        recommendation_reason = (
            "lowest median P99 among feasible configurations with a bootstrap "
            "interval wholly below baseline"
        )

    return {
        "profile": profile,
        "target_rps": plan["loads"][profile]["rps"],
        "minimum_throughput_rps": minimum_throughput,
        "maximum_process_cpu_percent": max_process_cpu_percent,
        "excluded_manifest_attempts": excluded,
        "scenarios": summaries,
        "replicate_results": [
            _replicate_summary(run, profile) for run in observations
        ],
        "factor_effects": effects,
        "scenario_comparisons_vs_baseline": comparisons,
        "feasible_scenarios": feasible,
        "best_observed_candidate": best_observed,
        "recommendation": recommendation,
        "recommendation_reason": recommendation_reason,
        "limitations": [
            "io_uring effect represents the combined tested io_uring profile, not "
            "independent parameter effects",
            "recommendations rank only configurations measured in this series",
            "bootstrap intervals do not replace validation on independent load scenarios",
            "CPU telemetry covers the runner sampling interval, including warm-up",
        ],
    }


def analyze_holdout_series(
    results_dir: Path,
    matrix_path: Path,
    max_process_cpu_percent: float,
) -> dict[str, Any]:
    plan = _load_plan(matrix_path)
    if not math.isfinite(max_process_cpu_percent) or max_process_cpu_percent <= 0:
        raise ValueError("maximum process CPU percent must be finite and positive")

    profile_results = {}
    total_excluded = 0
    for profile, load in plan["loads"].items():
        scenario_names = load.get("scenarios")
        if (
            not isinstance(scenario_names, list)
            or len(scenario_names) != 2
            or "baseline" not in scenario_names
        ):
            raise ValueError(
                f"{profile}: holdout profile must select baseline and exactly one candidate"
            )
        selected, excluded = _selected_runs(results_dir, profile)
        total_excluded += excluded
        observations = [
            _load_run(results_dir, run, plan, profile)
            for run in selected
        ]
        expected_replicates = plan["replicates"]
        for scenario_name in scenario_names:
            count = sum(run["scenario"] == scenario_name for run in observations)
            if count != expected_replicates:
                raise ValueError(
                    f"{profile}/{scenario_name}: expected {expected_replicates} valid "
                    f"replicates, found {count}"
                )
        unexpected = {
            run["scenario"] for run in observations
        } - set(scenario_names)
        if unexpected:
            raise ValueError(
                f"{profile}: manifest contains unexpected scenarios {sorted(unexpected)}"
            )

        scenario_summaries = {}
        scenario_values = {}
        for scenario_name in scenario_names:
            runs = [run for run in observations if run["scenario"] == scenario_name]
            p99_values_us = [run["p99_ns"] / 1000 for run in runs]
            quartiles = statistics.quantiles(p99_values_us, n=4, method="inclusive")
            scenario_values[scenario_name] = p99_values_us
            scenario_summaries[scenario_name] = {
                "replicates": len(runs),
                "median_p99_us": statistics.median(p99_values_us),
                "p99_iqr_us": quartiles[2] - quartiles[0],
                "maximum_process_cpu_percent": max(
                    run["process_cpu_percent"] for run in runs
                ),
                "minimum_throughput_rps": min(
                    run["throughput_rps"] for run in runs
                ),
                "io_uring": runs[0]["io_uring"],
                "xdp": runs[0]["xdp"],
            }

        candidate_name = next(name for name in scenario_names if name != "baseline")
        baseline_values = scenario_values["baseline"]
        candidate_values = scenario_values[candidate_name]
        baseline_p99 = statistics.median(baseline_values)
        candidate_p99 = statistics.median(candidate_values)
        interval = _bootstrap_interval(
            {"candidate": candidate_values, "baseline": baseline_values},
            (("candidate", 1.0), ("baseline", -1.0)),
            seed=2026112911 + len(profile_results),
        )
        minimum_throughput = load["rps"] * plan["minimum_throughput_fraction"]
        candidate_summary = scenario_summaries[candidate_name]
        constraints_met = (
            candidate_summary["maximum_process_cpu_percent"] <= max_process_cpu_percent
            and candidate_summary["minimum_throughput_rps"] >= minimum_throughput
        )
        if not constraints_met:
            status = "constraints_not_met"
        elif interval[1] < 0:
            status = "confirmed_improvement"
        elif interval[0] > 0:
            status = "candidate_worse"
        else:
            status = "inconclusive"

        profile_results[profile] = {
            "target_rps": load["rps"],
            "noise_bps": load["noise_bps"],
            "minimum_throughput_rps": minimum_throughput,
            "candidate_scenario": candidate_name,
            "scenarios": scenario_summaries,
            "candidate_minus_baseline_p99_us": candidate_p99 - baseline_p99,
            "bootstrap_95_percent_interval_us": list(interval),
            "max_process_cpu_percent": max_process_cpu_percent,
            "constraints_met": constraints_met,
            "status": status,
            "replicate_results": [
                _replicate_summary(run, profile) for run in observations
            ],
        }

    return {
        "validation": "confirmed"
        if all(result["status"] == "confirmed_improvement"
               for result in profile_results.values())
        else "not_confirmed",
        "profiles": profile_results,
        "excluded_manifest_attempts": total_excluded,
        "method": (
            "candidate and baseline were selected before these holdout runs; P99 "
            "differences use bootstrap resampling of independent run-level estimates"
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-dir", type=Path, required=True)
    parser.add_argument("--matrix", type=Path, default=DEFAULT_MATRIX)
    analysis_mode = parser.add_mutually_exclusive_group(required=True)
    analysis_mode.add_argument("--profile")
    analysis_mode.add_argument("--validate-holdout", action="store_true")
    parser.add_argument("--max-process-cpu-percent", type=float, required=True)
    args = parser.parse_args()
    if args.validate_holdout:
        result = analyze_holdout_series(
            args.results_dir,
            args.matrix,
            args.max_process_cpu_percent,
        )
    else:
        result = analyze_series(
            args.results_dir,
            args.matrix,
            args.profile,
            args.max_process_cpu_percent,
        )
    json.dump(result, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
