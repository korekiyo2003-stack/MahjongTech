//! Windows x64 synchronous imports shared by all retail modules.
//! Typed buffers below are restricted to DWORD options, numeric response
//! headers and raw byte bodies. An HINTERNET is a pointer, never a file handle.
use std::ffi::c_void;
pub(super) type Internet = *mut c_void;
#[link(name="shell32")]
extern "system" {
    pub(super) fn SHGetKnownFolderPath(key:*const [u32;4],flags:u32,token:isize,out:*mut *mut u16)->i32;
}
#[link(name="ole32")]
extern "system" { pub(super) fn CoTaskMemFree(ptr:*mut c_void); }
#[link(name="winhttp")]
extern "system" {
    pub(super) fn WinHttpOpen(agent:*const u16,mode:u32,proxy:*const u16,bypass:*const u16,flags:u32)->Internet;
    pub(super) fn WinHttpSetTimeouts(h:Internet,resolve:i32,connect:i32,send:i32,receive:i32)->i32;
    pub(super) fn WinHttpSetOption(h:Internet,k:u32,v:*const u32,n:u32)->i32;
    pub(super) fn WinHttpConnect(h:Internet,host:*const u16,port:u16,reserved:u32)->Internet;
    pub(super) fn WinHttpOpenRequest(h:Internet,method:*const u16,path:*const u16,version:*const u16,referer:*const u16,accept:*const *const u16,flags:u32)->Internet;
    pub(super) fn WinHttpSendRequest(h:Internet,headers:*const u16,length:u32,body:*const u8,size:u32,total:u32,context:usize)->i32;
    pub(super) fn WinHttpReceiveResponse(h:Internet,reserved:*mut u8)->i32;
    pub(super) fn WinHttpQueryHeaders(h:Internet,level:u32,key:*const u16,out:*mut u32,len:*mut u32,index:*mut u32)->i32;
    pub(super) fn WinHttpReadData(h:Internet,buf:*mut u8,size:u32,read:*mut u32)->i32;
    pub(super) fn WinHttpCloseHandle(h:Internet)->i32;
}
