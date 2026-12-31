fn main() {
    println!("cargo:rerun-if-env-changed=MT_PACK_PATH");
    let pack = std::env::var_os("MT_PACK_PATH").map(std::path::PathBuf::from)
        .unwrap_or_else(|| std::env::current_dir().unwrap().join(format!("runtime/app-{}.bin", env!("CARGO_PKG_VERSION"))));
    assert!(pack.is_absolute() && pack.is_file(), "Missing runtime pack. Run desktop/build.ps1 -Verify or build.ps1 with publisher credentials.");
    println!("cargo:rerun-if-changed={}", pack.display());
    println!("cargo:rustc-env=MT_PACK_PATH={}", pack.display());

    // Expose the packaged defaults to the desktop before runtime extraction.
    let path = "../../consumer-runtime/config.yaml";
    println!("cargo:rerun-if-changed={path}");
    let yaml = std::fs::read_to_string(path).expect("consumer config.yaml");
    let mut used = std::collections::HashSet::new();
    for key in ["port", "proxy_port", "monitor_port", "mortal_port"] {
        let prefix = format!("{key}:");
        let mut values = yaml.lines().skip_while(|l| l.trim() != "service:").skip(1)
            .take_while(|l| l.is_empty() || l.starts_with(' ') || l.starts_with('#'))
            .filter_map(|l| l.trim().strip_prefix(&prefix));
        let value: u16 = values.next().expect(key).split('#').next().unwrap().trim().parse().expect(key);
        assert!(values.next().is_none() && value >= 1024 && used.insert(value), "bad port: {key}");
        println!("cargo:rustc-env=DEFAULT_{}={value}", key.to_uppercase());
    }
    let app = tauri_build::AppManifest::new().commands(&[
        "login",
        "board",
        "picture",
        "route",
        "open_link",
        "snapshot",
        "refresh",
        "save",
        "run",
        "read_log",
        "environment",
        "place",
        "recover",
        "game", "steam_client",
        "model",
        "replay",
        "leave",
        "update",
        "open_hud",
        "restart_hud",
        "close_hud",
        "hud_state",
        "hud_overlay_op",
        "hud_prefs_load",
        "hud_prefs_save",
        "env_center_scan",
        "env_center_action",
        "env_center_launch",
    ]);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(app))
        .expect("tauri-build 失败");
}
