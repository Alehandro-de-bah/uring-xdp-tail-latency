#!/usr/bin/env python3

import concurrent.futures
import csv
import signal
import socket
import subprocess
import sys
import tempfile
import time


def reserve_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def receive_all(connection):
    chunks = []
    while True:
        chunk = connection.recv(65536)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def exchange(port, payload):
    with socket.create_connection(("127.0.0.1", port), timeout=3) as connection:
        connection.settimeout(3)
        connection.sendall(payload)
        connection.shutdown(socket.SHUT_WR)
        return receive_all(connection)


def wait_until_listening(process, port):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if process.poll() is not None:
            output, _ = process.communicate()
            raise RuntimeError(f"server exited before listening:\n{output}")
        try:
            connection = socket.create_connection(("127.0.0.1", port), timeout=0.1)
            connection.settimeout(1)
            return connection
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("server did not start listening within 5 seconds")


def verify_fixed_resource_mode(executable):
    port = reserve_port()
    process = subprocess.Popen(
        [
            executable,
            "serve",
            "--bind",
            "127.0.0.1",
            "--port",
            str(port),
            "--queue-depth",
            "64",
            "--batch-size",
            "4",
            "--max-connections",
            "8",
            "--buffer-size",
            "4096",
            "--fixed-buffers",
            "--fixed-files",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    try:
        readiness_connection = wait_until_listening(process, port)
        readiness_connection.close()
        payloads = [b"fixed buffer", b"fixed file", b"concurrent fixed resources"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(payloads)) as executor:
            results = list(executor.map(lambda data: exchange(port, data), payloads))
        if results != payloads:
            raise AssertionError("fixed resource mode did not echo all requests")

        process.send_signal(signal.SIGINT)
        output, _ = process.communicate(timeout=5)
        if process.returncode != 0:
            raise RuntimeError(f"fixed-resource server exited with {process.returncode}:\n{output}")
    except Exception:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
        try:
            output, _ = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            output, _ = process.communicate()
        if output:
            print(output, file=sys.stderr, end="")
        raise
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main():
    executable = sys.argv[1]
    port = reserve_port()
    process = subprocess.Popen(
        [
            executable,
            "serve",
            "--bind",
            "127.0.0.1",
            "--port",
            str(port),
            "--queue-depth",
            "64",
            "--batch-size",
            "4",
            "--max-connections",
            "8",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    try:
        readiness_connection = wait_until_listening(process, port)
        readiness_connection.close()
        time.sleep(0.05)

        payloads = [
            b"small echo payload",
            bytes(range(256)) * 512,
            b"concurrent client payload",
        ]
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(payloads)) as executor:
            results = list(executor.map(lambda data: exchange(port, data), payloads))

        if results != payloads:
            raise AssertionError("server response did not match the request payload")

        with tempfile.TemporaryDirectory() as output_directory:
            output_path = f"{output_directory}/samples.csv"
            benchmark = subprocess.run(
                [
                    executable,
                    "bench",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--warmup-seconds",
                    "0",
                    "--duration-seconds",
                    "1",
                    "--payload-size",
                    "128",
                    "--output",
                    output_path,
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=5,
            )
            with open(output_path, newline="", encoding="utf-8") as samples_file:
                samples = list(csv.DictReader(samples_file))
            if not samples:
                raise AssertionError("benchmark did not write any CSV samples")
            if any(int(row["payload_bytes"]) != 128 for row in samples):
                raise AssertionError("benchmark CSV contains an unexpected payload size")
            if len({row["run_id"] for row in samples}) != 1:
                raise AssertionError("benchmark CSV should contain exactly one run")
            if "P99=" not in benchmark.stdout:
                raise AssertionError("benchmark summary does not contain P99 latency")

        process.send_signal(signal.SIGINT)
        output, _ = process.communicate(timeout=5)
        if process.returncode != 0:
            raise RuntimeError(f"server exited with {process.returncode}:\n{output}")
        verify_fixed_resource_mode(executable)
    except Exception:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
        try:
            output, _ = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            output, _ = process.communicate()
        if output:
            print(output, file=sys.stderr, end="")
        raise
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    main()
