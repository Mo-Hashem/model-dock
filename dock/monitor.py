"""Machine resource sampling and per-run usage attribution."""

from __future__ import annotations

import csv
import ctypes
import ctypes.wintypes as wt
import io
import os
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable

from .probes import collect_run_probes

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
CREATE_NO_WINDOW = 0x08000000

# ---------------------------------------------------------------------------
# Win32 bindings


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wt.DWORD),
        ("dwMemoryLoad", wt.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_psapi = ctypes.WinDLL("psapi")

_k32.GetSystemTimes.argtypes = [ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME)]
_k32.GetSystemTimes.restype = wt.BOOL
_k32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
_k32.GlobalMemoryStatusEx.restype = wt.BOOL
_k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_k32.OpenProcess.restype = wt.HANDLE
_k32.CloseHandle.argtypes = [wt.HANDLE]
_k32.CloseHandle.restype = wt.BOOL
_k32.GetProcessTimes.argtypes = [
    wt.HANDLE,
    ctypes.POINTER(_FILETIME),
    ctypes.POINTER(_FILETIME),
    ctypes.POINTER(_FILETIME),
    ctypes.POINTER(_FILETIME),
]
_k32.GetProcessTimes.restype = wt.BOOL
_psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESS_MEMORY_COUNTERS), wt.DWORD]
_psapi.GetProcessMemoryInfo.restype = wt.BOOL


def _ft_to_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def read_cpu_times() -> tuple[int, int, int] | None:
    idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
    if not _k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return None
    return _ft_to_int(idle), _ft_to_int(kernel), _ft_to_int(user)


def cpu_percent(prev: tuple[int, int, int] | None, curr: tuple[int, int, int] | None) -> float | None:
    if prev is None or curr is None:
        return None
    idle_d = curr[0] - prev[0]
    kernel_d = curr[1] - prev[1]
    user_d = curr[2] - prev[2]
    total = kernel_d + user_d
    if total <= 0:
        return None
    busy = total - idle_d
    return round(min(100.0, max(0.0, busy * 100.0 / total)), 1)


def read_memory() -> dict[str, Any]:
    status = _MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(status)
    if not _k32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return {"ramUsedBytes": None, "ramTotalBytes": None, "ramPct": None}
    total = int(status.ullTotalPhys)
    used = total - int(status.ullAvailPhys)
    return {
        "ramUsedBytes": used,
        "ramTotalBytes": total,
        "ramPct": round(used * 100.0 / total, 1) if total else None,
    }


def process_usage(pid: int) -> tuple[int, int]:
    """Return (cpu time in 100ns units, private bytes) for one PID."""
    handle = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return 0, 0
    try:
        creation, exit_t, kernel, user = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
        cpu = 0
        if _k32.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exit_t), ctypes.byref(kernel), ctypes.byref(user)
        ):
            cpu = _ft_to_int(kernel) + _ft_to_int(user)
        mem = 0
        counters = _PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        if _psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            mem = int(counters.PrivateUsage)
        return cpu, mem
    finally:
        _k32.CloseHandle(handle)


# ---------------------------------------------------------------------------
# NVIDIA telemetry


def _to_float(value: str | None) -> float | None:
    if value is None:
        return None
    text = value.strip()
    if not text or "N/A" in text or "Not Supported" in text or "[" in text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_gpu_csv(text: str) -> list[dict[str, Any]]:
    gpus: list[dict[str, Any]] = []
    reader = csv.reader(io.StringIO(text), skipinitialspace=True)
    for row in reader:
        if len(row) < 6:
            continue
        try:
            index = int(row[0].strip())
        except ValueError:
            continue
        name = row[1].strip()
        util = _to_float(row[2])
        used = _to_float(row[3])
        total = _to_float(row[4])
        temp = _to_float(row[5])
        used_pct = None
        if used is not None and total is not None and total > 0:
            used_pct = round(used * 100.0 / total, 1)
        gpus.append(
            {
                "index": index,
                "name": name,
                "utilPct": round(util, 1) if util is not None else None,
                "memUsedMb": round(used, 1) if used is not None else None,
                "memTotalMb": round(total, 1) if total is not None else None,
                "memUsedPct": used_pct,
                "tempC": round(temp, 1) if temp is not None else None,
            }
        )
    return gpus


def query_nvidia_gpus(nvidia_smi: str, timeout: float = 2.0) -> tuple[list[dict[str, Any]], str | None]:
    cmd = [
        nvidia_smi,
        "--query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu",
        "--format=csv,noheader,nounits",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except FileNotFoundError:
        return [], "nvidia-smi not found"
    except subprocess.TimeoutExpired:
        return [], "nvidia-smi timed out"
    except OSError as exc:
        return [], f"nvidia-smi error: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        msg = detail[-1][:160] if detail else f"exit code {proc.returncode}"
        return [], f"nvidia-smi failed: {msg}"
    gpus = parse_gpu_csv(proc.stdout)
    if not gpus:
        return [], "No NVIDIA GPU reported"
    return gpus, None


def gpus_over_threshold(gpus: list[dict[str, Any]], threshold_pct: int | None) -> list[dict[str, Any]]:
    if not threshold_pct or threshold_pct <= 0:
        return []
    hot: list[dict[str, Any]] = []
    for gpu in gpus or []:
        pct = gpu.get("memUsedPct")
        if pct is not None and pct >= threshold_pct:
            hot.append(gpu)
    return hot


# ---------------------------------------------------------------------------
# Monitor


class SystemMonitor:
    """Samples CPU/RAM, optional NVIDIA GPU telemetry and per-run usage.

    Sampling only runs while a client has touched the API recently. The sampler
    caches its latest snapshot; request handlers never block on GPU queries
    (except the explicit, cached VRAM check right before launching a script).
    """

    def __init__(
        self,
        procs: Any,
        interval: float = 2.0,
        gpu_provider: Callable[[], tuple[list[dict[str, Any]], str | None]] | None = None,
        gpu_interval: float | None = None,
        idle_timeout: float = 15.0,
    ):
        self.procs = procs
        self.interval = max(1.0, float(interval))
        self.gpu_interval = max(3.0, float(gpu_interval if gpu_interval is not None else self.interval))
        self.idle_timeout = float(idle_timeout)
        self._gpu_provider = gpu_provider
        self._nvidia_smi = None if gpu_provider is not None else shutil.which("nvidia-smi")

        self._lock = threading.RLock()
        self._gpu_lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None

        self._last_touch = 0.0
        self._next_due = 0.0
        self._cpu_prev: tuple[int, int, int] | None = None
        self._cpu_pct: float | None = None
        self._memory: dict[str, Any] = {"ramUsedBytes": None, "ramTotalBytes": None, "ramPct": None}
        self._gpus: list[dict[str, Any]] = []
        self._gpu_checked = False
        self._gpu_error: str | None = None
        self._last_gpu_mono = 0.0
        self._ts = 0.0
        self._per_run: dict[str, dict[str, Any]] = {}
        self._probes: dict[str, dict[str, Any]] = {}
        self._prev_proc_cpu: dict[str, dict[str, Any]] = {}

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._loop, name="dock-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)

    def touch(self) -> None:
        self._last_touch = time.monotonic()

    # -- GPU ---------------------------------------------------------------

    def _query_gpus(self) -> tuple[list[dict[str, Any]], str | None]:
        if self._gpu_provider is not None:
            try:
                return self._gpu_provider()
            except Exception as exc:  # noqa: BLE001
                return [], f"GPU telemetry error: {exc}"
        if not self._nvidia_smi:
            return [], "nvidia-smi not found"
        return query_nvidia_gpus(self._nvidia_smi)

    def _refresh_gpu(self, force: bool = False) -> None:
        with self._gpu_lock:
            with self._lock:
                age = time.monotonic() - self._last_gpu_mono
                if not force and self._gpu_checked and age < self.gpu_interval:
                    return
            gpus, error = self._query_gpus()
            with self._lock:
                self._gpus = gpus
                self._gpu_error = error
                self._gpu_checked = True
                self._last_gpu_mono = time.monotonic()

    def vram_for_launch(self, max_age: float = 1.5) -> tuple[list[dict[str, Any]], str | None]:
        """Return fresh GPU telemetry for a launch-time VRAM check."""
        with self._lock:
            fresh = self._gpu_checked and (time.monotonic() - self._last_gpu_mono) <= max_age
        if not fresh:
            self._refresh_gpu(force=False)
        with self._lock:
            return [dict(g) for g in self._gpus], self._gpu_error

    # -- sampling ----------------------------------------------------------

    def _loop(self) -> None:
        while not self._stop_evt.is_set():
            now = time.monotonic()
            active = (now - self._last_touch) <= self.idle_timeout
            if not active:
                with self._lock:
                    if self._cpu_prev is not None or self._prev_proc_cpu:
                        self._cpu_prev = None
                        self._cpu_pct = None
                        self._prev_proc_cpu = {}
                    self._next_due = 0.0
                self._stop_evt.wait(0.25)
                continue

            if now >= self._next_due:
                try:
                    cpu = self._sample_once(now)
                    delay = 0.6 if cpu is None else self.interval
                except Exception as exc:  # noqa: BLE001 - keep the monitor alive
                    print(f"[model-dock] monitor error: {exc}", file=sys.stderr)
                    delay = self.interval
                self._next_due = time.monotonic() + delay
            wait_for = max(0.05, min(self._next_due - time.monotonic(), 0.25))
            self._stop_evt.wait(wait_for)

    def _sample_once(self, now_mono: float) -> float | None:
        # CPU
        curr_cpu = read_cpu_times()
        with self._lock:
            prev = self._cpu_prev
            pct = cpu_percent(prev, curr_cpu)
            self._cpu_prev = curr_cpu
            self._cpu_pct = pct
            cpu_for_delay = pct

        # RAM
        memory = read_memory()

        # GPU (every gpu_interval while viewers are active)
        self._refresh_gpu(force=False)

        # Active jobs -> per-run stats + port/readiness probes
        jobs = self.procs.active_job_info()
        per_run = self._sample_per_run(jobs, now_mono)
        try:
            probes = collect_run_probes(jobs)
        except Exception as exc:  # noqa: BLE001
            print(f"[model-dock] probe error: {exc}", file=sys.stderr)
            probes = {}

        with self._lock:
            self._memory = memory
            self._per_run = per_run
            self._probes = probes
            self._ts = time.time()
        return cpu_for_delay

    def _sample_per_run(self, jobs: dict[str, dict[str, Any]], now_mono: float) -> dict[str, dict[str, Any]]:
        cpu_count = os.cpu_count() or 1
        result: dict[str, dict[str, Any]] = {}
        new_prev: dict[str, dict[str, Any]] = {}
        for sid, info in jobs.items():
            total_cpu = 0
            total_mem = 0
            for pid in info.get("pids", []):
                cpu, mem = process_usage(pid)
                total_cpu += cpu
                total_mem += mem
            prev = self._prev_proc_cpu.get(sid)
            cpu_pct: float | None = None
            if prev and prev.get("runId") == info.get("runId") and now_mono > prev.get("mono", 0):
                elapsed = now_mono - prev["mono"]
                delta_cpu = max(0, total_cpu - prev["cpu"])
                cpu_pct = round(min(100.0, (delta_cpu / 1e7) / elapsed / cpu_count * 100.0), 1)
            new_prev[sid] = {"runId": info.get("runId"), "cpu": total_cpu, "mono": now_mono}
            result[sid] = {
                "runId": info.get("runId"),
                "cpuPct": cpu_pct,
                "ramMb": round(total_mem / (1024 * 1024), 1),
                "processCount": len(info.get("pids", [])),
            }
        with self._lock:
            self._prev_proc_cpu = new_prev
        return result

    # -- snapshot ----------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            gpus = [dict(g) for g in self._gpus]
            gpu_error = self._gpu_error
            if gpus:
                note = None
            elif not self._gpu_checked:
                note = "Waiting for GPU telemetry…"
            else:
                note = gpu_error or "GPU telemetry unavailable"
            return {
                "ts": self._ts,
                "cpuPct": self._cpu_pct,
                "ramUsedBytes": self._memory.get("ramUsedBytes"),
                "ramTotalBytes": self._memory.get("ramTotalBytes"),
                "ramPct": self._memory.get("ramPct"),
                "gpus": gpus,
                "gpuAvailable": bool(gpus),
                "gpuNote": note,
                "perRun": {sid: dict(v) for sid, v in self._per_run.items()},
                "probes": {sid: dict(v) for sid, v in self._probes.items()},
            }
