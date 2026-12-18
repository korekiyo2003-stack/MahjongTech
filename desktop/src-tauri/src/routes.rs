//! 多线路自动连接与切换：区分国内直连与海外主线，内置主线 + 两套独立备用方案，支持云端动态更新线路列表。
//! 所有通过备用镜像拿回的数据都必须通过 ECDSA P-256 签名或 SHA-256 校验，镜像节点不含任何密钥。
use super::{
    login,
    os::{self, Res},
    settings,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs, sync::Mutex};

const DEFAULT_MIRROR_REPO: &str = "korekiyo2003-stack/mahjongtech-mirror";

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct RouteTable {
    pub overseas: Vec<String>,
    pub cn_a: Vec<String>,
    pub cn_b: Vec<String>,
}

impl Default for RouteTable {
    fn default() -> Self {
        let overseas: Vec<String> = login::HOSTS
            .split_whitespace()
            .map(|h| if h.starts_with("https://") { h.trim_end_matches('/').to_string() } else { format!("https://{}", h.trim_end_matches('/')) })
            .collect();
        Self {
            overseas: if overseas.is_empty() { vec!["https://mahjongtech-login.korekiyo2003.workers.dev".into()] } else { overseas },
            cn_a: vec![
                format!("https://edgeone.gh-proxy.org/https://raw.githubusercontent.com/{DEFAULT_MIRROR_REPO}/main"),
                format!("https://hk.gh-proxy.org/https://raw.githubusercontent.com/{DEFAULT_MIRROR_REPO}/main"),
                format!("https://gh-proxy.com/https://raw.githubusercontent.com/{DEFAULT_MIRROR_REPO}/main"),
            ],
            cn_b: vec![
                format!("https://cdn.jsdmirror.com/gh/{DEFAULT_MIRROR_REPO}@main"),
                format!("https://gcore.jsdelivr.net/gh/{DEFAULT_MIRROR_REPO}@main"),
                format!("https://testingcf.jsdelivr.net/gh/{DEFAULT_MIRROR_REPO}@main"),
                format!("https://fastly.jsdelivr.net/gh/{DEFAULT_MIRROR_REPO}@main"),
                format!("https://raw.githubusercontent.com/{DEFAULT_MIRROR_REPO}/main"),
            ],
        }
    }
}

#[derive(Clone, Debug)]
pub struct Endpoint {
    pub group: &'static str,
    pub base: String,
    /// true = 动态 Cloudflare Worker（支持 /v1/login POST）；false = 静态签名镜像（支持 /v1/u/<id>.json GET）
    pub live: bool,
}

static TABLE: Mutex<Option<RouteTable>> = Mutex::new(None);
static ACTIVE: Mutex<Option<(&'static str, String)>> = Mutex::new(None);

fn valid_url(u: &str) -> Option<String> {
    let u = u.trim().trim_end_matches('/');
    (u.starts_with("https://") && u.len() <= 240 && !u.chars().any(char::is_whitespace)).then(|| u.to_string())
}

fn load_table() -> RouteTable {
    let mut g = TABLE.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(t) = g.as_ref() {
        return t.clone();
    }
    let saved = fs::read(os::home().join("routes.json"))
        .ok()
        .and_then(|b| serde_json::from_slice::<RouteTable>(&b).ok())
        .filter(|t| !t.overseas.is_empty() && !t.cn_a.is_empty() && !t.cn_b.is_empty())
        .unwrap_or_default();
    *g = Some(saved.clone());
    saved
}

/// 验签通过的 board.json 若带有新的 routes 字段，保存到本机，以后不重发包也能换线路。
pub fn update_from_board(v: &Value) {
    let Some(r) = v.get("routes").and_then(Value::as_object) else { return };
    let pick = |k: &str, fallback: Vec<String>| -> Vec<String> {
        let list: Vec<String> = r
            .get(k)
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .filter_map(valid_url)
            .take(8)
            .collect();
        if list.is_empty() { fallback } else { list }
    };
    let def = RouteTable::default();
    let next = RouteTable {
        overseas: pick("overseas", def.overseas),
        cn_a: pick("cn_a", def.cn_a),
        cn_b: pick("cn_b", def.cn_b),
    };
    if let Ok(bytes) = serde_json::to_vec_pretty(&next) {
        let _ = os::write(&os::home().join("routes.json"), &bytes);
    }
    *TABLE.lock().unwrap_or_else(|e| e.into_inner()) = Some(next);
}

pub fn mark_active(group: &'static str, base: &str) {
    *ACTIVE.lock().unwrap_or_else(|e| e.into_inner()) = Some((group, base.to_string()));
}

pub fn active_group() -> &'static str {
    ACTIVE.lock().ok().and_then(|g| g.as_ref().map(|x| x.0)).unwrap_or("")
}

pub fn group_label(group: &str) -> &'static str {
    match group {
        "overseas" => "海外主线（实时直连）",
        "cn_a" => "国内直连（方案一）",
        "cn_b" => "通用加速（备用方案二）",
        _ => "自动择优",
    }
}

/// 按当前设置（auto / cn_a / cn_b / overseas）与地区检测，返回有序的三个线路分组。
pub fn group_order() -> [&'static str; 3] {
    let mode = settings::get().route;
    let cn = settings::prefer_cn();
    match mode.as_str() {
        "cn_a" => ["cn_a", "cn_b", "overseas"],
        "cn_b" => ["cn_b", "cn_a", "overseas"],
        "overseas" => ["overseas", "cn_a", "cn_b"],
        _ => {
            // 自动模式：先看上次成功连通的线路；首次打开按 Windows 地区区分国内/海外
            if let Some((last, _)) = ACTIVE.lock().ok().and_then(|g| g.clone()) {
                return match last {
                    "cn_a" => ["cn_a", "cn_b", "overseas"],
                    "cn_b" => ["cn_b", "cn_a", "overseas"],
                    _ => ["overseas", "cn_a", "cn_b"],
                };
            }
            if cn {
                ["cn_a", "cn_b", "overseas"]
            } else {
                ["overseas", "cn_a", "cn_b"]
            }
        }
    }
}

pub fn endpoints_for(group: &'static str) -> Vec<Endpoint> {
    let t = load_table();
    let (list, live) = match group {
        "overseas" => (t.overseas, true),
        "cn_a" => (t.cn_a, false),
        _ => (t.cn_b, false),
    };
    list.into_iter().map(|base| Endpoint { group, base, live }).collect()
}

pub fn ordered_endpoints() -> Vec<Endpoint> {
    let mut out = Vec::new();
    for g in group_order() {
        out.extend(endpoints_for(g));
    }
    out
}

pub fn board_url(ep: &Endpoint) -> String {
    if ep.live {
        format!("{}/v1/board", ep.base)
    } else {
        format!("{}/v1/board.json", ep.base)
    }
}

pub fn image_url(ep: &Endpoint, sha: &str) -> String {
    format!("{}/v1/img/{sha}", ep.base)
}

pub fn ticket_url(ep: &Endpoint, id: &str) -> String {
    format!("{}/v1/u/{id}.json", ep.base)
}

/// 补丁下载地址列表：把云端下发的 GitHub Release 镜像和 Worker 自身下载按国内/海外优先级排序。
pub fn app_download_urls(sha: &str, mirrors: &[String]) -> Vec<String> {
    let t = load_table();
    let worker_urls: Vec<String> = t.overseas.iter().map(|b| format!("{b}/v1/app/{sha}")).collect();
    let clean_mirrors: Vec<String> = mirrors.iter().filter_map(|u| valid_url(u)).collect();
    let cn_first = match settings::get().route.as_str() {
        "overseas" => false,
        "cn_a" | "cn_b" => true,
        _ => settings::prefer_cn() || matches!(active_group(), "cn_a" | "cn_b"),
    };
    let mut out = Vec::new();
    if cn_first {
        out.extend(clean_mirrors);
        out.extend(worker_urls);
    } else {
        out.extend(worker_urls);
        out.extend(clean_mirrors);
    }
    out
}

/// 返回前端展示和切换所需的线路状态；传入 mode 时立刻保存并清掉上次记忆。
pub fn handle(mode: Option<String>) -> Res<Value> {
    if let Some(m) = mode {
        settings::patch(json!({ "route": m }))?;
        *ACTIVE.lock().unwrap_or_else(|e| e.into_inner()) = None;
    }
    let s = settings::get();
    let active = active_group();
    let region = if settings::prefer_cn() { "cn" } else { "overseas" };
    Ok(json!({
        "mode": s.route,
        "region": region,
        "active": active,
        "active_label": if active.is_empty() { "" } else { group_label(active) },
    }))
}

// ------------------------------------------------------------------ PBKDF2-HMAC-SHA256（与 cloud/src/mirror.js 逐字节一致）
const TICKET_SALT: &[u8] = b"mahjongtech-ticket-v1";
const TICKET_ITERATIONS: u32 = 100_000;

fn hmac_pads(key: &[u8]) -> ([u8; 64], [u8; 64]) {
    let mut block = [0u8; 64];
    if key.len() > 64 {
        block[..32].copy_from_slice(&Sha256::digest(key));
    } else {
        block[..key.len()].copy_from_slice(key);
    }
    let (mut ipad, mut opad) = ([0x36u8; 64], [0x5cu8; 64]);
    for i in 0..64 {
        ipad[i] ^= block[i];
        opad[i] ^= block[i];
    }
    (ipad, opad)
}

fn hmac_fast(ipad: &[u8; 64], opad: &[u8; 64], data: &[u8]) -> [u8; 32] {
    let mut inner = Sha256::new();
    inner.update(ipad);
    inner.update(data);
    let inner_hash = inner.finalize();
    let mut outer = Sha256::new();
    outer.update(opad);
    outer.update(inner_hash);
    outer.finalize().into()
}

/// 从 QQ 号派生静态票据查询 ID（32 位十六进制）与解包密钥（64 位十六进制）。
pub fn derive_ticket_keys(qq: &str) -> (String, String) {
    let (ipad, opad) = hmac_pads(qq.as_bytes());
    let mut dk = [0u8; 64];
    for block_idx in 1u32..=2u32 {
        let mut init = Vec::with_capacity(TICKET_SALT.len() + 4);
        init.extend_from_slice(TICKET_SALT);
        init.extend_from_slice(&block_idx.to_be_bytes());
        let mut u = hmac_fast(&ipad, &opad, &init);
        let mut acc = u;
        for _ in 1..TICKET_ITERATIONS {
            u = hmac_fast(&ipad, &opad, &u);
            for j in 0..32 {
                acc[j] ^= u[j];
            }
        }
        let off = ((block_idx - 1) * 32) as usize;
        dk[off..off + 32].copy_from_slice(&acc);
    }
    (super::net::hex(&dk[0..16]), super::net::hex(&dk[32..64]))
}

/// 用本机 QQ 派生的 box_key 解开云端加密后的版本脚本密钥。
pub fn unseal_pack_key(sealed_hex: &str, version: &str, box_key_hex: &str) -> Option<String> {
    if sealed_hex.len() != 64 || !sealed_hex.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    let mut sealed = [0u8; 32];
    for i in 0..32 {
        sealed[i] = u8::from_str_radix(&sealed_hex[i * 2..i * 2 + 2], 16).ok()?;
    }
    let mask = Sha256::digest(format!("mt-pack-mask:{version}:{box_key_hex}").as_bytes());
    let mut out = [0u8; 32];
    for i in 0..32 {
        out[i] = sealed[i] ^ mask[i];
    }
    Some(super::net::hex(out))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn pbkdf2_matches_worker_webcrypto_vector() {
        let (id, box_key) = derive_ticket_keys("123456789");
        assert_eq!(id, "1f0bbc765d1e881ef4c12cca2f7f67ba");
        assert_eq!(box_key, "5c8b6de19adc2cc3a7198c4dc57f10208fc2a524e190629c99cac67301231cb3");
        let plain = unseal_pack_key("e3dfe83f05dccb9b47f1a4e59daee5f656f6a1a8344d2e85d114c0108a33671c", "1.2.0", &box_key).unwrap();
        assert_eq!(plain, "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef");
    }
}
