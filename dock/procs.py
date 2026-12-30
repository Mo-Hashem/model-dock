"""Windows process supervision for launcher scripts.

Each launch gets a Job Object (KILL_ON_JOB_CLOSE). The job is the source of truth
for liveness, so a launcher that spawns children with `start` is still tracked
and Stop terminates the entire tree.
"""

from __future__ import annotations

import codecs
import collections
import ctypes
import ctypes.wintypes as wt
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Win32 Job Object bindings


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wt.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wt.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wt.DWORD),
        ("SchedulingClass", wt.DWORD),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_longlong),
        ("TotalKernelTime", ctypes.c_longlong),
        ("ThisPeriodTotalUserTime", ctypes.c_longlong),
        ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
        ("TotalPageFaultCount", wt.DWORD),
        ("TotalProcesses", wt.DWORD),
        ("ActiveProcesses", wt.DWORD),
        ("TotalTerminatedProcesses", wt.DWORD),
    ]


_MAX_JOB_PIDS = 1024

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_ASSIGN_ACCESS = PROCESS_SET_QUOTA | PROCESS_TERMINATE
_PROCESS_ALL_ACCESS = 0x1FFFFF
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _JOBOBJECT_BASIC_PROCESS_ID_LIST(ctypes.Structure):
    _fields_ = [
        ("NumberOfAssignedProcesses", wt.DWORD),
        ("NumberOfProcessIdsInList", wt.DWORD),
        ("ProcessIdList", ctypes.c_size_t * _MAX_JOB_PIDS),
    ]


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ntdll = ctypes.WinDLL("ntdll")

_kernel32.CreateJobObjectW.argtypes = [wt.LPVOID, wt.LPCWSTR]
_kernel32.CreateJobObjectW.restype = wt.HANDLE
_kernel32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
_kernel32.SetInformationJobObject.restype = wt.BOOL
_kernel32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
_kernel32.AssignProcessToJobObject.restype = wt.BOOL
_kernel32.TerminateJobObject.argtypes = [wt.HANDLE, wt.UINT]
_kernel32.TerminateJobObject.restype = wt.BOOL
_kernel32.QueryInformationJobObject.argtypes = [
    wt.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wt.DWORD,
    ctypes.POINTER(wt.DWORD),
]
_kernel32.QueryInformationJobObject.restype = wt.BOOL
_kernel32.CloseHandle.argtypes = [wt.HANDLE]
_kernel32.CloseHandle.restype = wt.BOOL
_kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
_kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
_kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_kernel32.Process32FirstW.restype = wt.BOOL
_kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_kernel32.Process32NextW.restype = wt.BOOL
_kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_kernel32.OpenProcess.restype = wt.HANDLE
_kernel32.GetProcessTimes.argtypes = [
    wt.HANDLE,
    ctypes.POINTER(_FILETIME),
    ctypes.POINTER(_FILETIME),
    ctypes.POINTER(_FILETIME),
    ctypes.POINTER(_FILETIME),
]
_kernel32.GetProcessTimes.restype = wt.BOOL
_kernel32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
_kernel32.TerminateProcess.restype = wt.BOOL
_ntdll.NtResumeProcess.argtypes = [wt.HANDLE]
_ntdll.NtResumeProcess.restype = ctypes.c_long

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JobObjectBasicAccountingInformation = 1
_JobObjectBasicProcessIdList = 3
_JobObjectExtendedLimitInformation = 9

CREATE_SUSPENDED = 0x00000004
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000


# ---------------------------------------------------------------------------
# Process tree helpers
#
# A Job Object is the primary containment mechanism, and every normal child
# inherits membership. A few launchers still escape it - notably the Windows
# Store "App Execution Alias" for python.exe, which starts python3.12.exe
# outside the parent's job (and in a job of its own, so it cannot be moved
# into our primary job). To keep stop, abrupt-exit containment, telemetry and
# port detection correct we follow parent -> child links for the job's
# processes and move escaped descendants into a per-run secondary "jail" job
# that also has KILL_ON_JOB_CLOSE. When Model Dock dies - even killed from
# Task Manager - both job handles close and every managed process is killed.


def snapshot_processes() -> dict[int, int]:
    """Best-effort {pid: parent_pid} map of running processes."""
    snap = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE_VALUE:
        return {}
    result: dict[int, int] = {}
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if not _kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return result
        while True:
            result[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            if not _kernel32.Process32NextW(snap, ctypes.byref(entry)):
                break
    finally:
        _kernel32.CloseHandle(snap)
    return result


_FILETIME_EPOCH_DELTA = 11644473600  # seconds between 1601-01-01 and 1970-01-01
_NOT_BEFORE_MARGIN = 10_000_000  # one second, in 100ns FILETIME units


def _not_before(started_at: float) -> int:
    """FILETIME threshold: only processes created at/after this are run members."""
    return int((float(started_at) + _FILETIME_EPOCH_DELTA) * 10_000_000) - _NOT_BEFORE_MARGIN

# ---------------------------------------------------------------------------
# Logging helpers

_ANSI_RE = re.compile(
    r"\x1B(?:\][^\x07]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])"
)
_ANSI_SGR_EXACT_RE = re.compile(r"^\x1B\[[0-9;]*m$")


def _keep_sgr_only(match: re.Match[str]) -> str:
    seq = match.group(0)
    return seq if _ANSI_SGR_EXACT_RE.match(seq) else ""

LOG_MAX_LINES = 2000
LOG_MAX_BYTES = 256 * 1024


class LogBuffer:
    """Thread-safe, bounded line buffer with sequence numbers for incremental reads."""

    def __init__(self, max_lines: int = LOG_MAX_LINES, max_bytes: int = LOG_MAX_BYTES):
        self._lock = threading.Lock()
        self._lines: collections.deque[tuple[int, str]] = collections.deque()
        self._bytes = 0
        self._next_seq = 1
        self._dropped_through = 0
        self._max_lines = max_lines
        self._max_bytes = max_bytes

    def append(self, text: str) -> None:
        cost = len(text.encode("utf-8", "replace")) + 1
        with self._lock:
            self._lines.append((self._next_seq, text))
            self._next_seq += 1
            self._bytes += cost
            while self._lines and (len(self._lines) > self._max_lines or self._bytes > self._max_bytes):
                seq, old = self._lines.popleft()
                self._bytes -= len(old.encode("utf-8", "replace")) + 1
                self._dropped_through = seq

    def tail(self, after: int = 0) -> dict[str, Any]:
        try:
            after = int(after)
        except (TypeError, ValueError):
            after = 0
        if after < 0:
            after = 0
        with self._lock:
            first_seq = self._lines[0][0] if self._lines else self._next_seq
            last_seq = self._next_seq - 1
            reset = after < self._dropped_through
            if reset:
                selected = [text for _seq, text in self._lines]
            else:
                selected = [text for seq, text in self._lines if seq > after]
            return {
                "lines": selected,
                "firstSeq": first_seq,
                "lastSeq": last_seq,
                "nextSeq": self._next_seq,
                "reset": reset,
            }


def _clean_output_line(raw: str) -> str:
    line = _ANSI_RE.sub("", raw)
    if "\r" in line:
        # Progress bars use CR to overwrite the current line; keep the final state.
        parts = [part for part in line.split("\r") if part != ""]
        line = parts[-1] if parts else ""
    return line.rstrip()


def _clean_display_line(raw: str) -> str:
    # Keep ANSI SGR color/style escapes for the dashboard console; strip cursor/OSC noise.
    line = _ANSI_RE.sub(_keep_sgr_only, raw)
    if "\r" in line:
        parts = [part for part in line.split("\r") if part != ""]
        line = parts[-1] if parts else ""
    return line.rstrip()


class ProcessError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class Run:
    def __init__(
        self,
        script_id: str,
        name: str,
        filename: str,
        rel_path: str,
        log_path: str | None = None,
    ):
        self.id = uuid.uuid4().hex[:12]
        self.script_id = script_id
        self.name = name
        self.filename = filename
        self.rel_path = rel_path
        self.started_at = time.time()
        self.started_mono = time.monotonic()
        self.ended_at: float | None = None
        self.active = True
        self.stopping = False
        self.finished = False
        self.status = "running"
        self.exit_code: int | None = None
        self.stopped_by_user = False
        self.error: str | None = None
        self.proc: subprocess.Popen[bytes] | None = None
        self.hjob: int | None = None
        # Tracked PIDs -> creation time (100ns FILETIME, None if unknown). Dead
        # PIDs are retained: Toolhelp reports the *original* parent PID, so a
        # detached child can still be found through a parent that already
        # exited. Creation times guard against PID reuse.
        self.known_pids: dict[int, int | None] = {}
        # Secondary kill-on-close job holding escaped descendants, and the
        # PIDs already moved into it.
        self.hjail: int | None = None
        self.jailed_pids: set[int] = set()
        self.log = LogBuffer()
        self.log_path = log_path
        self.reader_thread: threading.Thread | None = None
        self.watcher_thread: threading.Thread | None = None
        self.finished_event = threading.Event()


class ProcessManager:
    def __init__(self, logs_dir: str | os.PathLike[str], log_buffer_lines: int = LOG_MAX_LINES, log_buffer_bytes: int = LOG_MAX_BYTES):
        self.logs_dir = Path(logs_dir)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self._log_buffer_lines = log_buffer_lines
        self._log_buffer_bytes = log_buffer_bytes
        self._lock = threading.RLock()
        self._runs: dict[str, Run] = {}
        self._active: dict[str, Run] = {}
        self._script_locks: dict[str, threading.Lock] = {}
        self._shutting_down = False
        self._prune_logs()

    # -- retention ---------------------------------------------------------

    def _prune_logs(self, max_files: int = 100, max_age_days: int = 14) -> None:
        try:
            files = sorted(
                self.logs_dir.glob("*.log"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            return
        cutoff = time.time() - max_age_days * 86400
        for index, path in enumerate(files):
            try:
                if index >= max_files or path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass

    # -- helpers -----------------------------------------------------------

    def _script_lock(self, sid: str) -> threading.Lock:
        with self._lock:
            lock = self._script_locks.get(sid)
            if lock is None:
                lock = threading.Lock()
                self._script_locks[sid] = lock
            return lock

    def _new_log_path(self, run: Run) -> str:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", Path(run.filename).stem).strip("._")[:48] or "script"
        return str(self.logs_dir / f"{stamp}_{slug}_{run.id[:8]}.log")

    @staticmethod
    def _job_active_count(hjob: int) -> int | None:
        acct = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
        ret_len = wt.DWORD(0)
        ok = _kernel32.QueryInformationJobObject(
            wt.HANDLE(hjob),
            _JobObjectBasicAccountingInformation,
            ctypes.byref(acct),
            ctypes.sizeof(acct),
            ctypes.byref(ret_len),
        )
        if not ok:
            return None
        return int(acct.ActiveProcesses)

    @staticmethod
    def _job_pids(hjob: int) -> list[int]:
        pid_list = _JOBOBJECT_BASIC_PROCESS_ID_LIST()
        ret_len = wt.DWORD(0)
        ok = _kernel32.QueryInformationJobObject(
            wt.HANDLE(hjob),
            _JobObjectBasicProcessIdList,
            ctypes.byref(pid_list),
            ctypes.sizeof(pid_list),
            ctypes.byref(ret_len),
        )
        if not ok:
            return []
        count = min(int(pid_list.NumberOfProcessIdsInList), _MAX_JOB_PIDS)
        return [int(pid_list.ProcessIdList[i]) for i in range(count)]

    @staticmethod
    def _create_job() -> int:
        hjob = _kernel32.CreateJobObjectW(None, None)
        if not hjob:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = _kernel32.SetInformationJobObject(
            wt.HANDLE(hjob),
            _JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            err = ctypes.get_last_error()
            _kernel32.CloseHandle(wt.HANDLE(hjob))
            raise OSError(err, "SetInformationJobObject failed")
        return int(hjob)

    @staticmethod
    def _build_command() -> str:
        comspec = os.environ.get("COMSPEC") or os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"
        )
        # The script path travels through an environment variable, so spaces,
        # ampersands, parentheses and percent signs in the path are literal.
        return f'{subprocess.list2cmdline([comspec])} /d /s /c ""%MODEL_DOCK_SCRIPT%""'

    def _public(self, run: Run) -> dict[str, Any]:
        return {
            "id": run.id,
            "scriptId": run.script_id,
            "name": run.name,
            "filename": run.filename,
            "relPath": run.rel_path,
            "active": bool(run.active),
            "stopping": bool(run.stopping),
            "status": run.status,
            "startedAt": run.started_at,
            "endedAt": run.ended_at,
            "exitCode": run.exit_code,
            "stoppedByUser": bool(run.stopped_by_user),
            "error": run.error,
        }

    # -- start / stop ------------------------------------------------------

    def start(self, script: dict[str, Any], bat_path: str) -> dict[str, Any]:
        sid = script["id"]
        lock = self._script_lock(sid)
        with lock:
            return self._start_locked(script, bat_path)

    def _start_locked(self, script: dict[str, Any], bat_path: str) -> dict[str, Any]:
        sid = script["id"]
        with self._lock:
            if self._shutting_down:
                raise ProcessError("shutting_down", "Model Dock is shutting down.")
            existing = self._active.get(sid)
            if existing is not None:
                raise ProcessError("already_running", f"{existing.name} is already running.")

        run = Run(
            sid,
            script.get("name") or script.get("filename") or sid,
            script.get("filename") or "script.bat",
            script.get("relPath") or script.get("filename") or "",
        )
        run.log = LogBuffer(self._log_buffer_lines, self._log_buffer_bytes)
        run.log_path = self._new_log_path(run)

        hjob: int | None = None
        proc: subprocess.Popen[bytes] | None = None
        try:
            hjob = self._create_job()
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env["MODEL_DOCK_SCRIPT"] = bat_path
            flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED
            proc = subprocess.Popen(
                self._build_command(),
                cwd=os.path.dirname(bat_path) or None,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                creationflags=flags,
            )
            if not _kernel32.AssignProcessToJobObject(wt.HANDLE(hjob), wt.HANDLE(int(proc._handle))):
                raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")
            status = _ntdll.NtResumeProcess(wt.HANDLE(int(proc._handle)))
            if status != 0:
                raise OSError(f"NtResumeProcess failed with NTSTATUS 0x{status & 0xFFFFFFFF:08X}")
        except Exception as exc:  # noqa: BLE001 - surface launch failures cleanly
            self._cleanup_failed_launch(proc, hjob)
            message = f"Could not launch {run.filename}: {exc}"
            run.active = False
            run.finished = True
            run.status = "failed"
            run.error = message
            run.started_at = time.time()
            run.ended_at = run.started_at
            run.log_path = None
            with self._lock:
                self._runs[sid] = run
            raise ProcessError("start_failed", message) from exc

        run.proc = proc
        run.hjob = hjob
        created = self._pid_create_time(int(proc.pid))
        run.known_pids = {int(proc.pid): created} if created is not None else {}
        run.started_at = time.time()
        run.started_mono = time.monotonic()

        run.reader_thread = threading.Thread(
            target=self._reader_loop,
            args=(run,),
            name=f"dock-log-{run.id[:6]}",
            daemon=True,
        )
        run.watcher_thread = threading.Thread(
            target=self._watcher_loop,
            args=(run,),
            name=f"dock-job-{run.id[:6]}",
            daemon=True,
        )

        with self._lock:
            shutting_down = self._shutting_down
            if not shutting_down:
                self._runs[sid] = run
                self._active[sid] = run
        if shutting_down:
            run.stopped_by_user = True
            run.error = "Model Dock is shutting down."
            self._cleanup_failed_launch(proc, hjob)
            raise ProcessError("shutting_down", "Model Dock is shutting down.")

        run.reader_thread.start()
        run.watcher_thread.start()
        with self._lock:
            return self._public(run)

    @staticmethod
    def _cleanup_failed_launch(proc: subprocess.Popen[bytes] | None, hjob: int | None) -> None:
        if hjob:
            try:
                _kernel32.TerminateJobObject(wt.HANDLE(hjob), 1)
            except Exception:
                pass
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=2.0)
            except Exception:
                pass
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass
        if hjob:
            try:
                _kernel32.CloseHandle(wt.HANDLE(hjob))
            except Exception:
                pass

    @staticmethod
    def _pid_create_time(pid: int) -> int | None:
        """Creation time of a process (100ns FILETIME), or None if unavailable."""
        handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None
        try:
            creation, exit_t, kernel, user = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
            if not _kernel32.GetProcessTimes(
                handle, ctypes.byref(creation), ctypes.byref(exit_t), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return None
            return (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
        finally:
            _kernel32.CloseHandle(handle)

    @staticmethod
    def _terminate_pid(pid: int) -> None:
        handle = _kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
        if not handle:
            return
        try:
            _kernel32.TerminateProcess(handle, 1)
        finally:
            _kernel32.CloseHandle(handle)

    def _tree_from_map(
        self,
        hjob: int | None,
        known: dict[int, int | None],
        pmap: dict[int, int],
        not_before: int,
    ) -> tuple[dict[int, int | None], set[int]]:
        """Return (known, live PIDs) using an already-taken process snapshot.

        Safety rule: only processes created at/after `not_before` (the run's
        start) can be adopted or terminated. A retained dead PID may later be
        reused as the original parent of unrelated processes (for example a
        browser); those predate the run, so the whole subtree is pruned instead
        of being adopted. PID reuse of a tracked PID is detected by creation
        time and dropped as well.
        """
        job_pids = set(self._job_pids(hjob)) if hjob is not None else set()
        live: set[int] = set()
        queue: list[int] = []
        for pid, created in list(known.items()):
            if pid in pmap:
                current = self._pid_create_time(pid)
                if current is not None:
                    if current < not_before or (created is not None and current != created):
                        del known[pid]  # unrelated older process or PID reuse
                        continue
                    live.add(pid)
                    if created is None:
                        known[pid] = current
            queue.append(pid)  # dead PIDs still work as original parents
        for pid in job_pids:
            live.add(pid)
            queue.append(pid)
            if pid not in known:
                known[pid] = self._pid_create_time(pid)

        children: dict[int, list[int]] = {}
        for pid, ppid in pmap.items():
            children.setdefault(ppid, []).append(pid)
        seen = set(queue)
        while queue:
            parent = queue.pop()
            for child in children.get(parent, []):
                if child in seen:
                    continue
                seen.add(child)
                if child in job_pids:
                    live.add(child)
                    queue.append(child)
                    continue
                current = self._pid_create_time(child)
                recorded = known.get(child)
                if current is None or current < not_before:
                    continue  # prune: never adopt old or unverifiable subtrees
                if recorded is not None and recorded != current:
                    continue  # PID reused by another process
                live.add(child)
                if child not in known:
                    known[child] = current
                queue.append(child)
        return known, live

    def _scan_tree(self, hjob: int | None, known: dict[int, int | None], not_before: int) -> tuple[dict[int, int | None], set[int], dict[int, int]]:
        """Validate tracked PIDs and return (known, live PIDs, process map)."""
        pmap = snapshot_processes()
        if not pmap:
            # Snapshot failed: fall back to what the job and previous ticks reported.
            return known, set(known), pmap
        known, live = self._tree_from_map(hjob, known, pmap, not_before)
        return known, live, pmap

    @staticmethod
    def _assign_to_job(hjob: int, pid: int) -> bool:
        """Move a running process into a job (used by the escape jail)."""
        for access in (_PROCESS_ASSIGN_ACCESS, _PROCESS_ALL_ACCESS):
            handle = _kernel32.OpenProcess(access, False, int(pid))
            if not handle:
                continue
            try:
                if _kernel32.AssignProcessToJobObject(wt.HANDLE(hjob), wt.HANDLE(handle)):
                    return True
            finally:
                _kernel32.CloseHandle(handle)
        return False

    def _terminate_known(self, known: dict[int, int | None], not_before: int) -> None:
        """Terminate the run's live tree using only PID snapshots.

        Deliberately avoids job handles here: a handle could already have been
        closed by the watcher and reused by an unrelated job. The same
        creation-time filtering as the watcher is applied, so only processes
        created during this run are ever terminated.
        """
        pmap = snapshot_processes()
        if not pmap:
            return
        _known, live = self._tree_from_map(None, dict(known), pmap, not_before)
        for pid in live:
            self._terminate_pid(pid)

    def stop(self, sid: str) -> dict[str, Any]:
        lock = self._script_lock(sid)
        with lock:
            with self._lock:
                run = self._active.get(sid)
                if run is None:
                    raise ProcessError("not_running", "This script is not running.")
                if not run.stopping:
                    run.stopping = True
                    run.stopped_by_user = True
                    run.status = "stopping"
                hjob = run.hjob
                hjail = run.hjail
                known = dict(run.known_pids)
                not_before = _not_before(run.started_at)
                # Discover the live tree BEFORE terminating the parents. The
                # watcher may not have ticked yet, so a detached child could
                # still be unknown; once cmd/alias die it can no longer be
                # found reliably. Known PIDs are retained even after exit, so
                # detached children are still found through original parents,
                # while creation-time filtering keeps unrelated processes out.
                # The snapshot and handle termination happen under the same
                # lock the watcher uses to close handles, so no handle can be
                # reused mid-check.
                known, _live, _pmap = self._scan_tree(hjob, known, not_before)
                if not run.finished:
                    run.known_pids = known
                if hjob is not None:
                    _kernel32.TerminateJobObject(wt.HANDLE(hjob), 1)
                if hjail is not None:
                    _kernel32.TerminateJobObject(wt.HANDLE(hjail), 1)

            # The watcher may discover (and jail) escaped children concurrently
            # with the first termination. Sweep the live PID set until the
            # watcher finalizes, so nothing can slip through and keep the run
            # alive - or make Stop time out.
            self._terminate_known(known, not_before)
            deadline = time.monotonic() + 10.0
            while not run.finished_event.wait(0.2):
                if time.monotonic() >= deadline:
                    break
                with self._lock:
                    known = dict(run.known_pids)
                self._terminate_known(known, not_before)
            if not run.finished_event.is_set():
                raise ProcessError("stop_timeout", "Timed out waiting for the process to stop.")
            with self._lock:
                return self._public(run)

    def stop_all(self) -> list[dict[str, Any]]:
        with self._lock:
            ids = list(self._active.keys())
        results: list[dict[str, Any]] = []
        for sid in ids:
            try:
                results.append(self.stop(sid))
            except ProcessError:
                pass
        return results

    def shutdown(self) -> None:
        with self._lock:
            self._shutting_down = True
        self.stop_all()

    # -- background threads ------------------------------------------------

    def _reader_loop(self, run: Run) -> None:
        proc = run.proc
        if proc is None or proc.stdout is None:
            return
        log_fh = None
        try:
            if run.log_path:
                try:
                    log_fh = open(run.log_path, "a", encoding="utf-8", errors="replace", newline="\n", buffering=1)
                    stamp = datetime.fromtimestamp(run.started_at).strftime("%Y-%m-%d %H:%M:%S")
                    log_fh.write(f"# Model Dock console | {run.filename} | run {run.id} | started {stamp}\n")
                    log_fh.flush()
                except OSError:
                    log_fh = None

            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            pending = ""
            fd = proc.stdout.fileno()

            def emit(raw: str) -> None:
                plain = _clean_output_line(raw)
                if not plain:
                    return
                display = _clean_display_line(raw)
                run.log.append(display)
                if log_fh is not None:
                    try:
                        log_fh.write(plain + "\n")
                    except OSError:
                        pass

            while True:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                text = decoder.decode(chunk)
                if text:
                    pending += text
                    while True:
                        idx = pending.find("\n")
                        if idx < 0:
                            break
                        raw = pending[:idx]
                        pending = pending[idx + 1 :]
                        emit(raw)
            tail = decoder.decode(b"", final=True) + pending
            if tail:
                for raw in tail.split("\n"):
                    emit(raw)
        except Exception as exc:  # keep reader failures from killing the watcher
            print(f"[model-dock] log reader error: {exc}", file=sys.stderr)
        finally:
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass
            if log_fh is not None:
                try:
                    log_fh.flush()
                    log_fh.close()
                except OSError:
                    pass

    def _watcher_loop(self, run: Run) -> None:
        try:
            while True:
                if run.finished_event.wait(0.2):
                    return
                with self._lock:
                    if run.finished:
                        return
                    hjob = run.hjob
                    known = dict(run.known_pids)
                    jailed = {p for p in run.jailed_pids}
                    stopping = run.stopping
                known, live, pmap = self._scan_tree(hjob, known, _not_before(run.started_at))
                if pmap:
                    jailed &= set(pmap.keys())
                    if live and not stopping:
                        # Processes that escaped the primary job (such as the
                        # Microsoft Store python.exe alias) are moved into this
                        # run's secondary kill-on-close job so they cannot
                        # outlive Model Dock if it is killed abruptly. Once a
                        # stop has begun we only track PIDs: stop() sweeps them
                        # directly and must not race with new jail assignments.
                        in_job = set(self._job_pids(hjob)) if hjob is not None else set()
                        escaped = [p for p in live if p not in in_job and p not in jailed]
                        if escaped:
                            with self._lock:
                                if run.hjail is None and not run.finished:
                                    try:
                                        run.hjail = self._create_job()
                                    except OSError:
                                        run.hjail = None
                                hjail = run.hjail
                            if hjail is not None:
                                for pid in escaped:
                                    if self._assign_to_job(hjail, pid):
                                        jailed.add(pid)
                    with self._lock:
                        run.known_pids = known
                        run.jailed_pids = jailed
                if live:
                    continue
                break

            rc: int | None = None
            if run.proc is not None:
                try:
                    rc = run.proc.wait(timeout=1.5)
                except Exception:
                    rc = run.proc.poll()
            if run.reader_thread is not None and run.reader_thread is not threading.current_thread():
                run.reader_thread.join(timeout=0.5)

            with self._lock:
                if run.finished:
                    return
                run.exit_code = rc
                run.ended_at = time.time()
                run.active = False
                run.stopping = False
                if run.stopped_by_user:
                    run.status = "stopped"
                elif rc == 0:
                    run.status = "exited"
                else:
                    run.status = "failed"
                    if rc is None and run.error is None:
                        run.error = "Process exited without an exit code."
                for attr in ("hjob", "hjail"):
                    handle = getattr(run, attr)
                    setattr(run, attr, None)
                    if handle is not None:
                        try:
                            _kernel32.CloseHandle(wt.HANDLE(handle))
                        except Exception:
                            pass
                run.jailed_pids = set()
                if self._active.get(run.script_id) is run:
                    del self._active[run.script_id]
                run.finished = True
                run.finished_event.set()
        except Exception as exc:  # ensure waiters never hang forever
            with self._lock:
                if not run.finished:
                    run.error = f"Watcher error: {exc}"
                    run.status = "failed"
                    run.active = False
                    run.stopping = False
                    run.ended_at = time.time()
                    for attr in ("hjob", "hjail"):
                        handle = getattr(run, attr)
                        setattr(run, attr, None)
                        if handle is not None:
                            try:
                                _kernel32.CloseHandle(wt.HANDLE(handle))
                            except Exception:
                                pass
                    run.jailed_pids = set()
                    if self._active.get(run.script_id) is run:
                        del self._active[run.script_id]
                    run.finished = True
                    run.finished_event.set()

    # -- queries -----------------------------------------------------------

    def get_run(self, sid: str) -> dict[str, Any] | None:
        with self._lock:
            run = self._runs.get(sid)
            return self._public(run) if run is not None else None

    def runs_public(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {sid: self._public(run) for sid, run in self._runs.items()}

    def active_script_ids(self) -> list[str]:
        with self._lock:
            return list(self._active.keys())

    def active_job_info(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            entries = [
                (sid, run.id, run.hjob, run.started_at, dict(run.known_pids))
                for sid, run in self._active.items()
            ]
        pmap = snapshot_processes() if entries else {}
        result: dict[str, dict[str, Any]] = {}
        for sid, run_id, hjob, started_at, known in entries:
            if pmap:
                _known, pids = self._tree_from_map(hjob, known, pmap, _not_before(started_at))
            else:
                pids = set(known) | (set(self._job_pids(hjob)) if hjob is not None else set())
            result[sid] = {
                "runId": run_id,
                "pids": sorted(pids),
                "startedAt": started_at,
            }
        return result

    def active_job_pids(self) -> dict[str, list[int]]:
        return {sid: info["pids"] for sid, info in self.active_job_info().items()}

    def log_data(self, sid: str, after: int = 0) -> dict[str, Any] | None:
        with self._lock:
            run = self._runs.get(sid)
            if run is None:
                return None
            public = self._public(run)
        return {"run": public, "log": run.log.tail(after)}

    def log_path(self, sid: str) -> str | None:
        with self._lock:
            run = self._runs.get(sid)
            path = run.log_path if run is not None else None
        if not path:
            return None
        try:
            resolved = Path(path).resolve()
            root = self.logs_dir.resolve()
            if root not in resolved.parents and resolved.parent != root:
                return None
            if not resolved.is_file():
                return None
            return str(resolved)
        except OSError:
            return None
