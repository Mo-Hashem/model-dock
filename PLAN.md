# Model Dock — Implementation Plan (v2)

A lightweight web control panel for launching, watching, and stopping local LLM `.bat` scripts from any device on your LAN.

**Stack:** Python 3.12 standard library only + vanilla HTML/CSS/JS. No pip installs, no framework, no build step.

## 1. Experience

```text
Model Dock                  root: D:\LLM\launchers    [Rescan] [Stop all]
2 running · 9 scripts · 4 folders                               [Search…]

SYSTEM   CPU ▓▓▓▓░░░░ 38%   RAM ▓▓▓▓▓░░░ 18.4 / 32 GB   GPU0 ▓▓▓░░░░░ 31% · VRAM 9.1 / 24 GB · 61°C

RUNNING NOW
● qwen3 8b    Ready :8080    2m 14s   CPU 4% · RAM 0.9 GB · GPU 7.8 GB   [Console] [Open] [Stop]
● coder 14b   Loading…         0m 18s   CPU 22% · RAM 3.1 GB · GPU 9.4 GB  [Console] [Stop]

▼ qwen                                            2 scripts · 1 running
   qwen3 8b      run-qwen3-8b.bat      Ready :8080         [Console][Open][Stop]
   coder 14b     run-coder-14b.bat     Stopped             [Start][Console]
▶ llama.cpp                                       3 scripts · 1 running
▶ vision/ocr                                      1 script
```

- **Folder sections:** one collapsible section per folder containing matching scripts; open/closed state remembered per browser.
- **Running strip:** active models stay visible even if their folder is collapsed, removed, or falls outside a changed scan depth.
- **Console drawer:** opens beside the page on desktop or as a full-height sheet on mobile.
- **System strip:** machine-wide CPU, RAM, and GPU/VRAM meters at the top.
- **Per-model stats:** each running script shows CPU and RAM. Per-process GPU memory is not reliably available on Windows (WDDM), so GPU figures are machine-wide only (see §5).
- **Controls:** Start, Stop, Restart, Open model URL, Rescan, Stop all, Settings, search.
- Responsive, keyboard-accessible, works on desktop and phone.

## 2. Configuration

```json
{
  "root": "D:\\LLM\\launchers",
  "host": "0.0.0.0",
  "port": 8765,
  "scanDepth": 3,
  "nameContains": "run",
  "extension": ".bat",
  "vramWarnPercent": 85,
  "monitorIntervalSeconds": 2,
  "auth": { "enabled": true, "token": "<generated on first run>" }
}
```

- **Root folder:** absolute local path. Configure via `config.json`, `--root`, or Settings.
- **Web server port:** default `8765`. Configure via `config.json`, `--port`, or Settings. Port changes apply after restart; Settings shows "restart required" and the CLI shows the LAN URL to use. A port already in use produces a clear error.
- **Folder depth:** `scanDepth`, default `3`. Configure via `config.json`, `--depth`, or Settings.
  - `0` = scan only the root folder.
  - `3` = root plus three folder levels below it.
  - Allowed range `0–10`; very large values show a "may be slow on large folders" hint.
  - Changing depth from Settings triggers a rescan immediately.
- **VRAM warning threshold:** `vramWarnPercent`, default `85`. Before any start/restart, Model Dock checks fresh GPU telemetry; if any GPU is at/above the threshold the start is refused with HTTP `409` (`vram_warning`) and the UI asks for explicit **Launch anyway** confirmation. `0` disables the warning.
- **Precedence:** CLI flags override `config.json` for that run. Settings edits persist to `config.json`; root and depth apply live, port requires restart.
- **Model server ports** are not configured here — they are auto-detected from listening TCP sockets (see §4).

### Discovery rules

- Include files whose extension is `.bat` and whose filename contains `run` anywhere, case-insensitive.
- Group matches by containing directory. Root scripts get a pinned **Root** section; folders with no matches are hidden.
- Sort folders and scripts naturally, case-insensitive.
- Do not follow symlinks or junctions. Skip unreadable folders and show a non-fatal warning.
- Rescan on startup, page load, **Rescan**, Settings changes, and automatically every ~10 seconds.

```text
scanDepth = 3
D:\LLM\launchers\run-main.bat              ✓  (root)
D:\LLM\launchers\qwen\run-8b.bat           ✓  (level 1)
D:\LLM\launchers\qwen\a\b\run-x.bat        ✓  (level 3)
D:\LLM\launchers\qwen\a\b\c\run-y.bat      ✗  (level 4)
D:\LLM\launchers\qwen\helper.bat           ✗  (no "run")
```

## 3. Live console log

Every launch, including every running process, has a console.

- **Where:** the **Console** button on any script row or Running strip card opens the drawer. Each running script has its own independent console.
- **What is captured:** combined stdout + stderr of the batch file and every child process that inherits the pipes, in real time.
- **How it streams:** while the drawer is open, the browser requests incremental chunks every ~500 ms using a sequence number. Only new lines are transferred. Closing the drawer stops log polling.
- **Buffer:** last 2,000 lines / 256 KB per run in memory, shown instantly on reopen. The full run is also written to `logs/`.
- **Display:** monospace, ANSI escape codes stripped, `\r` progress updates overwrite the current line, safe system-codepage/UTF-8 decoding with replacement characters. All output rendered as text, never HTML.
- **Controls:** auto-scroll toggle (pauses when you scroll up, with a "Jump to latest" button), copy, download, line wrap toggle.
- **Run context:** script name, run ID, state, PIDs in the job, start time, elapsed time, exit code and "stopped by user" vs "exited/crashed" after it ends. If the log is reopened after a stop, it shows the most recent run's output.
- **Child-output caveat:** scripts that launch a server in the foreground give complete logs and clean exit codes. A script using `start` is still tracked and stoppable, but a child detached into its own console window may not send output through our pipe.

## 4. Process supervision and model awareness

- Launch with `cmd.exe /d /s /c` using the script path passed through the `MODEL_DOCK_SCRIPT` environment variable (so spaces, `&`, parentheses and `%` in paths stay literal); working directory = the script's folder; hidden console window; stdin = `NUL`; environment includes `PYTHONUNBUFFERED=1` so Python-based scripts emit logs promptly.
- The process is created **suspended**, assigned to a **Windows Job Object** with `KILL_ON_JOB_CLOSE`, and only then resumed (`NtResumeProcess`), so no child can escape before assignment.
  - The job, not just the initial `cmd.exe`, is the source of truth for whether anything from that launch is alive.
  - **Stop** terminates the entire job, including model server children, freeing GPU memory.
  - Job PIDs are read from the Job Object and reused for resource stats and port detection.
- **Escaped-child containment:** the Windows Store `python.exe` alias starts `python3.12.exe` outside the parent's job (in a job of its own, so it cannot be moved into ours). The watcher follows parent→child links for the job's processes and moves escaped descendants into a per-run secondary kill-on-close **jail job**. Once a stop begins, the watcher stops creating jail assignments and Stop repeatedly sweeps the tracked live PID set until the run is fully gone — so a child discovered mid-stop cannot survive or cause a stop timeout.
- One live instance per script. All actions are serialized per script under a lock; Stop/Restart wait until the previous job is fully gone.
- **When Model Dock itself exits, all managed jobs are terminated.** No untracked orphaned models, even after a crash (both job handles close, killing jailed children too).
- Exit status is retained: exit code, whether the user stopped it, start/end times, and last log lines.

### Ports and readiness (best effort)

- Every ~2 seconds, resolve listening TCP ports owned by job PIDs through Windows APIs via `ctypes`.
- Record the bind address: if the model listens only on `127.0.0.1`, show **local-only** so you know a phone cannot open it.
- Probe `GET /health`, then `/v1/models`, then `/` on loopback. 2xx = **Ready**; any HTTP response = **Listening**; no port = **Running (no port)**.
- Open URLs use the browser's current hostname, e.g. `http://192.168.1.50:8080`, so they work from whichever device is viewing the dashboard.
- Lifecycle (`Stopped` / `Starting` / `Running` / `Stopping`) is tracked separately from readiness (`Loading…` / `Listening` / `Ready`).

## 5. Machine resource utilisation

A single background sampler fills a cached snapshot; API requests never wait on monitoring.

### Machine-wide strip

- **CPU:** total utilisation %, computed from `GetSystemTimes` deltas.
- **RAM:** used / total and %, from `GlobalMemoryStatusEx`.
- **GPU:** per-GPU utilisation %, VRAM used / total, temperature, when NVIDIA telemetry is available through `nvidia-smi`. Multiple GPUs render as separate compact chips.
- If `nvidia-smi` is missing, slow, or errors, the rest still works and the GPU area simply shows **GPU metrics unavailable**. CPU/RAM usage stays unaffected.
- A tiny client-side sparkline for each metric is drawn from the last 60 cached samples (~2 minutes); no server-side history is stored.

### Per-model stats

- For every running job, sum CPU time and private memory across its job PIDs (including jailed escaped children).
- Show `CPU % · RAM` on Running strip cards and script rows.
- **Per-process GPU memory is not available on Windows (WDDM).** `nvidia-smi` reports machine-wide totals only, so there is no per-model `GPU x.x GB` figure; GPU cards in the system strip stay machine-wide.
- Per-model stats disappear for stopped runs, leaving last exit status.

### Sampling behaviour and overhead

- Default interval: 2 seconds (`monitorIntervalSeconds`). GPU queries run at most every 3–5 seconds with a short timeout.
- Sampler runs only while a dashboard client has polled recently (~15 seconds); it sleeps when nobody is watching.
- First CPU sample establishes a baseline, so the first reading appears after ~2 seconds.
- Implementation: one daemon thread, `ctypes` Win32 calls for CPU/RAM/process stats, optional `nvidia-smi` subprocess for GPU. Figures are cached in memory and included in the existing state response.
- Expected added RAM: a few MB (roughly 3–5 MB while viewing); total server footprint stays around **30–45 MB** plus launched model processes.

## 6. API

```text
GET  /api/state                          catalog + runs + system + per-run stats + settings
POST /api/scripts/{id}/start             409 vram_warning unless confirmed
POST /api/scripts/{id}/stop
POST /api/scripts/{id}/restart
GET  /api/scripts/{id}/logs?after=<seq>  incremental console chunks
GET  /api/scripts/{id}/logs/download     full log file download
POST /api/stop-all
POST /api/rescan
GET  /api/settings
PUT  /api/settings                       root, scanDepth, port, vramWarnPercent (port saved as restart-required)
```

- `{id}` is a server-generated ID derived from the relative path; there is no endpoint accepting a command, executable path, or arguments.
- All `/api/*` requests require `Authorization: Bearer <token>`.
- State polling is 1 second while the tab is visible and pauses when hidden. Log chunks use ~500 ms polling only while a console is open.

## 7. Architecture

```text
model-dock/
  dock.cmd                    convenience launcher
  config.json                 root, host, port, scanDepth, vramWarnPercent, auth (generated)
  config.example.json         documented configuration template
  README.md                   setup, launcher contract, API, security, tests
  dock/
    config.py                 load/save/validate config, CLI overrides, settings API
    scanner.py                depth-limited folder/script discovery
    procs.py                  job objects + escape jail, start/stop/restart, log capture
    probes.py                 listening ports, bind addresses, readiness probes
    monitor.py                CPU/RAM/GPU sampler + per-run CPU/RAM stats
    server.py                 HTTP server, routes, token auth, security headers
    web/                      index.html, app.js, style.css, favicon.svg
  tests/                      unittest suite (config, scanner, procs, probes, monitor, API)
  demo/                       fake model server used by the demo launchers
  launchers/                  demo .bat tree (depth 0-4)
  logs/                       runtime console logs
```

## 8. Security guardrails

A page that launches `.bat` files is remote code execution for anyone who can reach it.

- **Token auth on by default:** generated on first run, printed at startup as an easy-to-type grouped token. Each browser stores it once in `localStorage` and sends it as a Bearer header.
- **Trusted LAN only:** plain HTTP is appropriate only on a network you trust; never port-forward it to the internet. Bind host remains configurable.
- **No injection surface:** only catalog scripts can be launched; root changes must resolve to an existing absolute directory; symlinks/junctions are skipped; depth is bounded.
- **Browser hardening:** no CORS, strict CSP, no inline scripts, all filenames and log lines rendered with `textContent`, no tokens in URLs.
- `"auth": { "enabled": false }` remains an explicit opt-out for isolated lab networks.

## 9. Build order

1. **Catalog and config:** config/CLI, variable `scanDepth` (0–10), scanner, folder grouping, unit tests.
2. **Process supervisor and console backend:** Job Objects, job PIDs, ring-buffer logs, log files, incremental chunk API, start/stop/restart/stop-all. Test with fixture `.bat` files that print, sleep, spawn children, emit `\r` progress, and crash.
3. **HTTP API, auth, and UI shell:** configurable port, Settings (root/depth live, port restart-required), persistent token, collapsible folders, 1s state polling.
4. **Live console drawer:** responsive console UI, polling only while open, auto-scroll, copy/download, run context, last-run logs after exit.
5. **Resource monitor:** CPU/RAM sampler, NVIDIA GPU/VRAM telemetry, per-run CPU/RAM/GPU memory, system strip and sparklines, idle sleep.
6. **Hardening and polish:** phone + desktop LAN test, security checks, log retention/pruning, `dock.cmd`, README, optional start-with-Windows instructions.

**Done when:**

- Discovery respects the configured depth and filename rules; depth `0` and `3` tests pass, level 4 is excluded, and depth edits take effect on rescan.
- Server starts on a configured port; occupied port gives a clear error; Settings persists root/depth/port correctly.
- Every running script has a live console with output arriving within ~1 second, surviving drawer close/reopen, and showing last-run output after exit.
- Start/Stop/Restart work from phone and desktop and kill entire jobs.
- CPU/RAM update about every 2 seconds; GPU/VRAM appear on NVIDIA machines; missing GPU telemetry never breaks the UI; monitoring sleeps with no viewers.
- Bad tokens, forged script IDs, and traversal attempts are rejected; only Python's standard library is required.

## 10. Scope and assumptions

**In v1:** managing scripts launched through Model Dock on local drives; `.bat` files containing `run`; machine CPU/RAM plus NVIDIA GPU/VRAM metrics; per-run CPU/RAM/GPU-memory stats; live consoles; configurable server port and scan depth.

**Not in v1:** adopting processes started outside Model Dock, downloading models, editing `.bat` files, multi-user permissions, AMD/Intel GPU counters, long-term metric history, alerts, QR login.

**Assumptions:** Python 3.12 on the target machine, NVIDIA GPU tooling (`nvidia-smi`) if you want GPU/VRAM rows, default port `8765`, default scan depth `3`, token auth enabled, and server shutdown stops all managed models.

## 11. Delivered v1 implementation notes

The v1 build is complete; these notes record the decisions that differ from the sketch above.

- **VRAM confirmation flow:** launch-time check uses fresh cached `nvidia-smi` telemetry. A threshold hit returns HTTP `409` with `vram_warning` and GPU details; the UI modal offers **Launch anyway** (`confirm_vram: true`) or cancel/Escape. Threshold `0` disables the check.
- **Process-tree containment:** in addition to the primary Job Object, escaped descendants (Store `python.exe` alias) are moved into a per-run secondary kill-on-close jail job. Tracked PIDs are retained even after they exit (Toolhelp reports the *original* parent PID, so detached `start` children stay discoverable) and are validated by creation time. **Safety filter:** only processes created during the run are adopted or terminated; if a retained PID is reused as the original parent of unrelated older processes, that subtree is pruned instead. Stop terminates both jobs under the manager lock and then sweeps the tracked live PID set until finalization, closing races where a child discovered mid-stop could survive or time out Stop.
- **Per-run GPU stats:** not implemented — Windows WDDM does not expose per-process GPU memory to user mode. Per-run cards show CPU/RAM; GPU/VRAM rows are machine-wide via `nvidia-smi`.
- **Logs:** 2,000-line / 256 KB ring buffer per run with sequence-numbered incremental API, full files under `logs/`, pruned after 14 days or 100 files, downloadable from the console drawer.
- **Auth token:** grouped 20-hex token generated on first run, stored in `config.json`, accepted case/space/dash-insensitively as a Bearer token, shown only in the startup banner and stored per-browser in `localStorage`.
- **Security headers:** strict CSP, `X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options: DENY`, `Permissions-Policy`; API/static responses are `no-store`/`no-cache`; `allow_reuse_address = False` on Windows; browser disconnects no longer spam tracebacks.
- **Verification:** `tests/` (66 unittest cases, including real process containment and abrupt-kill tests) plus end-to-end browser checks of login, settings validation, VRAM modal, console drawer, stop-all, search/folder persistence, token rejection, and LAN-origin behavior using headless Chrome over CDP.
