//! 管理后端的窗口。页面在登录服务上，部署后这里自动就是新的；这个程序只管三件事：
//! 用本机的管理密钥登录、画没有系统标题栏的窗口、读 release 文件夹里打好的消费端和开发端。
#![windows_subsystem = "windows"]
use base64::Engine;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    fs,
    io::{BufRead, BufReader},
    os::windows::process::CommandExt,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::Mutex,
    time::{SystemTime, UNIX_EPOCH},
};
use tauri::{webview::NewWindowResponse, Manager, RunEvent, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder};

const HOSTS: &str = include_str!("../../desktop/src-tauri/src/login_hosts.txt");
const PIECE: usize = 900_000;
const HIDDEN: u32 = 0x0800_0000;

/// admin 文件夹。程序放在里面运行；从别处运行时用编译时的位置。
fn here() -> PathBuf {
    std::env::current_exe().ok().and_then(|e| e.parent().map(Into::into)).filter(|d: &PathBuf| d.join("open_admin.pyw").is_file()).unwrap_or_else(|| env!("CARGO_MANIFEST_DIR").into())
}
fn python(op: &str) -> Command {
    let mut c = Command::new(option_env!("MT_PYTHON").unwrap_or("pythonw"));
    c.arg(here().join("open_admin.pyw")).arg(op).env("PYTHONUTF8", "1").creation_flags(HIDDEN);
    c
}
struct StudioProc {
    child: Child,
    port: u16,
    token: String,
}
static STUDIO: Mutex<Option<StudioProc>> = Mutex::new(None);

fn studio_script() -> Option<PathBuf> {
    let candidates = [
        PathBuf::from(r"D:\AImajon\riichi-app\studio\feed_studio.py"),
        here().join("../../riichi-app/studio/feed_studio.py"),
    ];
    candidates.into_iter().find(|p| p.is_file())
}

fn studio_python() -> PathBuf {
    let venv = PathBuf::from(r"D:\AImajon\RIICHI-LAB\.venv\Scripts\python.exe");
    if venv.is_file() {
        return venv;
    }
    PathBuf::from(option_env!("MT_PYTHON").unwrap_or("python"))
}

fn stop_studio_inner() {
    if let Ok(mut guard) = STUDIO.lock() {
        if let Some(mut st) = guard.take() {
            let _ = st.child.kill();
            let _ = st.child.wait();
        }
    }
}

#[tauri::command]
async fn studio_start() -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(|| -> Result<Value, String> {
        let mut guard = STUDIO.lock().map_err(|_| "公告台锁异常".to_string())?;
        if let Some(st) = guard.as_mut() {
            if matches!(st.child.try_wait(), Ok(None)) {
                return Ok(json!({
                    "ok": true,
                    "port": st.port,
                    "url": format!("http://127.0.0.1:{}/#t={}", st.port, st.token),
                }));
            }
            let _ = guard.take();
        }
        let script = studio_script().ok_or_else(|| "找不到本机公告台脚本 (riichi-app/studio/feed_studio.py)".to_string())?;
        let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
        let token_raw = Sha256::digest(format!("mt-studio-{}-{nanos}", std::process::id()).as_bytes());
        let token: String = token_raw.iter().take(16).map(|b| format!("{b:02x}")).collect();
        let mut child = Command::new(studio_python())
            .arg(&script)
            .args(["--serve-only", "--embed", "--port", "0", "--token", &token])
            .env("PYTHONUTF8", "1")
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .creation_flags(HIDDEN)
            .spawn()
            .map_err(|e| format!("启动公告台失败：{e}"))?;
        let stdout = child.stdout.take().ok_or_else(|| "公告台输出通道不可用".to_string())?;
        let mut line = String::new();
        let mut reader = BufReader::new(stdout);
        reader.read_line(&mut line).map_err(|e| format!("读取公告台端口失败：{e}"))?;
        let parsed: Value = serde_json::from_str(line.trim()).map_err(|_| {
            let _ = child.kill();
            format!("公告台未返回有效端口：{}", line.trim())
        })?;
        let port = parsed["port"].as_u64().filter(|&p| p > 0 && p <= 65535).ok_or_else(|| {
            let _ = child.kill();
            "公告台端口号无效".to_string()
        })? as u16;
        let url = format!("http://127.0.0.1:{port}/#t={token}");
        *guard = Some(StudioProc { child, port, token });
        Ok(json!({ "ok": true, "port": port, "url": url }))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn studio_open() -> Result<Value, String> {
    let info = studio_start().await?;
    if let Some(u) = info["url"].as_str() {
        let _ = Command::new("rundll32").args(["url.dll,FileProtocolHandler", u]).spawn();
    }
    Ok(info)
}

fn ours(url: &Url) -> bool {
    let host = url.host_str().unwrap_or_default();
    if url.scheme() == "http" && host == "127.0.0.1" {
        if let Ok(g) = STUDIO.lock() {
            if let Some(st) = g.as_ref() {
                if url.port() == Some(st.port) {
                    return true;
                }
            }
        }
    }
    matches!(host, "tauri.localhost") || url.scheme() == "tauri" || (url.scheme() == "https" && HOSTS.split_whitespace().any(|h| h == host)) || option_env!("MT_TEST_URL").is_some_and(|t| url.as_str().starts_with(t))
}
/// 新闻链接等用系统浏览器打开
fn outside(url: &Url) {
    if url.scheme() == "https" {
        let _ = Command::new("rundll32").args(["url.dll,FileProtocolHandler", url.as_str()]).spawn();
    }
}

/// 要一个一次性链接并打开。推特内容顺便由本机代抓，失败也不影响使用。
#[tauri::command]
async fn sign_in(window: WebviewWindow) -> Result<(), String> {
    let v = tauri::async_runtime::spawn_blocking(|| {
        let out = python("--link").output().map_err(|e| format!("Python 打不开：{e}"))?;
        serde_json::from_slice::<Value>(&out.stdout).map_err(|_| format!("取不到登录链接。{}", String::from_utf8_lossy(&out.stderr).lines().last().unwrap_or_default()))
    })
    .await
    .map_err(|e| e.to_string())??;
    let url = v["url"].as_str().and_then(|u| Url::parse(u).ok()).filter(ours).ok_or_else(|| v["error"].as_str().unwrap_or("登录链接不对").to_string())?;
    window.navigate(url).map_err(|e| e.to_string())?;
    let _ = python("--tweets").spawn();
    Ok(())
}

static SEEN: Mutex<Option<HashMap<PathBuf, (u64, Value)>>> = Mutex::new(None);
fn look(path: &Path) -> Option<Value> {
    let at = fs::metadata(path).ok()?.modified().ok()?.duration_since(UNIX_EPOCH).ok()?.as_millis() as u64;
    let mut seen = SEEN.lock().ok()?;
    let seen = seen.get_or_insert_with(HashMap::new);
    if let Some((t, v)) = seen.get(path) {
        if *t == at {
            return Some(v.clone());
        }
    }
    let raw = fs::read(path).ok().filter(|r| (1_000_000..55_000_000).contains(&r.len()))?;
    let (body, tail) = raw.split_at(raw.len() - 88);
    let version = std::str::from_utf8(&tail[8..24]).ok()?.trim_end_matches('\0').to_string();
    let hex = |b: &[u8]| b.iter().map(|x| format!("{x:02x}")).collect::<String>();
    let app = match &tail[..8] {
        b"MTSEAL1\0" => "consumer",
        b"RDSEAL1\0" => "desk",
        _ => return None,
    };
    if version.split('.').filter(|n| n.parse::<u16>().is_ok()).count() != 3 {
        return None;
    }
    // 开发端打包时把更新说明写在旁边的 .txt 里
    let notes = fs::read_to_string(path.with_extension("txt")).unwrap_or_default().trim_start_matches('\u{feff}').trim().to_string();
    let v = json!({"app": app, "version": version, "bytes": raw.len(), "sha256": hex(&Sha256::digest(&raw)), "inner": hex(&Sha256::digest(body)), "seal": hex(&tail[24..]), "at": at, "notes": notes});
    seen.insert(path.into(), (at, v.clone()));
    Some(v)
}
/// app：consumer 是 release\消费端 x.y.z\麻将科技.exe，desk 是 riichi-app\release\RiichiDesk-x.y.z.exe
fn found(app: &str) -> Vec<(PathBuf, Value)> {
    let root = |name: &str, usual: &str| std::env::var_os(name).map_or_else(|| here().join(usual), PathBuf::from);
    let files = |dir: PathBuf| fs::read_dir(dir).into_iter().flatten().flatten().map(|d| d.path());
    let mut list: Vec<PathBuf> = if app == "desk" {
        files(root("RD_RELEASES", "../../riichi-app/release")).filter(|p| p.extension().is_some_and(|e| e == "exe")).collect()
    } else {
        files(root("MT_RELEASES", "../release")).map(|d| d.join("麻将科技.exe")).filter(|p| p.is_file()).collect()
    };
    // 只看最近改过的 5 个，不把旧版全读一遍
    list.sort_by_key(|p| std::cmp::Reverse(fs::metadata(p).and_then(|m| m.modified()).ok()));
    list.into_iter().take(5).filter_map(|p| look(&p).map(|v| (p, v))).filter(|(_, v)| v["app"] == app).collect()
}
fn line(app: Option<String>) -> String {
    app.filter(|a| a == "desk").unwrap_or_else(|| "consumer".into())
}
/// 本机打好的包，不写 app 就是消费端
#[tauri::command]
async fn builds(app: Option<String>) -> Vec<Value> {
    tauri::async_runtime::spawn_blocking(move || found(&line(app)).into_iter().map(|x| x.1).collect()).await.unwrap_or_default()
}
/// 管理后端自己的版本
#[tauri::command]
fn about() -> &'static str {
    env!("CARGO_PKG_VERSION")
}
/// 按块读出来，由页面上传。只读得到签过名的包。
#[tauri::command]
async fn piece(app: Option<String>, version: String, n: usize) -> Result<String, String> {
    tauri::async_runtime::spawn_blocking(move || {
        use std::io::{Read, Seek, SeekFrom};
        let (path, _) = found(&line(app)).into_iter().find(|(_, v)| v["version"] == version).ok_or("这个包已经不在了")?;
        let mut f = fs::File::open(path).map_err(|e| e.to_string())?;
        let mut b = Vec::new();
        f.seek(SeekFrom::Start((n * PIECE) as u64)).and_then(|_| f.take(PIECE as u64).read_to_end(&mut b)).map_err(|e| e.to_string())?;
        Ok(base64::engine::general_purpose::STANDARD.encode(b))
    })
    .await
    .map_err(|e| e.to_string())?
}

fn main() {
    let home = PathBuf::from(std::env::var_os("USERPROFILE").unwrap_or_default()).join(".mahjongtech").join(if option_env!("MT_TEST_URL").is_some() { "window-test" } else { "window" });
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.set_focus();
            }
        }))
        .invoke_handler(tauri::generate_handler![sign_in, about, builds, piece, studio_start, studio_open])
        .setup(move |app| {
            let (wide, high) = app.primary_monitor().ok().flatten().map_or((1240.0, 840.0), |m| {
                let room = m.work_area().size.to_logical::<f64>(m.scale_factor());
                (room.width - 24.0, room.height - 40.0)
            });
            WebviewWindowBuilder::new(app, "main", WebviewUrl::default())
                .title("管理后端")
                .inner_size(wide.min(1240.0), high.min(840.0))
                .min_inner_size(wide.min(760.0), high.min(520.0))
                .decorations(false)
                .shadow(true)
                .center()
                .zoom_hotkeys_enabled(true)
                // 图片和补丁要能直接拖进网页
                .disable_drag_drop_handler()
                .data_directory(home.clone())
                .background_color(tauri::window::Color(26, 29, 41, 255))
                .on_navigation(|u| {
                    let ok = ours(u) || u.scheme() == "blob" || u.scheme() == "about";
                    if !ok {
                        outside(u);
                    }
                    ok
                })
                .on_new_window(|u, _| {
                    outside(&u);
                    NewWindowResponse::Deny
                })
                .build()?;
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("管理后端打不开")
        .run(|_, event| {
            if matches!(event, RunEvent::Exit) {
                stop_studio_inner();
            }
        });
}
