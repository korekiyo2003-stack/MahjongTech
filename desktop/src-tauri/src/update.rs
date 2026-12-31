//! 软件更新。新版由群主在管理页发布，消费端下载后核对两次：云端清单里的 SHA-256，和程序末尾 build.ps1 签的名。
//! 换程序时旧的改名留着；新版 90 秒内没把界面打开就自动换回来，这个版本以后不再自动装。
use super::{
    chain, feed, login, net,
    os::{self, Res},
    runtime, settings,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::{Read, Seek, SeekFrom},
    path::{Path, PathBuf},
    process::Command,
    sync::{
        atomic::{AtomicBool, AtomicI64, AtomicU64, Ordering::Relaxed},
        Mutex,
    },
    time::Duration,
};
use tauri::{AppHandle, Emitter};

const NOW: &str = env!("CARGO_PKG_VERSION");
const TAIL: u64 = 88;
static BUSY: AtomicBool = AtomicBool::new(false);
static DONE: AtomicI64 = AtomicI64::new(0);
static WHY: Mutex<String> = Mutex::new(String::new());
// 下载完成、撤回和安装都要同时操作 ready.txt 与 new.exe。
static STAGED: Mutex<()> = Mutex::new(());
/// 站内一键升级向导的实时阶段："" / checking / downloading / verifying / stopping / installing / restarting / error
static STAGE: Mutex<(&'static str, String)> = Mutex::new(("", String::new()));

fn set_stage(app: &AppHandle, stage: &'static str, detail: impl Into<String>) {
    *STAGE.lock().unwrap_or_else(|e| e.into_inner()) = (stage, detail.into());
    tell(app);
}

fn dir() -> PathBuf {
    os::home().join("update")
}
/// 下载好、核对过、等着换上的新版
fn ready() -> PathBuf {
    dir().join("new.exe")
}
fn number(v: &str) -> Option<[u32; 3]> {
    let mut n = v.split('.').map(|x| x.parse().ok());
    let out = [n.next()??, n.next()??, n.next()??];
    n.next().is_none().then_some(out)
}
fn newer(v: &str) -> bool {
    number(v).zip(number(NOW)).is_some_and(|(a, b)| a > b)
}

/// 程序末尾 88 字节：标记 8、版本号 16、签名 64。签的是版本号和前面全部内容的 SHA-256。
fn sealed(path: &Path) -> Res<String> {
    const BAD: &str = "这不是群主发布的麻将科技程序，或者文件不完整";
    let mut f = fs::File::open(path).map_err(|e| format!("读不了文件：{e}"))?;
    let size = f.metadata().map_err(|e| e.to_string())?.len();
    if !(1_000_000..100_000_000).contains(&size) {
        return Err(BAD.into());
    }
    let mut tail = [0u8; TAIL as usize];
    f.seek(SeekFrom::End(-(TAIL as i64))).and_then(|_| f.read_exact(&mut tail)).map_err(|_| BAD)?;
    f.rewind().map_err(|_| BAD)?;
    let version = std::str::from_utf8(&tail[8..24]).map_err(|_| BAD)?.trim_end_matches('\0').to_string();
    let mark: &[u8; 64] = tail[24..].try_into().map_err(|_| BAD)?;
    let (mut h, mut left, mut buf) = (Sha256::new(), size - TAIL, vec![0u8; 1 << 18]);
    while left > 0 {
        let n = (left as usize).min(buf.len());
        f.read_exact(&mut buf[..n]).map_err(|_| BAD)?;
        h.update(&buf[..n]);
        left -= n as u64;
    }
    let text = format!("mahjongtech-app\n{version}\n{}", net::hex(h.finalize()));
    if &tail[..8] != b"MTSEAL1\0" || number(&version).is_none() || !login::signed(text.as_bytes(), mark) {
        return Err(BAD.into());
    }
    Ok(version)
}

/// At first launch after a legacy in-place update, the previous binary leaves
/// the signed package in its configured home until the new UI acknowledges it.
/// No calls to settings, logging or os::home here (home is still resolving).
pub(super) fn matches_installed_update(dir: &Path) -> bool {
    let staged = dir.join("new.exe");
    if fs::read_to_string(dir.join("ready.txt")).as_deref().ok() != Some(NOW)
        || sealed(&staged).as_deref().ok() != Some(NOW) {
        return false;
    }
    let Ok(running) = std::env::current_exe() else { return false };
    matches!((net::sha256_file(&running), net::sha256_file(&staged)), (Ok(a), Ok(b)) if a == b)
}

fn skipped() -> String {
    fs::read_to_string(dir().join("skip.txt")).unwrap_or_default()
}
/// 换上过、但没打开成的版本。界面上要说明，也不再自动装。
pub fn state() -> Value {
    let r = feed::release();
    let latest = r.as_ref().and_then(|r| r["version"].as_str()).unwrap_or(NOW).to_string();
    let waiting = fs::read_to_string(dir().join("ready.txt")).ok().filter(|v| *v == latest && newer(v) && ready().is_file());
    let (stage, stage_detail) = STAGE.lock().unwrap_or_else(|e| e.into_inner()).clone();
    json!({
        "now": NOW,
        "latest": latest,
        "newer": newer(&latest),
        "notes": r.as_ref().map(|r| r["notes"].clone()),
        "history": feed::history(),
        "relay": chain::relay_running(),
        "bytes": r.as_ref().map(|r| r["bytes"].clone()),
        "ready": waiting,
        "busy": BUSY.load(Relaxed),
        "done": DONE.load(Relaxed).max(0),
        "failed": skipped(),
        "error": *WHY.lock().unwrap_or_else(|e| e.into_inner()),
        "stage": stage,
        "stage_detail": stage_detail,
    })
}
fn tell(app: &AppHandle) {
    let _ = app.emit("update", state());
}

fn get(app: &AppHandle) -> Res<()> {
    let r = feed::release().ok_or("没有可用的新版")?;
    let (Some(version), Some(sha), Some(bytes)) = (r["version"].as_str(), r["sha256"].as_str(), r["bytes"].as_u64()) else { return Err("新版信息不完整".into()) };
    if !newer(version) {
        return Err("已经是最新版".into());
    }
    if BUSY.swap(true, Relaxed) {
        return Ok(());
    }
    DONE.store(0, Relaxed);
    let last = AtomicU64::new(0);
    let result = (|| {
        let urls = super::routes::app_download_urls(sha, &feed::release_mirrors());
        set_stage(app, "downloading", format!("正在下载麻将科技 {version}"));
        let part = dir().join(format!("{sha}.part"));
        net::download(&urls, &part, bytes, sha, &|n| {
            DONE.fetch_add(n, Relaxed);
            let now = os::now_ms();
            if now > last.load(Relaxed) + 200 {
                last.store(now, Relaxed);
                tell(app);
            }
            true
        })?;
        set_stage(app, "verifying", "正在核验 SHA-256 完整性与官方数字签名");
        std::thread::sleep(Duration::from_millis(260));
        let _guard = STAGED.lock().unwrap_or_else(|e| e.into_inner());
        keep(&part, version)
    })();
    BUSY.store(false, Relaxed);
    *WHY.lock().unwrap_or_else(|e| e.into_inner()) = result.as_ref().err().cloned().unwrap_or_default();
    if let Err(e) = &result {
        set_stage(app, "error", e.clone());
    } else {
        set_stage(app, "", "");
    }
    result
}
/// 核对签名后放到等着换上的位置。
fn keep(file: &Path, expect: &str) -> Res<()> {
    let v = sealed(file)?;
    if v != expect {
        return Err("新版的版本号和清单不一致".into());
    }
    let dst = ready();
    let _ = fs::remove_file(&dst);
    fs::rename(file, &dst).map_err(|e| format!("写不进磁盘：{e}"))?;
    os::write(&dir().join("ready.txt"), v.as_bytes())
}

fn release_response(body: &Value, check: &str, now: u64) -> Option<Value> {
    // 旧 Worker 会忽略 check，只有实时请求返回的近期签名公告可用于兼容。
    let current = match body["kind"].as_str()? {
        "release" => body["check"].as_str()? == check,
        "board" => body["at"].as_u64()?.abs_diff(now) <= 60_000,
        _ => false,
    };
    let release = body.get("release")?;
    (current && (release.is_object() || release.is_null())).then(|| release.clone())
}

/// 安装前必须向主线确认，镜像和离线公告可能仍包含已撤回的版本。
fn current_release(timeout: Duration) -> Res<Value> {
    let check = os::token()?;
    let (tx, rx) = std::sync::mpsc::channel();
    for ep in super::routes::endpoints_for("overseas") {
        let (tx, check) = (tx.clone(), check.clone());
        std::thread::spawn(move || {
            let url = format!("{}?check={check}", super::routes::board_url(&ep));
            let Ok(raw) = net::fetch(&url, 4 << 20) else { return };
            let Ok(letter) = serde_json::from_slice::<Value>(&raw) else { return };
            let (Some(body), Some(mark)) = (letter["body"].as_str(), letter["signature"].as_str()) else { return };
            if !login::verify(body, mark) { return; }
            let Ok(body) = serde_json::from_str::<Value>(body) else { return };
            if let Some(r) = release_response(&body, &check, os::now_ms()) {
                let _ = tx.send(r);
            }
        });
    }
    drop(tx);
    rx.recv_timeout(timeout).map_err(|_| "暂时无法确认更新是否仍在发放，已保留更新包，请联网后重试".into())
}

fn reconcile_pending(folder: &Path, release: &Value) -> Res<bool> {
    let (mark, file) = (folder.join("ready.txt"), folder.join("new.exe"));
    let Ok(version) = fs::read_to_string(&mark) else { return Ok(false) };
    // 升级后的首次启动由 opened() 写入回执并清理文件。
    if !newer(&version) { return Ok(false); }
    if release["version"].as_str() == Some(version.as_str())
        && fs::metadata(&file).is_ok_and(|m| Some(m.len()) == release["bytes"].as_u64())
        && release["sha256"] == net::sha256_file(&file)?
    {
        return Ok(true);
    }
    fs::remove_file(mark).map_err(|e| e.to_string())?;
    let _ = fs::remove_file(file);
    Ok(false)
}

fn confirm_pending(timeout: Duration) -> Res<()> {
    if reconcile_pending(&dir(), &current_release(timeout)?)? {
        Ok(())
    } else {
        Err("更新已撤回、发生变化或文件不完整，请重新检查更新".into())
    }
}

fn refresh() -> Res<Value> {
    let result = feed::board(true)?;
    let board = &result["board"];
    // 签名公告明确撤回后立即清理。旧镜像、读本地缓存及网络失败都保留文件。
    if result["offline"].is_null() && board["at"].as_u64().is_some_and(|at| at.abs_diff(os::now_ms()) <= 60_000) {
        if let Some(release) = board.get("release") {
            let _guard = STAGED.lock().unwrap_or_else(|e| e.into_inner());
            reconcile_pending(&dir(), release)?;
        }
    }
    Ok(result)
}

// Only touch files created by this swap. In particular, an unrelated sibling
// ending in .old must never be treated as our backup.
fn replace_prepared(exe: &Path, staged: &Path, start: impl FnOnce(&Path) -> Res<()>) -> Res<PathBuf> {
    let backup = exe.with_extension(format!("mt-{}-{}.old", NOW, os::token()?));
    fs::rename(exe, &backup).map_err(|e| format!("无法保留旧版，请检查文件夹写权限：{e}"))?;
    let attempt = fs::rename(staged, exe).map_err(|e| format!("无法替换程序：{e}"))
        .and_then(|_| start(&backup));
    if let Err(msg) = attempt {
        fs::rename(&backup, exe).map_err(|e| format!("{msg}。自动恢复失败（{e}），旧程序保留在 {}", backup.display()))?;
        return Err(msg);
    }
    Ok(backup)
}

/// 把程序换成等着的新版，并打开它。返回后当前进程要马上退出。
fn swap() -> Res<()> {
    let new = ready();
    let version = sealed(&new)?;
    if !newer(&version) || !fs::read_to_string(dir().join("ready.txt")).is_ok_and(|v| v == version) {
        return Err("待安装的版本不一致，请重新检查更新".into());
    }
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    // Finish copying to the destination volume and verify the exact staged bytes
    // before touching the running file. A failed copy cannot take down the old app.
    let staged = exe.with_extension(format!("mt-{}.tmp", os::token()?));
    let mut target = fs::File::create_new(&staged).map_err(|e| format!("请将软件放在可写目录：{e}"))?;
    let result = (|| {
        let mut input = fs::File::open(&new).map_err(|e| e.to_string())?;
        std::io::copy(&mut input, &mut target).and_then(|_|target.sync_all())
            .map_err(|e| format!("保存新版失败，原程序未改动：{e}"))?;
        drop(target);
        if sealed(&staged)? != version || net::sha256_file(&staged)? != net::sha256_file(&new)? {
            return Err("复制后的版本或摘要不一致，原程序未改动".into());
        }
        let opened = dir().join("opened.txt");
        if opened.exists() { fs::remove_file(opened).map_err(|e|format!("无法重置启动回执：{e}"))?; }
        let me = std::process::id().to_string();
        let old = replace_prepared(&exe, &staged, |backup| {
            let mut child = Command::new(&exe).args(["--after", &me]).spawn()
                .map_err(|e| format!("新版打不开：{e}"))?;
            if let Err(e) = Command::new(backup).args(["--guard", &child.id().to_string(), &version]).arg(&exe).spawn() {
                // Only the child we just launched, still waiting on --after.
                if child.kill().is_ok() { let _ = child.wait(); }
                return Err(format!("无法启动回退保护：{e}"));
            }
            Ok(())
        })?;
        runtime::log("crash.log", &format!("更新 {NOW} → {version}，保留 {}", old.display()));
        Ok(())
    })();
    if result.is_err() { let _ = fs::remove_file(&staged); }
    result
}
/// 由旧程序执行：--guard <新进程> <新版本> <程序位置>
pub fn guard(args: &[String]) {
    let [pid, version, exe] = args else { return };
    let (pid, exe) = (pid.parse().unwrap_or(0), PathBuf::from(exe));
    let opened = || fs::read_to_string(dir().join("opened.txt")).is_ok_and(|v| v == *version);
    for _ in 0..90 {
        if opened() {
            return;
        }
        // 新版已经退出，又没打开过界面
        if os::exe_of(pid).is_none() {
            std::thread::sleep(Duration::from_secs(1));
            if opened() {
                return;
            }
            break;
        }
        std::thread::sleep(Duration::from_secs(1));
    }
    os::kill(pid, &exe.file_name().unwrap_or_default().to_string_lossy());
    std::thread::sleep(Duration::from_millis(500));
    let _ = os::write(&dir().join("skip.txt"), version.as_bytes());
    let _ = fs::remove_file(ready());
    let Ok(me) = std::env::current_exe() else { return };
    let ok = (0..20).any(|_| {
        std::thread::sleep(Duration::from_millis(250));
        fs::copy(&me, &exe).is_ok()
    });
    runtime::log("crash.log", &format!("{} | 新版 {version} 没有打开界面，{}", os::now_ms(), if ok { "已换回旧版" } else { "换回旧版也没成功" }));
    if ok {
        let _ = Command::new(&exe).args(["--after", &std::process::id().to_string()]).spawn();
    }
}
/// 界面打开了：告诉守着的旧程序不用换回去。
pub fn opened() {
    static ONCE: AtomicBool = AtomicBool::new(false);
    if ONCE.swap(true, Relaxed) {
        return;
    }
    let mark = dir().join("ready.txt");
    if fs::read_to_string(&mark).is_ok_and(|v| v == NOW) {
        let _ = os::write(&dir().join("opened.txt"), NOW.as_bytes());
        for f in [mark, ready(), dir().join("skip.txt")] {
            let _ = fs::remove_file(f);
        }
    }
    // Keep the uniquely named rollback file for manual recovery.
}
/// 打开软件、还没建窗口时调用。换上了新版就返回 true，当前进程该退出了。
pub fn settle() -> bool {
    let _guard = STAGED.lock().unwrap_or_else(|e| e.into_inner());
    let Ok(v) = fs::read_to_string(dir().join("ready.txt")) else { return false };
    if !newer(&v) || v == skipped() || !settings::get().auto_update {
        return false;
    }
    match confirm_pending(Duration::from_secs(3)).and_then(|_| swap()) {
        Ok(()) => true,
        Err(e) => {
            runtime::log("crash.log", &format!("{} | 更新没有成功：{e}", os::now_ms()));
            // 文件好的就留着，只是这次换不上；界面上说明原因，不用重新下载
            if sealed(&ready()).is_err() {
                let _ = fs::remove_file(ready());
            }
            *WHY.lock().unwrap_or_else(|e| e.into_inner()) = e;
            false
        }
    }
}
/// 开着软件时留意新版。选了自动更新就在后台下载好，下次打开时换上；手动的只提醒。失败后过半小时再试。
pub fn watch(app: AppHandle) {
    std::thread::spawn(move || {
        let (mut told, mut retry, mut asked) = (String::new(), 0, 0);
        let mut first = true;
        loop {
            std::thread::sleep(Duration::from_secs(if first { 2 } else { 10 }));
            first = false;
            // 首页没开着也要能收到补丁：自己每半小时问一次
            if os::now_ms() > asked + 30 * 60_000 {
                asked = os::now_ms();
                let _ = refresh();
            }
            let Some(v) = feed::release().and_then(|r| r["version"].as_str().map(String::from)).filter(|v| newer(v)) else { continue };
            if told != v {
                told = v.clone();
                tell(&app);
            }
            let have = fs::read_to_string(dir().join("ready.txt")).is_ok_and(|r| r == v) && ready().is_file();
            if settings::get().auto_update && !have && v != skipped() && os::now_ms() > retry && get(&app).is_err() {
                retry = os::now_ms() + 30 * 60_000;
            }
        }
    });
}
fn apply(app: &AppHandle, local: Option<(&Path, &str)>) -> Res<()> {
    let _guard = STAGED.lock().unwrap_or_else(|e| e.into_inner());
    if chain::busy() || runtime::busy() {
        return Err("正在安装或启动，请等它结束再更新".into());
    }
    // 用户明确选择的本地签名程序支持离线安装，自动下载的包要重新确认发放状态。
    if let Some((path, version)) = local {
        fs::create_dir_all(dir()).map_err(|e| e.to_string())?;
        let part = dir().join("picked.part");
        fs::copy(path, &part).map_err(|e| format!("写不进磁盘：{e}"))?;
        keep(&part, version)?;
    } else {
        set_stage(app, "verifying", "正在确认更新仍在发放并核对文件");
        if let Err(e) = confirm_pending(Duration::from_secs(12)) {
            set_stage(app, "error", e.clone());
            return Err(e);
        }
    }
    set_stage(app, "stopping", "正在安全停止皮肤中继与悬浮窗");
    chain::stop();
    super::tray::close_hud(app);
    super::tray::stop_owned_hud_backend();
    std::thread::sleep(Duration::from_millis(260));
    set_stage(app, "installing", "正在替换主程序文件（保留全部牌谱、模型与设置）");
    if let Err(e) = swap() {
        set_stage(app, "error", e.clone());
        return Err(e);
    }
    set_stage(app, "restarting", "安装完成，正在自动启动新版程序…");
    std::thread::sleep(Duration::from_millis(450));
    app.exit(0);
    Ok(())
}
pub fn handle(app: &AppHandle, owner: isize, op: &str) -> Res<Value> {
    match op {
        "state" => {}
        "check" => {
            let r = refresh()?;
            tell(app);
            if let Some(e) = r["offline"].as_str() {
                return Err(format!("连不上更新服务：{e}"));
            }
        }
        "get" => get(app)?,
        "apply" => apply(app, None)?,
        // 站内一键升级：分阶段推送 Setup 向导进度，自动完成检查→下载→验签→替换→重启
        "install" => {
            *WHY.lock().unwrap_or_else(|e| e.into_inner()) = String::new();
            set_stage(app, "checking", "正在核对最新版本与最优下载线路");
            if feed::release().is_none() {
                let _ = refresh();
            }
            let want = match feed::release().and_then(|r| r["version"].as_str().map(String::from)) {
                Some(v) => v,
                None => {
                    set_stage(app, "error", "没有可用的新版");
                    return Err("没有可用的新版".into());
                }
            };
            if !newer(&want) {
                set_stage(app, "", "");
                return Err("已经是最新版".into());
            }
            let is_ready = || fs::read_to_string(dir().join("ready.txt")).is_ok_and(|v| v == want) && ready().is_file();
            if !is_ready() {
                if BUSY.load(Relaxed) {
                    set_stage(app, "downloading", format!("正在下载麻将科技 {want}"));
                    for _ in 0..480 {
                        if !BUSY.load(Relaxed) {
                            break;
                        }
                        std::thread::sleep(Duration::from_millis(250));
                    }
                }
                if !is_ready() {
                    get(app)?;
                }
            } else {
                set_stage(app, "verifying", "更新包已就绪，正在复核数字签名");
                std::thread::sleep(Duration::from_millis(260));
            }
            apply(app, None)?
        }
        "file" => {
            let picked = os::pick(owner, "选择新版的麻将科技程序", "麻将科技程序|*.exe", false);
            let Some(p) = picked.first() else { return Ok(Value::Null) };
            let v = sealed(p)?;
            if !newer(&v) {
                return Err(format!("这个文件是 {v}，现在用的是 {NOW}，不用更新"));
            }
            apply(app, Some((p, &v)))?
        }
        _ => return Err("不支持这个操作".into()),
    }
    Ok(state())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn file_swap_keeps_unrelated_old_and_restores_on_failure() {
        let home=std::env::temp_dir().join(format!("用户 更新-{}",os::token().unwrap()));
        fs::create_dir_all(&home).unwrap();
        let exe=home.join("示例.exe");
        let staged=home.join("stage.tmp");
        let other=exe.with_extension("old");
        fs::write(&other,b"user").unwrap();
        fs::write(&exe,b"original").unwrap();
        assert!(replace_prepared(&exe,&staged,|_|panic!("no stage")).is_err());
        assert_eq!(fs::read(&exe).unwrap(),b"original");
        fs::write(&staged,b"next").unwrap();
        assert!(replace_prepared(&exe,&staged,|_|Err("simulated launch failure".into())).is_err());
        assert_eq!(fs::read(&exe).unwrap(),b"original");
        fs::write(&staged,b"next").unwrap();
        let kept=replace_prepared(&exe,&staged,|_|Ok(())).unwrap();
        assert_eq!(fs::read(kept).unwrap(),b"original");
        assert_eq!(fs::read(&exe).unwrap(),b"next");
        assert_eq!(fs::read(other).unwrap(),b"user");
        fs::remove_dir_all(home).unwrap();
    }
    #[test]
    fn installation_needs_a_fresh_confirmation() {
        let current = json!({"kind":"release", "check":"nonce", "release":null});
        assert_eq!(release_response(&current, "nonce", 100_000), Some(Value::Null));
        assert!(release_response(&current, "other", 100_000).is_none());
        assert!(release_response(&json!({"kind":"release","check":"nonce"}), "nonce", 100_000).is_none());
        let old_server = json!({"kind":"board","at":100_000,"release":{"version":"99.0.0"}});
        assert!(release_response(&old_server, "nonce", 102_000).is_some());
        assert!(release_response(&old_server, "nonce", 165_000).is_none());
    }
    #[test]
    fn withdrawn_or_changed_update_cannot_be_installed() {
        let folder = std::env::temp_dir().join(format!("mt-release-{}-{}", std::process::id(), os::now_ms()));
        fs::create_dir(&folder).unwrap();
        let (mark, file) = (folder.join("ready.txt"), folder.join("new.exe"));
        for changed in [Value::Null, json!({"version":"99.0.0", "bytes":4, "sha256":"different"})] {
            fs::write(&mark, "99.0.0").unwrap();
            fs::write(&file, b"data").unwrap();
            let valid = json!({"version":"99.0.0", "bytes":4, "sha256":net::sha256_file(&file).unwrap()});
            assert!(reconcile_pending(&folder, &valid).unwrap());
            assert!(!reconcile_pending(&folder, &changed).unwrap());
            assert!(!mark.exists() && !file.exists());
        }
        fs::remove_dir(folder).unwrap();
    }
    #[test]
    fn versions() {
        assert_eq!(number("1.20.3"), Some([1, 20, 3]));
        assert!(number("1.2").is_none() && number("1.2.3.4").is_none() && number("a.b.c").is_none());
        assert!(newer("99.0.0") && !newer(NOW) && !newer("0.0.1"));
    }
    #[test]
    fn unsigned_files_are_refused() {
        let p = std::env::temp_dir().join(format!("mt-seal-{}.exe", std::process::id()));
        let mut raw = vec![7u8; 1_100_000];
        raw.extend(b"MTSEAL1\x0099.0.0\0\0\0\0\0\0\0\0\0\0");
        raw.extend([1u8; 64]);
        fs::write(&p, &raw).unwrap();
        assert!(sealed(&p).is_err());
        fs::remove_file(p).unwrap();
    }
    /// 编好的成品：MT_SEALED=路径 cargo test --release -- --ignored sealed_build
    #[test]
    #[ignore]
    fn sealed_build() {
        let p = PathBuf::from(std::env::var_os("MT_SEALED").unwrap());
        println!("{}", sealed(&p).unwrap());
        let mut raw = fs::read(&p).unwrap();
        raw[5000] ^= 1;
        let bad = std::env::temp_dir().join("mt-bad.exe");
        fs::write(&bad, raw).unwrap();
        assert!(sealed(&bad).is_err());
        fs::remove_file(bad).unwrap();
    }
    /// 真实走 WinHttp 下载云端/镜像补丁、验证 SHA-256、覆盖已有目标并校验 MTSEAL1 签名：
    /// MT_URL=... MT_SHA=... MT_BYTES=... MT_VER=... cargo test --release -- --ignored live_download_and_seal
    #[test]
    #[ignore]
    fn live_download_and_seal() {
        let url = std::env::var("MT_URL").unwrap();
        let sha = std::env::var("MT_SHA").unwrap();
        let bytes: u64 = std::env::var("MT_BYTES").unwrap().parse().unwrap();
        let ver = std::env::var("MT_VER").unwrap();
        let dir = std::env::temp_dir().join(format!("mt-dl-test-{}", std::process::id()));
        let dest = dir.join("downloaded.exe");
        fs::create_dir_all(&dir).unwrap();
        // 预先放一个同名旧文件，验证 Windows 下覆盖重命名不会报 ALREADY_EXISTS
        fs::write(&dest, b"stale-old-file").unwrap();
        let mut got = 0i64;
        let seen = std::sync::Mutex::new(&mut got);
        net::download(&[url], &dest, bytes, &sha, &|n| {
            **seen.lock().unwrap() += n;
            true
        })
        .unwrap();
        assert_eq!(fs::metadata(&dest).unwrap().len(), bytes);
        assert_eq!(net::sha256_file(&dest).unwrap(), sha);
        assert_eq!(sealed(&dest).unwrap(), ver);
        let _ = fs::remove_dir_all(&dir);
    }
}
