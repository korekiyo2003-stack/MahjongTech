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
fn models_dir() -> PathBuf {
    os::home().join("models")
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
                out.push(json!({"id": card["id"], "title": card["title"], "sha256": card["sha256"], "bytes": card["bytes"], "use": card["use"], "players": card["players"], "path": path}));
            }
        }
    }
    json!(out)
}
pub fn model_get(id: &str, step: &(dyn Fn(u64, u64) -> bool + Sync)) -> Res<Value> {
    let m = listed(id)?;
    let urls: Vec<String> = m["urls"].as_array().into_iter().flatten().filter_map(|u| u.as_str()).filter(|u| u.starts_with("https://")).map(Into::into).collect();
    let name = m["file"].as_str().filter(|n| !n.is_empty() && !n.contains(['/', '\\', ':']) && !n.contains("..")).ok_or("文件名不对")?;
    let (bytes, sha) = (m["bytes"].as_u64().ok_or("缺少文件大小")?, m["sha256"].as_str().ok_or("缺少校验值")?);
    let dir = models_dir().join(id);
    let have = std::sync::atomic::AtomicI64::new(0);
    net::download(&urls, &dir.join(name), bytes, sha, &|n| step((have.fetch_add(n, std::sync::atomic::Ordering::Relaxed) + n).max(0) as u64, bytes))?;
    os::write(&dir.join("model.json"), serde_json::to_string(&m).map_err(|e| e.to_string())?.as_bytes())?;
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
    fn base64_tail() {
        for (a, b) in [("", ""), ("f", "Zg=="), ("fo", "Zm8="), ("foo", "Zm9v"), ("foobar", "Zm9vYmFy")] {
            assert_eq!(super::base64(a.as_bytes()), b);
        }
    }
}
