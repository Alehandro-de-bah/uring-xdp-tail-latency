#!/usr/bin/env python3

import tempfile
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.experiment_telemetry import (
    ProcTelemetrySampler,
    WindowsHostTelemetrySampler,
    _read_pressure,
    _read_process_counters,
    _read_system_counters,
    collect_environment,
)
from scripts.run_experiment import (
    parse_udp_protocol_counters,
    read_xdp_counters,
    write_metadata,
)


class ProcCounterTests(unittest.TestCase):
    def test_system_counters_include_idle_and_iowait(self):
        with tempfile.TemporaryDirectory() as directory:
            proc_root = Path(directory)
            (proc_root / "stat").write_text(
                "cpu 100 2 30 400 20 1 2 3 4 5\n"
                "ctxt 12345\n"
                "intr 67890 1 2\n",
                encoding="utf-8",
            )
            self.assertEqual(
                _read_system_counters(proc_root),
                {
                    "cpu_total": 558,
                    "cpu_idle": 420,
                    "context_switches": 12345,
                    "interrupts": 67890,
                },
            )

    def test_pressure_counters_parse_available_levels(self):
        with tempfile.TemporaryDirectory() as directory:
            proc_root = Path(directory)
            pressure_root = proc_root / "pressure"
            pressure_root.mkdir()
            (pressure_root / "cpu").write_text(
                "some avg10=0.25 avg60=0.10 avg300=0.02 total=1234\n"
                "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n",
                encoding="utf-8",
            )

            self.assertEqual(
                _read_pressure(proc_root),
                {
                    "cpu_some": {
                        "avg10": 0.25,
                        "avg60": 0.1,
                        "avg300": 0.02,
                        "total": 1234,
                    },
                    "cpu_full": {
                        "avg10": 0.0,
                        "avg60": 0.0,
                        "avg300": 0.0,
                        "total": 0,
                    },
                },
            )

    def test_process_counters_parse_commands_containing_parentheses(self):
        with tempfile.TemporaryDirectory() as directory:
            proc_root = Path(directory)
            process_root = proc_root / "42"
            process_root.mkdir()
            fields = ["S"] + ["0"] * 21
            fields[11] = "100"
            fields[12] = "50"
            fields[20] = "4096"
            fields[21] = "8"
            (process_root / "stat").write_text(
                f"42 (worker (pool)) {' '.join(fields)}\n",
                encoding="utf-8",
            )
            (process_root / "status").write_text(
                "voluntary_ctxt_switches:\t7\nnonvoluntary_ctxt_switches:\t3\n",
                encoding="utf-8",
            )
            task_root = process_root / "task" / "42"
            task_root.mkdir(parents=True)
            (task_root / "schedstat").write_text("1000 2000 3\n", encoding="ascii")

            self.assertEqual(
                _read_process_counters(42, proc_root),
                {
                    "cpu_ticks": 150,
                    "virtual_memory_bytes": 4096,
                    "resident_memory_pages": 8,
                    "voluntary_context_switches": 7,
                    "involuntary_context_switches": 3,
                    "scheduler_stats_available": 1,
                    "scheduler_runtime_ns": 1000,
                    "scheduler_wait_ns": 2000,
                    "scheduler_timeslices": 3,
                },
            )

    def test_sampler_collects_cpu_context_switch_and_memory_metrics(self):
        sampler = ProcTelemetrySampler(os.getpid(), interval_seconds=0.01)
        sampler.start()
        time.sleep(0.03)
        result = sampler.stop()

        self.assertGreaterEqual(result["sample_count"], 1)
        self.assertIn("mean", result["process_cpu_percent"])
        self.assertIn("system", result["context_switches"])
        self.assertIn("timestamp_utc", result["samples"][-1])
        self.assertIn("process_voluntary_context_switches_delta", result["samples"][-1])
        self.assertIn("scheduler_stats_available", result["samples"][-1])
        self.assertGreaterEqual(
            result["process_resident_memory_bytes"]["end"],
            result["process_resident_memory_bytes"]["start"],
        )

    def test_windows_sampler_falls_back_to_wsl_powershell_path(self):
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "host.jsonl"
            log_path = Path(directory) / "host.log"
            with (
                patch("scripts.experiment_telemetry.shutil.which", return_value=None),
                patch.object(Path, "is_file", return_value=True),
                patch("scripts.experiment_telemetry.subprocess.Popen") as popen,
            ):
                sampler = WindowsHostTelemetrySampler(output_path, log_path, 1)
                sampler.start()
                self.assertEqual(
                    popen.call_args.args[0][0],
                    "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
                )
                output_path.write_text(
                    '{"timestamp_utc":"2026-11-30T00:00:00+00:00",'
                    '"host_cpu_percent":10,"host_disk_bytes_per_second":0,'
                    '"wsl_vm_processes":[{"name":"vmmemWSL","cpu_percent":1,'
                    '"working_set_private_bytes":1}]}\n',
                    encoding="utf-8",
                )
                popen.return_value.wait.return_value = 0
                self.assertEqual(sampler.stop()["sample_count"], 1)

    def test_environment_snapshot_includes_kernel_cpu_and_interface(self):
        environment = collect_environment("127.0.0.1")

        self.assertTrue(environment["kernel"]["release"])
        self.assertTrue(environment["cpu"]["logical_count"])
        self.assertEqual(environment["network"]["selected_interface"], "lo")

    def test_xdp_counters_are_parsed_from_server_log(self):
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "server.log"
            log_path.write_text(
                "startup\nXDP counters: passed=123 dropped=4 aborted=2\n",
                encoding="utf-8",
            )

            self.assertEqual(
                read_xdp_counters(log_path),
                {"passed": 123, "dropped": 4, "aborted": 2},
            )

    def test_udp_protocol_counters_are_parsed_from_proc_snmp(self):
        self.assertEqual(
            parse_udp_protocol_counters(
                "Ip: Forwarding DefaultTTL\n"
                "Ip: 1 64\n"
                "Udp: InDatagrams NoPorts InErrors OutDatagrams\n"
                "Udp: 120 7 2 130\n"
            ),
            {"InDatagrams": 120, "NoPorts": 7, "InErrors": 2, "OutDatagrams": 130},
        )

    def test_metadata_is_written_as_json(self):
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "run.meta.json"
            write_metadata(output_path, {"status": "completed", "samples": 5})

            self.assertEqual(
                output_path.read_text(encoding="utf-8"),
                '{\n  "status": "completed",\n  "samples": 5\n}\n',
            )


if __name__ == "__main__":
    unittest.main()
