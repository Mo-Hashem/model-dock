"""Log buffer, process containment and stop behaviour (Windows integration)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from dock import procs

REPO = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def port_open(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.3)
        try:
            sock.connect(("127.0.0.1", port))
            return True
        except OSError:
            return False


class LogBufferTests(unittest.TestCase):
    def test_sequence_and_incremental_tail(self):
        buf = procs.LogBuffer()
        for i in range(1, 4):
            buf.append(f"line {i}")
        first = buf.tail(0)
        self.assertEqual(first["lines"], ["line 1", "line 2", "line 3"])
        self.assertEqual(first["firstSeq"], 1)
        self.assertEqual(first["lastSeq"], 3)
        self.assertEqual(first["nextSeq"], 4)
        self.assertFalse(first["reset"])
        self.assertEqual(buf.tail(1)["lines"], ["line 2", "line 3"])
        self.assertEqual(buf.tail(3)["lines"], [])
        self.assertEqual(buf.tail(-5)["lines"], first["lines"])
        self.assertEqual(buf.tail("not-a-number")["lines"], first["lines"])

    def test_line_limit_marks_reset(self):
        buf = procs.LogBuffer(max_lines=3, max_bytes=1024 * 1024)
        for i in range(1, 6):
            buf.append(f"line {i}")
        tail = buf.tail(0)
        self.assertEqual(tail["lines"], ["line 3", "line 4", "line 5"])
        self.assertTrue(tail["reset"])
        self.assertEqual(tail["firstSeq"], 3)
        # An after value at/after the drop point does not reset.
        self.assertFalse(buf.tail(2)["reset"])
        self.assertEqual(buf.tail(2)["lines"], ["line 3", "line 4", "line 5"])
        self.assertEqual(buf.tail(4)["lines"], ["line 5"])

    def test_byte_limit(self):
        buf = procs.LogBuffer(max_lines=100, max_bytes=10)
        buf.append("aaaa")  # 5 bytes
        buf.append("aaaa")  # 10 bytes
        buf.append("bb")  # 13 -> oldest dropped
        tail = buf.tail(0)
        self.assertEqual(tail["lines"], ["aaaa", "bb"])
        self.assertTrue(tail["reset"])

    def test_clean_output_line(self):
        self.assertEqual(procs._clean_output_line("\x1b[31mred\x1b[0m"), "red")
        self.assertEqual(procs._clean_output_line("50%\r100%"), "100%")
        self.assertEqual(procs._clean_output_line("plain  "), "plain")
        self.assertEqual(procs._clean_output_line("\r"), "")

    def test_clean_display_line_preserves_sgr_only(self):
        self.assertEqual(procs._clean_display_line("\x1b[31mred\x1b[0m"), "\x1b[31mred\x1b[0m")
        self.assertEqual(procs._clean_display_line("\x1b[2K\x1b[1;32mok\x1b[0m  "), "\x1b[1;32mok\x1b[0m")
        self.assertEqual(procs._clean_display_line("\x1b]0;title\x07\x1b[36mcyan\x1b[0m"), "\x1b[36mcyan\x1b[0m")
        self.assertEqual(procs._clean_display_line("\x1b[31m50%\r\x1b[32m100%\x1b[0m"), "\x1b[32m100%\x1b[0m")


@unittest.skipUnless(os.name == "nt", "Windows process control")
class TreeSafetyTests(unittest.TestCase):
    """Deterministic tests for the creation-time filtering in _tree_from_map."""

    def _run_filter(self, known, pmap, created, not_before=1000):
        with tempfile.TemporaryDirectory(prefix="dock-test-tree-") as tmp:
            pm = procs.ProcessManager(Path(tmp) / "logs")
            original = procs.ProcessManager._pid_create_time
            procs.ProcessManager._pid_create_time = staticmethod(lambda pid: created.get(pid))
            try:
                return pm._tree_from_map(None, dict(known), pmap, not_before)
            finally:
                procs.ProcessManager._pid_create_time = staticmethod(original)

    def test_unrelated_older_subtree_is_pruned(self):
        # Dead seed 100 is reused as original parent of an old unrelated process
        # (300, created before the run) and of a genuine detached child (200).
        # 400 is a child of the old process and must be pruned with it; 500 is a
        # genuine grandchild of 200 and must be kept.
        pmap = {200: 100, 300: 100, 400: 300, 500: 200}
        created = {200: 1600, 300: 500, 400: 1700, 500: 1800}
        known, live = self._run_filter({100: 1500}, pmap, created)
        self.assertIn(200, live)
        self.assertIn(500, live)
        self.assertNotIn(300, live)
        self.assertNotIn(400, live)
        self.assertIn(200, known)
        self.assertIn(500, known)
        self.assertNotIn(300, known)
        self.assertNotIn(400, known)

    def test_reused_pid_is_dropped(self):
        # PID 100 is alive again but with a different creation time: reused.
        known, live = self._run_filter({100: 1500}, {100: 4}, {100: 9999})
        self.assertNotIn(100, live)
        self.assertNotIn(100, known)

    def test_older_alive_known_pid_is_dropped(self):
        known, live = self._run_filter({100: 500}, {100: 4}, {100: 500})
        self.assertNotIn(100, live)
        self.assertNotIn(100, known)


@unittest.skipUnless(os.name == "nt", "Windows process control")
class ProcessManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dock-test-procs-"))
        self.logs = self.tmp / "logs"
        self.pm = procs.ProcessManager(self.logs)
        self.addCleanup(self.pm.shutdown)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_script(self, name: str, port: int | None = None):
        folder = self.tmp / name
        folder.mkdir(parents=True, exist_ok=True)
        if port is None:
            child = (
                "import time\n"
                f"print('{name} starting', flush=True)\n"
                "time.sleep(0.2)\n"
                f"print('{name} ready', flush=True)\n"
                "time.sleep(120)\n"
            )
        else:
            child = (
                "import os, socket, time\n"
                f"s=socket.socket(); s.bind(('127.0.0.1', {port})); s.listen(1)\n"
                "print('listening', os.getpid(), flush=True)\n"
                "time.sleep(300)\n"
            )
        (folder / "child.py").write_text(child, encoding="utf-8")
        bat = folder / f"run_{name}.bat"
        bat.write_bytes(b"@echo off\r\npython \"%~dp0child.py\"\r\n")
        script = {
            "id": hashlib.sha1(name.encode("utf-8")).hexdigest()[:16],
            "name": name,
            "filename": bat.name,
            "relPath": bat.name,
        }
        return script, str(bat)

    def wait_for(self, predicate, timeout=20.0, message="condition not met"):
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.1)
        self.fail(message)

    def wait_log(self, sid: str, needle: str):
        def check():
            data = self.pm.log_data(sid, 0)
            if data and any(needle in line for line in data["log"]["lines"]):
                return data
            return None

        return self.wait_for(check, message=f"log line {needle!r} never appeared")

    def test_start_stop_and_log_file(self):
        script, bat = self.make_script("alpha")
        run = self.pm.start(script, bat)
        self.assertTrue(run["active"])
        self.assertEqual(run["status"], "running")
        self.wait_log(script["id"], "alpha ready")

        info = self.pm.active_job_info()
        self.assertIn(script["id"], info)
        self.assertGreaterEqual(len(info[script["id"]]["pids"]), 1)
        self.assertEqual(self.pm.active_job_pids()[script["id"]], info[script["id"]]["pids"])

        current = self.pm.get_run(script["id"])
        self.assertTrue(current["active"])
        log_path = self.pm.log_path(script["id"])
        self.assertIsNotNone(log_path)
        self.assertTrue(Path(log_path).is_file())
        self.assertIn("Model Dock console", Path(log_path).read_text(encoding="utf-8"))

        stopped = self.pm.stop(script["id"])
        self.assertEqual(stopped["status"], "stopped")
        self.assertTrue(stopped["stoppedByUser"])
        self.assertFalse(stopped["active"])
        self.assertIsNotNone(stopped["exitCode"])
        self.assertEqual(self.pm.active_job_info(), {})
        self.assertEqual(self.pm.get_run(script["id"])["status"], "stopped")
        # Incremental log reads still work after the run ended.
        data = self.pm.log_data(script["id"], 0)
        self.assertIn("alpha ready", data["log"]["lines"])
        self.assertEqual(self.pm.log_data("0" * 16, 0), None)

    def test_already_running_and_not_running_errors(self):
        script, bat = self.make_script("beta")
        self.pm.start(script, bat)
        self.wait_log(script["id"], "beta ready")
        with self.assertRaises(procs.ProcessError) as ctx:
            self.pm.start(script, bat)
        self.assertEqual(ctx.exception.code, "already_running")
        self.pm.stop(script["id"])
        with self.assertRaises(procs.ProcessError) as ctx:
            self.pm.stop(script["id"])
        self.assertEqual(ctx.exception.code, "not_running")

    def test_shutdown_stops_everything(self):
        first, bat1 = self.make_script("gamma")
        second, bat2 = self.make_script("delta")
        self.pm.start(first, bat1)
        self.pm.start(second, bat2)
        self.wait_log(first["id"], "gamma ready")
        self.wait_log(second["id"], "delta ready")
        self.pm.shutdown()
        self.assertEqual(self.pm.active_job_info(), {})
        self.assertFalse(self.pm.get_run(first["id"])["active"])
        self.assertFalse(self.pm.get_run(second["id"])["active"])

    def test_escaped_store_python_child_is_contained_and_stopped(self):
        port = free_port()
        script, bat = self.make_script("epsilon", port=port)
        self.pm.start(script, bat)
        sid = script["id"]

        def child_ready():
            data = self.pm.log_data(sid, 0)
            if not data:
                return None
            for line in data["log"]["lines"]:
                match = re.fullmatch(r"listening (\d+)", line)
                if match and port_open(port):
                    return int(match.group(1))
            return None

        child_pid = self.wait_for(child_ready, message="child server never listened")
        run = self.pm._active[sid]
        primary = set(self.pm._job_pids(run.hjob))
        if child_pid not in primary:
            # Store-alias python escaped the primary job: the watcher must jail it.
            self.wait_for(lambda: run.hjail is not None and child_pid in run.jailed_pids,
                          message="escaped child was never moved into the jail job")
            self.assertNotIn(child_pid, set(self.pm._job_pids(run.hjob)))
            self.assertIn(child_pid, set(self.pm._job_pids(run.hjail)))

        self.pm.stop(sid)
        self.wait_for(lambda: not port_open(port), timeout=5, message="port still open after stop")
        self.assertNotIn(child_pid, procs.snapshot_processes())

    def test_detached_start_child_is_tracked_and_stopped(self):
        """`start`-detached child whose parent cmd exits immediately.

        Regression test: Toolhelp keeps the original parent PID, so the child
        must stay discoverable even after cmd has exited and the watcher has
        moved on. Stopping the run must still kill it.
        """
        port = free_port()
        folder = self.tmp / "detached"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "child.py").write_text(
            "import os, socket, time\n"
            f"s=socket.socket(); s.bind(('127.0.0.1', {port})); s.listen(1)\n"
            "print('listening', os.getpid(), flush=True)\n"
            "time.sleep(300)\n",
            encoding="utf-8",
        )
        bat = folder / "run_detached.bat"
        bat.write_bytes(b"@echo off\r\nstart \"\" /b python \"%~dp0child.py\"\r\necho parent done\r\n")
        script = {
            "id": hashlib.sha1(b"detached").hexdigest()[:16],
            "name": "detached",
            "filename": bat.name,
            "relPath": bat.name,
        }
        self.pm.start(script, str(bat))
        sid = script["id"]

        def child_pid():
            data = self.pm.log_data(sid, 0)
            if not data:
                return None
            for line in data["log"]["lines"]:
                parts = line.split()
                if len(parts) == 2 and parts[0] == "listening":
                    pid = int(parts[1])
                    if port_open(port) and pid in self.pm.active_job_pids().get(sid, []):
                        return pid
            return None

        pid = self.wait_for(child_pid, message="detached child was never tracked")
        self.pm.stop(sid)
        self.wait_for(lambda: not port_open(port), timeout=5, message="detached child port still open after stop")
        self.assertNotIn(pid, procs.snapshot_processes())

    def test_escaped_child_dies_when_manager_process_is_killed(self):
        port = free_port()
        script, bat = self.make_script("zeta", port=port)
        helper = self.tmp / "manager_helper.py"
        helper.write_text(
            "import json, sys, time\n"
            f"sys.path.insert(0, {str(REPO)!r})\n"
            "from dock.procs import ProcessManager\n"
            "pm = ProcessManager(sys.argv[2])\n"
            "script = {'id': 'aaaaaaaaaaaaaaaa', 'name': 't', 'filename': 'run_zeta.bat', 'relPath': 'run_zeta.bat'}\n"
            "pm.start(script, sys.argv[1])\n"
            "time.sleep(3)\n"
            "print('PIDS ' + json.dumps(pm.active_job_info()), flush=True)\n"
            "time.sleep(300)\n",
            encoding="utf-8",
        )
        proc = subprocess.Popen(
            [sys.executable, str(helper), bat, str(self.tmp / "helper-logs")],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        pids = None
        deadline = time.time() + 25
        while time.time() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            if line.startswith("PIDS "):
                pids = json.loads(line[5:])
                break
        self.assertIsNotNone(pids, "manager helper did not report process ids")
        info = pids.get(script["id"]) or pids.get("aaaaaaaaaaaaaaaa")
        self.assertIsNotNone(info)
        self.wait_for(lambda: port_open(port), timeout=5, message="child port never opened")

        proc.kill()
        proc.wait(timeout=5)
        proc.stdout.close()
        proc.stderr.close()
        self.wait_for(lambda: not port_open(port), timeout=6, message="escaped child survived manager kill")
        child_pids = [pid for pid in info["pids"] if pid in procs.snapshot_processes()]
        self.assertEqual(child_pids, [])


if __name__ == "__main__":
    unittest.main()
