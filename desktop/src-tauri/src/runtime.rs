//! 运行环境：独立的 Python 沙盒和依赖，装在本程序的数据目录里，不动系统里已有的 Python。
//! 清单 runtime/packages.json 写死了每个文件的大小和 SHA-256；哪个文件缺了或坏了，只重装它所在的那一个包。
use super::{
    login, net,
    os::{self, Res},
    settings,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::{Cursor, Read, Seek, Write},
    path::{Component, Path, PathBuf},
    process::Stdio,
    sync::{
        atomic::{AtomicBool, AtomicI64, AtomicU64, AtomicUsize, Ordering::Relaxed},
        Mutex, MutexGuard,
    },
};

#[derive(Deserialize)]
struct Lock {
    python: Python,
    groups: BTreeMap<String, Vec<String>>,
    files: Vec<Wheel>,
}
#[derive(Deserialize)]
struct Python {
    file: String,
    urls: Vec<String>,
    bytes: u64,
    sha256: String,
}
#[derive(Deserialize)]
struct Wheel {
    file: String,
    path: String,
    bytes: u64,
    sha256: String,
}
/// 随程序带的脚本：皮肤中继、牌谱复盘。由 tools/pack.py 打包。
/// 皮肤中继和牌谱复盘的脚本，加密过。钥匙登录后才有，见 tools/pack.py。
static PACK: &[u8] = include_bytes!("../runtime/app.bin");

fn lock() -> Lock {
    serde_json::from_str(include_str!("../runtime/packages.json")).expect("packages.json")
}
fn hold<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}
fn root() -> PathBuf {
    os::home().join("runtime")
}
fn scripts() -> PathBuf {
    os::home().join("app")
}
pub fn relay_data() -> PathBuf {
    os::home().join("relay")
}
pub fn logs() -> PathBuf {
    os::home().join("logs")
}
pub fn log(name: &str, line: &str) {
    let path = logs().join(name);
    let _ = fs::create_dir_all(logs());
    if fs::metadata(&path).is_ok_and(|m| m.len() > 2 << 20) {
        let _ = fs::rename(&path, path.with_extension("old.log"));
    }
    if let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(f, "{line}");
    }
}
fn note(line: &str) {
    log("env.log", &format!("{} | {line}", os::now_ms()));
}

// ---- 已装内容的记录：每个包装出了哪些文件、各多大 ----
#[derive(Serialize, Deserialize, Default)]
struct Stamp(BTreeMap<String, Entry>);
#[derive(Serialize, Deserialize, Default)]
struct Entry {
    sha256: String,
    /// 路径、大小、CRC32
    files: Vec<(String, u64, u32)>,
}
fn stamp() -> Stamp {
    fs::read(root().join("stamp.json")).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default()
}
fn save(s: &Stamp) -> Res<()> {
    os::write(&root().join("stamp.json"), serde_json::to_string(s).map_err(|e| e.to_string())?.as_bytes())
}
fn intact(s: &Stamp, file: &str, sha: &str) -> bool {
    s.0.get(file).is_some_and(|e| e.sha256 == sha && e.files.iter().all(|(p, n, _)| fs::metadata(root().join(p)).is_ok_and(|m| m.len() == *n)))
}
/// 逐个文件算校验值，把坏掉的包从记录里去掉，之后的安装就会重装它们。返回坏了几个包。
pub fn verify() -> usize {
    let mut s = stamp();
    let before = s.0.len();
    s.0.retain(|_, e| {
        e.files.iter().all(|(p, n, crc)| {
            fs::read(root().join(p)).is_ok_and(|b| b.len() as u64 == *n && crc32fast::hash(&b) == *crc)
        })
    });
    let bad = before - s.0.len();
    if bad > 0 {
        let _ = save(&s);
    }
    let _ = fs::remove_file(scripts().join("version")); // 脚本很小，直接重新放一遍
    bad
}
pub fn folder() -> PathBuf {
    root()
}
pub fn scripts_dir() -> PathBuf {
    scripts()
}
pub fn python_exe() -> PathBuf {
    root().join("python.exe")
}
pub fn busy() -> bool {
    BUSY.load(Relaxed)
}
/// 返回 packages.json 中锁定的精确版本表，供「环境管理中心」与「版本说明小公告」展示。
pub fn lock_manifest() -> Value {
    let l = lock();
    let ver_of = |pkg: &str| -> String {
        let want = pkg.to_ascii_lowercase().replace('_', "-");
        l.files
            .iter()
            .find(|w| w.file.to_ascii_lowercase().replace('_', "-").starts_with(&format!("{want}-")))
            .and_then(|w| w.file.split('-').nth(1))
            .unwrap_or("")
            .to_string()
    };
    let group_bytes = |g: &str| -> u64 {
        let Some(names) = l.groups.get(g) else { return 0 };
        l.files.iter().filter(|w| names.contains(&w.file)).map(|w| w.bytes).sum()
    };
    json!({
        "python": {
            "version": "3.12.10",
            "file": l.python.file,
            "bytes": l.python.bytes,
            "sha256": l.python.sha256,
            "urls": l.python.urls,
        },
        "groups": {
            "relay": { "count": l.groups.get("relay").map_or(0, Vec::len), "bytes": group_bytes("relay") },
            "review": { "count": l.groups.get("review").map_or(0, Vec::len), "bytes": group_bytes("review") },
            "hud": { "count": l.groups.get("hud").map_or(0, Vec::len), "bytes": group_bytes("hud") },
        },
        "versions": {
            "python": "3.12.10",
            "mitmproxy": ver_of("mitmproxy"),
            "protobuf": ver_of("protobuf"),
            "numpy": ver_of("numpy"),
            "onnxruntime": ver_of("onnxruntime"),
            "msvc_runtime": ver_of("msvc-runtime"),
            "fastapi": ver_of("fastapi"),
            "uvicorn": ver_of("uvicorn"),
            "starlette": ver_of("starlette"),
            "pydantic": ver_of("pydantic"),
            "riichienv": ver_of("riichienv"),
            "psutil": ver_of("psutil"),
            "websockets": ver_of("websockets"),
            "pyyaml": ver_of("pyyaml"),
            "requests": ver_of("requests"),
            "loguru": ver_of("loguru"),
        },
        "total_bytes": l.python.bytes + l.files.iter().map(|w| w.bytes).sum::<u64>(),
    })
}
fn pack_ok() -> bool {
    fs::read_to_string(scripts().join("version")).is_ok_and(|v| v == net::hex(Sha256::digest(PACK)))
}

// ---- 对界面的状态 ----
#[derive(Clone, Serialize)]
pub struct Part {
    id: &'static str,
    name: &'static str,
    about: &'static str,
    /// ok / missing / broken / working
    state: &'static str,
    detail: String,
}
static BUSY: AtomicBool = AtomicBool::new(false);
static STOP: AtomicBool = AtomicBool::new(false);
static DONE: AtomicI64 = AtomicI64::new(0);
static TOTAL: AtomicU64 = AtomicU64::new(0);
static STEP: Mutex<(&str, String)> = Mutex::new(("", String::new()));
static ERROR: Mutex<Option<String>> = Mutex::new(None);

fn step(id: &'static str, detail: impl Into<String>) {
    let detail = detail.into();
    note(&detail);
    *hold(&STEP) = (id, detail);
}
fn parts() -> Vec<Part> {
    let (l, s) = (lock(), stamp());
    let (now, said) = hold(&STEP).clone();
    let busy = BUSY.load(Relaxed);
    let part = |id, name, about, good: usize, all: usize| {
        let (state, detail) = match good {
            _ if busy && now == id => ("working", said.clone()),
            n if n == all => ("ok", String::new()),
            0 => ("missing", "还没安装".into()),
            n => ("broken", format!("缺少或损坏 {} 项", all - n)),
        };
        Part { id, name, about, state, detail }
    };
    let count = |group: &str| {
        let Some(names) = l.groups.get(group) else { return (0, 0) };
        (l.files.iter().filter(|w| names.contains(&w.file) && intact(&s, &w.file, &w.sha256)).count(), names.len())
    };
    let python = intact(&s, &l.python.file, &l.python.sha256);
    let (relay, review, hud) = (count("relay"), count("review"), count("hud"));
    vec![
        part("python", "Python 3.12.10 沙盒", "独立的 Python 3.12.10，只给本软件用，不动系统 Python", python as usize, 1),
        part("relay", "皮肤中继组件", "接管雀魂连接、替换外观与牌谱收录（mitmproxy + protobuf）", relay.0, relay.1),
        part("review", "牌谱复盘与推理引擎", "ONNX Runtime 1.23.2 + NumPy 2.2.6 + VC++ 运行库", review.0, review.1),
        part("hud", "实时悬浮窗后端组件", "FastAPI + Uvicorn + Pydantic + RiichiEnv 悬浮窗服务依赖", hud.0, hud.1),
        part("scripts", "麻将科技脚本与悬浮窗页面", "随本软件附带（中继、复盘与 HUD 页面），更新时自动同步", pack_ok() as usize, 1),
    ]
}
pub fn ready() -> bool {
    !BUSY.load(Relaxed) && parts().iter().all(|p| p.state == "ok")
}
pub fn state() -> Value {
    let l = lock();
    json!({
        "running": BUSY.load(Relaxed),
        "parts": parts(),
        "done": DONE.load(Relaxed).max(0),
        "total": TOTAL.load(Relaxed),
        "size": l.python.bytes + l.files.iter().map(|w| w.bytes).sum::<u64>(),
        "source": if settings::prefer_cn() { "国内镜像" } else { "官方源" },
        "folder": os::home(),
        "lost": os::lost(),
        "free": os::free_space(&os::home()),
        "default": os::home() == os::base(),
        "error": *hold(&ERROR),
    })
}

// ---- 解压 ----
/// 把压缩包解到 to，place 决定每个文件放哪（None = 不要）。返回装出的文件。
fn unzip(data: impl Read + Seek, to: &Path, place: &dyn Fn(&str) -> Option<String>) -> Res<Vec<(String, u64, u32)>> {
    let mut zip = zip::ZipArchive::new(data).map_err(|e| format!("压缩包打不开：{e}"))?;
    let mut out = Vec::new();
    for i in 0..zip.len() {
        let mut f = zip.by_index(i).map_err(|e| e.to_string())?;
        let Some(name) = (!f.is_dir()).then(|| place(f.name())).flatten() else { continue };
        if !Path::new(&name).components().all(|c| matches!(c, Component::Normal(_))) {
            return Err(format!("压缩包里有不正常的路径：{name}"));
        }
        let path = to.join(&name);
        fs::create_dir_all(path.parent().ok_or("路径不对")?).map_err(|e| e.to_string())?;
        let mut file = match File::create(&path) {
            Ok(f) => f,
            // 装载中的网络驱动不让改写，内容一样就不用换
            Err(_) if fs::read(&path).is_ok_and(|b| b.len() as u64 == f.size() && crc32fast::hash(&b) == f.crc32()) => {
                out.push((name, f.size(), f.crc32()));
                continue;
            }
            Err(e) => return Err(format!("写不进 {}：{e}。可能正被安全软件扫描或占用，稍等再试，或重启电脑", path.display())),
        };
        let n = std::io::copy(&mut f, &mut file).map_err(|e| format!("解压失败：{e}"))?;
        out.push((name, n, f.crc32()));
    }
    Ok(out)
}
/// wheel 里的文件装到哪：数据目录里的运行库放到 python.exe 旁边，命令行入口不要。
fn wheel_place(name: &str) -> Option<String> {
    match name.split_once(".data/") {
        Some((_, rest)) => match rest.split_once('/')? {
            ("purelib" | "platlib", p) => Some(format!("Lib/site-packages/{p}")),
            ("data", p) if !p.contains('/') => Some(p.into()),
            _ => None,
        },
        None => Some(format!("Lib/site-packages/{name}")),
    }
}

// ---- 安装 ----
/// 在后台线程里调用。all = true 时全部删掉重装。
pub fn install(all: bool) -> Res<()> {
    install_target(None, all)
}
/// 按指定组件（python / relay / review / hud / scripts）或全部缺失项执行安装/修复。
pub fn install_target(target: Option<&str>, reinstall: bool) -> Res<()> {
    if BUSY.swap(true, Relaxed) {
        return Err("正在安装，请稍等".into());
    }
    STOP.store(false, Relaxed);
    DONE.store(0, Relaxed);
    *hold(&ERROR) = None;
    let r = install_inner(target, reinstall);
    if let Err(e) = &r {
        note(&format!("失败：{e}"));
        *hold(&ERROR) = Some(e.clone());
    }
    *hold(&STEP) = ("", String::new());
    BUSY.store(false, Relaxed);
    r
}
pub fn cancel() {
    STOP.store(true, Relaxed);
}
fn count(n: i64) -> bool {
    DONE.fetch_add(n, Relaxed);
    !STOP.load(Relaxed)
}
fn install_inner(target: Option<&str>, all: bool) -> Res<()> {
    let (l, cache) = (lock(), os::home().join("download"));
    if all && target.is_none() {
        step("python", "正在清理旧的运行环境");
        for dir in [root(), scripts()] {
            // 网络驱动（.sys）装载后要到重启才放手，留着它，后面核对内容一样就接着用
            if let Some(p) = os::clear(&dir).iter().find(|p| p.extension() != Some("sys".as_ref())) {
                return Err(format!("{} 正在使用，删不掉。请先停止皮肤中继，或重启电脑再试", p.display()));
            }
        }
    }
    let mut s = stamp();
    // 单独重装某一分组时，从 stamp 里摘除该组记录即可精确重装
    if all {
        if let Some(t) = target {
            if t == "python" {
                s.0.remove(&l.python.file);
            } else if t == "scripts" {
                let _ = fs::remove_file(scripts().join("version"));
            } else if let Some(names) = l.groups.get(t) {
                for n in names {
                    s.0.remove(n);
                }
            }
            let _ = save(&s);
        }
    }
    let want_groups: Vec<&'static str> = match target {
        Some("relay") => vec!["relay"],
        Some("review") => vec!["review"],
        Some("hud") => vec!["hud"],
        Some("python") | Some("scripts") => vec![],
        _ => vec!["relay", "review", "hud"],
    };
    let need_py = !intact(&s, &l.python.file, &l.python.sha256)
        && (target.is_none() || target != Some("scripts"));
    let wheels: Vec<&Wheel> = l
        .files
        .iter()
        .filter(|w| want_groups.iter().any(|g| l.groups.get(*g).is_some_and(|v| v.contains(&w.file))) && !intact(&s, &w.file, &w.sha256))
        .collect();
    TOTAL.store(if need_py { l.python.bytes } else { 0 } + wheels.iter().map(|w| w.bytes).sum::<u64>(), Relaxed);

    // 解压后大约是下载大小的四倍
    let need = TOTAL.load(Relaxed) * 5 + (100 << 20);
    if let Some(free) = os::free_space(&os::home()).filter(|f| TOTAL.load(Relaxed) > 0 && *f < need) {
        return Err(format!("磁盘空间不够：还剩 {} MB，需要 {} MB。可以清理磁盘，或在「安装位置」换一个盘", free >> 20, need >> 20));
    }
    if need_py {
        step("python", "正在下载 Python 3.12.10");
        let mut urls = l.python.urls.clone();
        if settings::prefer_cn() {
            urls.rotate_left(1);
        }
        let zip = cache.join(&l.python.file);
        net::download(&urls, &zip, l.python.bytes, &l.python.sha256, &count).map_err(stopped)?;
        step("python", "正在解压 Python 3.12.10");
        let mut files = unzip(File::open(&zip).map_err(|e| e.to_string())?, &root(), &|n| (!n.ends_with("._pth")).then(|| n.into()))?;
        let pth = "python312.zip\r\n.\r\nLib/site-packages\r\n";
        os::write(&root().join("python312._pth"), pth.as_bytes())?;
        files.push(("python312._pth".into(), pth.len() as u64, crc32fast::hash(pth.as_bytes())));
        s.0.insert(l.python.file.clone(), Entry { sha256: l.python.sha256.clone(), files });
        save(&s)?;
    }
    for group in &want_groups {
        let Some(names) = l.groups.get(*group) else { continue };
        let todo: Vec<&&Wheel> = wheels.iter().filter(|w| names.contains(&w.file) && !intact(&s, &w.file, &w.sha256)).collect();
        if todo.is_empty() {
            continue;
        }
        step(group, format!("正在下载 {} 个组件", todo.len()));
        let (next, failed) = (AtomicUsize::new(0), Mutex::new(None));
        std::thread::scope(|t| {
            for _ in 0..todo.len().min(6) {
                t.spawn(|| {
                    while let Some(w) = todo.get(next.fetch_add(1, Relaxed)) {
                        if hold(&failed).is_some() {
                            return;
                        }
                        let mut urls: Vec<String> = ["https://files.pythonhosted.org/", "https://pypi.tuna.tsinghua.edu.cn/", "https://mirrors.aliyun.com/pypi/"]
                            .iter()
                            .map(|b| format!("{b}{}", w.path))
                            .collect();
                        if settings::prefer_cn() {
                            urls.rotate_left(1);
                        }
                        if let Err(e) = net::download(&urls, &cache.join(&w.file), w.bytes, &w.sha256, &count) {
                            hold(&failed).get_or_insert(format!("{} 下载失败：{e}", w.file));
                        }
                    }
                });
            }
        });
        if let Some(e) = failed.into_inner().unwrap_or(None) {
            return Err(stopped(e));
        }
        for (i, w) in todo.iter().enumerate() {
            step(group, format!("正在安装 {} / {}", i + 1, todo.len()));
            let files = unzip(File::open(cache.join(&w.file)).map_err(|e| e.to_string())?, &root(), &wheel_place)?;
            s.0.insert(w.file.clone(), Entry { sha256: w.sha256.clone(), files });
        }
        save(&s)?;
    }
    // 接管客户端连接的程序在自己的目录里找运行库，系统没装 VC++ 时要放一份过去。
    let near = root().join("Lib/site-packages/mitmproxy_windows");
    if near.is_dir() {
        for dll in ["vcruntime140.dll", "vcruntime140_1.dll"] {
            if root().join(dll).is_file() {
                fs::copy(root().join(dll), near.join(dll)).map_err(|e| format!("复制 {dll} 失败，请先停止皮肤中继：{e}"))?;
            }
        }
    }
    settings::flags(&settings::get())?;
    if login::key().is_none() {
        // 登录页上的一键恢复：只修组件，脚本等登录后再放
        note("组件已就绪，脚本等登录后放置");
        let _ = fs::remove_dir_all(&cache);
        return Ok(());
    }
    if target.is_none() || target == Some("scripts") {
        step("scripts", "正在放置脚本与悬浮窗页面");
        unpack()?;
    }
    if want_groups.contains(&"relay") && intact(&s, &l.python.file, &l.python.sha256) {
        step("relay", "正在检查皮肤中继能不能启动");
        note(&run(&["relay/relay.py", "--self-test"], "皮肤中继检查")?);
    }
    if want_groups.contains(&"review") && intact(&s, &l.python.file, &l.python.sha256) {
        step("review", "正在检查牌谱复盘能不能启动");
        note(&run(&["study/study.py", "self-test"], "牌谱复盘检查")?);
    }
    if want_groups.contains(&"hud") && intact(&s, &l.python.file, &l.python.sha256) {
        step("hud", "正在检查悬浮窗后端组件能否加载");
        note(&run(&["-c", "import fastapi, uvicorn, pydantic, riichienv, psutil; print('hud-deps-ok')"], "悬浮窗组件检查")?);
    }
    if target.is_none() {
        let gone = !intact(&s, &l.python.file, &l.python.sha256) || l.files.iter().any(|w| !intact(&s, &w.file, &w.sha256));
        if gone {
            return Err(format!("文件装好后又不见了，多半是被安全软件删掉了。请把 {} 加入安全软件的信任区，再点一次修复", os::home().display()));
        }
    }
    let _ = fs::remove_dir_all(&cache);
    note("运行环境已就绪");
    Ok(())
}
fn stopped(e: String) -> String {
    if STOP.load(Relaxed) { "已取消，下次会接着下载".into() } else { e }
}
/// 登录后把脚本解开；第一次使用、还没装 Python 时等用户点安装。
pub fn open_scripts() {
    if root().join("python.exe").is_file() {
        if let Err(e) = unpack() {
            note(&format!("放置脚本失败：{e}"));
        }
    }
}
/// 退出登录、退出软件、账号停用时把解开的脚本删掉。
pub fn close_scripts() {
    let _one = hold(&SCRIPTS);
    os::clear(&scripts());
}
static SCRIPTS: Mutex<()> = Mutex::new(());
pub fn unpack() -> Res<()> {
    let _one = hold(&SCRIPTS);
    if pack_ok() {
        return Ok(());
    }
    let key = login::key().ok_or("请先登录")?;
    use aes_gcm::{aead::Aead, Aes256Gcm, KeyInit};
    let plain = Aes256Gcm::new(&key.into()).decrypt(aes_gcm::Nonce::from_slice(&PACK[..12]), &PACK[12..]).map_err(|_| "脚本解不开，请更新软件到最新版")?;
    let _ = fs::remove_dir_all(scripts());
    unzip(Cursor::new(plain), &scripts(), &|n| Some(n.into()))?;
    os::write(&scripts().join("version"), net::hex(Sha256::digest(PACK)).as_bytes())
}

/// 用沙盒里的 Python 跑一个随附脚本。
pub fn python(args: &[&str]) -> Res<std::process::Command> {
    let exe = root().join("python.exe");
    if !exe.is_file() {
        return Err("运行环境还没装好，请先到「运行环境」安装".into());
    }
    unpack()?;
    let mut c = os::hidden(&exe);
    c.args(args)
        .current_dir(scripts())
        .env_remove("PYTHONPATH")
        .env_remove("PYTHONHOME")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("RELAY_DATA", relay_data())
        .env("STUDY_DATA", os::home().join("study"))
        .env("REPLAYS_DIR", os::home().join("replays"))
        .env("MODELS_DIR", os::home().join("models"))
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    Ok(c)
}
pub fn run(args: &[&str], what: &str) -> Res<String> {
    let out = python(args)?.output().map_err(|e| format!("{what}：{e}"))?;
    if out.status.success() {
        return Ok(String::from_utf8_lossy(&out.stdout).trim().to_string());
    }
    let why = String::from_utf8_lossy(&out.stderr).trim().to_string();
    note(&why);
    Err(format!("{what}没有通过：{}", why.lines().last().unwrap_or("没有说明")))
}
pub fn make_ca() -> Res<()> {
    run(&["relay/relay.py", "--make-ca"], "生成本机证书").map(|_| ())
}
/// 拿最新的角色和皮肤列表。
pub fn update_tables() -> Res<Value> {
    let out = run(&["relay/relay.py", "--update-tables"], "更新皮肤数据")?;
    serde_json::from_str(out.lines().last().unwrap_or("")).map_err(|_| "更新皮肤数据没有成功".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn places() {
        assert_eq!(wheel_place("numpy/a.py").unwrap(), "Lib/site-packages/numpy/a.py");
        assert_eq!(wheel_place("m-1.data/data/msvcp140.dll").unwrap(), "msvcp140.dll");
        assert_eq!(wheel_place("m-1.data/data/Scripts/msvcp140.dll"), None);
        assert_eq!(wheel_place("m-1.data/platlib/x/y.pyd").unwrap(), "Lib/site-packages/x/y.pyd");
        assert_eq!(wheel_place("m-1.data/scripts/x"), None);
    }
    #[test]
    fn lock_is_complete() {
        let l = lock();
        for (g, names) in &l.groups {
            for n in names {
                assert!(l.files.iter().any(|w| &w.file == n && w.sha256.len() == 64 && w.path.starts_with("packages/")), "{g} {n}");
            }
        }
    }
    #[test]
    fn rejects_paths_outside() {
        let mut z = zip::ZipWriter::new(Cursor::new(Vec::new()));
        z.start_file("../evil.txt", zip::write::SimpleFileOptions::default()).unwrap();
        z.write_all(b"x").unwrap();
        let data = z.finish().unwrap();
        let to = std::env::temp_dir().join(format!("mt-zip-{}", std::process::id()));
        assert!(unzip(data, &to, &|n| Some(n.into())).is_err());
        assert!(!to.parent().unwrap().join("evil.txt").exists());
    }
    /// 真的装一遍（约 56 MB）：MAHJONGTECH_HOME=某个空目录 cargo test -- --ignored full_install
    #[test]
    #[ignore]
    fn full_install() {
        assert!(std::env::var_os("MAHJONGTECH_HOME").is_some());
        let deps_ok = || parts().iter().filter(|p| p.id != "scripts").all(|p| p.state == "ok");
        install(true).unwrap();
        assert!(deps_ok(), "{}", serde_json::to_string(&parts()).unwrap());
        // 弄坏一个文件，只修那一个包
        fs::write(root().join("Lib/site-packages/h11/_state.py"), b"").unwrap();
        assert!(!deps_ok());
        install(false).unwrap();
        assert!(deps_ok() && TOTAL.load(Relaxed) < 100_000, "{}", TOTAL.load(Relaxed));
    }
}
