# Model Dock

A lightweight web control panel for launching, watching, and stopping local LLM `.bat` launchers from any device on your LAN — phone, laptop, or desktop.

**Python 3.12 standard library only.** No pip packages, no framework, no build step. The frontend is vanilla HTML/CSS/JS served by the same process.

![stack](https://img.shields.io/badge/python-3.12-blue) ![platform](https://img.shields.io/badge/platform-Windows-0078D6)

## Features

- **Launcher catalog** — scans a root folder (plus N levels deep, 0–10) for `.bat` files whose name contains `run`, grouped into collapsible folder sections.
- **Live consoles** — combined stdout + stderr of each launch, streamed to a drawer with auto-scroll, copy, wrap, and log download. Full logs are also written to disk.
- **Run cards** — status (`Starting` / `Running` / `Ready` / `Stopped` / `Failed`), detected listening ports with **Open** links, uptime, and per-run CPU/RAM.
- **Machine telemetry** — CPU, RAM, and per-GPU utilization/VRAM/temperature via `nvidia-smi`.
- **VRAM launch warning** — before starting a script, Model Dock checks GPU memory and asks for explicit confirmation when any GPU is at/above a configurable threshold.
- **Safe process supervision** — Windows Job Objects with kill-on-close, plus containment for children that escape the job (e.g. the Windows Store `python.exe` alias).
- **Token auth by default** — generated on first run and printed in the terminal; each browser enters it once.

## Requirements

- Windows 10/11 (developed and tested on Windows 11).
- Python 3.12 available as `python` on `PATH`.
- Optional: NVIDIA driver with `nvidia-smi` on `PATH` for GPU/VRAM telemetry. Without it, everything else still works.

## Quick start

```bat
dock.cmd
```

or directly:

```bat
python -m dock
```

On first run Model Dock:

1. Creates `config.json` next to the app (root defaults to the bundled `launchers/` folder).
2. Generates a grouped access token, e.g. `B65D-AA8B-C3B2-1AFC-3547`.
3. Prints the local and network URLs plus the token.

Open one of the printed URLs in your browser and enter the token once per device. It is stored in that browser's `localStorage`.

To try it immediately, use the bundled demo launchers in `launchers/` — they start a harmless fake model server (`demo/fake_model_server.py`) that logs load progress and serves `/health`, `/v1/models`, and a chat-completions endpoint.

## Configuration

`config.json` is created automatically. `config.example.json` shows every field:

| Field | Default | Meaning |
| --- | --- | --- |
| `root` | `<app>/launchers` | Absolute local folder to scan. UNC paths are rejected. |
| `host` | `0.0.0.0` | Bind address. `0.0.0.0` for LAN access; `127.0.0.1` for local only. |
| `port` | `8765` | Web server port. Changes via Settings apply after restart. |
| `scanDepth` | `3` | Folder levels below root to scan (0–10). `0` = root only. |
| `nameContains` | `run` | Case-insensitive filename substring required. |
| `extension` | `.bat` | File extension to include. |
| `vramWarnPercent` | `85` | Warn before launch when any GPU is at/above this VRAM %; `0` disables. |
| `monitorIntervalSeconds` | `2` | Telemetry sampling interval (1–10). |
| `auth.enabled` | `true` | Require the access token. |
| `auth.token` | generated | Grouped token; regenerated automatically if empty. |

### Command-line flags

```text
--config <path>     Use a different config file
--root <folder>     Override the launcher root for this run
--port <number>     Override the web port for this run
--host <address>    Override the bind address for this run
--depth <0-10>      Override the scan depth for this run
--vram-warn <0-100> Override the VRAM warning threshold for this run
--auth on|off       Override token authentication for this run
```

CLI flags apply to that run only. Changes made in the web **Settings** dialog are validated and persisted to `config.json`; root, depth, and VRAM threshold apply live, while a port change shows a *restart required* banner.

## Writing launchers

Put `.bat` files anywhere under `root`. A file is included when its name contains `run` (case-insensitive), for example:

```text
launchers\
  run_chat_demo.bat                  ✓ root
  llama\run_llama_cpp_demo.bat       ✓ level 1
  llama\archive\run_old.bat          ✓ level 2 (with default depth 3)
  deep\l1\l2\l3\run_too_deep.bat     ✗ level 4 (hidden at default depth 3)
  helper_notes.bat                   ✗ no "run" in the name
```

A good launcher starts its model server **in the foreground** and writes progress to stdout/stderr:

```bat
@echo off
python "%~dp0server.py" --model qwen3-8b --port 8080
```

Model Dock then:

- captures all console output and shows it in the **Console** drawer;
- detects listening TCP ports owned by the launched processes and shows **Open** links;
- probes `GET /health`, then `/v1/models`, then `/` to report **Ready** when the server answers;
- marks loopback-only listeners as **local only**, so you know a phone cannot open them.

Scripts that detach children with `start` are still tracked and stoppable, but detached children may not forward output through the captured pipes.

## VRAM warning flow

Before every start/restart, Model Dock reads fresh GPU telemetry. If `vramWarnPercent` is non-zero and any GPU is at or above the threshold:

- the API responds `409` with `{"error": "vram_warning", "vram": {...}}` and **no process is started**;
- the web UI shows a **GPU memory is heavily used** dialog listing the affected GPUs and their usage;
- choose **Launch anyway** to retry with `confirm_vram: true`, or cancel/Escape to abort.

Set the threshold to `0` to disable the warning entirely, or raise it (for example `95`) to only warn on near-full cards.

## Processes, logs, and shutdown

- Each launch runs hidden via `cmd /d /s /c`, starts suspended, is assigned to a **Job Object** with `KILL_ON_JOB_CLOSE`, then resumed. The whole tree is tracked.
- Some launchers escape the job — notably the Microsoft Store `python.exe` alias, which starts `python3.12.exe` in a job of its own. Model Dock follows parent→child links and moves those escaped descendants into a per-run secondary kill-on-close **jail job**. Tracked PIDs are kept even after they exit (so `start`-detached children remain discoverable through their original parent). **Safety filter:** only processes created during the run are ever tracked or terminated — if a retained PID is reused as the original parent of unrelated, older processes (e.g. a browser), that whole subtree is pruned. Creation times also detect PID reuse.
- **Stop** terminates both jobs and sweeps any remaining tracked PIDs until the run is fully gone. **Restart** stops and starts again. **Stop all** stops every active run.
- Exiting Model Dock (Ctrl+C, closing the terminal, or Task Manager kill) terminates all managed processes.
- One live instance per script; actions are serialized per script.
- Consoles keep the last 2,000 lines / 256 KB in memory and append the full run to `logs/`. Old log files are pruned after 14 days or beyond 100 files.

## HTTP API

All `/api/*` endpoints require `Authorization: Bearer <token>` unless auth is disabled.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/state` | Catalog, runs, system telemetry, settings |
| `GET` / `PUT` | `/api/settings` | Read or update `root`, `scanDepth`, `port`, `vramWarnPercent` |
| `POST` | `/api/rescan` | Force a catalog rescan |
| `POST` | `/api/stop-all` | Stop every active run |
| `POST` | `/api/scripts/{id}/start` | Start (`{"confirm_vram": true}` after a warning) |
| `POST` | `/api/scripts/{id}/stop` | Stop |
| `POST` | `/api/scripts/{id}/restart` | Restart |
| `GET` | `/api/scripts/{id}/logs?after=N` | Incremental console lines |
| `GET` | `/api/scripts/{id}/logs/download` | Download the full log file |

## Security

A page that launches `.bat` files is remote code execution for anyone who can reach it.

- Token auth is **on by default**; the token is only printed in the startup banner, never in URLs or API responses.
- Use Model Dock only on a network you trust (LAN or an overlay network such as ZeroTier). **Do not port-forward it to the internet.** Plain HTTP is used on purpose for LAN simplicity.
- Only catalog scripts can be launched; there is no endpoint that accepts arbitrary commands or paths. Root changes must be existing absolute local directories; symlinks/junctions are not followed.
- Strict CSP, no inline scripts/styles, no CORS, dynamic text is rendered with `textContent`, and API/static responses are `no-store`/`no-cache`.
- `"auth": { "enabled": false }` is an explicit opt-out for isolated lab networks — anyone who can reach the port can then launch scripts.

## Windows GPU caveat

Windows (WDDM) does not expose reliable **per-process** GPU memory usage to ordinary user-mode APIs, and `nvidia-smi` only reports machine-wide totals. Therefore:

- machine-wide GPU utilization, VRAM, and temperature come from `nvidia-smi`;
- per-run stats show **CPU and RAM only** — there is no per-model GPU memory figure in this version.

## Tests

```bat
python -m unittest discover -s tests -v
```

The suite covers config validation/tokens, scanner depth and caching, log buffers, listener/readiness probes, GPU CSV parsing and thresholds, process supervision (including escaped Store-Python children and abrupt manager kills), and the full HTTP API (auth, settings, VRAM warning, logs, downloads). Windows integration tests are skipped automatically on other platforms.

## Project layout

```text
dock.cmd                  convenience launcher
dock/
  __main__.py             CLI entry point and startup banner
  config.py               load/save/validate config, tokens, settings
  scanner.py              depth-limited launcher discovery + cache
  procs.py                Job Objects, escape jail, stop/restart, log buffers
  probes.py               listening TCP sockets and readiness probes
  monitor.py              CPU/RAM/GPU sampling and per-run stats
  server.py               HTTP server, API routes, auth, security headers
  web/                    index.html, app.js, style.css, favicon.svg
tests/                    unittest suite
demo/                     fake model server used by the demo launchers
launchers/                demo .bat tree
config.example.json       documented configuration template
logs/                     runtime console logs (created on first launch)
```

## Remote access

Because the server binds `0.0.0.0`, it is reachable from other devices on the same network — for example a MacBook connected through ZeroTier. Open the **Network** URL printed at startup (or `http://<this-pc>:8765`) and enter the token once. Loopback-only model listeners are intentionally shown as *local only*; LAN-bound model ports get clickable **Open** links that use the dashboard's hostname.
