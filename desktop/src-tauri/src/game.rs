//! 找雀魂客户端、核对发行方签名、启动。只读 Steam 的安装记录，不改游戏文件。
use super::os::{self, wide, Res};
use serde_json::{json, Value};
use std::{
    ffi::c_void,
    fs,
    path::{Path, PathBuf},
    process::Command,
    ptr::{null, null_mut},
};

pub const EXE: &str = "Jantama_MahjongSoul.exe";
pub const SITES: [&str; 3] = ["https://game.maj-soul.com/1/", "https://game.mahjongsoul.com/", "https://mahjongsoul.game.yo-star.com/"];
const STEAM_IDS: [&str; 3] = ["1329410", "2717220", "2739990"];
const PUBLISHER: &str = "創魂網絡科技(香港)有限公司";

/// Steam 的 vdf / acf 文件：按顺序取出所有引号里的内容。
fn quoted(path: &Path) -> Vec<String> {
    let text = fs::read_to_string(path).unwrap_or_default();
    let mut out = Vec::new();
    let mut now: Option<String> = None;
    let mut chars = text.chars();
    while let Some(c) = chars.next() {
        match (c, &mut now) {
            ('"', None) => now = Some(String::new()),
            ('"', Some(_)) => out.extend(now.take()),
            ('\\', Some(s)) => s.extend(chars.next()),
            (c, Some(s)) => s.push(c),
            _ => {}
        }
    }
    out
}
fn after<'a>(words: &'a [String], key: &'a str) -> impl Iterator<Item = &'a str> {
    words.windows(2).filter(move |p| p[0].eq_ignore_ascii_case(key)).map(|p| p[1].as_str())
}
struct Found {
    exe: PathBuf,
    steam: Option<(PathBuf, &'static str)>,
}
fn steam_path(lib:&Path,id:&str)->Option<PathBuf>{
    if !STEAM_IDS.contains(&id) {return None}
    let card=quoted(&lib.join(format!(r"steamapps\appmanifest_{id}.acf")));
    if after(&card,"appid").next()!=Some(id){return None}
    let dir=after(&card,"installdir").next()?;
    if dir.is_empty() || dir=="." || dir==".." || dir.contains(['/', '\\', ':']) {return None}
    Some(lib.join(r"steamapps\common").join(dir).join(EXE))
}

fn route_for(id:&str,op:&str,found:bool,busy:bool)->Res<bool>{
    if !STEAM_IDS.contains(&id){return Err("无法识别的 Steam 区服".into())}
    match (op,found) {
        ("install",false)=>Ok(false),
        ("launch",true) if busy=>Err("请先正常退出正在运行的雀魂，避免中断对局。".into()),
        ("launch",true)=>Ok(true),
        _=>Err("客户端状态已改变，请重新扫描。".into())
    }
}

pub fn steam_client(op:&str,id:Option<&str>)->Res<Value>{
    let found=discover();
    let select=|id:&str| found.iter().find(|f|f.steam.as_ref().is_some_and(|(_,i)|*i==id));
    if op=="scan" {
        let current=super::settings::get();
        return Ok(json!(STEAM_IDS.iter().map(|id|{
            let f=select(id);
            let path=f.map(|v|v.exe.to_string_lossy().into_owned());
            let active=!current.web && f.is_some_and(|v|same(&v.exe,Path::new(&current.game)));
            json!({"id":id,"path":path,"active":active})
        }).collect::<Vec<_>>()));
    }
    let id=id.ok_or("请选择区服")?;
    let f=select(id);
    let launch=route_for(id,op,f.is_some(),op=="launch" && running().is_some())?;
    if let Some(client)=f {
        let path=client.exe.to_string_lossy().into_owned();
        check(&path)?;
        let old=super::settings::get();
        super::settings::patch(json!({"game":path,"web":false}))?;
        if let Err(e)=os::steam_uri(id,launch){
            super::settings::patch(json!({"game":old.game,"web":old.web}))?;
            return Err(e)
        }
    } else { os::steam_uri(id,launch)?; }
    Ok(json!({"launch":launch}))
}
fn discover() -> Vec<Found> {
    let mut out: Vec<Found> = Vec::new();
    let mut add = |exe: PathBuf, steam| {
        if exe.is_file() && !out.iter().any(|f| same(&f.exe, &exe)) {
            out.push(Found { exe, steam });
        }
    };
    let roots = [
        os::registry(os::HKCU, r"Software\Valve\Steam", "SteamPath"),
        os::registry(os::HKLM, r"Software\WOW6432Node\Valve\Steam", "InstallPath"),
        Some(r"C:\Program Files (x86)\Steam".into()),
    ];
    for steam in roots.into_iter().flatten().map(|p| PathBuf::from(p.replace('/', "\\"))) {
        let words = quoted(&steam.join(r"steamapps\libraryfolders.vdf"));
        for lib in std::iter::once(steam.clone()).chain(after(&words, "path").map(PathBuf::from)) {
            for id in STEAM_IDS {
                if let Some(exe)=steam_path(&lib,id) {
                    add(exe, Some((steam.join("steam.exe"), id)));
                }
            }
        }
    }
    if let Some(exe) = running().and_then(os::exe_of) {
        add(exe, None);
    }
    for base in ["ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"] {
        for dir in [r"Yostar\MahjongSoul", "MahjongSoul", r"Programs\MahjongSoul"] {
            if let Some(b) = std::env::var_os(base) {
                add(Path::new(&b).join(dir).join(EXE), None);
            }
        }
    }
    out
}
fn same(a: &Path, b: &Path) -> bool {
    a.to_string_lossy().eq_ignore_ascii_case(&b.to_string_lossy())
}
/// Steam 记录里没有时（拷贝来的、重装过系统的），一层一层找各个硬盘，最多找 40 秒。
fn search(starts: Vec<PathBuf>, limit: std::time::Duration) -> Vec<Found> {
    const SKIP: [&str; 9] = ["windows", "$recycle.bin", "system volume information", "programdata", "winsxs", "node_modules", "appdata", "recovery", ".git"];
    let (begin, mut out, mut now) = (std::time::Instant::now(), Vec::new(), starts);
    for _ in 0..7 {
        let mut next = Vec::new();
        for dir in now {
            if begin.elapsed() > limit || out.len() >= 8 {
                return out;
            }
            let exe = dir.join(EXE);
            if exe.is_file() {
                out.push(Found { exe, steam: None });
                continue;
            }
            for e in fs::read_dir(&dir).into_iter().flatten().flatten() {
                // 快捷方式式的目录不跟进去，免得绕圈
                if e.file_type().is_ok_and(|t| t.is_dir()) && !SKIP.contains(&e.file_name().to_string_lossy().to_lowercase().as_str()) {
                    next.push(e.path());
                }
            }
        }
        now = next;
    }
    out
}
pub fn scan() -> Value {
    json!(everywhere().iter().map(|f| json!({"path": f.exe, "from": if f.steam.is_some() { "steam" } else { "local" }})).collect::<Vec<_>>())
}
/// 找到的第一个签名正确的客户端，Steam 里没有就找硬盘。
pub fn find() -> Option<String> {
    everywhere().into_iter().map(|f| f.exe.to_string_lossy().into_owned()).find(|p| check(p).is_ok())
}
fn everywhere() -> Vec<Found> {
    let mut all = discover();
    if all.is_empty() {
        let drives = (b'A'..=b'Z').map(|c| PathBuf::from(format!("{}:\\", c as char))).filter(|d| matches!(os::drive_kind(d), 2 | 3));
        all = search(drives.collect(), std::time::Duration::from_secs(40));
    }
    all
}
pub fn first() -> Option<String> {
    discover().first().map(|f| f.exe.to_string_lossy().into_owned())
}

/// 路径能不能用：文件名、存在、发行方的数字签名。
pub fn check(path: &str) -> Res<()> {
    let p = Path::new(path);
    if !p.file_name().is_some_and(|n| n.eq_ignore_ascii_case(EXE)) {
        return Err(format!("请选择 {EXE}"));
    }
    if !p.is_file() {
        return Err("这个位置没有雀魂客户端，可能已经移动或卸载".into());
    }
    match signer(p).as_deref() {
        Some(PUBLISHER) => Ok(()),
        Some(other) => Err(format!("签名不是雀魂的发行方（{other}），没有使用")),
        None => {
            // Steam 日服（2717220）官方客户端本身不带 Authenticode 签名：
            // 仅在确认为 Steam libraryfolders.vdf + appmanifest_<id>.acf 记录下的官方安装目录时放行。
            if discover().into_iter().any(|f| f.steam.is_some() && same(&f.exe, p)) {
                Ok(())
            } else {
                Err("文件没有有效的数字签名，没有使用".into())
            }
        }
    }
}

pub fn running() -> Option<u32> {
    os::process_named(EXE)
}
pub fn launch(path: &str) -> Res<()> {
    check(path)?;
    let exe = Path::new(path);
    let dir = exe.parent().ok_or("路径不对")?;
    let steam_id = discover()
        .into_iter()
        .find(|f| same(&f.exe, exe))
        .and_then(|f| f.steam.map(|(_, id)| id))
        .unwrap_or("1329410");
    // 优先直启客户端并注入 SteamAppId/SteamGameId（2~3 秒即出窗，避免 Steam 启动器卡死）
    let mut direct = Command::new(exe);
    direct.env("SteamAppId", steam_id).env("SteamGameId", steam_id).current_dir(dir);
    if direct.spawn().is_ok() {
        return Ok(());
    }
    launch_via_steam(path)
}

pub fn launch_via_steam(path: &str) -> Res<()> {
    check(path)?;
    let exe = Path::new(path);
    let dir = exe.parent().ok_or("路径不对")?;
    let steam = discover()
        .into_iter()
        .find(|f| same(&f.exe, exe))
        .and_then(|f| f.steam)
        .filter(|s| s.0.is_file());
    let mut cmd = match steam {
        Some((steam, id)) => {
            let mut c = Command::new(steam);
            c.args(["-applaunch", id]);
            c
        }
        None => Command::new(exe),
    };
    cmd.current_dir(dir).spawn().map(|_| ()).map_err(|e| format!("雀魂启动失败：{e}"))
}
/// Edge 优先，没有就用 Chrome；只给当前用户装的也能找到。
pub fn browser() -> Option<String> {
    let key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\";
    let usual = [("ProgramFiles(x86)", r"Microsoft\Edge\Application\msedge.exe"), ("ProgramFiles", r"Microsoft\Edge\Application\msedge.exe"), ("ProgramFiles", r"Google\Chrome\Application\chrome.exe"), ("LOCALAPPDATA", r"Google\Chrome\Application\chrome.exe")];
    ["msedge.exe", "chrome.exe"]
        .iter()
        .flat_map(|n| [os::HKLM, os::HKCU].map(|r| os::registry(r, &format!("{key}{n}"), "")))
        .flatten()
        .map(|p| p.trim_matches('"').to_string())
        .chain(usual.iter().filter_map(|(v, p)| Some(Path::new(&std::env::var_os(v)?).join(p).to_string_lossy().into_owned())))
        .find(|p| Path::new(p).is_file())
}
/// 日服和国际服在国内常要走代理。系统开着代理而且连得上时，中继也从那里出去；国服直连。
pub fn upstream(site: &str) -> Option<String> {
    if site == SITES[0] || !os::proxy_on() {
        return None;
    }
    let all = os::registry(os::HKCU, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings", "ProxyServer")?;
    let one = all.split(';').find_map(|p| p.strip_prefix("https=").or_else(|| p.strip_prefix("http="))).unwrap_or(if all.contains('=') { "" } else { &all });
    let addr = one.trim_start_matches("http://").trim_end_matches('/');
    let (host, port) = addr.rsplit_once(':')?;
    let port: u16 = port.parse().ok()?;
    use std::net::ToSocketAddrs;
    let to = (host, port).to_socket_addrs().ok()?.next()?;
    std::net::TcpStream::connect_timeout(&to, std::time::Duration::from_millis(800)).ok()?;
    Some(format!("http://{host}:{port}"))
}
fn web_open() -> bool {
    fs::OpenOptions::new().write(true).open(os::home().join("browser").join("lockfile")).is_err_and(|e| e.kind() != std::io::ErrorKind::NotFound)
}
/// 关掉用旧端口或旧证书的专用窗口：它已经连不上了，还会挡住新窗口。keep = 现在的端口和证书。
pub fn close_old_web(keep: &str) -> Res<bool> {
    let note = fs::read_to_string(os::home().join("browser.json")).unwrap_or_default();
    let (old, pid) = note.rsplit_once(' ').unwrap_or(("", ""));
    if !web_open() || old == keep {
        return Ok(false);
    }
    let name = browser().and_then(|b| Path::new(&b).file_name().map(|n| n.to_string_lossy().into_owned())).unwrap_or_default();
    if pid.parse().is_ok_and(|p| os::kill(p, &name)) {
        for _ in 0..20 {
            if !web_open() {
                return Ok(true);
            }
            std::thread::sleep(std::time::Duration::from_millis(150));
        }
    }
    Err("上次打开的网页版窗口还开着，用的是旧端口。请把它关掉，再点一次启动".into())
}
fn official_site(site: &str) -> Res<&'static str> {
    SITES.iter().copied().find(|candidate| *candidate == site)
        .ok_or_else(|| "请在「游戏与地址」选择官方服务器".to_string())
}

/// 使用固定的官方站点，不直接将用户配置中的字符串传给浏览器。
pub fn launch_web(site: &str, port: u16, pin: &str) -> Res<()> {
    let site = official_site(site)?;
    let exe = browser().ok_or("没有找到 Edge 或 Chrome，请先装一个")?;
    let now = format!("{port} {pin}");
    close_old_web(&now)?;
    let first = !web_open();
    let child = Command::new(exe)
        .args([format!("--proxy-server=127.0.0.1:{port}"), format!("--ignore-certificate-errors-spki-list={pin}"), format!("--user-data-dir={}", os::home().join("browser").display()), "--no-first-run".into(), "--hide-crash-restore-bubble".into(), "--new-window".into(), site.into()])
        .spawn()
        .map_err(|e| format!("浏览器启动失败：{e}"))?;
    if first {
        let _ = os::write(&os::home().join("browser.json"), format!("{now} {}", child.id()).as_bytes());
    }
    Ok(())
}

// ---- 数字签名 ----
#[repr(C)]
struct Guid(u32, u16, u16, [u8; 8]);
#[repr(C)]
struct TrustFile {
    size: u32,
    path: *const u16,
    file: isize,
    subject: *const Guid,
}
#[repr(C)]
struct TrustData {
    size: u32,
    policy: *mut c_void,
    sip: *mut c_void,
    ui: u32,
    revoke: u32,
    choice: u32,
    file: *const TrustFile,
    action: u32,
    state: isize,
    url: *mut u16,
    flags: u32,
    context: u32,
    sig: *mut c_void,
}
#[link(name = "wintrust")]
extern "system" {
    fn WinVerifyTrust(hwnd: isize, action: *const Guid, data: *mut TrustData) -> i32;
    fn WTHelperProvDataFromStateData(state: isize) -> *mut c_void;
    fn WTHelperGetProvSignerFromChain(data: *mut c_void, index: u32, counter: i32, which: u32) -> *mut c_void;
    fn WTHelperGetProvCertFromChain(signer: *mut c_void, index: u32) -> *const CertRow;
}
#[repr(C)]
struct CertRow {
    size: u32,
    context: *const c_void,
}
#[link(name = "crypt32")]
extern "system" {
    fn CertGetNameStringW(cert: *const c_void, kind: u32, flags: u32, para: *const c_void, text: *mut u16, cap: u32) -> u32;
}
fn signer(path: &Path) -> Option<String> {
    let path = wide(path);
    let file = TrustFile { size: std::mem::size_of::<TrustFile>() as u32, path: path.as_ptr(), file: 0, subject: null() };
    let rule = Guid(0x00aac56b, 0xcd44, 0x11d0, [0x8c, 0xc2, 0x00, 0xc0, 0x4f, 0xc2, 0x95, 0xee]);
    let mut d: TrustData = unsafe { std::mem::zeroed() };
    (d.size, d.ui, d.choice, d.file, d.action) = (std::mem::size_of::<TrustData>() as u32, 2, 1, &file, 1);
    d.flags = 0x1000; // 只用本机缓存查吊销，断网也能用
    unsafe {
        let mut name = None;
        if WinVerifyTrust(-1, &rule, &mut d) == 0 {
            let data = WTHelperProvDataFromStateData(d.state);
            let who = if data.is_null() { null_mut() } else { WTHelperGetProvSignerFromChain(data, 0, 0, 0) };
            let row = if who.is_null() { null() } else { WTHelperGetProvCertFromChain(who, 0) };
            if !row.is_null() && !(*row).context.is_null() {
                let mut text = [0u16; 256];
                let n = CertGetNameStringW((*row).context, 4, 0, null(), text.as_mut_ptr(), 256) as usize;
                name = (n > 1).then(|| String::from_utf16_lossy(&text[..n - 1]));
            }
        }
        d.action = 2;
        WinVerifyTrust(-1, &rule, &mut d);
        name
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn official_games_only() {
        for url in SITES {
            assert_eq!(official_site(url).unwrap(), url);
        }
        for value in ["", "http://game.mahjongsoul.com/", "https://game.mahjongsoul.com.example.org/",
            "https://game.mahjongsoul.com/?redirect=elsewhere", "not-a-url"] {
            assert!(official_site(value).is_err());
        }
    }
    #[test]
    fn steam_selection() {
        let lib=std::env::temp_dir().join(format!("区服 test-{}",std::process::id()));
        for id in STEAM_IDS {
            let file=lib.join(format!(r"steamapps\appmanifest_{id}.acf"));
            for dir in ["../bad","D:\\bad",".."] {
                os::write(&file,format!(r#""appid" "{id}" "installdir" "{dir}""#).as_bytes()).unwrap();
                assert!(steam_path(&lib,id).is_none());
            }
            os::write(&file,format!(r#""appid" "{id}" "installdir" "Mahjong {id}""#).as_bytes()).unwrap();
            assert_eq!(steam_path(&lib,id).unwrap(),lib.join(r"steamapps\common").join(format!("Mahjong {id}")).join(EXE));
            assert!(route_for(id,"launch",true,false).unwrap());
            assert!(!route_for(id,"install",false,false).unwrap());
            assert!(route_for(id,"launch",false,false).is_err());
            assert!(route_for(id,"launch",true,true).is_err());
        }
        assert!(route_for("123","launch",true,false).is_err());
    }
    #[test]
    fn finds_and_checks() {
        let d = std::env::temp_dir().join(format!("mt-game-{}", std::process::id()));
        let exe = d.join(EXE);
        os::write(&exe, b"MZ not a game").unwrap();
        assert!(check(exe.to_str().unwrap()).unwrap_err().contains("数字签名"));
        assert!(check(r"C:\Windows\explorer.exe").is_err());
        os::write(&d.join("x.acf"), br#""AppState" { "installdir" "Mahjong \"Soul\"" "path" "D:\\Games" }"#).unwrap();
        let w = quoted(&d.join("x.acf"));
        assert_eq!(after(&w, "installdir").next(), Some("Mahjong \"Soul\""));
        assert_eq!(after(&w, "path").next(), Some("D:\\Games"));
        let deep = d.join("备份 盘").join("游戏").join("雀魂 (旧)");
        os::write(&deep.join(EXE), b"MZ").unwrap();
        fs::remove_file(&exe).unwrap();
        let got = search(vec![d.clone()], std::time::Duration::from_secs(5));
        assert!(got.len() == 1 && got[0].exe == deep.join(EXE));
        let _ = fs::remove_dir_all(d);
    }
    /// 装了雀魂的电脑上：cargo test -- --ignored
    #[test]
    #[ignore]
    fn this_pc() {
        let p = first().expect("没找到客户端");
        check(&p).unwrap();
        eprintln!("{p}");
    }
}
