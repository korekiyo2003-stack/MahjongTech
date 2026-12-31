//! 优先使用已通过验证的 Python 环境。仅在用户选择安装时向独立目录写入组件。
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
    name: String,
    version: String,
    file: String,
    path: String,
    bytes: u64,
    sha256: String,
}
/// 随程序带的脚本：皮肤中继、牌谱复盘。由 tools/pack.py 打包。
/// 皮肤中继和牌谱复盘的脚本，加密过。钥匙登录后才有，见 tools/pack.py。
static PACK: &[u8] = include_bytes!(env!("MT_PACK_PATH"));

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
    s.0.get(file).is_some_and(|e| e.sha256 == sha && !e.files.is_empty() && e.files.iter().all(|(p, n, _)| fs::metadata(root().join(p)).is_ok_and(|m| m.len() == *n)))
}
/// 逐个文件算校验值，把坏掉的包从记录里去掉，之后的安装就会重装它们。返回坏了几个包。
pub fn verify() -> usize {
    // Preserve ownership evidence until migration has made a backup.
    if !root().join(".mahjongtech-runtime").is_file() { return usize::from(root().exists()); }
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
        rescan_python();
    }
    if !hud_valid(&scripts()) { return bad + 1; }
    bad
}
pub fn folder() -> PathBuf {
    root()
}
pub fn scripts_dir() -> PathBuf {
    scripts()
}
#[derive(Clone)]
struct PythonChoice {
    exe: PathBuf,
    external: bool,
    probe: Value,
}

static CHOICE: Mutex<Option<PythonChoice>> = Mutex::new(None);

/// Paths are explicit local candidates. Never invoke the Store launcher or
/// use "where" (which also searches the current working directory).
pub fn system_pythons() -> Vec<PathBuf> {
    let mut paths: Vec<PathBuf> = vec![];
    let private = root().join("python.exe");
    let mut add = |path: PathBuf| {
        let key = path.to_string_lossy().to_lowercase();
        if !path.is_absolute() || key.starts_with(r"\\") || key.contains(r"\windowsapps\")
            || key == private.to_string_lossy().to_lowercase()
            || paths.iter().any(|p| p.to_string_lossy().to_lowercase() == key)
            || !path.is_file() {
            return;
        }
        paths.push(path);
    };
    if let Some(exe) = std::env::var_os("MAHJONGTECH_PYTHON") {
        add(PathBuf::from(exe));
    }
    if let Some(dir) = std::env::var_os("VIRTUAL_ENV") {
        add(PathBuf::from(dir).join("Scripts/python.exe"));
    }
    if let Some(dir) = std::env::var_os("CONDA_PREFIX") {
        add(PathBuf::from(dir).join("python.exe"));
    }
    for hive in [os::HKCU, os::HKLM] {
        let key = r"SOFTWARE\Python\PythonCore\3.12\InstallPath";
        if let Some(path) = os::registry(hive, key, "ExecutablePath") {
            add(PathBuf::from(path));
        } else if let Some(path) = os::registry(hive, key, "") {
            add(PathBuf::from(path).join("python.exe"));
        }
    }
    if let Some(path) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&path) {
            add(dir.join("python.exe"));
        }
    }
    paths
}

/// Drain both pipes while checking the deadline. Waiting for the child first
/// can deadlock on long dependency reports or startup logs.
pub(super) fn probe_output(cmd: &mut std::process::Command, what: &str) -> Res<std::process::Output> {
    use std::time::{Duration, Instant};
    let mut child = cmd.stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()
        .map_err(|e| format!("{what}无法启动：{e}"))?;
    let deadline = Instant::now() + Duration::from_secs(60);
    let timeout = || format!("{what}超过 60 秒，系统可能正忙，请稍后重新检测");
    let drain = |stream: Box<dyn Read + Send>| {
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let mut bytes = Vec::new();
            let _ = tx.send(stream.take(512 * 1024).read_to_end(&mut bytes).map(|_| bytes));
        });
        rx
    };
    let stdout = drain(Box::new(child.stdout.take().expect("piped probe stdout")));
    let stderr = drain(Box::new(child.stderr.take().expect("piped probe stderr")));
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(50)),
            other => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(other.err().map_or_else(timeout, |e| format!("{what}失败：{e}")));
            }
        }
    };
    let read = |rx: std::sync::mpsc::Receiver<std::io::Result<Vec<u8>>>| {
        rx.recv_timeout(deadline.saturating_duration_since(Instant::now()))
            .map_err(|_| timeout())?.map_err(|e| format!("{what}输出异常：{e}"))
    };
    Ok(std::process::Output { status, stdout: read(stdout)?, stderr: read(stderr)? })
}

fn probe_python(exe: &Path, pins: &str, sandbox: bool) -> Value {
    let run = || -> Res<Value> {
        let mut cmd = os::hidden(exe);
        cmd.args(["-I", "-B", "-X", "utf8", "-c", include_str!("python_probe.py"), pins])
            .args(sandbox.then_some("--partial"))
            .env_remove("PYTHONPATH").env_remove("PYTHONHOME").env_remove("__PYVENV_LAUNCHER__");
        let out = probe_output(&mut cmd, "Python 环境检测")?;
        if !out.status.success() {
            return Err("此解释器未通过 Python 3.12 x64 兼容检测".into());
        }
        out.stdout.split(|b| *b == b'\n').rev().find_map(|s| serde_json::from_slice(s).ok())
            .ok_or_else(|| "解释器检测结果无法解析".into())
    };
    run().unwrap_or_else(|e| json!({"executable": exe, "error": e}))
}

fn compatible(probe: &Value) -> bool {
    probe["error"].is_null() && probe["arch"] == "64bit" && probe["numpy_op_ok"] == true
        && probe["pins_verified"] == true
        && probe["onnx_providers"].as_array().is_some_and(|a| a.iter().any(|v| v == "CPUExecutionProvider"))
        && probe["version"].as_str().is_some_and(|v| v.starts_with("3.12."))
}

// Preserve the most useful failed candidate for diagnostics only. Installation
// always targets the private sandbox, never a partially compatible interpreter.
fn prefer_diagnostic(next: &Value, old: &Value) -> bool {
    let rank = |p: &Value| {
        if p["exists"] == false { return 0; }
        if p["pins_verified"] == true { return 4; }
        if p["missing_count"].is_u64() { return 3; }
        if p["version"].is_string() { return 2; }
        1
    };
    rank(next) > rank(old) || (rank(next) == 3 && rank(old) == 3
        && next["missing_count"].as_u64() < old["missing_count"].as_u64())
}

fn python_diagnosis(probe: &Value) -> Value {
    if compatible(probe) {
        return Value::Null;
    }
    let cause = probe["error"].as_str().unwrap_or("需要 Windows x64 的 CPython 3.12");
    let message = match (probe["version"].as_str(), probe["arch"].as_str()) {
        (Some(version), Some(arch)) => format!("已检测到 Python {version}（{arch}），{cause}。"),
        _ if probe["exists"] == false => "未找到 CPython 3.12 x64。".to_owned(),
        _ => format!("未找到可用的 CPython 3.12 x64。{cause}。"),
    };
    json!({"message": message, "missing": probe["missing"].as_array().cloned().unwrap_or_default()})
}

fn discover_python() -> PythonChoice {
    let (l, s) = (lock(), stamp());
    let pins: BTreeMap<_, _> = l.files.iter().map(|w| (&w.name, &w.version)).collect();
    let pins = serde_json::to_string(&pins).expect("package versions");
    let exe = root().join("python.exe");
    let mut probe = json!({"exists": false});
    let sandbox = intact(&s, &l.python.file, &l.python.sha256) && exe.is_file();
    if sandbox {
        probe = probe_python(&exe, &pins, true);
        if compatible(&probe) && l.files.iter().all(|w| intact(&s, &w.file, &w.sha256)) {
            return PythonChoice { exe, external: false, probe };
        }
        if compatible(&probe) {
            probe["error"] = json!("沙盒运行文件缺失或已损坏");
        }
    }
    for candidate in system_pythons() {
        let info = probe_python(&candidate, &pins, false);
        if compatible(&info) {
            return PythonChoice { exe: candidate, external: true, probe: info };
        }
        if !sandbox && prefer_diagnostic(&info, &probe) {
            probe = info;
        }
    }
    PythonChoice { exe, external: false, probe }
}

fn choice() -> PythonChoice {
    let mut selected = hold(&CHOICE);
    if selected.as_ref().is_some_and(|v| compatible(&v.probe) && !v.exe.is_file()) {
        *selected = None;
    }
    selected.get_or_insert_with(discover_python).clone()
}

pub fn rescan_python() {
    *hold(&CHOICE) = None;
}

/// A user can prepare a working environment while the desktop is open. Recheck
/// the existing files and, once logged in, sync the bundled scripts locally.
pub fn refresh_environment() {
    if busy() { return; }
    rescan_python();
    if login::active() {
        open_scripts();
    }
    if ready() {
        *hold(&ERROR) = None;
    }
}
pub fn python_probe() -> Value {
    choice().probe
}
pub fn external_python() -> bool {
    !busy() && choice().external
}
pub fn python_exe() -> PathBuf {
    if busy() { root().join("python.exe") } else { choice().exe }
}

/// Windows' venv launcher delegates to another process. Start that interpreter
/// directly and preserve its venv, so child.id() is the service PID we own.
pub fn python_command() -> std::process::Command {
    let selected = (!busy()).then(choice);
    let exe = selected.as_ref().map_or_else(|| root().join("python.exe"), |p| p.exe.clone());
    if let Some(p) = selected.filter(|p| p.external && p.probe["venv"] == true) {
        if let Some(base) = p.probe["base_executable"].as_str().map(Path::new)
            .filter(|b| b.is_absolute() && b.is_file() && !b.to_string_lossy().starts_with(r"\\"))
        {
            let mut cmd = os::hidden(base);
            cmd.env("__PYVENV_LAUNCHER__", &exe);
            return cmd;
        }
    }
    let mut cmd = os::hidden(&exe);
    cmd.env_remove("__PYVENV_LAUNCHER__");
    cmd
}
pub fn busy() -> bool {
    BUSY.load(Relaxed)
}

/// The first installation and repairs share the same estimate. Wheels may
/// belong to several groups, so count each file in the lock only once.
fn download_bytes(python: Option<&Python>, wheels: &[&Wheel]) -> u64 {
    python.map_or(0, |p| p.bytes) + wheels.iter().map(|w| w.bytes).sum::<u64>()
}

fn changes_wheel_set(l: &Lock, s: &Stamp) -> bool {
    s.0.keys().any(|name| name.ends_with(".whl") && !l.files.iter().any(|w| &w.file == name))
}

pub fn install_space(bytes: u64) -> u64 {
    if bytes == 0 { 0 } else { bytes * 5 + (100 << 20) }
}

// A compatible fallback can run the app, but must not hide damage when
// repairing a previously installed, marked package. Never adopt an external
// interpreter or provision an empty private runtime merely for a repair.
fn needs_private_repair() -> bool {
    let dir = root();
    if !dir.join(".mahjongtech-runtime").is_file() || !dir.join("stamp.json").is_file() {
        return false;
    }
    let (l, s) = (lock(), stamp());
    let damaged = |file: &str, sha: &str| {
        s.0.get(file).is_some_and(|e| e.sha256 == sha) && !intact(&s, file, sha)
    };
    damaged(&l.python.file, &l.python.sha256) || l.files.iter().any(|w| damaged(&w.file, &w.sha256))
}

pub fn missing_bytes() -> u64 {
    if external_python() && !needs_private_repair() {
        return 0;
    }
    let (l, s) = (lock(), stamp());
    if changes_wheel_set(&l, &s) {
        return download_bytes(Some(&l.python), &l.files.iter().collect::<Vec<_>>());
    }
    let need_py = !intact(&s, &l.python.file, &l.python.sha256);
    let wheels: Vec<_> = l.files.iter().filter(|w| !intact(&s, &w.file, &w.sha256)).collect();
    download_bytes(need_py.then_some(&l.python), &wheels)
}
/// 返回 packages.json 中锁定的精确版本表，供「环境管理中心」与「版本说明小公告」展示。
pub fn lock_manifest() -> Value {
    let l = lock();
    let ver_of = |pkg: &str| -> String {
        let want = pkg.to_ascii_lowercase().replace('_', "-");
        l.files
            .iter()
            .find(|w| w.name.to_ascii_lowercase().replace('_', "-") == want)
            .map(|w| w.version.clone())
            .unwrap_or_default()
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
            "pillow": ver_of("pillow"),
            "scipy": ver_of("scipy"),
        },
        "total_bytes": l.python.bytes + l.files.iter().map(|w| w.bytes).sum::<u64>(),
    })
}
fn hud_valid(base: &Path) -> bool {
    let Some(files) = fs::read(base.join("hud-files.json")).ok()
        .and_then(|buf| serde_json::from_slice::<BTreeMap<String,String>>(&buf).ok()) else {return false};
    let core = ["backend/server.py", "backend/hud_config.py", "backend/monitor.py", "backend/continuation.py", "dist-hud/hud-build.json",
                "vendor/mhm_bridge/convert.py", "config.yaml", "dist-hud/index.html"];
    core.iter().all(|p| files.contains_key(&format!("consumer-runtime/{p}")))
        && files.iter().all(|(name, hash)| {
            name.starts_with("consumer-runtime/") &&
            Path::new(name).components().all(|c| matches!(c, Component::Normal(_))) &&
            fs::read(base.join(name)).is_ok_and(|b| net::hex(Sha256::digest(b)) == *hash)
        })
}

// Never replace a valid deployment or discard an unverified directory.
fn recover_scripts(active: &Path, previous: &Path) -> Res<()> {
    if !previous.is_dir() || hud_valid(active) {
        return Ok(());
    }
    if !active.exists() {
        return fs::rename(previous, active).map_err(|e| format!("恢复旧版失败：{e}"));
    }
    if !hud_valid(previous) {
        return Err("当前版本和备份均未通过校验，已保留两个目录".into());
    }
    let failed = active.with_extension("hud-failed");
    if failed.exists() {
        return Err("上次损坏的脚本目录仍在，已保留当前版本与备份".into());
    }
    fs::rename(active, &failed).map_err(|e| format!("隔离损坏版本失败：{e}"))?;
    fs::rename(previous, active).map_err(|e| format!("恢复旧版失败，备份仍在 {}：{e}", previous.display()))
}

fn swap_scripts(active: &Path, staged: &Path, previous: &Path) -> Res<()> {
    if !hud_valid(staged) {return Err("新版 HUD 文件缺失或校验失败，已保留当前版本".into())}
    if previous.exists() {return Err("检测到未完成的脚本升级，已保留旧版".into())}
    let existed = active.exists();
    if existed {
        fs::rename(active, previous).map_err(|e| format!("脚本仍在使用，原版未变：{e}"))?;
    }
    if let Err(e) = fs::rename(staged, active) {
        if existed {
            fs::rename(previous, active).map_err(|err| format!("恢复旧版失败：{err}，旧版保留在 {}",previous.display()))?;
        }
        return Err(format!("切换脚本失败：{e}"));
    }
    if !hud_valid(active) {
        if existed {
            recover_scripts(active, previous)?;
        }
        return Err("切换后文件校验失败，未启用新版".into());
    }
    Ok(())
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
    let selected = (!busy).then(choice);
    let external = selected.as_ref().is_some_and(|p| p.external);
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
        if external { return (names.len(), names.len()); }
        (l.files.iter().filter(|w| names.contains(&w.file) && intact(&s, &w.file, &w.sha256)).count(), names.len())
    };
    let python = external || intact(&s, &l.python.file, &l.python.sha256);
    let (relay, review, hud) = (count("relay"), count("review"), count("hud"));
    let mut parts = vec![
        part("python", if external { "本机 Python 3.12 x64" } else { "Python 3.12.10 沙盒" },
             "先检测兼容解释器和依赖，缺少时可选择安装独立沙盒", python as usize, 1),
        part("relay", "皮肤中继组件", "接管雀魂连接、替换外观与牌谱收录（mitmproxy + protobuf）", relay.0, relay.1),
        part("review", "牌谱复盘与推理引擎", "ONNX Runtime 1.23.2 + NumPy 2.2.6 + VC++ 运行库", review.0, review.1),
        part("hud", "实时悬浮窗后端组件", "FastAPI + Uvicorn + Pydantic + RiichiEnv 悬浮窗服务依赖", hud.0, hud.1),
        part("scripts", "麻将科技脚本与悬浮窗页面", "随本软件附带（中继、复盘与 HUD 页面），更新时自动同步", (pack_ok() && hud_valid(&scripts())) as usize, 1),
    ];
    if let Some(p) = selected {
        if p.external {
            parts[0].detail = format!("已验证本机环境 {}", p.exe.display());
        } else if let Some(error) = p.probe["error"].as_str() {
            if parts.iter().filter(|part| part.id != "scripts").all(|part| part.state == "ok") {
                parts[0].state = "broken";
            }
            if parts[0].state != "ok" {
                parts[0].detail = error.to_string();
            }
        }
    }
    parts
}
pub fn components_ready() -> bool {
    !busy() && compatible(&choice().probe) && parts().iter().all(|p| p.id == "scripts" || p.state == "ok")
}
pub fn ready() -> bool {
    !busy() && compatible(&choice().probe) && parts().iter().all(|p| p.state == "ok")
}
pub fn state() -> Value {
    let l = lock();
    let diagnosis = if busy() { Value::Null } else { python_diagnosis(&choice().probe) };
    json!({
        "running": BUSY.load(Relaxed),
        "parts": parts(),
        "python_diagnosis": diagnosis,
        "done": DONE.load(Relaxed).max(0),
        "total": TOTAL.load(Relaxed),
        "size": l.python.bytes + l.files.iter().map(|w| w.bytes).sum::<u64>(),
        "source": if external_python() { "本机已验证环境" } else if settings::prefer_cn() { "国内镜像" } else { "官方源" },
        "folder": os::home(),
        "lost": os::lost(),
        "free": os::free_space(&os::home()),
        "default": os::home() == os::base(),
        "error": *hold(&ERROR),
    })
}

// ---- 解压 ----
/// 把压缩包解到 to，place 决定每个文件放哪（None = 不要）。返回装出的文件。
pub(super) fn unzip(data: impl Read + Seek, to: &Path, place: &dyn Fn(&str) -> Option<String>) -> Res<Vec<(String, u64, u32)>> {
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
fn clear_downloads_at(cache: &Path) {
    if !cache.is_dir() || super::place::ensure_plain_dir(cache).is_err() {
        return;
    }
    let l = lock();
    for file in std::iter::once(&l.python.file).chain(l.files.iter().map(|w| &w.file)) {
        let archive = cache.join(file);
        let _ = fs::remove_file(archive.with_extension("download"));
        let _ = fs::remove_file(archive);
    }
    let _ = fs::remove_dir(cache); // succeeds only if empty
}

pub fn clear_downloads() {
    if !busy() {
        clear_downloads_at(&os::home().join("download"));
    }
}

/// 在后台线程里调用。all = true 时重新安装清单内的全部文件。
pub fn install(all: bool) -> Res<()> {
    install_target(None, all)
}
/// 按指定组件（python / relay / review / hud / scripts）或全部缺失项执行安装/修复。
pub fn install_target(target: Option<&str>, reinstall: bool) -> Res<()> {
    // Only an explicit reinstall creates a separate sandbox when a compatible
    // interpreter already exists. Never run the installer against that interpreter.
    if target != Some("scripts") && !busy() {
        rescan_python();
    }
    if !reinstall && external_python() && (target == Some("scripts") || !needs_private_repair()) {
        *hold(&ERROR) = None;
        return if login::key().is_some() { unpack() } else { Ok(()) };
    }
    if BUSY.swap(true, Relaxed) {
        return Err("正在安装，请稍等".into());
    }
    STOP.store(false, Relaxed);
    DONE.store(0, Relaxed);
    *hold(&ERROR) = None;
    let dir=root();
    let marked=dir.join(".mahjongtech-runtime").is_file();
    let records=stamp();
    let r = if target != Some("scripts") && (changes_wheel_set(&lock(),&records)
        || (marked && (records.0.is_empty() || (target.is_none() && reinstall)))
        || (!marked && legacy_private_runtime(&dir))) {
        // Upgrading in place can leave obsolete modules or multiple dist-info
        // versions. Keep the previous private interpreter for rollback.
        replace_private_runtime(&root(), || install_inner(None, true))
    } else {
        install_inner(target, reinstall)
    };
    if let Err(e) = &r {
        note(&format!("失败：{e}"));
        *hold(&ERROR) = Some(e.clone());
    }
    *hold(&STEP) = ("", String::new());
    rescan_python();
    BUSY.store(false, Relaxed);
    r
}

fn legacy_private_runtime(dir: &Path) -> bool {
    use std::os::windows::fs::MetadataExt;
    let regular = |name: &str| fs::symlink_metadata(dir.join(name))
        .is_ok_and(|m| m.is_file() && m.file_attributes() & 0x400 == 0);
    if !matches!(fs::symlink_metadata(dir.join(".mahjongtech-runtime")), Err(e) if e.kind()==std::io::ErrorKind::NotFound)
        || !regular("stamp.json") || !regular("python312._pth")
        || !fs::read(dir.join("python312._pth")).is_ok_and(|b| b == b"python312.zip\r\n.\r\nLib/site-packages\r\n") {
        return false;
    }
    let Some(s) = fs::read(dir.join("stamp.json")).ok().and_then(|b| serde_json::from_slice::<Stamp>(&b).ok()) else {return false};
    let l = lock();
    let Some(py) = s.0.get(&l.python.file) else {return false};
    py.sha256 == l.python.sha256 && s.0.keys().any(|n|n.ends_with(".whl"))
        && ["python.exe","python312.dll"].iter().all(|&name| {
            regular(name) && py.files.iter().any(|(path,n,crc)| path==name &&
                fs::read(dir.join(name)).is_ok_and(|b| b.len() as u64==*n && crc32fast::hash(&b)==*crc))
        })
}

fn replace_private_runtime(dir: &Path, install: impl FnOnce() -> Res<()>) -> Res<()> {
    super::place::ensure_plain_dir(dir)?;
    if !dir.join(".mahjongtech-runtime").is_file() && !legacy_private_runtime(dir) {
        return Err("无法确认旧环境归属，未覆盖。请退出程序，备份并将安装目录下的 runtime 改名为 runtime.saved，再打开程序点一键修复。".into());
    }
    let stamp = os::now_ms();
    let backup = dir.with_file_name(format!("runtime.bak-{stamp}"));
    let failed = dir.with_file_name(format!("runtime.incomplete-{stamp}"));
    fs::rename(dir, &backup).map_err(|e| format!("独立环境正在使用或无法备份，请停止服务后重试（{e}）"))?;
    match install() {
        Ok(()) => Ok(()),
        Err(error) => {
            let restore = || -> std::io::Result<()> {
                if dir.try_exists()? {
                    fs::rename(dir, failed)?;
                }
                fs::rename(&backup, dir)
            };
            match restore() {
                Ok(()) => Err(format!("{error}。已恢复原独立环境。")),
                Err(e) => Err(format!("{error}。自动恢复失败（{e}），原环境已保留在 {}", backup.display())),
            }
        }
    }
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
    if target == Some("scripts") {
        return unpack_inner(all);
    }
    super::place::ensure_plain_dir(&cache)?;
    super::place::ensure_plain_dir(&root())?;
    let mut s = stamp();
    // Reinstall only the pinned files, retaining unrelated data and refusing
    // to write into an existing unmarked Python installation.
    let marker = root().join(".mahjongtech-runtime");
    if !marker.exists() {
        fs::create_dir_all(root()).map_err(|e|format!("无法建立运行目录，请检查写入权限：{e}"))?;
        if fs::read_dir(root()).map_err(|e|e.to_string())?.next().is_some() {
            return Err(format!("{} 含未知文件，已保留。请退出后将此目录改名为 runtime.saved，再打开程序一键修复。",root().display()));
        }
        File::create_new(marker).map_err(|e| e.to_string())?;
    }
    // 单独重装某一分组时，从 stamp 里摘除该组记录即可精确重装
    if all {
        if let Some(t) = target {
            if t == "python" {
                s.0.remove(&l.python.file);
            } else if let Some(names) = l.groups.get(t) {
                for n in names {
                    s.0.remove(n);
                }
            }
        } else {
            s.0.clear();
        }
    }
    let want_groups: Vec<&'static str> = match target {
        Some("relay") => vec!["relay"],
        Some("review") => vec!["review"],
        Some("hud") => vec!["hud"],
        Some("python") | Some("scripts") => vec![],
        _ => vec!["relay", "review", "hud"],
    };
    let need_py = !intact(&s, &l.python.file, &l.python.sha256);
    let wheels: Vec<&Wheel> = l
        .files
        .iter()
        .filter(|w| want_groups.iter().any(|g| l.groups.get(*g).is_some_and(|v| v.contains(&w.file))) && !intact(&s, &w.file, &w.sha256))
        .collect();
    TOTAL.store(download_bytes(need_py.then_some(&l.python), &wheels), Relaxed);

    // 解压后大约是下载大小的四倍
    let need = install_space(TOTAL.load(Relaxed));
    if let Some(free) = os::free_space(&os::home()).filter(|f| *f < need) {
        return Err(format!("磁盘空间不够。还剩 {} MiB，需要至少 {} MiB。可以清理磁盘，或在「安装位置」换一个盘", free >> 20, need.div_ceil(1 << 20)));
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
    if target.is_none() {
        // Do not report success simply because all wheel archives unpacked.
        // Probe the newly installed private environment, not a fallback venv.
        step("python", "正在核对依赖关系、导入与推理组件");
        let pins: BTreeMap<_, _> = l.files.iter().map(|w| (&w.name, &w.version)).collect();
        let probe = probe_python(&root().join("python.exe"), &serde_json::to_string(&pins).unwrap(), true);
        if !compatible(&probe) {
            return Err(format!("独立环境自检失败：{}",python_diagnosis(&probe)["message"].as_str().unwrap_or("无法加载组件")));
        }
    }
    if login::key().is_none() {
        // 登录页上的一键恢复：只修组件，脚本等登录后再放
        note(if target.is_none() { "运行环境自检通过，脚本等登录后放置" } else { "所选组件安装完成，请重新检测全部环境" });
        clear_downloads_at(&cache);
        return Ok(());
    }
    if target.is_none() || target == Some("scripts") {
        step("scripts", "正在放置脚本与悬浮窗页面");
        unpack_inner(all)?;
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
        note(&run(&["-c", "import fastapi, uvicorn, pydantic, riichienv, psutil, PIL, scipy; print('hud-deps-ok')"], "悬浮窗组件检查")?);
    }
    if target.is_none() {
        let gone = !intact(&s, &l.python.file, &l.python.sha256) || l.files.iter().any(|w| !intact(&s, &w.file, &w.sha256));
        if gone {
            return Err(format!("文件装好后又不见了，多半是被安全软件删掉了。请把 {} 加入安全软件的信任区，再点一次修复", os::home().display()));
        }
    }
    clear_downloads_at(&cache);
    note("运行环境已就绪");
    Ok(())
}
fn stopped(e: String) -> String {
    if STOP.load(Relaxed) { "已取消，下次会接着下载".into() } else { e }
}
/// 登录后把脚本解开；第一次使用、还没装 Python 时等用户点安装。
pub fn open_scripts() {
    if components_ready() {
        if let Err(e) = unpack() {
            note(&format!("放置脚本失败：{e}"));
        }
    }
}
/// Startup must recover or migrate old user files before login can clean anything.
pub fn prepare_scripts() {
    if let Err(e) = migrate_scripts() {
        note(&e);
    }
}

pub fn migrate_scripts() -> Res<()> {
    let _one = hold(&SCRIPTS);
    prepare_at(&os::home())
}

/// 退出时也先迁移。异常现场、无法识别的目录以及没有验证过的备份一律保留。
pub fn close_scripts() {
    let _one = hold(&SCRIPTS);
    if let Err(e) = close_at(&os::home()) {
        note(&e);
    }
}

fn remove_dir_retry(dir: &Path) -> std::io::Result<()> {
    for attempt in 0..10 {
        match fs::remove_dir_all(dir) {
            Ok(()) => return Ok(()),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
            Err(e)
                if attempt < 9
                    && (e.kind() == std::io::ErrorKind::PermissionDenied
                        || matches!(e.raw_os_error(), Some(5 | 32 | 33 | 145))) =>
            {
                std::thread::sleep(std::time::Duration::from_millis(120));
            }
            Err(e) => return Err(e),
        }
    }
    fs::remove_dir_all(dir)
}

fn close_at(home: &Path) -> Res<()> {
    prepare_at(home)?;
    for name in ["app.hud-prev", "app"] {
        let dir = home.join(name);
        if is_script_tree(&dir) {
            remove_dir_retry(&dir).map_err(|e| format!("脚本目录正在使用，已保留 {}（{e}）", dir.display()))?;
        }
    }
    Ok(())
}
static SCRIPTS: Mutex<()> = Mutex::new(());

fn is_script_tree(dir: &Path) -> bool {
    dir.is_dir() && dir.join("version").is_file()
        && ((dir.join("relay/relay.py").is_file() && dir.join("study/study.py").is_file())
            || (dir.join("hud-files.json").is_file() && dir.join("consumer-runtime/config.yaml").is_file()))
}

fn prepare_at(home: &Path) -> Res<()> {
    let active = home.join("app");
    let previous = home.join("app.hud-prev");
    // A newly activated package may already contain factory defaults while
    // the only copy of the user's settings still lives in the old tree.
    for src in [&previous, &active] {
        if !src.try_exists().map_err(|e| e.to_string())? {
            continue;
        }
        super::place::ensure_plain_dir(src)?;
        migrate_dir_json_if_missing(&src.join("relay/account"), &home.join("relay/account"))?;
        migrate_file_if_missing(&src.join("relay/skin-flags.json"), &home.join("relay/skin-flags.json"))?;
        for file in ["monitor_config.json", "coord_offsets.json", "hud_preferences.json", "user_prefs.json"] {
            migrate_hud_config(&src.join("consumer-runtime").join(file), &home.join(file))?;
        }
    }
    if is_script_tree(&previous) && (!active.exists() || is_script_tree(&active)) {
        recover_scripts(&active, &previous)?;
    }
    Ok(())
}

/// Rename on the same volume without replacing an existing file. Windows'
/// ordinary fs::rename replaces files and fs::hard_link fails on exFAT.
pub(super) fn publish_new(src: &Path, dst: &Path) -> std::io::Result<()> {
    #[link(name = "kernel32")]
    extern "system" {
        fn MoveFileW(existing: *const u16, new: *const u16) -> i32;
    }
    if unsafe { MoveFileW(os::wide(src).as_ptr(), os::wide(dst).as_ptr()) } == 0 {
        return Err(std::io::Error::last_os_error());
    }
    Ok(())
}

fn migrate_hud_config(src: &Path, dst: &Path) -> Res<()> {
    super::place::ensure_plain_dir(src.parent().ok_or("无效的配置路径")?)?;
    if !src.try_exists().map_err(|e| e.to_string())? {
        return Ok(());
    }
    let data = fs::read(src).map_err(|e| format!("无法读取旧配置：{e}"))?;
    let json = data.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(&data);
    if serde_json::from_slice::<Value>(json).is_ok_and(|v| v.is_object()) {
        return if dst.is_file() { Ok(()) } else { publish_config(json, dst) };
    }
    // Preserve the bytes before allowing cleanup of the previous deployment.
    // A stable filename also makes retries safe if interrupted before publish.
    let hash = net::hex(Sha256::digest(&data));
    let backup = dst.with_extension(format!("corrupt-{}.bak", &hash[..16]));
    if !backup.try_exists().map_err(|e| e.to_string())? {
        publish_config(&data, &backup)?;
    }
    if !fs::read(&backup).is_ok_and(|copy| copy == data) {
        return Err("旧配置损坏且备份校验失败，已保留原件".into());
    }
    if dst.is_file() {
        return Ok(());
    }
    let fallback = if dst.file_name().is_some_and(|n| n == "monitor_config.json") {
        json!({
            "execution_mode": "simulation", "default_execution_mode": "simulation",
            "auto_switch_real_on_game": false, "auto_next_enabled": false, "record_training_data": false,
        })
    } else {
        json!({})
    };
    publish_config(fallback.to_string().as_bytes(), dst)
}

fn migrate_file_if_missing(src: &Path, dst: &Path) -> Res<()> {
    let failure = |e: std::io::Error| format!("配置迁移失败，已停止升级：{e}");
    if !src.try_exists().map_err(failure)? || dst.is_file() {
        return Ok(());
    }
    super::place::ensure_plain_dir(src.parent().ok_or("无效的配置路径")?)?;
    let data = fs::read(src).map_err(failure)?;
    let json = data.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(&data);
    serde_json::from_slice::<serde_json::Value>(json)
        .map_err(|_| "旧配置 JSON 损坏，已停止升级并保留原文件".to_string())?;
    publish_config(json, dst)
}

fn publish_config(data: &[u8], dst: &Path) -> Res<()> {
    let failure = |e: std::io::Error| format!("配置迁移失败，已停止升级：{e}");
    let parent = dst.parent().ok_or("无效的配置目标路径")?;
    super::place::ensure_plain_dir(parent)?;
    fs::create_dir_all(parent).map_err(failure)?;
    let tmp = dst.with_extension(format!("migrating-{}-{}", std::process::id(),
        std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_nanos()));
    let mut output = fs::OpenOptions::new().create_new(true).write(true).open(&tmp).map_err(failure)?;
    let result = (|| -> std::io::Result<()> {
        use std::io::Write;
        output.write_all(data)?;
        output.sync_all()?;
        drop(output);
        // Publish a complete file without replacing a concurrently created destination.
        publish_new(&tmp, dst)
    })();
    if result.is_err() {
        let _ = fs::remove_file(&tmp);
    }
    result.map_err(failure)
}

fn migrate_dir_json_if_missing(src_dir: &Path, dst_dir: &Path) -> Res<()> {
    let failure = |e: std::io::Error| format!("无法读取旧配置目录，已停止升级：{e}");
    if !src_dir.try_exists().map_err(failure)? {
        return Ok(());
    }
    super::place::ensure_plain_dir(src_dir)?;
    for entry in fs::read_dir(src_dir).map_err(failure)? {
        let entry = entry.map_err(failure)?;
        let sp = entry.path();
        if sp.extension().and_then(|s| s.to_str()).is_some_and(|e| e.eq_ignore_ascii_case("json"))
            && entry.file_type().map_err(failure)?.is_file() {
            migrate_file_if_missing(&sp, &dst_dir.join(entry.file_name()))?;
        }
    }
    Ok(())
}
pub fn unpack() -> Res<()> { unpack_inner(false) }

fn unpack_inner(force: bool) -> Res<()> {
    let _one = hold(&SCRIPTS);
    let stage = os::home().join("app.hud-stage");
    let previous = os::home().join("app.hud-prev");
    prepare_at(&os::home())?;
    if !force && pack_ok() && hud_valid(&scripts()) {
        return Ok(());
    }
    let key = login::key().ok_or("请先登录")?;
    use aes_gcm::{aead::Aead, Aes256Gcm, KeyInit};
    let plain = Aes256Gcm::new(&key.into()).decrypt(aes_gcm::Nonce::from_slice(&PACK[..12]), &PACK[12..]).map_err(|_| "脚本解不开，请更新软件到最新版")?;
    let sc = scripts();
    if sc.exists() && !is_script_tree(&sc) {
        return Err(format!("无法确认 {} 是本程序的脚本目录，原文件已保留。请更换安装位置。", sc.display()));
    }
    if stage.exists() {
        super::place::ensure_plain_dir(&stage)?;
        if is_script_tree(&stage) || stage.join(".mahjongtech-stage").is_file() {
            fs::remove_dir_all(&stage).map_err(|e| format!("清理未完成的临时安装失败：{e}"))?;
        } else {
            return Err(format!("临时目录 {} 含有无法识别的文件，已保留。请更换安装位置。", stage.display()));
        }
    }
    if previous.exists() && hud_valid(&sc) && is_script_tree(&previous) {
        fs::remove_dir_all(&previous).map_err(|e| format!("清理上次升级缓存失败：{e}"))?;
    }
    fs::create_dir(&stage).map_err(|e| format!("无法创建临时安装目录：{e}"))?;
    File::create_new(stage.join(".mahjongtech-stage")).map_err(|e| format!("无法标记临时安装目录：{e}"))?;
    unzip(Cursor::new(plain), &stage, &|n| Some(n.into()))?;
    os::write(&stage.join("version"), net::hex(Sha256::digest(PACK)).as_bytes())?;
    fs::remove_file(stage.join(".mahjongtech-stage")).map_err(|e| e.to_string())?;
    swap_scripts(&sc,&stage,&previous)?;
    if is_script_tree(&previous) {let _ = fs::remove_dir_all(previous);}
    Ok(())
}

/// 仅执行已选解释器，关闭用户站点、外部模块搜索路径和字节码写入。
pub fn python(args: &[&str]) -> Res<std::process::Command> {
    let exe = python_exe();
    if !exe.is_file() || (!busy() && !compatible(&choice().probe)) {
        return Err("运行环境还没装好，请先到「运行环境」安装".into());
    }
    unpack()?;
    let mut c = python_command();
    c.args(["-I", "-B", "-X", "utf8"]).args(args)
        .current_dir(scripts())
        .env_remove("PYTHONPATH")
        .env_remove("PYTHONHOME")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("RELAY_DATA", relay_data())
        .env("STUDY_DATA", os::home().join("study"))
        .env("REPLAYS_DIR", os::home().join("replays"))
        .env("MODELS_DIR", crate::feed::models_dir())
        .env("RIICHI_MODELS", crate::feed::models_dir())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    Ok(c)
}
pub fn run(args: &[&str], what: &str) -> Res<String> {
    let mut cmd = python(args)?;
    let out = if args.iter().any(|arg| matches!(*arg, "--self-test" | "self-test")) {
        probe_output(&mut cmd, what)?
    } else {
        cmd.output().map_err(|e| format!("{what}：{e}"))?
    };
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

    fn staged_legacy_app(dir: &Path) {
        for name in ["relay/account", "study", "consumer-runtime"] {
            fs::create_dir_all(dir.join(name)).unwrap();
        }
        for file in ["version", "relay/relay.py", "study/study.py"] {
            fs::write(dir.join(file), "legacy").unwrap();
        }
    }

    #[test]
    fn before_cleanup_migrate_old_accounts_and_preserve_corrupt_preferences() {
        let home = std::env::temp_dir().join(format!("mt-migration-{}", os::token().unwrap()));
        fs::create_dir(&home).unwrap();
        let previous = home.join("app.hud-prev");
        staged_legacy_app(&previous);
        fs::write(previous.join("relay/account/1.json"), b"{\"id\":1}").unwrap();
        fs::write(previous.join("consumer-runtime/hud_preferences.json"), b"{\"layout\":3}").unwrap();
        fs::write(previous.join("consumer-runtime/monitor_config.json"), b"{broken").unwrap();
        prepare_at(&home).unwrap();
        assert_eq!(fs::read(home.join("app/consumer-runtime/monitor_config.json")).unwrap(), b"{broken");
        let cfg: Value = serde_json::from_slice(&fs::read(home.join("monitor_config.json")).unwrap()).unwrap();
        assert_eq!(cfg["execution_mode"], "simulation");
        assert_eq!(cfg["auto_next_enabled"], false);
        fs::write(home.join("hud_preferences.json"), b"{\"layout\":2}").unwrap();
        close_at(&home).unwrap();
        assert!(!home.join("app").exists());
        assert_eq!(fs::read(home.join("relay/account/1.json")).unwrap(), b"{\"id\":1}");
        assert_eq!(fs::read(home.join("hud_preferences.json")).unwrap(), b"{\"layout\":2}");
        let backups: Vec<_> = fs::read_dir(&home).unwrap().flatten()
            .filter(|e| e.file_name().to_string_lossy().starts_with("monitor_config.corrupt-")).collect();
        assert_eq!(backups.len(), 1);
        assert_eq!(fs::read(backups[0].path()).unwrap(), b"{broken");
        fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn shutdown_keeps_unmigrated_and_unrelated_files() {
        let home = std::env::temp_dir().join(format!("mt-guard-{}", os::token().unwrap()));
        fs::create_dir(&home).unwrap();
        let app = home.join("app");
        staged_legacy_app(&app);
        let account = app.join("relay/account/2.json");
        fs::write(&account, b"broken").unwrap();
        assert!(close_at(&home).is_err());
        assert_eq!(fs::read(&account).unwrap(), b"broken");
        fs::rename(&app, home.join("legacy")).unwrap();
        fs::create_dir(&app).unwrap();
        fs::write(app.join("notes"), b"keep").unwrap();
        close_at(&home).unwrap();
        assert_eq!(fs::read(app.join("notes")).unwrap(), b"keep");
        fs::write(home.join("other.data"), b"keep").unwrap();
        let archive = home.join(lock().python.file);
        fs::write(&archive, b"cached").unwrap();
        clear_downloads_at(&home);
        assert!(!archive.exists());
        assert_eq!(fs::read(home.join("other.data")).unwrap(), b"keep");
        fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn never_discard_a_corrupt_config_if_backup_conflicts() {
        let home = std::env::temp_dir().join(format!("mt-backup-{}", os::token().unwrap()));
        fs::create_dir(&home).unwrap();
        let app = home.join("app");
        staged_legacy_app(&app);
        let old = app.join("consumer-runtime/monitor_config.json");
        fs::write(&old, b"bad").unwrap();
        let hash = net::hex(Sha256::digest(b"bad"));
        let backup = home.join(format!("monitor_config.corrupt-{}.bak", &hash[..16]));
        fs::write(&backup, b"unrelated").unwrap();
        assert!(close_at(&home).is_err());
        assert_eq!(fs::read(old).unwrap(), b"bad");
        assert_eq!(fs::read(backup).unwrap(), b"unrelated");
        fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn locked_space_and_compatibility_checks() {
        let l = lock();
        let wheels: Vec<_> = l.files.iter().collect();
        let bytes = download_bytes(Some(&l.python), &wheels);
        assert_eq!(install_space(0), 0);
        assert_eq!(install_space(bytes), bytes * 5 + (100 << 20));
        assert!(install_space(bytes) > (500 << 20));
        let mut info = json!({"version":"3.12.14","arch":"64bit","numpy_op_ok":true,
            "pins_verified":true,"onnx_providers":["CPUExecutionProvider"]});
        assert!(compatible(&info));
        info["arch"] = json!("32bit");
        assert!(!compatible(&info));
        info["arch"] = json!("64bit");
        info["error"] = json!("missing");
        assert!(!compatible(&info));
        assert!(!compatible(&Value::Null));
    }

    #[test]
    fn fresh_python_diagnostics() {
        let d = python_diagnosis(&json!({"exists": false}));
        assert_eq!(d["message"], "未找到 CPython 3.12 x64。");
        assert_eq!(d["missing"], json!([]));
        let other = json!({"version":"3.13.0", "arch":"32bit", "error":"需要 Windows x64 的 CPython 3.12"});
        let d = python_diagnosis(&other);
        let msg = d["message"].as_str().unwrap();
        assert!(msg.contains("3.13.0") && msg.contains("32bit") && msg.contains("3.12"));
        assert!(!compatible(&other));
    }

    #[test]
    fn partial_python_diagnostics() {
        let version = json!({"version":"3.12.5", "arch":"64bit", "missing_count":1,
            "error":"1 项依赖缺失或版本不匹配", "missing":["numpy==2.2.6（已装 1.2.3）"]});
        let d = python_diagnosis(&version);
        assert!(d["message"].as_str().unwrap().contains("3.12.5"));
        assert_eq!(d["missing"], version["missing"]);
        assert!(!compatible(&version));
        let failed = json!({"version":"3.12.5","arch":"64bit","pins_verified":true,"error":"无法加载 numpy"});
        assert!(python_diagnosis(&failed)["message"].as_str().unwrap().contains("无法加载 numpy"));
        assert!(!compatible(&failed));
    }

    #[test]
    fn compatible_python_diagnostics() {
        let valid = json!({"version":"3.12.14","arch":"64bit","numpy_op_ok":true,
            "pins_verified":true,"onnx_providers":["CPUExecutionProvider"]});
        assert!(python_diagnosis(&valid).is_null());
        let mut unsupported = valid;
        unsupported["onnx_providers"] = json!([]);
        assert!(!python_diagnosis(&unsupported).is_null());
    }

    #[test]
    fn select_best_python_diagnostic() {
        let none = json!({"exists":false});
        let failed = json!({"error":"launch failed"});
        let wrong = json!({"version":"3.11.0", "error":"wrong version"});
        let empty = json!({"version":"3.12.5", "missing_count":78});
        let near = json!({"version":"3.12.5", "missing_count":1});
        let native = json!({"version":"3.12.5", "pins_verified":true, "error":"native module"});
        for (less, more) in [(&none, &failed), (&failed, &wrong), (&wrong, &empty), (&empty, &near), (&near, &native)] {
            assert!(prefer_diagnostic(more, less));
            assert!(!prefer_diagnostic(less, more));
        }
    }

    /// Use an empty CPython 3.12 venv. Probe just that interpreter to avoid
    /// accidentally discovering another complete Python on the test machine.
    #[test]
    #[ignore]
    fn incomplete_python_detected_without_installation() {
        let exe = PathBuf::from(std::env::var_os("MAHJONGTECH_PYTHON").expect("test venv"));
        assert!(std::env::var_os("MAHJONGTECH_HOME").is_some());
        assert!(!root().exists(), "use an empty temporary test directory");
        let l = lock();
        let pins: BTreeMap<_, _> = l.files.iter().map(|w| (&w.name, &w.version)).collect();
        let info = probe_python(&exe, &serde_json::to_string(&pins).unwrap(), false);
        assert!(!compatible(&info));
        let report = python_diagnosis(&info);
        let missing = report["missing"].as_array().unwrap();
        assert!(missing.iter().any(|name| name.as_str().is_some_and(|s| s.starts_with("numpy=="))));
        assert_eq!(missing.len() as u64, info["missing_count"].as_u64().unwrap());
        assert!(!root().exists() && !os::home().join("download").exists());
    }

    /// Run with MAHJONGTECH_PYTHON set to an isolated, pinned venv.
    #[test]
    #[ignore]
    fn external_environment_detected_without_installation() {
        let expected = PathBuf::from(std::env::var_os("MAHJONGTECH_PYTHON").expect("test venv"));
        assert!(std::env::var_os("MAHJONGTECH_HOME").is_some());
        assert!(!root().exists(), "use an empty temporary test directory");
        rescan_python();
        assert_eq!(python_exe(), expected);
        assert!(external_python() && components_ready());
        assert!(state()["python_diagnosis"].is_null());
        assert_eq!(missing_bytes(), 0);
        let child = python_command()
            .args(["-I", "-B", "-X", "utf8", "-c",
                "import json,os,sys,numpy;print(json.dumps([os.getpid(),sys.executable]))"])
            .stdout(Stdio::piped()).spawn().unwrap();
        let pid = child.id();
        let output = child.wait_with_output().unwrap();
        assert!(output.status.success());
        let result: Value = serde_json::from_slice(&output.stdout).unwrap();
        assert_eq!(result[0], pid);
        assert_eq!(Path::new(result[1].as_str().unwrap()), expected);
        install(false).unwrap();
        assert!(!root().exists());
        assert!(!os::home().join("download").exists());
    }

    #[test]
    fn hud_upgrade() {
        let test = std::env::temp_dir().join(format!("hud-upgrade-{}-{}",std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        let old = test.join("app");
        let stage = test.join("new");
        let prev = test.join("prev");
        fs::create_dir_all(&old).unwrap();
        fs::write(old.join("version"), "old").unwrap();
        let mut hashes = BTreeMap::new();
        for name in ["backend/server.py", "backend/hud_config.py", "backend/monitor.py", "backend/continuation.py", "dist-hud/hud-build.json",
                     "vendor/mhm_bridge/convert.py", "config.yaml", "dist-hud/index.html"] {
            let key = format!("consumer-runtime/{name}");
            let file = stage.join(&key);
            fs::create_dir_all(file.parent().unwrap()).unwrap();
            fs::write(&file,b"new").unwrap();
            hashes.insert(key, net::hex(Sha256::digest(b"new")));
        }
        fs::write(stage.join("hud-files.json"), serde_json::to_vec(&hashes).unwrap()).unwrap();
        let module = stage.join("consumer-runtime/backend/monitor.py");
        fs::write(&module,b"bad").unwrap();
        assert!(swap_scripts(&old,&stage,&prev).is_err());
        assert_eq!(fs::read(old.join("version")).unwrap(),b"old");
        fs::write(&module,b"new").unwrap();
        // Moving active also moves this nested stage, forcing the second rename to fail.
        let nested = old.join("nested");
        fs::rename(&stage, &nested).unwrap();
        assert!(swap_scripts(&old, &nested, &prev).is_err());
        assert_eq!(fs::read(old.join("version")).unwrap(), b"old");
        assert!(hud_valid(&nested) && !prev.exists());
        fs::rename(&nested, &stage).unwrap();
        swap_scripts(&old,&stage,&prev).unwrap();
        assert!(hud_valid(&old));
        assert_eq!(fs::read(prev.join("version")).unwrap(),b"old");
        recover_scripts(&old, &prev).unwrap();
        assert!(hud_valid(&old));
        assert!(prev.is_dir());
        let newer = test.join("second");
        fs::rename(&prev, &newer).unwrap();
        fs::rename(&old, &prev).unwrap();
        recover_scripts(&old, &prev).unwrap();
        assert!(hud_valid(&old));
        fs::rename(&old, &prev).unwrap();
        fs::rename(&newer, &old).unwrap();
        let failed = old.with_extension("hud-failed");
        fs::create_dir(&failed).unwrap();
        assert!(recover_scripts(&old, &prev).is_err());
        assert!(hud_valid(&prev));
        fs::rename(&failed, test.join("prior-failure")).unwrap();
        recover_scripts(&old, &prev).unwrap();
        assert!(hud_valid(&old));
        assert_eq!(fs::read(failed.join("version")).unwrap(), b"old");
        assert!(!prev.exists());
        fs::rename(&failed, &prev).unwrap();
        fs::write(old.join("consumer-runtime/backend/monitor.py"), b"bad").unwrap();
        assert!(recover_scripts(&old, &prev).is_err());
        assert!(old.is_dir() && prev.is_dir());
        fs::remove_dir_all(test).unwrap();
    }
    #[test]
    fn hud_config_migration() {
        let base = std::env::temp_dir().join(format!("hud-config-{}-{}", std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        fs::create_dir(&base).unwrap();
        let src = base.join("legacy.json");
        let dst = base.join("new/monitor_config.json");
        fs::write(&src, b"{}").unwrap();
        migrate_file_if_missing(&src, &dst).unwrap();
        assert_eq!(fs::read(&dst).unwrap(), b"{}");
        fs::write(&src, b"changed").unwrap();
        migrate_file_if_missing(&src, &dst).unwrap();
        assert_eq!(fs::read(&dst).unwrap(), b"{}");
        let missing = base.join("missing.json");
        assert!(migrate_file_if_missing(&src, &missing).is_err());
        assert!(!missing.exists());
        fs::write(&src, b"{}").unwrap();
        assert!(migrate_file_if_missing(&src, &dst.join("blocked.json")).is_err());
        let occupied = base.join("occupied.json");
        fs::create_dir(&occupied).unwrap();
        assert!(migrate_file_if_missing(&src, &occupied).is_err());
        assert!(occupied.is_dir());
        assert!(!fs::read_dir(&base).unwrap().flatten().any(|e| e.file_name().to_string_lossy().contains("migrating-")));
        let old_dir = base.join("legacy");
        fs::create_dir(&old_dir).unwrap();
        fs::write(old_dir.join("broken.json"), b"{").unwrap();
        assert!(migrate_dir_json_if_missing(&old_dir, &base.join("target")).is_err());
        fs::write(old_dir.join("broken.json"), b"{}").unwrap();
        migrate_dir_json_if_missing(&old_dir, &base.join("target")).unwrap();
        assert_eq!(fs::read(base.join("target/broken.json")).unwrap(), b"{}");
        fs::remove_dir_all(base).unwrap();
    }
    #[test]
    fn places() {
        assert_eq!(wheel_place("numpy/a.py").unwrap(), "Lib/site-packages/numpy/a.py");
        assert_eq!(wheel_place("m-1.data/data/msvcp140.dll").unwrap(), "msvcp140.dll");
        assert_eq!(wheel_place("m-1.data/data/Scripts/msvcp140.dll"), None);
        assert_eq!(wheel_place("m-1.data/platlib/x/y.pyd").unwrap(), "Lib/site-packages/x/y.pyd");
        assert_eq!(wheel_place("m-1.data/scripts/x"), None);
    }
    #[test]
    fn private_runtime_broken_stamp_recovery() {
        let dir=std::env::temp_dir().join(format!("broken-{}-{}",std::process::id(),os::now_ms())).join("runtime");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join(".mahjongtech-runtime"),b"").unwrap();
        for data in [None,Some("not json")] {
            if let Some(x)=data { fs::write(dir.join("stamp.json"),x).unwrap(); }
            let result=replace_private_runtime(&dir,||Err("cancel".into()));
            assert!(result.unwrap_err().contains("已恢复"));
            assert!(dir.join(".mahjongtech-runtime").exists());
        }
    }
    #[test]
    #[ignore = "requires an isolated legacy fixture"]
    fn private_runtime_legacy_fixture() {
        let src = PathBuf::from(std::env::var_os("MT_LEGACY_FIXTURE").unwrap());
        let dir = std::env::temp_dir().join(format!("legacy-{}-{}",std::process::id(),os::now_ms())).join("runtime");
        fs::create_dir_all(&dir).unwrap();
        for name in ["stamp.json","python.exe","python312.dll","python312._pth"] {
            fs::copy(src.join(name),dir.join(name)).unwrap();
        }
        assert!(legacy_private_runtime(&dir));
        let result = replace_private_runtime(&dir, || {
            assert!(!dir.exists());
            fs::create_dir_all(&dir).unwrap();
            Err("offline".into())
        });
        assert!(result.unwrap_err().contains("已恢复原独立环境"));
        assert!(legacy_private_runtime(&dir));
        fs::write(dir.join("python.exe"),b"unknown").unwrap();
        assert!(replace_private_runtime(&dir,||panic!("unexpected replacement")).is_err());
        fs::copy(src.join("python.exe"),dir.join("python.exe")).unwrap();
        replace_private_runtime(&dir,||fs::create_dir_all(&dir).map_err(|e|e.to_string())).unwrap();
        assert!(!dir.join("python.exe").exists());
    }
    #[test]
    fn private_runtime_upgrade_keeps_previous_and_rolls_back_failure() {
        let base = std::env::temp_dir().join(format!("mt-upgrade-{}-{}", std::process::id(), os::now_ms()));
        let dir = base.join("runtime");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("stamp.json"), b"{}").unwrap();
        fs::write(dir.join("old"), b"previous").unwrap();
        fs::write(base.join("settings.json"), b"user").unwrap();
        assert!(replace_private_runtime(&dir, || panic!("unmarked runtime")).is_err());
        fs::write(dir.join(".mahjongtech-runtime"), b"").unwrap();
        let result = replace_private_runtime(&dir, || {
            assert!(!dir.exists());
            fs::create_dir_all(&dir).unwrap();
            fs::write(dir.join("partial"), b"failed").unwrap();
            Err("test failure".into())
        });
        assert!(result.unwrap_err().contains("已恢复原独立环境"));
        assert_eq!(fs::read(dir.join("old")).unwrap(), b"previous");
        assert!(!dir.join("partial").exists());
        replace_private_runtime(&dir, || {
            fs::create_dir_all(&dir).unwrap();
            fs::write(dir.join("new"), b"complete").unwrap();
            Ok(())
        }).unwrap();
        assert_eq!(fs::read(dir.join("new")).unwrap(), b"complete");
        assert!(fs::read_dir(&base).unwrap().flatten().any(|e| e.path().join("old").is_file()));
        assert_eq!(fs::read(base.join("settings.json")).unwrap(), b"user");
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn lock_is_complete() {
        let l = lock();
        let mut installed = Stamp::default();
        for w in &l.files {
            assert!(l.groups.values().any(|g| g.contains(&w.file)), "unassigned wheel {}", w.file);
            installed.0.insert(w.file.clone(), Entry::default());
        }
        assert!(!changes_wheel_set(&l, &installed));
        installed.0.insert("previous-0.0.1-py3-none-any.whl".into(), Entry::default());
        assert!(changes_wheel_set(&l, &installed));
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
    /// 完整安装：MAHJONGTECH_HOME=某个空目录 cargo test -- --ignored full_install
    #[test]
    #[ignore]
    fn full_install() {
        assert!(std::env::var_os("MAHJONGTECH_HOME").is_some());
        let deps_ok = || parts().iter().filter(|p| p.id != "scripts").all(|p| p.state == "ok");
        if std::env::var_os("MT_TEST_UPGRADE").is_some() {
            assert!(legacy_private_runtime(&root()));
            verify();
            assert!(legacy_private_runtime(&root()));
            install(false).unwrap();
            assert!(fs::read_dir(os::home()).unwrap().flatten().any(|e|e.file_name().to_string_lossy().starts_with("runtime.bak-") && e.path().join("stamp.json").exists()));
        } else {
            assert!(!root().exists());
            install(false).unwrap();
        }
        assert!(deps_ok(), "{}", serde_json::to_string(&parts()).unwrap());
        // 弄坏一个文件，只修那一个包
        let h11 = root().join("Lib/site-packages/h11/_state.py");
        let original = fs::read(&h11).unwrap();
        assert!(!original.is_empty());
        fs::write(&h11, b"").unwrap();
        assert!(!deps_ok());
        assert!(needs_private_repair());
        rescan_python();
        assert!((1..100_000).contains(&missing_bytes()));
        install(false).unwrap();
        assert_eq!(fs::read(&h11).unwrap(), original);
        assert!(!needs_private_repair());
        assert!(!external_python());
        assert!(deps_ok() && TOTAL.load(Relaxed) < 100_000, "{}", TOTAL.load(Relaxed));
    }
}
