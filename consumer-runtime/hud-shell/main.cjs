'use strict';

const { app, BrowserWindow, globalShortcut, ipcMain, Menu, nativeImage, screen, Tray } = require('electron');
const path = require('node:path');
const fs = require('node:fs');
const http = require('node:http');
const { computeRightDockBounds, computeMultiPaneBounds } = require('./overlay_layout.cjs');

const argv = process.argv.slice(1);
const hasFlag = (name) => argv.includes(`--${name}`);
const getOpt = (name, args = argv) => {
  const hit = args.find((a) => typeof a === 'string' && a.startsWith(`--${name}=`));
  return hit ? hit.slice(name.length + 3) : null;
};

const BASE_HUD_URL = (getOpt('url') || process.env.HUD_URL || 'http://127.0.0.1:8780/hud/').split('?')[0];
const SMOKE_MODE = hasFlag('smoke');
const NO_TRAY = hasFlag('no-tray') || process.env.HUD_NO_TRAY === '1';

const dataRoot = path.join(app.getPath('temp'), 'riichi-hud-overlay');
fs.mkdirSync(dataRoot, { recursive: true });
app.setPath('userData', path.join(dataRoot, 'userdata'));

let singleInstanceOk = true;
if (!SMOKE_MODE) {
  singleInstanceOk = app.requestSingleInstanceLock();
  if (!singleInstanceOk) {
    app.exit(0);
  }
}

function layoutPanes(layout) {
  if (layout === 2) return ['risk', 'decision'];
  if (layout === 3) return ['table', 'risk', 'decision'];
  return ['all'];
}

function paneUrl(baseUrl, pane) {
  const clean = (baseUrl || BASE_HUD_URL).split('?')[0];
  return `${clean}?pane=${encodeURIComponent(pane)}`;
}

const state = {
  targetUrl: BASE_HUD_URL,
  windowLayout: 1,
  alwaysOnTop: true,
  opacity: 0.92,
  clickThrough: false,
  startupMode: 'clickable',
  minimized: false,
  hidden: false,
  nativePopupUntil: 0,
  boundsMemory: {},
};

/** @type {Map<string, {
 *   pane: string,
 *   win: BrowserWindow,
 *   hoverInteractive: boolean,
 *   domHover: boolean,
 *   hoverHeartbeatAt: number,
 *   dragging: boolean,
 *   dragOrigin: any,
 *   interactiveRects: Array<{x:number,y:number,w:number,h:number}>,
 *   expandedBounds: any,
 *   showingFallback: boolean,
 *   domReady: boolean,
 *   failed: boolean,
 *   retries: number,
 *   retryTimer: any,
 *   domCheckTimer: any,
 *   probing: boolean,
 * }>} */
const entries = new Map();

let tray = null;
let hoverWatchdog = null;
let dragTimer = null;
let activeDragPane = null;

function primaryWin() {
  const order = ['decision', 'all', 'risk', 'table'];
  for (const p of order) {
    const e = entries.get(p);
    if (e && e.win && !e.win.isDestroyed()) return e.win;
  }
  for (const e of entries.values()) {
    if (e.win && !e.win.isDestroyed()) return e.win;
  }
  return null;
}

function entryByWebContents(wc) {
  for (const e of entries.values()) {
    if (e.win && !e.win.isDestroyed() && e.win.webContents === wc) return e;
  }
  return null;
}

function clearLoadTimers(entry) {
  if (entry.retryTimer) {
    clearTimeout(entry.retryTimer);
    entry.retryTimer = null;
  }
  if (entry.domCheckTimer) {
    clearTimeout(entry.domCheckTimer);
    entry.domCheckTimer = null;
  }
}

function buildConnectingFallbackUrl(targetUrl, retryNum, reason) {
  const safeReason = String(reason || '等待 Consumer 服务 (:8780) 就绪').replace(/[<>&]/g, '');
  const html = `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8" />
<style>
  html,body{margin:0;padding:0;background:transparent;font-family:"Microsoft YaHei",system-ui,sans-serif;overflow:hidden;}
  .card{margin:12px;border-radius:16px;background:rgba(22,26,38,0.92);border:1px solid rgba(56,189,248,0.4);
        color:#e2e8f0;padding:16px;box-shadow:0 16px 40px rgba(0,0,0,0.65);backdrop-filter:blur(10px);}
  .title{font-size:14px;font-weight:600;color:#7dd3fc;display:flex;align-items:center;gap:8px;}
  .dot{width:8px;height:8px;border-radius:999px;background:#38bdf8;display:inline-block;}
  .sub{margin-top:8px;font-size:12px;color:#94a3b8;line-height:1.5;}
  .meta{margin-top:10px;font-size:11px;color:#64748b;font-family:monospace;}
</style></head>
<body><div class="card" data-testid="hud-connecting-fallback">
  <div class="title"><span class="dot"></span>实时对局助手 HUD · 连接中</div>
  <div class="sub">${safeReason}（第 ${retryNum} 次重试，服务就绪后自动载入）</div>
  <div class="meta">${targetUrl}</div>
</div></body></html>`;
  return `data:text/html;charset=utf-8,${encodeURIComponent(html)}`;
}

function httpGetJson(url, timeoutMs = 800) {
  return new Promise((resolve) => {
    let settled = false;
    const done = (ok, data) => {
      if (settled) return;
      settled = true;
      resolve({ ok, data });
    };
    try {
      const req = http.get(url, { timeout: timeoutMs }, (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          try {
            const parsed = JSON.parse(Buffer.concat(chunks).toString('utf8'));
            done(res.statusCode >= 200 && res.statusCode < 400, parsed);
          } catch {
            done(false, null);
          }
        });
      });
      req.on('timeout', () => { req.destroy(); done(false, null); });
      req.on('error', () => done(false, null));
    } catch {
      done(false, null);
    }
  });
}

function probeHttpReady(targetUrl, timeoutMs = 900) {
  return new Promise((resolve) => {
    let settled = false;
    const done = (ok, info) => {
      if (settled) return;
      settled = true;
      resolve({ ok, info });
    };
    try {
      const req = http.get(targetUrl, { timeout: timeoutMs }, (res) => {
        res.resume();
        done(res.statusCode >= 200 && res.statusCode < 400, `HTTP ${res.statusCode}`);
      });
      req.on('timeout', () => { req.destroy(); done(false, '连接超时'); });
      req.on('error', (err) => done(false, err && err.code ? String(err.code) : '连接被拒绝'));
    } catch (err) {
      done(false, String(err));
    }
  });
}

let lastAutoHealTs = 0;

function triggerBackendAutoHeal() {
  const now = Date.now();
  if (SMOKE_MODE || now - lastAutoHealTs < 30000) return false;
  lastAutoHealTs = now;
  try {
    const { spawn } = require('node:child_process');
    const pyExe = 'D:\\AImajon\\RIICHI-LAB\\.venv\\Scripts\\python.exe';
    const chainPy = 'D:\\AImajon\\riichi-app\\chain\\riichi_chain.py';
    if (fs.existsSync(pyExe) && fs.existsSync(chainPy)) {
      // 只拉起 consumer (:8780) 与 mortal (:8790)，绝不动消费端已占用的 :7878 代理
      const child = spawn(pyExe, [chainPy, 'start', 'consumer'], {
        cwd: 'D:\\AImajon\\riichi-app',
        detached: true,
        stdio: 'ignore',
        windowsHide: true,
      });
      child.unref();
      return true;
    }
  } catch {
    /* best-effort self-heal */
  }
  return false;
}

function scheduleHudRetry(entry, delayMs, reason) {
  if (SMOKE_MODE || !entry || !entry.win || entry.win.isDestroyed()) return;
  if (entry.retryTimer) clearTimeout(entry.retryTimer);
  const url = paneUrl(state.targetUrl, entry.pane);
  entry.showingFallback = true;
  try {
    entry.win.loadURL(buildConnectingFallbackUrl(url, entry.retries + 1, reason));
  } catch {
    /* ignore fallback load error */
  }
  entry.retryTimer = setTimeout(() => {
    entry.retryTimer = null;
    loadEntryUrl(entry, true);
  }, delayMs);
}

async function loadEntryUrl(entry, forceReload = false) {
  if (!entry || !entry.win || entry.win.isDestroyed()) return;
  let nextUrl = paneUrl(state.targetUrl, entry.pane);
  if (SMOKE_MODE) {
    entry.win.loadURL(nextUrl);
    return;
  }
  if (entry.probing) return;
  entry.probing = true;
  try {
    let probe = await probeHttpReady(nextUrl, 900);
    if (!entry.win || entry.win.isDestroyed()) return;
    if (!probe.ok) {
      // Auto-failover between :8780 and :8795 if alternate Consumer port is alive
      const altBase = state.targetUrl.includes(':8780')
        ? 'http://127.0.0.1:8795/hud/'
        : (state.targetUrl.includes(':8795') ? 'http://127.0.0.1:8780/hud/' : null);
      if (altBase) {
        const altUrl = paneUrl(altBase, entry.pane);
        const altProbe = await probeHttpReady(altUrl, 700);
        if (altProbe.ok) {
          state.targetUrl = altBase;
          nextUrl = altUrl;
          probe = altProbe;
        }
      }
    }
    if (!probe.ok) {
      entry.failed = true;
      entry.domReady = false;
      entry.retries += 1;
      let extra = '';
      if (entry.retries >= 3 && triggerBackendAutoHeal()) {
        extra = ' · 已自动拉起后端服务';
      }
      const delay = Math.min(2500, 700 + Math.min(6, entry.retries) * 250);
      scheduleHudRetry(entry, delay, `等待 HUD 页面就绪 (${probe.info})${extra}`);
      return;
    }
    entry.showingFallback = false;
    entry.failed = false;
    entry.retries = 0;
    const cur = entry.win.webContents.getURL();
    if (forceReload || cur !== nextUrl) {
      entry.win.loadURL(nextUrl);
    } else {
      entry.win.webContents.reloadIgnoringCache();
    }
  } finally {
    entry.probing = false;
  }
}

function ensureBoundsVisible(win) {
  if (!win || win.isDestroyed()) return;
  try {
    const b = win.getBounds();
    const disp = screen.getDisplayMatching(b) || screen.getPrimaryDisplay();
    const wa = disp.workArea;
    const minW = Math.min(b.width, Math.max(148, wa.width - 16));
    const minH = Math.min(b.height, Math.max(48, wa.height - 16));
    const maxX = wa.x + wa.width - minW;
    const maxY = wa.y + wa.height - minH;
    const nx = Math.max(wa.x, Math.min(maxX, b.x));
    const ny = Math.max(wa.y, Math.min(maxY, b.y));
    if (nx !== b.x || ny !== b.y || minW !== b.width || minH !== b.height) {
      win.setBounds({ x: Math.round(nx), y: Math.round(ny), width: Math.round(minW), height: Math.round(minH) });
    }
  } catch {
    /* ignore display bounds errors */
  }
}

function stopDragLoop() {
  if (dragTimer) {
    clearInterval(dragTimer);
    dragTimer = null;
  }
  for (const e of entries.values()) {
    e.dragging = false;
    e.dragOrigin = null;
  }
  activeDragPane = null;
}

function isCursorOverInteractiveRect(entry) {
  if (!entry || !entry.win || entry.win.isDestroyed()) return false;
  const pt = screen.getCursorScreenPoint();
  const b = entry.win.getBounds();
  const insideWin = pt.x >= b.x && pt.x < b.x + b.width && pt.y >= b.y && pt.y < b.y + b.height;
  if (!insideWin) return false;
  if (state.minimized) return true;
  const relX = pt.x - b.x;
  const relY = pt.y - b.y;
  const pad = 8;
  return entry.interactiveRects.some(
    (r) => relX >= r.x - pad && relX <= r.x + r.w + pad && relY >= r.y - pad && relY <= r.y + r.h + pad
  );
}

function applyClickThrough(entry) {
  if (!entry || !entry.win || entry.win.isDestroyed()) return;
  const allowHoverWake = state.startupMode !== 'passthrough';
  const effectiveIgnore = state.clickThrough && (!allowHoverWake || (!entry.hoverInteractive && !entry.dragging));
  if (effectiveIgnore) {
    entry.win.setIgnoreMouseEvents(true, { forward: true });
  } else {
    entry.win.setIgnoreMouseEvents(false);
  }
}

function applyClickThroughAll() {
  for (const e of entries.values()) applyClickThrough(e);
}

function stopHoverWatchdog() {
  if (hoverWatchdog) {
    clearInterval(hoverWatchdog);
    hoverWatchdog = null;
  }
}

function syncHoverWatchdog() {
  const anyVisible = Array.from(entries.values()).some((e) => e.win && !e.win.isDestroyed() && e.win.isVisible());
  if (!state.clickThrough || state.hidden || !anyVisible || state.startupMode === 'passthrough') {
    stopHoverWatchdog();
    return;
  }
  if (hoverWatchdog) return;
  hoverWatchdog = setInterval(() => {
    if (!state.clickThrough || state.hidden) {
      stopHoverWatchdog();
      return;
    }
    const now = Date.now();
    const popupGrace = now < state.nativePopupUntil;
    for (const entry of entries.values()) {
      if (!entry.win || entry.win.isDestroyed() || !entry.win.isVisible()) continue;
      try {
        if (entry.dragging) {
          if (!entry.hoverInteractive) {
            entry.hoverInteractive = true;
            applyClickThrough(entry);
          }
          continue;
        }
        const rectHit = isCursorOverInteractiveRect(entry);
        const domFresh = entry.domHover && now - entry.hoverHeartbeatAt <= 450;
        const nextInteractive = Boolean(rectHit || popupGrace || domFresh);
        if (nextInteractive !== entry.hoverInteractive) {
          entry.hoverInteractive = nextInteractive;
          if (!nextInteractive) entry.domHover = false;
          applyClickThrough(entry);
        }
      } catch {
        /* ignore transient poll error */
      }
    }
  }, 40);
}

function emitOverlayState() {
  for (const e of entries.values()) {
    if (e.win && !e.win.isDestroyed()) {
      try {
        e.win.webContents.send('hud:state-changed', {
          alwaysOnTop: state.alwaysOnTop,
          opacity: state.opacity,
          clickThrough: state.clickThrough,
          startupMode: state.startupMode,
          minimized: state.minimized,
          hidden: state.hidden,
          windowLayout: state.windowLayout,
          pane: e.pane,
        });
      } catch {
        /* ignore disposed renderer */
      }
    }
  }
}

function createPaneWindow(pane, layout) {
  const wa = screen.getPrimaryDisplay().workArea;
  const memKey = `${layout}:${pane}`;
  const initBounds = state.boundsMemory[memKey] || computeMultiPaneBounds(wa, pane, layout);

  const minW = pane === 'all' ? 460 : 280;
  const minH = pane === 'all' ? 540 : 180;
  const win = new BrowserWindow({
    x: initBounds.x,
    y: initBounds.y,
    width: Math.max(minW, initBounds.width),
    height: Math.max(minH, initBounds.height),
    minWidth: minW,
    minHeight: minH,
    frame: false,
    transparent: true,
    backgroundColor: '#00000000',
    hasShadow: false,
    resizable: true,
    maximizable: false,
    fullscreenable: false,
    alwaysOnTop: state.alwaysOnTop,
    skipTaskbar: pane !== 'all' && pane !== 'decision',
    show: !SMOKE_MODE && !state.hidden,
    title: `实时对局助手 HUD (${pane})`,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  const entry = {
    pane,
    win,
    hoverInteractive: false,
    domHover: false,
    hoverHeartbeatAt: 0,
    dragging: false,
    dragOrigin: null,
    interactiveRects: [],
    expandedBounds: null,
    showingFallback: false,
    domReady: false,
    failed: false,
    retries: 0,
    retryTimer: null,
    domCheckTimer: null,
    probing: false,
  };
  entries.set(pane, entry);

  win.setAlwaysOnTop(state.alwaysOnTop, state.alwaysOnTop ? 'screen-saver' : 'normal');
  win.setOpacity(state.opacity);
  applyClickThrough(entry);

  win.on('moved', () => {
    if (!state.minimized && !win.isDestroyed()) {
      state.boundsMemory[memKey] = win.getBounds();
    }
  });

  win.on('resized', () => {
    if (!state.minimized && !win.isDestroyed()) {
      state.boundsMemory[memKey] = win.getBounds();
    }
  });

  win.on('closed', () => {
    clearLoadTimers(entry);
    if (activeDragPane === pane) stopDragLoop();
    entries.delete(pane);
    if (entries.size === 0) stopHoverWatchdog();
  });

  win.once('ready-to-show', () => {
    if (!SMOKE_MODE && !state.hidden && !win.isDestroyed()) {
      win.show();
      win.setAlwaysOnTop(state.alwaysOnTop, state.alwaysOnTop ? 'screen-saver' : 'normal');
    }
  });

  win.webContents.on('did-fail-load', (_ev, errorCode, errorDesc, validatedURL, isMainFrame) => {
    if (SMOKE_MODE || !isMainFrame || errorCode === -3) return;
    if (typeof validatedURL === 'string' && validatedURL.startsWith('data:')) return;
    entry.failed = true;
    entry.domReady = false;
    entry.retries += 1;
    scheduleHudRetry(entry, 1000, `页面加载失败 (${errorCode}: ${errorDesc || 'error'})`);
  });

  win.webContents.on('did-finish-load', () => {
    if (SMOKE_MODE || !win || win.isDestroyed()) return;
    const curUrl = win.webContents.getURL();
    if (curUrl.startsWith('data:')) return;
    if (entry.domCheckTimer) clearTimeout(entry.domCheckTimer);
    entry.domCheckTimer = setTimeout(async () => {
      entry.domCheckTimer = null;
      if (!win || win.isDestroyed()) return;
      try {
        const mounted = await win.webContents.executeJavaScript(
          'Boolean(document.querySelector("[data-testid=\\"hud-root\\"], [data-testid=\\"hud-minimized-pill\\"], [data-testid=\\"hud-hidden-container\\"]"))'
        );
        if (mounted) {
          entry.domReady = true;
          entry.failed = false;
          entry.showingFallback = false;
          entry.retries = 0;
          ensureBoundsVisible(win);
          if (!state.hidden && !win.isVisible()) {
            win.show();
          }
        } else {
          entry.domReady = false;
          entry.failed = true;
          entry.retries += 1;
          scheduleHudRetry(entry, 1200, 'HUD 前端未挂载，正在重连');
        }
      } catch {
        /* ignore transient nav */
      }
    }, 1500);
  });

  win.webContents.on('render-process-gone', () => {
    if (SMOKE_MODE || !win || win.isDestroyed()) return;
    entry.domReady = false;
    entry.failed = true;
    scheduleHudRetry(entry, 600, '渲染进程已重建，正在恢复 HUD');
  });

  win.on('blur', () => {
    if (activeDragPane === pane) stopDragLoop();
    if (Date.now() < state.nativePopupUntil) return;
    if (entry.hoverInteractive || entry.domHover) {
      entry.domHover = false;
      entry.hoverInteractive = false;
      entry.hoverHeartbeatAt = 0;
      applyClickThrough(entry);
    }
  });

  loadEntryUrl(entry, false);
  return entry;
}

function applyWindowLayout(nextLayout, reloadExisting = false) {
  const layout = nextLayout === 2 || nextLayout === 3 ? nextLayout : 1;
  state.windowLayout = layout;
  const targetPanes = layoutPanes(layout);

  // Close obsolete panes
  for (const [p, entry] of Array.from(entries.entries())) {
    if (!targetPanes.includes(p)) {
      clearLoadTimers(entry);
      if (entry.win && !entry.win.isDestroyed()) entry.win.close();
      entries.delete(p);
    }
  }

  // Create or reposition active panes
  const wa = screen.getPrimaryDisplay().workArea;
  for (const p of targetPanes) {
    let entry = entries.get(p);
    if (!entry || !entry.win || entry.win.isDestroyed()) {
      entry = createPaneWindow(p, layout);
    } else if (reloadExisting) {
      loadEntryUrl(entry, true);
    }
    if (!state.minimized && entry.win && !entry.win.isDestroyed()) {
      const memKey = `${layout}:${p}`;
      const b = state.boundsMemory[memKey] || computeMultiPaneBounds(wa, p, layout);
      const minW = p === 'all' ? 460 : 280;
      const minH = p === 'all' ? 540 : 180;
      entry.win.setMinimumSize(minW, minH);
      entry.win.setBounds({
        ...b,
        width: Math.max(minW, b.width),
        height: Math.max(minH, b.height),
      });
      ensureBoundsVisible(entry.win);
    }
  }
  applyClickThroughAll();
  syncHoverWatchdog();
  refreshTray();
  emitOverlayState();
  return state.windowLayout;
}

function resetAllBounds() {
  const layout = state.windowLayout;
  const wa = screen.getPrimaryDisplay().workArea;
  for (const p of layoutPanes(layout)) {
    delete state.boundsMemory[`${layout}:${p}`];
    const e = entries.get(p);
    if (e && e.win && !e.win.isDestroyed()) {
      state.minimized = false;
      e.win.setMinimumSize(220, 140);
      e.win.setBounds(computeMultiPaneBounds(wa, p, layout));
      ensureBoundsVisible(e.win);
    }
  }
  emitOverlayState();
}

function setMinimizedPill(minimize) {
  const next = Boolean(minimize);
  if (next === state.minimized) return state.minimized;
  state.minimized = next;
  const wa = screen.getPrimaryDisplay().workArea;
  for (const [p, entry] of entries.entries()) {
    const win = entry.win;
    if (!win || win.isDestroyed()) continue;
    if (next) {
      entry.expandedBounds = win.getBounds();
      const b = entry.expandedBounds;
      const pillW = p === 'all' || p === 'decision' ? 176 : 120;
      const pillH = 44;
      const pillX = Math.max(wa.x, Math.min(wa.x + wa.width - pillW - 8, b.x + b.width - pillW));
      const pillY = Math.max(wa.y, b.y);
      win.setMinimumSize(pillW, pillH);
      win.setBounds({ x: Math.round(pillX), y: Math.round(pillY), width: pillW, height: pillH });
    } else {
      win.setMinimumSize(220, 140);
      const restore = entry.expandedBounds || state.boundsMemory[`${state.windowLayout}:${p}`] || computeMultiPaneBounds(wa, p, state.windowLayout);
      win.setBounds(restore);
      ensureBoundsVisible(win);
    }
    applyClickThrough(entry);
  }
  syncHoverWatchdog();
  refreshTray();
  emitOverlayState();
  return state.minimized;
}

function hideAllHudWindows() {
  stopDragLoop();
  state.hidden = true;
  for (const e of entries.values()) {
    if (e.win && !e.win.isDestroyed()) e.win.hide();
  }
  stopHoverWatchdog();
  refreshTray();
  emitOverlayState();
  return true;
}

function bringAllHudToFront() {
  state.hidden = false;
  if (state.minimized) setMinimizedPill(false);
  state.alwaysOnTop = true;
  for (const e of entries.values()) {
    const win = e.win;
    if (!win || win.isDestroyed()) continue;
    if (win.isMinimized()) win.restore();
    ensureBoundsVisible(win);
    win.show();
    win.setAlwaysOnTop(true, 'screen-saver');
    if (typeof win.moveTop === 'function') win.moveTop();
  }
  const pw = primaryWin();
  if (pw && !pw.isDestroyed()) pw.focus();
  applyClickThroughAll();
  syncHoverWatchdog();
  refreshTray();
  emitOverlayState();
}

function registerIpcAndHotkeys() {
  ipcMain.handle('hud:get-state', (ev) => {
    const entry = entryByWebContents(ev.sender);
    return {
      alwaysOnTop: state.alwaysOnTop,
      opacity: state.opacity,
      clickThrough: state.clickThrough,
      startupMode: state.startupMode,
      minimized: state.minimized,
      hidden: state.hidden,
      windowLayout: state.windowLayout,
      pane: entry ? entry.pane : 'all',
    };
  });

  ipcMain.handle('hud:set-minimized', (_ev, minimized) => setMinimizedPill(minimized));
  ipcMain.handle('hud:hide', () => hideAllHudWindows());
  ipcMain.handle('hud:show', () => {
    bringAllHudToFront();
    return true;
  });
  ipcMain.handle('hud:quit', () => {
    app.quit();
    return true;
  });
  ipcMain.handle('hud:set-window-layout', (_ev, layout) => applyWindowLayout(Number(layout), false));
  ipcMain.handle('hud:reset-bounds', () => {
    resetAllBounds();
    return true;
  });

  ipcMain.handle('hud:set-topmost', (_ev, enabled) => {
    state.alwaysOnTop = Boolean(enabled);
    for (const e of entries.values()) {
      if (e.win && !e.win.isDestroyed()) {
        e.win.setAlwaysOnTop(state.alwaysOnTop, state.alwaysOnTop ? 'screen-saver' : 'normal');
      }
    }
    refreshTray();
    emitOverlayState();
    return state.alwaysOnTop;
  });

  ipcMain.handle('hud:set-opacity', (_ev, val) => {
    const num = Math.max(0.25, Math.min(1.0, Number(val) || 0.92));
    state.opacity = Number(num.toFixed(2));
    for (const e of entries.values()) {
      if (e.win && !e.win.isDestroyed()) e.win.setOpacity(state.opacity);
    }
    emitOverlayState();
    return state.opacity;
  });

  ipcMain.handle('hud:set-clickthrough', (_ev, ignore) => {
    state.clickThrough = Boolean(ignore);
    state.startupMode = state.clickThrough
      ? (state.startupMode === 'passthrough' ? 'passthrough' : 'smart_hover')
      : 'clickable';
    if (!state.clickThrough) {
      for (const e of entries.values()) {
        e.hoverInteractive = false;
        e.hoverHeartbeatAt = 0;
      }
    }
    applyClickThroughAll();
    syncHoverWatchdog();
    refreshTray();
    emitOverlayState();
    return state.clickThrough;
  });

  ipcMain.handle('hud:set-startup-mode', (_ev, mode) => {
    const normalized = mode === 'smart_hover' || mode === 'passthrough' ? mode : 'clickable';
    state.startupMode = normalized;
    state.clickThrough = normalized !== 'clickable';
    if (!state.clickThrough || normalized === 'passthrough') {
      for (const e of entries.values()) {
        e.hoverInteractive = false;
        e.hoverHeartbeatAt = 0;
      }
    }
    applyClickThroughAll();
    syncHoverWatchdog();
    refreshTray();
    emitOverlayState();
    return state.startupMode;
  });

  ipcMain.on('hud:hover-interactive', (ev, hovering) => {
    const entry = entryByWebContents(ev.sender);
    if (!entry) return;
    entry.domHover = Boolean(hovering);
    entry.hoverHeartbeatAt = entry.domHover ? Date.now() : 0;
    entry.hoverInteractive = Boolean(entry.domHover || isCursorOverInteractiveRect(entry) || entry.dragging);
    applyClickThrough(entry);
    syncHoverWatchdog();
  });

  ipcMain.on('hud:set-interactive-rects', (ev, rects) => {
    const entry = entryByWebContents(ev.sender);
    if (!entry || !Array.isArray(rects)) return;
    entry.interactiveRects = rects
      .filter((r) => r && Number.isFinite(r.x) && Number.isFinite(r.y) && Number.isFinite(r.w) && Number.isFinite(r.h))
      .map((r) => ({ x: Number(r.x), y: Number(r.y), w: Number(r.w), h: Number(r.h) }));
    syncHoverWatchdog();
  });

  ipcMain.on('hud:drag-start', (ev) => {
    const entry = entryByWebContents(ev.sender);
    if (!entry || !entry.win || entry.win.isDestroyed()) return;
    stopDragLoop();
    const pt = screen.getCursorScreenPoint();
    const b = entry.win.getBounds();
    activeDragPane = entry.pane;
    entry.dragging = true;
    entry.hoverInteractive = true;
    entry.dragOrigin = { curX: pt.x, curY: pt.y, winX: b.x, winY: b.y, winW: b.width, winH: b.height };
    applyClickThrough(entry);
    dragTimer = setInterval(() => {
      const active = activeDragPane ? entries.get(activeDragPane) : null;
      if (!active || !active.dragging || !active.dragOrigin || !active.win || active.win.isDestroyed()) {
        stopDragLoop();
        return;
      }
      try {
        const cur = screen.getCursorScreenPoint();
        const o = active.dragOrigin;
        active.win.setBounds({
          x: Math.round(o.winX + (cur.x - o.curX)),
          y: Math.round(o.winY + (cur.y - o.curY)),
          width: o.winW,
          height: o.winH,
        });
      } catch {
        stopDragLoop();
      }
    }, 16);
  });

  ipcMain.on('hud:drag-end', (ev) => {
    const entry = entryByWebContents(ev.sender);
    stopDragLoop();
    if (entry && entry.win && !entry.win.isDestroyed()) {
      if (!state.minimized) {
        state.boundsMemory[`${state.windowLayout}:${entry.pane}`] = entry.win.getBounds();
      }
      entry.hoverInteractive = Boolean(isCursorOverInteractiveRect(entry) || entry.domHover);
      applyClickThrough(entry);
    }
  });

  ipcMain.on('hud:popup-open', (ev, open) => {
    const entry = entryByWebContents(ev.sender);
    if (open) {
      state.nativePopupUntil = Date.now() + 8000;
      if (entry) {
        entry.hoverInteractive = true;
        entry.hoverHeartbeatAt = Date.now();
        applyClickThrough(entry);
      }
    } else {
      state.nativePopupUntil = 0;
      applyClickThroughAll();
    }
    syncHoverWatchdog();
  });

  try {
    globalShortcut.register('Alt+Shift+H', () => {
      state.clickThrough = !state.clickThrough;
      state.startupMode = state.clickThrough
        ? (state.startupMode === 'passthrough' ? 'passthrough' : 'smart_hover')
        : 'clickable';
      if (!state.clickThrough) {
        for (const e of entries.values()) {
          e.hoverInteractive = false;
          e.hoverHeartbeatAt = 0;
        }
      }
      applyClickThroughAll();
      syncHoverWatchdog();
      refreshTray();
      emitOverlayState();
    });
    globalShortcut.register('CommandOrControl+Shift+T', () => {
      state.alwaysOnTop = !state.alwaysOnTop;
      for (const e of entries.values()) {
        if (e.win && !e.win.isDestroyed()) {
          e.win.setAlwaysOnTop(state.alwaysOnTop, state.alwaysOnTop ? 'screen-saver' : 'normal');
        }
      }
      refreshTray();
      emitOverlayState();
    });
    globalShortcut.register('Alt+Shift+O', () => {
      if (state.hidden) bringAllHudToFront();
      else hideAllHudWindows();
    });
  } catch {
    /* hotkey conflict safe */
  }
}

function findTrayIcon() {
  const candidates = [
    path.join(__dirname, 'icon.png'),
    path.resolve(__dirname, '..', 'RIICHI-LIVE-COMPANION', 'assets', 'icon.png'),
  ];
  for (const p of candidates) {
    if (fs.existsSync(p)) return nativeImage.createFromPath(p);
  }
  return nativeImage.createEmpty();
}

function refreshTray() {
  if (!tray) return;
  const anyVisible = !state.hidden && Array.from(entries.values()).some((e) => e.win && !e.win.isDestroyed() && e.win.isVisible());
  const menu = Menu.buildFromTemplate([
    {
      label: anyVisible ? '隐藏全部 HUD (Alt+Shift+O)' : '显示 HUD (Alt+Shift+O)',
      click: () => {
        if (anyVisible) hideAllHudWindows();
        else bringAllHudToFront();
      },
    },
    {
      label: state.minimized ? '展开 HUD 窗口' : '折叠为轻量角标',
      click: () => setMinimizedPill(!state.minimized),
    },
    {
      label: '多窗拆分模式',
      submenu: [
        { label: '单 HUD 整合', type: 'radio', checked: state.windowLayout === 1, click: () => applyWindowLayout(1, false) },
        { label: '双 HUD 分栏 (风险 + 决策)', type: 'radio', checked: state.windowLayout === 2, click: () => applyWindowLayout(2, false) },
        { label: '三 HUD 模块 (牌桌 + 风险 + 决策)', type: 'radio', checked: state.windowLayout === 3, click: () => applyWindowLayout(3, false) },
      ],
    },
    { label: '恢复默认停靠位置', click: () => resetAllBounds() },
    { type: 'separator' },
    {
      label: state.alwaysOnTop ? '✓ 置顶窗口 (Ctrl+Shift+T)' : '置顶窗口 (Ctrl+Shift+T)',
      click: () => {
        state.alwaysOnTop = !state.alwaysOnTop;
        for (const e of entries.values()) {
          if (e.win && !e.win.isDestroyed()) e.win.setAlwaysOnTop(state.alwaysOnTop, state.alwaysOnTop ? 'screen-saver' : 'normal');
        }
        refreshTray();
        emitOverlayState();
      },
    },
    {
      label: state.clickThrough ? '✓ 鼠标穿透 (Alt+Shift+H)' : '鼠标穿透 (Alt+Shift+H)',
      click: () => {
        state.clickThrough = !state.clickThrough;
        state.startupMode = state.clickThrough
          ? (state.startupMode === 'passthrough' ? 'passthrough' : 'smart_hover')
          : 'clickable';
        if (!state.clickThrough) {
          for (const e of entries.values()) {
            e.hoverInteractive = false;
            e.hoverHeartbeatAt = 0;
          }
        }
        applyClickThroughAll();
        syncHoverWatchdog();
        refreshTray();
        emitOverlayState();
      },
    },
    {
      label: '透明度',
      submenu: [1.0, 0.92, 0.78, 0.6, 0.4].map((alpha) => ({
        label: `${Math.round(alpha * 100)}%`,
        type: 'radio',
        checked: Math.abs(state.opacity - alpha) < 0.06,
        click: () => {
          state.opacity = alpha;
          for (const e of entries.values()) {
            if (e.win && !e.win.isDestroyed()) e.win.setOpacity(alpha);
          }
          emitOverlayState();
        },
      })),
    },
    { type: 'separator' },
    { label: '退出 HUD 悬浮窗进程', click: () => app.quit() },
  ]);
  tray.setContextMenu(menu);
}

async function runSmokeCheck(win) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('HUD overlay smoke timeout')), 12000);
    win.webContents.once('did-finish-load', async () => {
      try {
        await new Promise((r) => setTimeout(r, 800));
        const bounds = win.getBounds();
        const wa = screen.getPrimaryDisplay().workArea;

        win.setAlwaysOnTop(false);
        const topOff = win.isAlwaysOnTop();
        win.setAlwaysOnTop(true, 'screen-saver');
        const topOn = win.isAlwaysOnTop();

        win.setOpacity(0.65);
        const opVal = Number(win.getOpacity().toFixed(2));
        win.setOpacity(0.92);

        win.setIgnoreMouseEvents(true, { forward: true });
        win.setIgnoreMouseEvents(false);

        const hasHudRoot = await win.webContents.executeJavaScript(
          'Boolean(document.querySelector("[data-testid=\\"hud-root\\"]") && window.hudOverlay)'
        );
        clearTimeout(timer);
        const result = {
          ok: Boolean(hasHudRoot && topOn && !topOff && Math.abs(opVal - 0.65) <= 0.05),
          url: state.targetUrl,
          bounds,
          workArea: wa,
          dockedRight: bounds.x + bounds.width <= wa.x + wa.width && bounds.x >= wa.x + wa.width / 2,
          topOff,
          topOn,
          opVal,
          hasHudRoot,
        };
        process.stdout.write(`HUD_SMOKE_RESULT=${JSON.stringify(result)}\n`);
        resolve(result);
      } catch (err) {
        clearTimeout(timer);
        reject(err);
      }
    });
  });
}

app.on('second-instance', (_event, cmdLine) => {
  const args = Array.isArray(cmdLine) ? cmdLine : [];
  if (args.includes('--no-tray') && tray) {
    tray.destroy();
    tray = null;
  }
  const nextUrl = getOpt('url', args);
  if (nextUrl) state.targetUrl = nextUrl.split('?')[0];
  const wantReload = args.includes('--reload');
  if (app.isReady()) {
    if (entries.size === 0) {
      applyWindowLayout(state.windowLayout, false);
    } else {
      bringAllHudToFront();
      if (wantReload) {
        for (const e of entries.values()) loadEntryUrl(e, true);
      }
    }
  }
});

if (singleInstanceOk) {
  app.whenReady().then(async () => {
    registerIpcAndHotkeys();
    if (!SMOKE_MODE) {
      try {
        const origin = new URL(BASE_HUD_URL).origin;
        const prefRes = await httpGetJson(`${origin}/api/hud/preferences`, 700);
        const p = prefRes.ok && prefRes.data && prefRes.data.preferences ? prefRes.data.preferences : null;
        if (p) {
          if (p.window_layout === 2 || p.window_layout === 3) state.windowLayout = p.window_layout;
          if (typeof p.opacity === 'number') state.opacity = Math.max(0.25, Math.min(1, p.opacity));
          if (typeof p.always_on_top === 'boolean') state.alwaysOnTop = p.always_on_top;
          const startMode = p.launch && p.launch.startup_mode
            ? p.launch.startup_mode
            : (p.default_click_through ? 'smart_hover' : 'clickable');
          state.startupMode = startMode === 'smart_hover' || startMode === 'passthrough' ? startMode : 'clickable';
          state.clickThrough = state.startupMode !== 'clickable';
        }
      } catch {
        /* ignore offline startup */
      }
    }

    applyWindowLayout(SMOKE_MODE ? 1 : state.windowLayout, false);
    const mainEntry = entries.get(state.windowLayout === 1 ? 'all' : 'decision') || Array.from(entries.values())[0];

    if (!SMOKE_MODE && !NO_TRAY) {
      try {
        const icon = findTrayIcon();
        if (!icon.isEmpty()) {
          tray = new Tray(icon);
          tray.setToolTip('实时对局助手 HUD (Alt+Shift+O 显示/隐藏 · 右键切换多窗)');
          tray.on('click', () => {
            if (state.hidden) bringAllHudToFront();
            else hideAllHudWindows();
          });
          refreshTray();
        }
      } catch {
        /* ignore tray error */
      }
    } else if (SMOKE_MODE && mainEntry) {
      try {
        const res = await runSmokeCheck(mainEntry.win);
        app.exit(res.ok ? 0 : 1);
      } catch (err) {
        process.stderr.write(`HUD_SMOKE_ERROR=${err.stack || err}\n`);
        app.exit(1);
      }
    }
  });
}

app.on('will-quit', () => {
  globalShortcut.unregisterAll();
});

app.on('window-all-closed', () => {
  app.quit();
});
