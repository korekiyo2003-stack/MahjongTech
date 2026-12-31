//! 系统托盘（右下角状态栏）与悬浮窗（HUD）启停控制。
//! 修复 P0-01/P0-02/P0-04/P1-05/P1-07/P1-09/P2-02：
//! - 使用检测通过的本机 Python 3.12 或独立沙盒与解包后的 consumer-runtime。
//! - 无独立 Electron 壳时自动使用内置 Tauri WebView2 置顶悬浮窗加载 /hud/，单文件也能完整打开悬浮窗。
//! - 严格核对 /api/health 产品身份（service == "riichi-consumer-app"），端口被其他软件占用时自动换端口、不杀外部进程。
//! - 仅记录并回收本程序拉起的子进程句柄，统一所有退出入口。
use super::{cert, chain, hud_boot, hud_window, login, os, runtime, settings};
use serde_json::{json, Value};
use std::{
    fs,
    io::{Read, Write},
    net::{SocketAddrV4, TcpStream},
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, AtomicU16, AtomicU32, Ordering},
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

const SM_CXSMICON: i32 = 49;
struct TrayItems {
    relay_line: MenuItem<Wry>,
    game_line: MenuItem<Wry>,
    hud_line: MenuItem<Wry>,
    open_hud: MenuItem<Wry>,
    close_hud: MenuItem<Wry>,
}

static TRAY: Mutex<Option<TrayItems>> = Mutex::new(None);
static TRAY_LEVEL: Mutex<String> = Mutex::new(String::new());
static HUD_CHILD: Mutex<Option<Child>> = Mutex::new(None);
static HUD_PORT: AtomicU16 = AtomicU16::new(0);
static BACKEND_CHILD: Mutex<Option<Child>> = Mutex::new(None);
static EXITING: AtomicBool = AtomicBool::new(false);

pub fn hud_port() -> u16 {
    match HUD_PORT.load(Ordering::Acquire) {
        0 => crate::ports::hud(),
        port => port,
    }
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

pub fn hud_session() -> os::Res<&'static str> {
    static ID: std::sync::OnceLock<os::Res<String>> = std::sync::OnceLock::new();
    ID.get_or_init(os::token).as_deref().map_err(Clone::clone)
}

static VERIFIED_PORT: AtomicU16 = AtomicU16::new(0);
static VERIFIED_PID: AtomicU32 = AtomicU32::new(0);

pub fn publish_owned_hud() {
    chain::publish_hud_port(VERIFIED_PORT.load(Ordering::Acquire));
}

fn owned_health(health: &Value) -> bool {
    let mut slot = BACKEND_CHILD.lock().unwrap_or_else(|e| e.into_inner());
    slot.as_mut().is_some_and(|c| health["pid"] == c.id() && matches!(c.try_wait(), Ok(None)))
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

/// Only use an interpreter that passed the shared runtime probe.
pub fn find_backend_python() -> Option<PathBuf> {
    runtime::components_ready().then(runtime::python_exe)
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
    let mut tracked = HUD_CHILD.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(child) = tracked.as_mut() {
        match child.try_wait() {
            Ok(None) => return vec![child.id()],
            Ok(Some(_)) => *tracked = None,
            Err(_) => {}
        }
    }
    Vec::new()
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
    let profile = if cfg!(test) && std::env::var_os("MAHJONGTECH_HUD_TEST_PORT").is_some() {
        "test"
    } else {
        "default"
    };
    hud_boot::identity(&v, port, profile).then_some(v)
}

fn native_hud_open(app: Option<&AppHandle>) -> bool {
    hud_window::is_open(app)
}

pub fn hud_state_with_app(app: Option<&AppHandle>) -> Value {
    let pids = hud_pids();
    let port = hud_port();
    let health = probe_backend_health(port);
    let port_matches = health.as_ref().is_some_and(|h| h["relay_port"] == settings::get().port);
    let backend_running = port_matches && health.as_ref().is_some_and(hud_boot::ready);
    let port_conflict = health.is_none() && port_listening(port);
    let mortal_running = health.as_ref().and_then(|h| h.get("mortal_konten_online"))
        .and_then(Value::as_bool).unwrap_or(false);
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
        "execution_mode": health.as_ref().and_then(|h| h.get("execution_mode")),
        "estop": health.as_ref().and_then(|h| h.get("estop")),
        "backend_health": health,
        "relay_port_matches": port_matches,
        "port_conflict": port_conflict,
        "port_owner": owner,
        "mortal_running": mortal_running,
    })
}

static BACKEND_BOOT_LOCK: Mutex<()> = Mutex::new(());
static STOP_GENERATION: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

fn port_listening(port: u16) -> bool {
    let addr = SocketAddrV4::new(std::net::Ipv4Addr::LOCALHOST, port);
    TcpStream::connect_timeout(&addr.into(), Duration::from_millis(300)).is_ok()
}

/// 同步当前实际使用的皮肤中继端口给悬浮窗后端，修复 P1-07（绝不强制切换真实点击模式，修复 P0-03）。
pub fn sync_relay_port_to_backend() {
    let _guard = BACKEND_BOOT_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let port = hud_port();
    let Some(health) = probe_backend_health(port).filter(owned_health) else { return };
    if let Err(reason) = sync_checked(port, &health) {
        runtime::log("chain.log", &format!("HUD :{port} 中继端口同步失败：{reason}"));
    }
}

fn sync_checked(port: u16, health: &Value) -> Result<(), String> {
    let relay = settings::get().port;
    hud_boot::sync_existing(health, relay, || {
        local_http_json_on(port, "POST", "/api/majsoul/connect",
            Some(&json!({ "host": "127.0.0.1", "port": relay })))?;
        probe_backend_health(port).ok_or_else(|| "同步后无法确认悬浮窗服务".into())
    })
}

/// 确保本地悬浮窗后端就绪，使用通过探测的解释器和本次解包的脚本。
pub fn ensure_hud_backend() -> Result<bool, String> {
    if is_exiting() {
        return Err("程序正在退出".into());
    }
    let generation = STOP_GENERATION.load(Ordering::SeqCst);
    let _guard = BACKEND_BOOT_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let cancelled = || is_exiting() || generation != STOP_GENERATION.load(Ordering::SeqCst);
    if cancelled() {
        return Err("已取消启动悬浮窗".into());
    }
    let cur_port = hud_port();
    if let Some(health) = probe_backend_health(cur_port).filter(owned_health) {
        sync_checked(cur_port, &health)?;
        if cancelled() {
            return Err("已取消启动悬浮窗".into());
        }
        return Ok(false);
    }
    {
        let mut slot = BACKEND_CHILD.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(previous) = slot.as_mut() {
            match previous.try_wait() {
                Ok(Some(_)) => *slot = None,
                Ok(None) => return Err("原悬浮窗后端仍在运行但未通过健康检查，已保留原进程".into()),
                Err(e) => return Err(format!("无法确认原悬浮窗进程状态：{e}")),
            }
        }
    }

    if !runtime::components_ready() {
        return Err(chain::missing_components());
    }
    runtime::unpack()?;
    let py = find_backend_python().ok_or_else(|| {
        "悬浮窗所需的 Python 3.12 运行环境部署失败。请前往「环境管理中心」点击「一键维修异常环境」。".to_string()
    })?;
    let consumer_dir = find_consumer_runtime_dir().ok_or_else(|| {
        "悬浮窗后端脚本未就绪。请前往「环境管理中心」点击「一键维修异常环境」重新放置脚本。".to_string()
    })?;

    // 如果当前端口被其他程序占用，自动选择一个空闲端口，绝不强制结束外部程序（P0-04 & P1-07）
    let relay_port = settings::get().port;
    let target_port = hud_boot::choose_port(cur_port, relay_port, os::port_free)?;
    if cancelled() {
        return Err("已取消启动悬浮窗".into());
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
    let dist_hud = consumer_dir.join("dist-hud");
    runtime::log(
        "chain.log",
        &format!("ensure_hud_backend | 启动自有悬浮窗后端 :{target_port} ({})", py.display()),
    );
    let child = runtime::python_command()
        .current_dir(&consumer_dir)
        .args(["-I", "-B", "-X", "utf8", "-c", hud_boot::SCRIPT])
        .stdin(Stdio::piped())
        .env("MT_HUD_CONTROL", "stdin")
        .env("MT_HUD_SESSION", hud_session()?)
        .env("RIICHI_PROFILE", "default")
        .env_remove("PYTHONPATH")
        .env_remove("PYTHONHOME")
        .env_remove("MAHJONGTECH_QUEUE_CHECK_ONLY")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("RIICHI_PORT", target_port.to_string())
        .env("RIICHI_PROXY_PORT", relay_port.to_string())
        .env("RIICHI_AUTO_HUD", "0")
        .env("MAHJONGTECH_HOME", os::home())
        .env("MAHJONGTECH_VERSION", env!("CARGO_PKG_VERSION"))
        .env("HUD_PANEL_DIST", &dist_hud)
        .env("REPLAYS_DIR", os::home().join("replays"))
        .env("MODELS_DIR", crate::feed::models_dir())
        .env("RIICHI_MODELS", crate::feed::models_dir())
        .env("STUDY_DATA", os::home().join("study"))
        .stdout(out_log)
        .stderr(err_log)
        .spawn()
        .map_err(|e| format!("无法拉起悬浮窗后端进程：{e}"))?;

    // 绑定 Windows Job Object 并保存本程序拥有的子进程句柄，确保退出时精准回收（P0-04 & P1-09）
    os::tie(&child);
    let child_pid = child.id();
    {
        let mut g = BACKEND_CHILD.lock().unwrap_or_else(|e| e.into_inner());
        // A previous backend may have exited without a normal close.
        VERIFIED_PORT.store(0, Ordering::Release);
        VERIFIED_PID.store(0, Ordering::Release);
        *g = Some(child);
    }

    let t0 = Instant::now();
    // First imports of the native Python packages can take over 30s on a busy machine.
    const START_TIMEOUT_SECS: u64 = 60;
    while t0.elapsed() < Duration::from_secs(START_TIMEOUT_SECS) {
        if cancelled() {
            stop_child(Some(child_pid));
            return Err("已取消启动悬浮窗".into());
        }
        if let Ok(mut g) = BACKEND_CHILD.lock() {
            if let Some(c) = g.as_mut() {
                if let Ok(Some(code)) = c.try_wait() {
                    *g = None;
                    let tail = fs::read_to_string(logs_dir.join("hud-backend.err.log"))
                        .ok()
                        .and_then(|s| s.lines().rev().find(|l| !l.trim().is_empty()).map(str::to_string))
                        .unwrap_or_else(|| format!("退出码 {code}"));
                    return Err(format!("悬浮窗后端启动后异常退出（{tail}）。请前往「环境管理中心」检查并修复悬浮窗组件。"));
                }
            }
        }
        if let Some(health) = probe_backend_health(target_port) {
            if let Err(reason) = hud_boot::confirmed(&health, child_pid, relay_port) {
                stop_child(Some(child_pid));
                return Err(reason);
            }
            {
                let slot = BACKEND_CHILD.lock().unwrap_or_else(|e| e.into_inner());
                if cancelled() || slot.as_ref().map(Child::id) != Some(child_pid) {
                    drop(slot);
                    stop_child(Some(child_pid));
                    return Err("启动已取消，未切换悬浮窗地址".into());
                }
                HUD_PORT.store(target_port, Ordering::Release);
                VERIFIED_PID.store(child_pid, Ordering::Release);
                VERIFIED_PORT.store(target_port, Ordering::Release);
                publish_owned_hud();
            }
            runtime::log(
                "chain.log",
                &format!("ensure_hud_backend | 悬浮窗后端 :{target_port} (pid {child_pid}) 就绪，用时 {} ms", t0.elapsed().as_millis()),
            );
            return Ok(true);
        }
        thread::sleep(Duration::from_millis(300));
    }
    stop_child(Some(child_pid));
    Err(format!("悬浮窗后端启动超时（{START_TIMEOUT_SECS} 秒未响应）。请前往「环境管理中心」检查悬浮窗组件或查看诊断日志。"))
}

pub fn stop_owned_hud_backend() {
    STOP_GENERATION.fetch_add(1, Ordering::SeqCst);
    stop_child(None);
}

// The pipe belongs to the verified child, even if another process reuses its TCP port.
// One byte fits in the empty pipe and cannot queue behind network requests.
const HUD_STOP_GRACE_MS: u32 = 180;

fn request_hud_stop(pid: u32, verified_pid: u32, verified_port: u16, input: Option<impl Write>) -> bool {
    pid != 0 && pid == verified_pid && verified_port != 0
        && input.is_some_and(|mut pipe| pipe.write_all(b"!").is_ok())
}

fn stop_child(expected: Option<u32>) {
    {
        let mut g = BACKEND_CHILD.lock().unwrap_or_else(|e| e.into_inner());
        if expected.is_some() && g.as_ref().map(Child::id) != expected {
            return;
        }
        let port = VERIFIED_PORT.swap(0, Ordering::AcqRel);
        let verified_pid = VERIFIED_PID.swap(0, Ordering::AcqRel);
        publish_owned_hud();
        if let Some(mut c) = g.take() {
            let pid = c.id();
            if matches!(c.try_wait(), Ok(None)) && request_hud_stop(pid, verified_pid, port, c.stdin.take()) {
                os::wait_exit(pid, HUD_STOP_GRACE_MS);
            }
            runtime::log("chain.log", &format!("stop_owned_hud_backend | 停止自有悬浮窗后端 pid {pid}"));
            if !matches!(c.try_wait(), Ok(Some(_))) {
                let _ = c.kill();
            }
            let _ = c.wait();
        }
    }
}

/// 打开或置顶悬浮窗：若已安装独立 RiichiHudOverlay.exe 则使用它；否则直接使用内置 Tauri WebView2 置顶悬浮窗，保证单文件也能完整打开。
pub fn open_hud(app: &AppHandle, reload_existing: bool) -> Result<Value, String> {
    if is_exiting() {
        return Err("程序正在退出".into());
    }
    let generation = STOP_GENERATION.load(Ordering::SeqCst);
    if !login::active() { return Err("请先登录".into()); }
    ensure_hud_backend()?;
    if generation != STOP_GENERATION.load(Ordering::SeqCst) || !login::active() {
        stop_owned_hud_backend();
        return Err("已取消启动悬浮窗".into());
    }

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
            close_windows(app);
            thread::sleep(Duration::from_millis(250));
        }

        if let Ok(child) = spawn_hud_process(false) {
            let pid = child.id();
            os::tie(&child);
            *HUD_CHILD.lock().unwrap_or_else(|e| e.into_inner()) = Some(child);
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
    stop_owned_hud_backend();
    close_windows(app)
}

fn close_windows(app: &AppHandle) -> bool {
    let mut was_running = hud_window::close_all(app);
    if let Some(mut child) = HUD_CHILD.lock().unwrap_or_else(|e| e.into_inner()).take() {
        if matches!(child.try_wait(), Ok(None)) {
            was_running = true;
            let _ = child.kill();
        }
        let _ = child.wait();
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

static PREFS_LOCK: Mutex<()> = Mutex::new(());

fn prefs_backend() -> Option<u16> {
    let port = hud_port();
    let health = probe_backend_health(port).filter(owned_health)?;
    (health.get("profile").and_then(Value::as_str) == Some("default")).then_some(port)
}

fn disk_preferences(path: &std::path::Path) -> Result<Value, String> {
    let mut cur = default_hud_prefs_json();
    let raw = match fs::read_to_string(path) {
        Ok(value) => value,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(cur),
        Err(e) => return Err(format!("读取 HUD 设置失败：{e}")),
    };
    let disk: Value = serde_json::from_str(raw.trim_start_matches('\u{feff}'))
        .map_err(|e| format!("HUD 设置格式错误，已保留原文件：{e}"))?;
    if !disk.is_object() { return Err("HUD 设置格式错误，已保留原文件".into()); }
    json_deep_merge(&mut cur, &disk);
    Ok(cur)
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
    let _guard = PREFS_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(port) = prefs_backend() {
        if let Ok(v) = local_http_json_on(port, "GET", "/api/hud/preferences", None) {
            if v.get("preferences").is_some_and(Value::is_object) {
                return Ok(v);
            }
        }
    }
    Ok(json!({ "ok": true, "source": "disk", "preferences": disk_preferences(&hud_prefs_file())? }))
}

pub fn hud_prefs_save(patch: Value) -> Result<Value, String> {
    let _guard = PREFS_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    if !patch.is_object() {return Err("HUD 设置必须是对象".into());}
    if let Some(port) = prefs_backend() {
        let online = local_http_json_on(port, "POST", "/api/hud/preferences", Some(&patch))
            .map_err(|e| format!("HUD 设置同步失败：{e}"))?;
        if online["ok"] != true || !online["preferences"].is_object() {
            return Err("HUD 服务未确认保存".into());
        }
        return Ok(online);
    }
    let path = hud_prefs_file();
    let mut cur = disk_preferences(&path)?;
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
    let tmp = path.with_extension(format!("{}.tmp", std::process::id()));
    let text = serde_json::to_string_pretty(&cur).map_err(|e| e.to_string())?;
    fs::write(&tmp, format!("{text}\n")).map_err(|e| e.to_string())?;
    fs::rename(&tmp, &path).map_err(|e| format!("保存 HUD 设置失败：{e}"))?;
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
                if !runtime::components_ready() {
                    show_main(app);
                    let _ = app.emit("toast", json!({"kind":"error","text":chain::missing_components()}));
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

#[cfg(test)]
mod shutdown_tests {
    use super::*;

    #[test]
    fn stop_only_signals_the_verified_backend_pipe() {
        let mut pipe = Vec::new();
        assert!(!request_hud_stop(42, 43, 19001, Some(&mut pipe)));
        assert!(!request_hud_stop(42, 42, 0, Some(&mut pipe)));
        assert!(!request_hud_stop(0, 0, 19001, Some(&mut pipe)));
        assert!(!request_hud_stop(42, 42, 19001, None::<Vec<u8>>));
        assert!(pipe.is_empty());
        assert!(request_hud_stop(42, 42, 19001, Some(&mut pipe)));
        assert_eq!(pipe, b"!");
        assert!(HUD_STOP_GRACE_MS < 200);
    }

    #[test]
    fn broken_stop_pipe_does_not_block_fallback() {
        let mut empty = [];
        assert!(!request_hud_stop(42, 42, 19001, Some(empty.as_mut_slice())));
    }
}
