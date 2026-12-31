//! 原生无边框透明悬浮窗（HUD）控制器：
//! - 零 Electron 依赖、完全复用原版 HUD 视觉（无边框、透明圆角、无系统阴影、置顶悬浮）
//! - 完整实现 window.hudOverlay 桥接：拖动窗口、折叠为可拖动轻量胶囊（mini-pill）、1/2/3 窗拆分、
//!   平滑透明度、窗口置顶、鼠标穿透（含智能悬停唤醒）、隐藏/恢复、复位停靠位置。
use super::{os, startup, tray};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    sync::{
        atomic::{AtomicBool, Ordering},
        LazyLock, Mutex,
    },
    thread,
    time::Duration,
};
use tauri::{
    AppHandle, Emitter, LogicalPosition, LogicalSize, Manager, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder,
};

pub const ALL_PANES: [&str; 4] = ["all", "risk", "decision", "table"];

#[repr(C)]
#[derive(Default)]
struct Point {
    x: i32,
    y: i32,
}

#[link(name = "user32")]
extern "system" {
    fn GetCursorPos(pt: *mut Point) -> i32;
}

#[derive(Clone, Copy, Debug)]
struct RectF {
    x: f64,
    y: f64,
    w: f64,
    h: f64,
}

#[derive(Default)]
struct PaneRuntime {
    expanded_bounds: Option<RectF>,
    interactive_rects: Vec<RectF>,
    dom_hover: bool,
    hover_heartbeat_ms: u64,
    hover_interactive: bool,
}

struct OverlayState {
    window_layout: u8,
    always_on_top: bool,
    opacity: f64,
    click_through: bool,
    startup_mode: String,
    minimized: bool,
    hidden: bool,
    native_popup_until_ms: u64,
    bounds_memory: HashMap<String, RectF>,
    panes: HashMap<String, PaneRuntime>,
}

impl Default for OverlayState {
    fn default() -> Self {
        Self {
            window_layout: 1,
            always_on_top: true,
            opacity: 0.92,
            click_through: false,
            startup_mode: "clickable".into(),
            minimized: false,
            hidden: false,
            native_popup_until_ms: 0,
            bounds_memory: HashMap::new(),
            panes: HashMap::new(),
        }
    }
}

static STATE: LazyLock<Mutex<OverlayState>> = LazyLock::new(|| Mutex::new(OverlayState::default()));
static WATCHDOG_RUNNING: AtomicBool = AtomicBool::new(false);

pub fn pane_label(pane: &str) -> String {
    format!("hud-{pane}")
}

fn label_to_pane(label: &str) -> &str {
    label.strip_prefix("hud-").unwrap_or("all")
}

fn layout_panes(layout: u8) -> &'static [&'static str] {
    match layout {
        2 => &["risk", "decision"],
        3 => &["table", "risk", "decision"],
        _ => &["all"],
    }
}

fn pane_min_size(pane: &str) -> (f64, f64) {
    if pane == "all" {
        (460.0, 540.0)
    } else {
        (280.0, 180.0)
    }
}

fn pill_size(pane: &str) -> (f64, f64) {
    if pane == "all" || pane == "decision" {
        (196.0, 48.0)
    } else {
        (136.0, 48.0)
    }
}

fn primary_work_area(app: &AppHandle) -> RectF {
    if let Ok(Some(m)) = app.primary_monitor() {
        let sf = m.scale_factor();
        let wa = m.work_area();
        let pos = wa.position.to_logical::<f64>(sf);
        let sz = wa.size.to_logical::<f64>(sf);
        return RectF {
            x: pos.x,
            y: pos.y,
            w: sz.width.max(640.0),
            h: sz.height.max(540.0),
        };
    }
    RectF {
        x: 0.0,
        y: 0.0,
        w: 1920.0,
        h: 1040.0,
    }
}

fn compute_multi_pane_bounds(wa: RectF, pane: &str, layout: u8) -> RectF {
    let margin = 12.0;
    match layout {
        2 => {
            if pane == "risk" {
                let w = (wa.w * 0.24).round().clamp(300.0, 350.0);
                let h = (wa.h - margin * 2.0).clamp(520.0, 790.0);
                RectF {
                    x: (wa.x + margin).round(),
                    y: (wa.y + margin.max((wa.h - h) / 2.0)).round(),
                    w,
                    h,
                }
            } else {
                let w = (wa.w * 0.28).round().clamp(330.0, 410.0);
                let h = (wa.h - margin * 2.0).clamp(540.0, 860.0);
                RectF {
                    x: (wa.x + wa.w - w - margin).round(),
                    y: (wa.y + margin.max((wa.h - h) / 2.0)).round(),
                    w,
                    h,
                }
            }
        }
        3 => match pane {
            "table" => {
                let w = (wa.w - 760.0).clamp(400.0, 560.0).round();
                let h = 216.0;
                RectF {
                    x: (wa.x + (wa.w - w) / 2.0).round(),
                    y: (wa.y + margin).round(),
                    w,
                    h,
                }
            }
            "risk" => {
                let w = (wa.w * 0.22).round().clamp(290.0, 335.0);
                let h = (wa.h - margin * 2.0).clamp(480.0, 720.0);
                RectF {
                    x: (wa.x + margin).round(),
                    y: (wa.y + margin.max((wa.h - h) / 2.0)).round(),
                    w,
                    h,
                }
            }
            _ => {
                let w = (wa.w * 0.26).round().clamp(320.0, 395.0);
                let h = (wa.h - margin * 2.0).clamp(520.0, 780.0);
                RectF {
                    x: (wa.x + wa.w - w - margin).round(),
                    y: (wa.y + margin.max((wa.h - h) / 2.0)).round(),
                    w,
                    h,
                }
            }
        },
        _ => {
            let w = 480.0_f64.min((wa.w - margin * 2.0).max(360.0));
            let h = 900.0_f64.min((wa.h - margin * 2.0).max(520.0));
            RectF {
                x: (wa.x + wa.w - w - margin).round(),
                y: (wa.y + margin.max((wa.h - h) / 2.0)).round(),
                w: w.round(),
                h: h.round(),
            }
        }
    }
}

fn clamp_bounds(b: RectF, wa: RectF) -> RectF {
    let w = b.w.min((wa.w - 16.0).max(136.0));
    let h = b.h.min((wa.h - 16.0).max(48.0));
    let max_x = (wa.x + wa.w - w).max(wa.x);
    let max_y = (wa.y + wa.h - h).max(wa.y);
    RectF {
        x: b.x.clamp(wa.x, max_x).round(),
        y: b.y.clamp(wa.y, max_y).round(),
        w: w.round(),
        h: h.round(),
    }
}

fn window_logical_bounds(win: &WebviewWindow) -> Option<RectF> {
    let sf = win.scale_factor().ok().filter(|v| *v > 0.0).unwrap_or(1.0);
    let pos = win.outer_position().ok()?.to_logical::<f64>(sf);
    let sz = win.inner_size().ok()?.to_logical::<f64>(sf);
    Some(RectF {
        x: pos.x,
        y: pos.y,
        w: sz.width,
        h: sz.height,
    })
}

fn state_json_for(st: &OverlayState, pane: &str) -> Value {
    json!({
        "alwaysOnTop": st.always_on_top,
        "opacity": st.opacity,
        "clickThrough": st.click_through,
        "startupMode": st.startup_mode,
        "minimized": st.minimized,
        "hidden": st.hidden,
        "windowLayout": st.window_layout,
        "pane": pane,
    })
}

fn emit_state_to_windows(app: &AppHandle) {
    let payloads: Vec<(String, String)> = {
        let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
        ALL_PANES
            .iter()
            .map(|p| (pane_label(p), state_json_for(&st, p).to_string()))
            .collect()
    };
    for (label, payload) in payloads {
        if let Some(w) = app.get_webview_window(&label) {
            let js = format!("window.__hudOverlayEmit && window.__hudOverlayEmit({payload});");
            let _ = w.eval(&js);
        }
    }
}

fn apply_clickthrough_win(win: &WebviewWindow, st: &OverlayState, pane: &str) {
    let allow_hover_wake = st.startup_mode != "passthrough";
    let hover = st.panes.get(pane).is_some_and(|p| p.hover_interactive);
    let ignore = st.click_through && !st.minimized && (!allow_hover_wake || !hover);
    let _ = win.set_ignore_cursor_events(ignore);
}

fn apply_clickthrough_all(app: &AppHandle) {
    let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    for pane in ALL_PANES {
        if let Some(w) = app.get_webview_window(&pane_label(pane)) {
            apply_clickthrough_win(&w, &st, pane);
        }
    }
}

fn sync_hover_watchdog(app: &AppHandle) {
    let need = {
        let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
        st.click_through && !st.hidden && !st.minimized && st.startup_mode != "passthrough"
    };
    if !need {
        return;
    }
    if WATCHDOG_RUNNING.swap(true, Ordering::SeqCst) {
        return;
    }
    let app = app.clone();
    thread::spawn(move || {
        loop {
            thread::sleep(Duration::from_millis(40));
            let active_panes: Vec<String> = {
                let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                if !st.click_through || st.hidden || st.minimized || st.startup_mode == "passthrough" {
                    break;
                }
                layout_panes(st.window_layout).iter().map(|s| (*s).to_string()).collect()
            };
            let mut any_visible = false;
            let mut pt = Point::default();
            let got_pt = unsafe { GetCursorPos(&mut pt) != 0 };
            let now = os::now_ms();
            for pane in active_panes {
                let Some(win) = app.get_webview_window(&pane_label(&pane)) else {
                    continue;
                };
                if !win.is_visible().unwrap_or(false) {
                    continue;
                }
                any_visible = true;
                let sf = win.scale_factor().ok().filter(|v| *v > 0.0).unwrap_or(1.0);
                let Some(wb) = window_logical_bounds(&win) else {
                    continue;
                };
                let cur_x = pt.x as f64 / sf;
                let cur_y = pt.y as f64 / sf;
                let inside = got_pt
                    && cur_x >= wb.x
                    && cur_x <= wb.x + wb.w
                    && cur_y >= wb.y
                    && cur_y <= wb.y + wb.h;
                let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                let popup_grace = now < st.native_popup_until_ms;
                let entry = st.panes.entry(pane.clone()).or_default();
                let rect_hit = inside && {
                    let rx = cur_x - wb.x;
                    let ry = cur_y - wb.y;
                    let pad = 8.0;
                    entry.interactive_rects.iter().any(|r| {
                        rx >= r.x - pad && rx <= r.x + r.w + pad && ry >= r.y - pad && ry <= r.y + r.h + pad
                    })
                };
                let dom_fresh = entry.dom_hover && now.saturating_sub(entry.hover_heartbeat_ms) <= 450;
                let next = rect_hit || popup_grace || dom_fresh;
                if next != entry.hover_interactive {
                    entry.hover_interactive = next;
                    if !next {
                        entry.dom_hover = false;
                    }
                    apply_clickthrough_win(&win, &st, &pane);
                }
            }
            if !any_visible {
                break;
            }
        }
        WATCHDOG_RUNNING.store(false, Ordering::SeqCst);
    });
}

fn build_init_script(initial_state_json: &str) -> String {
    format!(
        r#"(function() {{
  if (window.__hudOverlayInstalled) return;
  window.__hudOverlayInstalled = true;

  var state = {initial_state_json};
  var listeners = new Set();
  var suppressClickUntil = 0;

  function applyOpacity(val) {{
    var n = Number(val);
    if (!Number.isFinite(n)) n = 0.92;
    n = Math.max(0.25, Math.min(1, n));
    if (document.documentElement) {{
      document.documentElement.style.opacity = String(n);
    }}
  }}

  function injectStyle() {{
    if (document.getElementById('__mahjongtech_hud_shell_css')) return;
    var s = document.createElement('style');
    s.id = '__mahjongtech_hud_shell_css';
    s.textContent = [
      'html, body, #root {{ background: transparent !important; }}',
      '.hud-drag {{ cursor: grab; }}',
      '.hud-drag:active {{ cursor: grabbing; }}',
      '[data-testid="hud-minimized-pill"] {{ padding: 4px !important; }}',
      '[data-testid="hud-minimized-pill"] button {{ cursor: grab !important; }}',
      '[data-testid="hud-minimized-pill"] button:active {{ cursor: grabbing !important; }}'
    ].join('\n');
    (document.head || document.documentElement).appendChild(s);
    applyOpacity(state.opacity);
  }}

  if (document.readyState === 'loading') {{
    document.addEventListener('DOMContentLoaded', injectStyle, {{ once: true }});
  }} else {{
    injectStyle();
  }}

  function call(op, value) {{
    try {{
      var t = window.__TAURI_INTERNALS__;
      if (t && typeof t.invoke === 'function') {{
        return t.invoke('hud_overlay_op', {{ op: op, value: value === undefined ? null : value }});
      }}
    }} catch (_e) {{}}
    return Promise.resolve(null);
  }}

  window.__hudOverlayEmit = function(next) {{
    if (next && typeof next === 'object') {{
      state = Object.assign({{}}, state, next);
      applyOpacity(state.opacity);
      listeners.forEach(function(cb) {{
        try {{ cb(Object.assign({{}}, state)); }} catch (_e) {{}}
      }});
    }}
  }};

  window.hudOverlay = {{
    setAlwaysOnTop: function(enabled) {{ return call('set_topmost', Boolean(enabled)); }},
    setOpacity: function(value) {{
      var n = Math.max(0.25, Math.min(1, Number(value) || 0.92));
      state.opacity = n;
      applyOpacity(n);
      return call('set_opacity', n);
    }},
    setIgnoreMouseEvents: function(ignore) {{ return call('set_clickthrough', Boolean(ignore)); }},
    setStartupMode: function(mode) {{ return call('set_startup_mode', String(mode || 'clickable')); }},
    setInteractiveZoneHover: function(hovering) {{ call('hover_interactive', Boolean(hovering)); }},
    setInteractiveRects: function(rects) {{ call('set_interactive_rects', Array.isArray(rects) ? rects : []); }},
    startDrag: function() {{ call('start_drag', null); }},
    endDrag: function() {{ call('end_drag', null); }},
    setNativePopupOpen: function(open) {{ call('popup_open', Boolean(open)); }},
    setMinimized: function(minimized) {{ return call('set_minimized', Boolean(minimized)); }},
    hideWindow: function() {{ return call('hide', null); }},
    showWindow: function() {{ return call('show', null); }},
    quitApp: function() {{ return call('quit', null); }},
    setWindowLayout: function(layout) {{ return call('set_window_layout', Number(layout)); }},
    resetBounds: function() {{ return call('reset_bounds', null); }},
    onStateChange: function(cb) {{
      if (typeof cb !== 'function') return function() {{}};
      listeners.add(cb);
      return function() {{ listeners.delete(cb); }};
    }},
    getState: function() {{
      return call('get_state', null).then(function(res) {{
        if (res && typeof res === 'object') {{
          state = Object.assign({{}}, state, res);
          applyOpacity(state.opacity);
        }}
        return Object.assign({{}}, state);
      }}).catch(function() {{ return Object.assign({{}}, state); }});
    }}
  }};

  // 缩小成轻量胶囊（mini-pill）后：按住拖动 >4px 自由移动位置，轻点（<=4px）展开回完整 HUD
  document.addEventListener('pointerdown', function(e) {{
    if (e.button !== 0) return;
    var pill = e.target && e.target.closest ? e.target.closest('[data-testid="hud-minimized-pill"]') : null;
    if (!pill) return;
    var sx = e.screenX;
    var sy = e.screenY;
    var started = false;
    function onMove(ev) {{
      if (started) return;
      if (Math.hypot(ev.screenX - sx, ev.screenY - sy) > 4) {{
        started = true;
        suppressClickUntil = Date.now() + 5000;
        cleanup();
        Promise.resolve(call('start_drag', null)).finally(function() {{
          suppressClickUntil = Date.now() + 300;
        }});
      }}
    }}
    function onUp() {{
      cleanup();
    }}
    function cleanup() {{
      window.removeEventListener('pointermove', onMove, true);
      window.removeEventListener('pointerup', onUp, true);
      window.removeEventListener('pointercancel', onUp, true);
    }}
    window.addEventListener('pointermove', onMove, true);
    window.addEventListener('pointerup', onUp, true);
    window.addEventListener('pointercancel', onUp, true);
  }}, true);

  document.addEventListener('click', function(e) {{
    if (Date.now() < suppressClickUntil) {{
      e.preventDefault();
      e.stopImmediatePropagation();
    }}
  }}, true);
}})();"#
    )
}

fn load_prefs_into_state() {
    if let Ok(resp) = tray::hud_prefs_load() {
        if let Some(p) = resp.get("preferences") {
            let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
            if let Some(l) = p.get("window_layout").and_then(Value::as_u64) {
                if l == 1 || l == 2 || l == 3 {
                    st.window_layout = l as u8;
                }
            }
            if let Some(op) = p.get("opacity").and_then(Value::as_f64) {
                st.opacity = op.clamp(0.25, 1.0);
            }
            if let Some(top) = p.get("always_on_top").and_then(Value::as_bool) {
                st.always_on_top = top;
            }
            let mode = p
                .pointer("/launch/startup_mode")
                .and_then(Value::as_str)
                .map(str::to_string)
                .unwrap_or_else(|| {
                    if p.get("default_click_through").and_then(Value::as_bool) == Some(true) {
                        "smart_hover".into()
                    } else {
                        "clickable".into()
                    }
                });
            st.startup_mode = match mode.as_str() {
                "smart_hover" | "passthrough" => mode,
                _ => "clickable".into(),
            };
            st.click_through = st.startup_mode != "clickable";
        }
    }
}

fn pane_url(pane: &str, port: u16) -> Result<tauri::Url, String> {
    format!("http://127.0.0.1:{port}/hud/?pane={pane}").parse()
        .map_err(|e| format!("悬浮窗地址无效：{e}"))
}

fn create_pane_window(app: &AppHandle, pane: &str, layout: u8) -> Result<WebviewWindow, String> {
    let label = pane_label(pane);
    let url = pane_url(pane, tray::hud_port())?;
    let wa = primary_work_area(app);
    let (bounds, init_state, always_on_top, minimized) = {
        let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
        let mem_key = format!("{layout}:{pane}");
        let raw = st
            .bounds_memory
            .get(&mem_key)
            .copied()
            .unwrap_or_else(|| compute_multi_pane_bounds(wa, pane, layout));
        let b = clamp_bounds(raw, wa);
        st.panes.entry(pane.to_string()).or_default();
        (b, state_json_for(&st, pane).to_string(), st.always_on_top, st.minimized)
    };
    let (min_w, min_h) = if minimized { pill_size(pane) } else { pane_min_size(pane) };
    let (w, h) = if minimized {
        pill_size(pane)
    } else {
        (bounds.w.max(min_w), bounds.h.max(min_h))
    };

    let win = WebviewWindowBuilder::new(app, &label, WebviewUrl::External(url))
        .title(format!("实时对局助手 HUD ({pane})"))
        .position(bounds.x, bounds.y)
        .inner_size(w, h)
        .min_inner_size(min_w, min_h)
        .decorations(false)
        .transparent(true)
        .shadow(false)
        .background_color(tauri::window::Color(0, 0, 0, 0))
        .always_on_top(always_on_top)
        .skip_taskbar(true)
        .resizable(!minimized)
        .maximizable(false)
        .data_directory(os::home().join("webview"))
        .additional_browser_args(&startup::browser_args())
        .initialization_script(&build_init_script(&init_state))
        .build()
        .map_err(|e| format!("无法创建内置悬浮窗（{pane}）：{e}"))?;
    let _ = win.show();
    let _ = win.set_always_on_top(always_on_top);
    Ok(win)
}

pub fn apply_layout(app: &AppHandle, next_layout: u8, reload_existing: bool) -> Result<u8, String> {
    let layout = match next_layout {
        2 | 3 => next_layout,
        _ => 1,
    };
    {
        let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
        st.window_layout = layout;
        st.hidden = false;
    }
    let target_panes = layout_panes(layout);

    // 关闭不在新布局中的旧窗格
    for pane in ALL_PANES {
        if !target_panes.contains(&pane) {
            if let Some(w) = app.get_webview_window(&pane_label(pane)) {
                let _ = w.destroy();
            }
            let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
            st.panes.remove(pane);
        }
    }

    let wa = primary_work_area(app);
    for &pane in target_panes {
        let label = pane_label(pane);
        if let Some(existing) = app.get_webview_window(&label) {
            let target = pane_url(pane, tray::hud_port())?;
            // Preserve the running page on ordinary focus. A port change needs a new origin.
            if reload_existing || existing.url().map_or(true, |u| u.origin() != target.origin()) {
                existing.navigate(target).map_err(|e| format!("悬浮窗 {pane} 切换地址失败：{e}"))?;
            }
            let (minimized, always_on_top, bounds) = {
                let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                let mem_key = format!("{layout}:{pane}");
                let raw = st
                    .bounds_memory
                    .get(&mem_key)
                    .copied()
                    .unwrap_or_else(|| compute_multi_pane_bounds(wa, pane, layout));
                (st.minimized, st.always_on_top, clamp_bounds(raw, wa))
            };
            if !minimized {
                let (min_w, min_h) = pane_min_size(pane);
                let _ = existing.set_resizable(true);
                let _ = existing.set_min_size(Some(LogicalSize::new(min_w, min_h)));
                let _ = existing.set_size(LogicalSize::new(bounds.w.max(min_w), bounds.h.max(min_h)));
                let _ = existing.set_position(LogicalPosition::new(bounds.x, bounds.y));
            }
            let _ = existing.unminimize();
            let _ = existing.show();
            let _ = existing.set_always_on_top(always_on_top);
        } else {
            create_pane_window(app, pane, layout)?;
        }
    }

    apply_clickthrough_all(app);
    sync_hover_watchdog(app);
    emit_state_to_windows(app);
    Ok(layout)
}

pub fn set_minimized(app: &AppHandle, minimize: bool) -> bool {
    let wa = primary_work_area(app);
    let panes: Vec<&'static str> = {
        let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
        if st.minimized == minimize {
            return st.minimized;
        }
        st.minimized = minimize;
        layout_panes(st.window_layout).to_vec()
    };

    for pane in panes {
        let Some(win) = app.get_webview_window(&pane_label(pane)) else {
            continue;
        };
        let (pw, ph) = pill_size(pane);
        if minimize {
            let cur = window_logical_bounds(&win).unwrap_or_else(|| compute_multi_pane_bounds(wa, pane, 1));
            {
                let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                let mem_key = format!("{}:{pane}", st.window_layout);
                st.bounds_memory.insert(mem_key, cur);
                st.panes.entry(pane.to_string()).or_default().expanded_bounds = Some(cur);
            }
            let pill_x = (cur.x + cur.w - pw).clamp(wa.x, (wa.x + wa.w - pw - 8.0).max(wa.x));
            let pill_y = cur.y.clamp(wa.y, (wa.y + wa.h - ph - 8.0).max(wa.y));
            let _ = win.set_min_size(Some(LogicalSize::new(pw, ph)));
            let _ = win.set_resizable(false);
            let _ = win.set_size(LogicalSize::new(pw, ph));
            let _ = win.set_position(LogicalPosition::new(pill_x.round(), pill_y.round()));
            let _ = win.set_ignore_cursor_events(false);
        } else {
            let cur_pill = window_logical_bounds(&win);
            let (layout, restore) = {
                let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                let mem_key = format!("{}:{pane}", st.window_layout);
                let b = st
                    .panes
                    .get(pane)
                    .and_then(|p| p.expanded_bounds)
                    .or_else(|| st.bounds_memory.get(&mem_key).copied())
                    .unwrap_or_else(|| compute_multi_pane_bounds(wa, pane, st.window_layout));
                (st.window_layout, b)
            };
            // 如果用户拖动了缩小的轻量胶囊，展开时顺着胶囊的新位置贴边展开，体验更跟手
            let target = if let Some(pill_b) = cur_pill {
                clamp_bounds(
                    RectF {
                        x: pill_b.x + pill_b.w - restore.w,
                        y: pill_b.y,
                        w: restore.w,
                        h: restore.h,
                    },
                    wa,
                )
            } else {
                clamp_bounds(restore, wa)
            };
            let (min_w, min_h) = pane_min_size(pane);
            let _ = win.set_resizable(true);
            let _ = win.set_min_size(Some(LogicalSize::new(min_w, min_h)));
            let _ = win.set_size(LogicalSize::new(target.w.max(min_w), target.h.max(min_h)));
            let _ = win.set_position(LogicalPosition::new(target.x, target.y));
            let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
            st.bounds_memory.insert(format!("{layout}:{pane}"), target);
        }
    }

    apply_clickthrough_all(app);
    sync_hover_watchdog(app);
    emit_state_to_windows(app);
    minimize
}

pub fn reset_bounds(app: &AppHandle) {
    let wa = primary_work_area(app);
    let (layout, panes) = {
        let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
        st.minimized = false;
        let l = st.window_layout;
        for &p in layout_panes(l) {
            st.bounds_memory.remove(&format!("{l}:{p}"));
            if let Some(pr) = st.panes.get_mut(p) {
                pr.expanded_bounds = None;
            }
        }
        (l, layout_panes(l).to_vec())
    };
    for pane in panes {
        if let Some(win) = app.get_webview_window(&pane_label(pane)) {
            let (min_w, min_h) = pane_min_size(pane);
            let b = clamp_bounds(compute_multi_pane_bounds(wa, pane, layout), wa);
            let _ = win.set_resizable(true);
            let _ = win.set_min_size(Some(LogicalSize::new(min_w, min_h)));
            let _ = win.set_size(LogicalSize::new(b.w.max(min_w), b.h.max(min_h)));
            let _ = win.set_position(LogicalPosition::new(b.x, b.y));
        }
    }
    apply_clickthrough_all(app);
    sync_hover_watchdog(app);
    emit_state_to_windows(app);
}

pub fn hide_all(app: &AppHandle) -> bool {
    {
        let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
        st.hidden = true;
    }
    for pane in ALL_PANES {
        if let Some(w) = app.get_webview_window(&pane_label(pane)) {
            let _ = w.hide();
        }
    }
    emit_state_to_windows(app);
    let _ = app.emit("hud-state", tray::hud_state_with_app(Some(app)));
    tray::refresh(app);
    true
}

pub fn show_all(app: &AppHandle) -> bool {
    let was_min = {
        let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
        st.hidden = false;
        st.always_on_top = true;
        st.minimized
    };
    if was_min {
        set_minimized(app, false);
    }
    let panes: Vec<&'static str> = {
        let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
        layout_panes(st.window_layout).to_vec()
    };
    let mut focused = false;
    for pane in panes {
        if let Some(w) = app.get_webview_window(&pane_label(pane)) {
            let _ = w.unminimize();
            let _ = w.show();
            let _ = w.set_always_on_top(true);
            if !focused {
                let _ = w.set_focus();
                focused = true;
            }
        }
    }
    apply_clickthrough_all(app);
    sync_hover_watchdog(app);
    emit_state_to_windows(app);
    let _ = app.emit("hud-state", tray::hud_state_with_app(Some(app)));
    tray::refresh(app);
    true
}

pub fn close_all(app: &AppHandle) -> bool {
    let mut closed = false;
    for pane in ALL_PANES {
        if let Some(w) = app.get_webview_window(&pane_label(pane)) {
            closed = true;
            let _ = w.destroy();
        }
    }
    // 兼容旧版单一 label="hud"
    if let Some(w) = app.get_webview_window("hud") {
        closed = true;
        let _ = w.destroy();
    }
    {
        let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
        st.panes.clear();
        st.minimized = false;
        st.hidden = false;
    }
    closed
}

pub fn is_open(app: Option<&AppHandle>) -> bool {
    let Some(a) = app else { return false };
    ALL_PANES.iter().any(|p| {
        a.get_webview_window(&pane_label(p))
            .is_some_and(|w| w.is_visible().unwrap_or(false))
    })
}

#[cfg(test)]
pub fn debug_state() -> Value {
    let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    state_json_for(&st, "all")
}

pub fn open(app: &AppHandle, reload_existing: bool) -> Result<Value, String> {
    let any_exists = ALL_PANES
        .iter()
        .any(|p| app.get_webview_window(&pane_label(p)).is_some());
    if !any_exists {
        load_prefs_into_state();
    }
    let layout = { STATE.lock().unwrap_or_else(|e| e.into_inner()).window_layout };
    let was_hidden = { STATE.lock().unwrap_or_else(|e| e.into_inner()).hidden };
    if any_exists {
        if was_hidden {
            show_all(app);
        }
        apply_layout(app, layout, reload_existing)?;
        if let Some(first) = layout_panes(layout).first().and_then(|p| app.get_webview_window(&pane_label(p))) {
            let _ = first.set_focus();
        }
        let visible = layout_panes(layout).len();
        let _ = app.emit("hud-state", tray::hud_state_with_app(Some(app)));
        tray::refresh(app);
        return Ok(json!({
            "action": "focused",
            "window_mode": "native",
            "running": true,
            "visible_windows": visible,
            "backend_port": tray::hud_port(),
        }));
    }

    apply_layout(app, layout, false)?;
    if let Some(first) = layout_panes(layout).first().and_then(|p| app.get_webview_window(&pane_label(p))) {
        let _ = first.set_focus();
    }
    let visible = layout_panes(layout).len();
    let _ = app.emit("hud-state", tray::hud_state_with_app(Some(app)));
    tray::refresh(app);
    Ok(json!({
        "action": "launched",
        "window_mode": "native",
        "running": true,
        "visible_windows": visible,
        "backend_port": tray::hud_port(),
    }))
}

pub fn op(app: &AppHandle, window: &WebviewWindow, op: &str, value: Value) -> Result<Value, String> {
    let pane = label_to_pane(window.label()).to_string();
    match op {
        "get_state" => {
            let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
            Ok(state_json_for(&st, &pane))
        }
        "start_drag" => {
            let _ = window.set_ignore_cursor_events(false);
            let _ = window.start_dragging();
            Ok(json!(true))
        }
        "end_drag" => {
            if let Some(b) = window_logical_bounds(window) {
                let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                if !st.minimized {
                    let key = format!("{}:{pane}", st.window_layout);
                    st.bounds_memory.insert(key, b);
                }
            }
            apply_clickthrough_all(app);
            Ok(json!(true))
        }
        "set_minimized" => {
            let v = value.as_bool().unwrap_or(false);
            Ok(json!(set_minimized(app, v)))
        }
        "hide" => Ok(json!(hide_all(app))),
        "show" => Ok(json!(show_all(app))),
        "quit" => {
            let _ = tray::close_hud(app);
            Ok(json!(true))
        }
        "set_window_layout" => {
            let l = value.as_u64().unwrap_or(1) as u8;
            let applied = apply_layout(app, l, false)?;
            Ok(json!(applied))
        }
        "reset_bounds" => {
            reset_bounds(app);
            Ok(json!(true))
        }
        "set_topmost" => {
            let enabled = value.as_bool().unwrap_or(true);
            {
                let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                st.always_on_top = enabled;
            }
            for p in ALL_PANES {
                if let Some(w) = app.get_webview_window(&pane_label(p)) {
                    let _ = w.set_always_on_top(enabled);
                }
            }
            emit_state_to_windows(app);
            Ok(json!(enabled))
        }
        "set_opacity" => {
            let raw = value.as_f64().unwrap_or(0.92).clamp(0.25, 1.0);
            let rounded = (raw * 100.0).round() / 100.0;
            {
                let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                st.opacity = rounded;
            }
            emit_state_to_windows(app);
            Ok(json!(rounded))
        }
        "set_clickthrough" => {
            let ignore = value.as_bool().unwrap_or(false);
            {
                let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                st.click_through = ignore;
                st.startup_mode = if ignore {
                    if st.startup_mode == "passthrough" {
                        "passthrough".into()
                    } else {
                        "smart_hover".into()
                    }
                } else {
                    "clickable".into()
                };
                if !ignore {
                    for pr in st.panes.values_mut() {
                        pr.hover_interactive = false;
                        pr.hover_heartbeat_ms = 0;
                    }
                }
            }
            apply_clickthrough_all(app);
            sync_hover_watchdog(app);
            emit_state_to_windows(app);
            Ok(json!(ignore))
        }
        "set_startup_mode" => {
            let mode = match value.as_str() {
                Some("smart_hover") => "smart_hover",
                Some("passthrough") => "passthrough",
                _ => "clickable",
            };
            {
                let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                st.startup_mode = mode.into();
                st.click_through = mode != "clickable";
                if !st.click_through || mode == "passthrough" {
                    for pr in st.panes.values_mut() {
                        pr.hover_interactive = false;
                        pr.hover_heartbeat_ms = 0;
                    }
                }
            }
            apply_clickthrough_all(app);
            sync_hover_watchdog(app);
            emit_state_to_windows(app);
            Ok(json!(mode))
        }
        "hover_interactive" => {
            let hovering = value.as_bool().unwrap_or(false);
            {
                let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                let entry = st.panes.entry(pane.clone()).or_default();
                entry.dom_hover = hovering;
                entry.hover_heartbeat_ms = if hovering { os::now_ms() } else { 0 };
                entry.hover_interactive = hovering;
                apply_clickthrough_win(window, &st, &pane);
            }
            sync_hover_watchdog(app);
            Ok(json!(hovering))
        }
        "set_interactive_rects" => {
            if let Some(arr) = value.as_array() {
                let rects: Vec<RectF> = arr
                    .iter()
                    .filter_map(|r| {
                        Some(RectF {
                            x: r.get("x")?.as_f64()?,
                            y: r.get("y")?.as_f64()?,
                            w: r.get("w")?.as_f64()?,
                            h: r.get("h")?.as_f64()?,
                        })
                    })
                    .collect();
                let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                st.panes.entry(pane).or_default().interactive_rects = rects;
            }
            sync_hover_watchdog(app);
            Ok(json!(true))
        }
        "popup_open" => {
            let open = value.as_bool().unwrap_or(false);
            {
                let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
                if open {
                    st.native_popup_until_ms = os::now_ms() + 8000;
                    let entry = st.panes.entry(pane.clone()).or_default();
                    entry.hover_interactive = true;
                    entry.hover_heartbeat_ms = os::now_ms();
                    apply_clickthrough_win(window, &st, &pane);
                } else {
                    st.native_popup_until_ms = 0;
                }
            }
            if !open {
                apply_clickthrough_all(app);
            }
            sync_hover_watchdog(app);
            Ok(json!(open))
        }
        _ => Err(format!("不支持的悬浮窗操作：{op}")),
    }
}
