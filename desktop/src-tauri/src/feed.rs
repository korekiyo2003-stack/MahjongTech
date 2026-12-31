//! 公告、广告位、免费模型和新闻。内容由云端签名，验不过就不显示；断网时显示上次的内容。
use super::{login, net, os::{self, Res}};
use serde_json::{json, Value};
use std::{fs, path::PathBuf, sync::Mutex};

static BOARD: Mutex<Option<Value>> = Mutex::new(None);

fn file() -> PathBuf {
    os::home().join("cache").join("board.json")
}
fn read(raw: &[u8]) -> Res<Value> {
    let letter: Value = serde_json::from_slice(raw).map_err(|_| "内容格式不对")?;
    let (body, mark) = (letter["body"].as_str().ok_or("内容格式不对")?, letter["signature"].as_str().ok_or("内容格式不对")?);
    if !login::verify(body, mark) {
        return Err("内容签名不对".into());
    }
    let v: Value = serde_json::from_str(body).map_err(|_| "内容格式不对")?;
    if v["kind"] != "board" {
        return Err("内容格式不对".into());
    }
    Ok(v)
}
/// fresh = false 时只读本机存的上一次内容，打开软件时能马上显示。
pub fn board(fresh: bool) -> Res<Value> {
    let mut why = String::new();
    if fresh {
        for ep in super::routes::ordered_endpoints() {
            match net::fetch(&super::routes::board_url(&ep), 4 << 20).and_then(|raw| read(&raw).map(|v| (raw, v))) {
                Ok((raw, v)) => {
                    let _ = os::write(&file(), &raw);
                    super::routes::mark_active(ep.group, &ep.base);
                    super::routes::update_from_board(&v);
                    keep(&v);
                    return Ok(json!({"board": v, "offline": null}));
                }
                Err(e) => why = e,
            }
        }
    }
    match fs::read(file()).map_err(|_| why.clone()).and_then(|raw| read(&raw)) {
        Ok(v) => {
            keep(&v);
            Ok(json!({"board": v, "offline": if fresh { json!(why) } else { json!(null) }}))
        }
        Err(_) if !fresh => Ok(json!({"board": null, "offline": null})),
        Err(e) => Err(e),
    }
}
/// 云端登记的新版：版本、大小、SHA-256、说明。跟着公告一起签名。
pub fn release() -> Option<Value> {
    BOARD.lock().ok()?.as_ref()?.get("release").filter(|r| r.is_object()).cloned()
}
/// 新版补丁的国内/海外加速下载链接。
pub fn release_mirrors() -> Vec<String> {
    release()
        .and_then(|r| r.get("mirrors").and_then(Value::as_array).cloned())
        .into_iter()
        .flatten()
        .filter_map(|v| v.as_str().map(str::to_string))
        .collect()
}
/// 发放过的版本和说明，新的在前。
pub fn history() -> Value {
    BOARD.lock().ok().and_then(|b| b.as_ref()?.get("history").filter(|h| h.is_array()).cloned()).unwrap_or_else(|| json!([]))
}
fn keep(v: &Value) {
    if let Ok(mut b) = BOARD.lock() {
        *b = Some(v.clone());
    }
}
/// 公告配图：只认地址里的哈希，下载后存到本机。
pub fn picture(sha: &str) -> Res<String> {
    if sha.len() != 64 || !sha.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("图片地址不对".into());
    }
    let path = os::home().join("cache").join("img").join(sha);
    let raw = match fs::read(&path) {
        Ok(raw) => raw,
        Err(_) => {
            let mut got = Err("没有可用的地址".to_string());
            for ep in super::routes::ordered_endpoints() {
                got = net::fetch(&super::routes::image_url(&ep, sha), 2 << 20);
                if got.is_ok() {
                    break;
                }
            }
            let raw = got?;
            use sha2::{Digest, Sha256};
            if net::hex(Sha256::digest(&raw)) != sha.to_ascii_lowercase() {
                return Err("图片内容不对".into());
            }
            let _ = os::write(&path, &raw);
            raw
        }
    };
    let kind = match raw.as_slice() {
        [0x89, b'P', b'N', b'G', ..] => "png",
        [0xff, 0xd8, ..] => "jpeg",
        [b'G', b'I', b'F', ..] => "gif",
        [b'R', b'I', b'F', b'F', _, _, _, _, b'W', b'E', b'B', b'P', ..] => "webp",
        _ => return Err("图片格式不支持".into()),
    };
    Ok(format!("data:image/{kind};base64,{}", base64(&raw)))
}
fn base64(b: &[u8]) -> String {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut s = String::with_capacity(b.len() * 4 / 3 + 4);
    for c in b.chunks(3) {
        let n = u32::from(c[0]) << 16 | u32::from(*c.get(1).unwrap_or(&0)) << 8 | u32::from(*c.get(2).unwrap_or(&0));
        for i in 0..4 {
            s.push(if i <= c.len() { T[(n >> (18 - 6 * i)) as usize & 63] as char } else { '=' });
        }
    }
    s
}

// ---- 免费模型：发行方在管理页发布，这里下载、核对、删除 ----
pub fn models_dir() -> PathBuf {
    std::env::var_os("RIICHI_MODELS").map(PathBuf::from)
        .filter(|path| path.is_absolute() && path.parent().is_some())
        .unwrap_or_else(|| os::home().join("models"))
}
fn listed(id: &str) -> Res<Value> {
    let ok = !id.is_empty() && id.len() <= 64 && id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-');
    let b = BOARD.lock().map_err(|_| "内部错误")?;
    ok.then(|| b.as_ref()?["models"].as_array()?.iter().find(|m| m["id"] == id).cloned()).flatten().ok_or_else(|| "这个模型已经下架".into())
}
pub fn models() -> Value {
    let mut out = Vec::new();
    for dir in fs::read_dir(models_dir()).into_iter().flatten().flatten() {
        if let Some(card) = fs::read(dir.path().join("model.json")).ok().and_then(|b| serde_json::from_slice::<Value>(&b).ok()) {
            let path = dir.path().join(card["file"].as_str().unwrap_or("?"));
            if fs::metadata(&path).is_ok_and(|m| Some(m.len()) == card["bytes"].as_u64()) {
                let hud = epsilon_spec(&card).is_some_and(|spec| {
                    fs::read(dir.path().join("hud-enabled.json")).ok()
                        .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
                        .is_some_and(|m| m["sha256"] == spec.sha256 && m["id"] == card["id"] && m["players"] == spec.players)
                        && java_ok(&models_dir().join("_runtime"))
                        && models_dir().join("_runtime").join(spec.jar).is_file()
                });
                out.push(json!({"hud":hud,"id": card["id"], "title": card["title"], "sha256": card["sha256"], "bytes": card["bytes"], "use": card["use"], "players": card["players"], "path": path}));
            }
        }
    }
    json!(out)
}

#[derive(Clone, Copy)]
struct EpsilonSpec {
    sha256: &'static str,
    file: &'static str,
    players: u64,
    bytes: u64,
    jar: &'static str,
    jar_sha: &'static str,
    jar_bytes: u64,
    jar_url: &'static str,
}

const V760: &str = "d1c269fbbd4153ec4840fe3950cbd62fd14874bbdd263ebd377c7ae38cc48239";
const U3_V413: &str = "63094459e10727f0d214e89a298462bc5bc4eda01610d59d6bdf915f09a95952";
const EPSILON_SPECS: [EpsilonSpec; 2] = [
    EpsilonSpec {
        sha256: V760,
        file: "epsilon-prism-v760.zip",
        players: 4,
        bytes: 7_132_725,
        jar: "epsilon-prism-4p-v760.jar",
        jar_sha: "d2e67af6946631890db3b088feb48cc5bf85f0ca8d29c1f680cdb6986893a34b",
        jar_bytes: 18_618_090,
        jar_url: "https://github.com/KoutaChan/Epsilon/releases/download/epsilon-prism-v760/epsilon-prism-1.0-SNAPSHOT-all.jar",
    },
    EpsilonSpec {
        sha256: U3_V413,
        file: "epsilon-prism-3p-u3-v413.zip",
        players: 3,
        bytes: 17_997_543,
        jar: "epsilon-prism-3p-u3-v413.jar",
        jar_sha: "68d0ea67f380e57c6cb4b8c0e77362862a11ad4031a84d19c00c04fc537c0717",
        jar_bytes: 17_688_915,
        jar_url: "https://github.com/KoutaChan/Epsilon/releases/download/epsilon-prism-3p-u3-v413/epsilon-prism-3p-1.0-SNAPSHOT-all.jar",
    },
];
const JDK: &str = "jdk-21.0.13.1+2";
const JAVA_SHA: &str = "780196e053dbbcedd94682aa755d6af037a8fe844ae7e687f4ec10c109cbbcd0";
const JDK_BYTES: u64 = 205_447_663;
const JDK_URL: &str = "https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.13.1%2B2/OpenJDK21U-jdk_x64_windows_hotspot_21.0.13.1_2.zip";
const GH_PROXIES: [&str; 3] = [
    "https://edgeone.gh-proxy.org/",
    "https://hk.gh-proxy.org/",
    "https://gh-proxy.com/",
];

fn epsilon_spec(card: &Value) -> Option<EpsilonSpec> {
    let sha = card["sha256"].as_str()?;
    let file = card["file"].as_str()?;
    let players = card["players"].as_u64()?;
    let bytes = card["bytes"].as_u64()?;
    EPSILON_SPECS
        .iter()
        .copied()
        .find(|s| s.sha256.eq_ignore_ascii_case(sha) && s.file == file && s.players == players && s.bytes == bytes)
}
fn github_mirror_urls(raw: &str, cn_first: bool) -> Vec<String> {
    if !raw.starts_with("https://github.com/") {
        return vec![raw.to_string()];
    }
    let proxies = GH_PROXIES.iter().map(|p| format!("{p}{raw}"));
    if cn_first {
        proxies.chain(std::iter::once(raw.to_string())).collect()
    } else {
        std::iter::once(raw.to_string()).chain(proxies).collect()
    }
}
fn expand_model_urls(urls: &[String], cn_first: bool) -> Vec<String> {
    let mut out = Vec::new();
    for u in urls {
        for cand in github_mirror_urls(u, cn_first) {
            if !out.contains(&cand) {
                out.push(cand);
            }
        }
    }
    out
}
fn prefer_cn_download() -> bool {
    match super::settings::get().route.as_str() {
        "overseas" => false,
        "cn_a" | "cn_b" => true,
        _ => super::settings::prefer_cn(),
    }
}
fn java_ok(root: &std::path::Path) -> bool {
    let bin = root.join(JDK).join("bin");
    bin.join("javac.exe").is_file() && net::sha256_file(&bin.join("java.exe")).is_ok_and(|h| h == JAVA_SHA)
}
fn deploy_epsilon(spec: EpsilonSpec, card: &Value, dir: &std::path::Path, step: &(dyn Fn(i64) -> bool + Sync)) -> Res<()> {
    static LOCK: Mutex<()> = Mutex::new(());
    let _lock = LOCK.try_lock().map_err(|_| "已有部署正在进行")?;
    let root = models_dir().join("_runtime");
    let cn_first = prefer_cn_download();
    net::download(&github_mirror_urls(spec.jar_url, cn_first), &root.join(spec.jar), spec.jar_bytes, spec.jar_sha, step)?;
    if !java_ok(&root) {
        if root.join(JDK).exists() { return Err("已有 JDK 校验失败，请先修复运行环境".into()); }
        let zip = root.join("temurin21.zip");
        net::download(
            &github_mirror_urls(JDK_URL, cn_first),
            &zip,
            JDK_BYTES,
            "bbebea1469996b276683c9299c227b294f85c847039c82633218186a4ad4fbf2",
            step,
        )?;
        let stage = root.join(format!(".jdk-{}", os::now_ms()));
        fs::create_dir(&stage).map_err(|e| e.to_string())?;
        super::runtime::unzip(fs::File::open(zip).map_err(|e| e.to_string())?, &stage, &|n| Some(n.into()))?;
        if !java_ok(&stage) { return Err("JDK 解压后校验失败".into()); }
        fs::rename(stage.join(JDK), root.join(JDK)).map_err(|e| e.to_string())?;
        let _ = fs::remove_dir(stage);
    } else if !step(JDK_BYTES as i64) { return Err("已取消".into()); }
    if net::sha256_file(&dir.join(spec.file))? != spec.sha256 { return Err("模型校验失败".into()); }
    let marker = json!({"id":card["id"],"sha256":spec.sha256,"players":spec.players,"file":spec.file});
    os::write(&dir.join("hud-enabled.json"), marker.to_string().as_bytes())
}

pub fn model_get(id: &str, deploy: bool, step: &(dyn Fn(u64, u64) -> bool + Sync)) -> Res<Value> {
    let m = listed(id)?;
    let raw_urls: Vec<String> = m["urls"].as_array().into_iter().flatten().filter_map(|u| u.as_str()).filter(|u| u.starts_with("https://")).map(Into::into).collect();
    let urls = expand_model_urls(&raw_urls, prefer_cn_download());
    let name = m["file"].as_str().filter(|n| !n.is_empty() && !n.contains(['/', '\\', ':']) && !n.contains("..")).ok_or("文件名不对")?;
    let (bytes, sha) = (m["bytes"].as_u64().ok_or("缺少文件大小")?, m["sha256"].as_str().ok_or("缺少校验值")?);
    let spec = if deploy {
        Some(epsilon_spec(&m).ok_or("此模型不支持 HUD 部署")?)
    } else {
        None
    };
    let total = bytes + spec.map_or(0, |s| s.jar_bytes + JDK_BYTES);
    let dir = models_dir().join(id);
    let have = std::sync::atomic::AtomicI64::new(0);
    let report = |n| step((have.fetch_add(n, std::sync::atomic::Ordering::Relaxed) + n).max(0) as u64, total);
    net::download(&urls, &dir.join(name), bytes, sha, &report)?;
    os::write(&dir.join("model.json"), serde_json::to_string(&m).map_err(|e| e.to_string())?.as_bytes())?;
    if let Some(s) = spec { deploy_epsilon(s, &m, &dir, &report)?; }
    Ok(models())
}
pub fn model_drop(id: &str) -> Res<Value> {
    if id.is_empty() || !id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-') {
        return Err("编号不对".into());
    }
    fs::remove_dir_all(models_dir().join(id)).map_err(|e| format!("删不掉：{e}"))?;
    Ok(models())
}

#[cfg(test)]
mod tests {
    #[test]
    fn hud_requires_exact_v760_or_3p_u3_v413() {
        let mut m4 = serde_json::json!({"file":"epsilon-prism-v760.zip","players":4,"sha256":super::V760,"bytes":7132725});
        assert!(super::epsilon_spec(&m4).is_some());
        m4["players"] = 3.into();
        assert!(super::epsilon_spec(&m4).is_none());
        m4["players"] = 4.into();
        m4["sha256"] = "changed".into();
        assert!(super::epsilon_spec(&m4).is_none());

        let mut m3 = serde_json::json!({"file":"epsilon-prism-3p-u3-v413.zip","players":3,"sha256":super::U3_V413,"bytes":17997543});
        assert!(super::epsilon_spec(&m3).is_some());
        m3["players"] = 4.into();
        assert!(super::epsilon_spec(&m3).is_none());
    }
    #[test]
    fn github_urls_expand_with_cn_mirrors() {
        let raw = "https://github.com/KoutaChan/Epsilon/releases/download/epsilon-prism-v760/epsilon-prism-v760.zip".to_string();
        let cn = super::expand_model_urls(&[raw.clone()], true);
        assert_eq!(cn.len(), 4);
        assert!(cn[0].starts_with("https://edgeone.gh-proxy.org/https://github.com/"));
        assert_eq!(cn[3], raw);
        let overseas = super::expand_model_urls(&[raw.clone()], false);
        assert_eq!(overseas[0], raw);
        assert_eq!(overseas.len(), 4);
        let hf = vec!["https://hf-mirror.com/foo/model.onnx".to_string()];
        assert_eq!(super::expand_model_urls(&hf, true), hf);
    }
    #[test]
    fn base64_tail() {
        for (a, b) in [("", ""), ("f", "Zg=="), ("fo", "Zm8="), ("foo", "Zm9v"), ("foobar", "Zm9vYmFy")] {
            assert_eq!(super::base64(a.as_bytes()), b);
        }
    }
}
