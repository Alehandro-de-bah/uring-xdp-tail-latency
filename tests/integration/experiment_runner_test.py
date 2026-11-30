#!/usr/bin/env python3

import csv
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import textwrap


ROOT = Path(__file__).resolve().parents[2]


def reserve_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def main():
    binary = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as directory:
        temporary_root = Path(directory)
        fake_wrk2 = temporary_root / "wrk2"
        fake_wrk2.write_text(
            textwrap.dedent(
                """\
                #!/usr/bin/env python3
                import sys
                import urllib.request

                with urllib.request.urlopen(sys.argv[-1], timeout=3) as response:
                    response.read()
                print("Detailed Percentile spectrum:")
                print("1.000 0.500 10 2.0")
                print("2.000 1.000 20 1.0")
                """
            ),
            encoding="utf-8",
        )
        fake_wrk2.chmod(0o755)
        output_dir = temporary_root / "results"
        command = [
            sys.executable,
            str(ROOT / "scripts/run_experiment.py"),
            "--binary",
            str(binary),
            "--wrk2",
            str(fake_wrk2),
            "--rps",
            "10",
            "--warmup-seconds",
            "0",
            "--duration-seconds",
            "1",
            "--output-dir",
            str(output_dir),
            "--port",
            str(reserve_port()),
            "--run-name",
            "telemetry-test",
        ]
        subprocess.run(command, check=True, capture_output=True, text=True, timeout=15)

        csv_files = list(output_dir.glob("telemetry-test-*.csv"))
        metadata_files = list(output_dir.glob("telemetry-test-*.meta.json"))
        if len(csv_files) != 1 or len(metadata_files) != 1:
            raise AssertionError("runner must create exactly one CSV and metadata file")
        metadata = json.loads(metadata_files[0].read_text(encoding="utf-8"))
        if metadata["status"] != "completed":
            raise AssertionError(f"experiment did not complete: {metadata}")
        with csv_files[0].open(newline="", encoding="utf-8") as source:
            latencies_ns = [int(row["latency_ns"]) for row in csv.DictReader(source)]
        if latencies_ns != [1_000_000] * 10 + [2_000_000] * 10:
            raise AssertionError(
                f"wrk2 milliseconds were not converted to nanoseconds: {latencies_ns}"
            )
        if not metadata["artifacts"]["present"]["latency_csv"]:
            raise AssertionError("metadata must record the created latency CSV")
        if metadata["configuration"]["io_uring"]["batch_size"] != 32:
            raise AssertionError("metadata must contain the effective io_uring configuration")
        if metadata["telemetry"]["process_system"]["sample_count"] < 1:
            raise AssertionError("metadata must include process and system telemetry samples")
        load_generator_telemetry = metadata["telemetry"]["load_generator"]["per_second"]
        if load_generator_telemetry["sample_count"] < 1:
            raise AssertionError("metadata must include per-second wrk2 telemetry")
        if "timestamp_utc" not in load_generator_telemetry["samples"][-1]:
            raise AssertionError("wrk2 telemetry samples must have UTC timestamps")
        if metadata["telemetry"]["xdp_counters"]["enabled"]:
            raise AssertionError("XDP must be marked disabled when no XDP interface was requested")


if __name__ == "__main__":
    main()
