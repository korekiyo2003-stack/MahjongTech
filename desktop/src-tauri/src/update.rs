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

fn skipped() -> String {
    fs::read_to_string(dir().join("skip.txt")).unwrap_or_default()
}
/// 换上过、但没打开成的版本。界面上要说明，也不再自动装。
pub fn state() -> Value {
    let r = feed::release();
    let latest = r.as_ref().and_then(|r| r["version"].as_str()).unwrap_or(NOW).to_string();
    let waiting = fs::read_to_string(dir().join("ready.txt")).ok().filter(|v| newer(v) && ready().is_file());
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

/// 把程序换成等着的新版，并打开它。返回后当前进程要马上退出。
fn swap() -> Res<()> {
    let new = ready();
    let version = sealed(&new)?;
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let old = exe.with_extension("old");
    let _ = fs::remove_file(&old);
    let _ = fs::remove_file(dir().join("opened.txt"));
    let place = exe.parent().unwrap_or(&exe).display().to_string();
    fs::rename(&exe, &old).map_err(|_| format!("换不了程序文件，{place} 不允许写入。请把麻将科技移到桌面或别的文件夹再更新"))?;
    let me = std::process::id().to_string();
    let go = fs::copy(&new, &exe).map_err(|e| format!("写不进 {place}：{e}")).and_then(|_| Command::new(&exe).args(["--after", &me]).spawn().map_err(|e| format!("新版打不开：{e}")));
    match go {
        Ok(child) => {
            // 旧程序留一个看着的：新版没打开界面就换回来
            let _ = Command::new(&old).args(["--guard", &child.id().to_string(), &version]).arg(&exe).spawn();
            runtime::log("crash.log", &format!("{} | 更新 {NOW} → {version}", os::now_ms()));
            Ok(())
        }
        Err(e) => {
            let _ = fs::remove_file(&exe);
            fs::rename(&old, &exe).map_err(|_| format!("{e}。旧程序在 {}，把扩展名改回 exe 就能用", old.display()))?;
            Err(e)
        }
    }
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
    // 守着的旧程序退出后才删得掉，删不掉下次再删
    std::thread::spawn(|| {
        std::thread::sleep(Duration::from_secs(8));
        if let Ok(exe) = std::env::current_exe() {
            let _ = fs::remove_file(exe.with_extension("old"));
        }
    });
}
/// 打开软件、还没建窗口时调用。换上了新版就返回 true，当前进程该退出了。
pub fn settle() -> bool {
    let Ok(v) = fs::read_to_string(dir().join("ready.txt")) else { return false };
    if !newer(&v) || v == skipped() || !settings::get().auto_update {
        return false;
    }
    match swap() {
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
                let _ = feed::board(true);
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
fn apply(app: &AppHandle) -> Res<()> {
    if chain::busy() || runtime::busy() {
        return Err("正在安装或启动，请等它结束再更新".into());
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
            let r = feed::board(true)?;
            tell(app);
            if let Some(e) = r["offline"].as_str() {
                return Err(format!("连不上更新服务：{e}"));
            }
        }
        "get" => get(app)?,
        "apply" => apply(app)?,
        // 站内一键升级：分阶段推送 Setup 向导进度，自动完成检查→下载→验签→替换→重启
        "install" => {
            *WHY.lock().unwrap_or_else(|e| e.into_inner()) = String::new();
            set_stage(app, "checking", "正在核对最新版本与最优下载线路");
            if feed::release().is_none() {
                let _ = feed::board(true);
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
            apply(app)?
        }
        "file" => {
            let picked = os::pick(owner, "选择新版的麻将科技程序", "麻将科技程序|*.exe", false);
            let Some(p) = picked.first() else { return Ok(Value::Null) };
            let v = sealed(p)?;
            if !newer(&v) {
                return Err(format!("这个文件是 {v}，现在用的是 {NOW}，不用更新"));
            }
            fs::create_dir_all(dir()).map_err(|e| e.to_string())?;
            let part = dir().join("picked.part");
            fs::copy(p, &part).map_err(|e| format!("写不进磁盘：{e}"))?;
            keep(&part, &v)?;
            apply(app)?
        }
        _ => return Err("不支持这个操作".into()),
    }
    Ok(state())
}

#[cfg(test)]
mod tests {
    use super::*;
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
