#!/usr/bin/env python3

import csv
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from analysis.optimizer import _nearest_rank, analyze_holdout_series, analyze_series


class OptimizerTests(unittest.TestCase):
    def write_series(
        self,
        root,
        *,
        cpu_percent=20.0,
        scenario_p99=None,
        noise_bps=0,
        network_namespace=None,
        xdp_drop=False,
        xdp_dropped=100,
    ):
        results_dir = root / "results"
        results_dir.mkdir()
        matrix = {
            "replicates": 2,
            "minimum_observations": 100,
            "minimum_throughput_fraction": 0.95,
            "loads": {
                "moderate": {"rps": 1000, "noise_bps": noise_bps}
            },
            "common": {
                "xdp_mode": "native",
                "xdp_ip": ["198.18.11.3:drop"] if xdp_drop else [],
            },
            "scenarios": {
                "baseline": {
                    "queue_depth": 256,
                    "batch_size": 32,
                    "fixed_buffers": False,
                    "fixed_files": False,
                    "xdp": False,
                },
                "io_uring-only": {
                    "queue_depth": 512,
                    "batch_size": 64,
                    "fixed_buffers": True,
                    "fixed_files": True,
                    "xdp": False,
                },
                "xdp-only": {
                    "queue_depth": 256,
                    "batch_size": 32,
                    "fixed_buffers": False,
                    "fixed_files": False,
                    "xdp": True,
                },
                "joint": {
                    "queue_depth": 512,
                    "batch_size": 64,
                    "fixed_buffers": True,
                    "fixed_files": True,
                    "xdp": True,
                },
            },
        }
        matrix_path = root / "matrix.json"
        matrix_path.write_text(json.dumps(matrix), encoding="utf-8")

        scenario_p99 = scenario_p99 or {
            "baseline": 10_000,
            "io_uring-only": 8_000,
            "xdp-only": 9_000,
            "joint": 5_000,
        }
        entries = []
        for scenario_name, scenario in matrix["scenarios"].items():
            for replicate in range(1, matrix["replicates"] + 1):
                run_name = f"{scenario_name}-moderate-r{replicate}-a1"
                p99_value = scenario_p99[scenario_name]
                if isinstance(p99_value, list):
                    p99_value = p99_value[replicate - 1]
                csv_path = results_dir / f"{run_name}.csv"
                with csv_path.open("w", newline="", encoding="utf-8") as output:
                    writer = csv.writer(output)
                    writer.writerow(
                        ["run_id", "sequence", "elapsed_ns", "latency_ns", "payload_bytes"]
                    )
                    for sequence in range(1, 101):
                        writer.writerow(
                            [
                                run_name,
                                sequence,
                                sequence * 1_000_000,
                                p99_value,
                                64,
                            ]
                        )
                wrk2_path = results_dir / f"{run_name}.wrk2.txt"
                wrk2_path.write_text("Requests/sec: 1000.00\n", encoding="utf-8")
                metadata = {
                    "run_name": run_name,
                    "status": "completed",
                    "configuration": {
                        "load": {"target_rps": 1000, "noise_rate_bps": noise_bps},
                        "server": {"network_namespace": network_namespace},
                        "io_uring": {
                            key: scenario[key]
                            for key in (
                                "queue_depth",
                                "batch_size",
                                "fixed_buffers",
                                "fixed_files",
                            )
                        },
                        "xdp": {
                            "enabled": scenario["xdp"],
                            "mode": "native" if scenario["xdp"] else None,
                            "port_rules": [],
                            "ip_rules": (
                                ["198.18.11.3:drop"]
                                if scenario["xdp"] and xdp_drop
                                else []
                            ),
                        },
                    },
                    "result": {"csv_observations": 100},
                    "artifacts": {
                        "latency_csv": str(Path("results/original-series") / csv_path.name),
                        "wrk2_output": str(Path("results/original-series") / wrk2_path.name),
                    },
                    "telemetry": {
                        "process_system": {
                            "process_cpu_percent": {"mean": cpu_percent},
                        },
                        "xdp_counters": {
                            "values": {
                                "passed": 100,
                                "dropped": xdp_dropped if scenario["xdp"] and xdp_drop else 0,
                                "aborted": 0,
                            },
                        },
                        "server_udp_counters": (
                            {
                                "delta": {
                                    "NoPorts": (
                                        0 if scenario["xdp"] and xdp_drop else 100
                                    )
                                }
                            }
                            if noise_bps > 0 and network_namespace
                            else None
                        ),
                    },
                }
                (results_dir / f"{run_name}-timestamp.meta.json").write_text(
                    json.dumps(metadata), encoding="utf-8"
                )
                entries.append(
                    {
                        "scenario": scenario_name,
                        "load": "moderate",
                        "status": "completed",
                        "attempts": [
                            {"run_name": run_name, "status": "completed"},
                        ],
                    }
                )

        (results_dir / "series-manifest.json").write_text(
            json.dumps({"status": "completed", "entries": entries}),
            encoding="utf-8",
        )
        return results_dir, matrix_path

    def write_holdout_series(self, root, *, candidate="joint", scenario_p99=None):
        results_dir, matrix_path = self.write_series(
            root,
            scenario_p99=scenario_p99,
        )
        plan = json.loads(matrix_path.read_text(encoding="utf-8"))
        plan["loads"]["moderate"]["scenarios"] = ["baseline", candidate]
        matrix_path.write_text(json.dumps(plan), encoding="utf-8")
        manifest_path = results_dir / "series-manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["entries"] = [
            entry
            for entry in manifest["entries"]
            if entry["scenario"] in {"baseline", candidate}
        ]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        return results_dir, matrix_path

    def test_p99_uses_nearest_rank_on_histogram_counts(self):
        histogram = Counter({1_000: 98, 2_000: 2})

        self.assertEqual(_nearest_rank(histogram, 0.99), 2_000)

    def test_analyzes_factorial_effects_and_recommends_measured_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            results_dir, matrix_path = self.write_series(Path(directory))

            result = analyze_series(results_dir, matrix_path, "moderate", 50.0)

            self.assertEqual(result["factor_effects"]["io_uring"]["effect_p99_us"], -3.0)
            self.assertEqual(result["factor_effects"]["xdp"]["effect_p99_us"], -2.0)
            self.assertEqual(result["factor_effects"]["interaction"]["effect_p99_us"], -2.0)
            self.assertEqual(result["recommendation"]["scenario"], "joint")
            self.assertEqual(result["recommendation"]["p99_reduction_vs_baseline_percent"], 50.0)
            self.assertTrue(result["recommendation"]["configuration"]["xdp"]["enabled"])
            self.assertEqual(len(result["replicate_results"]), 8)
            self.assertEqual(result["replicate_results"][0]["p99_9_ms"], 0.01)

    def test_reports_no_recommendation_when_cpu_budget_excludes_all_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            results_dir, matrix_path = self.write_series(Path(directory))

            result = analyze_series(results_dir, matrix_path, "moderate", 10.0)

            self.assertEqual(result["feasible_scenarios"], [])
            self.assertIsNone(result["recommendation"])

    def test_withholds_recommendation_when_no_candidate_improves_baseline(self):
        equal_p99 = {
            "baseline": 10_000,
            "io_uring-only": 10_000,
            "xdp-only": 10_000,
            "joint": 10_000,
        }
        with tempfile.TemporaryDirectory() as directory:
            results_dir, matrix_path = self.write_series(
                Path(directory),
                scenario_p99=equal_p99,
            )

            result = analyze_series(results_dir, matrix_path, "moderate", 50.0)

            self.assertIsNone(result["recommendation"])
            self.assertFalse(result["best_observed_candidate"]["improves_over_baseline"])

    def test_withholds_recommendation_when_median_improves_but_interval_is_uncertain(self):
        variable_p99 = {
            "baseline": [10_000, 10_000],
            "io_uring-only": [5_000, 12_000],
            "xdp-only": [5_000, 13_000],
            "joint": [5_000, 14_000],
        }
        with tempfile.TemporaryDirectory() as directory:
            results_dir, matrix_path = self.write_series(
                Path(directory),
                scenario_p99=variable_p99,
            )

            result = analyze_series(results_dir, matrix_path, "moderate", 50.0)

            self.assertIsNone(result["recommendation"])
            self.assertEqual(result["best_observed_candidate"]["scenario"], "io_uring-only")
            self.assertFalse(
                result["best_observed_candidate"]["confidence_supported_improvement"]
            )

    def test_holdout_confirms_candidate_only_when_interval_is_below_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            results_dir, matrix_path = self.write_holdout_series(Path(directory))

            result = analyze_holdout_series(results_dir, matrix_path, 50.0)

            self.assertEqual(result["validation"], "confirmed")
            self.assertEqual(
                result["profiles"]["moderate"]["status"],
                "confirmed_improvement",
            )
            self.assertEqual(
                len(result["profiles"]["moderate"]["replicate_results"]),
                4,
            )

    def test_holdout_marks_noisy_candidate_as_inconclusive(self):
        noisy_p99 = {
            "baseline": [10_000, 10_000],
            "io_uring-only": [8_000, 8_000],
            "xdp-only": [9_000, 9_000],
            "joint": [5_000, 14_000],
        }
        with tempfile.TemporaryDirectory() as directory:
            results_dir, matrix_path = self.write_holdout_series(
                Path(directory),
                scenario_p99=noisy_p99,
            )

            result = analyze_holdout_series(results_dir, matrix_path, 50.0)

            self.assertEqual(result["validation"], "not_confirmed")
            self.assertEqual(
                result["profiles"]["moderate"]["status"],
                "inconclusive",
            )

    def test_rejects_an_incomplete_factorial_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            results_dir, matrix_path = self.write_series(Path(directory))
            manifest_path = results_dir / "series-manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["entries"] = [
                entry for entry in manifest["entries"] if entry["scenario"] != "joint"
            ]
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "joint"):
                analyze_series(results_dir, matrix_path, "moderate", 50.0)

    def test_accepts_expected_xdp_noise_drops_in_namespace(self):
        with tempfile.TemporaryDirectory() as directory:
            results_dir, matrix_path = self.write_series(
                Path(directory),
                noise_bps=5_000_000,
                network_namespace="i11-server",
                xdp_drop=True,
            )

            result = analyze_series(results_dir, matrix_path, "moderate", 50.0)

            self.assertEqual(len(result["scenarios"]), 4)
            self.assertEqual(
                sum(
                    run["scenario"] in {"xdp-only", "joint"}
                    for run in result["replicate_results"]
                ),
                4,
            )

    def test_rejects_drop_rule_that_did_not_drop_packets(self):
        with tempfile.TemporaryDirectory() as directory:
            results_dir, matrix_path = self.write_series(
                Path(directory),
                noise_bps=5_000_000,
                network_namespace="i11-server",
                xdp_drop=True,
                xdp_dropped=0,
            )

            with self.assertRaisesRegex(ValueError, "DROP rules dropped no packets"):
                analyze_series(results_dir, matrix_path, "moderate", 50.0)

    def test_rejects_baseline_noise_that_never_reached_udp_stack(self):
        with tempfile.TemporaryDirectory() as directory:
            results_dir, matrix_path = self.write_series(
                Path(directory),
                noise_bps=5_000_000,
                network_namespace="i11-server",
                xdp_drop=True,
            )
            metadata_path = next(results_dir.glob("baseline-moderate-r1-a1-*.meta.json"))
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["telemetry"]["server_udp_counters"]["delta"]["NoPorts"] = 0
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "baseline UDP noise missed"):
                analyze_series(results_dir, matrix_path, "moderate", 50.0)


if __name__ == "__main__":
    unittest.main()
