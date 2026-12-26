"""TCP listener discovery and HTTP readiness probes (Windows integration)."""

from __future__ import annotations

import os
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from dock import probes


@unittest.skipUnless(os.name == "nt", "Windows-only listener table")
class ProbeTests(unittest.TestCase):
    # -- helpers -----------------------------------------------------------

    def start_http(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, server.server_address[1]

    def raw_server(self, payload: bytes):
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]

        def serve():
            try:
                conn, _ = listener.accept()
                with conn:
                    conn.recv(1024)
                    conn.sendall(payload)
            except OSError:
                pass

        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(listener.close)
        return port

    # -- pure helpers ------------------------------------------------------

    def test_is_local_only(self):
        for bind in ("127.0.0.1", "127.1.2.3", "::1", "::ffff:127.0.0.1"):
            self.assertTrue(probes.is_local_only(bind), bind)
        for bind in ("0.0.0.0", "192.168.1.2", "::", "2001:db8::1"):
            self.assertFalse(probes.is_local_only(bind), bind)

    def test_probe_host(self):
        self.assertEqual(probes.probe_host({"bind": "0.0.0.0", "family": "ipv4"}), "127.0.0.1")
        self.assertEqual(probes.probe_host({"bind": "::", "family": "ipv6"}), "::1")
        self.assertEqual(probes.probe_host({"bind": "::ffff:127.0.0.1", "family": "ipv6"}), "127.0.0.1")
        self.assertEqual(probes.probe_host({"bind": "192.168.1.2", "family": "ipv4"}), "192.168.1.2")
        self.assertEqual(probes.probe_host({"bind": "2001:db8::1", "family": "ipv6"}), "2001:db8::1")

    # -- HTTP status probe -------------------------------------------------

    def test_http_status(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/missing":
                    self.send_response(404)
                else:
                    self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        _server, port = self.start_http(Handler)
        self.assertEqual(probes.http_status("127.0.0.1", port, "/"), ("status", 200))
        self.assertEqual(probes.http_status("127.0.0.1", port, "/missing"), ("status", 404))

    def test_http_status_error_and_timeout(self):
        port = self.raw_server(b"not an http response\r\n")
        self.assertEqual(probes.http_status("127.0.0.1", port), ("error", None))

        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        closed_port = closed.getsockname()[1]
        closed.close()
        # A closed port can be refused immediately or time out (firewall);
        # both mean "no HTTP response".
        kind, status = probes.http_status("127.0.0.1", closed_port, timeout=0.3)
        self.assertIn(kind, ("error", "timeout"))
        self.assertIsNone(status)

    # -- readiness ---------------------------------------------------------

    def test_probe_listener_paths(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/health":
                    self.send_response(503)
                elif self.path == "/v1/models":
                    self.send_response(200)
                else:
                    self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        _server, port = self.start_http(Handler)
        # /health fails but /v1/models answers 200 -> ready.
        self.assertTrue(probes.probe_listener({"bind": "127.0.0.1", "port": port, "family": "ipv4"}))
        # 0.0.0.0 binds are probed through loopback.
        self.assertTrue(probes.probe_listener({"bind": "0.0.0.0", "port": port, "family": "ipv4"}))

        class NotFound(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        _server2, port2 = self.start_http(NotFound)
        self.assertFalse(probes.probe_listener({"bind": "127.0.0.1", "port": port2, "family": "ipv4"}))

        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        closed_port = closed.getsockname()[1]
        closed.close()
        self.assertFalse(probes.probe_listener({"bind": "127.0.0.1", "port": closed_port, "family": "ipv4"}))

    # -- listener table ----------------------------------------------------

    def test_get_listening_tcp_and_filtering(self):
        loopback = socket.socket()
        loopback.bind(("127.0.0.1", 0))
        loopback.listen(1)
        self.addCleanup(loopback.close)
        any_addr = socket.socket()
        any_addr.bind(("0.0.0.0", 0))
        any_addr.listen(1)
        self.addCleanup(any_addr.close)
        loop_port = loopback.getsockname()[1]
        any_port = any_addr.getsockname()[1]

        table = probes.get_listening_tcp()
        by_port = {s["port"]: s for s in table if s["family"] == "ipv4"}
        self.assertIn(loop_port, by_port)
        self.assertIn(any_port, by_port)
        self.assertEqual(by_port[loop_port]["bind"], "127.0.0.1")
        self.assertTrue(by_port[loop_port]["localOnly"])
        self.assertEqual(by_port[loop_port]["pid"], os.getpid())
        self.assertEqual(by_port[any_port]["bind"], "0.0.0.0")
        self.assertFalse(by_port[any_port]["localOnly"])

        grouped = probes.listeners_for_pids({os.getpid()})
        self.assertIn(os.getpid(), grouped)
        self.assertTrue(any(s["port"] == loop_port for s in grouped[os.getpid()]))
        self.assertEqual(probes.listeners_for_pids(set()), {})
        self.assertEqual(probes.listeners_for_pids({2**30}), {})

    def test_collect_run_probes(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        _server, port = self.start_http(Handler)
        jobs = {
            "s1": {"runId": "r1", "pids": [os.getpid()], "startedAt": time.time()},
            "s2": {"runId": "r2", "pids": [2**30], "startedAt": time.time()},
            "s3": {"runId": "r3", "pids": [2**30], "startedAt": time.time() - 30},
        }
        result = probes.collect_run_probes(jobs, timeout=0.3)
        self.assertEqual(result["s1"]["runId"], "r1")
        self.assertEqual(result["s1"]["readiness"], "ready")
        self.assertTrue(any(l["port"] == port and l["ready"] for l in result["s1"]["listeners"]))
        self.assertEqual(result["s2"]["readiness"], "starting")
        self.assertEqual(result["s2"]["listeners"], [])
        self.assertEqual(result["s3"]["readiness"], "running")


if __name__ == "__main__":
    unittest.main()
