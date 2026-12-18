//! 系统托盘（右下角状态栏）与悬浮窗（HUD）启停控制。
//! 修复 P0-01/P0-02/P0-04/P1-05/P1-07/P1-09/P2-02：
//! - 统一使用麻将科技自有 Python 3.12 沙盒与解包后的 consumer-runtime（零 D 盘硬编码）。
//! - 无独立 Electron 壳时自动使用内置 Tauri WebView2 置顶悬浮窗加载 /hud/，单文件也能完整打开悬浮窗。
//! - 严格核对 /api/health 产品身份（service == "riichi-consumer-app"），端口被其他软件占用时自动换端口、不杀外部进程。
//! - 仅记录并回收本程序拉起的子进程句柄，统一所有退出入口。
use super::{cert, chain, hud_window, login, os, runtime, settings};
use serde_json::{json, Value};
use std::{
    fs,
    io::{Read, Write},
    net::{SocketAddrV4, TcpStream},
    os::windows::process::CommandExt,
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, AtomicU16, Ordering},
        Mutex,
    },
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tauri::{
    image::Image,
    menu::{IsMenuItem, Menu, MenuItem, PredefinedMenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Emitter, Manager, Wry,
};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const HUD_IMAGE: &str = "RiichiHudOverlay.exe";
const HUD_TITLE_MATCH: &str = "实时对局助手";
const HUD_SERVICE_ID: &str = "riichi-consumer-app";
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
static HUD_PORT: AtomicU16 = AtomicU16::new(8780);
static BACKEND_CHILD: Mutex<Option<Child>> = Mutex::new(None);
static EXITING: AtomicBool = AtomicBool::new(false);

pub fn hud_port() -> u16 {
    HUD_PORT.load(Ordering::Relaxed)
}

#[cfg(test)]
pub fn set_hud_port(port: u16) {
    HUD_PORT.store(port, Ordering::Relaxed);
}

pub fn is_exiting() -> bool {
    EXITING.load(Ordering::Relaxed)
}

fn hud_url() -> String {
    format!("http://127.0.0.1:{}/hud/", hud_port())
}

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

fn hud_exe() -> Option<PathBuf> {
    if let Some(env_path) = std::env::var_os("RIICHI_HUD_EXE") {
        let p = PathBuf::from(env_path);
        if p.is_file() {
            return Some(p);
        }
    }
    if let Ok(cur) = std::env::current_exe() {
        if let Some(dir) = cur.parent() {
            for cand in [dir.join(HUD_IMAGE), dir.join("hud").join(HUD_IMAGE)] {
                if cand.is_file() {
                    return Some(cand);
                }
            }
        }
    }
    let home_hud = os::home().join("hud").join(HUD_IMAGE);
    if home_hud.is_file() {
        return Some(home_hud);
    }
    None
}

/// 查找悬浮窗后端目录：优先使用 app.bin 解包后的自有目录，其次是 exe 同级 consumer-runtime，不依赖任何 D 盘硬编码。
pub fn find_consumer_runtime_dir() -> Option<PathBuf> {
    let mut cands = Vec::new();
    if let Some(env_dir) = std::env::var_os("MAHJONGTECH_CONSUMER_RUNTIME") {
        cands.push(PathBuf::from(env_dir));
    }
    cands.push(runtime::scripts_dir().join("consumer-runtime"));
    if let Ok(cur) = std::env::current_exe() {
        if let Some(dir) = cur.parent() {
            cands.push(dir.join("consumer-runtime"));
            if let Some(parent) = dir.parent() {
                cands.push(parent.join("consumer-runtime"));
            }
        }
    }
    cands.into_iter().find(|d| d.join("backend").join("server.py").is_file())
}

/// 查找悬浮窗后端使用的 Python：优先使用麻将科技自有 Python 3.12 沙盒，其次是环境变量或局部虚拟环境。
pub fn find_backend_python() -> Option<PathBuf> {
    let mut cands = vec![runtime::python_exe()];
    if let Some(env_py) = std::env::var_os("MAHJONGTECH_PYTHON") {
        cands.push(PathBuf::from(env_py));
    }
    if let Some(rt_dir) = find_consumer_runtime_dir() {
        cands.push(rt_dir.join(".venv").join("Scripts").join("python.exe"));
    }
    cands.into_iter().find(|p| p.is_file())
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
    let url_arg = format!("--url={}", hud_url());
    let mut args = vec!["--no-tray", url_arg.as_str()];
    if reload {
        args.push("--reload");
    }
    let exe = hud_exe().ok_or_else(|| "未找到独立悬浮窗程序，将改用内置悬浮窗".to_string())?;
    Command::new(&exe)
        .args(&args)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| format!("启动悬浮窗程序失败（{}）：{e}", exe.display()))
}

/// 核对指定端口上的健康接口是否真正属于本产品（避免其他程序占了 8780 被误判绿灯，修复 P1-07）。
pub fn probe_backend_health(port: u16) -> Option<Value> {
    let v = local_http_json_on(port, "GET", "/api/health", None).ok()?;
    let ok = v.get("status").and_then(Value::as_str) == Some("ok");
    let svc = v.get("service").and_then(Value::as_str) == Some(HUD_SERVICE_ID);
    (ok && svc).then_some(v)
}

fn native_hud_open(app: Option<&AppHandle>) -> bool {
    hud_window::is_open(app)
}

pub fn hud_state_with_app(app: Option<&AppHandle>) -> Value {
    let pids = hud_pids();
    let port = hud_port();
    let health = probe_backend_health(port);
    let backend_running = health.is_some();
    let port_conflict = !backend_running && port_listening(port);
    let mortal_running = port_listening(8790);
    let native_open = native_hud_open(app);
    let running = !pids.is_empty() || native_open;
    let owner = if port_conflict {
        os::listener(port).map(|(pid, name)| json!({"pid": pid, "name": name}))
    } else {
        None
    };
    json!({
        "running": running,
        "window_mode": if native_open { "native" } else if !pids.is_empty() { "overlay" } else { "none" },
        "pids": pids,
        "backend_port": port,
        "backend_running": backend_running,
        "backend_health": health,
        "port_conflict": port_conflict,
        "port_owner": owner,
        "mortal_running": mortal_running,
    })
}

static BACKEND_BOOT_LOCK: Mutex<()> = Mutex::new(());
static BACKEND_OWNED: AtomicBool = AtomicBool::new(false);

fn port_listening(port: u16) -> bool {
    let addr = SocketAddrV4::new(std::net::Ipv4Addr::LOCALHOST, port);
    TcpStream::connect_timeout(&addr.into(), Duration::from_millis(300)).is_ok()
}

/// 同步当前实际使用的皮肤中继端口给悬浮窗后端，修复 P1-07（绝不强制切换真实点击模式，修复 P0-03）。
pub fn sync_relay_port_to_backend() {
    let port = hud_port();
    let relay_port = settings::get().port;
    let _ = local_http_json_on(
        port,
        "POST",
        "/api/majsoul/connect",
        Some(&json!({ "host": "127.0.0.1", "port": relay_port })),
    );
}

/// 确保本地悬浮窗后端就绪，完全基于麻将科技自有 Python 3.12 沙盒与 consumer-runtime，不依赖开发端和 D 盘路径。
pub fn ensure_hud_backend() -> Result<bool, String> {
    if is_exiting() {
        return Err("程序正在退出".into());
    }
    let cur_port = hud_port();
    if probe_backend_health(cur_port).is_some() {
        sync_relay_port_to_backend();
        return Ok(false);
    }
    let _guard = BACKEND_BOOT_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    if is_exiting() {
        return Err("程序正在退出".into());
    }
    let cur_port = hud_port();
    if probe_backend_health(cur_port).is_some() {
        sync_relay_port_to_backend();
        return Ok(false);
    }

    // 自动自愈：若 Python 沙盒、悬浮窗依赖或脚本尚未装齐，直接自动下载部署缺失环境后再启动，绝不只甩报错
    if !runtime::python_exe().is_file() || !runtime::ready() || find_consumer_runtime_dir().is_none() {
        runtime::log("chain.log", "ensure_hud_backend | 检测到运行环境未齐，正在自动下载并部署缺失组件");
        if let Err(e) = runtime::install_target(None, false) {
            return Err(format!("自动部署悬浮窗所需环境失败：{e}。请前往「环境管理中心」点击「一键维修异常环境」。"));
        }
    }
    if login::key().is_some() {
        let _ = runtime::unpack();
    }

    let py = find_backend_python().ok_or_else(|| {
        "悬浮窗所需的 Python 3.12 运行环境部署失败。请前往「环境管理中心」点击「一键维修异常环境」。".to_string()
    })?;
    let consumer_dir = find_consumer_runtime_dir().ok_or_else(|| {
        "悬浮窗后端脚本未就绪。请前往「环境管理中心」点击「一键维修异常环境」重新放置脚本。".to_string()
    })?;

    // 如果当前端口被其他程序占用，自动选择一个空闲端口，绝不强制结束外部程序（P0-04 & P1-07）
    let mut target_port = cur_port;
    if port_listening(target_port) && probe_backend_health(target_port).is_none() {
        if let Some(free) = (8780u16..=8810u16).find(|p| !port_listening(*p)) {
            runtime::log(
                "chain.log",
                &format!("ensure_hud_backend | 端口 {target_port} 被其他程序占用，自动改用 {free}"),
            );
            target_port = free;
            HUD_PORT.store(free, Ordering::Relaxed);
        } else {
            return Err(format!("端口 {target_port} 及附近端口均被占用，请释放端口后重试"));
        }
    }

    let logs_dir = runtime::logs();
    let _ = fs::create_dir_all(&logs_dir);
    let out_log = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(logs_dir.join("hud-backend.out.log"))
        .map(Stdio::from)
        .unwrap_or_else(|_| Stdio::null());
    let err_log = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(logs_dir.join("hud-backend.err.log"))
        .map(Stdio::from)
        .unwrap_or_else(|_| Stdio::null());

    // 嵌入式 Python 会忽略 PYTHONPATH，用启动片段显式把 consumer-runtime 和 vendor 加入 sys.path
    let vendor_dir = consumer_dir.join("vendor");
    let dist_hud = consumer_dir.join("dist-hud");
    let boot = format!(
        "import sys, uvicorn; sys.path.insert(0, r'{}'); sys.path.insert(0, r'{}'); uvicorn.run('backend.server:app', host='127.0.0.1', port={}, log_level='warning')",
        vendor_dir.display(),
        consumer_dir.display(),
        target_port
    );

    runtime::log(
        "chain.log",
        &format!("ensure_hud_backend | 启动自有悬浮窗后端 :{target_port} ({})", py.display()),
    );
    let child = hidden_cmd(&py)
        .current_dir(&consumer_dir)
        .args(["-c", &boot])
        .env_remove("PYTHONPATH")
        .env_remove("PYTHONHOME")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("RIICHI_PORT", target_port.to_string())
        .env("RIICHI_AUTO_HUD", "0")
        .env("MAHJONGTECH_HOME", os::home())
        .env("MAHJONGTECH_VERSION", env!("CARGO_PKG_VERSION"))
        .env("HUD_PANEL_DIST", &dist_hud)
        .env("REPLAYS_DIR", os::home().join("replays"))
        .stdout(out_log)
        .stderr(err_log)
        .spawn()
        .map_err(|e| format!("无法拉起悬浮窗后端进程：{e}"))?;

    // 绑定 Windows Job Object 并保存本程序拥有的子进程句柄，确保退出时精准回收（P0-04 & P1-09）
    os::tie(&child);
    let child_pid = child.id();
    {
        let mut g = BACKEND_CHILD.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(mut prev) = g.take() {
            let _ = prev.kill();
            let _ = prev.wait();
        }
        *g = Some(child);
    }
    BACKEND_OWNED.store(true, Ordering::Relaxed);

    let t0 = Instant::now();
    while t0.elapsed() < Duration::from_secs(24) {
        if is_exiting() {
            stop_owned_hud_backend();
            return Err("程序正在退出".into());
        }
        if let Ok(mut g) = BACKEND_CHILD.lock() {
            if let Some(c) = g.as_mut() {
                if let Ok(Some(code)) = c.try_wait() {
                    *g = None;
                    BACKEND_OWNED.store(false, Ordering::Relaxed);
                    let tail = fs::read_to_string(logs_dir.join("hud-backend.err.log"))
                        .ok()
                        .and_then(|s| s.lines().rev().find(|l| !l.trim().is_empty()).map(str::to_string))
                        .unwrap_or_else(|| format!("退出码 {code}"));
                    return Err(format!("悬浮窗后端启动后异常退出（{tail}）。请前往「环境管理中心」检查并修复悬浮窗组件。"));
                }
            }
        }
        if probe_backend_health(target_port).is_some() {
            runtime::log(
                "chain.log",
                &format!("ensure_hud_backend | 悬浮窗后端 :{target_port} (pid {child_pid}) 就绪，用时 {} ms", t0.elapsed().as_millis()),
            );
            sync_relay_port_to_backend();
            return Ok(true);
        }
        thread::sleep(Duration::from_millis(300));
    }
    stop_owned_hud_backend();
    Err("悬浮窗后端启动超时（24 秒未响应）。请前往「环境管理中心」检查悬浮窗组件或查看诊断日志。".to_string())
}

pub fn stop_owned_hud_backend() {
    BACKEND_OWNED.store(false, Ordering::Relaxed);
    if let Ok(mut g) = BACKEND_CHILD.lock() {
        if let Some(mut c) = g.take() {
            let pid = c.id();
            runtime::log("chain.log", &format!("stop_owned_hud_backend | 停止自有悬浮窗后端 pid {pid}"));
            let _ = c.kill();
            let _ = c.wait();
        }
    }
}

/// 打开或置顶悬浮窗：若已安装独立 RiichiHudOverlay.exe 则使用它；否则直接使用内置 Tauri WebView2 置顶悬浮窗，保证单文件也能完整打开。
pub fn open_hud(app: &AppHandle, reload_existing: bool) -> Result<Value, String> {
    if is_exiting() {
        return Err("程序正在退出".into());
    }
    ensure_hud_backend()?;

    // 优先复用或打开独立外置悬浮窗（仅当本机实际存在 RiichiHudOverlay.exe）
    if hud_exe().is_some() {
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
                    let _ = app.emit("hud-state", hud_state_with_app(Some(app)));
                    refresh(app);
                    return Ok(json!({
                        "action": "focused",
                        "window_mode": "overlay",
                        "reloaded": reload_existing,
                        "running": true,
                        "pids": cur,
                        "focused_windows": matched,
                        "visible_windows": visible,
                    }));
                }
            }
            close_hud(app);
            thread::sleep(Duration::from_millis(250));
        }

        if let Ok(mut child) = spawn_hud_process(false) {
            let pid = child.id();
            os::tie(&child);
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
            let _ = app.emit("hud-state", hud_state_with_app(Some(app)));
            refresh(app);
            if visible > 0 {
                return Ok(json!({
                    "action": "launched",
                    "window_mode": "overlay",
                    "running": !cur.is_empty(),
                    "pid": pid,
                    "visible_windows": visible,
                }));
            }
        }
    }

    // 内置原生无边框透明 Tauri WebView2 悬浮窗：支持拖动、缩小成可拖动轻量胶囊、1/2/3 窗拆分、平滑透明度与穿透
    hud_window::open(app, reload_existing)
}

pub fn close_hud(app: &AppHandle) -> bool {
    let mut was_running = hud_window::close_all(app);
    // 仅关闭本程序启动记录的悬浮窗进程（P0-04 & P1-09）
    if let Ok(mut g) = HUD_PID.lock() {
        if let Some(pid) = g.take() {
            if pid_alive(pid) {
                was_running = true;
                let _ = hidden_cmd("taskkill")
                    .args(["/F", "/T", "/PID", &pid.to_string()])
                    .output();
            }
        }
    }
    let _ = app.emit("hud-state", hud_state_with_app(Some(app)));
    refresh(app);
    was_running
}

/// 统一的所有真正退出入口：阻止延迟任务再起 -> 停中继 -> 关悬浮窗 -> 停自有悬浮窗后端 -> 退出（P1-09）。
pub fn quit_all(app: &AppHandle) {
    EXITING.store(true, Ordering::Relaxed);
    chain::stop();
    close_hud(app);
    stop_owned_hud_backend();
    app.exit(0);
}

pub fn restart_hud(app: &AppHandle) -> Result<Value, String> {
    close_hud(app);
    thread::sleep(Duration::from_millis(260));
    open_hud(app, false)
}

/// P2-02: 统一读写消费端用户数据目录中的 hud_preferences.json，与悬浮窗后端完全共用同一份文件。
fn hud_prefs_file() -> PathBuf {
    os::home().join("hud_preferences.json")
}

fn json_deep_merge(base: &mut Value, patch: &Value) {
    if let (Some(b), Some(p)) = (base.as_object_mut(), patch.as_object()) {
        for (k, v) in p {
            if v.is_object() {
                let entry = b.entry(k.clone()).or_insert_with(|| json!({}));
                if entry.is_object() {
                    json_deep_merge(entry, v);
                    continue;
                }
            }
            b.insert(k.clone(), v.clone());
        }
    }
}

fn default_hud_prefs_json() -> Value {
    json!({
        "schema": 2,
        "hud_style": "classic",
        "window_layout": 1,
        "skin_mode": "follow_console",
        "sync_design_library": true,
        "opacity": 0.92,
        "always_on_top": true,
        "default_click_through": false,
        "compact_mode": false,
        "show_table_panel": true,
        "design": {
            "theme": "riichi", "effect": "grid", "intensity": 0.6, "panel": "terminal", "radius": "round",
            "bgImage": null, "bgDim": 0.72, "bgBlur": 6, "accent": null, "scale": 1.0,
            "motion": "full", "mono": "cascadia-mono", "sans": "segoe", "tile": "ivory"
        },
        "hud_skin": {
            "theme": "tokyo-night", "effect": "none", "intensity": 0.6, "panel": "glass", "radius": "round",
            "bgImage": null, "bgDim": 0.72, "bgBlur": 8, "accent": null,
            "mono": "cascadia-mono", "sans": "segoe", "tile": "ivory"
        },
        "launch": {
            "startup_mode": "clickable",
            "close_behavior": "hide",
            "dock_preset": "auto",
            "auto_open_with_services": true
        },
        "watch": {
            "show_scores_bar": true,
            "show_dora": true,
            "show_hand": true,
            "show_rivers": true,
            "show_shanten": true,
            "show_tenpai_risk": true,
            "show_defense": true,
            "show_action_scores": true,
            "show_efficiency": true,
            "show_ev_ranking": true,
            "show_controls": true,
            "show_auto_next": true,
            "show_anomalies": true
        },
        "updated_ms": 0
    })
}

fn local_http_json(method: &str, path: &str, body: Option<&Value>) -> Result<Value, String> {
    local_http_json_on(hud_port(), method, path, body)
}

fn local_http_json_on(port: u16, method: &str, path: &str, body: Option<&Value>) -> Result<Value, String> {
    let addr = SocketAddrV4::new(std::net::Ipv4Addr::LOCALHOST, port);
    let mut stream = TcpStream::connect_timeout(&addr.into(), Duration::from_millis(1200))
        .map_err(|e| format!("connect {port} failed: {e}"))?;
    let _ = stream.set_read_timeout(Some(Duration::from_millis(2500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(2500)));
    let payload = body.map(|v| v.to_string()).unwrap_or_default();
    let req = if body.is_some() {
        format!(
            "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{payload}",
            payload.len()
        )
    } else {
        format!(
            "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
        )
    };
    stream.write_all(req.as_bytes()).map_err(|e| e.to_string())?;
    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).map_err(|e| e.to_string())?;
    let text = String::from_utf8_lossy(&raw);
    let (head, body_part) = text
        .split_once("\r\n\r\n")
        .ok_or_else(|| "invalid http response".to_string())?;
    let status_ok = head.lines().next().map(|l| l.contains(" 200 ")).unwrap_or(false);
    if !status_ok {
        return Err(format!("http status error: {}", head.lines().next().unwrap_or("")));
    }
    let clean = if head.to_ascii_lowercase().contains("transfer-encoding: chunked") {
        let mut out = String::new();
        let mut rest = body_part;
        while let Some((sz, after)) = rest.split_once("\r\n") {
            let n = usize::from_str_radix(sz.trim(), 16).unwrap_or(0);
            if n == 0 || after.len() < n {
                break;
            }
            out.push_str(&after[..n]);
            rest = after[n..].strip_prefix("\r\n").unwrap_or(&after[n..]);
        }
        out
    } else {
        body_part.to_string()
    };
    serde_json::from_str::<Value>(clean.trim()).map_err(|e| e.to_string())
}

pub fn hud_prefs_load() -> Result<Value, String> {
    if let Ok(v) = local_http_json("GET", "/api/hud/preferences", None) {
        if v.get("preferences").is_some() {
            return Ok(v);
        }
    }
    let mut cur = default_hud_prefs_json();
    if let Ok(raw) = fs::read_to_string(hud_prefs_file()) {
        if let Ok(disk_val) = serde_json::from_str::<Value>(&raw) {
            json_deep_merge(&mut cur, &disk_val);
        }
    }
    Ok(json!({ "ok": true, "source": "disk", "preferences": cur }))
}

pub fn hud_prefs_save(patch: Value) -> Result<Value, String> {
    // P2-02: 先持久化到统一的磁盘文件，再同步给在线后端，离线保存与在线生效 100% 一致
    let mut cur = default_hud_prefs_json();
    let path = hud_prefs_file();
    if let Ok(raw) = fs::read_to_string(&path) {
        if let Ok(disk_val) = serde_json::from_str::<Value>(&raw) {
            json_deep_merge(&mut cur, &disk_val);
        }
    }
    json_deep_merge(&mut cur, &patch);
    let now_ms = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0);
    if let Some(obj) = cur.as_object_mut() {
        obj.insert("updated_ms".into(), json!(now_ms));
        if let Some(sm) = patch.get("skin_mode").and_then(|v| v.as_str()) {
            obj.insert("sync_design_library".into(), json!(sm == "follow_console"));
        } else if let Some(sync_v) = patch.get("sync_design_library").and_then(|v| v.as_bool()) {
            obj.insert("skin_mode".into(), json!(if sync_v { "follow_console" } else { "custom" }));
        }
        if let Some(smode) = patch.pointer("/launch/startup_mode").and_then(|v| v.as_str()) {
            obj.insert("default_click_through".into(), json!(smode != "clickable"));
        }
    }
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let tmp = path.with_extension("json.tmp");
    let text = serde_json::to_string_pretty(&cur).map_err(|e| e.to_string())?;
    fs::write(&tmp, format!("{text}\n")).map_err(|e| e.to_string())?;
    let _ = fs::remove_file(&path);
    fs::rename(&tmp, &path).map_err(|e| e.to_string())?;
    if let Ok(online) = local_http_json("POST", "/api/hud/preferences", Some(&patch)) {
        if online.get("preferences").is_some() {
            return Ok(online);
        }
    }
    Ok(json!({ "ok": true, "source": "disk", "preferences": cur }))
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
    let hud_up = !hud_pids().is_empty() || native_hud_open(Some(app));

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
                // P1-05: 托盘入口与主窗口走同一套证书说明，绝不静默跳过说明弹窗
                let s = settings::get();
                if !s.web && !cert::installed() {
                    show_main(app);
                    let _ = app.emit("ask-cert", json!({"op": "up"}));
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
                // P1-09: 与主窗口共用统一退出流程，回收中继、悬浮窗和自有悬浮窗后端
                quit_all(app);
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
