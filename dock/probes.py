"""Windows TCP listener discovery and best-effort HTTP readiness probes."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import socket
import struct
import time
from typing import Any

AF_INET = 2
AF_INET6 = 23
TCP_TABLE_OWNER_PID_LISTENER = 3
ERROR_INSUFFICIENT_BUFFER = 122

_iphlpapi = ctypes.WinDLL("iphlpapi")
_iphlpapi.GetExtendedTcpTable.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(wt.DWORD),
    wt.BOOL,
    wt.ULONG,
    ctypes.c_int,
    wt.ULONG,
]
_iphlpapi.GetExtendedTcpTable.restype = wt.DWORD

_V4_ROW = struct.Struct("<6I")
_V6_ROW = struct.Struct("<16sII16sIIII")


def _read_table(family: int) -> bytes:
    size = wt.DWORD(0)
    rc = _iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, family, TCP_TABLE_OWNER_PID_LISTENER, 0)
    if rc not in (0, ERROR_INSUFFICIENT_BUFFER) or size.value == 0:
        return b""
    buf = ctypes.create_string_buffer(size.value)
    rc = _iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(size), False, family, TCP_TABLE_OWNER_PID_LISTENER, 0)
    if rc != 0:
        return b""
    return buf.raw


def get_listening_tcp() -> list[dict[str, Any]]:
    """Return every listening TCP socket with its owning PID and bind address."""
    sockets: list[dict[str, Any]] = []

    data = _read_table(AF_INET)
    if len(data) >= 4:
        count = struct.unpack_from("<I", data, 0)[0]
        for i in range(count):
            offset = 4 + i * _V4_ROW.size
            if offset + _V4_ROW.size > len(data):
                break
            _state, local_addr, local_port, _raddr, _rport, pid = _V4_ROW.unpack_from(data, offset)
            # MIB rows store the port in network byte order in the low 16 bits.
            port = socket.ntohs(local_port & 0xFFFF)
            if port <= 0:
                continue
            bind = socket.inet_ntoa(struct.pack("<I", local_addr))
            sockets.append(
                {
                    "family": "ipv4",
                    "port": port,
                    "bind": bind,
                    "localOnly": is_local_only(bind),
                    "pid": pid,
                }
            )

    data = _read_table(AF_INET6)
    if len(data) >= 4:
        count = struct.unpack_from("<I", data, 0)[0]
        for i in range(count):
            offset = 4 + i * _V6_ROW.size
            if offset + _V6_ROW.size > len(data):
                break
            local_addr, _scope, local_port, _raddr, _rscope, _rport, _state, pid = _V6_ROW.unpack_from(data, offset)
            port = socket.ntohs(local_port & 0xFFFF)
            if port <= 0:
                continue
            try:
                bind = socket.inet_ntop(socket.AF_INET6, local_addr)
            except OSError:
                continue
            sockets.append(
                {
                    "family": "ipv6",
                    "port": port,
                    "bind": bind,
                    "localOnly": is_local_only(bind),
                    "pid": pid,
                }
            )
    return sockets


def is_local_only(bind: str) -> bool:
    b = bind.strip().lower()
    return b.startswith("127.") or b == "::1" or b.startswith("::ffff:127.")


def listeners_for_pids(pids: set[int] | list[int]) -> dict[int, list[dict[str, Any]]]:
    """Group listening sockets by owning PID, for PIDs in `pids` only."""
    wanted = set(pids)
    result: dict[int, list[dict[str, Any]]] = {}
    if not wanted:
        return result
    for sock in get_listening_tcp():
        pid = sock["pid"]
        if pid in wanted:
            result.setdefault(pid, []).append(sock)
    return result


def probe_host(listener: dict[str, Any]) -> str:
    bind = listener.get("bind", "")
    family = listener.get("family", "ipv4")
    if bind == "0.0.0.0":
        return "127.0.0.1"
    if bind == "::":
        return "::1"
    if bind.startswith("::ffff:"):
        return bind[7:]
    if family == "ipv6":
        return bind or "::1"
    return bind or "127.0.0.1"


def http_status(host: str, port: int, path: str = "/", timeout: float = 0.45) -> tuple[str, int | None]:
    """Tiny HTTP status probe. Returns (kind, status) where kind is status/timeout/error."""
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            req = f"GET {path} HTTP/1.0\r\nHost: {host}\r\nAccept: */*\r\nConnection: close\r\n\r\n"
            sock.sendall(req.encode("ascii"))
            chunks: list[bytes] = []
            total = 0
            while total < 512:
                try:
                    chunk = sock.recv(256)
                except socket.timeout:
                    return ("timeout", None)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if b"\n" in b"".join(chunks):
                    break
            head = b"".join(chunks).split(b"\n", 1)[0].decode("latin-1", "replace").strip()
            parts = head.split()
            if len(parts) >= 2 and parts[0].upper().startswith("HTTP/") and parts[1].isdigit():
                return ("status", int(parts[1]))
            return ("error", None)
    except socket.timeout:
        return ("timeout", None)
    except OSError:
        return ("error", None)


_PROBE_PATHS = ("/health", "/v1/models", "/")


def probe_listener(listener: dict[str, Any], timeout: float = 0.45) -> bool:
    """Best-effort readiness: any 2xx/3xx response counts as ready.

    Checks /health first (llama.cpp), then /v1/models (OpenAI-compatible
    servers), then / (generic web servers). A connection failure stops early.
    """
    host = probe_host(listener)
    port = int(listener["port"])
    for path in _PROBE_PATHS:
        kind, status = http_status(host, port, path, timeout)
        if kind == "status":
            if status is not None and 200 <= status < 400:
                return True
            continue
        return False
    return False


def _listener_sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
    return (
        1 if item.get("localOnly") else 0,
        0 if item.get("family") == "ipv4" else 1,
        int(item.get("port", 0)),
        item.get("bind", ""),
    )


def collect_run_probes(active_jobs: dict[str, dict[str, Any]], timeout: float = 0.45) -> dict[str, dict[str, Any]]:
    """Detect listeners and run readiness probes for all active jobs.

    active_jobs: {script_id: {"runId": str, "pids": [int], "startedAt": float}}
    Returns: {script_id: {"runId", "readiness", "listeners": [...]}}
    """
    pid_to_sid: dict[int, str] = {}
    all_pids: set[int] = set()
    for sid, info in active_jobs.items():
        for pid in info.get("pids", []):
            pid_to_sid[pid] = sid
            all_pids.add(int(pid))

    by_pid = listeners_for_pids(all_pids)
    listeners_by_sid: dict[str, list[dict[str, Any]]] = {sid: [] for sid in active_jobs}
    for pid, socks in by_pid.items():
        sid = pid_to_sid.get(pid)
        if sid is not None:
            listeners_by_sid[sid].extend(socks)

    result: dict[str, dict[str, Any]] = {}
    now = time.time()
    for sid, info in active_jobs.items():
        raw = listeners_by_sid.get(sid, [])
        # Collapse duplicate (port, bind, family) entries and sort for display.
        seen: set[tuple[int, str, str]] = set()
        deduped: list[dict[str, Any]] = []
        for item in sorted(raw, key=_listener_sort_key):
            key = (int(item["port"]), item.get("bind", ""), item.get("family", "ipv4"))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)

        listeners: list[dict[str, Any]] = []
        for item in deduped[:8]:
            ready = probe_listener(item, timeout)
            listeners.append(
                {
                    "port": int(item["port"]),
                    "bind": item.get("bind", ""),
                    "localOnly": bool(item.get("localOnly")),
                    "family": item.get("family", "ipv4"),
                    "ready": ready,
                }
            )

        if any(item["ready"] for item in listeners):
            readiness = "ready"
        elif listeners:
            readiness = "listening"
        else:
            started = float(info.get("startedAt") or now)
            readiness = "starting" if (now - started) < 10.0 else "running"

        result[sid] = {
            "runId": info.get("runId"),
            "readiness": readiness,
            "listeners": listeners,
        }
    return result
