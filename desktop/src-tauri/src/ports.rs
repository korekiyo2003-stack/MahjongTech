//! Defaults come from the same service block as backend/hud_config.py.
fn configured(name: &str, default: &str) -> u16 {
    std::env::var(name).ok().and_then(|s| s.parse().ok())
        .filter(|p: &u16| *p >= 1024).unwrap_or_else(|| default.parse().unwrap())
}

pub fn hud() -> u16 {
    configured("RIICHI_PORT", env!("DEFAULT_PORT"))
}

pub fn proxy() -> u16 {
    configured("RIICHI_PROXY_PORT", env!("DEFAULT_PROXY_PORT"))
}

pub fn reserved(port: u16) -> bool {
    port == configured("RIICHI_MONITOR_PORT", env!("DEFAULT_MONITOR_PORT"))
        || port == configured("RIICHI_MORTAL_PORT", env!("DEFAULT_MORTAL_PORT"))
}

pub fn candidates(start: u16, proxy: u16) -> impl Iterator<Item = u16> {
    (1..=30).filter_map(move |offset| start.checked_add(offset))
        .chain((1..=30).filter_map(move |offset| start.checked_sub(offset)))
        .filter(move |p| *p >= 1024 && *p != proxy && !reserved(*p))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fallback_keeps_dependencies_and_boundaries() {
        assert_eq!(candidates(65535, 65534).next(), Some(65533));
        assert!(candidates(1024, 1025).all(|p| p > 1025));
        assert!(!candidates(hud(), proxy()).any(reserved));
    }
}
