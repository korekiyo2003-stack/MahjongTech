//! Native preflight before creating any WebView2-backed window. No new crate requirements.
//! Both sources are embedded into the customer EXE. The child uses inbox Windows PowerShell only.
use std::{ffi::c_void,fs::{self,OpenOptions},io::Write,
          os::windows::{ffi::{OsStrExt,OsStringExt},fs::MetadataExt,process::CommandExt},
          path::{Path,PathBuf},process::{Command,Stdio},thread,
          time::{Duration,Instant,SystemTime,UNIX_EPOCH}};
const SCRIPT:&str=include_str!("webview2_bootstrap.ps1");
const LINK:&str="https://developer.microsoft.com/microsoft-edge/webview2/#download-section";
const TITLE:&str="麻将科技 · WebView2";
const CREATE_NO_WINDOW:u32=0x0800_0000;
const IDYES:i32=6;
const LOCAL_APP_DATA:[u32;4]=[0xf1b32785,0x4fcf6fba,0x8e7b559d,0x9170157f];

#[link(name="kernel32")]
extern "system" {
    fn GetSystemDirectoryW(buf:*mut u16,len:u32)->u32;
    fn MoveFileExW(from:*const u16,to:*const u16,flags:u32)->i32;
}
#[link(name="user32")]
extern "system" {
    fn MessageBoxW(hwnd:isize,body:*const u16,title:*const u16,flags:u32)->i32;
}
#[link(name="shell32")]
extern "system" {
    fn ShellExecuteW(hwnd:isize,op:*const u16,path:*const u16,args:*const u16,dir:*const u16,show:i32)->isize;
    fn SHGetKnownFolderPath(id:*const [u32;4],flags:u32,token:isize,out:*mut *mut u16)->i32;
}
#[link(name="ole32")]
extern "system" {fn CoTaskMemFree(p:*mut c_void);}
#[link(name="advapi32")]
extern "system" {
    fn RegGetValueW(root:isize,key:*const u16,name:*const u16,flags:u32,ty:*mut u32,
        data:*mut c_void,len:*mut u32)->i32;
}
fn wide(s:&str)->Vec<u16>{s.encode_utf16().chain(Some(0)).collect()}
fn popup(message:&str,flags:u32)->i32{
    unsafe {MessageBoxW(0,wide(message).as_ptr(),wide(TITLE).as_ptr(),flags)}
}
fn system_dir()->Option<PathBuf>{
    let mut buf=[0u16; 1024];
    let n=unsafe{GetSystemDirectoryW(buf.as_mut_ptr(),buf.len() as u32)} as usize;
    if n==0 || n>=buf.len(){return None}
    let path=PathBuf::from(std::ffi::OsString::from_wide(&buf[..n]));
    path.is_absolute().then_some(path)
}
fn runtime_version(s:&str)->bool{
    let mut count=0;
    let mut nonzero=false;
    for part in s.split('.') {
        if part.is_empty() || part.len()>9 || !part.bytes().all(|b|b.is_ascii_digit()){return false}
        count+=1;
        nonzero|=part.bytes().any(|b|b!=b'0');
    }
    count==4 && nonzero
}
fn evergreen_registered()->bool{
    const KEY:&str=r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}";
    let key=wide(KEY);let name=wide("pv");
    for (root,view) in [(0x8000_0001_u32 as i32 as isize,0),(0x8000_0002_u32 as i32 as isize,0x0002_0000)]{
        let mut b=[0u16;96];
        let mut n=192u32;
        let rc=unsafe{RegGetValueW(root,key.as_ptr(),name.as_ptr(),view|0x1000_0002,std::ptr::null_mut(),b.as_mut_ptr().cast(),&mut n)};
        if rc==0 && n>=2 && n<=192 && n%2==0 && b[n as usize/2-1]==0 {
            if String::from_utf16(&b[..n as usize/2-1]).is_ok_and(|s|runtime_version(&s)){return true}
        }
    }
    false
}
fn local_data()->Option<PathBuf>{
    let mut p=std::ptr::null_mut::<u16>();
    let rc=unsafe{SHGetKnownFolderPath(&LOCAL_APP_DATA,0,0,&mut p)};
    if rc<0 || p.is_null(){return None}
    let mut n=0;
    unsafe {
        while n<1024 && *p.add(n)!=0{n+=1}
        let s=std::ffi::OsString::from_wide(std::slice::from_raw_parts(p,n));
        CoTaskMemFree(p.cast());
        let path=PathBuf::from(s);
        (n<1024 && path.is_absolute()).then_some(path)
    }
}
fn normal_directory(path:&Path)->bool{
    fs::symlink_metadata(path).ok().is_some_and(|m|m.is_dir() && m.file_attributes()&0x400==0)
}
fn utc_ms()->u128{SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis()}
fn receipt(check:i32,first_native:bool,choice:&str,install:Option<i32>,reprobe:Option<bool>,result:&str){
    let Some(home)=local_data() else{return};
    if !home.ancestors().all(normal_directory){return}
    let dir=home.join("MahjongTech-WebView2-preflight");
    if !dir.exists() && fs::create_dir(&dir).is_err(){return}
    if !normal_directory(&dir){return}
    let final_path=dir.join("latest.json");
    if fs::symlink_metadata(&final_path).ok().is_some_and(|m|!m.is_file() || m.file_attributes()&0x400!=0){return}
    let tmp=dir.join(format!("receipt-{}-{}.tmp",std::process::id(),utc_ms()));
    let Ok(mut file)=OpenOptions::new().write(true).create_new(true).open(&tmp) else{return};
    let number=install.map_or_else(||"null".into(),|n|n.to_string());
    let reprobe=reprobe.map_or_else(||"null".into(),|b|b.to_string());
    // Inputs are static event names, booleans and numeric application/installer codes only.
    let body=format!("{{\"schema\":\"mahjongtech.webview2.preflight/1\",\"utc_ms\":{},\"registry_status\":{check},\"native_before\":{first_native},\"choice\":\"{choice}\",\"install_status\":{number},\"native_after\":{reprobe},\"result\":\"{result}\"}}\n",utc_ms());
    let saved=file.write_all(body.as_bytes()).and_then(|_|file.sync_all()).is_ok();
    drop(file);
    let from:Vec<u16>=tmp.as_os_str().encode_wide().chain(Some(0)).collect();
    let to:Vec<u16>=final_path.as_os_str().encode_wide().chain(Some(0)).collect();
    if !saved || unsafe{MoveFileExW(from.as_ptr(),to.as_ptr(),0x0000_0009)}==0{
        let _=fs::remove_file(&tmp);
    }
}
fn command_line(mode:&str)->String{
    // No external text enters this command; it is compiled from the two source files.
    format!("& {{\n{SCRIPT}\n}} -Mode {mode}")
}
enum Mode{Check,Install}
fn ps_code(mode:Mode)->i32{
    let (mode, cap)=match mode { Mode::Check=>("Check",Duration::from_secs(8)),
        Mode::Install=>("Install",Duration::from_secs(1320))};
    let Some(dir)=system_dir() else{return 34};
    let ps=dir.join("WindowsPowerShell").join("v1.0").join("powershell.exe");
    if !ps.is_file(){return 34}
    let command=command_line(mode);
    if command.encode_utf16().count()>24_000{return 34}
    let Ok(mut child)=Command::new(ps)
        .current_dir(dir).args(["-NoLogo","-NoProfile","-NonInteractive","-Command"])
        .env_remove("PSModulePath")
        .arg(command)
        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW).spawn() else{return 34};
    let start=Instant::now();
    loop{
        match child.try_wait(){
            Ok(Some(s))=>return s.code().unwrap_or(34),
            Ok(None) if start.elapsed()<cap=>thread::sleep(Duration::from_millis(100)),
            Ok(None)=>{ let _=child.kill(); let _=child.wait(); return 35;}
            _=>return 34,
        }
    }
}
#[derive(Copy,Clone,Debug,Eq,PartialEq)]
enum State{Ready,Offer,Manual(i32)}
fn first(code:i32,runtime_loadable:bool)->State{
    match (code,runtime_loadable){(0,true)=>State::Ready,(10,_)=>State::Offer,(0,false)=>State::Manual(21),
        (n,_)=>State::Manual(n)}
}
fn after_attempt(code:i32,runtime_loadable:bool)->State{
    match (code,runtime_loadable){(0|36,true)=>State::Ready,(0|36,false)=>State::Manual(21),(n,_)=>State::Manual(n)}
}
fn reason(code:i32)->&'static str{
    match code {
        10=>"WebView2 尚未安装。", 12=>"当前程序可能使用了管理员权限，已跳过应用内安装。",
        13=>"检测到机构的 Edge 更新策略，请使用管理员提供的安装方式。",
        14=>"检测到系统级 Edge 更新器。微软安装器可能改用整机安装，因此不在应用内继续。",
        21=>"系统记录中有 WebView2，但程序未能加载。请在微软官网下载或修复 Evergreen Runtime。",
        30=>"无法从微软官方地址完成受信任的 HTTPS 下载。请检查网络，或在浏览器中使用官方独立安装包。",
        31=>"微软代码签名或证书链未通过检查。未运行安装器。",
        32=>"微软安装器没能启动。",
        33=>"安装器已结束，但未找到有效的 WebView2。请按微软说明修复。",
        35=>"没能在时限内确认安装结果。微软更新进程可能仍在处理；请稍后确认，不要重复点击。",
        37=>"微软安装器没有装完。请检查网络，或到微软官网手动安装。",
        _=>"无法确认系统或安装条件。未尝试提升权限。",
    }
}
fn manual(code:i32)->bool{
    let message=format!("{}\n\n是否打开微软官方网站？\n选择 Evergreen Runtime；断网设备可在联网电脑下载 Standalone Installer。\n完成后请重新双击本程序。\n\n{LINK}",reason(code));
    if popup(&message,0x0000_0134)==IDYES{
        let rc=unsafe {ShellExecuteW(0,wide("open").as_ptr(),wide(LINK).as_ptr(),std::ptr::null(),std::ptr::null(),1)};
        if rc<=32{ popup(&format!("无法打开浏览器。请复制到浏览器：\n{LINK}"),0x30); }
    }
    false
}
// The platform function is provided by native_startup; this module can be unit-tested without Tauri.
pub(crate) fn ensure_runtime(probe:impl Fn()->bool)->bool{
    let native=probe();
    if native && evergreen_registered(){
        receipt(0,true,"not_offered",None,None,"runtime_present");
        return true
    }
    let check=ps_code(Mode::Check);
    let state=first(check,native);
    match state{
        State::Ready=>{receipt(check,native,"not_offered",None,None,"runtime_present");true},
        State::Manual(code)=>{receipt(check,native,"not_offered",None,None,"manual_fallback");manual(code)},
        State::Offer=>{
            let body="本机未检测到 Microsoft Edge WebView2 Runtime。\n这是显示界面要用的微软组件，约 150 MB，只需装一次。\n\n选「是」：现在从微软官网下载并安装，会显示微软自己的进度窗口，装完点关闭，软件会接着打开。\n选「否」：打开微软官网，自己下载安装。";
            receipt(check,native,"pending",None,None,"offered");
            if popup(body,0x0000_0034)!=IDYES {
                receipt(check,native,"declined",None,None,"manual_fallback");return manual(10)
            }
            receipt(check,native,"accepted",None,None,"inspection_or_install_pending");
            let status=ps_code(Mode::Install);
            let again=probe();
            match after_attempt(status,again){
                State::Ready=>{
                    let outcome=if status==36{"downloaded_verified_installed_reprobe_positive"}else{"runtime_appeared_before_install"};
                    receipt(check,native,"accepted",Some(status),Some(again),outcome);
                    true
                },
                State::Manual(code)=>{receipt(check,native,"accepted",Some(status),Some(again),"manual_fallback");manual(code)},
                _=>false,
            }
        },
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn check_states(){
        assert_eq!(first(0,true),State::Ready);
        assert_eq!(first(0,false),State::Manual(21));
        assert_eq!(first(10,false),State::Offer);
        for n in [12,13,14,30,31,32,33,34,35]{assert_eq!(first(n,true),State::Manual(n))}
    }
    #[test]fn runtime_registry_encoding(){
        assert!(runtime_version("158.0.4370.61"));
        assert!(!runtime_version("0.0.0.0"));
        assert!(!runtime_version("158.0.4370.61 canary"));
        assert!(!runtime_version("1.0.0"));
    }
    #[test]fn require_positive_native_reprobe(){
        assert_eq!(after_attempt(0,true),State::Ready);
        assert_eq!(after_attempt(36,true),State::Ready);
        assert_eq!(after_attempt(0,false),State::Manual(21));
        assert_eq!(after_attempt(31,true),State::Manual(31));
    }
    #[test]fn inbox_command_fixed_below_win32_limit(){
        let c=command_line("Check");
        assert!(c.starts_with("& {") && c.ends_with("} -Mode Check"));
        assert!(c.encode_utf16().count()<24_000);
    }
}
