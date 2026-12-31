"""End-to-end HTTP API tests against a real DockApp on an ephemeral port."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from dock.config import load_config
from dock.server import DockApp, build_http_server

REPO = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def gpu(index=0, pct=56.2):
    used = round(16000.0 * pct / 100.0, 1)
    return {
        "index": index,
        "name": f"Test GPU {index}",
        "utilPct": 5.0,
        "memUsedMb": used,
        "memTotalMb": 16000.0,
        "memUsedPct": pct,
        "tempC": 60.0,
    }


class StubMonitor:
    """Deterministic stand-in for SystemMonitor (no nvidia-smi in tests)."""

    def __init__(self, gpus=None, error=None):
        self.gpus = list(gpus or [])
        self.error = error
        self.touches = 0
        self.started = False

    def touch(self):
        self.touches += 1

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def snapshot(self):
        return {
            "ts": time.time(),
            "cpuPct": 12.3,
            "ramUsedBytes": 1024,
            "ramTotalBytes": 2048,
            "ramPct": 50.0,
            "gpus": [dict(g) for g in self.gpus],
            "gpuAvailable": bool(self.gpus),
            "gpuNote": None if self.gpus else (self.error or "GPU telemetry unavailable"),
            "perRun": {},
            "probes": {},
        }

    def vram_for_launch(self, max_age=1.5):
        return [dict(g) for g in self.gpus], self.error


@unittest.skipUnless(os.name == "nt", "Model Dock is a Windows application")
class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dock-test-server-"))
        self.root = self.tmp / "launchers"
        self.root.mkdir()
        self.make_launcher("alpha")
        (self.root / "sub").mkdir()
        self.make_launcher("beta", folder=self.root / "sub")

        cfg = load_config(
            self.tmp / "config.json",
            overrides={"root": str(self.root), "host": "127.0.0.1", "port": free_port(), "vramWarnPercent": 85},
        )
        self.app = DockApp(cfg)
        self.app.monitor = StubMonitor()
        self.httpd = build_http_server(self.app)
        self.port = self.httpd.server_address[1]
        self.token = cfg["auth"]["token"]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.app.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- helpers -----------------------------------------------------------

    def make_launcher(self, name, folder=None):
        folder = folder or self.root
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"child_{name}.py").write_text(
            "import time\n"
            f"print('{name} starting', flush=True)\n"
            "time.sleep(0.2)\n"
            f"print('{name} ready', flush=True)\n"
            "time.sleep(120)\n",
            encoding="utf-8",
        )
        (folder / f"run_{name}.bat").write_bytes(
            f"@echo off\r\npython \"%~dp0child_{name}.py\"\r\n".encode("utf-8")
        )

    def script_id(self, filename):
        state = self.json("GET", "/api/state")[2]
        for folder in state["catalog"]["folders"]:
            for script in folder["scripts"]:
                if script["filename"] == filename:
                    return script["id"]
        self.fail(f"script {filename} not in catalog")

    def req(self, method, path, body=None, auth=True, raw_body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        request_headers = dict(headers or {})
        if auth and "Authorization" not in request_headers:
            request_headers["Authorization"] = "Bearer " + self.token
        data = raw_body
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        elif raw_body is not None:
            request_headers.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=request_headers)
        res = conn.getresponse()
        payload = res.read()
        response_headers = {k.lower(): v for k, v in res.getheaders()}
        status = res.status
        conn.close()
        return status, response_headers, payload

    def json(self, method, path, body=None, auth=True, raw_body=None, headers=None):
        status, headers_out, payload = self.req(method, path, body, auth, raw_body, headers)
        try:
            parsed = json.loads(payload or b"{}")
        except json.JSONDecodeError:
            self.fail(f"{method} {path} returned non-JSON ({status}): {payload[:200]!r}")
        return status, headers_out, parsed

    def wait_log(self, sid, needle, timeout=25):
        deadline = time.time() + timeout
        while time.time() < deadline:
            status, _headers, data = self.json("GET", f"/api/scripts/{sid}/logs?after=0")
            if status == 200 and any(needle in line for line in data["log"]["lines"]):
                return data
            time.sleep(0.2)
        self.fail(f"log line {needle!r} never appeared")

    # -- authentication ----------------------------------------------------

    def test_auth_required_and_token_normalization(self):
        status, _h, data = self.json("GET", "/api/state", auth=False)
        self.assertEqual(status, 401)
        self.assertEqual(data["error"], "unauthorized")

        status, _h, _d = self.json("GET", "/api/state", headers={"Authorization": "Bearer AAAA-BBBB-CCCC-DDDD-EEEE"})
        self.assertEqual(status, 401)
        status, _h, _d = self.json("GET", "/api/state", headers={"Authorization": "Basic abc"})
        self.assertEqual(status, 401)

        normalized = self.token.replace("-", "").lower()
        spaced = "  " + normalized[:4] + " " + normalized[4:8] + "-" + normalized[8:]
        status, _h, data = self.json("GET", "/api/state", headers={"Authorization": "Bearer " + spaced})
        self.assertEqual(status, 200)
        self.assertIn("catalog", data)

    def test_auth_can_be_disabled(self):
        self.app.cfg["auth"]["enabled"] = False
        try:
            status, _h, _d = self.json("GET", "/api/state", auth=False)
            self.assertEqual(status, 200)
        finally:
            self.app.cfg["auth"]["enabled"] = True
        status, _h, _d = self.json("GET", "/api/state", auth=False)
        self.assertEqual(status, 401)

    # -- static files ------------------------------------------------------

    def test_static_index_security_headers_and_etag(self):
        status, headers, payload = self.req("GET", "/", auth=False)
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        self.assertEqual(headers["cache-control"], "no-cache")
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertIn("default-src 'self'", headers["content-security-policy"])
        self.assertIn(b"Model Dock", payload)
        etag = headers["etag"]

        status, headers304, payload304 = self.req("GET", "/", auth=False, headers={"If-None-Match": etag})
        self.assertEqual(status, 304)
        self.assertEqual(payload304, b"")

        status, head_headers, head_payload = self.req("HEAD", "/", auth=False)
        self.assertEqual(status, 200)
        self.assertEqual(head_payload, b"")
        self.assertEqual(int(head_headers["content-length"]), len(payload))

        status, js_headers, js_payload = self.req("GET", "/static/app.js", auth=False)
        self.assertEqual(status, 200)
        self.assertIn("javascript", js_headers["content-type"])
        self.assertGreater(len(js_payload), 1000)
        status, icon_headers, _p = self.req("GET", "/favicon.svg", auth=False)
        self.assertEqual(status, 200)
        self.assertIn("svg", icon_headers["content-type"])

        status, _h, data = self.json("GET", "/no-such-page", auth=False)
        self.assertEqual(status, 404)
        self.assertEqual(data["error"], "not_found")

    # -- state -------------------------------------------------------------

    def test_state_shape(self):
        status, _h, state = self.json("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["catalog"]["scriptCount"], 2)
        self.assertEqual(state["catalog"]["folderCount"], 2)
        self.assertEqual(state["runs"], {})
        self.assertEqual(state["system"]["cpuPct"], 12.3)
        self.assertEqual(state["system"]["gpus"], [])
        self.assertEqual(state["settings"]["port"], self.port)
        self.assertEqual(state["settings"]["activePort"], self.port)
        self.assertEqual(state["settings"]["urls"], [f"http://localhost:{self.port}"])
        self.assertIsInstance(state["now"], float)
        self.assertGreater(self.app.monitor.touches, 0)

    # -- settings ----------------------------------------------------------

    def test_settings_put_persists_and_validates(self):
        status, _h, data = self.json("GET", "/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(data["settings"]["scanDepth"], 3)

        status, _h, data = self.json("PUT", "/api/settings", {"scanDepth": 4, "vramWarnPercent": 70})
        self.assertEqual(status, 200)
        self.assertEqual(set(data["changed"]), {"scanDepth", "vramWarnPercent"})
        self.assertFalse(data["restartRequired"])
        self.assertEqual(data["settings"]["scanDepth"], 4)
        on_disk = json.loads((self.tmp / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["scanDepth"], 4)
        self.assertEqual(on_disk["vramWarnPercent"], 70)

        status, _h, data = self.json("PUT", "/api/settings", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["changed"], [])
        self.assertEqual(data["message"], "No changes.")

        for payload, field in (({"scanDepth": 11}, "scanDepth"), ({"port": 0}, "port"), ({"vramWarnPercent": 101}, "vramWarnPercent"), ({"host": "x"}, "host")):
            with self.subTest(payload=payload):
                status, _h, data = self.json("PUT", "/api/settings", payload)
                self.assertEqual(status, 400)
                self.assertEqual(data["error"], "invalid_setting")
                self.assertEqual(data["field"], field)

        status, _h, data = self.json("PUT", "/api/settings", raw_body=b"[1,2]")
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "bad_request")

    def test_settings_enabled_folders_whitelist_filters_catalog(self):
        self.make_launcher("gamma", folder=self.root / "other")
        status, _h, data = self.json("PUT", "/api/settings", {"enabledFolders": ["sub"]})
        self.assertEqual(status, 200)
        self.assertEqual(data["changed"], ["enabledFolders"])
        self.assertEqual(data["settings"]["enabledFolders"], ["sub"])
        _s, _h, state = self.json("GET", "/api/state")
        self.assertEqual(state["catalog"]["scriptCount"], 2)
        self.assertEqual([f["path"] for f in state["catalog"]["folders"]], ["", "sub"])
        all_paths = {f["path"]: f["enabled"] for f in state["catalog"]["allFolders"]}
        self.assertTrue(all_paths["sub"])
        self.assertFalse(all_paths["other"])
        on_disk = json.loads((self.tmp / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["enabledFolders"], ["sub"])

        status, _h, data = self.json("PUT", "/api/settings", {"enabledFolders": []})
        self.assertEqual(status, 200)
        _s, _h, state = self.json("GET", "/api/state")
        self.assertEqual(state["catalog"]["scriptCount"], 1)
        self.assertEqual([f["path"] for f in state["catalog"]["folders"]], [""])

        status, _h, data = self.json("PUT", "/api/settings", {"enabledFolders": ["../nope"]})
        self.assertEqual(status, 400)
        self.assertEqual(data["field"], "enabledFolders")

        status, _h, data = self.json("PUT", "/api/settings", {"enabledFolders": None})
        self.assertEqual(status, 200)
        _s, _h, state = self.json("GET", "/api/state")
        self.assertEqual(state["catalog"]["scriptCount"], 3)

    def test_settings_port_change_requires_restart(self):
        new_port = free_port()
        status, _h, data = self.json("PUT", "/api/settings", {"port": new_port})
        self.assertEqual(status, 200)
        self.assertEqual(data["changed"], ["port"])
        self.assertTrue(data["restartRequired"])
        self.assertIn("Restart Model Dock", data["message"])
        self.assertEqual(data["settings"]["port"], new_port)
        self.assertEqual(data["settings"]["activePort"], self.port)
        on_disk = json.loads((self.tmp / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["port"], new_port)

    # -- catalog actions ---------------------------------------------------

    def test_rescan_and_stop_all(self):
        self.make_launcher("gamma")
        status, _h, data = self.json("POST", "/api/rescan", {})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        _s, _h, state = self.json("GET", "/api/state")
        self.assertEqual(state["catalog"]["scriptCount"], 3)

        status, _h, data = self.json("POST", "/api/stop-all", {})
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True, "stopped": 0})

    # -- launch, VRAM warning, logs ---------------------------------------

    def test_vram_warning_confirm_launch_and_stop(self):
        sid = self.script_id("run_alpha.bat")
        self.app.monitor.gpus = [gpu(0, 56.2), gpu(1, 10.0)]
        self.app.cfg["vramWarnPercent"] = 50

        status, _h, data = self.json("POST", f"/api/scripts/{sid}/start", {})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"], "vram_warning")
        self.assertEqual(data["vram"]["thresholdPct"], 50)
        self.assertEqual(len(data["vram"]["gpus"]), 2)
        self.assertIn("GPU 0", data["message"])
        _s, _h, state = self.json("GET", "/api/state")
        self.assertFalse(any(r["active"] for r in state["runs"].values()))

        status, _h, data = self.json("POST", f"/api/scripts/{sid}/start", {"confirm_vram": True})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["run"]["active"])
        run_id = data["run"]["id"]
        self.wait_log(sid, "alpha ready")

        status, _h, data = self.json("POST", f"/api/scripts/{sid}/stop", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["run"]["status"], "stopped")
        self.assertTrue(data["run"]["stoppedByUser"])
        self.assertNotEqual(data["run"]["id"], None)

        # Threshold 0 disables the warning entirely.
        self.app.cfg["vramWarnPercent"] = 0
        status, _h, data = self.json("POST", f"/api/scripts/{sid}/start", {})
        self.assertEqual(status, 200)
        self.json("POST", f"/api/scripts/{sid}/stop", {})
        self.assertEqual(run_id is not None, True)

    def test_already_running_restart_and_not_running(self):
        sid = self.script_id("run_alpha.bat")
        status, _h, data = self.json("POST", f"/api/scripts/{sid}/start", {})
        self.assertEqual(status, 200)
        first_id = data["run"]["id"]
        self.wait_log(sid, "alpha ready")

        status, _h, data = self.json("POST", f"/api/scripts/{sid}/start", {})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"], "already_running")

        status, _h, data = self.json("POST", f"/api/scripts/{sid}/restart", {})
        self.assertEqual(status, 200)
        self.assertNotEqual(data["run"]["id"], first_id)
        self.wait_log(sid, "alpha starting")

        status, _h, data = self.json("POST", f"/api/scripts/{sid}/stop", {})
        self.assertEqual(status, 200)
        status, _h, data = self.json("POST", f"/api/scripts/{sid}/restart", {})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"], "not_running")

    def test_logs_incremental_and_download(self):
        (self.root / "child_alpha.py").write_text(
            "import time\n"
            "print('\\x1b[32malpha starting\\x1b[0m', flush=True)\n"
            "time.sleep(0.2)\n"
            "print('alpha ready', flush=True)\n"
            "time.sleep(120)\n",
            encoding="utf-8",
        )
        sid = self.script_id("run_alpha.bat")
        status, _h, data = self.json("POST", f"/api/scripts/{sid}/start", {})
        self.assertEqual(status, 200)
        first = self.wait_log(sid, "alpha ready")
        lines = first["log"]["lines"]
        self.assertIn("\x1b[32malpha starting\x1b[0m", lines[0])
        next_seq = first["log"]["nextSeq"]

        status, _h, data = self.json("GET", f"/api/scripts/{sid}/logs?after={next_seq}")
        self.assertEqual(status, 200)
        self.assertEqual(data["log"]["lines"], [])
        self.assertFalse(data["log"]["reset"])
        self.assertEqual(data["log"]["lastSeq"], next_seq - 1)

        status, _h, data = self.json("GET", f"/api/scripts/{sid}/logs?after=abc")
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "bad_request")

        status, headers, payload = self.req("GET", f"/api/scripts/{sid}/logs/download")
        self.assertEqual(status, 200)
        self.assertIn("text/plain", headers["content-type"])
        self.assertIn("attachment", headers["content-disposition"])
        self.assertTrue(headers["content-disposition"].endswith('.log"'))
        text = payload.decode("utf-8")
        self.assertIn("Model Dock console", text)
        self.assertIn("run_alpha.bat", text)
        self.assertIn("alpha ready", text)
        self.assertNotIn("\x1b[32m", text)

        self.json("POST", f"/api/scripts/{sid}/stop", {})

    # -- script source preview ---------------------------------------------

    def test_script_source_preview_auth_and_truncation(self):
        sid = self.script_id("run_alpha.bat")
        status, _h, data = self.json("GET", f"/api/scripts/{sid}/source", auth=False)
        self.assertEqual(status, 401)

        status, _h, data = self.json("GET", f"/api/scripts/{sid}/source")
        self.assertEqual(status, 200)
        self.assertEqual(data["script"]["filename"], "run_alpha.bat")
        self.assertIn("child_alpha.py", data["content"])
        self.assertFalse(data["truncated"])
        self.assertGreaterEqual(data["lineCount"], 2)
        self.assertGreater(data["sizeBytes"], 0)

        status, _h, head_body = self.req("HEAD", f"/api/scripts/{sid}/source")
        self.assertEqual(status, 200)
        self.assertEqual(head_body, b"")

        status, _h, _d = self.json("POST", f"/api/scripts/{sid}/source", {})
        self.assertEqual(status, 405)

        status, _h, data = self.json("GET", "/api/scripts/0000000000000000/source")
        self.assertEqual(status, 404)

        big_bat = self.root / "run_big.bat"
        big_bat.write_text("@echo off\r\n" + ("rem " + "x" * 120 + "\r\n") * 2500, encoding="utf-8")
        self.json("POST", "/api/rescan", {})
        big_sid = self.script_id("run_big.bat")
        status, _h, data = self.json("GET", f"/api/scripts/{big_sid}/source")
        self.assertEqual(status, 200)
        self.assertTrue(data["truncated"])
        self.assertLessEqual(len(data["content"].encode("utf-8")), 256 * 1024 + 4)

    # -- routing and bad requests -----------------------------------------

    def test_unknown_scripts_and_routes(self):
        status, _h, data = self.json("POST", "/api/scripts/0000000000000000/start", {})
        self.assertEqual(status, 404)
        self.assertEqual(data["error"], "not_found")

        status, _h, data = self.json("GET", "/api/scripts/0000000000000000/logs")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"], "no_run")
        status, _h, data = self.json("GET", "/api/scripts/0000000000000000/logs/download")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"], "no_log")

        status, _h, data = self.json("POST", "/api/scripts/not-a-sid/start", {})
        self.assertEqual(status, 404)
        status, _h, data = self.json("GET", "/api/nope")
        self.assertEqual(status, 404)

    def test_bad_json_oversized_body_and_methods(self):
        sid = self.script_id("run_alpha.bat")
        status, _h, data = self.json("PUT", "/api/settings", raw_body=b"{bad json")
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "bad_request")

        status, _h, data = self.json("POST", f"/api/scripts/{sid}/start", raw_body=b"x" * 40000)
        self.assertEqual(status, 413)
        self.assertEqual(data["error"], "too_large")

        status, _h, data = self.json("GET", f"/api/scripts/{sid}/start")
        self.assertEqual(status, 405)
        status, _h, data = self.json("POST", "/api/state", {})
        self.assertEqual(status, 405)
        status, _h, data = self.json("OPTIONS", "/api/state")
        self.assertEqual(status, 405)
        status, _h, data = self.json("POST", "/api/scripts/0000000000000000/unknown", {})
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
