'use strict';

/* Model Dock frontend. Vanilla JS, no build step, no inline script or style
   attributes (the server sends a strict CSP). All dynamic text is rendered
   with textContent; innerHTML is only ever used for constant icon markup. */
(() => {
  const AUTH_KEY = 'modelDock.token';
  const OPEN_KEY = 'modelDock.openFolders';
  const CONSOLE_EXPANDED_KEY = 'modelDock.consoleExpanded';
  const POLL_MS = 1000;
  const LOG_POLL_MS = 500;
  const MAX_DOM_LOG_LINES = 2500;
  const HISTORY_LEN = 60;
  const STATE_TIMEOUT_MS = 8000;
  const ACTION_TIMEOUT_MS = 25000;

  const $ = (id) => document.getElementById(id);

  const dom = {
    bootView: $('bootView'),
    bootText: $('bootText'),
    loginView: $('loginView'),
    loginForm: $('loginForm'),
    tokenInput: $('tokenInput'),
    loginBtn: $('loginBtn'),
    loginError: $('loginError'),
    appView: $('appView'),
    rootLabel: $('rootLabel'),
    footerRoot: $('footerRoot'),
    connBadge: $('connBadge'),
    connText: $('connText'),
    rescanBtn: $('rescanBtn'),
    settingsBtn: $('settingsBtn'),
    stopAllBtn: $('stopAllBtn'),
    systemUpdated: $('systemUpdated'),
    systemGrid: $('systemGrid'),
    bannerRegion: $('bannerRegion'),
    runningSection: $('runningSection'),
    runningCount: $('runningCount'),
    runningGrid: $('runningGrid'),
    catalogSummary: $('catalogSummary'),
    searchInput: $('searchInput'),
    catalog: $('catalog'),
    drawerBackdrop: $('drawerBackdrop'),
    consoleDrawer: $('consoleDrawer'),
    consoleTitle: $('consoleTitle'),
    consoleMeta: $('consoleMeta'),
    consoleExpandBtn: $('consoleExpandBtn'),
    consoleCloseBtn: $('consoleCloseBtn'),
    autoScrollChk: $('autoScrollChk'),
    wrapChk: $('wrapChk'),
    consoleCopyBtn: $('consoleCopyBtn'),
    consoleDownloadBtn: $('consoleDownloadBtn'),
    consoleViewport: $('consoleViewport'),
    consoleLines: $('consoleLines'),
    consoleEmpty: $('consoleEmpty'),
    jumpLatestBtn: $('jumpLatestBtn'),
    consoleActions: $('consoleActions'),
    modalRoot: $('modalRoot'),
    modalDialog: document.querySelector('#modalRoot .modal'),
    modalIcon: $('modalIcon'),
    modalTitle: $('modalTitle'),
    modalMessage: $('modalMessage'),
    modalBody: $('modalBody'),
    modalError: $('modalError'),
    modalCancelBtn: $('modalCancelBtn'),
    modalConfirmBtn: $('modalConfirmBtn'),
    toastRegion: $('toastRegion'),
  };

  // -------------------------------------------------------------------------
  // Icons: constant, trusted markup. Never interpolate data into these.

  const ICONS = {
    play: '<path d="M7 4.8v14.4L19.5 12Z" fill="currentColor" stroke="none"/>',
    stop: '<rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" stroke="none"/>',
    restart: '<path d="M20 11a8 8 0 1 0-2.35 6.05"/><path d="M20 4.5V11h-6.5"/>',
    terminal: '<path d="m5 7 5 5-5 5"/><path d="M12.5 17H19"/>',
    open: '<path d="M8 16 16 8"/><path d="M9.5 8H16v6.5"/>',
    rescan: '<path d="M20 11a8 8 0 1 0-2.3 6.1"/><path d="M20 4v7h-7"/>',
    settings: '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
    close: '<path d="M6 6l12 12M18 6 6 18"/>',
    expand: '<path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7"/>',
    collapse: '<path d="M4 14h6v6M20 10h-6V4M14 10l7-7M10 14l-7 7"/>',
    warning: '<path d="M12 4.2 2.9 19.2h18.2Z"/><path d="M12 9.5v4.3"/><circle cx="12" cy="16.4" r=".9" fill="currentColor" stroke="none"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5.5"/><circle cx="12" cy="7.7" r="1" fill="currentColor" stroke="none"/>',
    check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    error: '<circle cx="12" cy="12" r="9"/><path d="M9 9l6 6M15 9l-6 6"/>',
    copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6.5A1.5 1.5 0 0 1 6.5 5H15"/>',
    download: '<path d="M12 4v11"/><path d="m7.5 10.5 4.5 4.5 4.5-4.5"/><path d="M5 19.5h14"/>',
    lock: '<rect x="5" y="10.5" width="14" height="9.5" rx="2"/><path d="M8 10.5V7.8a4 4 0 0 1 8 0v2.7"/>',
    chevron: '<path d="m9 6 6 6-6 6"/>',
    folder: '<path d="M3.5 7.5A2 2 0 0 1 5.5 5.5h4l2 2.2h7a2 2 0 0 1 2 2v8.8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2Z"/>',
    console: '<rect x="3" y="4.5" width="18" height="15" rx="2.5"/><path d="m7 9.5 3 2.5-3 2.5"/><path d="M12.5 14.5H17"/>',
    eye: '<path d="M2.5 12s3.5-6.5 9.5-6.5 9.5 6.5 9.5 6.5-3.5 6.5-9.5 6.5-9.5-6.5-9.5-6.5Z"/><circle cx="12" cy="12" r="2.8"/>',
    gpu: '<rect x="3" y="6.5" width="18" height="11" rx="2.5"/><circle cx="9.5" cy="12" r="2.4"/><path d="M14.5 10h3M14.5 14h3"/>',
  };

  function iconMarkup(name, size = 16, extraClass = '') {
    const cls = extraClass ? ` class="${extraClass}"` : '';
    return (
      `<svg${cls} viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" ` +
      `stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ''}</svg>`
    );
  }

  function iconEl(name, size = 16, extraClass = '') {
    const tpl = document.createElement('template');
    tpl.innerHTML = iconMarkup(name, size, extraClass);
    return tpl.content.firstElementChild;
  }

  // -------------------------------------------------------------------------
  // Small utilities

  const isNum = (v) => typeof v === 'number' && Number.isFinite(v);

  function clamp(v, lo, hi) {
    return Math.min(hi, Math.max(lo, v));
  }

  function plural(n, one, many) {
    return `${n} ${n === 1 ? one : many}`;
  }

  function pad2(n) {
    return String(n).padStart(2, '0');
  }

  function formatBytes(bytes) {
    if (!isNum(bytes)) return '—';
    if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
    return `${Math.round(bytes / 1024 ** 2)} MB`;
  }

  function formatMb(mb) {
    if (!isNum(mb)) return '—';
    if (mb >= 1024) return `${(mb / 1024).toFixed(1)} GB`;
    return `${Math.round(mb)} MB`;
  }

  function formatPct(value, digits = 0) {
    if (!isNum(value)) return '—';
    return `${value.toFixed(digits)}%`;
  }

  function formatUptime(ms) {
    const total = Math.max(0, Math.floor(ms / 1000));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    if (h > 0) return `${h}h ${pad2(m)}m`;
    if (m > 0) return `${m}m ${pad2(s)}s`;
    return `${s}s`;
  }

  function formatAgo(tsSec, nowMs = Date.now()) {
    if (!isNum(tsSec) || tsSec <= 0) return '—';
    const sec = Math.max(0, Math.floor(nowMs / 1000 - tsSec));
    if (sec < 3) return 'just now';
    if (sec < 60) return `${sec}s ago`;
    const min = Math.floor(sec / 60);
    if (min < 60) return `${min}m ago`;
    const hr = Math.floor(min / 60);
    if (hr < 24) return `${hr}h ago`;
    return `${Math.floor(hr / 24)}d ago`;
  }

  function formatClock(tsSec) {
    if (!isNum(tsSec) || tsSec <= 0) return '';
    const d = new Date(tsSec * 1000);
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
  }

  function normalizeToken(value) {
    return String(value || '').replace(/[\s-]+/g, '').toUpperCase();
  }

  function formatToken(value) {
    const norm = normalizeToken(value);
    return (norm.match(/.{1,4}/g) || []).join('-');
  }

  function storageGet(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (_) {
      return null;
    }
  }

  function storageSet(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (_) {
      /* private mode or storage disabled: keep working in memory */
    }
  }

  function storageRemove(key) {
    try {
      window.localStorage.removeItem(key);
    } catch (_) {
      /* ignore */
    }
  }

  // -------------------------------------------------------------------------
  // API layer

  class ApiError extends Error {
    constructor(status, data) {
      const payload = data && typeof data === 'object' ? data : {};
      super(payload.message || `Request failed (${status})`);
      this.status = status;
      this.code = payload.error || 'error';
      this.data = payload;
    }
  }

  let authToken = normalizeToken(storageGet(AUTH_KEY) || '');
  let loginBusy = false;

  async function api(method, path, opts = {}) {
    const controller = new AbortController();
    const timeoutMs = opts.timeout ?? 15000;
    const timer = timeoutMs > 0 ? setTimeout(() => controller.abort(), timeoutMs) : null;
    const headers = { Accept: 'application/json' };
    if (authToken) headers.Authorization = `Bearer ${authToken}`;
    const init = { method, headers, signal: controller.signal, cache: 'no-store' };
    if (opts.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(path, init);
    } catch (err) {
      if (err && err.name === 'AbortError') {
        throw new ApiError(0, { error: 'timeout', message: 'The server took too long to respond.' });
      }
      throw new ApiError(0, { error: 'network', message: 'Cannot reach the Model Dock server.' });
    } finally {
      if (timer) clearTimeout(timer);
    }
    let text = '';
    try {
      text = await res.text();
    } catch (_) {
      text = '';
    }
    let data = {};
    if (text) {
      try {
        const parsed = JSON.parse(text);
        if (parsed && typeof parsed === 'object') data = parsed;
      } catch (_) {
        data = {};
      }
    }
    if (!res.ok) {
      if (res.status === 401 && opts.handle401 !== false) handleUnauthorized();
      throw new ApiError(res.status, data);
    }
    return data;
  }

  async function downloadLogFile(sid, fallbackName) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 30000);
    try {
      const headers = {};
      if (authToken) headers.Authorization = `Bearer ${authToken}`;
      const res = await fetch(`/api/scripts/${sid}/logs/download`, {
        headers,
        signal: controller.signal,
        cache: 'no-store',
      });
      if (!res.ok) {
        let data = {};
        try {
          data = await res.json();
        } catch (_) {
          data = {};
        }
        if (res.status === 401) handleUnauthorized();
        throw new ApiError(res.status, data);
      }
      const blob = await res.blob();
      let name = fallbackName || 'model-dock.log';
      const cd = res.headers.get('Content-Disposition') || '';
      const match = /filename="?([^";]+)"?/i.exec(cd);
      if (match) name = match[1];
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = name;
      link.rel = 'noopener';
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      toast(`Downloaded ${name}`, 'success');
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status !== 401) toast(err.message, 'error');
      } else {
        toast('Could not download the log file.', 'error');
      }
    } finally {
      clearTimeout(timer);
    }
  }

  // -------------------------------------------------------------------------
  // Views, toasts and connection status

  function setView(name) {
    dom.bootView.hidden = name !== 'boot';
    dom.loginView.hidden = name !== 'login';
    dom.appView.hidden = name !== 'app';
  }

  let currentView = 'boot';

  function switchView(name) {
    currentView = name;
    setView(name);
  }

  function toast(message, type = 'info', opts = {}) {
    const el = document.createElement('div');
    el.className = `toast toast-${type}`;
    const iconName = type === 'success' ? 'check' : type === 'error' ? 'error' : type === 'warning' ? 'warning' : 'info';
    const ic = iconEl(iconName, 16);
    ic.classList.add('toast-icon');
    const text = document.createElement('span');
    text.className = 'toast-text';
    text.textContent = message;
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'toast-close';
    close.setAttribute('aria-label', 'Dismiss notification');
    close.textContent = '×';
    el.append(ic, text, close);
    let removed = false;
    const remove = () => {
      if (removed) return;
      removed = true;
      el.classList.add('leaving');
      setTimeout(() => el.remove(), 200);
    };
    close.addEventListener('click', remove);
    dom.toastRegion.appendChild(el);
    while (dom.toastRegion.children.length > 4) {
      dom.toastRegion.firstElementChild.remove();
    }
    const timeout = opts.timeout ?? (type === 'error' ? 7000 : 4500);
    if (timeout > 0) setTimeout(remove, timeout);
  }

  function setConn(stateName, text) {
    dom.connBadge.dataset.state = stateName;
    dom.connText.textContent = text;
  }

  function setLoginBusy(isBusy) {
    dom.loginBtn.disabled = isBusy;
    dom.loginBtn.classList.toggle('is-busy', isBusy);
    dom.tokenInput.disabled = isBusy;
    const label = dom.loginBtn.querySelector('.btn-label');
    if (label) label.textContent = isBusy ? 'Unlocking…' : 'Unlock dashboard';
  }

  function showLoginError(message) {
    if (message) {
      dom.loginError.textContent = message;
      dom.loginError.hidden = false;
      dom.tokenInput.classList.add('invalid');
    } else {
      dom.loginError.textContent = '';
      dom.loginError.hidden = true;
      dom.tokenInput.classList.remove('invalid');
    }
  }

  function showLogin(message) {
    stopPolling();
    closeModal({ force: true });
    closeDrawer({ silent: true, keepFocus: true });
    showLoginError(message || '');
    dom.tokenInput.value = authToken ? formatToken(authToken) : '';
    dom.tokenInput.disabled = false;
    setLoginBusy(false);
    loginBusy = false;
    switchView('login');
    setTimeout(() => {
      try {
        dom.tokenInput.focus();
        dom.tokenInput.select();
      } catch (_) {
        /* ignore */
      }
    }, 30);
  }

  function handleUnauthorized() {
    if (modal.open) closeModal({ force: true });
    if (drawer.open) closeDrawer({ silent: true, keepFocus: true });
    const message = authToken
      ? 'The access token was rejected. Check the token printed in the Model Dock terminal.'
      : '';
    authToken = authToken || '';
    showLogin(message);
  }

  function showApp() {
    switchView('app');
    setConn('connecting', 'Connecting…');
    consecutiveFailures = 0;
    startPolling(0);
  }

  async function onLoginSubmit(event) {
    event.preventDefault();
    if (loginBusy) return;
    const norm = normalizeToken(dom.tokenInput.value);
    if (!norm) {
      showLoginError('Enter the access token shown in the Model Dock terminal.');
      dom.tokenInput.focus();
      return;
    }
    loginBusy = true;
    setLoginBusy(true);
    showLoginError('');
    const previous = authToken;
    authToken = norm;
    try {
      const data = await api('GET', '/api/state', { timeout: STATE_TIMEOUT_MS, handle401: false });
      storageSet(AUTH_KEY, norm);
      dom.tokenInput.value = formatToken(norm);
      applyState(data);
      showApp();
    } catch (err) {
      authToken = previous;
      if (err.status === 401) {
        showLoginError('That token was not accepted. Check the token printed in the Model Dock terminal.');
        dom.tokenInput.focus();
        dom.tokenInput.select();
      } else {
        showLoginError(err.message || 'Could not reach the server.');
      }
    } finally {
      loginBusy = false;
      setLoginBusy(false);
    }
  }

  // -------------------------------------------------------------------------
  // Shared client state

  let state = null; // last state snapshot from GET /api/state
  let stateReceivedAt = 0;
  let pollTimer = null;
  let stateInFlight = false;
  let consecutiveFailures = 0;
  let pollingActive = false;
  const busy = new Set(); // keys: "start:<sid>", "stop:<sid>", ... and "stop-all", "rescan"

  // null until the user explicitly toggles a folder; null means "all open".
  function loadOpenFolders() {
    const stored = storageGet(OPEN_KEY);
    if (stored === null) return null;
    try {
      const raw = JSON.parse(stored);
      if (!Array.isArray(raw)) return null;
      return new Set(raw.filter((p) => typeof p === 'string'));
    } catch (_) {
      return null;
    }
  }

  function saveOpenFolders() {
    if (openFolders !== null) storageSet(OPEN_KEY, JSON.stringify([...openFolders]));
  }

  let openFolders = loadOpenFolders();

  function isActiveRun(run) {
    return !!(run && run.active);
  }

  function activeRuns() {
    if (!state || !state.runs) return [];
    return Object.values(state.runs)
      .filter(isActiveRun)
      .sort((a, b) => (a.startedAt || 0) - (b.startedAt || 0));
  }

  function anyBusy(sid) {
    return busy.has(`start:${sid}`) || busy.has(`stop:${sid}`) || busy.has(`restart:${sid}`);
  }

  // -------------------------------------------------------------------------
  // Polling

  let statePromise = null;

  function startPolling(delay = 0) {
    pollingActive = true;
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = setTimeout(pollTick, delay);
  }

  function stopPolling() {
    pollingActive = false;
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  async function pollTick() {
    pollTimer = null;
    if (!pollingActive) return;
    if (document.hidden) {
      pollTimer = setTimeout(pollTick, POLL_MS);
      return;
    }
    await refreshState();
    if (!pollingActive) return;
    const delay = consecutiveFailures >= 3 ? POLL_MS * 2 : POLL_MS;
    pollTimer = setTimeout(pollTick, delay);
  }

  function refreshState() {
    if (statePromise) return statePromise;
    statePromise = (async () => {
      try {
        const data = await api('GET', '/api/state', { timeout: STATE_TIMEOUT_MS });
        if (currentView !== 'app') return;
        consecutiveFailures = 0;
        setConn('live', 'Live');
        applyState(data);
      } catch (err) {
        if (err && err.status === 401) return;
        if (currentView !== 'app') return;
        consecutiveFailures++;
        if (consecutiveFailures === 1) setConn('reconnecting', 'Reconnecting…');
        else setConn('offline', 'Offline');
      }
    })().finally(() => {
      statePromise = null;
    });
    return statePromise;
  }

  function applyState(data) {
    if (!data || typeof data !== 'object') return;
    state = data;
    stateReceivedAt = Date.now();
    pushHistory(data.system);
    render();
  }

  function serverNowMs() {
    if (!state) return Date.now();
    return (Number(state.now) || 0) * 1000 + (Date.now() - stateReceivedAt);
  }

  function render() {
    if (!state) return;
    renderHeader();
    renderSystem();
    renderBanners();
    renderRunning();
    renderCatalog();
    renderDrawerState();
  }

  // -------------------------------------------------------------------------
  // System telemetry panel + tiny sparklines

  const history = { cpu: [], ram: [], gpu: Object.create(null) };
  let lastSystemTs = -1;
  const sysRefs = { sig: '', host: null, gpus: new Map(), na: null };

  function pushSample(arr, value) {
    if (!isNum(value)) return;
    arr.push(clamp(value, 0, 100));
    if (arr.length > HISTORY_LEN) arr.shift();
  }

  function pushHistory(system) {
    if (!system) return;
    if (system.ts === lastSystemTs) return;
    lastSystemTs = system.ts;
    pushSample(history.cpu, system.cpuPct);
    pushSample(history.ram, system.ramPct);
    const seen = new Set();
    for (const gpu of system.gpus || []) {
      const key = String(gpu.index);
      seen.add(key);
      if (!history.gpu[key]) history.gpu[key] = [];
      pushSample(history.gpu[key], gpu.utilPct);
    }
    for (const key of Object.keys(history.gpu)) {
      if (!seen.has(key)) delete history.gpu[key];
    }
  }

  function drawSparkline(canvas, values, color, secondaryValues = null, secondaryColor = null) {
    if (!canvas) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const cssW = canvas.clientWidth || 120;
    const cssH = canvas.clientHeight || 28;
    const pxW = Math.max(1, Math.round(cssW * dpr));
    const pxH = Math.max(1, Math.round(cssH * dpr));
    if (canvas.width !== pxW || canvas.height !== pxH) {
      canvas.width = pxW;
      canvas.height = pxH;
    }
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);
    const pad = 3;
    const h = cssH - pad * 2;
    const yFor = (v) => pad + h * (1 - clamp(v, 0, 100) / 100);
    const slot = cssW / (HISTORY_LEN - 1);

    // faint 50% guide
    ctx.strokeStyle = 'rgba(146, 179, 204, 0.14)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, Math.round(yFor(50)) + 0.5);
    ctx.lineTo(cssW, Math.round(yFor(50)) + 0.5);
    ctx.stroke();

    const drawSeries = (rawVals, lineColor, fillAlpha, lineWidth) => {
      const vals = (rawVals || []).slice(-HISTORY_LEN);
      if (!vals.length) return;
      const startX = cssW - (vals.length - 1) * slot;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.strokeStyle = lineColor;
      ctx.lineWidth = lineWidth;
      if (vals.length === 1) {
        ctx.fillStyle = lineColor;
        ctx.beginPath();
        ctx.arc(cssW - 1.5, yFor(vals[0]), 1.6, 0, Math.PI * 2);
        ctx.fill();
        return;
      }
      ctx.beginPath();
      vals.forEach((v, i) => {
        const x = startX + i * slot;
        const y = yFor(v);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
      if (fillAlpha > 0) {
        ctx.lineTo(cssW, cssH);
        ctx.lineTo(startX, cssH);
        ctx.closePath();
        const grad = ctx.createLinearGradient(0, pad, 0, cssH);
        grad.addColorStop(0, hexToRgba(lineColor, fillAlpha));
        grad.addColorStop(1, hexToRgba(lineColor, 0));
        ctx.fillStyle = grad;
        ctx.fill();
      }
    };

    if (secondaryValues && secondaryColor) {
      drawSeries(secondaryValues, secondaryColor, 0, 1.25);
    }
    drawSeries(values, color, 0.22, 1.5);
  }

  function hexToRgba(hex, alpha) {
    const m = /^#?([0-9a-f]{6})$/i.exec(hex);
    if (!m) return `rgba(80, 227, 194, ${alpha})`;
    const n = parseInt(m[1], 16);
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
  }

  const CARD_SKELETONS = {
    host:
      '<div class="metric-head"><div class="metric-title"><span class="metric-label">Host</span>' +
      '<span class="metric-name">CPU &amp; Memory</span></div><span class="metric-value">—</span></div>' +
      '<progress class="meter meter-cpu" max="100" value="0"></progress>' +
      '<div class="metric-sub-row"><span class="metric-sub-label">RAM</span>' +
      '<progress class="meter meter-ram" max="100" value="0"></progress><span class="metric-sub-pct">—</span></div>' +
      '<div class="metric-foot"><span class="metric-sub">—</span>' +
      '<canvas class="sparkline" aria-hidden="true"></canvas></div>',
    gpu:
      '<div class="metric-head"><div class="metric-title"><span class="metric-label">GPU</span>' +
      '<span class="metric-name">NVIDIA GPU</span></div><span class="metric-value">—</span></div>' +
      '<progress class="meter meter-gpu" max="100" value="0"></progress>' +
      '<div class="gpu-vram-row"><span class="gpu-vram-label">VRAM</span>' +
      '<progress class="meter meter-vram" max="100" value="0"></progress><span class="gpu-vram-pct">—</span></div>' +
      '<div class="metric-foot"><span class="metric-sub">—</span>' +
      '<canvas class="sparkline" aria-hidden="true"></canvas></div>',
    gpuNa:
      '<div class="metric-head"><div class="metric-title"><span class="metric-label">GPU</span>' +
      '<span class="metric-name">NVIDIA telemetry</span></div><span class="metric-pill">Unavailable</span></div>' +
      '<div class="metric-na-title">No GPU data</div><div class="metric-sub na-note"></div>',
  };

  function rebuildSystemGrid(gpus) {
    dom.systemGrid.textContent = '';
    sysRefs.gpus = new Map();
    sysRefs.na = null;

    const hostCard = document.createElement('div');
    hostCard.className = 'metric-card host-card';
    hostCard.innerHTML = CARD_SKELETONS.host;
    dom.systemGrid.appendChild(hostCard);
    sysRefs.host = {
      cpuValue: hostCard.querySelector('.metric-head .metric-value'),
      cpuMeter: hostCard.querySelector('.meter-cpu'),
      ramMeter: hostCard.querySelector('.meter-ram'),
      ramPct: hostCard.querySelector('.metric-sub-pct'),
      sub: hostCard.querySelector('.metric-foot .metric-sub'),
      canvas: hostCard.querySelector('.sparkline'),
    };

    for (const gpu of gpus) {
      const card = document.createElement('div');
      card.className = 'metric-card gpu-card';
      card.innerHTML = CARD_SKELETONS.gpu;
      dom.systemGrid.appendChild(card);
      sysRefs.gpus.set(String(gpu.index), {
        label: card.querySelector('.metric-label'),
        name: card.querySelector('.metric-name'),
        value: card.querySelector('.metric-head .metric-value'),
        util: card.querySelector('.meter-gpu'),
        vram: card.querySelector('.meter-vram'),
        vramPct: card.querySelector('.gpu-vram-pct'),
        sub: card.querySelector('.metric-foot .metric-sub'),
        canvas: card.querySelector('.sparkline'),
      });
    }

    if (!gpus.length) {
      const card = document.createElement('div');
      card.className = 'metric-card gpu-na';
      card.innerHTML = CARD_SKELETONS.gpuNa;
      dom.systemGrid.appendChild(card);
      sysRefs.na = { note: card.querySelector('.na-note') };
    }

    sysRefs.sig = systemSig(gpus);
  }

  function systemSig(gpus) {
    const ids = gpus.map((g) => String(g.index)).join(',');
    return `${ids}|${gpus.length ? 'gpu' : 'na'}`;
  }

  function renderSystem() {
    const system = state.system || {};
    const gpus = Array.isArray(system.gpus) ? system.gpus : [];
    const settings = state.settings || {};
    const threshold = Number(settings.vramWarnPercent) || 0;

    if (systemSig(gpus) !== sysRefs.sig) rebuildSystemGrid(gpus);

    const cpuPct = isNum(system.cpuPct) ? system.cpuPct : null;
    const ramPct = isNum(system.ramPct) ? system.ramPct : null;
    if (sysRefs.host) {
      sysRefs.host.cpuValue.textContent = formatPct(cpuPct);
      sysRefs.host.cpuMeter.value = cpuPct === null ? 0 : clamp(cpuPct, 0, 100);
      sysRefs.host.ramMeter.value = ramPct === null ? 0 : clamp(ramPct, 0, 100);
      sysRefs.host.ramPct.textContent = formatPct(ramPct);
      sysRefs.host.sub.textContent =
        isNum(system.ramUsedBytes) && isNum(system.ramTotalBytes)
          ? `${formatBytes(system.ramUsedBytes)} / ${formatBytes(system.ramTotalBytes)} RAM`
          : cpuPct === null
            ? 'Waiting for samples…'
            : 'All cores';
      sysRefs.host.sub.title = sysRefs.host.sub.textContent;
      drawSparkline(sysRefs.host.canvas, history.cpu, '#5eead4', history.ram, '#93c5fd');
    }

    for (const gpu of gpus) {
      const ref = sysRefs.gpus.get(String(gpu.index));
      if (!ref) continue;
      const util = isNum(gpu.utilPct) ? gpu.utilPct : null;
      ref.label.textContent = `GPU ${gpu.index}`;
      ref.name.textContent = gpu.name || 'NVIDIA GPU';
      ref.name.title = gpu.name || '';
      ref.value.textContent = formatPct(util);
      ref.util.value = util === null ? 0 : clamp(util, 0, 100);

      const memPct = isNum(gpu.memUsedPct) ? gpu.memUsedPct : null;
      ref.vram.value = memPct === null ? 0 : clamp(memPct, 0, 100);
      ref.vramPct.textContent = formatPct(memPct);
      ref.vram.classList.toggle('hot', threshold > 0 && memPct !== null && memPct >= threshold);

      const parts = [];
      if (isNum(gpu.memUsedMb) && isNum(gpu.memTotalMb)) {
        parts.push(`${formatMb(gpu.memUsedMb)} / ${formatMb(gpu.memTotalMb)} VRAM`);
      }
      if (isNum(gpu.tempC)) parts.push(`${Math.round(gpu.tempC)}°C`);
      ref.sub.textContent = parts.length ? parts.join(' · ') : 'Telemetry partially unavailable';
      ref.sub.title = ref.sub.textContent;
      drawSparkline(ref.canvas, history.gpu[String(gpu.index)] || [], '#7dd3fc');
    }

    if (sysRefs.na) {
      sysRefs.na.note.textContent = system.gpuNote || 'nvidia-smi is not available on this machine.';
    }

    if (!isNum(system.ts) || system.ts <= 0) {
      dom.systemUpdated.textContent = 'Collecting telemetry…';
    } else {
      dom.systemUpdated.textContent = `Updated ${formatAgo(system.ts, serverNowMs())}`;
    }
  }

  // -------------------------------------------------------------------------
  // Header + banners

  function renderHeader() {
    const settings = state.settings || {};
    const running = activeRuns().length;
    if (dom.rootLabel.textContent !== settings.root) {
      dom.rootLabel.textContent = settings.root || '';
      dom.rootLabel.title = settings.root || '';
      dom.footerRoot.textContent = settings.root || '';
    }
    dom.stopAllBtn.disabled = running === 0 || busy.has('stop-all');
    dom.stopAllBtn.classList.toggle('is-busy', busy.has('stop-all'));
    dom.rescanBtn.disabled = busy.has('rescan');
    dom.rescanBtn.classList.toggle('is-busy', busy.has('rescan'));
  }

  let bannerSig = '';

  function renderBanners() {
    const items = [];
    const settings = state.settings || {};
    const catalog = state.catalog || {};
    for (const warning of catalog.warnings || []) items.push(String(warning));
    if (isNum(settings.port) && isNum(settings.activePort) && settings.port !== settings.activePort) {
      items.push(
        `Port ${settings.port} is saved but Model Dock is still listening on ${settings.activePort}. Restart Model Dock to apply the change.`
      );
    }
    if (settings.authEnabled === false) {
      items.push('Access token protection is disabled. Anyone who can reach this server can launch and stop scripts.');
    }
    const sig = JSON.stringify(items);
    if (sig === bannerSig) return;
    bannerSig = sig;
    dom.bannerRegion.textContent = '';
    for (const text of items) {
      const el = document.createElement('div');
      el.className = 'banner';
      el.setAttribute('role', 'status');
      el.appendChild(iconEl('warning', 16));
      const span = document.createElement('span');
      span.textContent = text;
      el.appendChild(span);
      dom.bannerRegion.appendChild(el);
    }
  }

  // -------------------------------------------------------------------------
  // Run presentation helpers

  function statusInfo(run) {
    if (!run) return null;
    if (isActiveRun(run)) {
      if (run.stopping || run.readiness === 'stopping') return { label: 'Stopping…', cls: 'pill-warning' };
      if (run.readiness === 'ready') return { label: 'Ready', cls: 'pill-ready' };
      if (run.readiness === 'listening') return { label: 'Listening', cls: 'pill-listening' };
      if (run.readiness === 'starting') return { label: 'Starting…', cls: 'pill-starting' };
      return { label: 'Running', cls: 'pill-running' };
    }
    if (run.status === 'failed') return { label: 'Failed', cls: 'pill-failed' };
    if (run.status === 'exited') return { label: 'Exited', cls: 'pill-exited' };
    return { label: 'Stopped', cls: 'pill-stopped' };
  }

  function isLoopbackHost() {
    const host = (window.location.hostname || '').toLowerCase();
    return host === 'localhost' || host === '127.0.0.1' || host === '::1' || host === '[::1]';
  }

  function listenerHost(listener) {
    const bind = String(listener.bind || '');
    if (listener.localOnly || bind === '::1' || bind.startsWith('127.')) return '127.0.0.1';
    if (!bind || bind === '0.0.0.0' || bind === '::') return window.location.hostname || 'localhost';
    if (bind.startsWith('::ffff:')) return bind.slice(7);
    return bind;
  }

  function listenerUrl(listener) {
    const host = listenerHost(listener);
    const h = host.includes(':') ? `[${host}]` : host;
    return `http://${h}:${listener.port}/`;
  }

  function canOpenListener(listener) {
    if (!listener || !listener.port) return false;
    return listener.localOnly ? isLoopbackHost() : true;
  }

  function primaryOpenUrl(run) {
    const list = (run.listeners || []).filter(canOpenListener);
    if (!list.length) return '';
    const pick = list.find((l) => l.ready) || list[0];
    return listenerUrl(pick);
  }

  function chipsSignature(run) {
    const listeners = (run.listeners || []).map((l) => [l.port, l.bind, l.family, l.localOnly, l.ready]);
    return `${run.readiness}|${run.stopping ? 1 : 0}|${JSON.stringify(listeners)}`;
  }

  function buildListenerChips(run) {
    const nodes = [];
    const listeners = run.listeners || [];
    if (!listeners.length) {
      const note = document.createElement('span');
      note.className = 'run-links-note';
      if (run.stopping || run.readiness === 'stopping') note.textContent = 'Stopping the process…';
      else if (run.readiness === 'starting' || run.readiness === 'listening') note.textContent = 'Waiting for a listening port…';
      else note.textContent = 'No open ports detected';
      nodes.push(note);
      return nodes;
    }
    for (const listener of listeners) {
      if (canOpenListener(listener)) {
        const url = listenerUrl(listener);
        const a = document.createElement('a');
        a.className = `port-chip${listener.ready ? '' : ' pending'}`;
        a.href = url;
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        a.title = `${url} — ${listener.ready ? 'responding' : 'waiting for an HTTP response'}`;
        const label = document.createElement('span');
        label.textContent = `:${listener.port}`;
        a.append(label, iconEl('open', 12));
        nodes.push(a);
      } else {
        const span = document.createElement('span');
        span.className = 'port-chip local';
        span.textContent = `:${listener.port} · local only`;
        span.title = `Listening on ${listener.bind || '127.0.0.1'} only. Open it from the machine running the model, not from this device.`;
        nodes.push(span);
      }
    }
    return nodes;
  }

  function describeTelemetry(run, nowMs) {
    if (isActiveRun(run)) {
      const cpu = run.stats && isNum(run.stats.cpuPct) ? `${run.stats.cpuPct.toFixed(1)}%` : '—';
      const ram = run.stats && isNum(run.stats.ramMb) ? formatMb(run.stats.ramMb) : '—';
      const up = `up ${formatUptime(nowMs - (run.startedAt || 0) * 1000)}`;
      const main = `CPU ${cpu} · RAM ${ram}`;
      const note = run.stopping || run.readiness === 'stopping' ? 'Stopping…' : up;
      return { main, note };
    }
    const when = formatAgo(run.endedAt || run.startedAt, nowMs);
    if (run.status === 'failed') {
      const exit = isNum(run.exitCode) ? ` · exit ${run.exitCode}` : '';
      return { main: `Failed ${when}${exit}`, note: run.error || '' };
    }
    if (run.status === 'exited') {
      const exit = isNum(run.exitCode) ? ` · exit ${run.exitCode}` : '';
      return { main: `Exited ${when}${exit}`, note: run.error || '' };
    }
    return { main: `Stopped ${when}`, note: run.error || '' };
  }

  // -------------------------------------------------------------------------
  // Running now cards

  const RUN_CARD_SKELETON =
    '<div class="run-head"><div class="run-title-wrap"><span class="run-name"></span>' +
    '<span class="run-file"></span></div><span class="status-pill"></span></div>' +
    '<div class="run-links"></div>' +
    '<div class="run-telemetry"><span class="run-stats"></span><span class="run-uptime"></span></div>' +
    '<div class="run-actions">' +
    `<button type="button" class="btn btn-small btn-ghost" data-action="console">${iconMarkup('console', 14)}<span>Console</span></button>` +
    `<button type="button" class="btn btn-small btn-ghost" data-action="peek" title="Peek inside script">${iconMarkup('eye', 14)}<span>Peek</span></button>` +
    `<button type="button" class="btn btn-small btn-ghost" data-action="restart">${iconMarkup('restart', 14)}<span>Restart</span></button>` +
    '<span class="spacer"></span>' +
    `<button type="button" class="btn btn-small btn-danger-ghost" data-action="stop">${iconMarkup('stop', 12)}<span>Stop</span></button>` +
    '</div>';

  const runCards = new Map(); // sid -> { runId, el, refs, linksSig }

  function makeRunCard(sid, run) {
    const el = document.createElement('article');
    el.className = 'run-card';
    el.dataset.sid = sid;
    el.innerHTML = RUN_CARD_SKELETON; // constant markup only
    return {
      runId: run.id,
      el,
      linksSig: '',
      refs: {
        name: el.querySelector('.run-name'),
        file: el.querySelector('.run-file'),
        pill: el.querySelector('.status-pill'),
        links: el.querySelector('.run-links'),
        stats: el.querySelector('.run-stats'),
        uptime: el.querySelector('.run-uptime'),
        consoleBtn: el.querySelector('[data-action="console"]'),
        peekBtn: el.querySelector('[data-action="peek"]'),
        restartBtn: el.querySelector('[data-action="restart"]'),
        stopBtn: el.querySelector('[data-action="stop"]'),
      },
    };
  }

  function updateRunCard(entry, run, nowMs) {
    const refs = entry.refs;
    const name = run.name || run.filename || 'Launcher';
    refs.name.textContent = name;
    refs.name.title = name;
    refs.file.textContent = run.relPath || run.filename || '';
    refs.file.title = refs.file.textContent;

    const st = statusInfo(run);
    refs.pill.className = `status-pill ${st.cls}`;
    refs.pill.textContent = st.label;

    const sig = chipsSignature(run);
    if (sig !== entry.linksSig) {
      entry.linksSig = sig;
      refs.links.textContent = '';
      for (const node of buildListenerChips(run)) refs.links.appendChild(node);
    }

    const tele = describeTelemetry(run, nowMs);
    refs.stats.textContent = tele.main;
    refs.uptime.textContent = tele.note;
    refs.uptime.title = tele.note;

    const stopping = !!(run.stopping || run.readiness === 'stopping');
    const bStop = busy.has(`stop:${run.scriptId}`);
    const bRestart = busy.has(`restart:${run.scriptId}`);
    const bStart = busy.has(`start:${run.scriptId}`);
    refs.stopBtn.disabled = stopping || bStop || bRestart || bStart;
    refs.stopBtn.classList.toggle('is-busy', bStop);
    refs.restartBtn.disabled = stopping || bStop || bRestart || bStart;
    refs.restartBtn.classList.toggle('is-busy', bRestart);
    refs.consoleBtn.disabled = false;
    if (refs.peekBtn) {
      const inCatalog = !!findScriptInCatalog(run.scriptId);
      refs.peekBtn.hidden = !inCatalog;
      refs.peekBtn.title = `Peek inside ${run.filename || 'script'}`;
    }
  }

  function renderRunning() {
    const runs = activeRuns();
    dom.runningSection.hidden = runs.length === 0;
    dom.runningCount.textContent = String(runs.length);
    const nowMs = serverNowMs();
    const seen = new Set();
    let prev = null;

    for (const run of runs) {
      const sid = run.scriptId;
      seen.add(sid);
      let entry = runCards.get(sid);
      if (entry && entry.runId !== run.id) {
        entry.el.remove();
        runCards.delete(sid);
        entry = null;
      }
      if (!entry) {
        entry = makeRunCard(sid, run);
        runCards.set(sid, entry);
      }
      updateRunCard(entry, run, nowMs);
      const node = entry.el;
      if (prev === null) {
        if (dom.runningGrid.firstElementChild !== node) dom.runningGrid.prepend(node);
      } else if (prev.nextElementSibling !== node) {
        prev.after(node);
      }
      prev = node;
    }

    for (const [sid, entry] of [...runCards]) {
      if (!seen.has(sid) || !dom.runningGrid.contains(entry.el)) {
        entry.el.remove();
        runCards.delete(sid);
      }
    }
    if (prev) {
      while (prev.nextElementSibling) prev.nextElementSibling.remove();
    } else if (runs.length === 0) {
      dom.runningGrid.textContent = '';
    }
  }

  // -------------------------------------------------------------------------
  // Catalog: folders, script rows and search

  const SCRIPT_ROW_SKELETON =
    '<div class="script-main"><div class="script-title-line"><span class="script-name"></span>' +
    '<span class="status-pill" hidden></span></div><div class="script-file"></div></div>' +
    '<div class="script-telemetry"><span class="telemetry-res"></span><span class="telemetry-note"></span></div>' +
    '<div class="script-actions">' +
    `<button type="button" class="btn btn-small btn-primary" data-action="start">${iconMarkup('play', 13)}<span>Start</span></button>` +
    `<button type="button" class="btn btn-small btn-danger-ghost" data-action="stop">${iconMarkup('stop', 12)}<span>Stop</span></button>` +
    `<button type="button" class="btn btn-small btn-ghost" data-action="restart">${iconMarkup('restart', 14)}<span>Restart</span></button>` +
    `<a class="btn btn-small btn-ghost" data-action="open" target="_blank" rel="noopener noreferrer">${iconMarkup('open', 13)}<span>Open</span></a>` +
    `<button type="button" class="btn btn-small btn-ghost" data-action="console">${iconMarkup('terminal', 14)}<span>Console</span></button>` +
    `<button type="button" class="btn btn-small btn-ghost" data-action="peek" title="Peek inside script">${iconMarkup('eye', 14)}<span>Peek</span></button>` +
    '</div>';

  const catalogState = {
    key: null,
    folders: new Map(), // folder path -> { details, runningEl, rows: Map(sid -> refs) }
    matched: 0,
    total: 0,
    shownFolders: 0,
    searching: false,
  };

  function isFolderOpen(path) {
    return openFolders === null ? true : openFolders.has(path);
  }

  function handleFolderToggle(event) {
    const details = event.currentTarget;
    if (!details || !details.classList.contains('folder')) return;
    const current = details.open ? '1' : '0';
    if (details.dataset.applied === current) return; // programmatic change
    details.dataset.applied = current;
    if (catalogState.searching) return; // search temporarily forces folders open
    const path = details.dataset.path || '';
    if (openFolders === null) {
      const all = state && state.catalog && Array.isArray(state.catalog.folders) ? state.catalog.folders : [];
      openFolders = new Set(all.map((f) => f.path || ''));
    }
    if (details.open) openFolders.add(path);
    else openFolders.delete(path);
    saveOpenFolders();
  }

  function buildEmptyState(title, descNodesOrText, actions) {
    const wrap = document.createElement('div');
    wrap.className = 'empty-state';
    const ic = document.createElement('div');
    ic.className = 'empty-icon';
    ic.appendChild(iconEl('folder', 22));
    const heading = document.createElement('div');
    heading.className = 'empty-title';
    heading.textContent = title;
    const desc = document.createElement('div');
    desc.className = 'empty-desc';
    const descNodes = Array.isArray(descNodesOrText) ? descNodesOrText : [descNodesOrText];
    for (const node of descNodes) {
      desc.appendChild(typeof node === 'string' ? document.createTextNode(node) : node);
    }
    wrap.append(ic, heading, desc);
    if (actions && actions.length) {
      const row = document.createElement('div');
      row.className = 'empty-actions';
      for (const action of actions) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = `btn btn-small ${action.cls || 'btn-ghost'}`;
        btn.dataset.emptyAction = action.action;
        btn.textContent = action.label;
        row.appendChild(btn);
      }
      wrap.appendChild(row);
    }
    return wrap;
  }

  function codeNode(text) {
    const code = document.createElement('code');
    code.textContent = text;
    return code;
  }

  function buildScriptRow(script) {
    const row = document.createElement('div');
    row.className = 'script-row';
    row.dataset.sid = script.id;
    row.innerHTML = SCRIPT_ROW_SKELETON; // constant markup only
    const refs = {
      name: row.querySelector('.script-name'),
      pill: row.querySelector('.script-title-line .status-pill'),
      file: row.querySelector('.script-file'),
      res: row.querySelector('.telemetry-res'),
      note: row.querySelector('.telemetry-note'),
      btnStart: row.querySelector('[data-action="start"]'),
      btnStop: row.querySelector('[data-action="stop"]'),
      btnRestart: row.querySelector('[data-action="restart"]'),
      btnOpen: row.querySelector('[data-action="open"]'),
      btnConsole: row.querySelector('[data-action="console"]'),
    };
    const name = script.name || script.filename || 'Launcher';
    refs.name.textContent = name;
    refs.name.title = name;
    refs.file.textContent = script.relPath || script.filename || '';
    refs.file.title = refs.file.textContent;
    return { row, refs };
  }

  function rebuildCatalog(catalog, query, settings) {
    dom.catalog.textContent = '';
    catalogState.folders = new Map();
    const folders = Array.isArray(catalog.folders) ? catalog.folders : [];
    const searching = query.length > 0;
    let total = 0;
    let matched = 0;
    let shownFolders = 0;

    for (const folder of folders) {
      const scripts = Array.isArray(folder.scripts) ? folder.scripts : [];
      total += scripts.length;
      if (!scripts.length) continue;
      let visible = scripts;
      if (searching) {
        const folderHit =
          String(folder.label || '').toLowerCase().includes(query) ||
          String(folder.path || '').toLowerCase().includes(query);
        visible = folderHit
          ? scripts
          : scripts.filter((s) =>
              `${s.name || ''}\n${s.filename || ''}\n${s.relPath || ''}`.toLowerCase().includes(query)
            );
        if (!visible.length) continue;
      }
      matched += visible.length;
      shownFolders++;

      const folderPath = folder.path || '';
      const details = document.createElement('details');
      details.className = 'folder';
      details.dataset.path = folderPath;
      const wantOpen = searching ? true : isFolderOpen(folderPath);
      details.open = wantOpen;
      details.dataset.applied = wantOpen ? '1' : '0';

      const summary = document.createElement('summary');
      const chev = document.createElement('span');
      chev.className = 'folder-chevron';
      chev.appendChild(iconEl('chevron', 14));

      const labelWrap = document.createElement('span');
      labelWrap.className = 'folder-label-wrap';
      const label = document.createElement('span');
      label.className = 'folder-label';
      label.textContent = folder.label || folderPath || 'Root';
      label.title = label.textContent;
      labelWrap.appendChild(label);
      if (!folderPath) {
        const base = String(settings.root || '').split(/[\\/]+/).filter(Boolean).pop() || 'root';
        const hint = document.createElement('span');
        hint.className = 'folder-root-hint';
        hint.textContent = base;
        labelWrap.appendChild(hint);
      }

      const meta = document.createElement('span');
      meta.className = 'folder-meta';
      const runningEl = document.createElement('span');
      runningEl.className = 'folder-running';
      runningEl.hidden = true;
      const countEl = document.createElement('span');
      countEl.className = 'folder-count';
      countEl.textContent = plural(visible.length, 'script', 'scripts');
      meta.append(runningEl, countEl);
      summary.append(chev, labelWrap, meta);

      const body = document.createElement('div');
      body.className = 'folder-body';
      const rows = new Map();
      for (const script of visible) {
        const built = buildScriptRow(script);
        rows.set(script.id, built.refs);
        body.appendChild(built.row);
      }

      details.append(summary, body);
      details.addEventListener('toggle', handleFolderToggle);
      dom.catalog.appendChild(details);
      catalogState.folders.set(folderPath, { details, runningEl, rows });
    }

    catalogState.matched = matched;
    catalogState.total = total;
    catalogState.shownFolders = shownFolders;
    catalogState.searching = searching;

    if (total === 0) {
      const depth = Number(settings.scanDepth) || 0;
      const desc = [
        `No files ending in ${settings.extension || '.bat'} with “${settings.nameContains || 'run'}” in the name were found up to `,
        codeNode(`${depth} ${depth === 1 ? 'level' : 'levels'} deep`),
        ' below ',
        codeNode(settings.root || 'the root folder'),
        '. Add launchers there, or change the root folder and scan depth in Settings.',
      ];
      dom.catalog.appendChild(
        buildEmptyState('No launchers found', desc, [
          { label: 'Open settings', action: 'settings', cls: 'btn-primary' },
          { label: 'Rescan', action: 'rescan' },
        ])
      );
    } else if (searching && matched === 0) {
      dom.catalog.appendChild(
        buildEmptyState('No matching launchers', `Nothing matches “${dom.searchInput.value.trim()}”. Try a shorter search or clear it.`, [
          { label: 'Clear search', action: 'clear-search' },
        ])
      );
    }
  }

  function updateScriptRow(refs, run, nowMs, sid) {
    const st = statusInfo(run);
    if (st) {
      refs.pill.hidden = false;
      refs.pill.className = `status-pill ${st.cls}`;
      refs.pill.textContent = st.label;
    } else {
      refs.pill.hidden = true;
    }

    if (!run) {
      refs.res.textContent = 'Not started';
      refs.res.title = '';
      refs.note.textContent = '';
      refs.note.title = '';
    } else {
      const tele = describeTelemetry(run, nowMs);
      refs.res.textContent = tele.main;
      refs.res.title = tele.main;
      refs.note.textContent = tele.note;
      refs.note.title = tele.note;
    }

    const active = isActiveRun(run);
    const stopping = active && !!(run.stopping || run.readiness === 'stopping');
    const any = anyBusy(sid);
    const openUrl = active ? primaryOpenUrl(run) : '';

    refs.btnStart.hidden = active;
    refs.btnStop.hidden = !active;
    refs.btnRestart.hidden = !active;
    refs.btnOpen.hidden = !openUrl;
    refs.btnConsole.hidden = !run;

    if (openUrl) refs.btnOpen.href = openUrl;
    else refs.btnOpen.removeAttribute('href');

    refs.btnStart.disabled = active || any;
    refs.btnStart.classList.toggle('is-busy', busy.has(`start:${sid}`));
    refs.btnStop.disabled = !active || stopping || any;
    refs.btnStop.classList.toggle('is-busy', busy.has(`stop:${sid}`));
    refs.btnRestart.disabled = !active || stopping || any;
    refs.btnRestart.classList.toggle('is-busy', busy.has(`restart:${sid}`));
    refs.btnConsole.disabled = !run;
    refs.btnConsole.title = run ? `View console output for ${run.name || run.filename}` : '';
  }

  function updateCatalogDynamic() {
    const runs = state.runs || {};
    const nowMs = serverNowMs();
    for (const folder of catalogState.folders.values()) {
      let running = 0;
      for (const [sid, refs] of folder.rows) {
        const run = runs[sid] || null;
        if (isActiveRun(run)) running++;
        updateScriptRow(refs, run, nowMs, sid);
      }
      folder.runningEl.hidden = running === 0;
      folder.runningEl.textContent = `${running} running`;
    }
  }

  function renderCatalog() {
    const catalog = state.catalog || { folders: [] };
    const settings = state.settings || {};
    const queryRaw = dom.searchInput.value.trim();
    const query = queryRaw.toLowerCase();
    const key = `${catalog.revision || ''}|${query}`;
    if (key !== catalogState.key) {
      rebuildCatalog(catalog, query, settings);
      catalogState.key = key;
    }
    updateCatalogDynamic();

    const allFolders = Array.isArray(catalog.allFolders) ? catalog.allFolders : [];
    const hiddenCount = allFolders.filter((f) => f && f.disabled).length;
    if (query) {
      dom.catalogSummary.textContent = `${catalogState.matched} of ${plural(catalogState.total, 'launcher', 'launchers')} match “${queryRaw}”`;
    } else {
      const hiddenNote = hiddenCount > 0 ? ` · ${plural(hiddenCount, 'folder', 'folders')} hidden` : '';
      dom.catalogSummary.textContent = `${plural(catalogState.total, 'launcher', 'launchers')} in ${plural(catalogState.shownFolders, 'folder', 'folders')} · scanning ${plural(Number(settings.scanDepth) || 0, 'level', 'levels')} deep${hiddenNote}`;
    }
    dom.catalogSummary.title = `Filenames containing “${settings.nameContains || 'run'}” and ending in ${settings.extension || '.bat'}`;
  }

  // -------------------------------------------------------------------------
  // Modal system

  const modal = { open: false, busy: false, opts: null, lastFocus: null, seq: 0 };

  function setModalBusy(isBusy) {
    modal.busy = isBusy;
    dom.modalConfirmBtn.disabled = isBusy;
    dom.modalCancelBtn.disabled = isBusy;
    dom.modalConfirmBtn.classList.toggle('is-busy', isBusy);
  }

  function showModalError(message) {
    if (message) {
      dom.modalError.textContent = message;
      dom.modalError.hidden = false;
    } else {
      dom.modalError.textContent = '';
      dom.modalError.hidden = true;
    }
  }

  function openModal(opts) {
    const wasOpen = modal.open;
    modal.seq++;
    modal.open = true;
    modal.opts = opts;
    if (!wasOpen) {
      modal.lastFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    }
    dom.modalDialog.classList.toggle('modal-wide', !!opts.wide);
    dom.modalRoot.dataset.tone = opts.tone || 'default';
    dom.modalIcon.textContent = '';
    dom.modalIcon.appendChild(iconEl(opts.icon || 'info', 22));
    dom.modalTitle.textContent = opts.title || '';
    if (opts.message) {
      dom.modalMessage.textContent = opts.message;
      dom.modalMessage.hidden = false;
    } else {
      dom.modalMessage.textContent = '';
      dom.modalMessage.hidden = true;
    }
    dom.modalBody.textContent = '';
    if (opts.body) dom.modalBody.appendChild(opts.body);
    dom.modalCancelBtn.hidden = !!opts.hideCancel;
    dom.modalCancelBtn.textContent = opts.cancelLabel || 'Cancel';
    dom.modalConfirmBtn.className = `btn ${opts.confirmClass || 'btn-primary'}`;
    dom.modalConfirmBtn.textContent = opts.confirmLabel || 'Confirm';
    setModalBusy(false);
    showModalError(opts.error || '');
    dom.modalRoot.hidden = false;
    document.body.classList.add('modal-open');

    const seq = modal.seq;
    setTimeout(() => {
      if (modal.seq !== seq || !modal.open) return;
      const mode = opts.initialFocus || (opts.tone === 'warning' || opts.tone === 'danger' ? 'cancel' : 'input');
      let target = null;
      if (mode === 'cancel' && !opts.hideCancel) target = dom.modalCancelBtn;
      else if (mode === 'confirm') target = dom.modalConfirmBtn;
      if (!target) target = dom.modalBody.querySelector('input:not([disabled]), select, textarea');
      if (!target || target.hidden) target = dom.modalConfirmBtn;
      try {
        target.focus();
        if (target.tagName === 'INPUT' && target.type === 'text') target.select();
      } catch (_) {
        /* ignore */
      }
    }, 20);
  }

  function closeModal(opts = {}) {
    if (!modal.open) {
      dom.modalRoot.hidden = true;
      return;
    }
    if (modal.busy && !opts.force) return;
    modal.seq++;
    modal.open = false;
    modal.busy = false;
    modal.opts = null;
    dom.modalRoot.hidden = true;
    dom.modalRoot.dataset.tone = '';
    dom.modalDialog.classList.remove('modal-wide');
    dom.modalBody.textContent = '';
    dom.modalConfirmBtn.classList.remove('is-busy');
    dom.modalConfirmBtn.disabled = false;
    dom.modalCancelBtn.disabled = false;
    document.body.classList.remove('modal-open');
    const previous = modal.lastFocus;
    modal.lastFocus = null;
    if (!opts.keepFocus && previous && document.contains(previous)) {
      try {
        previous.focus();
      } catch (_) {
        /* ignore */
      }
    }
  }

  async function confirmModal() {
    if (!modal.open || modal.busy || !modal.opts || typeof modal.opts.onConfirm !== 'function') return;
    const seq = modal.seq;
    showModalError('');
    setModalBusy(true);
    try {
      await modal.opts.onConfirm();
    } catch (err) {
      if (modal.seq === seq && modal.open) {
        showModalError((err && err.message) || 'Something went wrong.');
      }
    } finally {
      if (modal.seq === seq) setModalBusy(false);
    }
  }

  function onModalKeydown(event) {
    if (!modal.open) return;
    if (event.key === 'Enter' && event.target && event.target.tagName === 'INPUT') {
      event.preventDefault();
      confirmModal();
      return;
    }
    if (event.key === 'Tab') {
      const focusables = Array.from(
        dom.modalDialog.querySelectorAll(
          'button:not([hidden]):not(:disabled), input:not([disabled]):not([hidden]), a[href], select, textarea'
        )
      ).filter((el) => el.offsetParent !== null);
      if (!focusables.length) {
        event.preventDefault();
        dom.modalDialog.focus();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (event.shiftKey && (document.activeElement === first || document.activeElement === dom.modalDialog)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  }

  // -------------------------------------------------------------------------
  // Settings modal

  function makeField(opts) {
    const wrap = document.createElement('div');
    wrap.className = 'field';
    const label = document.createElement('label');
    label.className = 'field-label';
    label.htmlFor = opts.id;
    label.textContent = opts.label;
    const input = document.createElement('input');
    input.id = opts.id;
    input.name = opts.name || opts.id;
    input.className = 'text-input';
    input.type = opts.type || 'text';
    input.autocomplete = 'off';
    input.spellcheck = false;
    input.value = opts.value === undefined || opts.value === null ? '' : String(opts.value);
    if (opts.type === 'number') {
      input.min = String(opts.min);
      input.max = String(opts.max);
      input.step = '1';
      input.inputMode = 'numeric';
    }
    const hint = document.createElement('div');
    hint.className = 'field-hint';
    hint.id = `${opts.id}Hint`;
    hint.textContent = opts.hint || '';
    input.setAttribute('aria-describedby', hint.id);
    input.addEventListener('input', () => input.classList.remove('invalid'));
    wrap.append(label, input, hint);
    return { wrap, input };
  }

  function readIntField(input, label, min, max) {
    const raw = input.value.trim();
    if (!/^\d+$/.test(raw)) {
      input.classList.add('invalid');
      throw new Error(`${label} must be a whole number between ${min} and ${max}.`);
    }
    const value = Number(raw);
    if (!Number.isInteger(value) || value < min || value > max) {
      input.classList.add('invalid');
      throw new Error(`${label} must be a whole number between ${min} and ${max}.`);
    }
    return value;
  }

  function addInfoRow(container, label, value) {
    const row = document.createElement('div');
    row.className = 'settings-info-row';
    const key = document.createElement('span');
    key.className = 'settings-info-key';
    key.textContent = label;
    const val = document.createElement('span');
    val.className = 'settings-info-value';
    val.textContent = value;
    row.append(key, val);
    container.appendChild(row);
  }

  function openSettingsModal() {
    if (!state) return;
    const s = state.settings || {};
    const body = document.createElement('div');
    body.className = 'form-grid';

    const rootField = makeField({
      id: 'setRoot',
      label: 'Root folder',
      value: s.root || '',
      hint: 'Absolute local folder that contains your launcher scripts. Applied as soon as you save.',
    });
    const depthField = makeField({
      id: 'setDepth',
      label: 'Folder depth',
      type: 'number',
      min: 0,
      max: 10,
      value: s.scanDepth,
      hint: '0 scans only the root folder. Default is 3.',
    });
    const vramField = makeField({
      id: 'setVram',
      label: 'VRAM warning (%)',
      type: 'number',
      min: 0,
      max: 100,
      value: s.vramWarnPercent,
      hint: 'Warn before launching when any GPU is at or above this VRAM usage. 0 disables the warning.',
    });
    const portField = makeField({
      id: 'setPort',
      label: 'Web port',
      type: 'number',
      min: 1,
      max: 65535,
      value: s.port,
      hint: `Takes effect after restarting Model Dock. Currently listening on port ${s.activePort}.`,
    });

    const inline = document.createElement('div');
    inline.className = 'field-inline';
    inline.append(depthField.wrap, vramField.wrap);

    // Visible folders whitelist (only checked folders & their subfolders show up).
    // Rendered as a collapsible tree built client-side from the flat
    // catalog.allFolders list; intermediate folders with no scripts of
    // their own are synthesized so e.g. images/flux nests under images.
    const catalog = state.catalog || {};
    const discovered = Array.isArray(catalog.allFolders) ? catalog.allFolders : [];
    const savedEnabled = Array.isArray(s.enabledFolders) ? s.enabledFolders : null;
    const isUnrestricted = savedEnabled === null;
    let whitelistEdited = false;
    const enabledMap = new Map(); // lower -> canonical path

    if (savedEnabled !== null) {
      for (const p of savedEnabled) {
        if (typeof p === 'string' && p.trim()) {
          const clean = p.replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
          if (clean) enabledMap.set(clean.toLowerCase(), clean);
        }
      }
    }

    const folderItems = [];
    const seenPaths = new Set();
    for (const f of discovered) {
      if (!f || !f.path) continue; // Root is always visible when it contains scripts.
      const key = f.path.toLowerCase();
      if (seenPaths.has(key)) continue;
      seenPaths.add(key);
      folderItems.push({ path: f.path, key, scriptCount: Number(f.scriptCount) || 0, missing: false, discovered: true });
    }
    for (const [key, cleanPath] of enabledMap) {
      if (seenPaths.has(key)) continue;
      seenPaths.add(key);
      folderItems.push({ path: cleanPath, key, scriptCount: 0, missing: true, discovered: false });
    }

    // Tree nodes: { path, key, segment, scriptCount, missing, discovered,
    //               children, subtreeCount, hasDiscovered, refs }
    const treeRoots = [];
    const treeNodes = [];
    const nodeByKey = new Map();
    const getOrCreateNode = (prefix, segment) => {
      const key = prefix.toLowerCase();
      let node = nodeByKey.get(key);
      if (!node) {
        node = {
          path: prefix,
          key,
          segment,
          scriptCount: 0,
          missing: false,
          discovered: false,
          children: [],
          subtreeCount: 0,
          hasDiscovered: false,
          refs: null,
        };
        nodeByKey.set(key, node);
        treeNodes.push(node);
        if (!key.includes('/')) {
          treeRoots.push(node);
        } else {
          const parent = nodeByKey.get(key.slice(0, key.lastIndexOf('/')));
          if (parent) parent.children.push(node);
        }
      }
      return node;
    };
    for (const item of folderItems) {
      let prefix = '';
      let node = null;
      for (const segment of item.path.split('/').filter(Boolean)) {
        prefix = prefix ? `${prefix}/${segment}` : segment;
        node = getOrCreateNode(prefix, segment);
      }
      if (node) {
        node.scriptCount = item.scriptCount;
        node.missing = item.missing;
        node.discovered = item.discovered;
      }
    }
    const sortTree = (nodes) => {
      nodes.sort((a, b) => a.segment.localeCompare(b.segment, undefined, { numeric: true, sensitivity: 'base' }));
      for (const n of nodes) sortTree(n.children);
    };
    sortTree(treeRoots);
    const computeTreeCounts = (node) => {
      node.subtreeCount = node.scriptCount;
      node.hasDiscovered = node.discovered;
      for (const child of node.children) {
        computeTreeCounts(child);
        node.subtreeCount += child.subtreeCount;
        node.hasDiscovered = node.hasDiscovered || child.hasDiscovered;
      }
    };
    for (const root of treeRoots) computeTreeCounts(root);

    const isStrictAncestor = (ancestorKey, key) => key.startsWith(`${ancestorKey}/`);
    const isEnabledByParent = (key) => {
      for (const ek of enabledMap.keys()) {
        if (isStrictAncestor(ek, key)) return true;
      }
      return false;
    };
    const hasEnabledDescendant = (key) => {
      for (const ek of enabledMap.keys()) {
        if (isStrictAncestor(key, ek)) return true;
      }
      return false;
    };
    // Checking a parent covers its descendants, so drop their entries;
    // unchecking the parent then turns the whole subtree off.
    const pruneDescendants = (key) => {
      for (const ek of [...enabledMap.keys()]) {
        if (isStrictAncestor(key, ek)) enabledMap.delete(ek);
      }
    };
    const pruneToTopmost = () => {
      for (const ek of [...enabledMap.keys()]) {
        for (const other of enabledMap.keys()) {
          if (other !== ek && isStrictAncestor(other, ek)) {
            enabledMap.delete(ek);
            break;
          }
        }
      }
    };
    const seedTopLevelAll = () => {
      enabledMap.clear();
      for (const root of treeRoots) {
        if (root.hasDiscovered) enabledMap.set(root.key, root.path);
      }
    };
    const topmostEnabledPaths = () => {
      pruneToTopmost();
      return Array.from(enabledMap.values());
    };

    if (!isUnrestricted) pruneToTopmost();
    if (isUnrestricted) seedTopLevelAll();

    const folderSection = document.createElement('div');
    folderSection.className = 'field';
    const folderHead = document.createElement('div');
    folderHead.className = 'folder-picker-head';
    const folderLabel = document.createElement('span');
    folderLabel.className = 'field-label';
    folderLabel.textContent = 'Visible folders (whitelist)';
    const folderTools = document.createElement('div');
    folderTools.className = 'folder-picker-tools';
    const showAllBtn = document.createElement('button');
    showAllBtn.type = 'button';
    showAllBtn.className = 'link-btn';
    showAllBtn.textContent = 'Allow all';
    const hideAllBtn = document.createElement('button');
    hideAllBtn.type = 'button';
    hideAllBtn.className = 'link-btn';
    hideAllBtn.textContent = 'Clear';
    const expandAllBtn = document.createElement('button');
    expandAllBtn.type = 'button';
    expandAllBtn.className = 'link-btn';
    expandAllBtn.textContent = 'Expand all';
    const collapseAllBtn = document.createElement('button');
    collapseAllBtn.type = 'button';
    collapseAllBtn.className = 'link-btn';
    collapseAllBtn.textContent = 'Collapse all';
    folderTools.append(showAllBtn, hideAllBtn, expandAllBtn, collapseAllBtn);
    folderHead.append(folderLabel, folderTools);

    const folderList = document.createElement('div');
    folderList.className = 'folder-picker-list';

    const syncFolderTree = () => {
      for (const node of treeNodes) {
        const { el, input, badge } = node.refs;
        const parentOn = isEnabledByParent(node.key);
        const explicit = enabledMap.has(node.key);
        const descendantOn = hasEnabledDescendant(node.key);
        const effective = explicit || parentOn;
        input.checked = effective;
        input.indeterminate = !effective && descendantOn;
        input.disabled = parentOn;
        el.classList.toggle('is-disabled', !effective);
        el.classList.toggle('is-parent-enabled', parentOn);
        el.classList.toggle('is-partial', !effective && descendantOn);
        if (parentOn) {
          badge.textContent = 'via parent';
        } else if (node.missing) {
          badge.textContent = explicit ? 'missing · allowed' : descendantOn ? 'missing · partial' : 'will remove';
        } else if (node.scriptCount === node.subtreeCount) {
          badge.textContent = plural(node.subtreeCount, 'script', 'scripts');
        } else {
          badge.textContent = `${node.scriptCount} here · ${node.subtreeCount} total`;
        }
      }
    };

    const setNodeExpanded = (node, expanded) => {
      if (!node.refs || !node.refs.chevron) return;
      node.refs.childrenEl.hidden = !expanded;
      node.refs.el.classList.toggle('is-expanded', expanded);
      node.refs.chevron.setAttribute('aria-expanded', String(expanded));
      node.refs.chevron.setAttribute('aria-label', `${expanded ? 'Collapse' : 'Expand'} ${node.path}`);
    };
    const setAllExpanded = (expanded) => {
      for (const node of treeNodes) setNodeExpanded(node, expanded);
    };

    const buildTree = (node, container) => {
      const row = document.createElement('div');
      row.className = `folder-picker-row${node.children.length ? ' has-children is-expanded' : ''}`;
      let chevronBtn = null;
      if (node.children.length) {
        chevronBtn = document.createElement('button');
        chevronBtn.type = 'button';
        chevronBtn.className = 'folder-picker-chevron';
        chevronBtn.setAttribute('aria-expanded', 'true');
        chevronBtn.setAttribute('aria-label', `Collapse ${node.path}`);
        chevronBtn.appendChild(iconEl('chevron', 14));
        // Currently hidden means collapsed, so expand it; currently visible
        // means expanded, so collapse it. (Passing !hidden as `expanded`
        // would re-expand an already-expanded node and never collapse.)
        chevronBtn.addEventListener('click', () => setNodeExpanded(node, node.refs.childrenEl.hidden));
      } else {
        const spacer = document.createElement('span');
        spacer.className = 'folder-picker-chevron';
        spacer.setAttribute('aria-hidden', 'true');
        row.appendChild(spacer);
      }
      if (chevronBtn) row.appendChild(chevronBtn);
      const label = document.createElement('label');
      label.className = 'folder-picker-check';
      const input = document.createElement('input');
      input.type = 'checkbox';
      const pathSpan = document.createElement('span');
      pathSpan.className = 'folder-picker-path';
      pathSpan.textContent = node.segment;
      pathSpan.title = node.path;
      label.append(input, pathSpan);
      const badge = document.createElement('span');
      badge.className = 'folder-picker-badge';
      row.append(label, badge);
      container.appendChild(row);

      let childrenEl = null;
      if (node.children.length) {
        childrenEl = document.createElement('div');
        childrenEl.className = 'folder-picker-children';
        container.appendChild(childrenEl);
        for (const child of node.children) buildTree(child, childrenEl);
      }
      node.refs = { el: row, input, badge, childrenEl, chevron: chevronBtn };
      input.addEventListener('change', () => {
        whitelistEdited = true;
        if (input.checked) {
          enabledMap.set(node.key, node.path);
          pruneDescendants(node.key);
        } else {
          enabledMap.delete(node.key);
        }
        syncFolderTree();
      });
    };

    if (!folderItems.length) {
      const empty = document.createElement('div');
      empty.className = 'folder-picker-empty';
      empty.textContent = 'No subfolders with matching launchers found under this root.';
      folderList.appendChild(empty);
      showAllBtn.disabled = true;
      hideAllBtn.disabled = true;
      expandAllBtn.disabled = true;
      collapseAllBtn.disabled = true;
    } else {
      for (const root of treeRoots) buildTree(root, folderList);
      showAllBtn.addEventListener('click', () => {
        whitelistEdited = true;
        seedTopLevelAll();
        syncFolderTree();
      });
      hideAllBtn.addEventListener('click', () => {
        whitelistEdited = true;
        enabledMap.clear();
        syncFolderTree();
      });
      expandAllBtn.addEventListener('click', () => setAllExpanded(true));
      collapseAllBtn.addEventListener('click', () => setAllExpanded(false));
      syncFolderTree();
    }

    const folderHint = document.createElement('div');
    folderHint.className = 'field-hint';
    folderHint.textContent = isUnrestricted
      ? 'Currently unrestricted (all folders shown). Change selection and save to enforce a whitelist; new folders will stay hidden unless checked. Root scripts stay visible.'
      : 'Whitelist active: only checked folders (and their subfolders) appear in the main list. New folders stay hidden until checked here. Root scripts stay visible.';
    folderSection.append(folderHead, folderList, folderHint);

    body.append(rootField.wrap, inline, portField.wrap, folderSection);

    const info = document.createElement('div');
    info.className = 'settings-info';
    addInfoRow(info, 'Address', s.urls && s.urls.length ? s.urls.join('   ·   ') : `http://localhost:${s.activePort || s.port}`);
    addInfoRow(info, 'Access', s.authEnabled ? 'Access token required' : 'Open — access token disabled');
    addInfoRow(
      info,
      'Pattern',
      `Filenames containing “${s.nameContains || 'run'}” and ending in ${s.extension || '.bat'}`
    );
    body.appendChild(info);

    openModal({
      tone: 'default',
      icon: 'settings',
      title: 'Settings',
      message: 'Scanner, visible folders, port and launch safety options.',
      body,
      confirmLabel: 'Save settings',
      cancelLabel: 'Cancel',
      confirmClass: 'btn-primary',
      initialFocus: 'input',
      onConfirm: async () => {
        const payload = {
          root: rootField.input.value.trim(),
          scanDepth: readIntField(depthField.input, 'Folder depth', 0, 10),
          vramWarnPercent: readIntField(vramField.input, 'VRAM warning', 0, 100),
          port: readIntField(portField.input, 'Web port', 1, 65535),
          enabledFolders: isUnrestricted && !whitelistEdited ? null : topmostEnabledPaths(),
        };
        if (!payload.root) {
          rootField.input.classList.add('invalid');
          throw new Error('Root folder is required.');
        }
        const result = await api('PUT', '/api/settings', { body: payload, timeout: 20000 });
        closeModal({ force: true });
        if (result.restartRequired) toast(result.message, 'warning', { timeout: 9000 });
        else toast(result.message || 'Settings saved.', 'success');
        await refreshState();
      },
    });
  }

  // -------------------------------------------------------------------------
  // VRAM warning modal + stop-all confirmation

  function openVramWarningModal(script, err) {
    const payload = (err && err.data) || {};
    const vram = payload.vram || {};
    const threshold = Number(vram.thresholdPct) || 0;
    const target = script.name || script.filename || 'this launcher';

    const body = document.createElement('div');
    const list = document.createElement('div');
    list.className = 'vram-list';
    for (const gpu of vram.gpus || []) {
      const pct = isNum(gpu.memUsedPct) ? gpu.memUsedPct : null;
      const hot = pct !== null && pct >= threshold;
      const row = document.createElement('div');
      row.className = `vram-row${hot ? ' hot' : ''}`;
      const top = document.createElement('div');
      top.className = 'vram-top';
      const name = document.createElement('span');
      name.className = 'vram-name';
      name.textContent = `GPU ${gpu.index} · ${gpu.name || 'NVIDIA GPU'}`;
      name.title = name.textContent;
      const pctEl = document.createElement('span');
      pctEl.className = 'vram-pct';
      pctEl.textContent = formatPct(pct, 1);
      top.append(name, pctEl);
      const bar = document.createElement('progress');
      bar.className = `meter meter-vram${hot ? ' hot' : ''}`;
      bar.max = 100;
      bar.value = pct === null ? 0 : clamp(pct, 0, 100);
      const used = document.createElement('div');
      used.className = 'vram-used';
      used.textContent =
        isNum(gpu.memUsedMb) && isNum(gpu.memTotalMb)
          ? `${formatMb(gpu.memUsedMb)} of ${formatMb(gpu.memTotalMb)} used · warning threshold ${threshold}%`
          : `Warning threshold ${threshold}%`;
      row.append(top, bar, used);
      list.appendChild(row);
    }
    body.appendChild(list);

    const note = document.createElement('p');
    note.className = 'modal-note';
    note.textContent = `Launching ${target} while VRAM is this full can make the new model fail to load, or push an already-running model into slower shared system memory.`;
    body.appendChild(note);
    if (vram.note) {
      const gpuNote = document.createElement('p');
      gpuNote.className = 'modal-note';
      gpuNote.textContent = `GPU telemetry note: ${vram.note}`;
      body.appendChild(gpuNote);
    }

    openModal({
      tone: 'warning',
      icon: 'warning',
      title: 'GPU memory is heavily used',
      message: err.message || 'One or more GPUs are at or above the VRAM warning threshold.',
      body,
      confirmLabel: 'Launch anyway',
      cancelLabel: 'Cancel',
      confirmClass: 'btn-warning',
      initialFocus: 'cancel',
      onConfirm: async () => {
        const res = await api('POST', `/api/scripts/${script.id}/start`, {
          body: { confirm_vram: true },
          timeout: ACTION_TIMEOUT_MS,
        });
        closeModal({ force: true });
        toast(`Started ${(res.run && res.run.name) || target}.`, 'success');
        refreshState();
      },
    });
  }

  function openStopAllModal() {
    const count = activeRuns().length;
    if (!count) return;
    openModal({
      tone: 'danger',
      icon: 'warning',
      title: 'Stop all running models?',
      message: `This immediately terminates ${plural(count, 'running launcher', 'running launchers')} and every child process it started. Unsaved progress in those processes will be lost.`,
      confirmLabel: count === 1 ? 'Stop launcher' : `Stop all ${count}`,
      cancelLabel: 'Cancel',
      confirmClass: 'btn-danger',
      initialFocus: 'cancel',
      onConfirm: async () => {
        setBusy('stop-all', true);
        try {
          const res = await api('POST', '/api/stop-all', { timeout: ACTION_TIMEOUT_MS });
          closeModal({ force: true });
          const stopped = Number(res.stopped) || 0;
          toast(`Stopped ${plural(stopped, 'launcher', 'launchers')}.`, 'success');
        } finally {
          setBusy('stop-all', false);
        }
        refreshState();
      },
    });
  }

  // -------------------------------------------------------------------------
  // Launch / stop actions

  function setBusy(key, on) {
    if (on) busy.add(key);
    else busy.delete(key);
    if (state && currentView === 'app') render();
  }

  function findScriptInCatalog(sid) {
    const folders = (state && state.catalog && state.catalog.folders) || [];
    for (const folder of folders) {
      if (!folder || !Array.isArray(folder.scripts)) continue;
      for (const script of folder.scripts) {
        if (script.id === sid) return script;
      }
    }
    return null;
  }

  function scriptLabel(sid) {
    const script = findScriptInCatalog(sid);
    if (script) return script.name || script.filename || 'Launcher';
    const run = state && state.runs && state.runs[sid];
    if (run) return run.name || run.filename || 'Launcher';
    if (drawer.open && drawer.sid === sid && drawer.run) return drawer.run.name || 'Launcher';
    return 'Launcher';
  }

  async function startScript(sid, script) {
    if (anyBusy(sid) || !script) return;
    const label = script.name || script.filename || 'Launcher';
    setBusy(`start:${sid}`, true);
    try {
      await api('POST', `/api/scripts/${sid}/start`, { timeout: ACTION_TIMEOUT_MS });
      toast(`Started ${label}.`, 'success');
    } catch (err) {
      if (err.status === 401) return;
      if (err.status === 409 && err.code === 'vram_warning') {
        setBusy(`start:${sid}`, false);
        openVramWarningModal(script, err);
        return;
      }
      toast(err.message || `Could not start ${label}.`, 'error');
    } finally {
      setBusy(`start:${sid}`, false);
    }
    refreshState();
  }

  async function stopScript(sid) {
    if (anyBusy(sid)) return;
    const label = scriptLabel(sid);
    setBusy(`stop:${sid}`, true);
    try {
      await api('POST', `/api/scripts/${sid}/stop`, { timeout: ACTION_TIMEOUT_MS });
      toast(`Stopped ${label}.`, 'success');
    } catch (err) {
      if (err.status === 401) return;
      toast(err.message || `Could not stop ${label}.`, 'error');
    } finally {
      setBusy(`stop:${sid}`, false);
    }
    refreshState();
  }

  async function restartScript(sid) {
    if (anyBusy(sid)) return;
    const label = scriptLabel(sid);
    setBusy(`restart:${sid}`, true);
    try {
      await api('POST', `/api/scripts/${sid}/restart`, { timeout: ACTION_TIMEOUT_MS });
      toast(`Restarted ${label}.`, 'success');
    } catch (err) {
      if (err.status === 401) return;
      toast(err.message || `Could not restart ${label}.`, 'error');
    } finally {
      setBusy(`restart:${sid}`, false);
    }
    refreshState();
  }

  async function rescanCatalog() {
    if (busy.has('rescan')) return;
    setBusy('rescan', true);
    try {
      await api('POST', '/api/rescan', { timeout: 30000 });
      if (statePromise) await statePromise.catch(() => {});
      await refreshState();
      if (currentView !== 'app') return;
      if (consecutiveFailures === 0) {
        toast(`Catalog refreshed — ${plural(catalogState.total, 'launcher', 'launchers')} found.`, 'success');
      } else {
        toast('Rescan finished, but the dashboard could not refresh.', 'warning');
      }
    } catch (err) {
      if (err.status !== 401) toast(err.message || 'Rescan failed.', 'error');
    } finally {
      setBusy('rescan', false);
    }
  }

  function dispatchScriptAction(action, sid) {
    if (action === 'start') {
      const script = findScriptInCatalog(sid);
      if (!script) {
        toast('This launcher is no longer in the catalog. Rescan folders to refresh the list.', 'error');
        return;
      }
      startScript(sid, script);
    } else if (action === 'stop') {
      stopScript(sid);
    } else if (action === 'restart') {
      restartScript(sid);
    } else if (action === 'console') {
      openConsole(sid);
    } else if (action === 'peek') {
      openScriptPeekModal(sid);
    }
  }

  // -------------------------------------------------------------------------
  // Script peek modal (read-only batch viewer, strict CSP)

  const BAT_TOKEN_RE = /("(?:[^"]|"")*"|%~?[a-zA-Z0-9_.*:=-]+%|%\*|--[a-zA-Z0-9-]+|\^$)/g;
  const BAT_KEYWORD_RE = /^(\s*)(@?(?:echo|setlocal|endlocal|cd|chdir|set|call|start|if|else|for|in|do|goto|exit|pause|pushd|popd|title|cls|path|where|python|py|cmd))\b/i;

  function appendHighlightedBatText(target, text) {
    BAT_TOKEN_RE.lastIndex = 0;
    let lastIndex = 0;
    let match;
    while ((match = BAT_TOKEN_RE.exec(text)) !== null) {
      if (match.index > lastIndex) {
        target.appendChild(document.createTextNode(text.slice(lastIndex, match.index)));
      }
      const tok = match[0];
      const span = document.createElement('span');
      if (tok.startsWith('"')) span.className = 'bat-string';
      else if (tok.startsWith('--')) span.className = 'bat-flag';
      else if (tok.startsWith('%')) span.className = 'bat-var';
      else span.className = 'bat-punct';
      span.textContent = tok;
      target.appendChild(span);
      lastIndex = BAT_TOKEN_RE.lastIndex;
    }
    if (lastIndex < text.length) {
      target.appendChild(document.createTextNode(text.slice(lastIndex)));
    }
  }

  function buildBatCodeRow(line, lineNumber) {
    const row = document.createElement('div');
    row.className = 'script-code-row';
    const num = document.createElement('span');
    num.className = 'script-line-num';
    num.textContent = String(lineNumber);
    const code = document.createElement('span');
    code.className = 'script-line-text';

    if (/^\s*(?:::|@?rem(?:\s|$))/i.test(line)) {
      const span = document.createElement('span');
      span.className = 'bat-comment';
      span.textContent = line;
      code.appendChild(span);
    } else {
      const kwMatch = BAT_KEYWORD_RE.exec(line);
      if (kwMatch) {
        if (kwMatch[1]) code.appendChild(document.createTextNode(kwMatch[1]));
        const kw = document.createElement('span');
        kw.className = 'bat-keyword';
        kw.textContent = kwMatch[2];
        code.appendChild(kw);
        appendHighlightedBatText(code, line.slice(kwMatch[0].length));
      } else {
        appendHighlightedBatText(code, line);
      }
    }
    row.append(num, code);
    return row;
  }

  function formatModifiedTime(tsSec) {
    if (!isNum(tsSec) || tsSec <= 0) return '';
    try {
      return new Date(tsSec * 1000).toLocaleString();
    } catch (_) {
      return '';
    }
  }

  async function copyPlainText(text, successMessage) {
    let ok = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch (_) {
      ok = false;
    }
    if (!ok) {
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', '');
        ta.className = 'offscreen-copy';
        document.body.appendChild(ta);
        ta.select();
        ok = document.execCommand('copy');
        ta.remove();
      } catch (_) {
        ok = false;
      }
    }
    if (ok) toast(successMessage, 'success', { timeout: 2500 });
    else toast('Could not copy automatically. Select the text and copy it instead.', 'error');
  }

  async function openScriptPeekModal(sid) {
    if (!sid) return;
    const catScript = findScriptInCatalog(sid);
    const title = (catScript && (catScript.name || catScript.filename)) || scriptLabel(sid);
    const relFallback = (catScript && catScript.relPath) || '';

    const body = document.createElement('div');
    body.className = 'script-peek-wrap';

    const toolbar = document.createElement('div');
    toolbar.className = 'script-preview-toolbar';
    const meta = document.createElement('span');
    meta.className = 'script-preview-meta mono';
    meta.textContent = relFallback || 'Loading…';
    const spacer = document.createElement('span');
    spacer.className = 'spacer';
    const wrapLabel = document.createElement('label');
    wrapLabel.className = 'check';
    const wrapChk = document.createElement('input');
    wrapChk.type = 'checkbox';
    wrapLabel.append(wrapChk, document.createTextNode('Wrap lines'));
    const copyBtn = document.createElement('button');
    copyBtn.type = 'button';
    copyBtn.className = 'btn btn-small btn-ghost';
    copyBtn.textContent = 'Copy';
    copyBtn.disabled = true;
    toolbar.append(meta, spacer, wrapLabel, copyBtn);

    const truncNote = document.createElement('div');
    truncNote.className = 'script-preview-note';
    truncNote.hidden = true;

    const viewer = document.createElement('div');
    viewer.className = 'script-preview';
    viewer.tabIndex = 0;
    const status = document.createElement('div');
    status.className = 'script-preview-status';
    status.textContent = 'Loading script…';
    viewer.appendChild(status);

    wrapChk.addEventListener('change', () => {
      viewer.classList.toggle('wrap', wrapChk.checked);
    });

    let loadedText = '';
    copyBtn.addEventListener('click', () => {
      if (!loadedText) return;
      const linesCount = loadedText.split('\n').length;
      copyPlainText(loadedText, `Copied ${plural(linesCount, 'line', 'lines')}.`);
    });

    body.append(toolbar, truncNote, viewer);

    openModal({
      tone: 'default',
      icon: 'eye',
      title,
      message: relFallback ? `Read-only preview of ${relFallback}` : 'Read-only script preview.',
      body,
      wide: true,
      hideCancel: true,
      confirmLabel: 'Close',
      confirmClass: 'btn-ghost',
      initialFocus: 'confirm',
      onConfirm: async () => {
        closeModal({ force: true });
      },
    });
    const seq = modal.seq;

    try {
      const data = await api('GET', `/api/scripts/${encodeURIComponent(sid)}/source`, { timeout: STATE_TIMEOUT_MS });
      if (modal.seq !== seq || !modal.open) return;
      loadedText = String(data.content || '');
      const parts = [];
      if (isNum(data.lineCount)) parts.push(plural(data.lineCount, 'line', 'lines'));
      if (isNum(data.sizeBytes)) {
        parts.push(data.sizeBytes < 1024 ? `${data.sizeBytes} B` : formatBytes(data.sizeBytes));
      }
      const mod = formatModifiedTime(data.modifiedAt);
      if (mod) parts.push(mod);
      meta.textContent = parts.join(' · ') || data.path || relFallback;
      meta.title = data.path || relFallback;
      if (data.path) dom.modalMessage.textContent = data.path;

      if (data.truncated) {
        truncNote.textContent = 'Preview truncated to the first 256 KB.';
        truncNote.hidden = false;
      }

      viewer.textContent = '';
      if (!loadedText) {
        const empty = document.createElement('div');
        empty.className = 'script-preview-status';
        empty.textContent = 'This script file is empty.';
        viewer.appendChild(empty);
      } else {
        const frag = document.createDocumentFragment();
        const lines = loadedText.split('\n');
        for (let i = 0; i < lines.length; i++) {
          frag.appendChild(buildBatCodeRow(lines[i], i + 1));
        }
        viewer.appendChild(frag);
        copyBtn.disabled = false;
      }
    } catch (err) {
      if (modal.seq !== seq || !modal.open) return;
      if (err && err.status === 401) return;
      viewer.textContent = '';
      const msg = document.createElement('div');
      msg.className = 'script-preview-status error';
      msg.textContent = (err && err.message) || 'Could not load script contents.';
      viewer.appendChild(msg);
      showModalError((err && err.message) || 'Could not load script contents.');
    }
  }

  function onCatalogClick(event) {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const emptyBtn = target.closest('[data-empty-action]');
    if (emptyBtn) {
      const action = emptyBtn.dataset.emptyAction;
      if (action === 'settings') openSettingsModal();
      else if (action === 'rescan') rescanCatalog();
      else if (action === 'clear-search') {
        dom.searchInput.value = '';
        renderCatalog();
        dom.searchInput.focus();
      }
      return;
    }
    const btn = target.closest('[data-action]');
    if (!btn) return;
    if (btn.dataset.action === 'open') return; // native anchor navigation
    if (btn.tagName === 'BUTTON') event.preventDefault();
    const row = btn.closest('.script-row');
    if (!row) return;
    dispatchScriptAction(btn.dataset.action, row.dataset.sid);
  }

  function onRunningClick(event) {
    const target = event.target instanceof Element ? event.target : null;
    if (!target || target.closest('a.port-chip')) return; // let links open
    const btn = target.closest('[data-action]');
    if (!btn) return;
    event.preventDefault();
    const card = btn.closest('.run-card');
    if (!card) return;
    dispatchScriptAction(btn.dataset.action, card.dataset.sid);
  }

  // -------------------------------------------------------------------------
  // Console ANSI + semantic line color rendering (strict CSP: classes only)

  const ANSI_SGR_RE = /\x1b\[([0-9;]*)m/g;
  const ANSI_ANY_RE = /\x1b\[[0-9;]*m/g;

  const ANSI16_PALETTE = [
    [30, 15, 23, 42],
    [31, 248, 113, 113],
    [32, 74, 222, 128],
    [33, 251, 191, 36],
    [34, 96, 165, 250],
    [35, 192, 132, 252],
    [36, 45, 212, 191],
    [37, 203, 213, 225],
    [90, 100, 116, 139],
    [91, 252, 165, 165],
    [92, 134, 239, 172],
    [93, 253, 224, 71],
    [94, 147, 197, 253],
    [95, 216, 180, 254],
    [96, 103, 232, 249],
    [97, 248, 250, 252],
  ];

  function xterm256ToRgb(index) {
    const n = clamp(Math.floor(Number(index) || 0), 0, 255);
    if (n < 16) {
      const entry = ANSI16_PALETTE[n];
      return [entry[1], entry[2], entry[3]];
    }
    if (n >= 232) {
      const gray = 8 + (n - 232) * 10;
      return [gray, gray, gray];
    }
    const c = n - 16;
    const levels = [0, 95, 135, 175, 215, 255];
    return [levels[Math.floor(c / 36) % 6], levels[Math.floor(c / 6) % 6], levels[c % 6]];
  }

  function nearestAnsi16Code(r, g, b, isBg) {
    let bestCode = isBg ? 40 : 37;
    let bestDist = Infinity;
    for (const [fgCode, pr, pg, pb] of ANSI16_PALETTE) {
      const dr = r - pr;
      const dg = g - pg;
      const db = b - pb;
      const dist = dr * dr + dg * dg + db * db;
      if (dist < bestDist) {
        bestDist = dist;
        bestCode = isBg ? fgCode + 10 : fgCode;
      }
    }
    return bestCode;
  }

  function defaultAnsiState() {
    return { fg: null, bg: null, bold: false, dim: false, italic: false, underline: false, inverse: false };
  }

  function isDefaultAnsiState(st) {
    return !st || (st.fg === null && st.bg === null && !st.bold && !st.dim && !st.italic && !st.underline && !st.inverse);
  }

  function applySgrParams(st, rawParams) {
    const parts = rawParams === '' ? [0] : rawParams.split(';').map((p) => (p === '' ? 0 : parseInt(p, 10)));
    for (let i = 0; i < parts.length; i++) {
      const code = parts[i];
      if (!Number.isFinite(code) || code === 0) {
        st.fg = null;
        st.bg = null;
        st.bold = false;
        st.dim = false;
        st.italic = false;
        st.underline = false;
        st.inverse = false;
      } else if (code === 1) st.bold = true;
      else if (code === 2) st.dim = true;
      else if (code === 3) st.italic = true;
      else if (code === 4) st.underline = true;
      else if (code === 7) st.inverse = true;
      else if (code === 22) {
        st.bold = false;
        st.dim = false;
      } else if (code === 23) st.italic = false;
      else if (code === 24) st.underline = false;
      else if (code === 27) st.inverse = false;
      else if ((code >= 30 && code <= 37) || (code >= 90 && code <= 97)) st.fg = code;
      else if (code === 39) st.fg = null;
      else if ((code >= 40 && code <= 47) || (code >= 100 && code <= 107)) st.bg = code;
      else if (code === 49) st.bg = null;
      else if ((code === 38 || code === 48) && i + 1 < parts.length) {
        const isBg = code === 48;
        const mode = parts[i + 1];
        if (mode === 5 && i + 2 < parts.length) {
          const [r, g, b] = xterm256ToRgb(parts[i + 2]);
          if (isBg) st.bg = nearestAnsi16Code(r, g, b, true);
          else st.fg = nearestAnsi16Code(r, g, b, false);
          i += 2;
        } else if (mode === 2 && i + 4 < parts.length) {
          const r = clamp(Number(parts[i + 2]) || 0, 0, 255);
          const g = clamp(Number(parts[i + 3]) || 0, 0, 255);
          const b = clamp(Number(parts[i + 4]) || 0, 0, 255);
          if (isBg) st.bg = nearestAnsi16Code(r, g, b, true);
          else st.fg = nearestAnsi16Code(r, g, b, false);
          i += 4;
        }
      }
    }
  }

  function ansiClasses(st) {
    const cls = [];
    let fg = st.fg;
    let bg = st.bg;
    if (st.inverse) {
      if (fg === null && bg === null) cls.push('ansi-inverse');
      else {
        const nextFg = bg !== null ? bg - 10 : 30;
        const nextBg = fg !== null ? fg + 10 : 47;
        fg = nextFg;
        bg = nextBg;
      }
    }
    if (fg !== null) cls.push(`ansi-fg-${fg}`);
    if (bg !== null) cls.push(`ansi-bg-${bg}`);
    if (st.bold) cls.push('ansi-bold');
    if (st.dim) cls.push('ansi-dim');
    if (st.italic) cls.push('ansi-italic');
    if (st.underline) cls.push('ansi-underline');
    return cls;
  }

  function stripAnsi(text) {
    return String(text || '').replace(ANSI_ANY_RE, '');
  }

  function classifyPlainLogLine(text) {
    if (!text) return '';
    if (/^#\s*Model Dock console\b/i.test(text) || /^[A-Za-z]:\\[^>]*>/.test(text)) return 'log-dim';
    if (/\b(error|failed|fatal|oom|out of memory|exception|traceback|panic|refused)\b/i.test(text) || /^\[server\]\s+error\b/i.test(text)) {
      return 'log-error';
    }
    if (/\b(warning|warn)\b/i.test(text)) return 'log-warn';
    if (/^\[server\]\s+(ready|loaded)\b/i.test(text) || /^\[server\]\s+s\d+\s+done\b/i.test(text) || /\bweights\s+ready\b/i.test(text)) {
      return 'log-ready';
    }
    if (/^\[server\]\s+live\s*\|/i.test(text) || /loading(?:\s+model)?\s+weights\b/i.test(text)) return 'log-accent';
    if (/^\[server\]\s+(network|legend|slots|weights|placed|planning|engine log)\b/i.test(text) || /\bINFO\b/.test(text)) {
      return 'log-info';
    }
    return '';
  }

  function buildLogLineElement(rawLine, ansiState) {
    const div = document.createElement('div');
    div.className = 'log-line';
    const hasAnsi = rawLine.indexOf('\x1b[') !== -1;

    if (!hasAnsi && isDefaultAnsiState(ansiState)) {
      const semantic = classifyPlainLogLine(rawLine);
      if (semantic) div.classList.add(semantic);
      div.textContent = rawLine;
      return div;
    }

    ANSI_SGR_RE.lastIndex = 0;
    let lastIndex = 0;
    let match;
    while ((match = ANSI_SGR_RE.exec(rawLine)) !== null) {
      if (match.index > lastIndex) {
        const chunk = rawLine.slice(lastIndex, match.index);
        const classes = ansiClasses(ansiState);
        if (classes.length) {
          const span = document.createElement('span');
          span.className = classes.join(' ');
          span.textContent = chunk;
          div.appendChild(span);
        } else {
          div.appendChild(document.createTextNode(chunk));
        }
      }
      applySgrParams(ansiState, match[1]);
      lastIndex = ANSI_SGR_RE.lastIndex;
    }
    if (lastIndex < rawLine.length) {
      const chunk = rawLine.slice(lastIndex);
      const classes = ansiClasses(ansiState);
      if (classes.length) {
        const span = document.createElement('span');
        span.className = classes.join(' ');
        span.textContent = chunk;
        div.appendChild(span);
      } else {
        div.appendChild(document.createTextNode(chunk));
      }
    }
    return div;
  }

  // -------------------------------------------------------------------------
  // Console drawer

  const drawer = {
    open: false,
    expanded: storageGet(CONSOLE_EXPANDED_KEY) === '1',
    sid: null,
    runId: null,
    run: null,
    after: 0,
    lines: [],
    ansiState: defaultAnsiState(),
    pollTimer: null,
    seq: 0,
    inFlight: false,
    gone: false,
    error: '',
    lastFocus: null,
    refs: null,
  };

  function applyDrawerExpanded() {
    const on = !!drawer.expanded;
    dom.consoleDrawer.classList.toggle('expanded', on);
    if (!dom.consoleExpandBtn) return;
    dom.consoleExpandBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
    const label = on ? 'Collapse console' : 'Expand console';
    dom.consoleExpandBtn.setAttribute('aria-label', label);
    dom.consoleExpandBtn.title = label;
    dom.consoleExpandBtn.textContent = '';
    dom.consoleExpandBtn.appendChild(iconEl(on ? 'collapse' : 'expand', 17));
  }

  function toggleDrawerExpanded() {
    drawer.expanded = !drawer.expanded;
    storageSet(CONSOLE_EXPANDED_KEY, drawer.expanded ? '1' : '0');
    applyDrawerExpanded();
  }

  function setupDrawerChrome() {
    dom.consoleMeta.textContent = '';
    const pill = document.createElement('span');
    pill.className = 'status-pill';
    pill.hidden = true;
    const file = document.createElement('span');
    file.className = 'meta-item meta-file';
    const time = document.createElement('span');
    time.className = 'meta-item meta-time';
    dom.consoleMeta.append(pill, file, time);

    dom.consoleActions.textContent = '';
    const makeBtn = (action, cls, iconName, label) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `btn btn-small ${cls}`;
      btn.dataset.drawerAction = action;
      btn.appendChild(iconEl(iconName, 13));
      const span = document.createElement('span');
      span.textContent = label;
      btn.appendChild(span);
      return btn;
    };
    const btnRestart = makeBtn('restart', 'btn-ghost', 'restart', 'Restart');
    const btnStop = makeBtn('stop', 'btn-danger-ghost', 'stop', 'Stop');
    const btnClose = makeBtn('close', 'btn-ghost', 'close', 'Close');
    dom.consoleActions.append(btnRestart, btnStop, btnClose);
    drawer.refs = { pill, file, time, btnRestart, btnStop, btnClose };
  }

  function isNearBottom() {
    const vp = dom.consoleViewport;
    return vp.scrollHeight - vp.scrollTop - vp.clientHeight < 30;
  }

  function scrollConsoleToBottom() {
    dom.consoleViewport.scrollTop = dom.consoleViewport.scrollHeight;
    dom.jumpLatestBtn.hidden = true;
  }

  function resetConsoleLines(emptyText) {
    dom.consoleLines.textContent = '';
    drawer.lines = [];
    drawer.ansiState = defaultAnsiState();
    dom.consoleEmpty.hidden = false;
    dom.consoleEmpty.textContent = emptyText || 'No output yet.';
    dom.jumpLatestBtn.hidden = true;
    dom.consoleCopyBtn.disabled = true;
    dom.consoleViewport.scrollTop = 0;
  }

  function applyLogChunk(log) {
    const lines = Array.isArray(log.lines) ? log.lines.map((line) => String(line)) : [];
    if (log.reset) {
      // The server dropped lines this client never read: show the current buffer only.
      dom.consoleLines.textContent = '';
      drawer.lines = [];
      drawer.ansiState = defaultAnsiState();
    }
    if (lines.length) {
      const frag = document.createDocumentFragment();
      for (const raw of lines) {
        drawer.lines.push(stripAnsi(raw));
        frag.appendChild(buildLogLineElement(raw, drawer.ansiState));
      }
      dom.consoleLines.appendChild(frag);
    }
    while (drawer.lines.length > MAX_DOM_LOG_LINES) {
      drawer.lines.shift();
      if (dom.consoleLines.firstElementChild) dom.consoleLines.firstElementChild.remove();
    }
    if (isNum(log.lastSeq)) {
      const floor = log.reset ? 0 : drawer.after;
      drawer.after = Math.max(floor, log.lastSeq);
    }
    const empty = drawer.lines.length === 0;
    dom.consoleEmpty.hidden = !empty;
    if (empty) dom.consoleEmpty.textContent = 'No output yet.';
    dom.consoleCopyBtn.disabled = empty;
    if (!empty) {
      if (dom.autoScrollChk.checked) scrollConsoleToBottom();
      else if (!isNearBottom()) dom.jumpLatestBtn.hidden = false;
    }
  }

  function renderDrawerState() {
    if (!drawer.open || !drawer.refs) return;
    const sid = drawer.sid;
    const run = state && state.runs ? state.runs[sid] || null : null;
    const refs = drawer.refs;

    const title = (run && (run.name || run.filename)) || scriptLabel(sid);
    dom.consoleTitle.textContent = title;
    dom.consoleTitle.title = title;

    const st = statusInfo(run);
    if (st) {
      refs.pill.hidden = false;
      refs.pill.className = `status-pill ${st.cls}`;
      refs.pill.textContent = st.label;
    } else if (drawer.gone) {
      refs.pill.hidden = false;
      refs.pill.className = 'status-pill pill-stopped';
      refs.pill.textContent = 'No output';
    } else {
      refs.pill.hidden = true;
    }

    refs.file.textContent = run ? run.relPath || run.filename || '' : '';
    refs.file.title = refs.file.textContent;
    refs.file.hidden = !refs.file.textContent;

    let timeText = '';
    if (run) {
      if (isActiveRun(run)) {
        let up = formatUptime(serverNowMs() - (run.startedAt || 0) * 1000);
        if (run.stopping || run.readiness === 'stopping') up = 'stopping';
        timeText = `started ${formatClock(run.startedAt)} · up ${up}`;
      } else {
        const exit = isNum(run.exitCode) ? ` · exit ${run.exitCode}` : '';
        timeText = `ended ${formatClock(run.endedAt || run.startedAt)}${exit}`;
      }
    }
    if (drawer.error) timeText = drawer.gone ? drawer.error : `${drawer.error}${timeText ? ` · ${timeText}` : ''}`;
    refs.time.textContent = timeText;
    refs.time.hidden = !timeText;
    refs.time.classList.toggle('meta-error', !!drawer.error);

    const active = isActiveRun(run);
    const stopping = active && !!(run.stopping || run.readiness === 'stopping');
    const any = sid ? anyBusy(sid) : false;
    refs.btnRestart.hidden = !active;
    refs.btnStop.hidden = !active;
    refs.btnRestart.disabled = !active || stopping || any;
    refs.btnRestart.classList.toggle('is-busy', !!sid && busy.has(`restart:${sid}`));
    refs.btnStop.disabled = !active || stopping || any;
    refs.btnStop.classList.toggle('is-busy', !!sid && busy.has(`stop:${sid}`));
    refs.btnClose.disabled = false;

    dom.consoleDownloadBtn.disabled = !run;
    dom.consoleDownloadBtn.title = run ? 'Download the full log file' : 'No log file available';
  }

  function scheduleLogPoll(delay) {
    if (!drawer.open || drawer.gone) return;
    if (drawer.pollTimer) clearTimeout(drawer.pollTimer);
    drawer.pollTimer = setTimeout(pollLog, delay);
  }

  async function pollLog() {
    drawer.pollTimer = null;
    if (!drawer.open || drawer.inFlight || drawer.gone) return;
    const gen = drawer.seq;
    const sid = drawer.sid;
    const after = drawer.after;
    drawer.inFlight = true;
    let nextDelay = LOG_POLL_MS;
    try {
      const data = await api('GET', `/api/scripts/${encodeURIComponent(sid)}/logs?after=${encodeURIComponent(after)}`, {
        timeout: STATE_TIMEOUT_MS,
      });
      if (gen !== drawer.seq || !drawer.open) return;
      const run = data.run || null;
      const log = data.log || {};
      const newRunId = run ? run.id : null;
      if (drawer.runId !== null && newRunId !== null && newRunId !== drawer.runId) {
        // The script was restarted while the console was open: replay the new run.
        drawer.runId = newRunId;
        drawer.run = run;
        drawer.after = 0;
        drawer.error = '';
        resetConsoleLines('Loading console output…');
        renderDrawerState();
        nextDelay = 0;
        refreshState();
      } else {
        if (newRunId !== null) drawer.runId = newRunId;
        if (run) drawer.run = run;
        drawer.error = '';
        applyLogChunk(log);
        renderDrawerState();
        nextDelay = run && run.active ? LOG_POLL_MS : 1000;
      }
    } catch (err) {
      if (gen !== drawer.seq) return;
      if (err && err.status === 401) return;
      if (err && err.status === 404) {
        drawer.gone = true;
        drawer.run = null;
        drawer.runId = null;
        drawer.error = err.message || 'No console output is available for this launcher yet.';
        resetConsoleLines(drawer.error);
        renderDrawerState();
        nextDelay = -1;
      } else {
        drawer.error = (err && err.message) || 'Console connection lost. Retrying…';
        renderDrawerState();
        nextDelay = 1500;
      }
    } finally {
      if (drawer.seq === gen) drawer.inFlight = false;
    }
    if (gen === drawer.seq && drawer.open && !drawer.gone && nextDelay >= 0) {
      scheduleLogPoll(nextDelay);
    }
  }

  function openConsole(sid) {
    if (!sid) return;
    if (drawer.open && drawer.sid === sid) {
      try {
        dom.consoleViewport.focus({ preventScroll: true });
      } catch (_) {
        /* ignore */
      }
      return;
    }
    if (drawer.open) closeDrawer({ silent: true, keepFocus: true });
    const run = state && state.runs ? state.runs[sid] || null : null;
    drawer.seq++;
    drawer.open = true;
    drawer.sid = sid;
    drawer.runId = run ? run.id : null;
    drawer.run = run;
    drawer.after = 0;
    drawer.lines = [];
    drawer.inFlight = false;
    drawer.gone = false;
    drawer.error = '';
    drawer.lastFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (drawer.pollTimer) {
      clearTimeout(drawer.pollTimer);
      drawer.pollTimer = null;
    }

    dom.autoScrollChk.checked = true;
    dom.consoleLines.classList.toggle('wrap', dom.wrapChk.checked);
    applyDrawerExpanded();
    setupDrawerChrome();
    resetConsoleLines('Loading console output…');
    dom.drawerBackdrop.hidden = false;
    dom.consoleDrawer.hidden = false;
    document.body.classList.add('drawer-open');
    renderDrawerState();
    setTimeout(() => {
      if (drawer.open) {
        try {
          dom.consoleCloseBtn.focus();
        } catch (_) {
          /* ignore */
        }
      }
    }, 20);
    scheduleLogPoll(0);
  }

  function closeDrawer(opts = {}) {
    if (!drawer.open) {
      dom.consoleDrawer.hidden = true;
      dom.drawerBackdrop.hidden = true;
      return;
    }
    drawer.seq++;
    drawer.open = false;
    if (drawer.pollTimer) {
      clearTimeout(drawer.pollTimer);
      drawer.pollTimer = null;
    }
    drawer.sid = null;
    drawer.runId = null;
    drawer.run = null;
    drawer.lines = [];
    drawer.inFlight = false;
    drawer.gone = false;
    drawer.error = '';
    drawer.refs = null;
    dom.consoleDrawer.hidden = true;
    dom.drawerBackdrop.hidden = true;
    dom.consoleLines.textContent = '';
    dom.consoleMeta.textContent = '';
    dom.consoleActions.textContent = '';
    dom.jumpLatestBtn.hidden = true;
    document.body.classList.remove('drawer-open');
    const previous = drawer.lastFocus;
    drawer.lastFocus = null;
    if (!opts.keepFocus && previous && document.contains(previous)) {
      try {
        previous.focus();
      } catch (_) {
        /* ignore */
      }
    }
  }

  function onConsoleActionsClick(event) {
    const target = event.target instanceof Element ? event.target.closest('[data-drawer-action]') : null;
    if (!target || !drawer.open) return;
    const action = target.dataset.drawerAction;
    const sid = drawer.sid;
    if (action === 'close') closeDrawer();
    else if (action === 'stop') stopScript(sid);
    else if (action === 'restart') restartScript(sid);
  }

  async function copyConsoleLines() {
    if (!drawer.open) return;
    if (!drawer.lines.length) {
      toast('There is no console output to copy yet.', 'info');
      return;
    }
    await copyPlainText(drawer.lines.join('\n'), `Copied ${plural(drawer.lines.length, 'line', 'lines')}.`);
  }

  function downloadConsoleLog() {
    if (!drawer.open || !drawer.sid) return;
    const sid = drawer.sid;
    const run = (state && state.runs && state.runs[sid]) || drawer.run;
    const base = run && (run.filename || run.name) ? String(run.filename || run.name).replace(/\.bat$/i, '') : 'model-dock';
    downloadLogFile(sid, `${base}.log`);
  }

  function onConsoleScroll() {
    if (!drawer.open) return;
    if (isNearBottom()) {
      dom.jumpLatestBtn.hidden = true;
      return;
    }
    if (dom.autoScrollChk.checked) dom.autoScrollChk.checked = false;
    dom.jumpLatestBtn.hidden = false;
  }

  // -------------------------------------------------------------------------
  // Event wiring + boot

  function wireEvents() {
    dom.loginForm.addEventListener('submit', onLoginSubmit);
    dom.tokenInput.addEventListener('input', () => {
      if (dom.loginError.hidden) return;
      showLoginError('');
    });
    dom.tokenInput.addEventListener('blur', () => {
      if (dom.tokenInput.value.trim()) dom.tokenInput.value = formatToken(dom.tokenInput.value);
    });

    dom.rescanBtn.addEventListener('click', rescanCatalog);
    dom.settingsBtn.addEventListener('click', openSettingsModal);
    dom.stopAllBtn.addEventListener('click', openStopAllModal);

    dom.searchInput.addEventListener('input', () => {
      if (state) renderCatalog();
    });

    dom.catalog.addEventListener('click', onCatalogClick);
    dom.runningGrid.addEventListener('click', onRunningClick);

    dom.modalRoot.addEventListener('keydown', onModalKeydown);
    dom.modalRoot.addEventListener('click', (event) => {
      const target = event.target instanceof Element ? event.target : null;
      if (!target) return;
      if (target.closest('[data-modal-cancel]')) {
        if (!modal.busy) closeModal();
      }
    });
    dom.modalCancelBtn.addEventListener('click', () => {
      if (!modal.busy) closeModal();
    });
    dom.modalConfirmBtn.addEventListener('click', confirmModal);

    dom.drawerBackdrop.addEventListener('click', () => closeDrawer());
    if (dom.consoleExpandBtn) dom.consoleExpandBtn.addEventListener('click', toggleDrawerExpanded);
    dom.consoleCloseBtn.addEventListener('click', () => closeDrawer());
    dom.consoleActions.addEventListener('click', onConsoleActionsClick);
    dom.consoleCopyBtn.addEventListener('click', copyConsoleLines);
    dom.consoleDownloadBtn.addEventListener('click', downloadConsoleLog);
    dom.consoleViewport.addEventListener('scroll', onConsoleScroll, { passive: true });
    dom.autoScrollChk.addEventListener('change', () => {
      if (dom.autoScrollChk.checked) {
        scrollConsoleToBottom();
        dom.jumpLatestBtn.hidden = true;
      }
    });
    dom.wrapChk.addEventListener('change', () => {
      dom.consoleLines.classList.toggle('wrap', dom.wrapChk.checked);
    });
    dom.jumpLatestBtn.addEventListener('click', () => {
      dom.autoScrollChk.checked = true;
      scrollConsoleToBottom();
    });

    window.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape') return;
      if (modal.open) {
        if (!modal.busy) {
          event.preventDefault();
          closeModal();
        }
      } else if (drawer.open) {
        event.preventDefault();
        closeDrawer();
      }
    });

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && pollingActive && currentView === 'app') {
        startPolling(0);
      }
    });
    window.addEventListener('online', () => {
      if (pollingActive && currentView === 'app') refreshState();
    });
  }

  async function boot() {
    switchView('boot');
    try {
      const data = await api('GET', '/api/state', { timeout: 10000, handle401: false });
      applyState(data);
      showApp();
    } catch (err) {
      if (err && err.status === 401) {
        showLogin(
          authToken
            ? 'The saved access token was rejected. Enter the current token printed in the Model Dock terminal.'
            : ''
        );
      } else {
        showLogin((err && err.message) || 'Cannot reach the Model Dock server.');
      }
    }
  }

  wireEvents();
  boot();

})();
