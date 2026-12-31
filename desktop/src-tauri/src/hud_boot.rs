//! Desktop HUD startup contract. The working directory never becomes Python source.
use serde_json::Value;

pub const SCRIPT: &str = include_str!("hud_boot.py");

pub fn identity(value: &Value, port: u16, profile: &str) -> bool {
    value["service"] == "riichi-consumer-app"
        && value["product"] == "mahjongtech-consumer"
        && value["status"] == "ok"
        && value["profile"] == profile
        && value["port"].as_u64() == Some(port.into())
        && matches!(value["pid"].as_u64(), Some(1..=4294967295))
}

pub fn ready(value: &Value) -> bool {
    value["hud_assets_ok"] == true
}

pub fn confirmed(value: &Value, pid: u32, relay: u16) -> Result<(), String> {
    if value["pid"].as_u64() != Some(pid.into()) {
        return Err("端口响应来自其他进程，未切换悬浮窗地址".into());
    }
    if value["relay_port"].as_u64() != Some(relay.into()) {
        return Err("新后端返回的中继端口与启动配置不一致".into());
    }
    if !ready(value) {
        return Err("悬浮窗后端已响应，但页面或资源校验失败".into());
    }
    Ok(())
}

pub fn choose_port(preferred: u16, relay: u16, mut free: impl FnMut(u16) -> bool) -> Result<u16, String> {
    std::iter::once(preferred)
        .chain(crate::ports::candidates(preferred, relay))
        .find(|&port| port != relay && !crate::ports::reserved(port) && free(port))
        .ok_or_else(|| format!("悬浮窗端口 {preferred} 及附近端口均不可用"))
}

pub fn sync_existing(
    current: &Value, relay: u16, update: impl FnOnce() -> Result<Value, String>,
) -> Result<(), String> {
    if !ready(current) {
        return Err("悬浮窗页面校验失败，已保留原进程".into());
    }
    let pid = current["pid"].as_u64().and_then(|p| u32::try_from(p).ok())
        .filter(|p| *p > 0).ok_or("悬浮窗进程号无效")?;
    if current["relay_port"] == relay {
        return Ok(());
    }
    let after = update()?;
    confirmed(&after, pid, relay)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn health() -> Value {
        json!({"product":"mahjongtech-consumer", "service":"riichi-consumer-app",
               "status":"ok", "profile":"default", "pid":987, "port":19001,
               "relay_port":19002, "hud_assets_ok":true})
    }

    #[test]
    fn sync_requires_confirmation_from_same_process() {
        let h = health();
        assert!(sync_existing(&h, 19002, || panic!("unexpected update")).is_ok());
        assert!(sync_existing(&h, 19003, || Err("offline".into())).is_err());
        assert!(sync_existing(&h, 19003, || Ok(h.clone())).is_err());
        let mut next = h.clone();
        next["relay_port"] = json!(19003);
        assert!(sync_existing(&h, 19003, || Ok(next.clone())).is_ok());
        next["pid"] = json!(988);
        assert!(sync_existing(&h, 19003, || Ok(next.clone())).is_err());
        next["hud_assets_ok"] = json!(false);
        assert!(sync_existing(&next, 19003, || panic!("unready")).is_err());
    }

    #[test]
    fn rejects_other_profiles_products_and_ports() {
        let mut h = health();
        assert!(identity(&h,19001,"default"));
        assert!(!identity(&h,19001,"test"));
        assert!(!identity(&h,19002,"default"));
        for field in ["pid","product","service","status","port","profile"] {
            h = health();
            h[field] = Value::Null;
            assert!(!identity(&h,19001,"default"),"{field}");
        }
    }

    #[test]
    fn readiness_requires_own_process_assets_and_relay() {
        let mut h = health();
        assert!(confirmed(&h,987,19002).is_ok());
        assert!(confirmed(&h,988,19002).is_err());
        assert!(confirmed(&h,987,19003).is_err());
        h["hud_assets_ok"] = json!(false);
        assert!(identity(&h,19001,"default"));
        assert!(confirmed(&h,987,19002).is_err());
    }

    #[test]
    fn occupied_loopback_port_is_preserved_and_reusable() {
        use std::net::{Ipv4Addr, TcpListener, TcpStream};
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let occupied = listener.local_addr().unwrap().port();
        let relay = crate::ports::proxy();
        let alternative = choose_port(occupied, relay, crate::os::port_free).unwrap();
        assert_ne!(alternative, occupied);
        let _other = TcpListener::bind((Ipv4Addr::LOCALHOST, alternative)).unwrap();
        let client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let _connection = listener.accept().unwrap();
        drop(client);
        drop(_connection);
        drop(listener);
        if occupied != relay && !crate::ports::reserved(occupied) {
            assert_eq!(choose_port(occupied, relay, crate::os::port_free).unwrap(), occupied);
        }
    }

    #[test]
    fn collision_skips_relay_and_reserved_ports() {
        let reserved = env!("DEFAULT_MONITOR_PORT").parse().unwrap();
        if crate::ports::reserved(reserved) {
            assert_ne!(choose_port(reserved,19002, |_| true).unwrap(),reserved);
        }
        let selected = choose_port(19001,19002, |p| p != 19001).unwrap();
        assert!(selected != 19001 && selected != 19002);
        assert!(choose_port(19001,19002, |_| false).is_err());
    }
}
