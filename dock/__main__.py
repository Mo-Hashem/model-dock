"""Command line entry point: python -m dock"""

from __future__ import annotations

import argparse
import sys
import threading

from .config import ConfigError, load_config
from .server import APP_VERSION, DockApp, build_http_server
from .tui import DockTUI, can_use_tui


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dock",
        description="Model Dock: launch and supervise local LLM .bat launchers from your LAN.",
    )
    parser.add_argument("--config", help="Path to config.json (default: next to the app).")
    parser.add_argument("--root", help="Root folder containing launcher .bat files.")
    parser.add_argument("--port", type=int, help="Web server port (default 8765).")
    parser.add_argument("--host", help="Bind address (default 0.0.0.0 for LAN access).")
    parser.add_argument("--depth", type=int, dest="scan_depth", help="Folder depth to scan, 0-10 (default 3).")
    parser.add_argument(
        "--vram-warn",
        type=int,
        dest="vram_warn",
        help="Warn before launch when any GPU is at/above this %% VRAM usage; 0 disables (default 85).",
    )
    parser.add_argument(
        "--auth",
        choices=("on", "off"),
        help="Require the access token (default on).",
    )
    parser.add_argument(
        "--no-tui",
        action="store_true",
        help="Disable the interactive host console TUI and print the plain banner instead.",
    )
    return parser


def _print_banner(cfg: dict, app: DockApp) -> None:
    port = app.active_port
    print()
    print(f"  Model Dock {APP_VERSION}")
    print("  " + "-" * 52)
    print(f"  Local:    http://localhost:{port}")
    for url in app.urls:
        print(f"  Network:  {url}")
    if cfg["auth"]["enabled"]:
        print(f"  Token:    {cfg['auth']['token']}")
        print("            Enter this token once per browser/device.")
    else:
        print("  Auth:     DISABLED - anyone on this network can launch scripts.")
    print(f"  Root:     {cfg['root']}")
    print(f"  Scan:     depth {cfg['scanDepth']} | VRAM warning at {cfg['vramWarnPercent']}%")
    if cfg.get("_created"):
        print(f"  Config:   created {cfg['_path']} (change the root in Settings)")
    else:
        print(f"  Config:   {cfg['_path']}")
    print("  Press Ctrl+C to stop. Running models are stopped when Model Dock exits.")
    print()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    overrides = {
        "root": args.root,
        "port": args.port,
        "host": args.host,
        "scanDepth": args.scan_depth,
        "vramWarnPercent": args.vram_warn,
        "auth_enabled": (args.auth == "on") if args.auth else None,
    }
    try:
        cfg = load_config(args.config, overrides)
    except ConfigError as exc:
        print(f"Configuration error: {exc.message}", file=sys.stderr)
        return 2

    app = DockApp(cfg)
    try:
        server = build_http_server(app)
    except OSError as exc:
        reason = getattr(exc, "strerror", None) or str(exc)
        print(
            f"Could not start Model Dock on {cfg['host']}:{cfg['port']} — {reason}\n"
            f"Port {cfg['port']} may already be in use. Try --port <number> or change port in Settings.",
            file=sys.stderr,
        )
        app.close()
        return 1

    use_tui = (not args.no_tui) and can_use_tui()
    app.start_background()
    if use_tui:
        srv_thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.3},
            name="dock-http",
            daemon=True,
        )
        srv_thread.start()
        try:
            DockTUI(app).run()
        except KeyboardInterrupt:
            pass
        finally:
            print("\nStopping Model Dock and managed processes...")
            try:
                server.shutdown()
            except Exception:
                pass
            srv_thread.join(timeout=3.0)
            try:
                server.server_close()
            finally:
                app.close()
        return 0

    _print_banner(cfg, app)
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\nStopping Model Dock and managed processes...")
    finally:
        try:
            server.server_close()
        finally:
            app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
