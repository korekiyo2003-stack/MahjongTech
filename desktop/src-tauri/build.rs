fn main() {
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
        "game",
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
