//! Windows 的基础功能：目录、进程、端口、提权、文件对话框、打开链接。
use super::platform_api::{CoTaskMemFree, SHGetKnownFolderPath};
use serde::{Deserialize, Serialize};
use std::{
    ffi::{c_void, OsStr},
    fs,
    net::{Ipv4Addr, SocketAddrV4, TcpListener, TcpStream},
    os::windows::{ffi::OsStrExt, process::CommandExt},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    ptr::{null, null_mut},
    sync::OnceLock,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

pub type Res<T> = Result<T, String>;

pub fn wide(s: impl AsRef<OsStr>) -> Vec<u16> {
    s.as_ref().encode_wide().chain([0]).collect()
}
pub fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_millis() as u64)
}

/// 用户选的安装位置记在默认目录的 location.json 里；old 是搬走之后还没清掉的旧位置。
#[derive(Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Place {
    pub home: String,
    pub old: String,
}
pub fn place() -> Place {
    fs::read(base().join("location.json")).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default()
}
/// 整套服务放在哪。选过位置就用那里；那个位置不见了（移动硬盘没插）就先用默认的。
pub fn home() -> PathBuf {
    static NOW: OnceLock<PathBuf> = OnceLock::new();
    NOW.get_or_init(|| Some(PathBuf::from(place().home)).filter(|p| p.is_absolute() && super::place::configured_home(p)).unwrap_or_else(base)).clone()
}
/// 选过但现在找不到的位置。
pub fn lost() -> Option<String> {
    let p = place().home;
    (!p.is_empty() && !super::place::is_installation(Path::new(&p))).then_some(p)
}
/// 默认位置：%LOCALAPPDATA%\MahjongTech\Consumer。测试时用环境变量 MAHJONGTECH_HOME 换地方。
pub fn base() -> PathBuf {
    static HOME: OnceLock<PathBuf> = OnceLock::new();
    HOME.get_or_init(|| {
        if let Some(p) = std::env::var_os("MAHJONGTECH_HOME") {
            return PathBuf::from(p);
        }
        // FOLDERID_LocalAppData
        let id = [0xf1b32785, 0x4fcf6fba, 0x8e7b559d, 0x9170157f];
        let mut out = null_mut();
        let base = unsafe {
            let ok = SHGetKnownFolderPath(&id, 0, 0, &mut out) >= 0 && !out.is_null();
            let path = ok.then(|| {
                let n = (0..32767).take_while(|&i| *out.add(i) != 0).count();
                String::from_utf16_lossy(std::slice::from_raw_parts(out, n))
            });
            CoTaskMemFree(out.cast());
            path
        };
        PathBuf::from(base.unwrap_or_else(|| std::env::var("LOCALAPPDATA").unwrap_or_else(|_| ".".into())))
            .join("MahjongTech")
            .join("Consumer")
    })
    .clone()
}
pub fn write(path: &Path, data: &[u8]) -> Res<()> {
    let part = path.with_extension("part");
    path.parent()
        .map_or(Ok(()), fs::create_dir_all)
        .and_then(|_| fs::write(&part, data))
        .and_then(|_| fs::rename(&part, path))
        .map_err(|e| format!("写不进 {}：{e}", path.display()))
}

#[link(name = "bcrypt")]
extern "system" {
    fn BCryptGenRandom(algorithm: isize, buf: *mut u8, len: u32, flags: u32) -> i32;
}
pub fn token() -> Res<String> {
    let mut buf = [0u8; 16];
    if unsafe { BCryptGenRandom(0, buf.as_mut_ptr(), 16, 2) } != 0 {
        return Err("random".into());
    }
    Ok(format!("{:032x}", u128::from_le_bytes(buf)))
}

// ---- 打开链接、文件夹，提权执行 ----
#[repr(C)]
struct ShellExec {
    size: u32,
    mask: u32,
    hwnd: isize,
    verb: *const u16,
    file: *const u16,
    args: *const u16,
    dir: *const u16,
    show: i32,
    inst: isize,
    id_list: *mut c_void,
    class: *const u16,
    key: isize,
    hotkey: u32,
    icon: isize,
    process: isize,
}
#[link(name = "shell32")]
extern "system" {
    fn ShellExecuteW(hwnd: isize, verb: *const u16, file: *const u16, args: *const u16, dir: *const u16, show: i32) -> isize;
    fn ShellExecuteExW(info: *mut ShellExec) -> i32;
}
#[link(name = "kernel32")]
extern "system" {
    fn WaitForSingleObject(h: isize, ms: u32) -> u32;
    fn GetExitCodeProcess(h: isize, code: *mut u32) -> i32;
    fn CloseHandle(h: isize) -> i32;
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> isize;
    fn GetProcessTimes(h: isize, created: *mut u64, exited: *mut u64, kernel: *mut u64, user: *mut u64) -> i32;
    fn CreateToolhelp32Snapshot(flags: u32, pid: u32) -> isize;
    fn Process32FirstW(h: isize, entry: *mut ProcessEntry) -> i32;
    fn Process32NextW(h: isize, entry: *mut ProcessEntry) -> i32;
    fn CreateJobObjectW(attr: *const c_void, name: *const u16) -> isize;
    fn SetInformationJobObject(job: isize, class: i32, info: *const c_void, len: u32) -> i32;
    fn AssignProcessToJobObject(job: isize, process: isize) -> i32;
    fn TerminateProcess(h: isize, code: u32) -> i32;
    fn QueryFullProcessImageNameW(h: isize, flags: u32, buf: *mut u16, size: *mut u32) -> i32;
    fn GetDiskFreeSpaceExW(dir: *const u16, free: *mut u64, total: *mut u64, all: *mut u64) -> i32;
    fn GetDriveTypeW(root: *const u16) -> u32;
}
/// 这个位置所在磁盘还剩多少字节；目录可以还不存在。
pub fn free_space(path: &Path) -> Option<u64> {
    let dir = path.ancestors().find(|p| p.is_dir())?;
    let mut free = 0;
    (unsafe { GetDiskFreeSpaceExW(wide(dir).as_ptr(), &mut free, null_mut(), null_mut()) } != 0).then_some(free)
}
/// 2 可移动，3 本机硬盘，4 网络盘，5 光盘
pub fn drive_kind(path: &Path) -> u32 {
    let root: PathBuf = path.components().take(2).collect();
    unsafe { GetDriveTypeW(wide(root).as_ptr()) }
}
/// 一个进程的程序文件在哪。
pub fn exe_of(pid: u32) -> Option<PathBuf> {
    unsafe {
        let h = OpenProcess(0x1000, 0, pid);
        if h == 0 {
            return None;
        }
        let (mut b, mut len) = ([0u16; 1024], 1024);
        let ok = QueryFullProcessImageNameW(h, 0, b.as_mut_ptr(), &mut len) != 0;
        CloseHandle(h);
        ok.then(|| PathBuf::from(String::from_utf16_lossy(&b[..len as usize])))
    }
}
/// 结束一个进程，先核对程序文件名，免得号码已经换了主人。
pub fn kill(pid: u32, name: &str) -> bool {
    if !exe_of(pid).and_then(|p| p.file_name().map(|n| n.eq_ignore_ascii_case(name))).unwrap_or(false) {
        return false;
    }
    unsafe {
        let h = OpenProcess(0x0010_0001, 0, pid);
        let ok = h != 0 && TerminateProcess(h, 0) != 0 && WaitForSingleObject(h, 5000) == 0;
        if h != 0 {
            CloseHandle(h);
        }
        ok
    }
}
/// 删掉整个文件夹，遇到正在用的文件就跳过。返回删不掉的文件。
pub fn clear(dir: &Path) -> Vec<PathBuf> {
    let mut left = Vec::new();
    for e in std::fs::read_dir(dir).into_iter().flatten().flatten() {
        let p = e.path();
        if e.file_type().is_ok_and(|t| t.is_dir()) {
            left.extend(clear(&p));
        } else if std::fs::remove_file(&p).is_err() {
            if let Ok(m) = p.metadata() {
                let mut rights = m.permissions();
                #[allow(clippy::permissions_set_readonly_false)]
                rights.set_readonly(false);
                let _ = std::fs::set_permissions(&p, rights);
            }
            if std::fs::remove_file(&p).is_err() && p.exists() {
                left.push(p);
            }
        }
    }
    let _ = std::fs::remove_dir(dir);
    left
}
/// 等另一个进程结束，最多 ms 毫秒。
pub fn wait_exit(pid: u32, ms: u32) {
    unsafe {
        let h = OpenProcess(0x0010_0000, 0, pid);
        if h != 0 {
            WaitForSingleObject(h, ms);
            CloseHandle(h);
        }
    }
}

/// 只打开网页和本机文件夹。
pub(super) fn steam_uri(id:&str,installed:bool) -> Res<()> {
    let action=if installed {"rungameid"} else {"install"};
    let uri=wide(format!("steam://{action}/{id}"));
    let result=unsafe {ShellExecuteW(0,wide("open").as_ptr(),uri.as_ptr(),null(),null(),1)};
    if result>32 {Ok(())} else {Err("无法唤起 Steam，请先安装或启动 Steam 客户端。".into())}
}

pub fn open(target: &str) -> Res<()> {
    let web = target.starts_with("https://") || target.starts_with("http://");
    if !web && !Path::new(target).exists() {
        return Err("找不到这个位置".into());
    }
    let (verb, file, args) = if web || Path::new(target).is_dir() {
        ("open", wide(target), None)
    } else {
        ("open", wide("explorer.exe"), Some(wide(format!("/select,\"{target}\""))))
    };
    let r = unsafe { ShellExecuteW(0, wide(verb).as_ptr(), file.as_ptr(), args.as_ref().map_or(null(), |a| a.as_ptr()), null(), 1) };
    if r > 32 { Ok(()) } else { Err("打不开，请手动复制地址".into()) }
}

/// 以管理员身份运行一个程序并等它结束，返回退出码。用户在 Windows 的提示里选「否」时报错。
pub fn elevated(exe: &Path, args: &str) -> Res<u32> {
    let (verb, file, args) = (wide("runas"), wide(exe), wide(args));
    let mut info: ShellExec = unsafe { std::mem::zeroed() };
    info.size = std::mem::size_of::<ShellExec>() as u32;
    info.mask = 0x40; // SEE_MASK_NOCLOSEPROCESS
    (info.verb, info.file, info.args) = (verb.as_ptr(), file.as_ptr(), args.as_ptr());
    unsafe {
        if ShellExecuteExW(&mut info) == 0 || info.process == 0 {
            return Err("没有得到管理员许可".into());
        }
        let mut code = 1;
        let done = WaitForSingleObject(info.process, 120_000) == 0 && GetExitCodeProcess(info.process, &mut code) != 0;
        CloseHandle(info.process);
        if done { Ok(code) } else { Err("管理员操作超时".into()) }
    }
}
pub fn system32(name: &str) -> PathBuf {
    PathBuf::from(std::env::var_os("SystemRoot").unwrap_or_else(|| r"C:\Windows".into())).join("System32").join(name)
}

// ---- 进程 ----
/// 在后台运行的子进程：没有黑窗口，没有输入。
pub fn hidden(exe: &Path) -> Command {
    let mut c = Command::new(exe);
    c.creation_flags(0x0800_0000).stdin(Stdio::null());
    c
}
#[repr(C)]
struct ProcessEntry {
    size: u32,
    usage: u32,
    pid: u32,
    heap: usize,
    module: u32,
    threads: u32,
    parent: u32,
    priority: i32,
    flags: u32,
    exe: [u16; 260],
}
pub fn processes_with_parent() -> Vec<(u32, u32, String)> {
    let mut out = Vec::new();
    unsafe {
        let snap = CreateToolhelp32Snapshot(2, 0);
        if snap == -1 {
            return out;
        }
        let mut e: ProcessEntry = std::mem::zeroed();
        e.size = std::mem::size_of::<ProcessEntry>() as u32;
        let mut more = Process32FirstW(snap, &mut e);
        while more != 0 {
            let n = e.exe.iter().position(|c| *c == 0).unwrap_or(260);
            out.push((e.pid, e.parent, String::from_utf16_lossy(&e.exe[..n])));
            more = Process32NextW(snap, &mut e);
        }
        CloseHandle(snap);
    }
    out
}
pub fn processes() -> Vec<(u32, String)> {
    processes_with_parent().into_iter().map(|(pid, _, name)| (pid, name)).collect()
}
/// 查找不属于 ours_pid 的 windows-redirector.exe，返回 (redirector_pid, parent_pid, parent_name)。
pub fn other_redirector(ours_pid: Option<u32>) -> Option<(u32, u32, String)> {
    let all = processes_with_parent();
    for (pid, parent, name) in &all {
        if name.eq_ignore_ascii_case("windows-redirector.exe") && Some(*parent) != ours_pid {
            let pname = all
                .iter()
                .find(|(p, _, _)| p == parent)
                .map_or_else(|| "其他程序".into(), |(_, _, n)| n.clone());
            return Some((*pid, *parent, pname));
        }
    }
    None
}
pub fn process_named(name: &str) -> Option<u32> {
    processes().into_iter().find(|p| p.1.eq_ignore_ascii_case(name)).map(|p| p.0)
}
/// 进程的启动时间（Unix 毫秒）。
pub fn started_ms(pid: u32) -> Option<u64> {
    unsafe {
        let h = OpenProcess(0x1000, 0, pid);
        if h == 0 {
            return None;
        }
        let (mut a, mut b, mut c, mut d) = (0, 0, 0, 0);
        let ok = GetProcessTimes(h, &mut a, &mut b, &mut c, &mut d) != 0;
        CloseHandle(h);
        ok.then(|| (a / 10_000).saturating_sub(11_644_473_600_000))
    }
}
/// 装进这个作业的子进程会随本程序一起结束，程序意外退出也不会留在后台。
pub fn tie(child: &std::process::Child) {
    use std::os::windows::io::AsRawHandle;
    static JOB: OnceLock<isize> = OnceLock::new();
    let job = *JOB.get_or_init(|| unsafe {
        let job = CreateJobObjectW(null(), null());
        // JOBOBJECT_EXTENDED_LIMIT_INFORMATION，只填 LimitFlags = KILL_ON_JOB_CLOSE
        let mut info = [0u64; 18];
        info[2] = 0x2000;
        SetInformationJobObject(job, 9, info.as_ptr().cast(), 144);
        job
    });
    unsafe { AssignProcessToJobObject(job, child.as_raw_handle() as isize) };
}

// ---- 端口 ----
/// 端口可用性以本地绑定为前提。查询监听者可能被系统拒绝，不能把未知 PID 当作空闲。
pub fn port_free(port: u16) -> bool {
    if port == 0 || listener(port).is_some() {
        return false;
    }
    TcpListener::bind(SocketAddrV4::new(Ipv4Addr::LOCALHOST, port)).is_ok()
}
/// 连一次本机端口要多少毫秒；连不上返回 None。
pub fn ping(port: u16) -> Option<u64> {
    let t = Instant::now();
    TcpStream::connect_timeout(&SocketAddrV4::new(Ipv4Addr::LOCALHOST, port).into(), Duration::from_millis(600)).ok()?;
    Some(t.elapsed().as_millis() as u64)
}
#[link(name = "iphlpapi")]
extern "system" {
    fn GetExtendedTcpTable(table: *mut u32, size: *mut u32, order: i32, family: u32, class: i32, reserved: u32) -> u32;
}
/// MIB_TCPROW_OWNER_PID：state, localAddr, localPort, remoteAddr, remotePort, pid。
/// 多块网卡可以监听相同端口。这里只显示与 127.0.0.1 或通配地址匹配且无歧义的 PID。
fn loopback_listener_pid(table: &[u32], port: u16) -> Option<u32> {
    let (&count, rows) = table.split_first()?;
    let rows = rows.get(..(count as usize).checked_mul(6)?)?;
    let loopback = u32::from_ne_bytes(Ipv4Addr::LOCALHOST.octets());
    let mut owners = rows.chunks_exact(6)
        .filter(|r| (r[1] == 0 || r[1] == loopback) && u16::from_be(r[2] as u16) == port)
        .map(|r| r[5]);
    let pid = owners.next()?;
    (pid != 0 && owners.all(|other| other == pid)).then_some(pid)
}

// The OS returns a byte count. Never accept a table beyond the advertised buffer.
#[derive(Debug, PartialEq, Eq)]
pub enum ListenerError {
    Windows { stage: &'static str, code: u32 },
    InvalidSize(u32),
    Truncated,
}

impl std::fmt::Display for ListenerError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Windows { stage, code } => write!(f, "GetExtendedTcpTable {stage} code={code} ({})", std::io::Error::from_raw_os_error(*code as i32)),
            Self::InvalidSize(n) => write!(f, "监听表字节数异常 {n}"),
            Self::Truncated => write!(f, "监听表长度不足"),
        }
    }
}

fn read_listeners(mut query: impl FnMut(&mut [u32], &mut u32) -> u32) -> Result<Vec<u32>, ListenerError> {
    const MORE: u32 = 122;
    let mut size = 0;
    let rc = query(&mut [], &mut size);
    if rc != MORE && rc != 0 {
        return Err(ListenerError::Windows { stage: "size", code: rc });
    }
    for _ in 0..3 {
        if !(4..=64*1024*1024).contains(&size) {
            return Err(ListenerError::InvalidSize(size));
        }
        let capacity = size;
        let mut table = vec![0u32; (capacity as usize).div_ceil(4)];
        match query(&mut table, &mut size) {
            MORE => continue,
            0 => {
                if size < 4 || size > capacity || table[0] > (size - 4) / 24 {
                    return Err(ListenerError::Truncated);
                }
                table.truncate(1 + 6 * table[0] as usize);
                return Ok(table);
            }
            code => return Err(ListenerError::Windows { stage: "read", code }),
        }
    }
    Err(ListenerError::Windows { stage: "growth", code: MORE })
}

pub fn listener_checked(port: u16) -> Result<Option<(u32, String)>, ListenerError> {
    const AF_INET: u32 = 2;
    const OWNER_PID_LISTENER: i32 = 3;
    let table = read_listeners(|buf, size| {
        let ptr = if buf.is_empty() { null_mut() } else { buf.as_mut_ptr() };
        unsafe { GetExtendedTcpTable(ptr, size, 0, AF_INET, OWNER_PID_LISTENER, 0) }
    })?;
    let Some(pid) = loopback_listener_pid(&table, port) else { return Ok(None) };
    let name = processes().into_iter().find(|p| p.0 == pid).map_or_else(|| "未知程序".into(), |p| p.1);
    Ok(Some((pid, name)))
}

/// 仅用于展示已核实的监听者。None 也可能表示无权查询，判断是否可用请使用 port_free。
pub fn listener(port: u16) -> Option<(u32, String)> {
    listener_checked(port).ok().flatten()
}

// ---- 注册表、对话框 ----
#[link(name = "advapi32")]
extern "system" {
    fn RegGetValueW(root: isize, key: *const u16, name: *const u16, flags: u32, kind: *mut u32, data: *mut c_void, size: *mut u32) -> i32;
}
pub const HKCU: isize = 0x8000_0001u32 as i32 as isize;
pub const HKLM: isize = 0x8000_0002u32 as i32 as isize;
pub fn registry(root: isize, key: &str, name: &str) -> Option<String> {
    let mut text = [0u16; 1024];
    let mut size = 2048;
    let r = unsafe { RegGetValueW(root, wide(key).as_ptr(), wide(name).as_ptr(), 2, null_mut(), text.as_mut_ptr().cast(), &mut size) };
    if r != 0 {
        return None;
    }
    let end = text.iter().position(|c| *c == 0)?;
    String::from_utf16(&text[..end]).ok().filter(|s| !s.is_empty())
}
/// Windows 的系统代理开着没有。
pub fn proxy_on() -> bool {
    let (mut v, mut n) = (0u32, 4u32);
    let key = wide(r"Software\Microsoft\Windows\CurrentVersion\Internet Settings");
    unsafe { RegGetValueW(HKCU, key.as_ptr(), wide("ProxyEnable").as_ptr(), 0x10, null_mut(), (&mut v as *mut u32).cast(), &mut n) == 0 && v != 0 }
}
#[repr(C)]
struct Dialog {
    size: u32,
    owner: isize,
    instance: isize,
    filter: *const u16,
    custom: *mut u16,
    custom_size: u32,
    index: u32,
    file: *mut u16,
    capacity: u32,
    file_title: *mut u16,
    title_capacity: u32,
    initial: *const u16,
    title: *const u16,
    flags: u32,
    file_offset: u16,
    ext_offset: u16,
    extension: *const u16,
    data: isize,
    hook: usize,
    template: *const u16,
    reserved: *mut c_void,
    value: u32,
    flags_ex: u32,
}
#[link(name = "comdlg32")]
extern "system" {
    fn GetOpenFileNameW(data: *mut Dialog) -> i32;
}
/// 选文件。filter 形如「名字|*.exe」。
pub fn pick(owner: isize, title: &str, filter: &str, many: bool) -> Vec<PathBuf> {
    let title = wide(title);
    let mut kinds: Vec<u16> = filter.encode_utf16().map(|c| if c == b'|' as u16 { 0 } else { c }).collect();
    kinds.extend([0, 0]);
    let mut buf = vec![0u16; 32768];
    let mut d: Dialog = unsafe { std::mem::zeroed() };
    d.size = std::mem::size_of::<Dialog>() as u32;
    (d.owner, d.filter, d.file, d.capacity, d.title, d.index) = (owner, kinds.as_ptr(), buf.as_mut_ptr(), buf.len() as u32, title.as_ptr(), 1);
    // 文件必须存在、不改当前目录、新样式；可多选时加 ALLOWMULTISELECT
    d.flags = 0x0208_1808 | if many { 0x200 } else { 0 };
    if unsafe { GetOpenFileNameW(&mut d) } == 0 {
        return Vec::new();
    }
    let parts: Vec<String> = buf.split(|c| *c == 0).take_while(|p| !p.is_empty()).map(String::from_utf16_lossy).collect();
    match parts.as_slice() {
        [one] => vec![PathBuf::from(one)],
        [dir, names @ ..] => names.iter().map(|n| Path::new(dir).join(n)).collect(),
        [] => Vec::new(),
    }
}

#[repr(C)]
struct Browse {
    owner: isize,
    root: isize,
    name: *mut u16,
    title: *const u16,
    flags: u32,
    hook: usize,
    data: isize,
    image: i32,
}
#[link(name = "shell32")]
extern "system" {
    fn SHBrowseForFolderW(info: *mut Browse) -> *mut c_void;
    fn SHGetPathFromIDListW(id: *const c_void, path: *mut u16) -> i32;
}
#[link(name = "ole32")]
extern "system" {
    fn OleInitialize(reserved: *const c_void) -> i32;
    fn OleUninitialize();
}
/// 选文件夹，可以在窗口里新建。这个窗口要求线程单独初始化，所以另开一个线程。
pub fn pick_folder(owner: isize, title: &str) -> Option<PathBuf> {
    let title = wide(title);
    std::thread::spawn(move || unsafe {
        OleInitialize(null());
        let mut name = [0u16; 260];
        let mut b = Browse { owner, root: 0, name: name.as_mut_ptr(), title: title.as_ptr(), flags: 0x51, hook: 0, data: 0, image: 0 };
        let id = SHBrowseForFolderW(&mut b);
        let mut path = [0u16; 1024];
        let ok = !id.is_null() && SHGetPathFromIDListW(id, path.as_mut_ptr()) != 0;
        if !id.is_null() {
            CoTaskMemFree(id.cast());
        }
        OleUninitialize();
        ok.then(|| PathBuf::from(String::from_utf16_lossy(&path[..path.iter().position(|c| *c == 0).unwrap_or(0)])))
    })
    .join()
    .ok()
    .flatten()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn occupied_loopback_is_unavailable_even_without_pid_access() {
        let socket = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = socket.local_addr().unwrap().port();
        assert!(!port_free(port));
        assert!(!port_free(0));
        drop(socket);
        assert!(port_free(port));
    }

    #[test]
    fn listener_owner_excludes_other_interfaces_and_ambiguous_pids() {
        let port = 17878u16;
        let wire = u32::from(port.to_be());
        let other = u32::from_ne_bytes([192, 0, 2, 1]);
        let local = u32::from_ne_bytes([127, 0, 0, 1]);
        let mut table = [2, 2, other, wire, 0, 0, 100, 2, local, wire, 0, 0, 200];
        assert_eq!(loopback_listener_pid(&table, port), Some(200));
        assert_eq!(loopback_listener_pid(&table, port + 1), None);
        assert_eq!(loopback_listener_pid(&table[..11], port), None);
        table[2] = 0;
        assert_eq!(loopback_listener_pid(&table, port), None);
        table[8] = other;
        assert_eq!(loopback_listener_pid(&table, port), Some(100));
    }

    #[test]
    fn tcp_table_preserves_errors_and_limits_retries() {
        use ListenerError::*;
        assert_eq!(read_listeners(|_, _| 5), Err(Windows {stage: "size", code: 5}));
        assert_eq!(read_listeners(|b, n| if b.is_empty() { *n=4; 122 } else { 5 }), Err(Windows {stage: "read", code: 5}));
        assert_eq!(read_listeners(|_, n| { *n=u32::MAX; 122 }), Err(InvalidSize(u32::MAX)));
        let mut calls = 0;
        assert_eq!(read_listeners(|_, n| { calls+=1; *n+=4; 122 }), Err(Windows {stage:"growth",code:122}));
        assert_eq!(calls, 4);
    }
    #[test]
    fn tcp_table_growth_and_short_read() {
        let t=read_listeners(|b,n| match b.len() {
            0 => { *n=4; 122 },
            1 => { *n=28; 122 },
            7 => { b[0]=1; b[6]=123; 0 },
            _ => unreachable!()
        }).unwrap();
        assert_eq!(t[6],123);
        assert_eq!(read_listeners(|b,n| if b.is_empty(){*n=28;122}else{b[0]=1; *n=4;0}),Err(ListenerError::Truncated));
    }

    #[test]
    fn ports_and_processes() {
        let l = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = l.local_addr().unwrap().port();
        assert!(!port_free(port));
        let owner = listener_checked(port)
            .unwrap_or_else(|code| panic!("{code}, port={port}"))
            .expect("No unambiguous loopback listener");
        assert_eq!(owner.0, std::process::id());
        assert!(ping(port).is_some());
        drop(l);
        assert!(port_free(port));
        let started = started_ms(std::process::id()).unwrap();
        assert!(now_ms() - started < 600_000, "{started}");
    }
    #[test]
    fn struct_sizes() {
        assert_eq!(std::mem::size_of::<ShellExec>(), 112);
        assert_eq!(std::mem::size_of::<Dialog>(), 152);
        assert_eq!(std::mem::size_of::<ProcessEntry>(), 568);
    }
}
