"""Stdlib-only Windows console TUI for Model Dock.

Runs on the main thread while ThreadingHTTPServer serves in a background thread.
Falls back cleanly to the plain startup banner when --no-tui is passed or when
stdin/stdout are not interactive TTYs with Virtual Terminal support.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import re
import shutil
import sys
import threading
import time
from typing import Any, Callable

from .server import APP_VERSION, DockApp

# ---------------------------------------------------------------------------
# Win32 console Virtual Terminal setup

STD_OUTPUT_HANDLE = -11
ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
DISABLE_NEWLINE_AUTO_RETURN = 0x0008

_ANSI_SGR_RE = re.compile(r"\x1b\[[0-9;]*m")
_ESC_RESET = "\x1b[0m"
_ALT_ENTER = "\x1b[?1049h"
_ALT_LEAVE = "\x1b[?1049l"
_CURSOR_HIDE = "\x1b[?25l"
_CURSOR_SHOW = "\x1b[?25h"
_HOME = "\x1b[H"
_CLEAR_LINE = "\x1b[K"
_CLEAR_BELOW = "\x1b[J"

# Theme palette (ANSI truecolor / 256 / 16-safe SGR)
_C_RESET = "\x1b[0m"
_C_BOLD = "\x1b[1m"
_C_DIM = "\x1b[90m"
_C_ACCENT = "\x1b[96m"
_C_TEAL = "\x1b[36m"
_C_GREEN = "\x1b[92m"
_C_YELLOW = "\x1b[93m"
_C_RED = "\x1b[91m"
_C_BLUE = "\x1b[94m"
_C_WHITE = "\x1b[97m"
_C_SELECT_BG = "\x1b[48;5;238m"
_C_HEADER_BG = "\x1b[48;5;235m"
_C_BAR_BG = "\x1b[48;5;236m"
_C_SECTION = "\x1b[1;36m"


class _Symbols:
    def __init__(self, unicode_ok: bool):
        if unicode_ok:
            self.dot = "·"
            self.rule = "─"
            self.cursor = "▸"
            self.live = "●"
            self.idle = "○"
            self.fail = "×"
            self.bar_sep = " │ "
            self.arrows = "↑/↓"
            self.back = "←"
        else:
            self.dot = "-"
            self.rule = "-"
            self.cursor = ">"
            self.live = "*"
            self.idle = "o"
            self.fail = "x"
            self.bar_sep = " | "
            self.arrows = "Up/Dn"
            self.back = "<-"


def _can_encode(sample: str, encoding: str | None) -> bool:
    if not encoding:
        return False
    try:
        sample.encode(encoding)
        return True
    except (LookupError, UnicodeEncodeError):
        return False


def _enable_vt_mode() -> tuple[bool, int | None, int | None]:
    """Enable ENABLE_VIRTUAL_TERMINAL_PROCESSING on stdout. Returns (ok, handle, old_mode)."""
    if os.name != "nt":
        return False, None, None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.argtypes = [wt.DWORD]
        kernel32.GetStdHandle.restype = wt.HANDLE
        kernel32.GetConsoleMode.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
        kernel32.GetConsoleMode.restype = wt.BOOL
        kernel32.SetConsoleMode.argtypes = [wt.HANDLE, wt.DWORD]
        kernel32.SetConsoleMode.restype = wt.BOOL
        handle = kernel32.GetStdHandle(wt.DWORD(STD_OUTPUT_HANDLE & 0xFFFFFFFF))
        invalid = ctypes.c_void_p(-1).value
        if not handle or handle == invalid:
            return False, None, None
        mode = wt.DWORD(0)
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False, None, None
        old_mode = int(mode.value)
        want = old_mode | ENABLE_VIRTUAL_TERMINAL_PROCESSING
        if not kernel32.SetConsoleMode(handle, wt.DWORD(want)):
            return False, None, None
        return True, int(handle), old_mode
    except OSError:
        return False, None, None


def _restore_vt_mode(handle: int | None, old_mode: int | None) -> None:
    if os.name != "nt" or handle is None or old_mode is None:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.SetConsoleMode.argtypes = [wt.HANDLE, wt.DWORD]
        kernel32.SetConsoleMode.restype = wt.BOOL
        kernel32.SetConsoleMode(wt.HANDLE(handle), wt.DWORD(old_mode))
    except OSError:
        pass


def can_use_tui() -> bool:
    if os.name != "nt":
        return False
    if sys.stdin is None or sys.stdout is None:
        return False
    try:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            return False
    except Exception:
        return False
    ok, handle, old_mode = _enable_vt_mode()
    if ok:
        _restore_vt_mode(handle, old_mode)
    return ok


# ---------------------------------------------------------------------------
# Pure text, ANSI, and formatting helpers


def strip_ansi(text: str) -> str:
    return _ANSI_SGR_RE.sub("", text or "")


def visible_len(text: str) -> int:
    return len(strip_ansi(text))


def truncate_ansi(text: str, width: int) -> str:
    """Truncate text to at most `width` visible columns without breaking SGR escapes."""
    if width <= 0:
        return ""
    if not text:
        return ""
    out: list[str] = []
    vis = 0
    saw_esc = False
    pos = 0
    n = len(text)
    while pos < n and vis < width:
        if text[pos] == "\x1b":
            m = _ANSI_SGR_RE.match(text, pos)
            if m:
                out.append(m.group(0))
                saw_esc = True
                pos = m.end()
                continue
        out.append(text[pos])
        vis += 1
        pos += 1
    if saw_esc:
        out.append(_ESC_RESET)
    return "".join(out)


def wrap_ansi(text: str, width: int) -> list[str]:
    """Wrap text to `width` visible columns while carrying active SGR codes across lines."""
    if width <= 0:
        return [""]
    if not text:
        return [""]
    lines: list[str] = []
    buf: list[str] = []
    active_sgr: list[str] = []
    vis = 0
    pos = 0
    n = len(text)

    while pos < n:
        if text[pos] == "\x1b":
            m = _ANSI_SGR_RE.match(text, pos)
            if m:
                seq = m.group(0)
                buf.append(seq)
                if seq in ("\x1b[0m", "\x1b[m"):
                    active_sgr.clear()
                else:
                    active_sgr.append(seq)
                pos = m.end()
                continue
        if vis >= width:
            if active_sgr:
                buf.append(_ESC_RESET)
            lines.append("".join(buf))
            buf = list(active_sgr)
            vis = 0
        buf.append(text[pos])
        vis += 1
        pos += 1

    if buf or not lines:
        if active_sgr:
            buf.append(_ESC_RESET)
        lines.append("".join(buf))
    return lines


def pad_ansi(text: str, width: int) -> str:
    clipped = truncate_ansi(text, width)
    gap = width - visible_len(clipped)
    if gap > 0:
        return clipped + (" " * gap)
    return clipped


def _fill_bg(text: str, width: int, bg_code: str) -> str:
    """Pad text to width while preserving background color across inner resets."""
    padded = pad_ansi(text, width)
    return f"{bg_code}{padded.replace(_ESC_RESET, _ESC_RESET + bg_code)}{_C_RESET}"


def _middle_or_left_trim(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width <= 3:
        return text[:width]
    return "..." + text[-(width - 3) :]


_RE_DIM_HEADER = re.compile(r"^(?:#\s*Model Dock console\b|[A-Za-z]:\\[^>]*>)", re.IGNORECASE)
_RE_ERROR = re.compile(
    r"(?:\b(?:error|failed|fatal|oom|out of memory|exception|traceback|panic|refused)\b|^\[server\]\s+error\b)",
    re.IGNORECASE,
)
_RE_WARN = re.compile(r"\b(?:warning|warn)\b", re.IGNORECASE)
_RE_READY = re.compile(
    r"(?:^\[server\]\s+(?:ready|loaded)\b|^\[server\]\s+s\d+\s+done\b|\bweights\s+ready\b)",
    re.IGNORECASE,
)
_RE_ACCENT = re.compile(r"(?:^\[server\]\s+live\s*\||\bloading(?:\s+model)?\s+weights\b)", re.IGNORECASE)
_RE_INFO = re.compile(
    r"(?:^\[server\]\s+(?:network|legend|slots|weights|placed|planning|engine log)\b|\bINFO\b)",
    re.IGNORECASE,
)


def classify_plain_log_line(text: str) -> str:
    """Mirror dashboard semantic line colors for plain non-ANSI log lines."""
    if not text:
        return ""
    if _RE_DIM_HEADER.search(text):
        return "dim"
    if _RE_ERROR.search(text):
        return "error"
    if _RE_WARN.search(text):
        return "warn"
    if _RE_READY.search(text):
        return "ready"
    if _RE_ACCENT.search(text):
        return "accent"
    if _RE_INFO.search(text):
        return "info"
    return ""


def colorize_log_line(raw: str) -> str:
    """Preserve real ANSI SGR lines or apply matching semantic colors to plain lines."""
    line = raw or ""
    if "\x1b[" in line:
        return line + _ESC_RESET
    kind = classify_plain_log_line(line)
    if kind == "dim":
        return f"{_C_DIM}{line}{_C_RESET}"
    if kind == "error":
        return f"{_C_RED}{line}{_C_RESET}"
    if kind == "warn":
        return f"{_C_YELLOW}{line}{_C_RESET}"
    if kind == "ready":
        return f"{_C_GREEN}{line}{_C_RESET}"
    if kind == "accent":
        return f"{_C_ACCENT}{line}{_C_RESET}"
    if kind == "info":
        return f"{_C_BLUE}{line}{_C_RESET}"
    return line


def _fmt_bytes_gb(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "--"
    gb = value / (1024 ** 3)
    return f"{gb:.1f}G"


def _fmt_mb_gb(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "--"
    if value >= 1024:
        return f"{value / 1024:.1f}G"
    return f"{value:.0f}M"


def _fmt_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def _run_badge(run: dict[str, Any] | None, sym: _Symbols) -> tuple[str, str]:
    """Return (label, color_code) for a run dict."""
    if not run:
        return ("IDLE", _C_DIM)
    if run.get("active"):
        if run.get("stopping") or run.get("readiness") == "stopping":
            return ("STOP...", _C_YELLOW)
        readiness = run.get("readiness")
        if readiness == "ready":
            return ("READY", _C_GREEN)
        if readiness == "listening":
            return ("LISTEN", _C_BLUE)
        if readiness == "starting":
            return ("START", _C_YELLOW)
        return ("RUN", _C_TEAL)
    status = run.get("status")
    if status == "failed":
        return ("FAILED", _C_RED)
    if status == "exited":
        return ("EXITED", _C_DIM)
    return ("STOPPED", _C_DIM)


def _format_ports(run: dict[str, Any] | None) -> str:
    if not run or not run.get("active"):
        return ""
    listeners = run.get("listeners") or []
    if not listeners:
        return ""
    parts: list[str] = []
    for item in listeners[:2]:
        port = item.get("port")
        if not port:
            continue
        parts.append(f":{port}*" if item.get("localOnly") else f":{port}")
    if len(listeners) > 2:
        parts.append(f"+{len(listeners) - 2}")
    return " ".join(parts)


def format_telemetry_line(system: dict[str, Any], width: int, sym: _Symbols, vram_warn: int = 0) -> str:
    """Compact merged Host (CPU+RAM) and per-GPU telemetry summary line."""
    cpu = system.get("cpuPct")
    ram_pct = system.get("ramPct")
    ram_used = system.get("ramUsedBytes")
    ram_total = system.get("ramTotalBytes")
    cpu_txt = f"{cpu:.0f}%" if isinstance(cpu, (int, float)) else "--"
    ram_txt = f"{ram_pct:.0f}%" if isinstance(ram_pct, (int, float)) else "--"
    if isinstance(ram_used, (int, float)) and isinstance(ram_total, (int, float)):
        host = f"{_C_BOLD}HOST{_C_RESET} {_C_TEAL}CPU {cpu_txt}{_C_RESET} {sym.dot} {_C_BLUE}RAM {_fmt_bytes_gb(ram_used)}/{_fmt_bytes_gb(ram_total)} ({ram_txt}){_C_RESET}"
    else:
        host = f"{_C_BOLD}HOST{_C_RESET} {_C_TEAL}CPU {cpu_txt}{_C_RESET} {sym.dot} {_C_BLUE}RAM {ram_txt}{_C_RESET}"

    segments = [host]
    gpus = system.get("gpus") or []
    if not gpus:
        note = system.get("gpuNote") or "no GPU"
        segments.append(f"{_C_DIM}GPU {note}{_C_RESET}")
    else:
        for g in gpus:
            idx = g.get("index", 0)
            util = g.get("utilPct")
            mem_pct = g.get("memUsedPct")
            used = g.get("memUsedMb")
            total = g.get("memTotalMb")
            temp = g.get("tempC")
            util_s = f"{util:.0f}%" if isinstance(util, (int, float)) else "--"
            pct_s = f"{mem_pct:.0f}%" if isinstance(mem_pct, (int, float)) else "--"
            hot = bool(vram_warn and isinstance(mem_pct, (int, float)) and mem_pct >= vram_warn)
            mem_color = _C_YELLOW if hot else _C_ACCENT
            temp_s = f" {temp:.0f}C" if isinstance(temp, (int, float)) else ""
            if isinstance(used, (int, float)) and isinstance(total, (int, float)):
                vram_s = f"{_fmt_mb_gb(used)}/{_fmt_mb_gb(total)} ({pct_s})"
            else:
                vram_s = pct_s
            segments.append(f"{_C_BOLD}GPU{idx}{_C_RESET} {util_s} {mem_color}{vram_s}{_C_RESET}{_C_DIM}{temp_s}{_C_RESET}")

    return truncate_ansi(sym.bar_sep.join(segments), width)


def build_entries(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Build selectable list entries: active runs pinned first, then catalog launchers."""
    catalog = state.get("catalog") or {}
    runs = state.get("runs") or {}
    catalog_by_id: dict[str, tuple[dict[str, Any], str]] = {}
    ordered_catalog: list[tuple[dict[str, Any], str]] = []
    for folder in catalog.get("folders") or []:
        label = folder.get("label") or folder.get("path") or "Root"
        for script in folder.get("scripts") or []:
            sid = script.get("id")
            if sid:
                catalog_by_id[sid] = (script, label)
                ordered_catalog.append((script, label))

    entries: list[dict[str, Any]] = []
    active_list = [r for r in runs.values() if r and r.get("active")]
    active_list.sort(key=lambda r: float(r.get("startedAt") or 0.0))
    for run in active_list:
        sid = run.get("scriptId") or ""
        cat_info = catalog_by_id.get(sid)
        folder_label = cat_info[1] if cat_info else "(unlisted)"
        entries.append(
            {
                "key": f"run:{sid}",
                "section": "running",
                "sid": sid,
                "name": run.get("name") or run.get("filename") or sid,
                "folder": folder_label,
                "inCatalog": cat_info is not None,
                "script": cat_info[0] if cat_info else None,
                "run": run,
            }
        )

    for script, folder_label in ordered_catalog:
        sid = script["id"]
        entries.append(
            {
                "key": f"cat:{sid}",
                "section": "catalog",
                "sid": sid,
                "name": script.get("name") or script.get("filename") or sid,
                "folder": folder_label,
                "inCatalog": True,
                "script": script,
                "run": runs.get(sid),
            }
        )
    return entries


# ---------------------------------------------------------------------------
# Key decoding (Windows msvcrt.getwch)


def decode_key(first: str, read_next: Callable[[], str]) -> str:
    """Translate a keypress from msvcrt.getwch() into a normalized action token."""
    if first in ("\x00", "\xe0"):
        code = read_next()
        return {
            "H": "UP",
            "P": "DOWN",
            "K": "LEFT",
            "M": "RIGHT",
            "I": "PGUP",
            "Q": "PGDN",
            "G": "HOME",
            "O": "END",
            "?": "F5",
        }.get(code, "")
    if first == "\x03":
        return "CTRL_C"
    if first in ("\r", "\n"):
        return "ENTER"
    if first == "\x1b":
        return "ESC"
    if first == "\t":
        return "TAB"
    if first == "\x08":
        return "BACKSPACE"
    return first


# ---------------------------------------------------------------------------
# Stderr sink so background tracebacks/logs never corrupt the alt-screen


class _StatusStderr:
    def __init__(self, on_line: Callable[[str], None]):
        self._on_line = on_line
        self._buf = ""

    def write(self, data: str) -> int:
        if not data:
            return 0
        self._buf += str(data)
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            text = strip_ansi(line).strip()
            if text:
                self._on_line(text)
        return len(data)

    def flush(self) -> None:
        text = strip_ansi(self._buf).strip()
        if text:
            self._on_line(text)
            self._buf = ""

    def isatty(self) -> bool:
        return False


# ---------------------------------------------------------------------------
# TUI controller


class DockTUI:
    def __init__(
        self,
        app: DockApp,
        *,
        writer: Callable[[str], None] | None = None,
        size_fn: Callable[[], tuple[int, int]] | None = None,
        unicode_ok: bool | None = None,
    ):
        self.app = app
        self._writer = writer or (lambda s: (sys.stdout.write(s), sys.stdout.flush()))
        self._size_fn = size_fn or (lambda: (shutil.get_terminal_size((100, 30)).columns, shutil.get_terminal_size((100, 30)).lines))
        if unicode_ok is None:
            unicode_ok = _can_encode("·─▸●○×│↑↓←", getattr(sys.stdout, "encoding", None))
        self.sym = _Symbols(unicode_ok)

        self._lock = threading.Lock()
        self.mode = "overview"  # "overview" | "logs"
        self.show_help = False
        self.selected_key: str | None = None
        self.scroll_offset = 0  # overview list scroll offset
        self.entries: list[dict[str, Any]] = []
        self.state: dict[str, Any] = {}

        # Log view state
        self.log_sid: str | None = None
        self.log_run_id: str | None = None
        self.log_lines: list[str] = []
        self.log_follow = True
        self.log_wrap = False
        self.log_scroll_back = 0  # number of visual lines scrolled up from bottom

        # Status / inline confirmation prompts
        self.status_msg = ""
        self.status_tone = "info"  # info | ok | warn | error
        self.status_until = 0.0
        self.prompt: dict[str, Any] | None = None  # {"text", "on_yes"}
        self.busy_label = ""
        self.should_quit = False
        self._last_render_mono = 0.0
        self._last_state_mono = 0.0
        self._last_log_mono = 0.0

    # -- status & async actions --------------------------------------------

    def set_status(self, message: str, tone: str = "info", duration: float = 6.0) -> None:
        with self._lock:
            self.status_msg = message
            self.status_tone = tone
            self.status_until = time.monotonic() + duration

    def _run_action(self, label: str, fn: Callable[[], tuple[str, str]]) -> None:
        with self._lock:
            if self.busy_label:
                self.status_msg = f"Wait: {self.busy_label}..."
                self.status_tone = "warn"
                self.status_until = time.monotonic() + 3.0
                return
            self.busy_label = label

        def worker() -> None:
            try:
                msg, tone = fn()
                self.set_status(msg, tone)
            except Exception as exc:  # noqa: BLE001
                self.set_status(str(exc), "error", 8.0)
            finally:
                with self._lock:
                    self.busy_label = ""
                    self._last_state_mono = 0.0

        threading.Thread(target=worker, name="dock-tui-action", daemon=True).start()

    # -- data refresh ------------------------------------------------------

    def refresh_state(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_state_mono) < 0.45:
            return
        self._last_state_mono = now
        state = self.app.build_state()
        entries = build_entries(state)
        self.state = state
        self.entries = entries
        if not entries:
            self.selected_key = None
            return
        keys = {e["key"] for e in entries}
        if self.selected_key not in keys:
            # Prefer matching sid if the run changed section, else first entry.
            prev_sid = self.selected_key.split(":", 1)[1] if self.selected_key and ":" in self.selected_key else None
            match = next((e["key"] for e in entries if e["sid"] == prev_sid), None)
            self.selected_key = match or entries[0]["key"]

    def refresh_logs(self, force: bool = False) -> None:
        if self.mode != "logs" or not self.log_sid:
            return
        now = time.monotonic()
        if not force and (now - self._last_log_mono) < 0.25:
            return
        self._last_log_mono = now
        data = self.app.procs.log_data(self.log_sid, after=0)
        if not data:
            self.log_lines = []
            self.log_run_id = None
            return
        run = data.get("run") or {}
        run_id = run.get("id")
        if run_id != self.log_run_id:
            self.log_run_id = run_id
            self.log_follow = True
            self.log_scroll_back = 0
            self.log_lines = [str(line) for line in (data.get("log") or {}).get("lines") or []]
            return
        new_lines = [str(line) for line in (data.get("log") or {}).get("lines") or []]
        if not self.log_follow and not self.log_wrap and len(new_lines) > len(self.log_lines):
            self.log_scroll_back += len(new_lines) - len(self.log_lines)
        self.log_lines = new_lines

    def _selected_index(self) -> int:
        if not self.entries:
            return -1
        for i, e in enumerate(self.entries):
            if e["key"] == self.selected_key:
                return i
        return 0

    def _selected_entry(self) -> dict[str, Any] | None:
        idx = self._selected_index()
        if idx < 0:
            return None
        return self.entries[idx]

    def _active_entry_for_sid(self, sid: str) -> dict[str, Any] | None:
        for e in self.entries:
            if e["sid"] == sid:
                return e
        return None

    # -- actions -----------------------------------------------------------

    def _request_start(self, sid: str, name: str, confirm_vram: bool = False) -> None:
        def do_start() -> tuple[str, str]:
            try:
                self.app.start_script(sid, confirm_vram=confirm_vram)
                return f"Started {name}.", "ok"
            except Exception as exc:
                code = getattr(exc, "code", None)
                msg = getattr(exc, "message", None) or str(exc)
                if code == "vram_warning" and not confirm_vram:
                    with self._lock:
                        self.prompt = {
                            "text": f"{msg} Launch anyway? [y/N]",
                            "on_yes": lambda: self._request_start(sid, name, confirm_vram=True),
                        }
                    return msg, "warn"
                return msg, "error"

        self._run_action(f"starting {name}", do_start)

    def _request_stop(self, sid: str, name: str) -> None:
        def do_stop() -> tuple[str, str]:
            try:
                self.app.stop_script(sid)
                return f"Stopped {name}.", "ok"
            except Exception as exc:
                msg = getattr(exc, "message", None) or str(exc)
                return msg, "error"

        self._run_action(f"stopping {name}", do_stop)

    def _request_restart(self, sid: str, name: str) -> None:
        def do_restart() -> tuple[str, str]:
            try:
                self.app.restart_script(sid)
                return f"Restarted {name}.", "ok"
            except Exception as exc:
                msg = getattr(exc, "message", None) or str(exc)
                return msg, "error"

        self._run_action(f"restarting {name}", do_restart)

    def _request_stop_all(self) -> None:
        runs = self.state.get("runs") or {}
        active_count = sum(1 for r in runs.values() if r and r.get("active"))
        if active_count == 0:
            self.set_status("No running models to stop.", "info")
            return

        def do_stop_all() -> tuple[str, str]:
            stopped = self.app.procs.stop_all()
            return f"Stopped {len(stopped)} running model(s).", "ok"

        self.prompt = {
            "text": f"Stop all {active_count} running model(s)? [y/N]",
            "on_yes": lambda: self._run_action("stopping all models", do_stop_all),
        }

    def _request_rescan(self) -> None:
        def do_rescan() -> tuple[str, str]:
            cat = self.app.catalog_mgr.get(force=True)
            return f"Rescanned: {cat.get('scriptCount', 0)} launcher(s).", "ok"

        self._run_action("rescanning folders", do_rescan)

    def _open_logs_for_sid(self, sid: str) -> None:
        if not sid:
            return
        self.mode = "logs"
        self.log_sid = sid
        self.log_run_id = None
        self.log_follow = True
        self.log_scroll_back = 0
        self.log_lines = []
        self.show_help = False
        self.refresh_logs(force=True)

    def _cycle_log_target(self) -> None:
        runs = self.state.get("runs") or {}
        candidates = [
            sid
            for sid, r in sorted(runs.items(), key=lambda kv: (0 if kv[1].get("active") else 1, -float(kv[1].get("startedAt") or 0)))
            if r
        ]
        if not candidates:
            self.set_status("No runs with console output yet.", "info")
            return
        if self.log_sid in candidates:
            idx = (candidates.index(self.log_sid) + 1) % len(candidates)
            nxt = candidates[idx]
        else:
            nxt = candidates[0]
        self._open_logs_for_sid(nxt)

    def _request_quit(self) -> None:
        runs = self.state.get("runs") or {}
        active_count = sum(1 for r in runs.values() if r and r.get("active"))
        if active_count > 0:
            self.prompt = {
                "text": f"Quit and stop {active_count} running model(s)? [y/N]",
                "on_yes": self._do_quit,
            }
            return
        self.should_quit = True

    def _do_quit(self) -> None:
        self.should_quit = True

    # -- input handling ----------------------------------------------------

    def handle_key(self, key: str) -> None:
        if not key:
            return
        if key == "CTRL_C":
            self.should_quit = True
            return

        # Active confirmation prompt intercepts the next key.
        if self.prompt is not None:
            if key in ("y", "Y"):
                cb = self.prompt["on_yes"]
                self.prompt = None
                cb()
            elif key in ("n", "N", "ESC", "ENTER", " "):
                self.prompt = None
                self.set_status("Cancelled.", "info", 2.5)
            return

        if key == "?":
            self.show_help = not self.show_help
            return

        if self.show_help and key in ("ESC", "h", "H", " "):
            self.show_help = False
            return

        if self.mode == "logs":
            self._handle_log_key(key)
        else:
            self._handle_overview_key(key)

    def _handle_overview_key(self, key: str) -> None:
        if key in ("q", "Q"):
            self._request_quit()
            return
        if key in ("h", "H"):
            self.show_help = not self.show_help
            return
        if key in ("UP", "k"):
            idx = self._selected_index()
            if idx > 0:
                self.selected_key = self.entries[idx - 1]["key"]
            return
        if key in ("DOWN", "j"):
            idx = self._selected_index()
            if 0 <= idx < len(self.entries) - 1:
                self.selected_key = self.entries[idx + 1]["key"]
            return
        if key == "HOME" and self.entries:
            self.selected_key = self.entries[0]["key"]
            return
        if key == "END" and self.entries:
            self.selected_key = self.entries[-1]["key"]
            return
        if key == "PGUP" and self.entries:
            idx = max(0, self._selected_index() - 10)
            self.selected_key = self.entries[idx]["key"]
            return
        if key == "PGDN" and self.entries:
            idx = min(len(self.entries) - 1, self._selected_index() + 10)
            self.selected_key = self.entries[idx]["key"]
            return
        if key in ("R", "F5"):
            self._request_rescan()
            return
        if key in ("a", "A"):
            self._request_stop_all()
            return

        entry = self._selected_entry()
        if not entry:
            return
        sid = entry["sid"]
        name = entry["name"]
        run = (self.state.get("runs") or {}).get(sid)
        active = bool(run and run.get("active"))

        if key in ("ENTER", "l", "L"):
            self._open_logs_for_sid(sid)
        elif key in ("s", "S"):
            if active:
                self._request_stop(sid, name)
            elif entry.get("inCatalog"):
                self._request_start(sid, name)
            else:
                self.set_status("Launcher is no longer in the active catalog.", "warn")
        elif key in ("x", "X"):
            if active:
                self._request_stop(sid, name)
            else:
                self.set_status(f"{name} is not running.", "info", 3.0)
        elif key == "r":
            if active:
                self._request_restart(sid, name)
            else:
                self.set_status(f"{name} is not running.", "info", 3.0)

    def _handle_log_key(self, key: str) -> None:
        if key in ("ESC", "b", "B", "q", "Q", "LEFT"):
            self.mode = "overview"
            self.show_help = False
            return
        if key == "TAB":
            self._cycle_log_target()
            return
        if key in ("w", "W"):
            self.log_wrap = not self.log_wrap
            self.log_scroll_back = 0 if self.log_follow else self.log_scroll_back
            return
        if key in ("f", "F", "END"):
            self.log_follow = True
            self.log_scroll_back = 0
            return
        if key in ("UP", "k"):
            self.log_follow = False
            self.log_scroll_back += 1
            return
        if key in ("DOWN", "j"):
            self.log_scroll_back = max(0, self.log_scroll_back - 1)
            if self.log_scroll_back == 0:
                self.log_follow = True
            return
        if key == "PGUP":
            _, rows = self._size_fn()
            step = max(3, rows - 7)
            self.log_follow = False
            self.log_scroll_back += step
            return
        if key == "PGDN":
            _, rows = self._size_fn()
            step = max(3, rows - 7)
            self.log_scroll_back = max(0, self.log_scroll_back - step)
            if self.log_scroll_back == 0:
                self.log_follow = True
            return
        if key == "HOME":
            self.log_follow = False
            self.log_scroll_back = 10 ** 9
            return

        if not self.log_sid:
            return
        run = (self.state.get("runs") or {}).get(self.log_sid)
        entry = self._active_entry_for_sid(self.log_sid)
        name = (run or {}).get("name") or (entry or {}).get("name") or self.log_sid
        active = bool(run and run.get("active"))
        if key in ("s", "S"):
            if active:
                self._request_stop(self.log_sid, name)
            else:
                self._request_start(self.log_sid, name)
        elif key in ("x", "X"):
            if active:
                self._request_stop(self.log_sid, name)
            else:
                self.set_status(f"{name} is not running.", "info", 3.0)
        elif key == "r":
            if active:
                self._request_restart(self.log_sid, name)
            else:
                self.set_status(f"{name} is not running.", "info", 3.0)

    # -- rendering ---------------------------------------------------------

    def _status_bar_line(self, width: int) -> str:
        with self._lock:
            prompt = self.prompt
            busy = self.busy_label
            msg = self.status_msg
            tone = self.status_tone
            until = self.status_until

        if prompt is not None:
            return pad_ansi(f"{_C_YELLOW}{_C_BOLD} ! {prompt['text']}{_C_RESET}", width)
        if busy:
            return pad_ansi(f"{_C_ACCENT} ... {busy}{_C_RESET}", width)
        if msg and time.monotonic() <= until:
            color = {"ok": _C_GREEN, "warn": _C_YELLOW, "error": _C_RED}.get(tone, _C_BLUE)
            return pad_ansi(f"{color} {msg}{_C_RESET}", width)
        return " " * max(0, width)

    def render_frame(self) -> str:
        cols, rows = self._size_fn()
        cols = max(40, int(cols))
        rows = max(12, int(rows))
        if self.mode == "logs":
            lines = self._render_logs(cols, rows)
        else:
            lines = self._render_overview(cols, rows)
        lines = lines[:rows]
        while len(lines) < rows:
            lines.append("")
        parts = [_HOME]
        for idx, line in enumerate(lines):
            parts.append(line + _CLEAR_LINE)
            if idx < rows - 1:
                parts.append("\n")
        parts.append(_CLEAR_BELOW)
        return "".join(parts)

    def _render_overview(self, cols: int, rows: int) -> list[str]:
        sym = self.sym
        settings = self.state.get("settings") or {}
        catalog = self.state.get("catalog") or {}
        system = self.state.get("system") or {}
        cfg = self.app.cfg
        port = self.app.active_port
        urls = list(self.app.urls)
        url_summary = f"http://localhost:{port}"
        if urls and urls[0] != url_summary:
            url_summary += f"  {sym.dot}  {urls[0]}"
            if len(urls) > 1:
                url_summary += f" (+{len(urls) - 1})"

        title_left = f" {_C_BOLD}{_C_ACCENT}Model Dock {APP_VERSION}{_C_RESET}"
        title_right = f"{_C_WHITE}{url_summary}{_C_RESET} "
        gap = max(2, cols - visible_len(title_left) - visible_len(title_right))
        header1 = _fill_bg(title_left + (" " * gap) + title_right, cols, _C_HEADER_BG)

        if cfg.get("auth", {}).get("enabled", True):
            auth_txt = f"Token: {_C_WHITE}{cfg['auth']['token']}{_C_RESET}"
        else:
            auth_txt = f"{_C_YELLOW}Auth: DISABLED{_C_RESET}"
        root_budget = max(14, cols - visible_len(auth_txt) - 34)
        root_txt = _middle_or_left_trim(str(settings.get("root") or cfg.get("root") or ""), root_budget)
        depth = settings.get("scanDepth", cfg.get("scanDepth", 3))
        vram_warn = int(settings.get("vramWarnPercent", cfg.get("vramWarnPercent", 85)) or 0)
        header2 = truncate_ansi(
            f" {auth_txt}  {sym.dot}  Root: {_C_DIM}{root_txt}{_C_RESET}  {sym.dot}  Depth {depth}  {sym.dot}  VRAM {vram_warn}%",
            cols,
        )

        tele = " " + format_telemetry_line(system, cols - 1, sym, vram_warn=vram_warn)
        sep = f"{_C_DIM}{sym.rule * cols}{_C_RESET}"

        # Footer occupies 2 lines: status/prompt + help bar
        footer_status = self._status_bar_line(cols)
        if self.show_help:
            help_rows = [
                f" {_C_BOLD}Keys:{_C_RESET} {sym.arrows}/j/k Move  PgUp/PgDn/Home/End Jump  Enter/l Open logs",
                "       s Start/Stop (prompts on VRAM warn)  r Restart  x Stop  a Stop all",
                f"       R/F5 Rescan folders  ? Toggle help  q/Ctrl+C Quit   ({_C_DIM}Press Esc or ? to close{_C_RESET})",
            ]
        else:
            help_rows = []
        footer_keys = _fill_bg(
            f" [{sym.arrows}] Move  [Enter] Logs  [s] Start/Stop  [r] Restart  [x] Stop  [a] StopAll  [R] Rescan  [?]  [q]",
            cols,
            _C_BAR_BG,
        )

        fixed_lines = 4 + 1 + 1 + 1 + len(help_rows)  # 4 top + sep + status + keys + optional help
        body_height = max(2, rows - fixed_lines)

        # Build visual rows with section headings
        display_rows: list[tuple[str, int | None]] = []  # (rendered_line, entry_index)
        now = float(self.state.get("now") or time.time())
        running_entries = [e for e in self.entries if e["section"] == "running"]
        catalog_entries = [e for e in self.entries if e["section"] == "catalog"]
        hidden_count = sum(1 for f in (catalog.get("allFolders") or []) if f and f.get("disabled"))

        idx_counter = 0
        if running_entries:
            display_rows.append((f" {_C_SECTION}RUNNING NOW ({len(running_entries)}){_C_RESET}", None))
            for e in running_entries:
                display_rows.append((self._format_entry_row(e, cols, now, selected=(e["key"] == self.selected_key)), idx_counter))
                idx_counter += 1

        hidden_note = f" {sym.dot} {hidden_count} hidden" if hidden_count else ""
        cat_head = f" {_C_SECTION}LAUNCHERS ({catalog.get('scriptCount', 0)} scripts {sym.dot} {catalog.get('folderCount', 0)} folders{hidden_note}){_C_RESET}"
        display_rows.append((cat_head, None))
        if not catalog_entries:
            display_rows.append((f"   {_C_DIM}No matching launchers found.{_C_RESET}", None))
        else:
            for e in catalog_entries:
                display_rows.append((self._format_entry_row(e, cols, now, selected=(e["key"] == self.selected_key)), idx_counter))
                idx_counter += 1

        # Keep selected entry visible
        sel_idx = self._selected_index()
        sel_row = next((i for i, (_txt, ei) in enumerate(display_rows) if ei == sel_idx), 0)
        if sel_row < self.scroll_offset:
            self.scroll_offset = sel_row
        elif sel_row >= self.scroll_offset + body_height:
            self.scroll_offset = sel_row - body_height + 1
        max_scroll = max(0, len(display_rows) - body_height)
        self.scroll_offset = max(0, min(self.scroll_offset, max_scroll))

        visible_body = [txt for txt, _ei in display_rows[self.scroll_offset : self.scroll_offset + body_height]]
        while len(visible_body) < body_height:
            visible_body.append("")

        out = [header1, header2, tele, sep]
        out.extend(visible_body)
        if help_rows:
            out.append(sep)
            out.extend(truncate_ansi(r, cols) for r in help_rows)
        out.append(sep)
        out.append(footer_status)
        out.append(footer_keys)
        return out

    def _format_entry_row(self, entry: dict[str, Any], cols: int, now: float, *, selected: bool) -> str:
        sym = self.sym
        run = entry.get("run")
        badge_txt, badge_color = _run_badge(run, sym)
        marker = sym.cursor if selected else " "
        badge_col = f"{badge_color}{badge_txt:<7}{_C_RESET}"
        name = entry["name"]
        folder = entry["folder"]

        right_parts: list[str] = []
        if entry["section"] == "running" and run:
            ports = _format_ports(run)
            if ports:
                right_parts.append(f"{_C_ACCENT}{ports}{_C_RESET}")
            stats = run.get("stats") or {}
            cpu = stats.get("cpuPct")
            ram = stats.get("ramMb")
            if isinstance(cpu, (int, float)) or isinstance(ram, (int, float)):
                cpu_s = f"{cpu:.0f}%" if isinstance(cpu, (int, float)) else "--"
                ram_s = _fmt_mb_gb(ram) if isinstance(ram, (int, float)) else "--"
                right_parts.append(f"{_C_DIM}{cpu_s} {ram_s}{_C_RESET}")
            started = run.get("startedAt")
            if isinstance(started, (int, float)):
                right_parts.append(f"{_C_DIM}{_fmt_uptime(now - started)}{_C_RESET}")
        else:
            right_parts.append(f"{_C_DIM}{folder}{_C_RESET}")

        right = "  ".join(right_parts)
        prefix = f" {marker} {badge_col} "
        prefix_w = visible_len(prefix)
        right_w = visible_len(right)
        name_budget = max(12, cols - prefix_w - right_w - 3)
        if len(name) > name_budget:
            name_disp = name[: max(1, name_budget - 3)] + "..."
        else:
            name_disp = name
        name_col = f"{_C_BOLD}{name_disp}{_C_RESET}" if (selected or entry["section"] == "running") else name_disp
        gap = max(1, cols - prefix_w - len(name_disp) - right_w - 1)
        row = f"{prefix}{name_col}{' ' * gap}{right} "
        if selected:
            return _fill_bg(row, cols, _C_SELECT_BG)
        return truncate_ansi(row, cols)

    def _render_logs(self, cols: int, rows: int) -> list[str]:
        sym = self.sym
        sid = self.log_sid or ""
        run = (self.state.get("runs") or {}).get(sid)
        entry = self._active_entry_for_sid(sid)
        name = (run or {}).get("name") or (entry or {}).get("name") or sid
        badge_txt, badge_color = _run_badge(run, sym)
        ports = _format_ports(run)
        now = float(self.state.get("now") or time.time())

        meta_parts: list[str] = [f"{badge_color}{badge_txt}{_C_RESET}"]
        if ports:
            meta_parts.append(f"{_C_ACCENT}{ports}{_C_RESET}")
        if run and run.get("active") and isinstance(run.get("startedAt"), (int, float)):
            meta_parts.append(f"up {_fmt_uptime(now - run['startedAt'])}")
        elif run and run.get("exitCode") is not None:
            meta_parts.append(f"exit {run['exitCode']}")
        if self.log_wrap:
            meta_parts.append(f"{_C_TEAL}WRAP{_C_RESET}")

        follow_tag = (
            f"{_C_GREEN}FOLLOW{_C_RESET}"
            if self.log_follow
            else f"{_C_YELLOW}PAUSED -{self.log_scroll_back}{_C_RESET}"
        )
        head_left = f" {sym.back} {_C_BOLD}{_C_ACCENT}{name}{_C_RESET}  {'  '.join(meta_parts)}"
        head_right = f"{follow_tag} "
        head_gap = max(2, cols - visible_len(head_left) - visible_len(head_right))
        header1 = _fill_bg(head_left + (" " * head_gap) + head_right, cols, _C_HEADER_BG)
        sep = f"{_C_DIM}{sym.rule * cols}{_C_RESET}"

        # Build wrapped or truncated visual lines
        visual: list[str] = []
        for raw in self.log_lines:
            colored = colorize_log_line(raw)
            if self.log_wrap:
                visual.extend(wrap_ansi(colored, cols))
            else:
                visual.append(truncate_ansi(colored, cols))

        body_height = max(2, rows - 5)  # header + sep + sep + status + footer
        total_vis = len(visual)
        max_scroll = max(0, total_vis - body_height)
        if self.log_follow:
            self.log_scroll_back = 0
        else:
            self.log_scroll_back = min(self.log_scroll_back, max_scroll)
        end = total_vis - self.log_scroll_back
        start = max(0, end - body_height)
        window = visual[start:end]

        if not total_vis:
            window = [f" {_C_DIM}No console output for this launcher yet.{_C_RESET}"]
        while len(window) < body_height:
            window.append("")

        header_status = self._status_bar_line(cols)
        footer_keys = _fill_bg(
            f" [Esc] Back  [{sym.arrows}] Scroll  [f] Follow  [w] Wrap  [Tab] Next  [s] Start/Stop  [r] Restart  [x] Stop",
            cols,
            _C_BAR_BG,
        )

        out = [header1, sep]
        out.extend(window)
        out.append(sep)
        out.append(header_status)
        out.append(footer_keys)
        return out

    # -- main loop ---------------------------------------------------------

    def run(self) -> None:
        import msvcrt

        ok, handle, old_mode = _enable_vt_mode()
        if not ok:
            raise RuntimeError("Virtual Terminal processing is not available.")

        orig_stderr = sys.stderr
        stderr_hook = _StatusStderr(lambda line: self.set_status(line, "warn", 6.0))
        sys.stderr = stderr_hook  # type: ignore[assignment]
        self._writer(_ALT_ENTER + _CURSOR_HIDE + _HOME + _CLEAR_BELOW)
        try:
            self.refresh_state(force=True)
            while not self.should_quit:
                while msvcrt.kbhit():
                    first = msvcrt.getwch()
                    key = decode_key(first, msvcrt.getwch)
                    self.handle_key(key)
                    if self.should_quit:
                        break
                    self._last_render_mono = 0.0

                if self.should_quit:
                    break

                self.refresh_state()
                if self.mode == "logs":
                    self.refresh_logs()

                now = time.monotonic()
                if (now - self._last_render_mono) >= 0.2:
                    self._writer(self.render_frame())
                    self._last_render_mono = now
                time.sleep(0.04)
        finally:
            try:
                self._writer(_ESC_RESET + _CURSOR_SHOW + _ALT_LEAVE)
            except Exception:
                pass
            sys.stderr = orig_stderr
            _restore_vt_mode(handle, old_mode)
