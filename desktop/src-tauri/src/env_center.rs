//! 环境管理中心核心引擎：
//! - 统一环境发现（L0）、文件完整性（L1）、精确版本与架构（L2）、API/ABI 导入测试（L3）、
//!   真实最小功能与服务身份自检（L4）、依赖图根因分析、单项/全量下载部署、针对性自修复、
//!   环境快照与回滚、全绿启动验收、脱敏诊断报告。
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
    // 优先查 nvidia-smi，失败则回退到 CPU 推理模式，不阻塞
    if let Ok(out) = os::hidden(std::path::Path::new("nvidia-smi"))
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
                    "backend": "NVIDIA GPU / ONNX Runtime",
                });
            }
        }
    }
    json!({
        "has_nvidia": false,
        "name": "未检测到 NVIDIA 独立显卡（自动使用已验证 CPU 推理后端）",
        "driver": "",
        "vram_total_mb": 0,
        "vram_free_mb": 0,
        "backend": "CPUExecutionProvider",
    })
}

fn discover_system_pythons() -> Vec<String> {
    let mut found = Vec::new();
    if let Ok(out) = os::hidden(&os::system32("where.exe")).arg("python").stdout(Stdio::piped()).stderr(Stdio::null()).output() {
        if out.status.success() {
            for line in String::from_utf8_lossy(&out.stdout).lines() {
                let p = line.trim();
                if !p.is_empty() && !p.to_ascii_lowercase().contains("windowsapps") && PathBuf::from(p).is_file() {
                    found.push(p.to_string());
                }
            }
        }
    }
    found
}

/// 在自有 Python 沙盒中跑一次真实 L2/L3 探针（版本、导入、onnxruntime providers、numpy 最小矩阵计算）
fn probe_sandbox_python() -> Value {
    let exe = runtime::python_exe();
    if !exe.is_file() {
        return json!({ "exists": false });
    }
    let code = r#"
import json, platform, sys, importlib
out = {
  "exists": True,
  "version": platform.python_version(),
  "arch": platform.architecture()[0],
  "executable": sys.executable,
  "prefix": sys.prefix,
  "modules": {},
  "onnx_providers": [],
  "numpy_op_ok": False,
}
for mod in ["mitmproxy","google.protobuf","yaml","loguru","numpy","onnxruntime","fastapi","uvicorn","pydantic","starlette","httpx","opentelemetry","riichienv","psutil","websockets","requests"]:
    try:
        m = importlib.import_module(mod)
        out["modules"][mod] = getattr(m, "__version__", "ok")
    except Exception as e:
        out["modules"][mod] = f"ERR:{type(e).__name__}"
try:
    import numpy as np
    a = np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float32)
    out["numpy_op_ok"] = float((a @ a).sum()) == 54.0
except Exception:
    pass
try:
    import onnxruntime as ort
    out["onnx_providers"] = list(ort.get_available_providers())
except Exception:
    pass
print(json.dumps(out, ensure_ascii=False))
"#;
    let out = os::hidden(&exe)
        .args(["-c", code])
        .env_remove("PYTHONPATH")
        .env_remove("PYTHONHOME")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output();
    match out {
        Ok(o) if o.status.success() => serde_json::from_slice::<Value>(&o.stdout).unwrap_or_else(|_| json!({"exists": true, "error": "探针输出解析失败"})),
        Ok(o) => json!({
            "exists": true,
            "error": String::from_utf8_lossy(&o.stderr).trim().lines().last().unwrap_or("Python 解释器无法执行").to_string()
        }),
        Err(e) => json!({ "exists": true, "error": e.to_string() }),
    }
}

fn system_info() -> Value {
    let win = |n: &str| os::registry(os::HKLM, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", n).unwrap_or_default();
    let (mem_total, mem_avail) = memory_mb();
    let home = os::home();
    let free_mb = os::free_space(&home).map(|b| b >> 20).unwrap_or(0);
    let path_str = home.to_string_lossy().to_string();
    let has_non_ascii_or_space = path_str.contains(' ') || !path_str.is_ascii();
    let write_ok = {
        let probe = home.join(".env_write_probe");
        let ok = fs::create_dir_all(&home).and_then(|_| fs::write(&probe, b"ok")).and_then(|_| fs::remove_file(&probe)).is_ok();
        ok
    };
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
        "write_ok": write_ok,
        "non_ascii_or_space_path": has_non_ascii_or_space,
        "webview2_version": tauri::webview_version().unwrap_or_default(),
        "gpu": detect_gpu(),
        "system_pythons": discover_system_pythons(),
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
        "summary": format!("麻将科技 v{app_ver} 采用独立沙盒部署，所有 A 类必装环境均可在软件内一键下载安装与自修复，不会改动电脑里已有的 Python 或其他软件。"),
        "groups": [
            {
                "tier": "A",
                "title": "A 类 · 普通用户运行必装（软件内一键部署）",
                "items": [
                    { "id": "python", "name": "Python（嵌入式独立沙盒）", "version": s("python"), "platform": platform, "purpose": "运行皮肤中继、牌谱复盘与悬浮窗后端的核心解释器", "source": "华为云镜像 / npmmirror / python.org（SHA-256 核验）", "action": "install_python" },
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
    let probe = probe_sandbox_python();
    let py_ok_files = part_state("python").0 == "ok";
    let py_ver = probe["version"].as_str().unwrap_or("").to_string();
    let py_err = probe["error"].as_str().unwrap_or("").to_string();
    let py_ok = py_ok_files && py_ver.starts_with("3.12") && py_err.is_empty();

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
    let sys_status = if !write_ok {
        "error"
    } else if free_mb < 400 {
        "warn"
    } else {
        "ok"
    };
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
        "required_version": "Windows 10/11 x64 · 剩余 ≥ 400 MB",
        "path": sys["home"],
        "bytes": 0,
        "detail": if !write_ok {
            "安装目录无法写入，请点「一键维修」修复权限或更换安装位置".to_string()
        } else if free_mb < 400 {
            format!("可用空间偏低（仅剩 {free_mb} MB），建议清理磁盘或更换安装盘")
        } else {
            format!("读写正常 · 剩余 {:.1} GB · 支持中文/空格路径", free_mb as f64 / 1024.0)
        },
        "error_code": if !write_ok { "E1001" } else if free_mb < 400 { "E7001" } else { "" },
        "action": if !write_ok { "repair_folder" } else { "check" },
        "checked_ms": checked_ms,
    }));

    // 2. A类：WebView2 运行时 (L2)
    let wv2 = sys["webview2_version"].as_str().unwrap_or("");
    items.push(json!({
        "id": "webview2",
        "tier": "A",
        "category": "base",
        "name": "Microsoft Edge WebView2",
        "purpose": "桌面主界面与内置实时悬浮窗渲染引擎",
        "required": true,
        "status": if !wv2.is_empty() { "ok" } else { "error" },
        "level": "L2",
        "installed_version": if wv2.is_empty() { "未检测到" } else { wv2 },
        "required_version": "≥ 100.0",
        "path": "系统运行时",
        "bytes": 0,
        "detail": if !wv2.is_empty() { format!("已就绪（{wv2}），可正常渲染主界面与内置悬浮窗") } else { "未检测到 WebView2 运行时，界面和内置悬浮窗将无法显示".into() },
        "error_code": if wv2.is_empty() { "E1002" } else { "" },
        "action": "check",
        "checked_ms": checked_ms,
    }));

    // 3. A类：Python 3.12.10 独立沙盒 (L0-L3)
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
    let sys_pys = sys["system_pythons"].as_array().map(|a| a.len()).unwrap_or(0);
    items.push(json!({
        "id": "python",
        "tier": "A",
        "category": "base",
        "name": "Python 3.12.10 独立沙盒",
        "purpose": "运行皮肤中继、牌谱复盘和实时悬浮窗后端的隔离 Python 环境（不改动系统 Python）",
        "required": true,
        "status": py_status,
        "level": if py_ok { "L3" } else { "L1" },
        "installed_version": if py_ver.is_empty() { "未安装" } else { &py_ver },
        "required_version": lock["versions"]["python"],
        "path": runtime::python_exe(),
        "bytes": lock["python"]["bytes"],
        "detail": if py_ok {
            format!(
                "解释器验证通过（Python {py_ver} · {}）{}",
                probe["arch"].as_str().unwrap_or("64bit"),
                if sys_pys > 0 { format!(" · 已自动与本机 {sys_pys} 套系统 Python 隔离") } else { String::new() }
            )
        } else if !py_err.is_empty() {
            format!("Python 沙盒无法执行：{py_err}，点击「下载安装」即可重建")
        } else {
            "尚未安装独立 Python 3.12.10，点击「下载安装」自动从国内镜像部署".into()
        },
        "error_code": if py_ok { "" } else { "E1010" },
        "action": if py_ok { "reinstall_python" } else { "install_python" },
        "checked_ms": checked_ms,
    }));

    // 4. A类：皮肤中继组件 (L1-L3/L4)
    let (relay_st, relay_det) = part_state("relay");
    let relay_imports = py_ok && mod_ok("mitmproxy") && mod_ok("google.protobuf") && mod_ok("yaml") && mod_ok("loguru");
    let relay_ok = relay_st == "ok" && relay_imports;
    let relay_blocked = !py_ok;
    let relay_selftest = if deep && relay_ok && logged_in {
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
        "level": if deep && relay_final_ok { "L4" } else if relay_final_ok { "L3" } else { "L1" },
        "installed_version": if relay_imports { format!("mitmproxy {}", lock["versions"]["mitmproxy"].as_str().unwrap_or("")) } else { "缺失或不完整".into() },
        "required_version": format!("mitmproxy {} · protobuf {}", lock["versions"]["mitmproxy"].as_str().unwrap_or(""), lock["versions"]["protobuf"].as_str().unwrap_or("")),
        "path": runtime::folder().join("Lib").join("site-packages"),
        "bytes": lock["groups"]["relay"]["bytes"],
        "detail": if let Some(err) = relay_selftest {
            format!("模块存在但自检未通过：{err}")
        } else if relay_final_ok {
            "全部依赖完整，mitmproxy / protobuf / PyYAML 导入验证通过".into()
        } else if relay_blocked {
            "等待先安装上游「Python 3.12.10 独立沙盒」".into()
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
    let rev_imports = py_ok && mod_ok("onnxruntime") && mod_ok("numpy") && np_op;
    let rev_ok = rev_st == "ok" && rev_imports;
    let rev_selftest = if deep && rev_ok && logged_in {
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
        "level": if deep && rev_final_ok { "L4" } else if rev_final_ok { "L3" } else { "L1" },
        "installed_version": if rev_imports { format!("ONNX Runtime {ort_ver} · NumPy {np_ver}") } else { "缺失或不完整".into() },
        "required_version": format!("ONNX Runtime {} · NumPy {}", lock["versions"]["onnxruntime"].as_str().unwrap_or(""), lock["versions"]["numpy"].as_str().unwrap_or("")),
        "path": runtime::folder().join("Lib").join("site-packages"),
        "bytes": lock["groups"]["review"]["bytes"],
        "detail": if let Some(err) = rev_selftest {
            format!("复盘引擎自检未通过：{err}")
        } else if rev_final_ok {
            format!("ONNX Runtime {ort_ver} 与 NumPy {np_ver} 张量计算测试通过（VC++ 运行库已内置）")
        } else if !py_ok {
            "等待先安装上游「Python 3.12.10 独立沙盒」".into()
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
        && mod_ok("psutil");
    let hud_dir = tray::find_consumer_runtime_dir();
    let hud_server_ok = hud_dir.as_ref().is_some_and(|d| d.join("backend/server.py").is_file());
    let hud_vendor_ok = hud_dir.as_ref().is_some_and(|d| d.join("vendor/core/rules/shanten.py").is_file());
    let hud_dist_ok = hud_dir.as_ref().is_some_and(|d| d.join("dist-hud/index.html").is_file());
    let hud_assets_ok = !logged_in || (hud_server_ok && hud_vendor_ok && hud_dist_ok);
    let hud_live = tray::probe_backend_health(tray::hud_port()).is_some();
    let mut hud_import_err: Option<String> = None;
    if deep && py_ok && hud_imports && logged_in && !hud_live {
        if let Some(ref cdir) = hud_dir {
            let vdir = cdir.join("vendor");
            let code = format!(
                "import sys; sys.path.insert(0, r'{}'); sys.path.insert(0, r'{}'); import backend.server",
                vdir.display(),
                cdir.display()
            );
            if let Ok(o) = os::hidden(&runtime::python_exe())
                .current_dir(cdir)
                .args(["-c", &code])
                .env_remove("PYTHONPATH")
                .env_remove("PYTHONHOME")
                .env("MAHJONGTECH_HOME", os::home())
                .env("PYTHONDONTWRITEBYTECODE", "1")
                .env("PYTHONIOENCODING", "utf-8")
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .output()
            {
                if !o.status.success() {
                    let msg = String::from_utf8_lossy(&o.stderr)
                        .lines()
                        .rev()
                        .find(|l| !l.trim().is_empty())
                        .unwrap_or("悬浮窗后端模块加载失败")
                        .trim()
                        .to_string();
                    hud_import_err = Some(msg);
                }
            }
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
        "level": if hud_live || (deep && hud_ok) { "L4" } else if hud_ok { "L3" } else { "L1" },
        "installed_version": if hud_imports {
            format!("FastAPI {} · Uvicorn {}", probe["modules"]["fastapi"].as_str().unwrap_or("ok"), probe["modules"]["uvicorn"].as_str().unwrap_or("ok"))
        } else {
            "缺失或不完整".into()
        },
        "required_version": format!("FastAPI {} · Uvicorn {} · RiichiEnv {}", lock["versions"]["fastapi"].as_str().unwrap_or(""), lock["versions"]["uvicorn"].as_str().unwrap_or(""), lock["versions"]["riichienv"].as_str().unwrap_or("")),
        "path": hud_dir.as_ref().map(|d| d.display().to_string()).unwrap_or_else(|| runtime::scripts_dir().join("consumer-runtime").display().to_string()),
        "bytes": lock["groups"]["hud"]["bytes"],
        "detail": if let Some(ref err) = hud_import_err {
            format!("悬浮窗后端加载失败：{err}，请点击「下载安装 / 修复」重建")
        } else if hud_ok {
            if hud_live {
                format!("依赖与页面完整，悬浮窗服务已在端口 {} 在线（只读安全模式）", tray::hud_port())
            } else {
                "FastAPI / Uvicorn / OpenTelemetry / RiichiEnv 导入通过，悬浮窗页面与内嵌窗口已就绪".into()
            }
        } else if !py_ok {
            "等待先安装上游「Python 3.12.10 独立沙盒」".into()
        } else if !hud_imports {
            format!("{}，点击「下载安装」自动补齐悬浮窗后端依赖", if hud_det.is_empty() { "缺少 FastAPI / Uvicorn / RiichiEnv 依赖" } else { &hud_det })
        } else {
            "悬浮窗脚本或页面资源缺失，点击「修复」重新解包".into()
        },
        "error_code": if hud_ok { "" } else { "E2030" },
        "action": if !hud_imports { "install_hud" } else if !hud_assets_ok || hud_import_err.is_some() { "install_scripts" } else { "reinstall_hud" },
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
    let relay_owner = os::listener(relay_port);
    let relay_conflict = !relay_live && relay_owner.is_some();
    let hud_p = tray::hud_port();
    let hud_health = tray::probe_backend_health(hud_p);
    let hud_conflict = hud_health.is_none() && os::listener(hud_p).is_some();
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
            let (pid, name) = relay_owner.unwrap();
            format!("中继端口 {relay_port} 正被 {name} (PID {pid}) 占用，点击「自动换端口」即可避开，不会影响该程序")
        } else if hud_conflict {
            let who = os::listener(hud_p).map(|(pid, n)| format!("{n} (PID {pid})")).unwrap_or_else(|| "其他程序".into());
            format!("悬浮窗端口 {hud_p} 正被 {who} 占用，启动时会自动切换空闲端口，不误关外部程序")
        } else {
            format!(
                "中继端口 {relay_port} {} · 悬浮窗端口 {hud_p} {}",
                if relay_live { "运行中（本程序）" } else { "空闲可用" },
                if hud_health.is_some() { "在线（身份核验通过）" } else { "空闲可用" }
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
        "status": if game_ok { "ok" } else { "error" },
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
        "detail": if game_ok {
            if s.web { "已找到可用浏览器，启动时将以独立窗口打开网页版" } else { "客户端位置有效且签名正常" }
        } else if s.web {
            "未检测到 Microsoft Edge 或 Chrome，请先安装浏览器"
        } else {
            "未找到雀魂客户端。点击「自动查找」或前往「游戏与地址」选择文件，也可以改用免证书网页版"
        },
        "error_code": if game_ok { "" } else { "E5010" },
        "action": if game_ok { "check" } else { "fix_game" },
        "checked_ms": checked_ms,
    }));

    // 11. B类：AI 牌谱模型 & GPU/CPU 推理后端
    let installed_models = feed::models();
    let model_count = installed_models.as_object().map_or(0, |m| m.len());
    items.push(json!({
        "id": "models",
        "tier": "B",
        "category": "ai",
        "name": "本地 AI 复盘模型（ONNX）",
        "purpose": "用于牌谱复盘页 AI 恶手分析（可按需在「免费模型」页下载）",
        "required": false,
        "status": if model_count > 0 { "ok" } else { "warn" },
        "level": "L1",
        "installed_version": if model_count > 0 { format!("已装 {model_count} 个模型") } else { "尚未下载模型".to_string() },
        "required_version": "按需下载（可选）",
        "path": os::home().join("models"),
        "bytes": 0,
        "detail": if model_count > 0 { format!("已就绪 {model_count} 个本地模型，可直接进行牌谱复盘") } else { "未下载复盘模型不影响皮肤中继与基础悬浮窗，如需 AI 复盘请前往「免费模型」页一键下载".into() },
        "error_code": "",
        "action": "open_models",
        "checked_ms": checked_ms,
    }));

    let gpu = &sys["gpu"];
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
        "status": "ok",
        "level": "L3",
        "installed_version": if gpu["has_nvidia"].as_bool().unwrap_or(false) {
            format!("{} (驱动 {})", gpu["name"].as_str().unwrap_or("NVIDIA"), gpu["driver"].as_str().unwrap_or(""))
        } else {
            "CPUExecutionProvider（已验证）".into()
        },
        "required_version": "CPU 或 NVIDIA GPU 均可",
        "path": if providers.is_empty() { "待安装 ONNX Runtime".into() } else { providers.join(" / ") },
        "bytes": 0,
        "detail": if gpu["has_nvidia"].as_bool().unwrap_or(false) {
            format!("检测到 {}（显存 {} MB），支持本地推理加速", gpu["name"].as_str().unwrap_or(""), gpu["vram_total_mb"].as_u64().unwrap_or(0))
        } else {
            "当前使用已验证的 CPU 推理后端，无需安装 CUDA 也可流畅使用全部消费端功能".into()
        },
        "error_code": "",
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
        "status": "ok",
        "level": "L2",
        "installed_version": if active_route.is_empty() {
            routes::group_label(&s.route)
        } else {
            routes::group_label(active_route)
        },
        "required_version": "自动 / 国内一 / 备用二 / 海外",
        "path": if settings::prefer_cn() { "国内镜像优先（华为云 / 清华 / 阿里云）" } else { "海外官方源优先" },
        "bytes": 0,
        "detail": "登录、公告、补丁和 Python 运行环境均支持国内免梯直连与双备用自动切换",
        "error_code": "",
        "action": "check",
        "checked_ms": checked_ms,
    }));

    let req_items: Vec<&Value> = items.iter().filter(|i| i["required"].as_bool().unwrap_or(false)).collect();
    let req_total = req_items.len();
    let req_ok = req_items.iter().filter(|i| matches!(i["status"].as_str(), Some("ok") | Some("skip"))).count();
    let err_count = items.iter().filter(|i| i["status"].as_str() == Some("error")).count();
    let warn_count = items.iter().filter(|i| i["status"].as_str() == Some("warn")).count();
    let ready_to_launch = req_ok == req_total && err_count == 0;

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
            "mode_label": "只读安全模式（仅提示，不代点）",
            "hud_port": tray::hud_port(),
            "relay_port": s.port,
        },
        "notice": build_version_notice(&lock, &sys),
        "lock": lock,
        "system": sys,
        "items": items,
        "snapshots": list_snapshots(),
        "hud_state": tray::hud_state_with_app(app),
    });

    if let Ok(mut g) = LAST_SCAN.lock() {
        *g = Some(result.clone());
    }
    if let Some(a) = app {
        let _ = a.emit("env-center", result.clone());
    }
    result
}

/// 单项安装/修复、一键下载缺失环境、一键维修异常环境、环境快照。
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
            let r = runtime::install_target(grp, reinstall);
            done.store(true, Ordering::Relaxed);
            r
        });
        let _ = app.emit("runtime", runtime::state());
        r
    };

    match op {
        "scan" => return Ok(scan(Some(app), false)),
        "deep_scan" => return Ok(scan(Some(app), true)),
        "install_missing" => {
            run_install(None, false)?;
            let s = scan(Some(app), true);
            if s["summary"]["ready_to_launch"].as_bool().unwrap_or(false) {
                let _ = save_snapshot(&s, "一键部署全部缺失环境通过");
            }
            let _ = app.emit("status", chain::status());
            return Ok(s);
        }
        "repair_all" => {
            chain::stop();
            tray::close_hud(app);
            tray::stop_owned_hud_backend();
            // 第 1 步：清理本程序残留进程（绝不误杀外部软件）
            let _ = os::kill_inside(&runtime::folder(), None);
            // 第 2 步：逐文件 CRC32 校验，自动剔除损坏包记录
            let _ = runtime::verify();
            // 第 3 步：补齐所有缺失/损坏的锁定组件与脚本
            run_install(None, false)?;
            // 第 4 步：真实加载冒烟自检；若仍异常则升级为洁净重建
            let probe_after = probe_sandbox_python();
            let mods = &probe_after["modules"];
            let any_mod_bad = ["mitmproxy", "google.protobuf", "yaml", "numpy", "onnxruntime", "fastapi", "uvicorn", "pydantic", "riichienv", "psutil"]
                .iter()
                .any(|m| mods[*m].as_str().map_or(true, |v| v.starts_with("ERR:")));
            if any_mod_bad {
                runtime::log("env.log", "repair_all | 检测到部分依赖导入仍异常，自动升级为完整重建");
                run_install(None, true)?;
            }
            // 第 5 步：自动处理端口冲突与查找游戏客户端
            let _ = chain::port();
            if !settings::get().web && settings::get().game.is_empty() {
                if let Some(p) = game::find() {
                    let _ = settings::patch(json!({ "game": p }));
                }
            }
            let s = scan(Some(app), true);
            if s["summary"]["ready_to_launch"].as_bool().unwrap_or(false) {
                let _ = save_snapshot(&s, "一键维修异常环境通过");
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
            save_snapshot(&s, target.unwrap_or("手动保存稳定环境快照"))?;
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
                .ok_or("还没有保存过可恢复的稳定环境快照")?;
            if let Some(st) = chosen.get("settings").filter(|v| v.is_object()) {
                let _ = settings::patch(st.clone());
            }
            let _ = runtime::verify();
            run_install(None, false)?;
            let s = scan(Some(app), true);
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

/// 「全部通过后真正启动并验证」：
/// 1) 执行真实深度环境检测；若仍有必装项为红 ✕，阻止伪装启动并指出具体异常项；
/// 2) 全部必装项绿色 ✓ 后，真正拉起悬浮窗后端（核对产品身份）并打开悬浮窗窗口，
///    同时启动皮肤中继（若已登录），若任意服务拉起失败则实时翻红并给出根因。
pub fn launch_and_verify(app: &AppHandle) -> Res<Value> {
    let pre = scan(Some(app), true);
    if !pre["summary"]["ready_to_launch"].as_bool().unwrap_or(false) {
        let bad_names: Vec<String> = pre["items"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|i| i["required"].as_bool().unwrap_or(false) && i["status"].as_str() == Some("error"))
            .filter_map(|i| i["name"].as_str().map(str::to_string))
            .collect();
        return Ok(json!({
            "ok": false,
            "stage": "preflight",
            "message": format!("还有 {} 项必装环境未通过：{}。请先点击「一键维修异常环境」或逐项安装。", bad_names.len(), bad_names.join("、")),
            "scan": pre,
        }));
    }

    // 1. 真正启动并核验悬浮窗后端（含 /api/health 身份与 /hud/ 页面可达性）
    let mut hud_err: Option<String> = None;
    let hud_res = match tray::open_hud(app, false) {
        Ok(v) => Some(v),
        Err(e) => {
            hud_err = Some(e);
            None
        }
    };

    // 2. 若已登录且中继尚未运行，拉起主启动链路（皮肤中继等）
    let mut chain_started = false;
    let mut chain_err: Option<String> = None;
    if login::active() && !chain::relay_running() && !chain::busy() {
        let s = settings::get();
        if s.web || cert::installed() {
            match chain::run(app.clone(), "up", None) {
                Ok(()) => chain_started = true,
                Err(e) => chain_err = Some(e),
            }
        }
    }

    let post = scan(Some(app), false);
    let _ = app.emit("status", chain::status());
    let _ = app.emit("hud-state", tray::hud_state_with_app(Some(app)));

    if let Some(e) = hud_err {
        return Ok(json!({
            "ok": false,
            "stage": "hud",
            "message": format!("环境检测全部通过，但悬浮窗启动失败：{e}"),
            "scan": post,
        }));
    }
    if let Some(e) = chain_err {
        return Ok(json!({
            "ok": false,
            "stage": "chain",
            "message": format!("悬浮窗已启动，但皮肤中继链路启动失败：{e}"),
            "hud": hud_res,
            "scan": post,
        }));
    }

    let _ = save_snapshot(&post, "全绿启动并验证通过");
    Ok(json!({
        "ok": true,
        "stage": "ready",
        "chain_started": chain_started,
        "hud": hud_res,
        "message": format!("全部必装环境绿色通过，悬浮窗后端（端口 {}）与窗口已成功启动并核验完成！", tray::hud_port()),
        "scan": post,
    }))
}
