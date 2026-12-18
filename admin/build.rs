// 哪些网址能用窗口按钮和读本机的包，由 login_hosts.txt 决定，和消费端用同一份。
fn main() {
    let list = "../desktop/src-tauri/src/login_hosts.txt";
    println!("cargo:rerun-if-changed={list}");
    println!("cargo:rerun-if-env-changed=MT_TEST_URL");
    println!("cargo:rerun-if-env-changed=MT_PYTHON");
    let hosts = std::fs::read_to_string(list).expect("读不到 login_hosts.txt");
    let mut urls: Vec<String> = hosts.split_whitespace().map(|h| format!("\"https://{h}/*\"")).collect();
    if let Ok(u) = std::env::var("MT_TEST_URL") {
        urls.push(format!("\"{u}/*\""));
    }
    let text = format!(
        r#"{{"identifier":"default","description":"由 build.rs 生成","windows":["main"],"remote":{{"urls":[{}]}},"permissions":["allow-sign-in","allow-about","allow-builds","allow-piece","allow-studio-start","allow-studio-open","core:window:allow-start-dragging","core:window:allow-internal-toggle-maximize","core:window:allow-toggle-maximize","core:window:allow-minimize","core:window:allow-close"]}}"#,
        urls.join(",")
    );
    let file = "capabilities/default.json";
    if std::fs::read_to_string(file).ok().as_deref() != Some(&text) {
        std::fs::create_dir_all("capabilities").and_then(|_| std::fs::write(file, text)).expect("写不了 capabilities");
    }
    let app = tauri_build::AppManifest::new().commands(&["sign_in", "about", "builds", "piece", "studio_start", "studio_open"]);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(app)).expect("tauri-build 失败");
}
