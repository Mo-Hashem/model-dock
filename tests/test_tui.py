"""Unit tests for the stdlib host console TUI helpers and state machine."""

from __future__ import annotations

import threading
import time
import unittest

from dock import tui
from dock.server import ApiError


class _StubProcs:
    def __init__(self, logs=None):
        self.logs = logs or {}
        self.stop_all_calls = 0

    def log_data(self, sid, after=0):
        return self.logs.get(sid)

    def stop_all(self):
        self.stop_all_calls += 1
        return []


class _StubCatalog:
    def __init__(self):
        self.forced = 0

    def get(self, force=False):
        if force:
            self.forced += 1
        return {"scriptCount": 2}


class _StubApp:
    def __init__(self, state, logs=None, vram_warn_once=False):
        self.cfg = {
            "root": r"C:\AI",
            "scanDepth": 3,
            "vramWarnPercent": 80,
            "auth": {"enabled": True, "token": "ABCD-1234-EF56-7890-1111"},
        }
        self.active_port = 11220
        self.urls = ["http://192.168.1.2:11220"]
        self._state = state
        self.procs = _StubProcs(logs)
        self.catalog_mgr = _StubCatalog()
        self.vram_warn_once = vram_warn_once
        self.calls = []
        self.done = threading.Event()

    def build_state(self):
        return self._state

    def start_script(self, sid, confirm_vram=False):
        self.calls.append(("start", sid, confirm_vram))
        if self.vram_warn_once and not confirm_vram:
            self.vram_warn_once = False
            raise ApiError(409, "vram_warning", "GPU 0 is at 92%.")
        self.done.set()
        return {"ok": True}

    def stop_script(self, sid):
        self.calls.append(("stop", sid))
        self.done.set()
        return {"ok": True}

    def restart_script(self, sid):
        self.calls.append(("restart", sid))
        self.done.set()
        return {"ok": True}


def _sample_state(*, with_active=True):
    now = time.time()
    runs = {}
    if with_active:
        runs["aaa111"] = {
            "id": "r1",
            "scriptId": "aaa111",
            "name": "qwen4-35b-a3b · tp",
            "filename": "run-tp.bat",
            "active": True,
            "stopping": False,
            "readiness": "ready",
            "status": "running",
            "startedAt": now - 95,
            "listeners": [{"port": 11227, "localOnly": False, "ready": True}],
            "stats": {"cpuPct": 12.0, "ramMb": 2048.0},
        }
    return {
        "now": now,
        "settings": {
            "root": r"C:\AI",
            "scanDepth": 3,
            "vramWarnPercent": 80,
        },
        "system": {
            "cpuPct": 14.2,
            "ramPct": 25.0,
            "ramUsedBytes": 16 * 1024 ** 3,
            "ramTotalBytes": 64 * 1024 ** 3,
            "gpus": [
                {"index": 0, "utilPct": 42.0, "memUsedMb": 14000.0, "memTotalMb": 16000.0, "memUsedPct": 87.5, "tempC": 62.0},
            ],
        },
        "runs": runs,
        "catalog": {
            "scriptCount": 2,
            "folderCount": 1,
            "allFolders": [
                {"path": "models", "disabled": False},
                {"path": "old", "disabled": True},
            ],
            "folders": [
                {
                    "path": "models",
                    "label": "models",
                    "scripts": [
                        {"id": "aaa111", "filename": "run-tp.bat", "name": "qwen4-35b-a3b · tp"},
                        {"id": "bbb222", "filename": "run.bat", "name": "inkling-2-mini"},
                    ],
                }
            ],
        },
    }


class TuiHelperTests(unittest.TestCase):
    def test_ansi_width_truncate_and_wrap(self):
        colored = "\x1b[1;32mhello world\x1b[0m"
        self.assertEqual(tui.visible_len(colored), 11)
        clipped = tui.truncate_ansi(colored, 5)
        self.assertEqual(tui.strip_ansi(clipped), "hello")
        self.assertTrue(clipped.endswith("\x1b[0m"))

        wrapped = tui.wrap_ansi("\x1b[33mabcdef\x1b[0m", 4)
        self.assertEqual([tui.strip_ansi(w) for w in wrapped], ["abcd", "ef"])
        self.assertTrue(wrapped[0].startswith("\x1b[33m") and wrapped[0].endswith("\x1b[0m"))
        self.assertTrue(wrapped[1].startswith("\x1b[33m") and wrapped[1].endswith("\x1b[0m"))

    def test_fill_bg_preserves_background_across_resets(self):
        filled = tui._fill_bg("\x1b[92mOK\x1b[0m hi", 10, "\x1b[48;5;238m")
        self.assertEqual(tui.visible_len(filled), 10)
        self.assertIn("\x1b[0m\x1b[48;5;238m", filled)
        self.assertTrue(filled.endswith("\x1b[0m"))

    def test_semantic_and_ansi_log_coloring(self):
        self.assertEqual(tui.classify_plain_log_line("[server] ready http://127.0.0.1:11227"), "ready")
        self.assertEqual(tui.classify_plain_log_line("[server] warning no api key"), "warn")
        self.assertEqual(tui.classify_plain_log_line("[server] error boom"), "error")
        self.assertEqual(tui.classify_plain_log_line("[server] live | s1 tg=100"), "accent")
        self.assertEqual(tui.classify_plain_log_line("2026-12-31 INFO started"), "info")
        self.assertEqual(tui.classify_plain_log_line("# Model Dock console | run.bat"), "dim")
        raw_ansi = "\x1b[35mcustom"
        self.assertEqual(tui.colorize_log_line(raw_ansi), "\x1b[35mcustom\x1b[0m")

    def test_telemetry_line_with_and_without_gpus(self):
        sym = tui._Symbols(unicode_ok=False)
        line = tui.format_telemetry_line(_sample_state()["system"], 120, sym, vram_warn=80)
        plain = tui.strip_ansi(line)
        self.assertIn("HOST CPU 14%", plain)
        self.assertIn("RAM 16.0G/64.0G (25%)", plain)
        self.assertIn("GPU0 42%", plain)
        self.assertIn("62C", plain)
        self.assertIn("\x1b[93m", line)  # GPU VRAM over threshold highlighted yellow

        no_gpu = tui.format_telemetry_line({"cpuPct": None, "ramPct": None, "gpuNote": "nvidia-smi not found"}, 120, sym)
        self.assertIn("nvidia-smi not found", tui.strip_ansi(no_gpu))

    def test_build_entries_pins_active_including_unlisted(self):
        state = _sample_state()
        state["runs"]["zzz999"] = {
            "id": "r2",
            "scriptId": "zzz999",
            "name": "hidden-model",
            "active": True,
            "startedAt": time.time() - 10,
        }
        entries = tui.build_entries(state)
        self.assertEqual([e["key"] for e in entries], ["run:aaa111", "run:zzz999", "cat:aaa111", "cat:bbb222"])
        self.assertEqual(entries[1]["folder"], "(unlisted)")

    def test_decode_key(self):
        seq = iter(["H", "P", "I", "Q", "G", "O", "?"])
        expected = ["UP", "DOWN", "PGUP", "PGDN", "HOME", "END", "F5"]
        for exp in expected:
            self.assertEqual(tui.decode_key("\xe0", lambda: next(seq)), exp)
        self.assertEqual(tui.decode_key("\x03", lambda: ""), "CTRL_C")
        self.assertEqual(tui.decode_key("\r", lambda: ""), "ENTER")
        self.assertEqual(tui.decode_key("\x1b", lambda: ""), "ESC")
        self.assertEqual(tui.decode_key("\t", lambda: ""), "TAB")
        self.assertEqual(tui.decode_key("R", lambda: ""), "R")


class TuiStateMachineTests(unittest.TestCase):
    def _wait_idle(self, controller):
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if not controller.busy_label:
                return
            time.sleep(0.02)
        self.fail("TUI action did not finish in time")

    def test_overview_navigation_vram_confirm_and_log_view(self):
        logs = {
            "aaa111": {
                "run": {"id": "r1", "active": True, "name": "qwen4-35b-a3b · tp"},
                "log": {"lines": ["\x1b[32mline 1\x1b[0m", "[server] warning check", "line 3", "line 4"]},
            }
        }
        app = _StubApp(_sample_state(), logs=logs, vram_warn_once=True)
        controller = tui.DockTUI(app, size_fn=lambda: (100, 24), unicode_ok=True)
        controller.refresh_state(force=True)
        self.assertEqual(controller.selected_key, "run:aaa111")

        # Render overview and ensure composed name + hidden folder count appear
        frame = tui.strip_ansi(controller.render_frame())
        self.assertIn("RUNNING NOW (1)", frame)
        self.assertIn("qwen4-35b-a3b · tp", frame)
        self.assertIn("1 hidden", frame)

        # Open logs with Enter, scroll up to pause follow, toggle wrap, return with Esc
        controller.handle_key("ENTER")
        self.assertEqual(controller.mode, "logs")
        log_frame = tui.strip_ansi(controller.render_frame())
        self.assertIn("FOLLOW", log_frame)
        self.assertIn("line 1", log_frame)

        controller.handle_key("UP")
        self.assertFalse(controller.log_follow)
        self.assertEqual(controller.log_scroll_back, 1)
        controller.handle_key("w")
        self.assertTrue(controller.log_wrap)
        controller.handle_key("f")
        self.assertTrue(controller.log_follow)
        controller.handle_key("ESC")
        self.assertEqual(controller.mode, "overview")

        # Navigate down to stopped catalog entry bbb222, start -> triggers VRAM prompt -> confirm y
        controller.handle_key("DOWN")  # cat:aaa111
        controller.handle_key("DOWN")  # cat:bbb222
        self.assertEqual(controller.selected_key, "cat:bbb222")
        controller.handle_key("s")
        self._wait_idle(controller)
        self.assertIsNotNone(controller.prompt)
        controller.handle_key("y")
        self._wait_idle(controller)
        self.assertIn(("start", "bbb222", False), app.calls)
        self.assertIn(("start", "bbb222", True), app.calls)

        # Quit prompts because aaa111 is active; 'n' cancels, 'q' + 'y' quits
        controller.handle_key("q")
        self.assertIsNotNone(controller.prompt)
        self.assertFalse(controller.should_quit)
        controller.handle_key("n")
        self.assertFalse(controller.should_quit)
        controller.handle_key("q")
        controller.handle_key("y")
        self.assertTrue(controller.should_quit)

    def test_quit_immediately_when_no_active_runs(self):
        app = _StubApp(_sample_state(with_active=False))
        controller = tui.DockTUI(app, size_fn=lambda: (90, 22), unicode_ok=False)
        controller.refresh_state(force=True)
        controller.handle_key("q")
        self.assertTrue(controller.should_quit)

    def test_render_unicode_and_ascii_compact_terminal(self):
        app = _StubApp(_sample_state())
        for uni in (True, False):
            controller = tui.DockTUI(app, size_fn=lambda: (50, 14), unicode_ok=uni)
            controller.refresh_state(force=True)
            frame = controller.render_frame()
            self.assertEqual(len(frame.split("\n")), 14)


if __name__ == "__main__":
    unittest.main()
