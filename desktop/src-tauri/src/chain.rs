//! 启动链路：运行环境 → 本机证书 → 端口 → 皮肤中继 → 雀魂。
//! 一环失败就停在那一环，说明原因。皮肤中继是本程序的子进程，程序退出时一起结束。
use super::{
    cert, game,
    os::{self, Res},
    runtime, settings,
};
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    fs,
    io::{BufRead, BufReader, Write},
    process::{Child, Stdio},
    sync::{
        atomic::{AtomicBool, AtomicU64, Ordering::{Relaxed, SeqCst}},
        Condvar, Mutex, MutexGuard,
    },
    thread,
    time::{Duration, Instant},
};
use tauri::{AppHandle, Emitter};

#[derive(Clone, Serialize)]
struct Step {
    id: &'static str,
    /// pending / running / ok / failed / skipped
    state: &'static str,
    detail: String,
    ms: Option<u64>,
}
#[derive(Clone, Serialize, Default)]
pub struct Chain {
    run_id: u64,
    op: &'static str,
    step: Option<&'static str>,
    running: bool,
    started_ms: u64,
    finished_ms: Option<u64>,
    ok: Option<bool>,
    partial: bool,
    failed: Option<&'static str>,
    steps: Vec<Step>,
    error: Option<String>,
    hud_status: Option<String>,
    hud_error: Option<String>,
}
static CHAIN: Mutex<Option<Chain>> = Mutex::new(None);
static NEXT_RUN: AtomicU64 = AtomicU64::new(0);
static CANCELLED: AtomicU64 = AtomicU64::new(0);
static FINISHED: Condvar = Condvar::new();

pub fn cancel_start() {
    CANCELLED.fetch_max(NEXT_RUN.load(SeqCst), SeqCst);
}

fn cancelled(id: u64) -> bool {
    id <= CANCELLED.load(SeqCst) || super::tray::is_exiting()
}

pub fn wait_for_run(id: u64, timeout: Duration) -> Res<()> {
    let (state, _) = FINISHED.wait_timeout_while(hold(&CHAIN), timeout, |state| {
        state.as_ref().is_some_and(|c| c.run_id == id && c.running)
    }).unwrap_or_else(|e| e.into_inner());
    let result = state.as_ref().filter(|c| c.run_id == id).ok_or("启动任务已被替换")?;
    if result.running { return Err("等待启动超时，请检查服务状态".into()); }
    if result.ok != Some(true) || cancelled(id) {
        return Err(result.error.clone().unwrap_or_else(|| "启动已取消".into()));
    }
    Ok(())
}

struct Relay {
    child: Child,
    port: u16,
    web: bool,
    started_ms: u64,
    /// "" 启动中 / "ready" / "failed"
    state: &'static str,
    reason: String,
    links: u64,
    games: u64,
}
static RELAY: Mutex<Option<Relay>> = Mutex::new(None);

fn hold<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}
pub fn chain() -> Chain {
    hold(&CHAIN).clone().unwrap_or_default()
}
fn change(app: &AppHandle, f: impl FnOnce(&mut Chain)) {
    let mut c = hold(&CHAIN);
    f(c.get_or_insert_with(Chain::default));
    let _ = app.emit("chain", c.clone());
}
fn change_step(app: &AppHandle, id: &str, f: impl Fn(&mut Step)) {
    change(app, |c| c.steps.iter_mut().filter(|s| s.id == id).for_each(f));
}

/// op：up 全部启动；down 全部停止；start / stop 单独一环。
pub fn run(app: AppHandle, op: &str, only: Option<&str>) -> Res<()> {
    run_tracked(app, op, only).map(|_| ())
}

pub fn run_tracked(app: AppHandle, op: &str, only: Option<&str>) -> Res<u64> {
    const ALL: [&str; 5] = ["env", "cert", "port", "relay", "game"];
    let step = match only {
        Some(s) => Some(*ALL.iter().find(|x| **x == s).ok_or("没有这一环")?),
        None => None,
    };
    let (op, ids): (&'static str, Vec<&'static str>) = match (op, step) {
        ("up", _) => ("up", ALL.into_iter().filter(|x| *x != "game" || settings::get().launch_game).collect()),
        ("down", _) => ("down", vec!["relay"]),
        // 单独启动中继也要先过前面三环
        ("start", Some("relay")) => ("start", vec!["env", "cert", "port", "relay"]),
        ("start", Some(one)) => ("start", vec![one]),
        ("stop", Some("relay")) => ("stop", vec!["relay"]),
        _ => return Err("不支持这个操作".into()),
    };
    let run_id;
    {
        let mut c = hold(&CHAIN);
        if c.as_ref().is_some_and(|c| c.running) {
            return Err("上一个操作还没结束".into());
        }
        let steps = ids.iter().map(|id| Step { id, state: "pending", detail: String::new(), ms: None }).collect();
        run_id = NEXT_RUN.fetch_add(1, SeqCst) + 1;
        *c = Some(Chain { run_id, op, step, running: true, started_ms: os::now_ms(), steps, ..Chain::default() });
    }
    thread::spawn(move || {
        let mut failed = None;
        for id in ids {
            if cancelled(run_id) && failed.is_none() {
                failed = Some(id);
                change_step(&app, id, |s| {
                    s.state = "failed";
                    s.detail = "启动已取消".into();
                });
                continue;
            }
            if failed.is_some() {
                change_step(&app, id, |s| s.state = "skipped");
                continue;
            }
            change_step(&app, id, |s| s.state = "running");
            let t = Instant::now();
            let r = match (op, id) {
                ("down" | "stop", _) => {
                    stop();
                    if op == "down" {
                        super::tray::close_hud(&app);
                    }
                    Ok("已停止".to_string())
                }
                (_, "env") => env(&app),
                // P1-05: 客户端方式安装系统证书前，先确认本机确实找得到雀魂客户端，避免先弹 UAC 才发现没装客户端
                (_, "cert") if settings::get().web => cert::pin().map(|_| "只给网页版窗口用，不装进系统".into()),
                (_, "cert") => {
                    let s = settings::get();
                    if s.launch_game && s.game.is_empty() && game::first().is_none() && game::running().is_none() {
                        Err("没有找到雀魂客户端。请先在「游戏与地址」选择游戏文件，或改用无需安装系统证书的网页版".into())
                    } else {
                        cert::install().map(|_| "已安装，只在这台电脑有效".into())
                    }
                }
                (_, "port") => port(),
                (_, "relay") => relay(&app, run_id),
                _ => play(),
            };
            let ms = t.elapsed().as_millis() as u64;
            let (state, text) = match r {
                Ok(t) => ("ok", t),
                Err(e) => {
                    failed = Some(id);
                    ("failed", e)
                }
            };
            runtime::log("chain.log", &format!("{} | {op} {id} | {state} | {ms} ms | {text}", os::now_ms()));
            change_step(&app, id, |s| (s.state, s.detail, s.ms) = (state, text.clone(), Some(ms)));
        }

        // P1-01: 「全部启动」时同步把已启用的悬浮窗（HUD）纳入真实启动结果，不再把失败吞在 chain.log 里却显示“全部启动完成”
        let mut hud_status: Option<String> = None;
        let mut hud_error: Option<String> = None;
        let mut partial = false;
        if op == "up" && failed.is_none() && !cancelled(run_id) {
            let auto_open = super::tray::hud_prefs_load()
                .ok()
                .and_then(|v| v.pointer("/preferences/launch/auto_open_with_services").and_then(|b| b.as_bool()))
                .unwrap_or(true);
            if !auto_open {
                thread::spawn(super::tray::sync_relay_port_to_backend);
                hud_status = Some("skipped".into());
            } else {
                match super::tray::open_hud(&app, false) {
                    Ok(res) => {
                        let visible = res.get("visible_windows").and_then(Value::as_u64).unwrap_or(0);
                        if visible > 0 {
                            hud_status = Some("ok".into());
                        } else {
                            partial = true;
                            hud_status = Some("failed".into());
                            hud_error = Some("悬浮窗服务已启动，但窗口未显示。可点击「打开悬浮窗」重试，或前往「环境管理中心」修复。".into());
                        }
                    }
                    Err(e) => {
                        partial = true;
                        hud_status = Some("failed".into());
                        hud_error = Some(e);
                    }
                }
            }
        }

        let err_summary = failed
            .and_then(|fid| {
                hold(&CHAIN)
                    .as_ref()
                    .and_then(|c| c.steps.iter().find(|s| s.id == fid).map(|s| s.detail.clone()))
            })
            .or_else(|| hud_error.clone());

        change(&app, |c| {
            c.running = false;
            c.finished_ms = Some(os::now_ms());
            c.ok = Some(failed.is_none() && !partial && !cancelled(run_id));
            c.partial = partial;
            c.failed = failed;
            c.error = err_summary;
            c.hud_status = hud_status;
            c.hud_error = hud_error;
        });
        FINISHED.notify_all();
        let _ = app.emit("status", status());
        let _ = app.emit("hud-state", super::tray::hud_state_with_app(Some(&app)));
        super::tray::refresh(&app);
    });
    Ok(run_id)
}

/// 装运行环境，同时不停把进度发给界面。
pub fn install(app: &AppHandle, all: bool, tell: impl Fn(&Value) + Sync) -> Res<()> {
    let done = AtomicBool::new(false);
    let r = thread::scope(|t| {
        t.spawn(|| {
            while !done.load(Relaxed) {
                let s = runtime::state();
                tell(&s);
                let _ = app.emit("runtime", s);
                thread::sleep(Duration::from_millis(300));
            }
        });
        let r = runtime::install(all);
        done.store(true, Relaxed);
        r
    });
    let _ = app.emit("runtime", runtime::state());
    r
}
pub fn missing_components() -> String {
    let state = runtime::state();
    if let Some(message) = state["python_diagnosis"]["message"].as_str() {
        return format!("{message}请到「环境管理中心」查看明细并重新检测。");
    }
    let names: Vec<_> = state["parts"].as_array().into_iter().flatten()
        .filter(|p| p["state"] != "ok" && p["id"] != "scripts")
        .filter_map(|p| p["name"].as_str()).collect();
    format!("缺少兼容的运行环境（{}）。请到「环境管理中心」检查并选择安装，或配置已有的 Python 3.12 x64 环境。", names.join("、"))
}
fn env(_app: &AppHandle) -> Res<String> {
    if !runtime::components_ready() {
        return Err(missing_components());
    }
    runtime::unpack()?;
    Ok("运行环境已通过检测".into())
}
pub fn port() -> Res<String> {
    let want = settings::get().port;
    let allowed = want >= 1024 && want != super::tray::hud_port() && !crate::ports::reserved(want);
    if allowed && live().is_some_and(|l| l.0 == want) {
        return Ok(format!("{want} 正在使用"));
    }
    if allowed && os::port_free(want) {
        return Ok(format!("{want} 可用"));
    }
    let who = if !allowed {
        "不在可选端口范围内".into()
    } else {
        os::listener(want).map_or_else(|| "无法绑定，可能已被占用或被系统保留".into(), |p| format!("被 {} 占用", p.1))
    };
    let free = crate::ports::candidates(want.max(1024), super::tray::hud_port())
        .find(|p| os::port_free(*p)).ok_or(format!("{want} {who}，附近也没有空闲端口，请手动换一个"))?;
    settings::patch(json!({ "port": free }))?;
    Ok(format!("{want} {who}，已换成 {free} 并保存"))
}
pub fn busy() -> bool {
    chain().running
}
/// 正在运行的中继：端口、进程号。
fn live() -> Option<(u16, u32)> {
    let mut r = hold(&RELAY);
    let r = r.as_mut()?;
    matches!(r.child.try_wait(), Ok(None)).then(|| (r.port, r.child.id()))
}
pub fn relay_running() -> bool {
    live().is_some()
}
pub fn stop() {
    if let Some(mut r) = hold(&RELAY).take() {
        let _ = r.child.kill();
        let _ = r.child.wait();
        runtime::log("relay.log", "—— 已停止 ——");
    }
}
// Only the desktop that owns this child can publish an endpoint on the pipe.
pub fn publish_hud_port(port: u16) {
    if let Some(input) = hold(&RELAY).as_mut().and_then(|r| r.child.stdin.as_mut()) {
        if writeln!(input, "{port}").is_err() {
            runtime::log("relay.log", "无法同步悬浮窗地址，中继可能已退出");
        }
    }
}
fn relay(app: &AppHandle, run_id: u64) -> Res<String> {
    let s = settings::get();
    if live().is_some() && hold(&RELAY).as_ref().is_some_and(|r| r.port == s.port && r.web == s.web && r.state == "ready") {
        return Ok("已经在运行".into());
    }
    stop();
    if !s.web {
        // 仅停止持有句柄的子进程。其他代理可能共用同一个 Python。
        if let Some((_rpid, ppid, pname)) = os::other_redirector(None) {
            return Err(format!(
                "检测到另一个客户端代理正在运行（{pname} pid {ppid}）。两个客户端接管不能同时运行，否则会互相抢连接导致皮肤随机乱切或变回原皮。请先停止开发端/其他代理后再启动。"
            ));
        }
    }
    settings::flags(&s)?;
    let port = s.port.to_string();
    let via = if s.web { game::upstream(&s.site) } else { None };
    let mut args = vec!["relay/relay.py", "--port", &port, "--mode", if s.web { "web" } else { "client" }];
    if let Some(v) = &via {
        args.extend(["--upstream", v]);
        runtime::log("relay.log", &format!("网页版经过系统代理 {v}"));
    }
    let mut cmd = runtime::python(&args)?;
    cmd.stdin(Stdio::piped())
        .env_remove("CONSUMER_MONITOR_INGEST_URL")
        .env("MT_HUD_SESSION", super::tray::hud_session()?);
    let mut child = cmd.spawn().map_err(|e| format!("皮肤中继启动不了：{e}"))?;
    os::tie(&child);
    let pid = child.id();
    runtime::log("relay.log", &format!("—— 启动，端口 {port} ——"));
    let (out, err) = (child.stdout.take(), child.stderr.take());
    {
        let mut slot = hold(&RELAY);
        if cancelled(run_id) {
            let _ = child.kill();
            let _ = child.wait();
            return Err("启动已取消".into());
        }
        *slot = Some(Relay { child, port: s.port, web: s.web, started_ms: os::now_ms(), state: "", reason: String::new(), links: 0, games: 0 });
    }
    super::tray::publish_owned_hud();
    if let Some(err) = err {
        thread::spawn(move || BufReader::new(err).lines().map_while(Result::ok).for_each(|l| runtime::log("relay.log", &l)));
    }
    if let Some(out) = out {
        let app = app.clone();
        thread::spawn(move || BufReader::new(out).lines().map_while(Result::ok).for_each(|line| heard(&app, pid, &line)));
    }
    let t = Instant::now();
    if !s.web {
        change_step(app, "relay", |st| st.detail = "Windows 询问管理员权限时请选「是」".into());
    }
    while t.elapsed() < Duration::from_secs(120) {
        thread::sleep(Duration::from_millis(100));
        let (state, reason, gone) = match hold(&RELAY).as_mut() {
            Some(r) => (r.state, r.reason.clone(), !matches!(r.child.try_wait(), Ok(None))),
            None => return Err("已停止".into()),
        };
        if state == "ready" {
            // P1-07: 中继启动或切端口后，立刻把真实端口同步给悬浮窗后端
            thread::spawn(super::tray::sync_relay_port_to_backend);
            return Ok(if s.web { format!("网页版代理 127.0.0.1:{port}") } else { "已接管雀魂客户端".into() });
        }
        if state == "failed" || gone {
            let why = if reason.is_empty() { "中继启动后马上退出了，请看日志".into() } else { reason };
            return Err(if s.web { why } else { format!("{why}。客户端方式被安全软件或系统策略拦住时，可以在「游戏与地址」改用网页版") });
        }
    }
    stop();
    Err("等了两分钟还没有启动，请看日志".into())
}
/// 中继的输出：@@ 开头的是状态，其余是日志。
fn heard(app: &AppHandle, pid: u32, line: &str) {
    let Some(v) = line.strip_prefix("@@").and_then(|t| serde_json::from_str::<Value>(t).ok()) else {
        return runtime::log("relay.log", line);
    };
    if let Some(r) = hold(&RELAY).as_mut().filter(|r| r.child.id() == pid) {
        match v["event"].as_str() {
            Some("ready") => r.state = "ready",
            Some("failed") => (r.state, r.reason) = ("failed", v["reason"].as_str().unwrap_or("").into()),
            Some("link") => r.links = v["count"].as_u64().unwrap_or(0),
            Some("game") => r.games += 1,
            _ => {}
        }
    }
    let _ = app.emit("relay", v);
}
fn play() -> Res<String> {
    let s = settings::get();
    if s.web {
        game::launch_web(&s.site, live().map_or(s.port, |r| r.0), &cert::pin()?)?;
        return Ok("已在单独的浏览器窗口打开网页版".into());
    }
    if let Some(pid) = game::running() {
        let relay = hold(&RELAY).as_ref().map(|r| r.started_ms);
        let before = os::started_ms(pid).zip(relay).is_some_and(|(g, r)| g < r);
        return Ok(if before { "雀魂在中继之前就开着，请关掉重新打开一次，皮肤才会生效".into() } else { "已经在运行".into() });
    }
    let path = if s.game.is_empty() {
        let p = game::first().ok_or("没有找到雀魂客户端，请在「游戏与地址」里手动选择")?;
        settings::patch(json!({ "game": p }))?;
        p
    } else {
        s.game
    };
    game::launch(&path)?;
    let t = Instant::now();
    let mut steam_fallback = false;
    while t.elapsed() < Duration::from_secs(60) {
        if game::running().is_some() {
            return Ok("已启动".into());
        }
        if !steam_fallback && t.elapsed() >= Duration::from_secs(5) {
            steam_fallback = true;
            let _ = game::launch_via_steam(&path);
        }
        thread::sleep(Duration::from_millis(500));
    }
    Err("已经发出启动请求，但一分钟内没看到雀魂运行".into())
}

/// 服务页用的实时状态。
pub fn status() -> Value {
    let s = settings::get();
    let live = live();
    let (env, trusted) = (runtime::ready(), cert::installed());
    let ours = live.is_some_and(|l| l.0 == s.port);
    let row = |id: &str, status: &str, message: String| json!({"id": id, "status": status, "port": null, "pid": null, "started_ms": null, "message": message, "latency_ms": null});
    let on = |yes: bool| if yes { "running" } else { "stopped" };

    let query = os::listener_checked(s.port);
    let owner = query.as_ref().ok().and_then(|v| v.as_ref());
    let available = ours || (owner.is_none() && os::port_free(s.port));
    let message = if ours {
        format!("{} 由皮肤中继使用", s.port)
    } else if let Err(e) = &query {
        let state = if available { "可绑定" } else { "无法绑定" };
        format!("{} {state}，无法查询监听进程（{e}）", s.port)
    } else if available {
        format!("{} 空闲", s.port)
    } else if let Some((pid, name)) = &owner {
        format!("{} 被 {name}（PID {pid}）占用，启动时会自动换一个", s.port)
    } else {
        format!("{} 无法绑定，可能已被占用或被系统保留，启动时会自动换一个", s.port)
    };
    let mut port = row("port", on(available), message);
    port["port"] = json!(s.port);

    let mut relay = row("relay", "stopped", "还没启动".into());
    if let Some(r) = hold(&RELAY).as_ref() {
        relay["port"] = json!(r.port);
        relay["ready"] = json!(live.is_some() && r.state == "ready");
        if live.is_some() {
            let text = match (r.state, r.links) {
                ("ready", 0) => if r.web { "等待网页版连接".to_string() } else { "等待雀魂连接".into() },
                ("ready", n) => format!("已连上雀魂（{n} 条连接，本次 {} 局）", r.games),
                _ => "启动中".into(),
            };
            (relay["status"], relay["message"], relay["pid"], relay["started_ms"]) = (json!("running"), json!(text), json!(r.child.id()), json!(r.started_ms));
        } else {
            (relay["status"], relay["message"]) = (json!("error"), json!(if r.reason.is_empty() { "意外退出，请看日志" } else { &r.reason }));
        }
    } else if !s.web {
        if let Some((_rpid, ppid, pname)) = os::other_redirector(None) {
            relay["message"] = json!(format!("检测到其他客户端代理运行中（{pname} pid {ppid}），请先停止它再启动"));
        }
    }
    if let Some((p, _)) = live {
        relay["latency_ms"] = json!(os::ping(p));
    }

    let pid = if s.web { None } else { game::running() };
    let relay_links = hold(&RELAY).as_ref().filter(|_| live.is_some()).map_or(0, |r| r.links);
    let relay_started = hold(&RELAY).as_ref().filter(|_| live.is_some()).map(|r| r.started_ms);
    let game_started_before_relay = pid
        .and_then(os::started_ms)
        .zip(relay_started)
        .is_some_and(|(g, r)| g < r)
        && relay_links == 0;
    let linked = live.is_some() && relay_links > 0;
    let mut play = row(
        "game",
        if game_started_before_relay {
            "stopped"
        } else {
            on(pid.is_some() || linked)
        },
        match pid {
            Some(_) if game_started_before_relay => "雀魂已打开，但早于中继启动、尚未连接。请本局结束后关掉重开".into(),
            Some(_) if linked => "客户端已连接".into(),
            Some(_) => "客户端已打开，等待进入游戏连接".into(),
            None if linked => "网页版已连接".into(),
            None if s.web => format!("网页版 {}", s.site.trim_start_matches("https://").trim_end_matches('/')),
            None if s.game.is_empty() => "还没有设置客户端位置".into(),
            None => "没有运行".into(),
        },
    );
    (play["pid"], play["started_ms"]) = (json!(pid), json!(pid.and_then(os::started_ms)));

    json!({
        "services": [
            row("env", on(env), if env { "Python 3.12 与所需运行组件完整".into() } else { "有组件尚未就绪，可在「环境管理中心」一键安装".into() }),
            row("cert", on(trusted || s.web), if s.web { "网页版不用装证书".into() } else if trusted { "已安装，只在这台电脑有效".into() } else { "还没安装".into() }),
            port, relay, play,
        ],
        "trusted": trusted,
        "relay_connected": linked,
        "game_needs_restart": game_started_before_relay,
        "owner": owner.map(|(pid, name)| json!({"port": s.port, "pid": pid, "name": name, "ours": ours})),
        "checked_ms": os::now_ms(),
    })
}

/// 每一环对应的日志，取末尾若干行。
pub fn read_log(id: &str, lines: usize) -> Value {
    let names: &[&str] = match id {
        "env" => &["env.log"],
        "relay" => &["relay.log", "relay.old.log"],
        "study" => &["study.log"],
        "crash" => &["crash.log"],
        _ => &["chain.log"],
    };
    let read = |n: &&str| {
        let path = runtime::logs().join(n);
        let text = String::from_utf8_lossy(&fs::read(&path).ok()?).into_owned();
        let all: Vec<&str> = text.lines().collect();
        let at = fs::metadata(&path).ok()?.modified().ok()?.duration_since(std::time::UNIX_EPOCH).ok()?.as_millis() as u64;
        let tail: Vec<String> = all[all.len().saturating_sub(lines)..].iter().map(|l| clock(l)).collect();
        Some(json!({"path": path, "modified_ms": at, "lines": tail}))
    };
    json!({ "files": names.iter().filter_map(read).collect::<Vec<_>>() })
}
/// 日志行首的毫秒时间换成本地时刻。
fn clock(line: &str) -> String {
    match line.split_once(" | ").and_then(|(a, b)| a.parse::<u64>().ok().map(|ms| (ms, b))) {
        Some((ms, rest)) => {
            let t = local(ms);
            format!("{:02}-{:02} {:02}:{:02}:{:02} | {rest}", t[1], t[3], t[4], t[5], t[6])
        }
        None => line.into(),
    }
}
#[link(name = "kernel32")]
extern "system" {
    fn FileTimeToSystemTime(ft: *const u64, st: *mut [u16; 8]) -> i32;
    fn SystemTimeToTzSpecificLocalTime(tz: *const u8, utc: *const [u16; 8], local: *mut [u16; 8]) -> i32;
}
/// 年、月、星期、日、时、分、秒、毫秒
fn local(ms: u64) -> [u16; 8] {
    let (ft, mut utc, mut out) = ((ms + 11_644_473_600_000) * 10_000, [0u16; 8], [0u16; 8]);
    unsafe {
        FileTimeToSystemTime(&ft, &mut utc);
        SystemTimeToTzSpecificLocalTime(std::ptr::null(), &utc, &mut out);
    }
    out
}
