//! 安装位置：整套服务（运行环境、模型、牌谱、设置）都在一个文件夹里，可以整个搬到别的盘。
//! 先复制、核对，再原子切换。旧位置作为备份保留，绝不按目录名清理用户文件。
use super::{
    chain,
    os::{self, Res},
    runtime, settings, tray,
};
use serde_json::{json, Value};
use std::{
    fs::{self, File},
    io::{self, Write},
    os::windows::fs::MetadataExt,
    path::{Component, Path, PathBuf},
    sync::Mutex,
};
use tauri::{AppHandle, Emitter};

/// app/ 解包时自动重建。排除临时脚本、进程号和下载缓存。
const OURS: &[&str] = &[
    "runtime", "relay", "logs", "models", "replays", "study", "cache", "training_data",
    "settings.json", "settings.bak", "settings.previous.json", "login.json", "monitor_config.json", "coord_offsets.json",
    "hud_preferences.json", "user_prefs.json", "env_snapshots.json", "routes.json", "services.local.json",
];
/// 软件开着时被占用，等重新打开、界面还没起来时再搬。
const LATER: [&str; 2] = ["webview", "browser"];
const MARKER: &str = ".mahjongtech-consumer";
const PRODUCT: &[u8] = b"MahjongTech/Consumer/1";
static MOVING: Mutex<()> = Mutex::new(());

fn plain(path: &Path) -> Res<Option<fs::Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(m) if m.file_attributes() & 0x400 != 0 => Err(format!("不能通过链接或联接点迁移 {}", path.display())),
        Ok(m) => Ok(Some(m)),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(format!("无法检查 {}（{e}）", path.display())),
    }
}

pub(super) fn ensure_plain_dir(path: &Path) -> Res<()> {
    for dir in path.ancestors() {
        if plain(dir)?.is_some_and(|m| !m.is_dir()) {
            return Err(format!("{} 不是文件夹", dir.display()));
        }
    }
    Ok(())
}

/// 旧版没有安装标记，需同时识别本产品设置和另一项专属运行数据。
/// os::home 在进程启动时也会调用，不能再依赖 os::home 或 settings::get。
pub fn is_installation(dir: &Path) -> bool {
    identify(dir, false)
}

/// Only for the location recorded by this installation, never for an arbitrary
/// folder chosen in the migration dialog. Do not adopt a settings-only folder.
pub(super) fn configured_home(dir: &Path) -> bool {
    identify(dir, true)
}

fn identify(dir: &Path, legacy_upgrade: bool) -> bool {
    if !dir.is_absolute() || dir.to_string_lossy().starts_with(r"\\") || !matches!(os::drive_kind(dir), 2 | 3)
        || !dir.is_dir() || ensure_plain_dir(dir).is_err() {
        return false;
    }
    if OURS.iter().chain(LATER.iter()).chain(["app", "app.hud-prev", "app.hud-stage", "update", MARKER].iter())
        .any(|n| plain(&dir.join(n)).is_err()) {
        return false;
    }
    if fs::read(dir.join(MARKER)).is_ok_and(|b| b == PRODUCT) {
        return dir.join("settings.json").is_file() || dir.join("settings.bak").is_file()
            || dir.join("runtime/stamp.json").is_file();
    }
    let read = |name: &str| fs::read(dir.join(name)).ok().and_then(|b| serde_json::from_slice::<Value>(&b).ok());
    let settings_ok = ["settings.json", "settings.bak"].iter().any(|name| read(name).is_some_and(|s| {
        s["launch_game"].is_boolean() && s["web"].is_boolean() && s["hide_male"].is_boolean()
            && s["hide_female"].is_boolean() && s["port"].is_u64() && s["game"].is_string()
    }));
    let flags = read("relay/skin-flags.json").is_some_and(|f| {
        f["base"]["hide_male"].is_boolean() && f["base"]["hide_female"].is_boolean()
    });
    if !settings_ok {
        return false;
    }
    if flags || (dir.join("runtime/python.exe").is_file() && dir.join("runtime/stamp.json").is_file()) {
        return true;
    }
    // Some legacy homes were moved before components were installed. Require
    // two independent signals: a complete app settings record and this exact
    // signed EXE staged by the older updater. Preserve conflicting markers.
    let stage = dir.join("update");
    if !legacy_upgrade || !matches!(plain(&dir.join(MARKER)), Ok(None))
        || !matches!(plain(&stage), Ok(Some(m)) if m.is_dir())
        || !matches!(plain(&stage.join("ready.txt")), Ok(Some(m)) if m.is_file() && m.len() <= 16)
        || !matches!(plain(&stage.join("new.exe")), Ok(Some(m)) if m.is_file())
        || !super::update::matches_installed_update(&stage) {
        return false;
    }
    // Persist ownership before opened() removes the verified package. Do not
    // replace a marker another process created while verification ran.
    let marker = dir.join(MARKER);
    if let Ok(mut file) = File::create_new(&marker) {
        if file.write_all(PRODUCT).and_then(|_| file.sync_all()).is_err() {
            drop(file);
            let _ = fs::remove_file(&marker);
            return false;
        }
    }
    matches!(plain(&marker), Ok(Some(m)) if m.is_file()) &&
        fs::read(marker).is_ok_and(|bytes| bytes == PRODUCT)
}

fn ensure_empty(dir: &Path) -> Res<()> {
    if plain(dir)?.is_some() && fs::read_dir(dir).map_err(|e| e.to_string())?.next().is_some() {
        return Err(format!("{} 中已有文件，无法确认属于麻将科技。请选择空文件夹。", dir.display()));
    }
    Ok(())
}

/// 选的文件夹能不能用。返回真正要用的文件夹：选中盘符或别的文件夹时，在里面建一个 MahjongTech。
pub fn target(picked: &str) -> Res<PathBuf> {
    let p = PathBuf::from(picked.trim().trim_matches('"'));
    let safe = p.components().all(|c| match c {
        Component::ParentDir | Component::CurDir => false,
        Component::Normal(n) => !n.to_string_lossy().ends_with(['.', ' ']) && !n.to_string_lossy().contains(':'),
        _ => true,
    });
    if !p.is_absolute() || !safe || p.to_string_lossy().starts_with(r"\\") {
        return Err("请选择本机硬盘上的文件夹，例如 D:\\MahjongTech".into());
    }
    match os::drive_kind(&p) {
        2 | 3 => {}
        4 => return Err("网络盘断开时软件会打不开，请选本机硬盘".into()),
        _ => return Err("这个盘不能用，请选本机硬盘".into()),
    }
    let used = is_installation(&p) || p.file_name().is_some_and(|n| n.eq_ignore_ascii_case("MahjongTech"));
    let to = if used || p == os::base() { p } else { p.join("MahjongTech") };
    ensure_plain_dir(&to)?;
    let low = |p: &Path| p.to_string_lossy().trim_end_matches('\\').to_lowercase();
    let windows = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into()).to_lowercase();
    if low(&to).starts_with(&windows) {
        return Err("不能放进 Windows 的系统文件夹".into());
    }
    let inside = |key: &str| std::env::var(key).is_ok_and(|d| d.len() > 3 && low(&to).starts_with(&format!("{}\\", low(Path::new(&d)))));
    if ["ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"].iter().any(|k| inside(k)) {
        return Err("Program Files 平时不让软件写文件，请选别的文件夹，例如 D:\\MahjongTech".into());
    }
    if ["OneDrive", "OneDriveConsumer", "OneDriveCommercial"].iter().any(|k| inside(k)) {
        return Err("这个文件夹会被 OneDrive 同步，文件会被占用或清空，请选别的文件夹".into());
    }
    if to.to_string_lossy().encode_utf16().count() > 110 {
        return Err("路径太长，装组件时会超出 Windows 的限制，请选浅一点的文件夹".into());
    }
    let here = low(&os::home());
    if low(&to) == here {
        return Err("已经在这个位置了".into());
    }
    if low(&to).starts_with(&format!("{here}\\")) || here.starts_with(&format!("{}\\", low(&to))) {
        return Err("新旧位置不能互相包含，请换一个文件夹".into());
    }
    if !is_installation(&to) {
        ensure_empty(&to)?;
    }
    Ok(to)
}
fn files(path: &Path, out: &mut Vec<(PathBuf, u64)>) -> Res<()> {
    let Some(m) = plain(path)? else { return Ok(()) };
    if m.is_dir() {
        for entry in fs::read_dir(path).map_err(|e| format!("无法读取 {}（{e}）", path.display()))? {
            files(&entry.map_err(|e| e.to_string())?.path(), out)?;
        }
    } else if m.is_file() {
        out.push((path.to_owned(), m.len()));
    }
    Ok(())
}
fn todo(from: &Path) -> Res<Vec<(PathBuf, u64)>> {
    ensure_plain_dir(from)?;
    let mut all = Vec::new();
    for name in OURS {
        files(&from.join(name), &mut all)?;
    }
    if from.is_dir() {
        for entry in fs::read_dir(from).map_err(|e| e.to_string())? {
            let entry = entry.map_err(|e| e.to_string())?;
            let name = entry.file_name();
            let name = name.to_string_lossy();
            let Some((stem, hash)) = name.strip_suffix(".bak").and_then(|s| s.split_once(".corrupt-")) else { continue };
            if matches!(stem, "settings" | "monitor_config" | "coord_offsets" | "hud_preferences" | "user_prefs")
                && hash.len() == 16 && hash.bytes().all(|b| b.is_ascii_hexdigit())
                && plain(&entry.path())?.is_some_and(|m| m.is_file()) {
                files(&entry.path(), &mut all)?;
            }
        }
    }
    Ok(all)
}
/// 搬之前给用户看的说明。
pub fn plan(picked: &str) -> Res<Value> {
    let to = target(picked)?;
    let adopt = is_installation(&to);
    let bytes: u64 = if adopt { 0 } else { todo(&os::home())?.iter().map(|f| f.1).sum() };
    let free = os::free_space(&to).ok_or("无法获取新位置的可用空间")?;
    let need = if adopt { 0 } else { bytes + runtime::install_space(runtime::missing_bytes()) };
    if free < need {
        return Err(format!("空间不够。还剩 {} MiB，需要至少 {} MiB", free >> 20, need.div_ceil(1 << 20)));
    }
    Ok(json!({"to": to, "from": os::home(), "bytes": bytes, "free": free, "adopt": adopt, "removable": os::drive_kind(&to) == 2}))
}

/// Copy into a private sibling. A concurrently populated destination is never
/// replaced and rollback can only remove the stage created by this call.
fn stage_installation(from: &Path, to: &Path, report: impl Fn(u64, u64)) -> Res<()> {
    ensure_plain_dir(to)?;
    ensure_empty(to)?;
    let parent = to.parent().ok_or("请选择普通文件夹")?;
    let stage = parent.join(format!(".mt-{}", os::token()?));
    let list = todo(from)?;
    let total = list.iter().map(|(_, size)| *size).sum();
    fs::create_dir_all(parent).and_then(|_| fs::create_dir(&stage)).map_err(|e| format!("新位置无法写入（{e}）"))?;
    let result: Res<()> = (|| {
        let mut done = 0;
        let mut told = 0;
        for (path, size) in list {
            let dest = stage.join(path.strip_prefix(from).map_err(|e| e.to_string())?);
            let copied = fs::create_dir_all(dest.parent().ok_or("路径不对")?)
                .and_then(|_| fs::copy(&path, &dest))
                .map_err(|e| format!("复制 {} 失败（{e}）", path.display()))?;
            if copied != size && !path.starts_with(from.join("logs")) && !path.starts_with(from.join("cache")) {
                return Err(format!("复制过程中 {} 有变动，请稍后重试", path.display()));
            }
            done += size;
            if os::now_ms() > told + 120 || done == total {
                told = os::now_ms();
                report(done, total);
            }
        }
        if !stage.join("settings.json").exists() {
            let data = serde_json::to_vec(&settings::get()).map_err(|e| e.to_string())?;
            fs::write(stage.join("settings.json"), data).map_err(|e| e.to_string())?;
        }
        File::create_new(stage.join(MARKER)).and_then(|mut file| file.write_all(PRODUCT))
            .map_err(|e| e.to_string())?;
        ensure_plain_dir(to)?;
        if to.exists() {
            // remove_dir refuses non-empty folders, even if they changed since plan().
            fs::remove_dir(to).map_err(|_| "目标文件夹已有内容或正被使用，已取消迁移")?;
        }
        runtime::publish_new(&stage, to).map_err(|e| format!("无法启用新位置（{e}）"))
    })();
    if result.is_err() {
        let _ = fs::remove_dir_all(&stage);
    }
    result
}

pub fn relocate(app: &AppHandle, picked: &str) -> Res<()> {
    let _moving = MOVING.try_lock().map_err(|_| "正在更换安装位置")?;
    if runtime::busy() || chain::busy() {
        return Err("正在安装或启动，请等它结束再换位置".into());
    }
    let to = target(picked)?;
    let adopt = plan(picked)?["adopt"] == true;
    let from = os::home();
    chain::stop();
    tray::close_hud(app);
    tray::stop_owned_hud_backend();
    if !adopt {
        runtime::migrate_scripts()?;
        stage_installation(&from, &to, |done, total| {
            let _ = app.emit("move", json!({"done": done, "total": total}));
        })?;
    }
    if !is_installation(&to) {
        return Err("目标目录已改变，已保留原位置".into());
    }
    note_place(&os::Place {
        home: if to == os::base() { String::new() } else { to.to_string_lossy().into() },
        old: if adopt { String::new() } else { from.to_string_lossy().into() },
    })?;
    again(app)
}
fn note_place(p: &os::Place) -> Res<()> {
    os::write(&os::base().join("location.json"), serde_json::to_string(p).map_err(|e| e.to_string())?.as_bytes())
}
/// 重新打开本程序：新的那个会先等这个退出。
pub fn again(app: &AppHandle) -> Res<()> {
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    std::process::Command::new(exe).args(["--after", &std::process::id().to_string()]).spawn().map_err(|e| format!("请手动关掉软件再打开一次（{e}）"))?;
    app.exit(0);
    Ok(())
}
/// 仅补拷仍未存在的浏览器文件。old 是历史路径，也可能已分配给别的盘，禁止删除。
pub fn settle() {
    let p = os::place();
    let (old, home) = (PathBuf::from(&p.old), os::home());
    if p.old.is_empty() || old == home || os::lost().is_some() {
        return;
    }
    if (old == os::base() || is_installation(&old)) && is_installation(&home) {
        for name in LATER {
            let (from, to) = (old.join(name), home.join(name));
            if !from.is_dir() || to.exists() || ensure_plain_dir(&from).is_err() {
                continue;
            }
            let mut all = Vec::new();
            if files(&from, &mut all).is_err() || fs::create_dir(&to).is_err() {
                continue;
            }
            for (path, _) in all {
                let Ok(relative) = path.strip_prefix(&from) else { continue };
                let dest = to.join(relative);
                let Some(parent) = dest.parent() else { continue };
                let copied = fs::create_dir_all(parent).and_then(|_| {
                    let mut src = File::open(&path)?;
                    let mut dst = File::create_new(&dest)?;
                    io::copy(&mut src, &mut dst)
                });
                if copied.is_err() {
                    runtime::log("chain.log", "浏览器缓存部分文件被占用，已保留在旧位置");
                    break;
                }
            }
        }
    }
    let _ = note_place(&os::Place { old: String::new(), ..p });
}
/// 找不到原来的位置时，改回默认位置。
pub fn forget(app: &AppHandle) -> Res<()> {
    note_place(&os::Place::default())?;
    settings::get();
    again(app)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bad_targets() {
        for p in ["", "abc", r"\\server\share", r"C:\Windows\Temp\x", r"C:\a\..\b"] {
            assert!(target(p).is_err(), "{p}");
        }
        let long = format!(r"C:\{}", "长".repeat(150));
        assert!(target(&long).is_err());
        let ok = std::env::temp_dir().join(format!("麻将 测试-{}", &os::token().unwrap()[..8]));
        assert_eq!(target(ok.to_str().unwrap()).unwrap(), ok.join("MahjongTech"));
        assert!(!ok.join("MahjongTech").exists());
    }

    #[test]
    fn unrelated_folder_and_concurrent_writes_are_never_overwritten() {
        let base = std::env::temp_dir().join(format!("mt-place-{}", os::token().unwrap()));
        let from = base.join("source");
        let to = base.join("MahjongTech");
        fs::create_dir(&base).unwrap();
        fs::create_dir(&from).unwrap();
        fs::create_dir(&to).unwrap();
        fs::write(from.join("settings.json"), b"{}").unwrap();
        fs::write(to.join("settings.json"), br#"{"other":true}"#).unwrap();
        assert!(!is_installation(&to));
        assert!(stage_installation(&from, &to, |_, _| {}).is_err());
        assert_eq!(fs::read(to.join("settings.json")).unwrap(), br#"{"other":true}"#);
        fs::remove_file(to.join("settings.json")).unwrap();
        let ret = stage_installation(&from, &to, |_, _| {
            fs::write(to.join("foreign.txt"), b"keep").unwrap();
        });
        assert!(ret.is_err());
        assert_eq!(fs::read(to.join("foreign.txt")).unwrap(), b"keep");
        assert_eq!(fs::read(from.join("settings.json")).unwrap(), b"{}");
        assert_eq!(fs::read_dir(&base).unwrap().count(), 2);
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn settings_and_unsigned_update_cannot_claim_a_folder() {
        let dir = std::env::temp_dir().join(format!("mt-move-{}", os::token().unwrap()));
        let update = dir.join("update");
        fs::create_dir_all(&update).unwrap();
        fs::write(dir.join("settings.json"),
            br#"{"web":true,"launch_game":false,"port":8080,"game":"","hide_male":true,"hide_female":false}"#).unwrap();
        assert!(!configured_home(&dir));
        fs::write(update.join("ready.txt"), env!("CARGO_PKG_VERSION")).unwrap();
        fs::write(update.join("new.exe"), b"not signed").unwrap();
        assert!(!is_installation(&dir));
        assert!(!configured_home(&dir));
        assert!(!dir.join(MARKER).exists());
        fs::write(dir.join(MARKER), b"unrelated").unwrap();
        assert!(!configured_home(&dir));
        assert_eq!(fs::read(dir.join(MARKER)).unwrap(), b"unrelated");
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn recognises_legacy_installs_and_keeps_the_original_copy() {
        let base = std::env::temp_dir().join(format!("mt-copy-{}", os::token().unwrap()));
        let from = base.join("legacy");
        let to = base.join("新 位置");
        fs::create_dir(&base).unwrap();
        fs::create_dir_all(from.join("relay")).unwrap();
        fs::write(from.join("settings.json"),
            br#"{"web":true,"launch_game":false,"port":8080,"game":"","hide_male":true,"hide_female":false}"#).unwrap();
        assert!(!is_installation(&from));
        fs::write(from.join("relay/skin-flags.json"), br#"{"base":{"hide_male":true,"hide_female":false}}"#).unwrap();
        assert!(is_installation(&from));
        fs::write(from.join("notes.txt"), b"personal").unwrap();
        stage_installation(&from, &to, |_, _| {}).unwrap();
        assert!(is_installation(&to) && is_installation(&from));
        assert_eq!(fs::read(to.join(MARKER)).unwrap(), PRODUCT);
        assert_eq!(fs::read(to.join("settings.json")).unwrap(), fs::read(from.join("settings.json")).unwrap());
        assert!(!to.join("notes.txt").exists());
        assert_eq!(fs::read(from.join("notes.txt")).unwrap(), b"personal");
        fs::remove_dir_all(base).unwrap();
    }
}
