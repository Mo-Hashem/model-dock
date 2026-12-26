"""Tiny fake LLM server used by the Model Dock demo launchers.

It is not a model. It pretends to load for a few seconds, writes progress to
stdout and then serves /health, /v1/models, /v1/chat/completions and a small
landing page so Model Dock can demonstrate port detection, readiness probes and
live console logs without any real weights.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import random
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE: dict[str, object] = {
    "name": "Demo Model",
    "model": "demo-model",
    "ready_at": 0.0,
    "started": 0.0,
    "gpu_mb": 0,
    "port": 8088,
    "host": "127.0.0.1",
}


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def is_ready() -> bool:
    return time.time() >= float(STATE["ready_at"])


class FakeModelHandler(BaseHTTPRequestHandler):
    server_version = "FakeLlamaServer/1.0"
    sys_version = ""

    def log_message(self, fmt: str, *args: object) -> None:  # noqa: A003
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _log_request(self, status: int) -> None:
        log(f"http {status} {self.command} {self.path} (from {self.client_address[0]})")

    def _not_ready(self) -> bool:
        if is_ready():
            return False
        self._log_request(503)
        self._json(503, {"error": "loading model", "status": "loading"})
        return True

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if self._not_ready():
            return
        if path == "/health":
            self._log_request(200)
            self._json(200, {"status": "ok", "model": STATE["model"]})
            return
        if path in ("/v1/models", "/models"):
            self._log_request(200)
            self._json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": STATE["model"],
                            "object": "model",
                            "created": int(float(STATE["started"])),
                            "owned_by": "model-dock-demo",
                        }
                    ],
                },
            )
            return
        if path in ("/", "/index.html"):
            self._log_request(200)
            page = (
                "<!doctype html><html><head><meta charset='utf-8'>"
                f"<title>{html.escape(str(STATE['name']))}</title>"
                "<style>body{font-family:system-ui,sans-serif;background:#0b1620;color:#e6f1f8;"
                "margin:0;display:grid;place-items:center;min-height:100vh}"
                "main{max-width:560px;padding:32px;border:1px solid #2a4658;border-radius:16px;"
                "background:#10222f}code{color:#5eead4}a{color:#7dd3fc}</style></head><body><main>"
                f"<h1>{html.escape(str(STATE['name']))}</h1>"
                "<p>This is a fake model server started by a Model Dock demo launcher. "
                "It is not a real LLM.</p>"
                f"<p>Model id: <code>{html.escape(str(STATE['model']))}</code><br>"
                f"Port: <code>{STATE['port']}</code></p>"
                "<p>Endpoints: <a href='/health'>/health</a> &middot; "
                "<a href='/v1/models'>/v1/models</a> &middot; POST <code>/v1/chat/completions</code></p>"
                "</main></body></html>"
            )
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
            return
        self._log_request(404)
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if self._not_ready():
            return
        length = 0
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(min(max(length, 0), 256 * 1024)) if length else b""
        if path in ("/v1/chat/completions", "/chat/completions"):
            try:
                payload = json.loads(raw.decode("utf-8")) if raw else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = {}
            messages = payload.get("messages") if isinstance(payload, dict) else None
            user_text = ""
            if isinstance(messages, list):
                for msg in reversed(messages):
                    if isinstance(msg, dict) and msg.get("role") == "user":
                        user_text = str(msg.get("content") or "")
                        break
            snippet = user_text.strip().replace("\n", " ")[:120]
            reply = (
                f"({STATE['name']}) This is a simulated reply from a demo server, "
                f"not a real model. You said: {snippet or 'nothing in particular'}."
            )
            self._log_request(200)
            log(f"generated {len(reply)} characters of demo text")
            self._json(
                200,
                {
                    "id": f"chatcmpl-demo-{int(time.time() * 1000)}",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": STATE["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": reply},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": max(1, len(user_text) // 4),
                        "completion_tokens": max(1, len(reply) // 4),
                        "total_tokens": max(2, (len(user_text) + len(reply)) // 4),
                    },
                },
            )
            return
        self._log_request(404)
        self._json(404, {"error": "not found"})


class FakeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def heartbeat() -> None:
    n = 0
    while True:
        time.sleep(5.0)
        n += 1
        state_word = random.choice(("idle", "idle", "idle", "ready"))
        log(
            f"metrics: slot={state_word} n_decoded={n * 12} "
            f"kv_cache={random.randint(11, 37)}% gpu_mem={STATE['gpu_mb']} MiB"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fake LLM server for the Model Dock demo launchers.")
    parser.add_argument("--name", default="Demo Model", help="Display name shown in logs and on /.")
    parser.add_argument("--model", default="", help="Model id served by /v1/models.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--load-seconds", type=float, default=3.0, help="Simulated model load time.")
    parser.add_argument("--gpu-mb", type=int, default=6144, help="Fake VRAM footprint for log output.")
    args = parser.parse_args(argv)

    model = args.model or args.name.lower().replace(" ", "-")
    STATE.update(
        {
            "name": args.name,
            "model": model,
            "started": time.time(),
            "ready_at": time.time() + max(0.0, args.load_seconds),
            "gpu_mb": args.gpu_mb,
            "port": args.port,
            "host": args.host,
        }
    )

    log(f"{args.name}: starting fake model server on {args.host}:{args.port}")
    log(f"system_info: built with clang (demo), python {sys.version.split()[0]} on {os.name}")
    log("ggml_cuda_init: found 1 fake CUDA device")
    stages = [
        ("loading model weights", 0.28),
        ("allocating KV cache", 0.56),
        ("warming up graph", 0.82),
        ("starting HTTP server", 1.0),
    ]
    started = time.time()
    for label, fraction in stages:
        target = started + args.load_seconds * fraction
        while time.time() < target:
            time.sleep(min(0.25, max(0.0, target - time.time())))
            pct = min(99.0, (time.time() - started) / max(0.05, args.load_seconds) * 100.0)
            log(f"load_model: {label} {pct:5.1f}% | fake_vram={args.gpu_mb} MiB")
    try:
        server = FakeServer((args.host, args.port), FakeModelHandler)
    except OSError as exc:
        log(f"error: cannot listen on {args.host}:{args.port}: {exc}")
        return 1
    STATE["ready_at"] = time.time()
    log(f"model loaded: {model} (fake, {args.gpu_mb} MiB VRAM)")
    log(f"server is listening on http://{args.host}:{args.port}")
    threading.Thread(target=heartbeat, name="fake-heartbeat", daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        log("interrupted, shutting down")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
