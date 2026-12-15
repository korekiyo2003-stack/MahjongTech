//! 本机证书。每台电脑各自生成一份，私钥只留在本机，用来让中继能看到雀魂的连接。
//! 客户端模式要装进系统：安装和移除都要用户同意，并由 Windows 再确认一次管理员权限。网页版不用装。
use super::os::{self, wide, Res};
use std::{ffi::c_void, fs, path::PathBuf, ptr::{null, null_mut}};

#[link(name = "crypt32")]
extern "system" {
    fn CryptStringToBinaryA(text: *const u8, len: u32, flags: u32, out: *mut u8, size: *mut u32, skip: *mut u32, used: *mut u32) -> i32;
    fn CertCreateCertificateContext(kind: u32, data: *const u8, len: u32) -> *const c_void;
    fn CertGetCertificateContextProperty(ctx: *const c_void, id: u32, out: *mut u8, size: *mut u32) -> i32;
    fn CertFreeCertificateContext(ctx: *const c_void) -> i32;
    fn CertOpenSystemStoreW(prov: usize, name: *const u16) -> *mut c_void;
    fn CertFindCertificateInStore(store: *mut c_void, enc: u32, flags: u32, kind: u32, what: *const c_void, prev: *const c_void) -> *const c_void;
    fn CertCloseStore(store: *mut c_void, flags: u32) -> i32;
}

pub fn folder() -> PathBuf {
    super::runtime::relay_data().join("ca")
}
fn file() -> PathBuf {
    folder().join("mitmproxy-ca-cert.cer")
}
/// 证书的指纹；还没生成时是 None。
pub fn thumbprint() -> Option<String> {
    let text = fs::read(file()).ok()?;
    with(&text, |ctx| unsafe {
        let mut h = [0u8; 20];
        let mut n = 20;
        (CertGetCertificateContextProperty(ctx, 3, h.as_mut_ptr(), &mut n) != 0).then(|| super::net::hex(h))
    })
}
fn with<T>(pem: &[u8], f: impl FnOnce(*const c_void) -> Option<T>) -> Option<T> {
    unsafe {
        let mut der = vec![0u8; pem.len()];
        let mut n = der.len() as u32;
        if CryptStringToBinaryA(pem.as_ptr(), pem.len() as u32, 0, der.as_mut_ptr(), &mut n, null_mut(), null_mut()) == 0 {
            return None;
        }
        let ctx = CertCreateCertificateContext(1, der.as_ptr(), n);
        if ctx.is_null() {
            return None;
        }
        let r = f(ctx);
        CertFreeCertificateContext(ctx);
        r
    }
}
fn in_store(store: &str) -> bool {
    let Ok(text) = fs::read(file()) else { return false };
    with(&text, |ctx| unsafe {
        let s = CertOpenSystemStoreW(0, wide(store).as_ptr());
        if s.is_null() {
            return None;
        }
        let hit = CertFindCertificateInStore(s, 1, 0, 0x000d_0000, ctx, null());
        let found = !hit.is_null();
        if found {
            CertFreeCertificateContext(hit);
        }
        CertCloseStore(s, 0);
        Some(found)
    })
    .unwrap_or(false)
}
pub fn installed() -> bool {
    in_store("ROOT")
}
fn certutil(args: String) -> Res<()> {
    match os::elevated(&os::system32("certutil.exe"), &args)? {
        0 => Ok(()),
        n => Err(format!("Windows 没有完成证书操作（代码 {n}）")),
    }
}
/// 网页版用：只让专用的浏览器窗口认这份证书，不装进系统。返回公钥指纹。
pub fn pin() -> Res<String> {
    let mark = folder().join("spki.txt");
    if !file().is_file() || !mark.is_file() {
        super::runtime::make_ca()?;
    }
    let text = fs::read_to_string(mark).map_err(|_| "读不到证书指纹")?;
    Some(text.trim().to_string()).filter(|t| t.len() == 44).ok_or_else(|| "证书指纹不对".into())
}
pub fn made() -> bool {
    file().is_file() && folder().join("spki.txt").is_file()
}
/// 证书文件齐全、能读出来。
pub fn healthy() -> bool {
    let key = fs::read_to_string(folder().join("mitmproxy-ca.pem")).unwrap_or_default();
    thumbprint().is_some() && key.contains("PRIVATE KEY") && key.trim_end().ends_with("-----END CERTIFICATE-----") && pin().is_ok()
}
/// 装进过系统的指纹都记着，证书文件坏了也能把旧的移除。
fn marks() -> PathBuf {
    super::runtime::relay_data().join("ca-installed.txt")
}
/// 丢掉坏的证书，重新生成。旧证书装进过系统的先移除，不留没人管的信任。
pub fn renew() -> Res<()> {
    if folder().exists() {
        remove()?;
    }
    pin().map(|_| ())
}
pub fn install() -> Res<()> {
    pin()?;
    if installed() {
        return Ok(());
    }
    certutil(format!("-f -addstore Root \"{}\"", file().display()))?;
    if !installed() {
        return Err("证书没有装上，请重试".into());
    }
    let mut all = fs::read_to_string(marks()).unwrap_or_default();
    all += &format!("{}\n", thumbprint().unwrap_or_default());
    os::write(&marks(), all.as_bytes())
}
/// 从系统里移除并删掉私钥，下次使用会生成新的。
pub fn remove() -> Res<()> {
    if installed() {
        certutil(format!("-delstore Root {}", thumbprint().ok_or("读不到证书指纹")?))?;
        if installed() {
            return Err("证书没有移除，请重试".into());
        }
    } else if thumbprint().is_none() {
        // 文件坏了读不出指纹，按记录移除
        for t in fs::read_to_string(marks()).unwrap_or_default().lines().filter(|t| t.len() == 40) {
            let _ = certutil(format!("-delstore Root {t}"));
        }
    }
    let _ = fs::remove_file(marks());
    fs::remove_dir_all(folder()).or_else(|e| if e.kind() == std::io::ErrorKind::NotFound { Ok(()) } else { Err(format!("本机的证书文件删不掉：{e}")) })
}
