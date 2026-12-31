//! 环境管理中心核心引擎：
//! - 统一环境发现（L0）、文件完整性（L1）、精确版本与架构（L2）、API/ABI 导入测试（L3）、
//!   真实最小功能与服务身份自检（L4）、依赖图根因分析、单项/全量下载部署、针对性自修复、
//!   桌面设置备份与恢复、全绿启动验收、脱敏诊断报告。
use super::{
    cert, chain, feed, game, login,
    os::{self, Res},
    repair, routes, runtime, settings, tray,
};
use serde_json::{json, Value};
use std::{
    fs,
    path::PathBuf,
    process::Stdio,
    sync::{
        atomic::{AtomicU64, Ordering},
        Mutex,
    },
    time::{Duration, Instant},
};
use tauri::{AppHandle, Emitter};

static SCAN_SEQ: AtomicU64 = AtomicU64::new(0);
static LAST_SCAN: Mutex<Option<Value>> = Mutex::new(None);

#[repr(C)]
struct MemoryStatusEx {
    dw_length: u32,
    dw_memory_load: u32,
    ull_total_phys: u64,
    ull_avail_phys: u64,
    ull_total_page_file: u64,
    ull_avail_page_file: u64,
    ull_total_virtual: u64,
    ull_avail_virtual: u64,
    ull_avail_extended_virtual: u64,
}

#[link(name = "kernel32")]
extern "system" {
    fn GlobalMemoryStatusEx(buf: *mut MemoryStatusEx) -> i32;
}

fn memory_mb() -> (u64, u64) {
    let mut st = MemoryStatusEx {
        dw_length: std::mem::size_of::<MemoryStatusEx>() as u32,
        dw_memory_load: 0,
        ull_total_phys: 0,
        ull_avail_phys: 0,
        ull_total_page_file: 0,
        ull_avail_page_file: 0,
        ull_total_virtual: 0,
        ull_avail_virtual: 0,
        ull_avail_extended_virtual: 0,
    };
    unsafe {
        if GlobalMemoryStatusEx(&mut st) != 0 {
            return (st.ull_total_phys >> 20, st.ull_avail_phys >> 20);
        }
    }
    (0, 0)
}

fn detect_gpu() -> Value {
    let tool = os::system32("nvidia-smi.exe");
    let tool = if tool.is_file() { tool } else {
        std::env::var_os("ProgramFiles").map(PathBuf::from).filter(|dir| dir.is_absolute())
            .map(|dir| dir.join("NVIDIA Corporation/NVSMI/nvidia-smi.exe")).unwrap_or(tool)
    };
    if let Ok(out) = os::hidden(&tool)
        .args(["--query-gpu=name,driver_version,memory.total,memory.free", "--format=csv,noheader,nounits"])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
    {
        if out.status.success() {
            let line = String::from_utf8_lossy(&out.stdout).lines().next().unwrap_or("").trim().to_string();
            let cols: Vec<&str> = line.split(',').map(str::trim).collect();
            if cols.len() >= 4 {
                return json!({
                    "has_nvidia": true,
                    "name": cols[0],
                    "driver": cols[1],
                    "vram_total_mb": cols[2].parse::<u64>().unwrap_or(0),
                    "vram_free_mb": cols[3].parse::<u64>().unwrap_or(0),
                    "backend": "NVIDIA GPU（仅硬件检测）",
                });
            }
        }
    }
    json!({
        "has_nvidia": false,
        "name": "未检测到 NVIDIA 独立显卡",
        "driver": "",
        "vram_total_mb": 0,
        "vram_free_mb": 0,
        "backend": "CPUExecutionProvider",
    })
}

fn mode_label(state: &Value) -> &'static str {
    if state["estop"] == true {
        return "已紧急停止";
    }
    match state["execution_mode"].as_str() {
        Some("simulation") => "模拟模式（仅提示）",
        Some("real") => "实际执行模式（可自动操作）",
        _ => "操作模式未确认",
    }
}

fn model_count(models: &Value) -> usize {
    models.as_array().map_or(0, Vec::len)
}

fn review_model(card: &Value, root: &std::path::Path, deep: bool) -> bool {
    use sha2::{Digest, Sha256};
    use std::io::Read;
    let (Some(id), Some(file), Some(hash), Some(size)) = (
        card["id"].as_str(), card["path"].as_str(), card["sha256"].as_str(), card["bytes"].as_u64()
    ) else { return false };
    let path = std::path::Path::new(file);
    if card["use"] != "review" || card["players"] != 4 || size == 0
        || hash.len() != 64 || !hash.bytes().all(|c| c.is_ascii_hexdigit())
        || id.is_empty() || id.contains(['/', '\\', ':']) || matches!(id, "." | "..")
        || path.parent() != Some(root.join(id).as_path())
        || !path.extension().is_some_and(|ext| ext.eq_ignore_ascii_case("onnx"))
        || !path.file_name().is_some_and(|n| !n.to_string_lossy().contains(':'))
        || crate::place::ensure_plain_dir(&root.join(id)).is_err()
        || !fs::symlink_metadata(path).is_ok_and(|m| m.is_file() && m.len() == size)
    {
        return false;
    }
    if !deep { return true; }
    let Ok(mut file) = fs::File::open(path) else { return false };
    let mut hasher = Sha256::new();
    let mut buffer = vec![0; 128 * 1024];
    loop {
        match file.read(&mut buffer) {
            Ok(0) => break,
            Ok(n) => hasher.update(&buffer[..n]),
            Err(_) => return false,
        }
    }
    crate::net::hex(hasher.finalize()).eq_ignore_ascii_case(hash)
}

fn required_count(items: &[Value]) -> (usize, usize) {
    let required = items.iter().filter(|item| item["required"] == true);
    (required.clone().filter(|item| item["status"] == "ok").count(), required.count())
}

fn system_info() -> Value {
    let win = |n: &str| os::registry(os::HKLM, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", n).unwrap_or_default();
    let (mem_total, mem_avail) = memory_mb();
    let home = os::home();
    let free = os::free_space(&home);
    let free_mb = free.map(|b| b >> 20).unwrap_or(0);
    let path_str = home.to_string_lossy().to_string();
    let has_non_ascii_or_space = path_str.contains(' ') || !path_str.is_ascii();
    let write_ok = os::token().is_ok_and(|id| {
        let probe = home.join(format!(".env_write_probe-{id}"));
        fs::create_dir_all(&home)
            .and_then(|_| fs::File::create_new(&probe))
            .and_then(|file| { drop(file); fs::remove_file(&probe) }).is_ok()
    });
    json!({
        "os_name": win("ProductName"),
        "os_display": win("DisplayVersion"),
        "os_build": win("CurrentBuildNumber"),
        "arch": std::env::var("PROCESSOR_ARCHITECTURE").unwrap_or_else(|_| "AMD64".into()),
        "cpu_cores": std::thread::available_parallelism().map(|n| n.get()).unwrap_or(0),
        "mem_total_mb": mem_total,
        "mem_avail_mb": mem_avail,
        "home": path_str,
        "free_mb": free_mb,
        "free_bytes": free,
        "write_ok": write_ok,
        "non_ascii_or_space_path": has_non_ascii_or_space,
        "webview2_version": tauri::webview_version().unwrap_or_default(),
        "gpu": detect_gpu(),
        "system_pythons": runtime::system_pythons(),
    })
}

/// 生成「当前版本环境说明」小公告：分成 A 类必装、B 类可选、C 类仅开发工具三类，全部来自实际锁定清单。
fn build_version_notice(lock: &Value, sys: &Value) -> Value {
    let v = &lock["versions"];
    let s = |k: &str| v[k].as_str().unwrap_or("").to_string();
    let app_ver = env!("CARGO_PKG_VERSION");
    let platform = "Windows 10 / 11 x64";
    let wv2 = sys["webview2_version"].as_str().unwrap_or("已内置");
    json!({
        "app_version": app_ver,
        "platform": platform,
        "summary": format!("麻将科技 v{app_ver} 优先检测并复用依赖完整的 Python 3.12 x64。缺少组件时可选择安装独立沙盒，已有 Python 环境保持不变。"),
        "groups": [
            {
                "tier": "A",
                "title": "A 类 · 普通用户运行必装（软件内一键部署）",
                "items": [
                    { "id": "python", "name": "CPython x64（本机或独立沙盒）", "version": format!("3.12.x · 沙盒 {}", s("python")), "platform": platform, "purpose": "运行皮肤中继、牌谱复盘与悬浮窗后端的核心解释器", "source": "华为云镜像 / npmmirror / python.org（SHA-256 核验）", "action": "install_python" },
                    { "id": "relay", "name": "mitmproxy + protobuf + PyYAML", "version": format!("{} / {} / {}", s("mitmproxy"), s("protobuf"), s("pyyaml")), "platform": platform, "purpose": "接管雀魂协议、替换全皮肤与收录四人牌谱", "source": "清华 / 阿里云 / PyPI 锁定 Wheel", "action": "install_relay" },
                    { "id": "review", "name": "ONNX Runtime + NumPy", "version": format!("{} / {}", s("onnxruntime"), s("numpy")), "platform": platform, "purpose": "神经网络牌谱复盘推理引擎与张量数值计算", "source": "清华 / 阿里云 / PyPI 锁定 Wheel", "action": "install_review" },
                    { "id": "hud", "name": "FastAPI + Uvicorn + Pydantic + RiichiEnv", "version": format!("{} / {} / {} / {}", s("fastapi"), s("uvicorn"), s("pydantic"), s("riichienv")), "platform": platform, "purpose": "实时悬浮窗 (HUD) 本地后端服务、规则计算与配置联动", "source": "清华 / 阿里云 / PyPI 锁定 Wheel", "action": "install_hud" },
                    { "id": "vcruntime", "name": "Visual C++ 2015–2022 运行库", "version": format!("msvc_runtime {}", s("msvc_runtime")), "platform": platform, "purpose": "原生扩展模块与网络驱动运行库（已随沙盒内置）", "source": "已内置于复盘组件，无需另装", "action": "install_review" },
                    { "id": "webview2", "name": "Microsoft Edge WebView2", "version": if wv2.is_empty() { "要求 ≥ 100" } else { wv2 }, "platform": platform, "purpose": "主界面与内置实时悬浮窗渲染引擎", "source": "Windows 系统组件 / 微软官方引导", "action": "check_all" },
                ]
            },
            {
                "tier": "B",
                "title": "B 类 · 按所选功能启用的可选环境",
                "items": [
                    { "id": "cert", "name": "本机 HTTPS 证书", "version": "本机独有 2048-bit CA", "platform": "仅客户端模式需要", "purpose": "接管 Steam 雀魂客户端连接（网页版无需安装）", "source": "本地生成，私钥不离本机", "action": "install_cert" },
                    { "id": "models", "name": "ONNX 复盘模型文件", "version": "Mortal / 免费模型", "platform": "CPU / GPU 通用", "purpose": "复盘页 AI 恶手率与最优切牌分析", "source": "软件内「免费模型」页一键下载", "action": "open_models" },
                    { "id": "gpu", "name": "NVIDIA GPU / CUDA（可选加速）", "version": "无独显自动走 CPU 后端", "platform": "NVIDIA CUDA 12.x（可选）", "purpose": "加速大型神经网络模型推理；普通消费端 CPU 即可流畅运行", "source": "自动识别本机驱动，无需强制安装", "action": "check_all" },
                ]
            },
            {
                "tier": "C",
                "title": "C 类 · 仅开发与编译打包工具（消费端无需安装）",
                "items": [
                    { "id": "dev_rust", "name": "Rust + Cargo + Tauri 2", "version": "Tauri 2.x / Rust 2021", "platform": "仅开发构建", "purpose": "桌面壳编译与安全更新引擎（消费端无需安装）", "source": "已编译进 麻将科技.exe", "action": "none" },
                    { "id": "dev_web", "name": "Node.js + React 19 + TypeScript + Vite", "version": "Node 26 / React 19 / Vite 8", "platform": "仅开发构建", "purpose": "前端界面与悬浮窗页面构建（消费端无需安装）", "source": "已打包进静态资源", "action": "none" },
                ]
            }
        ]
    })
}

fn snapshot_file() -> PathBuf {
    os::home().join("env_snapshots.json")
}

pub fn list_snapshots() -> Value {
    fs::read(snapshot_file())
        .ok()
        .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
        .filter(|v| v.is_array())
        .unwrap_or_else(|| json!([]))
}

pub fn save_snapshot(scan: &Value, note: &str) -> Res<Value> {
    let mut arr = list_snapshots().as_array().cloned().unwrap_or_default();
    let entry = json!({
        "id": format!("snap-{}", os::now_ms()),
        "at": os::now_ms(),
        "app_version": env!("CARGO_PKG_VERSION"),
        "note": note,
        "ready_to_launch": scan["summary"]["ready_to_launch"],
        "required_ok": scan["summary"]["required_ok"],
        "required_total": scan["summary"]["required_total"],
        "settings": settings::get(),
        "versions": scan["lock"]["versions"],
    });
    arr.insert(0, entry.clone());
    arr.truncate(12);
    os::write(&snapshot_file(), serde_json::to_string_pretty(&arr).map_err(|e| e.to_string())?.as_bytes())?;
    Ok(entry)
}

/// 执行完整分级检测（L0~L4），返回唯一 scan_id、系统信息、版本小公告、逐项红/绿/黄/灰状态与依赖根因。
pub fn scan(app: Option<&AppHandle>, deep: bool) -> Value {
    let t0 = Instant::now();
    let scan_id = SCAN_SEQ.fetch_add(1, Ordering::Relaxed) + 1;
    if deep && !runtime::busy() {
        runtime::refresh_environment();
    }
    let lock = runtime::lock_manifest();
    let rt_state = runtime::state();
    let rt_parts = rt_state["parts"].as_array().cloned().unwrap_or_default();
    let part_state = |id: &str| -> (&str, String) {
        rt_parts
            .iter()
            .find(|p| p["id"].as_str() == Some(id))
            .map(|p| (
                match p["state"].as_str().unwrap_or("missing") {
                    "ok" => "ok",
                    "working" => "working",
                    "broken" => "error",
                    _ => "missing",
                },
                p["detail"].as_str().unwrap_or("").to_string(),
            ))
            .unwrap_or(("missing", "尚未安装".into()))
    };

    let sys = system_info();
    let external = runtime::external_python();
    let probe = if runtime::busy() { Value::Null } else { runtime::python_probe() };
    let candidate = probe["executable"].as_str().map(PathBuf::from);
    let is_local = external || candidate.as_ref().is_some_and(|p| *p != runtime::folder().join("python.exe"));
    let site_packages = if is_local {
        probe["prefix"].as_str().map(PathBuf::from).unwrap_or_else(runtime::folder)
    } else {
        runtime::folder()
    }.join("Lib/site-packages");
    let py_ok_files = part_state("python").0 == "ok";
    let py_ver = probe["version"].as_str().unwrap_or("").to_string();
    let py_err = probe["error"].as_str().unwrap_or("").to_string();
    let py_ok = py_ok_files && py_ver.starts_with("3.12.") && probe["arch"] == "64bit"
        && probe["dependency_conflict"] != true
        && (py_err.is_empty() || probe["missing_count"].is_number());

    let mod_ok = |name: &str| -> bool {
        probe["modules"][name]
            .as_str()
            .is_some_and(|v| !v.starts_with("ERR:"))
    };

    let mut items: Vec<Value> = Vec::new();
    let mut root_causes: Vec<String> = Vec::new();
    let checked_ms = os::now_ms();
    let s = settings::get();
    let logged_in = login::active();

    // 1. A类：系统与目录读写 (L1/L2)
    let write_ok = sys["write_ok"].as_bool().unwrap_or(false);
    let free_mb = sys["free_mb"].as_u64().unwrap_or(0);
    let missing = runtime::missing_bytes();
    let need = runtime::install_space(missing);
    let need_mib = need.div_ceil(1 << 20);
    let short = sys["free_bytes"].as_u64().is_some_and(|free| free < need);
    let sys_status = if !write_ok || short { "error" } else { "ok" };
    items.push(json!({
        "id": "system",
        "tier": "A",
        "category": "base",
        "name": "系统环境与安装目录",
        "purpose": "核验 Windows 64 位架构、目录读写权限、中文/空格路径兼容与磁盘空间",
        "required": true,
        "status": sys_status,
        "level": "L2",
        "installed_version": format!("{} ({})", sys["os_display"].as_str().unwrap_or("Windows"), sys["arch"].as_str().unwrap_or("AMD64")),
        "required_version": if need > 0 { format!("Windows 10/11 x64 · 剩余 ≥ {need_mib} MiB") } else { "Windows 10/11 x64".into() },
        "path": sys["home"],
        "bytes": 0,
        "detail": if !write_ok {
            "安装目录无法写入，请检查权限或更换安装位置".to_string()
        } else if short {
            format!("安装至少需要 {need_mib} MiB，仅剩 {free_mb} MiB，请清理磁盘或更换安装盘")
        } else if sys["free_bytes"].is_null() {
            "目录可写，无法读取剩余空间".into()
        } else if need > 0 {
            format!("剩余 {free_mb} MiB · 待下载 {:.1} MiB · 安装至少需要 {need_mib} MiB", missing as f64 / 1048576.0)
        } else {
            format!("读写正常 · 剩余 {:.1} GiB · 支持中文/空格路径", free_mb as f64 / 1024.0)
        },
        "error_code": if !write_ok { "E1001" } else if short { "E7001" } else { "" },
        "action": "check",
        "checked_ms": checked_ms,
    }));

    // 2. A类：WebView2 运行时 (L2)
    let wv2 = sys["webview2_version"].as_str().unwrap_or("");
    let webview_ok = wv2.split('.').next().and_then(|v| v.parse::<u32>().ok()).is_some_and(|major| major >= 100);
    items.push(json!({
        "id": "webview2",
        "tier": "A",
        "category": "base",
        "name": "Microsoft Edge WebView2",
        "purpose": "桌面主界面与内置实时悬浮窗渲染引擎",
        "required": true,
        "status": if webview_ok { "ok" } else { "error" },
        "level": "L2",
        "installed_version": if wv2.is_empty() { "未检测到" } else { wv2 },
        "required_version": "≥ 100.0",
        "path": "系统运行时",
        "bytes": 0,
        "detail": if webview_ok { format!("已就绪（{wv2}），可正常渲染主界面与内置悬浮窗") } else { "未检测到兼容的 WebView2 运行时，请安装或更新到 100 以上版本".into() },
        "error_code": if webview_ok { "" } else { "E1002" },
        "action": "check",
        "checked_ms": checked_ms,
    }));

    // Failed external probes are diagnostic only. Display the actual examined
    // interpreter and keep the private installation target separate.
    if !py_ok {
        root_causes.push("python".into());
    }
    let py_status = if part_state("python").0 == "working" {
        "working"
    } else if py_ok {
        "ok"
    } else {
        "error"
    };
    items.push(json!({
        "id": "python",
        "tier": "A",
        "category": "base",
        "name": if external { "本机 Python 3.12 x64" } else if is_local { "本机 Python 环境" } else { "Python 3.12.10 独立沙盒" },
        "purpose": "运行皮肤中继、牌谱复盘和实时悬浮窗后端的隔离 Python 环境（不改动系统 Python）",
        "required": true,
        "status": py_status,
        "level": if py_ok { "L3" } else { "L1" },
        "installed_version": if py_ver.is_empty() { "未就绪" } else { &py_ver },
        "required_version": "CPython 3.12.x · Windows x64",
        "path": candidate.unwrap_or_else(runtime::python_exe),
        "bytes": if external { json!(0) } else { lock["python"]["bytes"].clone() },
        "detail": if py_ok && external {
            format!("已复用本机 Python {py_ver} x64，锁定依赖版本与导入验证通过")
        } else if py_ok {
            format!("已验证独立沙盒 Python {py_ver} x64")
        } else if let Some(reason) = rt_state["python_diagnosis"]["message"].as_str() {
            format!("{reason}可选择安装独立沙盒，现有 Python 保持不变。")
        } else {
            "未找到兼容的 Python 3.12 x64 环境。可选择安装独立沙盒".into()
        },
        "error_code": if py_ok { "" } else { "E1010" },
        "action": if py_ok { "reinstall_python" } else { "install_python" },
        "checked_ms": checked_ms,
    }));

    // 4. A类：皮肤中继组件 (L1-L3/L4)
    let (relay_st, relay_det) = part_state("relay");
    let relay_imports = py_ok && mod_ok("mitmproxy") && mod_ok("mitmproxy.tools.dump")
        && mod_ok("google.protobuf") && mod_ok("yaml") && mod_ok("loguru");
    let relay_ok = relay_st == "ok" && relay_imports;
    let relay_blocked = !py_ok;
    let selftest = deep && logged_in && !runtime::busy() && rt_state["python_diagnosis"].is_null();
    let relay_selftest = if selftest && relay_ok {
        runtime::run(&["relay/relay.py", "--self-test"], "皮肤中继自检").err()
    } else {
        None
    };
    let relay_final_ok = relay_ok && relay_selftest.is_none();
    items.push(json!({
        "id": "relay",
        "tier": "A",
        "category": "base",
        "name": "皮肤中继与牌谱收录组件",
        "purpose": "mitmproxy + protobuf + PyYAML：接管雀魂协议、替换皮肤与收录四人牌谱",
        "required": true,
        "blocked_by": if relay_blocked { "python" } else { "" },
        "status": if relay_st == "working" { "working" } else if relay_final_ok { "ok" } else { "error" },
        "level": if selftest && relay_final_ok { "L4" } else if relay_final_ok { "L3" } else { "L1" },
        "installed_version": if relay_imports { format!("mitmproxy {}", lock["versions"]["mitmproxy"].as_str().unwrap_or("")) } else { "缺失或不完整".into() },
        "required_version": format!("mitmproxy {} · protobuf {}", lock["versions"]["mitmproxy"].as_str().unwrap_or(""), lock["versions"]["protobuf"].as_str().unwrap_or("")),
        "path": site_packages,
        "bytes": lock["groups"]["relay"]["bytes"],
        "detail": if let Some(err) = relay_selftest {
            format!("模块存在但自检未通过：{err}")
        } else if relay_final_ok {
            "全部依赖完整，mitmproxy / protobuf / PyYAML 导入验证通过".into()
        } else if relay_blocked {
            "需要先准备兼容的 Python 3.12 x64 环境".into()
        } else if !relay_det.is_empty() {
            format!("{relay_det}，点击「下载安装」补齐")
        } else {
            "缺少皮肤中继依赖包，点击「下载安装」自动补齐".into()
        },
        "error_code": if relay_final_ok { "" } else { "E2010" },
        "action": if relay_final_ok { "reinstall_relay" } else { "install_relay" },
        "checked_ms": checked_ms,
    }));

    // 5. A类：牌谱复盘与神经网络推理引擎 (L1-L4)
    let (rev_st, rev_det) = part_state("review");
    let ort_ver = probe["modules"]["onnxruntime"].as_str().unwrap_or("");
    let np_ver = probe["modules"]["numpy"].as_str().unwrap_or("");
    let np_op = probe["numpy_op_ok"].as_bool().unwrap_or(false);
    let cpu_provider = probe["onnx_providers"].as_array()
        .is_some_and(|list| list.iter().any(|p| p.as_str() == Some("CPUExecutionProvider")));
    let rev_imports = py_ok && mod_ok("onnxruntime") && mod_ok("numpy") && np_op && cpu_provider;
    let rev_ok = rev_st == "ok" && rev_imports;
    let rev_selftest = if selftest && rev_ok {
        runtime::run(&["study/study.py", "self-test"], "牌谱复盘自检").err()
    } else {
        None
    };
    let rev_final_ok = rev_ok && rev_selftest.is_none();
    items.push(json!({
        "id": "review",
        "tier": "A",
        "category": "ai",
        "name": "牌谱复盘与推理引擎（ONNX Runtime + NumPy）",
        "purpose": "本地神经网络模型推理、张量计算与 Visual C++ 运行库",
        "required": true,
        "blocked_by": if !py_ok { "python" } else { "" },
        "status": if rev_st == "working" { "working" } else if rev_final_ok { "ok" } else { "error" },
        "level": if selftest && rev_final_ok { "L4" } else if rev_final_ok { "L3" } else { "L1" },
        "installed_version": if rev_imports { format!("ONNX Runtime {ort_ver} · NumPy {np_ver}") } else { "缺失或不完整".into() },
        "required_version": format!("ONNX Runtime {} · NumPy {}", lock["versions"]["onnxruntime"].as_str().unwrap_or(""), lock["versions"]["numpy"].as_str().unwrap_or("")),
        "path": site_packages,
        "bytes": lock["groups"]["review"]["bytes"],
        "detail": if let Some(err) = rev_selftest {
            format!("复盘引擎自检未通过：{err}")
        } else if rev_final_ok {
            format!("ONNX Runtime {ort_ver} 与 NumPy {np_ver} 导入、NumPy 运算和 CPU 后端枚举通过")
        } else if !py_ok {
            "需要先准备兼容的 Python 3.12 x64 环境".into()
        } else if !rev_det.is_empty() {
            format!("{rev_det}，点击「下载安装」补齐")
        } else {
            "缺少复盘推理依赖，点击「下载安装」自动补齐".into()
        },
        "error_code": if rev_final_ok { "" } else { "E2020" },
        "action": if rev_final_ok { "reinstall_review" } else { "install_review" },
        "checked_ms": checked_ms,
    }));

    // 6. A类：实时悬浮窗 (HUD) 后端依赖 + 页面资源 (L1-L4)
    let (hud_st, hud_det) = part_state("hud");
    let hud_imports = py_ok
        && mod_ok("fastapi")
        && mod_ok("uvicorn")
        && mod_ok("pydantic")
        && mod_ok("starlette")
        && mod_ok("opentelemetry")
        && mod_ok("riichienv")
        && mod_ok("psutil")
        && mod_ok("PIL")
        && mod_ok("scipy");
    let hud_dir = tray::find_consumer_runtime_dir();
    let hud_server_ok = hud_dir.as_ref().is_some_and(|d| d.join("backend/server.py").is_file());
    let hud_vendor_ok = hud_dir.as_ref().is_some_and(|d| d.join("vendor/core/rules/shanten.py").is_file());
    let hud_dist_ok = hud_dir.as_ref().is_some_and(|d| d.join("dist-hud/index.html").is_file());
    let hud_assets_ok = !logged_in || (hud_server_ok && hud_vendor_ok && hud_dist_ok);
    let hud_p = tray::hud_port();
    let hud_health = tray::probe_backend_health(hud_p);
    let hud_live = hud_health.as_ref().is_some_and(crate::hud_boot::ready);
    let mut hud_import_err = hud_health.as_ref().filter(|_| !hud_live)
        .map(|_| "服务已响应，悬浮窗页面校验未通过".to_string());
    if selftest && hud_imports && hud_health.is_none() {
        if let Some(ref cdir) = hud_dir {
            let mut cmd = runtime::python_command();
            cmd.current_dir(cdir)
                .args(["-I", "-B", "-X", "utf8", "-c", crate::hud_boot::SCRIPT, "--check"])
                .env_remove("PYTHONPATH")
                .env_remove("PYTHONHOME")
                .env_remove("MAHJONGTECH_QUEUE_CHECK_ONLY")
                .env("MAHJONGTECH_HOME", os::home())
                .env("RIICHI_MODELS", crate::feed::models_dir())
                .env("MODELS_DIR", crate::feed::models_dir())
                .env("RIICHI_PROXY_PORT", s.port.to_string())
                .env("RIICHI_PORT", hud_p.to_string())
                .env("HUD_PANEL_DIST", cdir.join("dist-hud"));
            hud_import_err = match runtime::probe_output(&mut cmd, "悬浮窗加载检查") {
                Err(e) => Some(e),
                Ok(o) if !o.status.success() => Some(String::from_utf8_lossy(&o.stderr)
                    .lines().rev().find(|l| !l.trim().is_empty())
                    .unwrap_or("悬浮窗后端模块加载失败").trim().to_string()),
                Ok(_) => None,
            };
        }
    }
    let hud_ok = hud_st == "ok" && hud_imports && hud_assets_ok && hud_import_err.is_none();
    items.push(json!({
        "id": "hud",
        "tier": "A",
        "category": "hud",
        "name": "实时悬浮窗 (HUD) 后端与页面",
        "purpose": "FastAPI + Uvicorn + Pydantic + RiichiEnv + 悬浮窗页面（支持内置 WebView2 窗口）",
        "required": true,
        "blocked_by": if !py_ok { "python" } else { "" },
        "status": if hud_st == "working" { "working" } else if hud_ok { "ok" } else { "error" },
        "level": if hud_live || (selftest && hud_ok) { "L4" } else if hud_ok { "L3" } else { "L1" },
        "installed_version": if hud_imports {
            format!("FastAPI {} · Uvicorn {}", probe["modules"]["fastapi"].as_str().unwrap_or("ok"), probe["modules"]["uvicorn"].as_str().unwrap_or("ok"))
        } else {
            "缺失或不完整".into()
        },
        "required_version": format!("FastAPI {} · Uvicorn {} · RiichiEnv {}", lock["versions"]["fastapi"].as_str().unwrap_or(""), lock["versions"]["uvicorn"].as_str().unwrap_or(""), lock["versions"]["riichienv"].as_str().unwrap_or("")),
        "path": hud_dir.as_ref().map(|d| d.display().to_string()).unwrap_or_else(|| runtime::scripts_dir().join("consumer-runtime").display().to_string()),
        "bytes": lock["groups"]["hud"]["bytes"],
        "detail": if let Some(ref err) = hud_import_err {
            format!("悬浮窗后端加载失败：{err}")
        } else if hud_ok {
            if hud_live {
                format!("悬浮窗服务已在端口 {hud_p} 在线，页面校验通过")
            } else {
                if !logged_in { "后端依赖导入通过，登录后才能检查悬浮窗页面".into() }
                else { "后端依赖导入通过，已找到悬浮窗页面。实际窗口会在启动时检查".into() }
            }
        } else if !py_ok {
            "需要先准备兼容的 Python 3.12 x64 环境".into()
        } else if !hud_imports || hud_st != "ok" {
            format!("{}，点击「下载安装」自动补齐悬浮窗后端依赖", if hud_det.is_empty() { "缺少 FastAPI / Uvicorn / Pillow / SciPy / RiichiEnv 依赖" } else { &hud_det })
        } else {
            "悬浮窗脚本或页面资源缺失，点击「修复」重新解包".into()
        },
        "error_code": if hud_ok { "" } else { "E2030" },
        "action": if !hud_imports || hud_st != "ok" { "install_hud" } else if !hud_assets_ok || hud_import_err.is_some() { "install_scripts" } else { "reinstall_hud" },
        "checked_ms": checked_ms,
    }));

    // 7. A类：麻将科技加密脚本包
    let (sc_st, _) = part_state("scripts");
    let sc_ok = !logged_in || sc_st == "ok";
    items.push(json!({
        "id": "scripts",
        "tier": "A",
        "category": "base",
        "name": "麻将科技核心脚本包",
        "purpose": "皮肤中继脚本、牌谱复盘脚本、悬浮窗后端与 dist-hud 前端页面",
        "required": true,
        "status": if !logged_in { "skip" } else if sc_ok { "ok" } else { "error" },
        "level": if sc_ok { "L2" } else { "L1" },
        "installed_version": if !logged_in { "登录后自动解包" } else if sc_ok { env!("CARGO_PKG_VERSION") } else { "尚未解包" },
        "required_version": env!("CARGO_PKG_VERSION"),
        "path": runtime::scripts_dir(),
        "bytes": 0,
        "detail": if !logged_in { "请先登录 QQ 账号，登录后会自动校验并放置脚本" } else if sc_ok { "全部核心脚本与悬浮窗页面校验一致" } else { "脚本未解包或已过期，点击「修复」立即重新放置" },
        "error_code": if sc_ok { "" } else { "E5001" },
        "action": "install_scripts",
        "checked_ms": checked_ms,
    }));

    // 8. B类：本机证书（仅客户端模式必装，网页版标记为灰色无需安装）
    let trusted = cert::installed();
    let cert_status = if s.web { "skip" } else if trusted { "ok" } else { "error" };
    items.push(json!({
        "id": "cert",
        "tier": "B",
        "category": "service",
        "name": "本机 HTTPS 证书",
        "purpose": "客户端模式接管雀魂连接所需；网页版仅在专用浏览器窗口信任，无需安装系统证书",
        "required": !s.web,
        "status": cert_status,
        "level": "L2",
        "installed_version": if s.web { "网页版无需安装" } else if trusted { "已信任（仅本机有效）" } else { "未安装" },
        "required_version": if s.web { "无需" } else { "已安装至当前用户根证书" },
        "path": runtime::relay_data(),
        "bytes": 0,
        "detail": if s.web {
            "当前为网页版模式，无需安装系统证书"
        } else if trusted {
            "证书文件完整且已被 Windows 信任"
        } else {
            "客户端模式尚未安装本机证书，点击「安装证书」先查看说明再授权"
        },
        "error_code": if cert_status == "error" { "E4001" } else { "" },
        "action": if s.web { "check" } else if trusted { "uncert" } else { "install_cert" },
        "checked_ms": checked_ms,
    }));

    // 9. B类：端口与后台服务身份（P1-07）
    let relay_port = s.port;
    let relay_live = chain::relay_running();
    let relay_conflict = !relay_live && !os::port_free(relay_port);
    let hud_conflict = hud_health.is_none() && !os::port_free(hud_p);
    let port_status = if relay_conflict || hud_conflict { "warn" } else { "ok" };
    items.push(json!({
        "id": "ports",
        "tier": "B",
        "category": "service",
        "name": "本地服务端口与身份核验",
        "purpose": "核对皮肤中继端口与悬浮窗后端产品身份（service = riichi-consumer-app），冲突时自动换端口、不误关其他软件",
        "required": false,
        "status": port_status,
        "level": "L4",
        "installed_version": format!("中继 :{relay_port} · 悬浮窗 :{hud_p}"),
        "required_version": "空闲或为麻将科技自有进程",
        "path": "127.0.0.1",
        "bytes": 0,
        "detail": if relay_conflict {
            os::listener(relay_port).map(|(pid, name)|
                format!("中继端口 {relay_port} 正被 {name} (PID {pid}) 占用，点击「自动换端口」即可避开"))
                .unwrap_or_else(|| format!("中继端口 {relay_port} 无法绑定，可能被占用或系统保留，请点击「自动换端口」"))
        } else if hud_conflict {
            os::listener(hud_p).map(|(pid, name)|
                format!("悬浮窗端口 {hud_p} 正被 {name} (PID {pid}) 占用，启动时会自动切换空闲端口"))
                .unwrap_or_else(|| format!("悬浮窗端口 {hud_p} 无法绑定，可能被占用或系统保留，启动时自动换端口"))
        } else {
            format!(
                "中继端口 {relay_port} {} · 悬浮窗端口 {hud_p} {}",
                if relay_live { "运行中（本程序）" } else { "空闲可用" },
                if hud_live { "在线（身份与页面已核验）" } else if hud_health.is_some() { "页面异常" } else { "空闲可用" }
            )
        },
        "error_code": if relay_conflict || hud_conflict { "E4010" } else { "" },
        "action": if relay_conflict { "fix_port" } else { "check" },
        "checked_ms": checked_ms,
    }));

    // 10. B类：雀魂游戏入口（P1-05）
    let game_ok = if s.web {
        game::browser().is_some()
    } else {
        (!s.game.is_empty() && game::check(&s.game).is_ok()) || game::find().is_some()
    };
    items.push(json!({
        "id": "game",
        "tier": "B",
        "category": "service",
        "name": if s.web { "雀魂网页版浏览器" } else { "雀魂客户端" },
        "purpose": "确认游戏启动方式（客户端或免证书网页版）",
        "required": s.launch_game,
        "status": if !s.launch_game { "skip" } else if game_ok { "ok" } else { "error" },
        "level": "L2",
        "installed_version": if s.web {
            game::browser().unwrap_or_else(|| "未找到 Edge / Chrome".into())
        } else if !s.game.is_empty() {
            "已配置客户端路径".into()
        } else if game::find().is_some() {
            "已自动发现 Steam 客户端".into()
        } else {
            "未找到客户端".into()
        },
        "required_version": if s.web { "Edge 或 Chrome" } else { "Jantama_MahjongSoul.exe" },
        "path": if s.web { s.site.clone() } else { s.game.clone() },
        "bytes": 0,
        "detail": if !s.launch_game {
            "已关闭自动启动游戏"
        } else if game_ok {
            if s.web { "已找到可用浏览器，启动时将以独立窗口打开网页版" } else { "客户端位置有效且签名正常" }
        } else if s.web {
            "未检测到 Microsoft Edge 或 Chrome，请先安装浏览器"
        } else {
            "未找到雀魂客户端。点击「自动查找」或前往「游戏与地址」选择文件，也可以改用免证书网页版"
        },
        "error_code": if !s.launch_game || game_ok { "" } else { "E5010" },
        "action": if game_ok { "check" } else { "fix_game" },
        "checked_ms": checked_ms,
    }));

    // 11. B类：AI 牌谱模型 & GPU/CPU 推理后端
    let models = feed::models();
    let total_models = model_count(&models);
    let models_dir = feed::models_dir();
    let model_count = models.as_array().into_iter().flatten()
        .filter(|m| review_model(m, &models_dir, deep)).count();
    items.push(json!({
        "id": "models",
        "tier": "B",
        "category": "ai",
        "name": "本地 AI 复盘模型（ONNX）",
        "purpose": "用于牌谱复盘页 AI 恶手分析（可按需在「免费模型」页下载）",
        "required": false,
        "status": if model_count > 0 && rev_final_ok { "ok" } else { "warn" },
        "level": "L1",
        "installed_version": format!("四人复盘候选 {model_count} 个，模型目录共 {total_models} 项"),
        "required_version": "按需下载（可选）",
        "path": crate::feed::models_dir(),
        "bytes": 0,
        "detail": if model_count == 0 {
            "没有通过检查的四人复盘 ONNX 模型。需要 AI 分析时请到「免费模型」下载或重新安装"
        } else if !rev_final_ok {
            "已找到四人复盘模型，请先修复复盘推理环境"
        } else if deep {
            "已核对四人复盘模型的文件大小和 SHA256，推理结果需在复盘时验证"
        } else {
            "已找到符合要求的四人复盘模型。深度检测可进一步核对文件 SHA256"
        },
        "error_code": "",
        "action": "open_models",
        "checked_ms": checked_ms,
    }));

    let providers: Vec<String> = probe["onnx_providers"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|x| x.as_str().map(str::to_string))
        .collect();
    items.push(json!({
        "id": "gpu",
        "tier": "B",
        "category": "ai",
        "name": "计算后端（GPU / CPU）",
        "purpose": "识别本机 NVIDIA 显卡与 ONNX Runtime 推理后端；无独立显卡自动使用已验证 CPU 后端",
        "required": false,
        "status": if cpu_provider && rev_imports { "ok" } else { "warn" },
        "level": "L3",
        "installed_version": if cpu_provider { "CPUExecutionProvider" } else { "未检测到 CPU 后端" },
        "required_version": "默认复盘需要 CPUExecutionProvider，CUDA 可选",
        "path": if providers.is_empty() { "待安装 ONNX Runtime".into() } else { providers.join(" / ") },
        "bytes": 0,
        "detail": if !rev_imports {
            "请先修复复盘运行环境，然后重新检测 CPU 后端"
        } else if providers.iter().any(|p| p == "CUDAExecutionProvider") {
            "已枚举 CPU 和 CUDA 后端；实际加速取决于模型与推理配置"
        } else {
            "已检测到 CPU 后端，无需独立显卡。显卡驱动不代表已启用 CUDA"
        },
        "error_code": if cpu_provider { "" } else { "CPU_PROVIDER_MISSING" },
        "action": "check",
        "checked_ms": checked_ms,
    }));

    // 12. 网络与三线路状态
    let active_route = routes::active_group();
    items.push(json!({
        "id": "network",
        "tier": "B",
        "category": "service",
        "name": "国内/海外三线路连接",
        "purpose": "自动择优连接国内直连（EdgeOne / 香港）、独立 CDN 备用方案二与海外主线",
        "required": false,
        "status": "skip",
        "level": "L1",
        "installed_version": if active_route.is_empty() {
            routes::group_label(&s.route)
        } else {
            routes::group_label(active_route)
        },
        "required_version": "自动 / 国内一 / 备用二 / 海外",
        "path": if settings::prefer_cn() { "国内镜像优先（华为云 / 清华 / 阿里云）" } else { "海外官方源优先" },
        "bytes": 0,
        "detail": if active_route.is_empty() { "当前仅显示线路设置，尚未测试网络连通性" }
            else { "显示上次成功使用的线路，本次未联网测试登录或下载服务" },
        "error_code": "",
        "action": "check",
        "checked_ms": checked_ms,
    }));

    let (req_ok, req_total) = required_count(&items);
    let err_count = items.iter().filter(|i| i["status"].as_str() == Some("error")).count();
    let warn_count = items.iter().filter(|i| i["status"].as_str() == Some("warn")).count();
    let ready_to_launch = req_total > 0 && req_ok == req_total && !runtime::busy()
        && rt_state["python_diagnosis"].is_null();
    let hud_state = tray::hud_state_with_app(app);

    let result = json!({
        "scan_id": scan_id,
        "checked_ms": checked_ms,
        "elapsed_ms": t0.elapsed().as_millis() as u64,
        "deep": deep,
        "app_version": env!("CARGO_PKG_VERSION"),
        "summary": {
            "required_ok": req_ok,
            "required_total": req_total,
            "error_count": err_count,
            "warn_count": warn_count,
            "ready_to_launch": ready_to_launch,
            "root_causes": root_causes,
            "mode_label": mode_label(&hud_state),
            "download_bytes": missing,
            "install_bytes": need,
            "external_python": external,
            "python_diagnosis": rt_state["python_diagnosis"],
            "runtime_states": rt_parts.iter().map(|p| &p["state"]).collect::<Vec<_>>(),
            "hud_port": tray::hud_port(),
            "relay_port": s.port,
        },
        "notice": build_version_notice(&lock, &sys),
        "lock": lock,
        "system": sys,
        "items": items,
        "snapshots": list_snapshots(),
        "hud_state": hud_state,
    });

    if let Ok(mut g) = LAST_SCAN.lock() {
        if g.as_ref().and_then(|v| v["scan_id"].as_u64()).unwrap_or(0) < scan_id {
            *g = Some(result.clone());
        }
    }
    if let Some(a) = app {
        let _ = a.emit("env-center", result.clone());
    }
    result
}

/// 单项安装/修复、一键下载缺失环境、一键维修异常环境、桌面设置备份。
pub fn action(app: &AppHandle, op: &str, target: Option<&str>) -> Res<Value> {
    let run_install = |grp: Option<&str>, reinstall: bool| -> Res<()> {
        let done = std::sync::atomic::AtomicBool::new(false);
        let r = std::thread::scope(|scope| {
            scope.spawn(|| {
                while !done.load(Ordering::Relaxed) {
                    let _ = app.emit("runtime", runtime::state());
                    std::thread::sleep(Duration::from_millis(250));
                }
            });
            let mut r = runtime::install_target(grp, reinstall);
            if grp.is_none() && !reinstall && r.as_ref().is_err_and(|e|e.starts_with("独立环境自检失败") && !e.contains("恢复")) {
                runtime::log("env.log","导入自检失败，备份后仅重建一次");
                r=runtime::install_target(None,true);
            }
            done.store(true, Ordering::Relaxed);
            r
        });
        let _ = app.emit("runtime", runtime::state());
        r
    };

    match op {
        "scan" => return Ok(scan(Some(app), false)),
        "deep_scan" => return Ok(scan(Some(app), true)),
        "cancel_setup" => {
            runtime::cancel();
            return Ok(Value::Null);
        }
        "first_setup" => {
            if login::active() || runtime::busy() {
                return Err("当前正在使用运行环境，请稍后再试。".into());
            }
            runtime::rescan_python();
            if !runtime::external_python() {
                runtime::verify();
            }
            run_install(None, false)?;
            return Ok(scan(Some(app), true));
        }
        "install_missing" | "repair_all" => {
            chain::stop();
            tray::close_hud(app);
            tray::stop_owned_hud_backend();
            // 只停止本程序持有的子进程。绝不按路径清理系统 Python。
            runtime::rescan_python();
            if !runtime::external_python() {
                let _ = runtime::verify();
            }
            // 第 3 步：补齐所有缺失/损坏的锁定组件与脚本
            run_install(None, false)?;
            // 第 4 步：真实加载冒烟自检；若仍异常则升级为洁净重建
            if !runtime::components_ready() {
                runtime::log("env.log", "repair_all | 检测到部分依赖导入仍异常，自动升级为完整重建");
                run_install(None, true)?;
            }
            // 第 5 步：自动处理端口冲突与查找游戏客户端
            chain::port()?;
            if !settings::get().web && settings::get().game.is_empty() {
                if let Some(p) = game::find() {
                    settings::patch(json!({ "game": p }))?;
                }
            }
            let mut s = scan(Some(app), true);
            if s["summary"]["ready_to_launch"].as_bool().unwrap_or(false) {
                save_snapshot(&s, "维修完成后的桌面设置")?;
                s["snapshots"] = list_snapshots();
            }
            let _ = app.emit("status", chain::status());
            return Ok(s);
        }
        "install_one" | "reinstall_one" => {
            let reinstall = op == "reinstall_one";
            match target.unwrap_or("") {
                "python" => {
                    if reinstall {
                        chain::stop();
                        tray::close_hud(app);
                        tray::stop_owned_hud_backend();
                    }
                    run_install(Some("python"), reinstall)?;
                }
                "relay" => {
                    if reinstall {
                        chain::stop();
                    }
                    run_install(Some("relay"), reinstall)?;
                }
                "review" => run_install(Some("review"), reinstall)?,
                "hud" => {
                    if reinstall {
                        tray::close_hud(app);
                        tray::stop_owned_hud_backend();
                    }
                    run_install(Some("hud"), reinstall)?;
                }
                "scripts" => run_install(Some("scripts"), true)?,
                "cert" => {
                    cert::install()?;
                }
                "uncert" => {
                    chain::stop();
                    cert::remove()?;
                }
                "ports" => {
                    chain::port()?;
                }
                "game" => {
                    if let Some(p) = game::find() {
                        settings::patch(json!({ "game": p, "web": false }))?;
                    } else {
                        return Err("未自动找到雀魂客户端，请前往「游戏与地址」手动选择或切换网页版".into());
                    }
                }
                "system" => {
                    let _ = repair::run(app)?;
                }
                other => return Err(format!("不支持对该项执行安装或修复：{other}")),
            }
            let s = scan(Some(app), false);
            let _ = app.emit("status", chain::status());
            return Ok(s);
        }
        "save_snapshot" => {
            let s = scan(Some(app), false);
            save_snapshot(&s, target.unwrap_or("手动保存桌面设置"))?;
            return Ok(scan(Some(app), false));
        }
        "restore_snapshot" => {
            let snaps = list_snapshots();
            let chosen = snaps
                .as_array()
                .and_then(|a| {
                    if let Some(id) = target {
                        a.iter().find(|x| x["id"].as_str() == Some(id))
                    } else {
                        a.first()
                    }
                })
                .ok_or("未找到要恢复的桌面设置备份")?;
            let st = chosen["settings"].as_object().filter(|s| !s.is_empty())
                .ok_or("备份缺少有效的桌面设置")?;
            settings::patch(chosen["settings"].clone())?;
            let saved: Value = serde_json::from_slice(&fs::read(os::home().join("settings.json"))
                .map_err(|e| format!("无法读取恢复后的设置：{e}"))?)
                .map_err(|e| format!("恢复后的设置无法解析：{e}"))?;
            if st.iter().any(|(k, v)| saved.get(k) != Some(v)) {
                return Err("恢复后的设置与备份不一致，请检查设置".into());
            }
            let s = scan(Some(app), false);
            let _ = app.emit("status", chain::status());
            return Ok(s);
        }
        "report" => {
            let path = repair::report(env!("CARGO_PKG_VERSION"))?;
            return Ok(json!({ "ok": true, "path": path }));
        }
        _ => Err(format!("不支持的环境管理操作：{op}")),
    }
}

fn verify_live(post: &Value, status: &Value, busy: bool) -> Res<()> {
    if busy || post["summary"]["ready_to_launch"] != true {
        return Err("启动未结束或必装项发生变化，请重新检测".into());
    }
    let hud = &post["hud_state"];
    if hud["running"] != true || hud["backend_running"] != true || hud["relay_port_matches"] != true {
        return Err("悬浮窗窗口、后端身份或中继端口验证失败".into());
    }
    let relay = status["services"].as_array().and_then(|rows| rows.iter().find(|r| r["id"] == "relay"));
    if !relay.is_some_and(|r| r["status"] == "running" && r["ready"] == true
        && r["port"].is_number() && r["port"] == post["summary"]["relay_port"] && r["latency_ms"].is_number())
    {
        return Err("皮肤中继尚未就绪或端口没有响应".into());
    }
    Ok(())
}

/// 先等待本次启动任务完成，再检查窗口可见性和两项服务的实时状态。
pub fn launch_and_verify(app: &AppHandle) -> Res<Value> {
    if !login::active() {
        return Err("请先登录，再启动并验证".into());
    }
    if chain::busy() || runtime::busy() {
        return Err("正在处理其他启动或安装任务，请稍后再试".into());
    }
    let pre = scan(Some(app), true);
    if pre["summary"]["ready_to_launch"] != true {
        let bad_names: Vec<_> = pre["items"].as_array().into_iter().flatten()
            .filter(|i| i["required"] == true && i["status"] != "ok")
            .filter_map(|i| i["name"].as_str())
            .collect();
        return Ok(json!({
            "ok": false, "stage": "preflight", "scan": pre,
            "message": format!("尚未通过的必装项为 {}。请先检查详情并补齐所需组件。", bad_names.join("、")),
        }));
    }

    let chain_started = !chain::relay_running();
    if chain_started {
        // Allow for relay startup, game launch, HUD cold start and UI setup.
        let result = chain::run_tracked(app.clone(), "up", None)
            .and_then(|id| chain::wait_for_run(id, Duration::from_secs(300)));
        if let Err(e) = result {
            let _ = app.emit("status", chain::status());
            return Ok(json!({
                "ok": false, "stage": "chain", "message": format!("启动失败：{e}"),
                "scan": scan(Some(app), false),
            }));
        }
    }
    // 启动链可能按用户偏好跳过窗口。显式验收时仍要打开并验证可见性。
    let hud = tray::open_hud(app, false).and_then(|v| {
        if v["visible_windows"].as_u64().unwrap_or_default() == 0 {
            return Err("悬浮窗未显示".into());
        }
        Ok(v)
    });
    let mut post = scan(Some(app), false);
    let status = chain::status();
    let _ = app.emit("status", &status);
    let _ = app.emit("hud-state", &post["hud_state"]);
    let hud = match hud {
        Ok(v) => v,
        Err(e) => return Ok(json!({
            "ok": false, "stage": "hud", "message": format!("悬浮窗启动失败：{e}"), "scan": post,
        })),
    };
    if let Err(e) = verify_live(&post, &status, chain::busy()) {
        return Ok(json!({ "ok": false, "stage": "verify", "message": e, "scan": post }));
    }
    let mut message = "启动验证已通过，皮肤中继和悬浮窗均已就绪".to_string();
    if let Err(e) = save_snapshot(&post, "启动验证通过后的桌面设置") {
        message.push_str(&format!("。桌面设置备份失败：{e}"));
    }
    post["snapshots"] = list_snapshots();
    Ok(json!({
        "ok": true, "stage": "ready", "chain_started": chain_started,
        "hud": hud, "message": message, "scan": post,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn required_but_skipped_is_not_ready() {
        let rows = [
            json!({"required": true, "status":"ok"}),
            json!({"required": true, "status":"skip"}),
            json!({"required": false, "status":"skip"}),
        ];
        assert_eq!(required_count(&rows), (1, 2));
    }

    #[test]
    fn review_model_requires_metadata_and_digest() {
        use sha2::{Digest, Sha256};
        let root = std::env::temp_dir().join(format!("mt-review-{}-{}", std::process::id(), os::now_ms()));
        let path = root.join("sample").join("sample.onnx");
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, b"abc").unwrap();
        let mut card = json!({"id":"sample", "path":path, "bytes":3, "players":4, "use":"review",
            "sha256":crate::net::hex(Sha256::digest(b"abc"))});
        assert!(review_model(&card, &root, true));
        for (key, val) in [("id",json!("other")), ("use",json!("hud")), ("players",json!(3)),
                           ("bytes",json!(0)), ("sha256",json!("invalid"))] {
            let saved = card[key].take();
            card[key] = val;
            assert!(!review_model(&card, &root, false));
            card[key] = saved;
        }
        fs::write(&path, b"xyz").unwrap();
        assert!(!review_model(&card, &root, true));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn checks_both_services_after_startup() {
        let mut post = json!({
            "summary": {"ready_to_launch": true, "relay_port": 6550},
            "hud_state": {"running": true, "backend_running": true, "relay_port_matches": true},
        });
        let mut status = json!({"services": [
            {"id":"relay", "status":"running", "port":6550, "latency_ms":0, "ready":true}
        ]});
        assert!(verify_live(&post, &status, false).is_ok());
        assert!(verify_live(&post, &status, true).is_err());
        for key in ["ready", "port", "latency_ms"] {
            let old = status["services"][0][key].take();
            assert!(verify_live(&post, &status, false).is_err());
            status["services"][0][key] = old;
        }
        for key in ["running", "backend_running", "relay_port_matches"] {
            post["hud_state"][key] = json!(false);
            assert!(verify_live(&post, &status, false).is_err());
            post["hud_state"][key] = json!(true);
        }
        post["summary"]["ready_to_launch"] = json!(false);
        assert!(verify_live(&post, &status, false).is_err());
    }

    #[test]
    fn reports_mode_and_model_list_accurately() {
        assert_eq!(model_count(&json!([{"name":"a"},{"name":"b"}])), 2);
        assert_eq!(model_count(&json!([])), 0);
        assert_eq!(mode_label(&json!({"execution_mode":"real"})), "实际执行模式（可自动操作）");
        assert_eq!(mode_label(&json!({"execution_mode":"real","estop":true})), "已紧急停止");
        assert_eq!(mode_label(&Value::Null), "操作模式未确认");
    }
}
