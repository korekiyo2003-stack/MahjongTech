//! 安装位置：整套服务（运行环境、模型、牌谱、设置）都在一个文件夹里，可以整个搬到别的盘。
//! 先复制、核对，再改记录并重新打开软件；旧文件夹等新位置真的用起来以后才清掉。
use super::{
    chain,
    os::{self, Res},
    runtime, settings,
};
use serde_json::{json, Value};
use std::{
    fs,
    path::{Component, Path, PathBuf},
};
use tauri::{AppHandle, Emitter};

/// 我们自己会放进去的东西。搬走后只清这些，文件夹里别的东西不碰。
const OURS: [&str; 16] = [
    "settings.bak",
    "runtime", "app", "relay", "logs", "models", "replays", "study", "cache", "webview", "browser", "download", "settings.json", "login.json", "browser.json", "open.txt",
];
/// 软件开着时被占用，等重新打开、界面还没起来时再搬。
const LATER: [&str; 2] = ["webview", "browser"];

/// 选的文件夹能不能用。返回真正要用的文件夹：选中盘符或别的文件夹时，在里面建一个 MahjongTech。
pub fn target(picked: &str) -> Res<PathBuf> {
    let p = PathBuf::from(picked.trim().trim_matches('"'));
    let plain = p.components().all(|c| !matches!(c, Component::ParentDir | Component::CurDir));
    if !p.is_absolute() || !plain || p.to_string_lossy().starts_with(r"\\") {
        return Err("请选择本机硬盘上的文件夹，例如 D:\\MahjongTech".into());
    }
    match os::drive_kind(&p) {
        2 | 3 => {}
        4 => return Err("网络盘断开时软件会打不开，请选本机硬盘".into()),
        _ => return Err("这个盘不能用，请选本机硬盘".into()),
    }
    let used = p.join("settings.json").is_file() || p.file_name().is_some_and(|n| n.eq_ignore_ascii_case("MahjongTech"));
    let to = if used || p == os::base() { p } else { p.join("MahjongTech") };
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
    if low(&to).starts_with(&format!("{here}\\")) || (here.starts_with(&format!("{}\\", low(&to))) && to != os::base()) {
        return Err("新旧位置不能互相包含，请换一个文件夹".into());
    }
    let fresh = !to.exists();
    let probe = to.join("写入测试.tmp");
    let tried = fs::create_dir_all(&to).and_then(|_| fs::write(&probe, b"ok"));
    let _ = fs::remove_file(&probe);
    if fresh {
        let _ = fs::remove_dir(&to);
    }
    tried.map_err(|e| format!("这个文件夹写不进去，请换一个（{e}）"))?;
    Ok(to)
}
/// 里面已经有一套能用的：重装系统后接着用原来的文件夹。
fn adoptable(to: &Path) -> bool {
    to.join("settings.json").is_file() && to != os::base()
}
fn files(dir: &Path, out: &mut Vec<(PathBuf, u64)>) {
    for e in fs::read_dir(dir).into_iter().flatten().flatten() {
        match e.metadata() {
            Ok(m) if m.is_dir() => files(&e.path(), out),
            Ok(m) => out.push((e.path(), m.len())),
            Err(_) => {}
        }
    }
}
fn todo(from: &Path) -> Vec<(PathBuf, u64)> {
    let mut all = Vec::new();
    for name in OURS.iter().filter(|n| !LATER.contains(n) && **n != "download" && **n != "open.txt") {
        let p = from.join(name);
        match fs::metadata(&p) {
            Ok(m) if m.is_dir() => files(&p, &mut all),
            Ok(m) => all.push((p, m.len())),
            Err(_) => {}
        }
    }
    all
}
/// 搬之前给用户看的说明。
pub fn plan(picked: &str) -> Res<Value> {
    let to = target(picked)?;
    let bytes: u64 = todo(&os::home()).iter().map(|f| f.1).sum();
    let (free, adopt) = (os::free_space(&to).unwrap_or(0), adoptable(&to));
    // 还没装运行环境的，要留出安装的空间
    let need = if adopt { 0 } else { bytes + (300 << 20) };
    if free < need {
        return Err(format!("空间不够：这个盘还剩 {} MB，需要 {} MB", free >> 20, need >> 20));
    }
    Ok(json!({"to": to, "from": os::home(), "bytes": if adopt { 0 } else { bytes }, "free": free, "adopt": adopt, "removable": os::drive_kind(&to) == 2}))
}
pub fn relocate(app: &AppHandle, picked: &str) -> Res<()> {
    let to = target(picked)?;
    if runtime::busy() || chain::busy() {
        return Err("正在安装或启动，请等它结束再换位置".into());
    }
    plan(picked)?;
    chain::stop();
    let from = os::home();
    os::kill_inside(&from.join("runtime"), None);
    let adopt = adoptable(&to);
    // 用已有的那一套时，现在这一套原样留着，不清
    if !adopt {
        let mut list = todo(&from);
        // 设置放到最后复制：中途断电的话，新位置不会被当成完整的一套
        list.sort_by_key(|f| f.0.ends_with("settings.json") || f.0.ends_with("settings.bak"));
        let undo = |why: String| {
            for name in OURS {
                let f = to.join(name);
                if f.is_dir() { drop(os::clear(&f)) } else { drop(fs::remove_file(f)) }
            }
            let _ = fs::remove_dir(&to);
            Err(format!("{why}。旧位置没有动，照常能用"))
        };
        let total: u64 = list.iter().map(|f| f.1).sum();
        let (mut done, mut told) = (0, 0);
        for (path, size) in &list {
            let new = to.join(path.strip_prefix(&from).map_err(|e| e.to_string())?);
            let copied = fs::create_dir_all(new.parent().ok_or("路径不对")?).and_then(|_| fs::copy(path, &new));
            // 日志和缓存正在写，大小对不上不要紧
            let exact = !path.starts_with(from.join("logs")) && !path.starts_with(from.join("cache"));
            match copied {
                Ok(n) if n == *size || !exact => {}
                Ok(_) => return undo(format!("复制到新位置后大小不对：{}", new.display())),
                Err(_) if !exact => {}
                Err(e) => return undo(format!("复制 {} 失败：{e}", path.display())),
            }
            done += size;
            if os::now_ms() > told + 120 {
                told = os::now_ms();
                let _ = app.emit("move", json!({"done": done, "total": total}));
            }
        }
        let _ = app.emit("move", json!({"done": total, "total": total}));
    }
    note_place(&os::Place { home: if to == os::base() { String::new() } else { to.to_string_lossy().into() }, old: if adopt { String::new() } else { from.to_string_lossy().into() } })?;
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
/// 打开软件、还没建窗口时调用：搬剩下的两样，再清掉旧位置。
pub fn settle() {
    let p = os::place();
    let (old, home) = (PathBuf::from(&p.old), os::home());
    if p.old.is_empty() || old == home || os::lost().is_some() {
        return;
    }
    for name in LATER {
        let (from, to) = (old.join(name), home.join(name));
        if from.is_dir() && !to.exists() {
            let mut all = Vec::new();
            files(&from, &mut all);
            for (f, _) in all {
                if let Ok(rel) = f.strip_prefix(&from) {
                    let new = to.join(rel);
                    let _ = new.parent().map(fs::create_dir_all);
                    let _ = fs::copy(&f, new);
                }
            }
        }
    }
    let mut left = false;
    for name in OURS {
        let f = old.join(name);
        // 网络驱动要到重启电脑才放手，那一个文件留到以后再清
        left |= if f.is_dir() { !os::clear(&f).is_empty() } else { fs::remove_file(&f).is_err() && f.exists() };
    }
    let _ = fs::remove_dir(&old); // 里面还有别的东西时删不掉，正好
    if !left {
        let _ = note_place(&os::Place { old: String::new(), ..p });
    }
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
        let ok = std::env::temp_dir().join("麻将 测试");
        assert_eq!(target(ok.to_str().unwrap()).unwrap(), ok.join("MahjongTech"));
        assert!(!ok.join("MahjongTech").exists());
        let _ = fs::remove_dir(ok);
    }
}
