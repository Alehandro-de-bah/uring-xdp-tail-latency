#!/usr/bin/env python3

import json
import tempfile
import unittest
from pathlib import Path

from scripts.run_experiment_matrix import expand_plan, load_plan, validate_run


ROOT = Path(__file__).resolve().parents[2]


class ExperimentMatrixTests(unittest.TestCase):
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

    def test_plan_rejects_load_below_minimum_observation_count(self):
        plan = json.loads((ROOT / "experiments/issue-9-matrix.json").read_text())
        plan["loads"]["moderate"]["duration_seconds"] = 1
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "matrix.json"
            path.write_text(json.dumps(plan), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "planned observations"):
                load_plan(path)

    def test_run_validation_rejects_insufficient_observations(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            run_name = "001-baseline-moderate-r1-a1"
            metadata = {
                "status": "completed",
                "result": {"csv_observations": 99_999},
                "artifacts": {
                    "present": {
                        "latency_csv": True,
                        "wrk2_output": True,
                        "server_log": True,
                    }
                },
            }
            (output_dir / f"{run_name}-timestamp.meta.json").write_text(
                json.dumps(metadata), encoding="utf-8"
            )

            self.assertIn(
                "only 99999 observations",
                validate_run(output_dir, run_name, 100_000, requires_xdp=False),
            )

    def test_run_validation_requires_xdp_counters_for_xdp_scenarios(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            run_name = "001-xdp-only-moderate-r1-a1"
            metadata = {
                "status": "completed",
                "result": {"csv_observations": 100_000},
                "artifacts": {
                    "present": {
                        "latency_csv": True,
                        "wrk2_output": True,
                        "server_log": True,
                    }
                },
                "telemetry": {"xdp_counters": {"values": None}},
            }
            (output_dir / f"{run_name}-timestamp.meta.json").write_text(
                json.dumps(metadata), encoding="utf-8"
            )

            self.assertEqual(
                validate_run(output_dir, run_name, 100_000, requires_xdp=True),
                "XDP counters are missing from metadata",
            )


if __name__ == "__main__":
    unittest.main()
