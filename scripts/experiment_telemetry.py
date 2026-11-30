#!/usr/bin/env python3
"""Collect Linux environment and resource telemetry for an experiment run."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import statistics
import struct
import subprocess
import threading
import time
from datetime import datetime, timezone


def _read_system_counters(proc_root: Path) -> dict[str, int]:
    counters: dict[str, int] = {}
    with (proc_root / "stat").open(encoding="utf-8") as source:
        for line in source:
            fields = line.split()
            if not fields:
                continue
            if fields[0] == "cpu":
                counters["cpu_total"] = sum(int(value) for value in fields[1:9])
                counters["cpu_idle"] = int(fields[4]) + (
                    int(fields[5]) if len(fields) > 5 else 0
                )
            elif fields[0] == "ctxt":
                counters["context_switches"] = int(fields[1])
            elif fields[0] == "intr":
                counters["interrupts"] = int(fields[1])
    required = {"cpu_total", "cpu_idle", "context_switches", "interrupts"}
    missing = required - counters.keys()
    if missing:
        raise ValueError(f"/proc/stat is missing counters: {', '.join(sorted(missing))}")
    return counters


def _read_pressure(proc_root: Path) -> dict[str, dict[str, float | int]]:
    pressure: dict[str, dict[str, float | int]] = {}
    pressure_root = proc_root / "pressure"
    for resource in ("cpu", "memory", "io"):
        path = pressure_root / resource
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            continue
        for line in lines:
            fields = line.split()
            level = fields[0]
            if level not in {"some", "full"}:
                raise ValueError(f"{path}: unknown pressure level {level!r}")
            metrics: dict[str, float | int] = {}
            for field in fields[1:]:
                name, separator, value = field.partition("=")
                if not separator:
                    raise ValueError(f"{path}: malformed pressure field {field!r}")
                try:
                    metrics[name] = int(value) if name == "total" else float(value)
                except ValueError as error:
                    raise ValueError(f"{path}: invalid pressure value {field!r}") from error
            if not {"avg10", "avg60", "avg300", "total"} <= metrics.keys():
                raise ValueError(f"{path}: incomplete pressure data for {level}")
            pressure[f"{resource}_{level}"] = metrics
    return pressure


def _read_process_counters(pid: int, proc_root: Path) -> dict[str, int]:
    process_root = proc_root / str(pid)
    stat = (process_root / "stat").read_text(encoding="utf-8")
    command_end = stat.rfind(")")
    if command_end < 0:
        raise ValueError(f"invalid /proc/{pid}/stat: missing command terminator")
    fields = stat[command_end + 1 :].split()
    if len(fields) < 22:
        raise ValueError(f"invalid /proc/{pid}/stat: expected at least 22 fields after command")

    status: dict[str, int] = {}
    with (process_root / "status").open(encoding="utf-8") as source:
        for line in source:
            key, separator, value = line.partition(":")
            if separator and key in {
                "voluntary_ctxt_switches",
                "nonvoluntary_ctxt_switches",
            }:
                status[key] = int(value.strip())
    required = {"voluntary_ctxt_switches", "nonvoluntary_ctxt_switches"}
    missing = required - status.keys()
    if missing:
        raise ValueError(f"/proc/{pid}/status is missing counters: {', '.join(sorted(missing))}")

    scheduler_totals = [0, 0, 0]
    scheduler_sample_count = 0
    task_root = process_root / "task"
    try:
        scheduler_paths = [task / "schedstat" for task in task_root.iterdir()]
    except FileNotFoundError:
        scheduler_paths = [process_root / "schedstat"]
    for scheduler_path in scheduler_paths:
        try:
            scheduler_fields = scheduler_path.read_text(encoding="ascii").split()
        except FileNotFoundError:
            continue
        if len(scheduler_fields) < 3:
            raise ValueError(f"{scheduler_path}: expected three scheduler counters")
        for index in range(3):
            scheduler_totals[index] += int(scheduler_fields[index])
        scheduler_sample_count += 1

    return {
        "cpu_ticks": int(fields[11]) + int(fields[12]),
        "virtual_memory_bytes": int(fields[20]),
        "resident_memory_pages": int(fields[21]),
        "voluntary_context_switches": status["voluntary_ctxt_switches"],
        "involuntary_context_switches": status["nonvoluntary_ctxt_switches"],
        "scheduler_stats_available": int(scheduler_sample_count > 0),
        "scheduler_runtime_ns": scheduler_totals[0],
        "scheduler_wait_ns": scheduler_totals[1],
        "scheduler_timeslices": scheduler_totals[2],
    }


class ProcTelemetrySampler:
    """Sample process and system counters while the experiment load is running."""

    def __init__(self, pid: int, interval_seconds: float = 1.0, proc_root: Path = Path("/proc")):
        if interval_seconds <= 0:
            raise ValueError("telemetry sample interval must be positive")
        self._pid = pid
        self._interval = interval_seconds
        self._proc_root = proc_root
        self._previous = self._read_snapshot()
        self._start_snapshot = self._previous
        self._previous_pressure = _read_pressure(proc_root)
        self._started = time.monotonic()
        self._previous_time = self._started
        self._samples: list[dict[str, int | float]] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._error: Exception | None = None
        self._result: dict[str, object] | None = None

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("telemetry sampler has already been started")
        self._thread = threading.Thread(target=self._sample_loop, daemon=True)
        self._thread.start()

    def _read_snapshot(self) -> dict[str, dict[str, int]]:
        return {
            "system": _read_system_counters(self._proc_root),
            "process": _read_process_counters(self._pid, self._proc_root),
        }

    def _sample_loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self._record_sample()
            except (OSError, ValueError) as error:
                self._error = error
                self._stop.set()
                return

    def _record_sample(self) -> None:
        now = time.monotonic()
        try:
            current = self._read_snapshot()
            process_alive = True
        except FileNotFoundError:
            current = {
                "system": _read_system_counters(self._proc_root),
                "process": self._previous["process"],
            }
            process_alive = False
        elapsed = now - self._previous_time
        system_delta = current["system"]["cpu_total"] - self._previous["system"]["cpu_total"]
        idle_delta = current["system"]["cpu_idle"] - self._previous["system"]["cpu_idle"]
        process_ticks = current["process"]["cpu_ticks"] - self._previous["process"]["cpu_ticks"]
        clock_ticks = os.sysconf("SC_CLK_TCK")
        previous_process = self._previous["process"]
        current_process = current["process"]
        scheduler_available = bool(
            current_process["scheduler_stats_available"]
            and previous_process["scheduler_stats_available"]
        )
        scheduler_runtime_delta = (
            current_process["scheduler_runtime_ns"] - previous_process["scheduler_runtime_ns"]
            if scheduler_available else None
        )
        scheduler_wait_delta = (
            current_process["scheduler_wait_ns"] - previous_process["scheduler_wait_ns"]
            if scheduler_available else None
        )
        sample: dict[str, int | float | str | bool | None] = {
            "elapsed_seconds": now - self._started,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "process_alive": process_alive,
            "scheduler_stats_available": scheduler_available,
            "scheduler_runtime_ns_delta": scheduler_runtime_delta,
            "scheduler_wait_ns_delta": scheduler_wait_delta,
            "scheduler_wait_percent_of_one_cpu": (
                scheduler_wait_delta / (elapsed * 10_000_000)
                if scheduler_wait_delta is not None and elapsed > 0 else None
            ),
            "scheduler_timeslices_delta": (
                current_process["scheduler_timeslices"]
                - previous_process["scheduler_timeslices"]
                if scheduler_available else None
            ),
            "process_cpu_percent": process_ticks / clock_ticks / elapsed * 100 if elapsed else 0.0,
            "system_cpu_percent": (
                max(0, system_delta - idle_delta) / system_delta * 100 if system_delta > 0 else 0.0
            ),
            "process_voluntary_context_switches_delta": (
                current["process"]["voluntary_context_switches"]
                - self._previous["process"]["voluntary_context_switches"]
            ),
            "process_involuntary_context_switches_delta": (
                current["process"]["involuntary_context_switches"]
                - self._previous["process"]["involuntary_context_switches"]
            ),
            "system_context_switches_delta": (
                current["system"]["context_switches"]
                - self._previous["system"]["context_switches"]
            ),
            "process_voluntary_context_switches": current["process"][
                "voluntary_context_switches"
            ],
            "process_involuntary_context_switches": current["process"][
                "involuntary_context_switches"
            ],
            "system_context_switches": current["system"]["context_switches"],
            "system_interrupts": current["system"]["interrupts"],
            "process_resident_memory_bytes": (
                current["process"]["resident_memory_pages"] * os.sysconf("SC_PAGE_SIZE")
            ),
            "process_virtual_memory_bytes": current["process"]["virtual_memory_bytes"],
        }
        current_pressure = _read_pressure(self._proc_root)
        for key, metrics in current_pressure.items():
            previous_metrics = self._previous_pressure.get(key)
            for average in ("avg10", "avg60", "avg300"):
                sample[f"psi_{key}_{average}"] = float(metrics[average])
            if previous_metrics is not None:
                stalled_us = int(metrics["total"]) - int(previous_metrics["total"])
                if stalled_us < 0:
                    raise ValueError(f"/proc/pressure/{key}: total stall time decreased")
                sample[f"psi_{key}_stall_percent"] = (
                    stalled_us / (elapsed * 10_000) if elapsed > 0 else 0.0
                )
        self._samples.append(sample)
        self._previous = current
        self._previous_pressure = current_pressure
        self._previous_time = now

    def stop(self) -> dict[str, object]:
        if self._thread is None:
            raise RuntimeError("telemetry sampler has not been started")
        if self._result is not None:
            return self._result
        self._stop.set()
        self._thread.join()
        if self._error is not None:
            raise RuntimeError(f"failed to sample process/system telemetry: {self._error}") from (
                self._error
            )
        self._record_sample()

        last = self._samples[-1]
        process_cpu = [float(sample["process_cpu_percent"]) for sample in self._samples]
        system_cpu = [float(sample["system_cpu_percent"]) for sample in self._samples]
        self._result = {
            "scope": "server_ready_through_load_completion",
            "sampling_interval_seconds": self._interval,
            "sample_count": len(self._samples),
            "duration_seconds": time.monotonic() - self._started,
            "process_cpu_percent": {
                "mean": statistics.fmean(process_cpu),
                "max": max(process_cpu),
                "normalization": "100 percent equals one logical CPU; values may exceed 100",
            },
            "system_cpu_percent": {
                "mean": statistics.fmean(system_cpu),
                "max": max(system_cpu),
                "normalization": "percentage of total system CPU capacity",
            },
            "pressure": {
                "available": any(
                    key.startswith("psi_") for sample in self._samples for key in sample
                ),
                "sampled_metrics": sorted(
                    {
                        key
                        for sample in self._samples
                        for key in sample
                        if key.startswith("psi_")
                    }
                ),
                "scope": "guest /proc/pressure during server_ready_through_load_completion",
            },
            "scheduler": {
                "available": any(
                    bool(sample["scheduler_stats_available"]) for sample in self._samples
                ),
                "source": "sum of per-thread /proc/<pid>/task/*/schedstat counters",
            },
            "context_switches": {
                "process_voluntary": last["process_voluntary_context_switches"]
                - self._start_snapshot["process"]["voluntary_context_switches"],
                "process_involuntary": last["process_involuntary_context_switches"]
                - self._start_snapshot["process"]["involuntary_context_switches"],
                "system": last["system_context_switches"]
                - self._start_snapshot["system"]["context_switches"],
            },
            "system_interrupts": last["system_interrupts"]
            - self._start_snapshot["system"]["interrupts"],
            "process_resident_memory_bytes": {
                "start": (
                    self._start_snapshot["process"]["resident_memory_pages"]
                    * os.sysconf("SC_PAGE_SIZE")
                ),
                "end": int(last["process_resident_memory_bytes"]),
                "max_sampled": max(
                    int(sample["process_resident_memory_bytes"]) for sample in self._samples
                ),
            },
            "process_virtual_memory_bytes": {
                "start": self._start_snapshot["process"]["virtual_memory_bytes"],
                "end": int(last["process_virtual_memory_bytes"]),
                "max_sampled": max(
                    int(sample["process_virtual_memory_bytes"]) for sample in self._samples
                ),
            },
            "samples": self._samples,
        }
        return self._result


class WindowsHostTelemetrySampler:
    """Collect synchronized host CPU, disk, and WSL VM counters through PowerShell."""

    def __init__(self, output_path: Path, log_path: Path, duration_seconds: int):
        if duration_seconds <= 0:
            raise ValueError("Windows host telemetry duration must be positive")
        self._output_path = output_path
        self._log_path = log_path
        self._duration_seconds = duration_seconds
        self._process: subprocess.Popen[bytes] | None = None
        self._output = None
        self._log = None
        self._result: dict[str, object] | None = None

    def start(self) -> None:
        if self._process is not None:
            raise RuntimeError("Windows host telemetry sampler has already been started")
        powershell = shutil.which("powershell.exe")
        if powershell is None:
            wsl_powershell = Path(
                "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
            )
            if wsl_powershell.is_file():
                powershell = str(wsl_powershell)
        if powershell is None:
            raise FileNotFoundError(
                "Windows host telemetry requires powershell.exe to be available through WSL"
            )
        script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
$OutputEncoding = [Console]::OutputEncoding
$deadline = [DateTime]::UtcNow.AddSeconds(__DURATION__)
$nextSample = [DateTime]::UtcNow
while ([DateTime]::UtcNow -lt $deadline) {
    $cpu = Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor |
        Where-Object { $_.Name -eq '_Total' } | Select-Object -First 1
    $disk = Get-CimInstance Win32_PerfFormattedData_PerfDisk_PhysicalDisk |
        Where-Object { $_.Name -eq '_Total' } | Select-Object -First 1
    $vms = @(Get-CimInstance Win32_PerfFormattedData_PerfProc_Process |
        Where-Object { $_.Name -match '^(vmmemWSL|vmmem)(#\d+)?$' } |
        ForEach-Object {
            [pscustomobject]@{
                name = $_.Name
                cpu_percent = [double]$_.PercentProcessorTime
                working_set_private_bytes = [long]$_.WorkingSetPrivate
            }
        })
    if ($null -eq $cpu -or $null -eq $disk -or $vms.Count -eq 0) {
        throw 'Windows CPU, physical disk, or VmmemWSL counters are unavailable'
    }
    [pscustomobject]@{
        timestamp_utc = [DateTime]::UtcNow.ToString('o')
        host_cpu_percent = [double]$cpu.PercentProcessorTime
        host_disk_bytes_per_second = [double]$disk.DiskBytesPersec
        wsl_vm_processes = $vms
    } | ConvertTo-Json -Compress -Depth 4
    $nextSample = $nextSample.AddSeconds(1)
    $sleepMilliseconds = [int][Math]::Ceiling(($nextSample - [DateTime]::UtcNow).TotalMilliseconds)
    if ($sleepMilliseconds -gt 0) {
        Start-Sleep -Milliseconds $sleepMilliseconds
    } else {
        $nextSample = [DateTime]::UtcNow
    }
}
""".replace("__DURATION__", str(self._duration_seconds))
        self._output = self._output_path.open("w", encoding="utf-8")
        self._log = self._log_path.open("w", encoding="utf-8")
        try:
            self._process = subprocess.Popen(
                [powershell, "-NoProfile", "-NonInteractive", "-Command", script],
                stdout=self._output,
                stderr=self._log,
            )
        except BaseException:
            self._output.close()
            self._log.close()
            self._output = None
            self._log = None
            raise

    def stop(self) -> dict[str, object]:
        if self._process is None:
            raise RuntimeError("Windows host telemetry sampler has not been started")
        if self._result is not None:
            return self._result
        try:
            try:
                return_code = self._process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self._process.terminate()
                try:
                    return_code = self._process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                    return_code = self._process.wait()
                raise RuntimeError(
                    "Windows host telemetry sampler exceeded its planned duration"
                )
        finally:
            if self._output is not None:
                self._output.close()
                self._output = None
            if self._log is not None:
                self._log.close()
                self._log = None
        if return_code != 0:
            error = self._log_path.read_text(encoding="utf-8", errors="replace").strip()
            raise RuntimeError(
                f"Windows host telemetry exited with status {return_code}: {error}"
            )

        samples = []
        with self._output_path.open(encoding="utf-8") as source:
            for line_number, line in enumerate(source, start=1):
                try:
                    sample = json.loads(line)
                except json.JSONDecodeError as error:
                    raise ValueError(
                        f"invalid Windows host telemetry JSON on line {line_number}"
                    ) from error
                if not isinstance(sample, dict) or not {
                    "timestamp_utc",
                    "host_cpu_percent",
                    "host_disk_bytes_per_second",
                    "wsl_vm_processes",
                } <= sample.keys():
                    raise ValueError(
                        f"incomplete Windows host telemetry sample on line {line_number}"
                    )
                samples.append(sample)
        if not samples:
            raise ValueError("Windows host telemetry did not produce any samples")
        sample_times = [
            datetime.fromisoformat(sample["timestamp_utc"].replace("Z", "+00:00"))
            for sample in samples
        ]
        intervals = [
            (later - earlier).total_seconds()
            for earlier, later in zip(sample_times, sample_times[1:])
        ]
        self._result = {
            "scope": "server_ready_through_load_completion_and_collection_margin",
            "target_sampling_interval_seconds": 1,
            "observed_sampling_interval_seconds": {
                "mean": statistics.fmean(intervals) if intervals else None,
                "max": max(intervals) if intervals else None,
            },
            "sample_count": len(samples),
            "samples": samples,
            "raw_samples": str(self._output_path),
            "collector_log": str(self._log_path),
        }
        return self._result


def _interface_ipv4(name: str) -> str | None:
    request = struct.pack("256s", name.encode("utf-8")[:15])
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        result = fcntl.ioctl(sock.fileno(), 0x8915, request)
    return socket.inet_ntoa(result[20:24])


def collect_environment(host: str, xdp_interface: str | None = None) -> dict[str, object]:
    kernel_release = platform.release()
    kernel_version = platform.version()
    release_lower = kernel_release.lower()
    dmi_values = []
    for path in ("/sys/class/dmi/id/sys_vendor", "/sys/class/dmi/id/product_name"):
        try:
            dmi_values.append(Path(path).read_text(encoding="utf-8").strip())
        except OSError:
            continue
    try:
        cpu_info = Path("/proc/cpuinfo").read_text(encoding="utf-8")
    except OSError as error:
        raise RuntimeError(f"cannot read CPU information from /proc/cpuinfo: {error}") from error
    cpu_model = None
    for line in cpu_info.splitlines():
        key, separator, value = line.partition(":")
        if separator and key.strip() in {"model name", "Hardware"}:
            cpu_model = value.strip()
            break
    if cpu_model is None:
        cpu_model = platform.processor() or None
    cpuinfo_lower = cpu_info.lower()
    dmi_lower = " ".join(dmi_values).lower()
    cgroup = Path("/proc/1/cgroup")
    try:
        cgroup_text = cgroup.read_text(encoding="utf-8")
    except OSError:
        cgroup_text = ""
    if "microsoft" in release_lower or "wsl" in release_lower:
        environment = "WSL2"
    elif Path("/.dockerenv").exists() or any(
        marker in cgroup_text.lower() for marker in ("docker", "containerd", "kubepods")
    ):
        environment = "container"
    elif "hypervisor" in cpuinfo_lower or any(
        marker in dmi_lower for marker in ("virtual", "kvm", "vmware", "qemu", "hyper-v", "xen")
    ):
        environment = "VM"
    else:
        environment = "bare-metal"

    selected_interface = xdp_interface
    selection_method = "xdp_configuration" if xdp_interface else "route_to_load_generator"
    local_address = None
    interface_error = None
    if not selected_interface:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((host, 9))
                local_address = sock.getsockname()[0]
            if local_address.startswith("127.") and "lo" in {
                name for _, name in socket.if_nameindex()
            }:
                selected_interface = "lo"
            else:
                for _, name in socket.if_nameindex():
                    if _interface_ipv4(name) == local_address:
                        selected_interface = name
                        break
                if selected_interface is None:
                    interface_error = f"no interface found for local address {local_address}"
        except OSError as error:
            interface_error = str(error)

    interfaces = []
    for _, name in socket.if_nameindex():
        item: dict[str, object] = {"name": name}
        try:
            item["ipv4_address"] = _interface_ipv4(name)
        except OSError as error:
            item["ipv4_error"] = str(error)
        mtu_path = Path("/sys/class/net") / name / "mtu"
        try:
            item["mtu"] = int(mtu_path.read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            item["mtu"] = None
        interfaces.append(item)

    memory: dict[str, object] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition(":")
            if separator and key in {"MemTotal", "MemAvailable"}:
                memory[f"{key.lower()}_bytes"] = int(value.split()[0]) * 1024
    except OSError as error:
        memory["error"] = str(error)

    return {
        "captured_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "platform": platform.platform(),
        "kernel": {"release": kernel_release, "version": kernel_version},
        "execution_environment": environment,
        "cpu": {
            "model": cpu_model,
            "logical_count": os.cpu_count(),
            "dmi": dmi_values,
        },
        "memory": memory,
        "network": {
            "selected_interface": selected_interface,
            "selection_method": selection_method,
            "local_address_for_load_generator": local_address,
            "selection_error": interface_error,
            "interfaces": interfaces,
        },
    }
