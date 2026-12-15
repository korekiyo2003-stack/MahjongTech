//! 系统托盘（右下角状态栏）与 HUD 悬浮窗启停控制，直接移植自开发端逻辑。
use super::{chain, login};
use serde_json::{json, Value};
use std::{
    os::windows::process::CommandExt,
    path::PathBuf,
    process::{Command, Stdio},
    sync::Mutex,
    thread,
    time::{Duration, Instant},
};
use tauri::{
    image::Image,
    menu::{IsMenuItem, Menu, MenuItem, PredefinedMenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Emitter, Manager, Wry,
};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const HUD_URL: &str = "http://127.0.0.1:8780/hud/";
const HUD_IMAGE: &str = "RiichiHudOverlay.exe";
const HUD_TITLE_MATCH: &str = "实时对局助手";
const TRAY_SIZES: &[u32] = &[16, 20, 24, 28, 32, 40, 48];

macro_rules! tray_pngs {
    ($($lv:literal),+; $($sz:literal),+) => {
        fn tray_png(level: &str, size: u32) -> Option<&'static [u8]> {
            tray_pngs!(@arms level, size, [$($lv),*], [$($sz),*])
        }
    };
    (@arms $level:ident, $size:ident, [$($lv:literal),*], $szs:tt) => {
        match $level {
            $($lv => tray_pngs!(@sizes $size, $lv, $szs),)*
            _ => None,
        }
    };
    (@sizes $size:ident, $lv:literal, [$($sz:literal),*]) => {
        match $size {
            $($sz => Some(include_bytes!(concat!("../icons/tray/", $lv, "-", stringify!($sz), ".png")) as &'static [u8]),)*
            _ => None,
        }
    };
}
tray_pngs!("ok", "partial", "busy", "down"; 16, 20, 24, 28, 32, 40, 48);

#[repr(C)]
#[derive(Default)]
struct WinRect {
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
}

#[link(name = "user32")]
extern "system" {
    fn GetDpiForSystem() -> u32;
    fn GetSystemMetricsForDpi(index: i32, dpi: u32) -> i32;
    fn EnumWindows(cb: unsafe extern "system" fn(isize, isize) -> i32, lparam: isize) -> i32;
    fn GetWindowThreadProcessId(hwnd: isize, pid: *mut u32) -> u32;
    fn GetWindowTextW(hwnd: isize, buf: *mut u16, max_count: i32) -> i32;
    fn IsWindow(hwnd: isize) -> i32;
    fn IsWindowVisible(hwnd: isize) -> i32;
    fn IsIconic(hwnd: isize) -> i32;
    fn GetWindowRect(hwnd: isize, rect: *mut WinRect) -> i32;
    fn ShowWindow(hwnd: isize, cmd: i32) -> i32;
    fn SetWindowPos(hwnd: isize, after: isize, x: i32, y: i32, cx: i32, cy: i32, flags: u32) -> i32;
    fn SetForegroundWindow(hwnd: isize) -> i32;
    fn AllowSetForegroundWindow(pid: u32) -> i32;
}

#[link(name = "kernel32")]
extern "system" {
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> isize;
    fn CloseHandle(handle: isize) -> i32;
    fn GetExitCodeProcess(handle: isize, code: *mut u32) -> i32;
}

const SM_CXSMICON: i32 = 49;
const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;
const STILL_ACTIVE: u32 = 259;

struct TrayItems {
    relay_line: MenuItem<Wry>,
    game_line: MenuItem<Wry>,
    hud_line: MenuItem<Wry>,
    open_hud: MenuItem<Wry>,
    close_hud: MenuItem<Wry>,
}

static TRAY: Mutex<Option<TrayItems>> = Mutex::new(None);
static TRAY_LEVEL: Mutex<String> = Mutex::new(String::new());
static HUD_PID: Mutex<Option<u32>> = Mutex::new(None);

fn hidden_cmd(exe: impl AsRef<std::ffi::OsStr>) -> Command {
    let mut c = Command::new(exe);
    c.creation_flags(CREATE_NO_WINDOW).stdin(Stdio::null());
    c
}

fn pid_alive(pid: u32) -> bool {
    if pid == 0 {
        return false;
    }
    unsafe {
        let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if h == 0 {
            return false;
        }
        let mut code: u32 = 0;
        let ok = GetExitCodeProcess(h, &mut code) != 0 && code == STILL_ACTIVE;
        CloseHandle(h);
        ok
    }
}

fn tray_px() -> u32 {
    let px = unsafe { GetSystemMetricsForDpi(SM_CXSMICON, GetDpiForSystem()) };
    if px > 0 { px as u32 } else { 16 }
}

fn tray_image(level: &str) -> Option<Image<'static>> {
    let level = match level {
        "ok" | "partial" | "busy" => level,
        _ => "down",
    };
    let want = tray_px();
    let size = TRAY_SIZES.iter().copied().find(|&s| s >= want).unwrap_or(*TRAY_SIZES.last().unwrap());
    let bytes = tray_png(level, size)?;
    Image::from_bytes(bytes).ok()
}

pub fn show_main(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.unminimize();
        let _ = w.show();
        let _ = w.set_focus();
    }
}

fn tray_toggle(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        if w.is_visible().unwrap_or(false) && !w.is_minimized().unwrap_or(false) {
            let _ = w.hide();
        } else {
            show_main(app);
        }
    }
}

fn hud_exe() -> PathBuf {
    if let Some(env_path) = std::env::var_os("RIICHI_HUD_EXE") {
        let p = PathBuf::from(env_path);
        if p.exists() {
            return p;
        }
    }
    if let Ok(cur) = std::env::current_exe() {
        if let Some(dir) = cur.parent() {
            let near = dir.join(HUD_IMAGE);
            if near.exists() {
                return near;
            }
            let sub = dir.join("hud").join(HUD_IMAGE);
            if sub.exists() {
                return sub;
            }
        }
    }
    let home_hud = super::os::home().join("hud").join(HUD_IMAGE);
    if home_hud.exists() {
        return home_hud;
    }
    PathBuf::from(r"D:\AImajon\hud-shell\release\RiichiHudOverlay-win32-x64\RiichiHudOverlay.exe")
}

fn hud_shell_dir() -> PathBuf {
    PathBuf::from(r"D:\AImajon\hud-shell")
}

fn electron_fallback_exe() -> PathBuf {
    PathBuf::from(r"D:\AImajon\RIICHI-LIVE-COMPANION\node_modules\electron\dist\electron.exe")
}

struct HudEnumState {
    pids: Vec<u32>,
    matched: usize,
    visible: usize,
    bring_to_front: bool,
}

unsafe extern "system" fn enum_hud_cb(hwnd: isize, lparam: isize) -> i32 {
    let data = &mut *(lparam as *mut HudEnumState);
    if IsWindow(hwnd) == 0 {
        return 1;
    }
    let mut pid: u32 = 0;
    GetWindowThreadProcessId(hwnd, &mut pid);
    if pid == 0 || !data.pids.contains(&pid) {
        return 1;
    }
    let mut buf = [0u16; 256];
    let len = GetWindowTextW(hwnd, buf.as_mut_ptr(), buf.len() as i32);
    if len <= 0 {
        return 1;
    }
    let title = String::from_utf16_lossy(&buf[..len as usize]);
    if !title.contains(HUD_TITLE_MATCH) && !title.contains("HUD") {
        return 1;
    }
    data.matched += 1;
    if data.bring_to_front {
        if IsIconic(hwnd) != 0 {
            ShowWindow(hwnd, 9); // SW_RESTORE
        } else if IsWindowVisible(hwnd) == 0 {
            ShowWindow(hwnd, 5); // SW_SHOW
        }
        SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040);
        SetForegroundWindow(hwnd);
    }
    let mut rc = WinRect::default();
    let has_rect = GetWindowRect(hwnd, &mut rc) != 0 && (rc.right - rc.left) >= 40 && (rc.bottom - rc.top) >= 40;
    if IsWindowVisible(hwnd) != 0 && IsIconic(hwnd) == 0 && has_rect {
        data.visible += 1;
    }
    1
}

pub fn hud_pids() -> Vec<u32> {
    let mut pids = Vec::new();
    let out = hidden_cmd("tasklist")
        .args(["/FI", &format!("IMAGENAME eq {HUD_IMAGE}"), "/FO", "CSV", "/NH"])
        .output();
    if let Ok(o) = out {
        let text = String::from_utf8_lossy(&o.stdout);
        let want = format!("\"{}\"", HUD_IMAGE.to_lowercase());
        for line in text.lines() {
            let mut cols = line.split(',');
            if cols.next().map(|c| c.trim().to_lowercase()) == Some(want.clone()) {
                if let Some(pid) = cols.next().and_then(|p| p.trim().trim_matches('"').parse::<u32>().ok()) {
                    if pid_alive(pid) && !pids.contains(&pid) {
                        pids.push(pid);
                    }
                }
            }
        }
    }
    if let Ok(g) = HUD_PID.lock() {
        if let Some(tracked) = *g {
            if pid_alive(tracked) && !pids.contains(&tracked) {
                pids.push(tracked);
            }
        }
    }
    pids
}

fn inspect_hud_windows(pids: &[u32], bring_to_front: bool) -> (usize, usize) {
    if pids.is_empty() {
        return (0, 0);
    }
    let mut state = HudEnumState {
        pids: pids.to_vec(),
        matched: 0,
        visible: 0,
        bring_to_front,
    };
    unsafe {
        if bring_to_front {
            AllowSetForegroundWindow(0xFFFF_FFFF);
        }
        EnumWindows(enum_hud_cb, &mut state as *mut HudEnumState as isize);
    }
    (state.matched, state.visible)
}

fn spawn_hud_process(reload: bool) -> Result<std::process::Child, String> {
    let url_arg = format!("--url={HUD_URL}");
    let mut args = vec!["--no-tray", url_arg.as_str()];
    if reload {
        args.push("--reload");
    }
    let exe = hud_exe();
    if exe.exists() {
        Command::new(&exe)
            .args(&args)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| format!("启动 HUD 悬浮窗失败（{}）：{e}", exe.display()))
    } else {
        let elec = electron_fallback_exe();
        let shell_dir = hud_shell_dir();
        if !elec.exists() || !shell_dir.exists() {
            return Err(format!("找不到 HUD 悬浮窗程序：{}", exe.display()));
        }
        hidden_cmd(&elec)
            .arg(&shell_dir)
            .args(&args)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| format!("启动 HUD Electron 壳失败：{e}"))
    }
}

pub fn hud_state() -> Value {
    let pids = hud_pids();
    json!({
        "running": !pids.is_empty(),
        "pids": pids,
    })
}

pub fn open_hud(app: &AppHandle, reload_existing: bool) -> Result<Value, String> {
    let pids = hud_pids();
    if !pids.is_empty() {
        let (matched, mut visible) = inspect_hud_windows(&pids, true);
        if matched > 0 {
            if let Ok(mut sig_child) = spawn_hud_process(reload_existing || visible == 0) {
                let sig_t0 = Instant::now();
                while sig_t0.elapsed() < Duration::from_millis(900) {
                    if let Ok(Some(_)) = sig_child.try_wait() {
                        break;
                    }
                    thread::sleep(Duration::from_millis(60));
                }
                thread::spawn(move || {
                    let _ = sig_child.wait();
                });
            }
            let t0 = Instant::now();
            while t0.elapsed() < Duration::from_millis(2400) {
                let cur = hud_pids();
                let (_m, v) = inspect_hud_windows(&cur, true);
                visible = v;
                if visible > 0 {
                    break;
                }
                thread::sleep(Duration::from_millis(200));
            }
            if visible > 0 {
                let cur = hud_pids();
                let _ = app.emit("hud-state", json!({"running": true, "pids": cur}));
                refresh(app);
                return Ok(json!({
                    "action": "focused",
                    "reloaded": reload_existing,
                    "running": true,
                    "pids": cur,
                    "focused_windows": matched,
                    "visible_windows": visible,
                }));
            }
        }
        // 进程存在但无可见窗口：强杀后重新干净拉起
        close_hud(app);
        thread::sleep(Duration::from_millis(300));
    }

    let mut child = spawn_hud_process(false)?;
    let pid = child.id();
    if let Ok(mut g) = HUD_PID.lock() {
        *g = Some(pid);
    }
    thread::spawn(move || {
        let _ = child.wait();
    });

    let mut visible = 0usize;
    let t0 = Instant::now();
    while t0.elapsed() < Duration::from_millis(5000) {
        let cur = hud_pids();
        let (_m, v) = inspect_hud_windows(&cur, true);
        visible = v;
        if visible > 0 {
            break;
        }
        thread::sleep(Duration::from_millis(200));
    }

    let cur = hud_pids();
    let _ = app.emit("hud-state", json!({"running": !cur.is_empty(), "pids": cur}));
    refresh(app);
    Ok(json!({
        "action": "launched",
        "running": !cur.is_empty(),
        "pid": pid,
        "visible_windows": visible,
    }))
}

pub fn close_hud(app: &AppHandle) -> bool {
    let pids = hud_pids();
    let was_running = !pids.is_empty();
    for pid in pids {
        let _ = hidden_cmd("taskkill")
            .args(["/F", "/T", "/PID", &pid.to_string()])
            .output();
    }
    if let Ok(mut g) = HUD_PID.lock() {
        *g = None;
    }
    let _ = app.emit("hud-state", json!({"running": false, "pids": []}));
    refresh(app);
    was_running
}

pub fn refresh(app: &AppHandle) {
    let handles = {
        let g = TRAY.lock().unwrap_or_else(|e| e.into_inner());
        g.as_ref().map(|t| {
            (
                t.relay_line.clone(),
                t.game_line.clone(),
                t.hud_line.clone(),
                t.open_hud.clone(),
                t.close_hud.clone(),
            )
        })
    };
    let Some((relay_line, game_line, hud_line, open_hud_item, close_hud_item)) = handles else {
        return;
    };

    let st = chain::status();
    let busy = chain::busy();
    let relay_running = chain::relay_running();
    let game_running = st["services"]
        .as_array()
        .and_then(|a| a.iter().find(|s| s["id"] == "game"))
        .and_then(|s| s["status"].as_str())
        == Some("running");
    let hud_up = !hud_pids().is_empty();

    let _ = relay_line.set_text(format!("皮肤中继 · {}", if relay_running { "运行中" } else { "未启动" }));
    let _ = game_line.set_text(format!("雀魂客户端 · {}", if game_running { "运行中" } else { "未启动" }));
    let _ = hud_line.set_text(format!("HUD 悬浮窗 · {}", if hud_up { "运行中" } else { "未启动" }));
    let _ = open_hud_item.set_text(if hud_up { "置顶 HUD 悬浮窗（运行中）" } else { "打开 HUD 悬浮窗" });
    let _ = close_hud_item.set_enabled(hud_up);

    let level = if busy {
        "busy"
    } else if relay_running && game_running {
        "ok"
    } else if relay_running || hud_up || game_running {
        "partial"
    } else {
        "down"
    };
    let tip = format!(
        "麻将科技 · 消费端\n中继{}  雀魂{}  HUD{}",
        if relay_running { "✓" } else { "✗" },
        if game_running { "✓" } else { "✗" },
        if hud_up { "✓" } else { "✗" },
    );
    let changed = {
        let mut last = TRAY_LEVEL.lock().unwrap_or_else(|e| e.into_inner());
        let c = *last != level;
        *last = level.to_string();
        c
    };
    if let Some(tray) = app.tray_by_id("main") {
        let _ = tray.set_tooltip(Some(tip));
        if changed {
            if let Some(img) = tray_image(level) {
                let _ = tray.set_icon(Some(img));
            }
        }
    }
}

pub fn build(app: &AppHandle) -> tauri::Result<()> {
    let relay_line = MenuItem::with_id(app, "line-relay", "皮肤中继 · 检查中…", false, None::<&str>)?;
    let game_line = MenuItem::with_id(app, "line-game", "雀魂客户端 · 检查中…", false, None::<&str>)?;
    let hud_line = MenuItem::with_id(app, "line-hud", "HUD 悬浮窗 · 检查中…", false, None::<&str>)?;
    let sep1 = PredefinedMenuItem::separator(app)?;
    let sep2 = PredefinedMenuItem::separator(app)?;
    let up = MenuItem::with_id(app, "up", "全部启动", true, None::<&str>)?;
    let down = MenuItem::with_id(app, "down", "全部停止", true, None::<&str>)?;
    let open = MenuItem::with_id(app, "open", "打开面板", true, None::<&str>)?;
    let open_hud_item = MenuItem::with_id(app, "open-hud", "打开 HUD 悬浮窗", true, None::<&str>)?;
    let close_hud_item = MenuItem::with_id(app, "close-hud", "关闭 HUD 悬浮窗", false, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;

    let refs: Vec<&dyn IsMenuItem<Wry>> = vec![
        &relay_line,
        &game_line,
        &hud_line,
        &sep1,
        &up,
        &down,
        &open,
        &open_hud_item,
        &close_hud_item,
        &sep2,
        &quit,
    ];
    let menu = Menu::with_items(app, &refs)?;

    TrayIconBuilder::with_id("main")
        .icon(tray_image("down").expect("tray icon"))
        .tooltip("麻将科技 · 消费端")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, e| match e.id().as_ref() {
            "up" => {
                if !login::active() {
                    show_main(app);
                    let _ = app.emit("toast", json!({"kind": "error", "text": "请先登录后再启动服务"}));
                    return;
                }
                if let Err(err) = chain::run(app.clone(), "up", None) {
                    let _ = app.emit("toast", json!({"kind": "error", "text": err}));
                }
                refresh(app);
            }
            "down" => {
                if let Err(err) = chain::run(app.clone(), "down", None) {
                    let _ = app.emit("toast", json!({"kind": "error", "text": err}));
                }
                refresh(app);
            }
            "open" => show_main(app),
            "open-hud" => {
                if !login::active() {
                    show_main(app);
                    let _ = app.emit("toast", json!({"kind": "error", "text": "请先登录后再打开 HUD"}));
                    return;
                }
                let app2 = app.clone();
                thread::spawn(move || match open_hud(&app2, false) {
                    Ok(_) => {}
                    Err(err) => {
                        let _ = app2.emit("toast", json!({"kind": "error", "text": err}));
                    }
                });
            }
            "close-hud" => {
                let app2 = app.clone();
                thread::spawn(move || {
                    close_hud(&app2);
                });
            }
            "quit" => {
                chain::stop();
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, e| {
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = e {
                tray_toggle(tray.app_handle());
            }
        })
        .build(app)?;

    *TRAY.lock().unwrap_or_else(|e| e.into_inner()) = Some(TrayItems {
        relay_line,
        game_line,
        hud_line,
        open_hud: open_hud_item,
        close_hud: close_hud_item,
    });
    *TRAY_LEVEL.lock().unwrap_or_else(|e| e.into_inner()) = "down".into();
    let app2 = app.clone();
    thread::spawn(move || refresh(&app2));
    Ok(())
}
