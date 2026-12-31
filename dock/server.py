"""HTTP server, JSON API, authentication and static file serving for Model Dock."""

from __future__ import annotations

import hmac
import json
import os
import re
import socket
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .config import (
    ConfigError,
    apply_settings,
    normalize_token,
    public_settings,
    save_config,
)
from .monitor import SystemMonitor, gpus_over_threshold
from .procs import ProcessError, ProcessManager
from .scanner import CatalogManager, find_script

APP_VERSION = "1.0"


def _default_web_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "dock" / "web"
    return Path(__file__).resolve().parent / "web"


WEB_DIR = _default_web_dir()
MAX_BODY_BYTES = 32 * 1024
MAX_SCRIPT_PREVIEW_BYTES = 256 * 1024

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
}

_STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/favicon.ico": ("favicon.svg", "image/svg+xml"),
}

_SCRIPT_ROUTE = re.compile(r"^/api/scripts/([0-9a-f]{16})/(start|stop|restart|source|logs|logs/download)$")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, extra: dict[str, Any] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}


class DockHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    # Do not use SO_REUSEADDR on Windows: it can let two servers bind one port.
    allow_reuse_address = False

    def __init__(self, server_address: tuple[str, int], app: "DockApp"):
        self.app = app
        super().__init__(server_address, DockHandler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        # Browsers routinely drop idle keep-alive or aborted polling connections;
        # those are not server faults and should not spam the terminal.
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def lan_ipv4_addresses() -> list[str]:
    """Best-effort ordered list of this machine's non-loopback IPv4 addresses."""
    found: list[str] = []

    def add(ip: str) -> None:
        ip = (ip or "").strip()
        if not ip or ip.startswith("127.") or ip.startswith("169.254.") or ip == "0.0.0.0":
            return
        if ip not in found:
            found.append(ip)

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            add(sock.getsockname()[0])
        finally:
            sock.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(str(info[4][0]))
    except OSError:
        pass
    return found


def build_urls(host: str, port: int) -> list[str]:
    if host in ("0.0.0.0", "::", ""):
        return [f"http://{ip}:{port}" for ip in lan_ipv4_addresses()]
    if host in ("127.0.0.1", "localhost", "::1"):
        return [f"http://localhost:{port}"]
    if ":" in host and not host.startswith("["):
        return [f"http://[{host}]:{port}"]
    return [f"http://{host}:{port}"]


class DockApp:
    def __init__(self, cfg: dict[str, Any]):
        self._settings_lock = threading.RLock()
        self._cfg_lock = threading.RLock()
        self.cfg = cfg
        self.config_path = cfg["_path"]
        self.logs_dir = Path(self.config_path).parent / "logs"
        self.catalog_mgr = CatalogManager(
            cfg["root"],
            cfg["scanDepth"],
            cfg["nameContains"],
            cfg["extension"],
            cfg.get("enabledFolders"),
        )
        self.procs = ProcessManager(self.logs_dir)
        self.monitor = SystemMonitor(self.procs, interval=cfg["monitorIntervalSeconds"])
        self.active_port: int = int(cfg["port"])
        self.urls: list[str] = []
        self._static = self._load_static()
        self._monitor_started = False

    @staticmethod
    def _load_static() -> dict[str, tuple[bytes, str, str]]:
        loaded: dict[str, tuple[bytes, str, str]] = {}
        for route, (filename, content_type) in _STATIC_FILES.items():
            path = WEB_DIR / filename
            try:
                data = path.read_bytes()
            except OSError:
                data = b""
            etag = f'"{APP_VERSION}-{len(data)}"'
            loaded[route] = (data, content_type, etag)
        return loaded

    # -- lifecycle ---------------------------------------------------------

    def start_background(self) -> None:
        if not self._monitor_started:
            self._monitor_started = True
            self.monitor.start()

    def close(self) -> None:
        try:
            self.procs.shutdown()
        finally:
            try:
                self.monitor.stop()
            except Exception:
                pass

    # -- auth --------------------------------------------------------------

    def authorize(self, authorization_header: str | None) -> bool:
        with self._cfg_lock:
            enabled = bool(self.cfg["auth"]["enabled"])
            expected = normalize_token(self.cfg["auth"]["token"])
        if not enabled:
            return True
        if not authorization_header:
            return False
        parts = authorization_header.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return False
        supplied = normalize_token(parts[1])
        return hmac.compare_digest(supplied, expected)

    # -- settings ----------------------------------------------------------

    def public_settings(self) -> dict[str, Any]:
        with self._cfg_lock:
            return public_settings(self.cfg, self.active_port, list(self.urls))

    def update_settings(self, payload: Any) -> dict[str, Any]:
        with self._settings_lock:
            with self._cfg_lock:
                current = json.loads(json.dumps({k: v for k, v in self.cfg.items() if not k.startswith("_")}))
                created = self.cfg.get("_created", False)
            new_cfg, changed = apply_settings(current, payload)
            restart_required = "port" in changed and new_cfg["port"] != self.active_port
            # Persist first; only apply once the file was written successfully.
            save_config(self.config_path, new_cfg)
            new_cfg["_path"] = self.config_path
            new_cfg["_created"] = False
            with self._cfg_lock:
                self.cfg = new_cfg
            if "root" in changed or "scanDepth" in changed or "enabledFolders" in changed:
                cfg_kwargs: dict[str, Any] = {
                    "root": new_cfg["root"] if "root" in changed else None,
                    "scan_depth": new_cfg["scanDepth"] if "scanDepth" in changed else None,
                }
                if "enabledFolders" in changed:
                    cfg_kwargs["enabled_folders"] = new_cfg["enabledFolders"]
                self.catalog_mgr.configure(**cfg_kwargs)
                self.catalog_mgr.get(force=True)
            return {
                "settings": self.public_settings(),
                "changed": changed,
                "restartRequired": restart_required,
                "message": (
                    f"Saved. Restart Model Dock to listen on port {new_cfg['port']} (currently {self.active_port})."
                    if restart_required
                    else ("Settings saved." if changed else "No changes.")
                ),
            }

    # -- launch / stop -----------------------------------------------------

    def _vram_warning(self) -> dict[str, Any] | None:
        with self._cfg_lock:
            threshold = int(self.cfg["vramWarnPercent"])
        if threshold <= 0:
            return None
        gpus, error = self.monitor.vram_for_launch()
        hot = gpus_over_threshold(gpus, threshold)
        if not hot:
            return None
        return {
            "thresholdPct": threshold,
            "gpus": gpus,
            "note": error,
        }

    def _resolve_script(self, sid: str) -> tuple[dict[str, Any], dict[str, Any]]:
        catalog = self.catalog_mgr.get()
        script = find_script(catalog, sid)
        if script is None:
            raise ApiError(404, "not_found", "Script not found. It may have been removed or renamed.")
        root = os.path.normpath(catalog["root"])
        bat_path = os.path.normpath(os.path.join(root, script["relPath"].replace("/", os.sep)))
        try:
            inside = os.path.commonpath([root, bat_path]) == root
        except ValueError:
            inside = False
        if not inside or not os.path.isfile(bat_path):
            raise ApiError(409, "script_missing", "The script file no longer exists on disk. Rescan the folder.")
        return script, bat_path

    def read_script_source(self, sid: str) -> dict[str, Any]:
        script, bat_path = self._resolve_script(sid)
        root_real = os.path.realpath(self.catalog_mgr.get()["root"])
        bat_real = os.path.realpath(bat_path)
        try:
            inside_real = os.path.commonpath([root_real, bat_real]) == root_real
        except ValueError:
            inside_real = False
        if not inside_real or os.path.islink(bat_path):
            raise ApiError(403, "forbidden", "Refusing to read a script that points outside the launcher root.")
        try:
            st = os.stat(bat_path)
            with open(bat_path, "rb") as fh:
                raw = fh.read(MAX_SCRIPT_PREVIEW_BYTES + 1)
        except OSError as exc:
            raise ApiError(404, "script_unreadable", f"Could not read {script['filename']}: {exc.strerror or exc}") from exc
        truncated = len(raw) > MAX_SCRIPT_PREVIEW_BYTES
        if truncated:
            raw = raw[:MAX_SCRIPT_PREVIEW_BYTES]
        text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
        line_count = len(text.split("\n")) if text else 0
        return {
            "script": {
                "id": script["id"],
                "name": script.get("name") or script["filename"],
                "filename": script["filename"],
                "relPath": script["relPath"],
                "alias": script.get("alias"),
            },
            "path": bat_path,
            "sizeBytes": int(st.st_size),
            "modifiedAt": float(st.st_mtime),
            "lineCount": line_count,
            "truncated": truncated,
            "content": text,
        }

    def start_script(self, sid: str, confirm_vram: bool) -> dict[str, Any]:
        script, bat_path = self._resolve_script(sid)
        existing = self.procs.get_run(sid)
        if existing and existing.get("active"):
            raise ApiError(409, "already_running", f"{existing['name']} is already running.", {"run": existing})
        if not confirm_vram:
            warning = self._vram_warning()
            if warning is not None:
                hot_names = ", ".join(
                    f"GPU {g['index']} ({g['memUsedPct']:.0f}%)"
                    for g in warning["gpus"]
                    if g.get("memUsedPct") is not None and g["memUsedPct"] >= warning["thresholdPct"]
                )
                raise ApiError(
                    409,
                    "vram_warning",
                    f"GPU memory is heavily used ({hot_names}). Launching another model may fail or slow existing models.",
                    {"vram": warning},
                )
        try:
            run = self.procs.start(script, bat_path)
        except ProcessError as exc:
            status = 409 if exc.code in ("already_running", "shutting_down") else 500
            raise ApiError(status, exc.code, exc.message) from exc
        return {"ok": True, "run": run}

    def stop_script(self, sid: str) -> dict[str, Any]:
        try:
            run = self.procs.stop(sid)
        except ProcessError as exc:
            status = 409 if exc.code == "not_running" else 504
            raise ApiError(status, exc.code, exc.message) from exc
        return {"ok": True, "run": run}

    def restart_script(self, sid: str) -> dict[str, Any]:
        existing = self.procs.get_run(sid)
        if not existing or not existing.get("active"):
            raise ApiError(409, "not_running", "This script is not running, so there is nothing to restart.")
        script, bat_path = self._resolve_script(sid)
        try:
            self.procs.stop(sid)
            run = self.procs.start(script, bat_path)
        except ProcessError as exc:
            status = 409 if exc.code in ("already_running", "shutting_down") else 500
            raise ApiError(status, exc.code, exc.message) from exc
        return {"ok": True, "run": run}

    # -- state -------------------------------------------------------------

    def build_state(self) -> dict[str, Any]:
        self.monitor.touch()
        catalog = self.catalog_mgr.get()
        snap = self.monitor.snapshot()
        probes = snap.pop("probes", {})
        per_run = snap.pop("perRun", {})
        runs = self.procs.runs_public()
        now = time.time()
        for sid, run in runs.items():
            run["listeners"] = []
            run["readiness"] = None
            run["stats"] = None
            if not run.get("active"):
                continue
            probe = probes.get(sid)
            if probe and probe.get("runId") == run["id"]:
                run["listeners"] = probe.get("listeners", [])
                run["readiness"] = probe.get("readiness", "starting")
                if run.get("stopping"):
                    run["readiness"] = "stopping"
            else:
                run["readiness"] = "starting" if (now - float(run.get("startedAt") or now)) < 10 else "running"
            stats = per_run.get(sid)
            if stats and stats.get("runId") == run["id"]:
                run["stats"] = {"cpuPct": stats.get("cpuPct"), "ramMb": stats.get("ramMb")}
            else:
                run["stats"] = {"cpuPct": None, "ramMb": None}
        return {
            "catalog": catalog,
            "runs": runs,
            "system": snap,
            "settings": self.public_settings(),
            "now": now,
        }


# ---------------------------------------------------------------------------
# Request handler


class DockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"ModelDock/{APP_VERSION}"
    sys_version = ""
    server: DockHTTPServer

    # Keep terminal output clean; unexpected server errors are printed separately.
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        return

    # -- low-level response helpers ---------------------------------------

    @property
    def app(self) -> DockApp:
        return self.server.app

    def _common_headers(self) -> None:
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        extra_headers: dict[str, str] | None = None,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self._common_headers()
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_error_json(self, err: ApiError) -> None:
        payload: dict[str, Any] = {"error": err.code, "message": err.message}
        payload.update(err.extra)
        self._send_json(err.status, payload)

    # -- auth --------------------------------------------------------------

    def _require_auth(self) -> None:
        if self.app.authorize(self.headers.get("Authorization")):
            return
        time.sleep(0.12)
        raise ApiError(401, "unauthorized", "Invalid or missing access token.")

    # -- request body ------------------------------------------------------

    def _read_json(self, *, required: bool = False) -> dict[str, Any]:
        length_header = self.headers.get("Content-Length")
        if not length_header:
            if required:
                raise ApiError(400, "bad_request", "A JSON request body is required.")
            return {}
        try:
            length = int(length_header)
        except ValueError as exc:
            raise ApiError(400, "bad_request", "Invalid Content-Length.") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise ApiError(413, "too_large", "Request body is too large.")
        if length == 0:
            if required:
                raise ApiError(400, "bad_request", "A JSON request body is required.")
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(400, "bad_request", "Request body must be valid JSON.") from exc
        if not isinstance(data, dict):
            raise ApiError(400, "bad_request", "Request body must be a JSON object.")
        return data

    # -- dispatch ----------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("HEAD")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_json(405, {"error": "method_not_allowed", "message": "Method not allowed."})

    def _handle(self, method: str) -> None:
        try:
            split = urlsplit(self.path)
            path = split.path
            query = parse_qs(split.query, keep_blank_values=True)
            if path.startswith("/api/"):
                self._handle_api(method, path, query)
            else:
                self._handle_static(method, path)
        except ApiError as err:
            try:
                self._send_error_json(err)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
        except Exception:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            try:
                self._send_json(500, {"error": "internal_error", "message": "Internal server error."})
            except Exception:
                pass

    def _handle_static(self, method: str, path: str) -> None:
        if method not in ("GET", "HEAD"):
            raise ApiError(405, "method_not_allowed", "Method not allowed.")
        entry = self.app._static.get(path)
        if entry is None:
            raise ApiError(404, "not_found", "Not found.")
        data, content_type, etag = entry
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self._common_headers()
            self.end_headers()
            return
        html_extra = {"ETag": etag}
        self._send_bytes(
            200,
            data,
            content_type,
            extra_headers=html_extra,
            cache_control="no-cache",
        )

    def _handle_api(self, method: str, path: str, query: dict[str, list[str]]) -> None:
        self._require_auth()

        if path == "/api/state":
            if method not in ("GET", "HEAD"):
                raise ApiError(405, "method_not_allowed", "Method not allowed.")
            self._send_json(200, self.app.build_state())
            return

        if path == "/api/settings":
            if method == "GET":
                self._send_json(200, {"settings": self.app.public_settings()})
                return
            if method == "PUT":
                payload = self._read_json(required=True)
                try:
                    result = self.app.update_settings(payload)
                except ConfigError as exc:
                    raise ApiError(400, "invalid_setting", exc.message, {"field": exc.field}) from exc
                self._send_json(200, result)
                return
            raise ApiError(405, "method_not_allowed", "Method not allowed.")

        if path == "/api/rescan":
            if method != "POST":
                raise ApiError(405, "method_not_allowed", "Method not allowed.")
            self.app.catalog_mgr.get(force=True)
            self._send_json(200, {"ok": True})
            return

        if path == "/api/stop-all":
            if method != "POST":
                raise ApiError(405, "method_not_allowed", "Method not allowed.")
            stopped = self.app.procs.stop_all()
            self._send_json(200, {"ok": True, "stopped": len(stopped)})
            return

        match = _SCRIPT_ROUTE.match(path)
        if not match:
            raise ApiError(404, "not_found", "Unknown API endpoint.")
        sid, action = match.group(1), match.group(2)

        if action == "source":
            if method not in ("GET", "HEAD"):
                raise ApiError(405, "method_not_allowed", "Method not allowed.")
            self._send_json(200, self.app.read_script_source(sid))
            return

        if action == "logs" and method in ("GET", "HEAD"):
            raw_after = (query.get("after") or ["0"])[0]
            try:
                after = int(raw_after)
            except ValueError as exc:
                raise ApiError(400, "bad_request", "after must be an integer.") from exc
            if after < 0:
                after = 0
            data = self.app.procs.log_data(sid, after)
            if data is None:
                raise ApiError(404, "no_run", "No console output for this script yet.")
            self._send_json(200, data)
            return

        if action == "logs/download" and method == "GET":
            log_path = self.app.procs.log_path(sid)
            if not log_path:
                raise ApiError(404, "no_log", "No log file is available for this script yet.")
            self._send_log_download(log_path)
            return

        if method != "POST":
            raise ApiError(405, "method_not_allowed", "Method not allowed.")

        if action == "start":
            payload = self._read_json(required=False)
            confirm = payload.get("confirm_vram") is True
            self._send_json(200, self.app.start_script(sid, confirm))
            return
        if action == "stop":
            self._read_json(required=False)
            self._send_json(200, self.app.stop_script(sid))
            return
        if action == "restart":
            self._read_json(required=False)
            self._send_json(200, self.app.restart_script(sid))
            return
        raise ApiError(404, "not_found", "Unknown API endpoint.")

    def _send_log_download(self, log_path: str) -> None:
        filename = os.path.basename(log_path)
        try:
            size = os.path.getsize(log_path)
        except OSError as exc:
            raise ApiError(404, "no_log", "The log file is no longer available.") from exc
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Cache-Control", "no-store")
        self._common_headers()
        self.end_headers()
        try:
            with open(log_path, "rb") as fh:
                while True:
                    chunk = fh.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass


# ---------------------------------------------------------------------------
# Bootstrap helper


def build_http_server(app: DockApp) -> DockHTTPServer:
    with app._cfg_lock:
        host = app.cfg["host"]
        port = int(app.cfg["port"])
    server = DockHTTPServer((host, port), app)
    app.active_port = int(server.server_address[1])
    app.urls = build_urls(host, app.active_port)
    return server
