//! 一键恢复：从头到尾检查一遍，能自己修的直接修，修不了的说清楚要用户做什么。
//! 不动牌谱、模型和皮肤设置；坏掉的文件改名留底，不直接删。
use super::{
    cert, chain, feed, game, login,
    os::{self, Res},
    runtime, settings,
};
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    fs,
    path::Path,
    sync::{
        atomic::{AtomicBool, Ordering::Relaxed},
        Mutex,
    },
};
use tauri::{AppHandle, Emitter};

#[derive(Clone, Serialize)]
struct Item {
    id: &'static str,
    name: &'static str,
    /// running / ok / fixed / ask（要用户自己做）/ bad
    state: &'static str,
    detail: String,
}
static LAST: Mutex<Vec<Item>> = Mutex::new(Vec::new());
static BUSY: AtomicBool = AtomicBool::new(false);

enum End {
    Ok(String),
    Fixed(String),
    Ask(String),
}
use End::{Ask, Fixed, Ok as Good};

fn list() -> Vec<Item> {
    LAST.lock().unwrap_or_else(|e| e.into_inner()).clone()
}
pub fn state() -> Value {
    json!({"running": BUSY.load(Relaxed), "items": list()})
}
fn one(app: &AppHandle, id: &'static str, name: &'static str, f: impl FnOnce() -> Res<End>) {
    LAST.lock().unwrap_or_else(|e| e.into_inner()).push(Item { id, name, state: "running", detail: String::new() });
    let _ = app.emit("repair", state());
    let (state_, detail) = match f() {
        Ok(Good(t)) => ("ok", t),
        Ok(Fixed(t)) => ("fixed", t),
        Ok(Ask(t)) => ("ask", t),
        Err(e) => ("bad", e),
    };
    runtime::log("chain.log", &format!("{} | 恢复 {id} | {state_} | {detail}", os::now_ms()));
    if let Some(i) = LAST.lock().unwrap_or_else(|e| e.into_inner()).last_mut() {
        (i.state, i.detail) = (state_, detail);
    }
    let _ = app.emit("repair", state());
}

pub fn run(app: &AppHandle) -> Res<Value> {
    if runtime::busy() || chain::busy() || BUSY.swap(true, Relaxed) {
        return Err("正在安装或启动，请等它结束再恢复".into());
    }
    LAST.lock().unwrap_or_else(|e| e.into_inner()).clear();
    one(app, "process", "残留进程", || {
        let was = chain::relay_running();
        chain::stop();
        super::tray::close_hud(app);
        super::tray::stop_owned_hud_backend();
        let n = os::kill_inside(&runtime::folder(), None);
        Ok(match (was, n) {
            (_, n) if n > 0 => Fixed(format!("结束了 {n} 个本程序遗留的后台进程（未影响其他软件）")),
            (true, _) => Good("本程序服务已安全停止，恢复完再启动".into()),
            _ => Good("没有残留".into()),
        })
    });
    one(app, "folder", "安装位置", folder);
    one(app, "settings", "设置和存档", saved);
    one(app, "network", "网络和时间", network);
    one(app, "env", "运行环境", || {
        let was = runtime::ready();
        let out = login::key().is_none();
        let bad = runtime::verify();
        chain::install(app, false, |_| ())?;
        Ok(match (bad, was) {
            (0, _) if out => Good("组件完整，登录后会自动放好脚本".into()),
            (0, _) if was => Good("全部文件核对无误，启动检查通过".into()),
            (0, _) => Fixed("补齐了缺少的组件，启动检查通过".into()),
            (n, _) => Fixed(format!("重新装了 {n} 个损坏的组件，启动检查通过")),
        })
    });
    one(app, "cert", "本机证书", certificate);
    one(app, "port", "端口", || {
        let before = settings::get().port;
        let text = chain::port()?;
        Ok(if settings::get().port == before { Good(text) } else { Fixed(text) })
    });
    one(app, "hud", "实时悬浮窗 (HUD)", || {
        if login::key().is_none() {
            return Ok(Good("登录后自动校验悬浮窗脚本与页面".into()));
        }
        let _ = runtime::unpack();
        let dir = super::tray::find_consumer_runtime_dir();
        let has_server = dir.as_ref().is_some_and(|d| d.join("backend/server.py").is_file());
        let has_dist = dir.as_ref().is_some_and(|d| d.join("dist-hud/index.html").is_file());
        let has_vendor = dir.as_ref().is_some_and(|d| d.join("vendor/core/rules/shanten.py").is_file());
        if has_server && has_dist && has_vendor {
            let port = super::tray::hud_port();
            if super::tray::probe_backend_health(port).is_some() {
                Ok(Good(format!("悬浮窗后端与页面完整，服务已在端口 {port} 就绪")))
            } else {
                Ok(Good("悬浮窗后端、依赖与页面完整，启动时会自动拉起".into()))
            }
        } else {
            Ok(Ask("悬浮窗组件不完整，请前往「环境管理中心」点击「一键维修异常环境」补齐".into()))
        }
    });
    one(app, "game", "雀魂", play);
    BUSY.store(false, Relaxed);
    let _ = app.emit("repair", state());
    let _ = app.emit("status", chain::status());
    Ok(state())
}

fn folder() -> Res<End> {
    let home = os::home();
    let probe = home.join("写入测试.tmp");
    let test = || fs::create_dir_all(&home).and_then(|_| fs::write(&probe, b"ok")).and_then(|_| fs::remove_file(&probe));
    let mut eased = false;
    if test().is_err() {
        // 权限被改坏了（换系统、从别的电脑拷来、安全软件）：只把我们自己的文件夹恢复成默认权限
        let _ = os::hidden(&os::system32("icacls.exe")).arg(&home).args(["/reset", "/T", "/C", "/Q"]).output();
        test().map_err(|e| format!("{} 写不进去（{e}）。请把这个文件夹加入安全软件的信任区，或在「安装位置」换一个文件夹", home.display()))?;
        eased = true;
    }
    // 设置文件被标成只读时保存不了
    for f in fs::read_dir(&home).into_iter().flatten().flatten() {
        if let Ok(m) = f.metadata().map(|m| (m.is_file(), m.permissions())).map(|(is, p)| (is && p.readonly(), p)) {
            if let (true, mut p) = m {
                #[allow(clippy::permissions_set_readonly_false)]
                p.set_readonly(false);
                eased |= fs::set_permissions(f.path(), p).is_ok();
            }
        }
    }
    if let Some(p) = os::lost() {
        return Ok(Ask(format!("找不到原来的安装位置 {p}。如果在移动硬盘上，插好后重新打开软件；不用了就点「改回默认位置」")));
    }
    let free = os::free_space(&home).unwrap_or(u64::MAX);
    if free < 500 << 20 {
        return Ok(Ask(format!("这个盘只剩 {} MB，建议清理磁盘或换一个盘", free >> 20)));
    }
    if eased {
        return Ok(Fixed("恢复了文件夹的写入权限".into()));
    }
    Ok(Good(format!("可以读写，还剩 {:.1} GB", free as f64 / 1e9)))
}

fn put_aside(path: &Path) -> bool {
    let bad = path.with_extension(format!("坏的-{}", os::now_ms()));
    fs::rename(path, bad).is_ok()
}
fn saved() -> Res<End> {
    let home = os::home();
    let mut fixed = Vec::new();
    let mut check = |path: std::path::PathBuf, what: &str| {
        if let Ok(raw) = fs::read(&path) {
            if serde_json::from_slice::<Value>(&raw).map_or(true, |v| !v.is_object()) && put_aside(&path) {
                fixed.push(what.to_string());
            }
        }
    };
    check(home.join("settings.json"), "软件设置");
    check(home.join("login.json"), "登录记录");
    check(home.join("cache").join("board.json"), "新闻缓存");
    let relay = runtime::relay_data();
    check(relay.join("majsoul_tables.json"), "皮肤数据");
    for f in fs::read_dir(relay.join("account")).into_iter().flatten().flatten() {
        if f.path().extension().is_some_and(|e| e == "json") {
            check(f.path(), "皮肤存档");
        }
    }
    // 重新写一遍：补上缺的设置，皮肤开关也一起写给中继
    settings::reload();
    settings::patch(json!({})).or_else(|_| settings::reset())?;
    let _ = fs::remove_dir_all(home.join("download"));
    Ok(if fixed.is_empty() { Good("都能正常读取".into()) } else { Fixed(format!("{} 读不出来，已改用备份或默认值，坏文件改名留着", fixed.join("、"))) })
}

fn network() -> Res<End> {
    // 主板电池没电时时间会回到几年前，所有加密连接都会失败
    if os::now_ms() < 1_797_200_000_000 {
        return Ok(Ask("电脑时间比实际早很多，所有加密连接都会失败。请在 Windows 设置的「日期和时间」里点「立即同步」".into()));
    }
    match feed::board(true) {
        Ok(v) if v["offline"].is_null() => {
            let gap = v["board"]["at"].as_u64().unwrap_or_else(os::now_ms).abs_diff(os::now_ms());
            let via = super::routes::active_group();
            let tag = if via.is_empty() { String::new() } else { format!("（{}）", super::routes::group_label(via)) };
            Ok(if gap > 10 * 60_000 {
                Ask(format!("电脑时间差了 {} 分钟，安全连接可能失败。请在 Windows 设置的「日期和时间」里点「立即同步」", gap / 60_000))
            } else {
                Good(format!("能连上登录服务{tag}，时间准确"))
            })
        }
        Ok(v) => Ok(Ask(format!("三条线路均连不上登录服务：{}。可以在登录页切换备用线路或开关代理再试", v["offline"].as_str().unwrap_or("网络错误")))),
        Err(e) => Ok(Ask(format!("三条线路均连不上登录服务：{e}。可以在登录页切换备用线路或开关代理再试"))),
    }
}

fn certificate() -> Res<End> {
    let web = settings::get().web;
    if login::key().is_none() && !cert::made() {
        return Ok(Good("登录后会自动生成".into()));
    }
    let remade = match cert::healthy() {
        true => false,
        false => {
            cert::renew()?;
            true
        }
    };
    Ok(match (web, cert::installed(), remade) {
        (false, false, _) => Ask("客户端方式要装证书，点「安装证书」看说明后再装；不想装可以改用网页版".into()),
        (_, _, true) => Fixed("证书文件坏了，已重新生成".into()),
        (true, _, _) => Good("只给网页版窗口用，不装进系统".into()),
        _ => Good("已安装，文件完整".into()),
    })
}

fn play() -> Res<End> {
    let s = settings::get();
    let closed = game::close_old_web(&format!("{} {}", s.port, cert::pin().unwrap_or_default()))?;
    if s.web {
        return match game::browser() {
            Some(_) if closed => Ok(Fixed("关掉了用旧端口的网页版窗口，重新启动就会打开新的".into())),
            Some(p) => Ok(Good(format!("网页版，用 {} 打开", if p.to_lowercase().contains("edge") { "Edge" } else { "Chrome" }))),
            None => Ok(Ask("没有找到 Edge 或 Chrome，请先装一个".into())),
        };
    }
    let why = if s.game.is_empty() { "还没有设置客户端位置".to_string() } else {
        match game::check(&s.game) {
            Ok(()) => return Ok(Good("客户端位置正确，签名正常".into())),
            Err(e) => e,
        }
    };
    match game::find() {
        Some(p) => {
            settings::patch(json!({"game": p}))?;
            Ok(Fixed(format!("重新找到了客户端：{p}")))
        }
        None => Ok(Ask(format!("{why}，也没有自动找到。请手动选择，或者改用网页版"))),
    }
}

/// 给群主看的诊断文件：系统、设置、各项状态和最近的日志。QQ 号和 Windows 用户名会遮掉。
pub fn report(version: &str) -> Res<String> {
    let s = settings::get();
    let win = |n: &str| os::registry(os::HKLM, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", n).unwrap_or_default();
    let mut t = format!(
        "麻将科技 {version} 诊断\n系统：{} {} 内部版本 {} {}\nWebView2：{}\n位置：{}（剩余 {} MB）{}\n方式：{}  端口：{}  下载来源：{}\n\n",
        win("ProductName"), win("DisplayVersion"), win("CurrentBuildNumber"), std::env::var("PROCESSOR_ARCHITECTURE").unwrap_or_default(),
        tauri::webview_version().unwrap_or_else(|e| e.to_string()),
        os::home().display(), os::free_space(&os::home()).unwrap_or(0) >> 20, os::lost().map_or(String::new(), |p| format!("，原来的位置 {p} 找不到")),
        if s.web { format!("网页版 {}", s.site) } else { format!("客户端 {}", s.game) }, s.port, s.mirror,
    );
    let pretty = |v: Value| serde_json::to_string_pretty(&v).unwrap_or_default();
    t += &format!("【状态】\n{}\n\n【运行环境】\n{}\n\n【上次恢复】\n{}\n", pretty(chain::status()), pretty(runtime::state()), pretty(state()));
    for id in ["chain", "env", "relay", "study", "crash"] {
        for f in chain::read_log(id, 300)["files"].as_array().into_iter().flatten().take(1) {
            let lines: Vec<&str> = f["lines"].as_array().into_iter().flatten().filter_map(|l| l.as_str()).collect();
            t += &format!("\n【日志 {id}】\n{}\n", lines.join("\n"));
        }
    }
    let qq = fs::read(os::home().join("login.json")).ok().and_then(|b| serde_json::from_slice::<Value>(&b).ok());
    let mut hide: Vec<String> = ["qq", "device"].iter().filter_map(|k| qq.as_ref()?[k].as_str().map(Into::into)).collect();
    hide.extend(std::env::var("USERNAME"));
    for h in hide.iter().filter(|h| h.len() > 2) {
        t = t.replace(h.as_str(), "***");
    }
    let path = runtime::logs().join("诊断.txt");
    os::write(&path, format!("\u{feff}{}", t.replace('\n', "\r\n")).as_bytes())?;
    os::open(&path.to_string_lossy())?;
    Ok(path.to_string_lossy().into())
}
