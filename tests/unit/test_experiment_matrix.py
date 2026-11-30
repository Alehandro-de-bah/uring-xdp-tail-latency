#!/usr/bin/env python3

import json
import tempfile
import unittest
from pathlib import Path

from scripts.run_experiment_matrix import expand_plan, load_plan, validate_run


ROOT = Path(__file__).resolve().parents[2]


class ExperimentMatrixTests(unittest.TestCase):
    def write_run(self, output_dir, run_name, *, observations=100_000, throughput=1000,
                  wrk2_summary="", xdp_enabled=False, xdp_counters=None, xdp_ip_rules=None,
                  noise_rate_bps=0, server_netns=None, udp_no_ports_delta=None):
        wrk2_path = output_dir / f"{run_name}.wrk2.txt"
        wrk2_path.write_text(
            f"{wrk2_summary}\nRequests/sec: {throughput:.2f}\n",
            encoding="utf-8",
        )
        metadata = {
            "status": "completed",
            "result": {"csv_observations": observations},
            "configuration": {
                "io_uring": {
                    "queue_depth": 256,
                    "batch_size": 32,
                    "fixed_buffers": False,
                    "fixed_files": False,
                },
                "xdp": {
                    "enabled": xdp_enabled,
                    "interface": "lo" if xdp_enabled else None,
                    "mode": "generic" if xdp_enabled else None,
                    "port_rules": ["9000:pass"] if xdp_enabled else [],
                    "ip_rules": xdp_ip_rules or [],
                },
                "load": {"noise_rate_bps": noise_rate_bps},
                "server": {"network_namespace": server_netns},
            },
            "artifacts": {
                "wrk2_output": str(wrk2_path.resolve()),
                "present": {
                    "latency_csv": True,
                    "wrk2_output": True,
                    "server_log": True,
                },
            },
            "environment": {
                "execution_environment": "WSL2",
                "network": {"selected_interface": "lo"},
            },
            "telemetry": {
                "process_system": {
                    "sample_count": 2,
                    "process_cpu_percent": {"mean": 5.0},
                    "system_cpu_percent": {"mean": 10.0},
                },
                "xdp_counters": {
                    "values": xdp_counters
                    if xdp_counters is not None
                    else {"passed": 100, "dropped": 0, "aborted": 0},
                },
                "server_udp_counters": (
                    {"delta": {"NoPorts": udp_no_ports_delta}}
                    if udp_no_ports_delta is not None
                    else None
                ),
            },
        }
        (output_dir / f"{run_name}-timestamp.meta.json").write_text(
            json.dumps(metadata), encoding="utf-8"
        )

    def validate(self, output_dir, run_name, *, target_rps=1000, xdp_enabled=False,
                 xdp_ip_rules=None):
        expected_xdp = {
            "enabled": xdp_enabled,
            "interface": "lo" if xdp_enabled else None,
            "mode": "generic" if xdp_enabled else None,
            "port_rules": ["9000:pass"] if xdp_enabled else [],
            "ip_rules": xdp_ip_rules or [],
        }
        return validate_run(
            output_dir,
            run_name,
            100_000,
            target_rps,
            0.95,
            {
                "queue_depth": 256,
                "batch_size": 32,
                "fixed_buffers": False,
                "fixed_files": False,
            },
            expected_xdp,
        )

    def test_issue_9_plan_expands_to_randomized_60_runs(self):
        plan = load_plan(ROOT / "experiments/issue-9-matrix.json")

        entries = expand_plan(plan)

        self.assertEqual(len(entries), 60)
        self.assertEqual(entries, expand_plan(plan))
        self.assertEqual(
            {(entry["scenario"], entry["load"], entry["replicate"]) for entry in entries},
            {
                (scenario, load, replicate)
                for scenario in plan["scenarios"]
                for load in plan["loads"]
                for replicate in range(1, plan["replicates"] + 1)
            },
        )

    def test_plan_can_restrict_scenarios_per_load_profile(self):
        plan = json.loads((ROOT / "experiments/issue-9-matrix.json").read_text())
        plan["replicates"] = 2
        plan["loads"] = {
            "holdout": {
                "rps": 1000,
                "noise_bps": 0,
                "duration_seconds": 100,
                "scenarios": ["baseline", "joint"],
            }
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.json"
            path.write_text(json.dumps(plan), encoding="utf-8")

            entries = expand_plan(load_plan(path))

        self.assertEqual(len(entries), 4)
        self.assertEqual(
            {entry["scenario"] for entry in entries},
            {"baseline", "joint"},
        )

    def test_plan_rejects_unknown_scenario_for_load_profile(self):
        plan = json.loads((ROOT / "experiments/issue-9-matrix.json").read_text())
        plan["loads"]["moderate"]["scenarios"] = ["missing"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.json"
            path.write_text(json.dumps(plan), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "scenario matrix"):
                load_plan(path)

    def test_plan_rejects_load_below_minimum_observation_count(self):
        plan = json.loads((ROOT / "experiments/issue-9-matrix.json").read_text())
        plan["loads"]["moderate"]["duration_seconds"] = 1
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.json"
            path.write_text(json.dumps(plan), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "planned observations"):
                load_plan(path)

    def test_plan_rejects_invalid_minimum_throughput_fraction(self):
        plan = json.loads((ROOT / "experiments/issue-9-matrix.json").read_text())
        plan["minimum_throughput_fraction"] = 0
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.json"
            path.write_text(json.dumps(plan), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "minimum_throughput_fraction"):
                load_plan(path)

    def test_run_validation_rejects_insufficient_observations(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            run_name = "001-baseline-moderate-r1-a1"
            self.write_run(output_dir, run_name, observations=99_999)

            self.assertIn(
                "only 99999 observations",
                self.validate(output_dir, run_name),
            )

    def test_run_validation_rejects_throughput_below_threshold(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            run_name = "001-baseline-moderate-r1-a1"
            self.write_run(output_dir, run_name, throughput=949.99)

            self.assertIn("below 95% of target", self.validate(output_dir, run_name))

    def test_run_validation_rejects_socket_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            run_name = "001-baseline-moderate-r1-a1"
            self.write_run(
                output_dir,
                run_name,
                wrk2_summary="Socket errors: connect 1, read 0, write 0, timeout 0",
            )

            self.assertEqual(self.validate(output_dir, run_name), "wrk2 reported socket errors")

    def test_run_validation_requires_xdp_counters_for_xdp_scenarios(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            run_name = "001-xdp-only-moderate-r1-a1"
            self.write_run(
                output_dir,
                run_name,
                xdp_enabled=True,
                xdp_counters=None,
            )
            metadata_path = output_dir / f"{run_name}-timestamp.meta.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["telemetry"]["xdp_counters"]["values"] = None
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

            self.assertEqual(
                self.validate(output_dir, run_name, xdp_enabled=True),
                "XDP counters are missing from metadata",
            )

    def test_run_validation_rejects_xdp_drops(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            run_name = "001-xdp-only-moderate-r1-a1"
            self.write_run(
                output_dir,
                run_name,
                xdp_enabled=True,
                xdp_counters={"passed": 100, "dropped": 1, "aborted": 0},
            )

            self.assertEqual(
                self.validate(output_dir, run_name, xdp_enabled=True),
                "XDP recorded unexpected dropped packets",
            )

    def test_run_validation_accepts_expected_xdp_noise_drops(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            run_name = "001-xdp-noise-drop"
            self.write_run(
                output_dir,
                run_name,
                xdp_enabled=True,
                xdp_ip_rules=["198.18.11.3:drop"],
                xdp_counters={"passed": 100, "dropped": 500, "aborted": 0},
                noise_rate_bps=5_000_000,
                server_netns="i11-server",
                udp_no_ports_delta=0,
            )

            self.assertIsNone(
                self.validate(
                    output_dir,
                    run_name,
                    xdp_enabled=True,
                    xdp_ip_rules=["198.18.11.3:drop"],
                )
            )

    def test_run_validation_rejects_configured_drop_rule_without_drops(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            run_name = "001-xdp-noise-drop"
            self.write_run(
                output_dir,
                run_name,
                xdp_enabled=True,
                xdp_ip_rules=["198.18.11.3:drop"],
                xdp_counters={"passed": 100, "dropped": 0, "aborted": 0},
            )

            self.assertEqual(
                self.validate(
                    output_dir,
                    run_name,
                    xdp_enabled=True,
                    xdp_ip_rules=["198.18.11.3:drop"],
                ),
                "configured XDP DROP rules did not drop any packets",
            )

    def test_run_validation_requires_baseline_udp_noise_to_reach_server_stack(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            run_name = "001-baseline-noise"
            self.write_run(
                output_dir,
                run_name,
                noise_rate_bps=5_000_000,
                server_netns="i11-server",
                udp_no_ports_delta=100,
            )
            self.assertIsNone(self.validate(output_dir, run_name))

            self.write_run(
                output_dir,
                run_name,
                noise_rate_bps=5_000_000,
                server_netns="i11-server",
                udp_no_ports_delta=0,
            )
            self.assertEqual(
                self.validate(output_dir, run_name),
                "baseline UDP noise did not reach the server network stack",
            )

    def test_run_validation_accepts_complete_run(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            run_name = "001-baseline-moderate-r1-a1"
            self.write_run(output_dir, run_name)

            self.assertIsNone(self.validate(output_dir, run_name))


if __name__ == "__main__":
    unittest.main()
