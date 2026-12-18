//! HTTPS 读取和大文件下载：跟随系统代理，失效时直连；大文件能断点续传，下完核对大小和 SHA-256。
use super::{os::{wide, Res}, platform_api::*};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    path::Path,
    ptr::{null, null_mut},
};

struct Handle(Internet);
impl Drop for Handle {
    fn drop(&mut self) {
        unsafe { WinHttpCloseHandle(self.0) };
    }
}
fn open(h: Internet) -> Res<Handle> {
    if h.is_null() { Err(reason()) } else { Ok(Handle(h)) }
}
fn reason() -> String {
    match std::io::Error::last_os_error().raw_os_error() {
        Some(12002) => "连接超时".into(),
        Some(12007) => "找不到服务器（域名解析失败）".into(),
        Some(12029 | 12030) => "连不上服务器".into(),
        Some(12175 | 12037 | 12038 | 12045 | 12057 | 12169 | 12170 | 12179) => "安全连接失败，请检查电脑的日期和时间".into(),
        Some(n) => format!("网络错误 {n}"),
        None => "网络错误".into(),
    }
}

enum Got<'a> {
    /// 开始收内容；true = 服务器从断点续传
    Start(bool),
    Data(&'a [u8]),
}
/// 发一个 GET，把内容一块块交给 sink。start > 0 时请求从那个位置继续。
fn get(url: &str, access: u32, start: u64, sink: &mut dyn FnMut(Got) -> Res<()>) -> Res<()> {
    let rest = url.strip_prefix("https://").ok_or("只支持 https 地址")?;
    let (host, path) = rest.split_once('/').unwrap_or((rest, ""));
    unsafe {
        let session = open(WinHttpOpen(wide(concat!("MahjongTech-Consumer/", env!("CARGO_PKG_VERSION"))).as_ptr(), access, null(), null(), 0))?;
        WinHttpSetTimeouts(session.0, 5000, 7000, 12_000, 25_000);
        let conn = open(WinHttpConnect(session.0, wide(host).as_ptr(), 443, 0))?;
        let req = open(WinHttpOpenRequest(conn.0, wide("GET").as_ptr(), wide(format!("/{path}")).as_ptr(), null(), null(), null(), 0x0080_0000))?;
        let range = wide(if start > 0 { format!("Range: bytes={start}-\r\n") } else { String::new() });
        if WinHttpSendRequest(req.0, if start > 0 { range.as_ptr() } else { null() }, (range.len() - 1) as u32, null(), 0, 0, 0) == 0
            || WinHttpReceiveResponse(req.0, null_mut()) == 0
        {
            return Err(reason());
        }
        let (mut status, mut size) = (0u32, 4u32);
        WinHttpQueryHeaders(req.0, 0x2000_0013, null(), &mut status, &mut size, null_mut());
        match status {
            200 => sink(Got::Start(false))?,
            206 if start > 0 => sink(Got::Start(true))?,
            _ => return Err(format!("服务器返回 {status}")),
        }
        let mut buf = vec![0u8; 1 << 16];
        loop {
            let mut n = 0;
            if WinHttpReadData(req.0, buf.as_mut_ptr(), buf.len() as u32, &mut n) == 0 {
                return Err(reason());
            }
            if n == 0 {
                return Ok(());
            }
            sink(Got::Data(&buf[..n as usize]))?;
        }
    }
}

/// 读小文件。4 = 跟随 Windows 代理设置，1 = 直连。
pub fn fetch(url: &str, limit: usize) -> Res<Vec<u8>> {
    let mut last = String::new();
    for access in [4, 1] {
        let mut out = Vec::new();
        let r = get(url, access, 0, &mut |g| {
            if let Got::Data(b) = g {
                out.extend_from_slice(b);
            }
            if out.len() > limit { Err("内容过大".into()) } else { Ok(()) }
        });
        match r {
            Ok(()) => return Ok(out),
            Err(e) => last = e,
        }
    }
    Err(last)
}

/// 读小文件并区分 HTTP 404（返回 Ok(None)）与网络错误（返回 Err）。
pub fn fetch_maybe_404(url: &str, limit: usize) -> Res<Option<Vec<u8>>> {
    let mut last = String::new();
    for access in [4, 1] {
        let mut out = Vec::new();
        let r = get(url, access, 0, &mut |g| {
            if let Got::Data(b) = g {
                out.extend_from_slice(b);
            }
            if out.len() > limit { Err("内容过大".into()) } else { Ok(()) }
        });
        match r {
            Ok(()) => return Ok(Some(out)),
            Err(e) if e == "服务器返回 404" => return Ok(None),
            Err(e) => last = e,
        }
    }
    Err(last)
}

pub fn hex(d: impl AsRef<[u8]>) -> String {
    d.as_ref().iter().map(|b| format!("{b:02x}")).collect()
}
pub fn sha256_file(path: &Path) -> Res<String> {
    let mut f = File::open(path).map_err(|e| e.to_string())?;
    let mut h = Sha256::new();
    let mut buf = vec![0u8; 1 << 20];
    loop {
        match f.read(&mut buf).map_err(|e| e.to_string())? {
            0 => return Ok(hex(h.finalize())),
            n => h.update(&buf[..n]),
        }
    }
}

/// 下载到 dest。按顺序尝试每个地址，走两轮；step 收到新增的字节数，返回 false 表示用户取消。
pub fn download(urls: &[String], dest: &Path, bytes: u64, sha256: &str, step: &(dyn Fn(i64) -> bool + Sync)) -> Res<()> {
    if fs::metadata(dest).is_ok_and(|m| m.len() == bytes) && sha256_file(dest)? == sha256 {
        step(bytes as i64);
        return Ok(());
    }
    fs::create_dir_all(dest.parent().ok_or("路径不对")?).map_err(|e| e.to_string())?;
    let part = dest.with_extension("download");
    let mut counted = 0i64;
    let mut last = String::from("没有可用的下载地址");
    for access in [4, 1] {
        for url in urls {
            let have = fs::metadata(&part).map_or(0, |m| m.len()).min(bytes);
            let start = if have == bytes { 0 } else { have };
            let mut file: Option<File> = None;
            let mut size = 0u64;
            let result = get(url, access, start, &mut |g| match g {
                Got::Start(resumed) => {
                    size = if resumed { start } else { 0 };
                    let f = OpenOptions::new().create(true).write(true).truncate(!resumed).append(resumed).open(&part);
                    file = Some(f.map_err(|e| format!("写不进磁盘：{e}"))?);
                    step(size as i64 - counted);
                    counted = size as i64;
                    Ok(())
                }
                Got::Data(b) => {
                    size += b.len() as u64;
                    if size > bytes {
                        return Err("文件大小和清单不一致".into());
                    }
                    file.as_mut().ok_or("写不进磁盘")?.write_all(b).map_err(|e| format!("写不进磁盘：{e}"))?;
                    counted += b.len() as i64;
                    if step(b.len() as i64) { Ok(()) } else { Err("已取消".into()) }
                }
            });
            drop(file);
            match result {
                Err(e) if e == "已取消" => return Err(e),
                Err(e) => {
                    if e == "服务器返回 416" {
                        let _ = fs::remove_file(&part);
                    }
                    last = e;
                }
                Ok(()) if size == bytes && sha256_file(&part)? == sha256 => {
                    let _ = fs::remove_file(dest);
                    return fs::rename(&part, dest).map_err(|e| e.to_string());
                }
                Ok(()) => {
                    last = "下载的文件和清单不一致".into();
                    let _ = fs::remove_file(&part);
                }
            }
        }
    }
    step(-counted);
    Err(last)
}
