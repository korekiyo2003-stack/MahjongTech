//! QQ 号登录。名单在云端，由发行方增删；本机只记住 QQ 号和一个随机设备编号。
//! 登录、重新打开、续期都是同一个请求，服务器的答复带签名和本次随机数，不能伪造或重放。
//! 有效期按本机单调时钟计算，不比对系统时间，所以客户电脑时间不准也能登录。
use super::platform_api::*;
use serde::{Deserialize,Serialize};
use sha2::{Digest,Sha256};
use std::{fs,path::PathBuf,ptr::{null,null_mut},sync::Mutex,time::{Duration,Instant}};

/// 登录服务地址，一行一个，按顺序尝试。换域名或加备用域名只改这个文件。
pub(super) const HOSTS:&str=include_str!("login_hosts.txt");
/// 服务器的签名公钥（CNG 的 ECS1 格式），由 cloud/deploy.mjs 写入，和地址无关。
static KEY:&[u8;72]=include_bytes!("login_key.bin");

type Check<T>=Result<T,&'static str>;

#[derive(Serialize)]
pub(super) struct View{
    /// in = 已登录；wait = 登录过但连不上服务器，有效期已到；out = 未登录
    pub(super) state:&'static str,
    reason:&'static str,
    qq:String,
    /// 多少秒后该续期、本次登录还剩多少秒
    beat:u64,
    left:u64,
}
fn out(reason:&'static str,qq:&str)->View{View{state:"out",reason,qq:qq.into(),beat:0,left:0}}

struct Session{qq:String,subject:String,key:String,since:Instant,lease:u64,beat:u64}
impl Session{
    fn left(&self)->u64{self.lease.saturating_sub(self.since.elapsed().as_secs())}
    fn view(&self,reason:&'static str)->View{
        let left=self.left();
        View{state:if left>0{"in"}else{"wait"},reason,qq:self.qq.clone(),beat:self.beat,left}
    }
}
/// epoch 在退出或换人时加一，之前还没回来的请求随之作废。
struct Gate{epoch:u64,session:Option<Session>}
static GATE:Mutex<Gate>=Mutex::new(Gate{epoch:0,session:None});

/// 其他命令执行前先确认仍在登录状态。
pub(super) fn active()->bool{
    GATE.lock().is_ok_and(|g|g.session.as_ref().is_some_and(|s|s.left()>0))
}
/// 解开随附脚本的钥匙。只在登录后由服务器发来，只放在内存里。
pub(super) fn key()->Option<[u8;32]>{
    let g=GATE.lock().ok()?;
    let k=&g.session.as_ref()?.key;
    let mut out=[0u8;32];
    (hex(k,64)&&out.iter_mut().enumerate().all(|(i,b)|u8::from_str_radix(&k[i*2..i*2+2],16).map(|v|*b=v).is_ok())).then_some(out)
}
fn lock(){
    if let Ok(mut gate)=GATE.lock(){gate.epoch+=1;gate.session=None;}
}

/// op：enter 用输入的 QQ 登录；resume 用上次的 QQ 登录；beat 续期；leave 退出。
pub(super) fn perform(op:&str,qq:&str)->View{
    if op=="leave"{
        lock();
        save(&Saved{qq:String::new(),..load()});
        return out("","")
    }
    let mut saved=load();
    let (epoch,current)=match GATE.lock(){
        Ok(gate)=>(gate.epoch,gate.session.as_ref().map(|s|s.qq.clone())),
        Err(_)=>return out("service",""),
    };
    let qq=match op{
        "enter"=>qq.trim().to_owned(),
        "resume"=>saved.qq.clone(),
        "beat"=>current.unwrap_or_default(),
        _=>return out("input",""),
    };
    if qq.is_empty()&&op!="enter"{return out("","")}
    if !valid_qq(&qq){return out("input",&qq)}
    if !hex(&saved.device,32){
        let Ok(device)=super::os::token()else{return out("service",&qq)};
        saved.device=device;
    }
    // 登录前就记下来：还没开通的人，等发行方添加后重新打开就能直接进。
    if saved.qq!=qq{saved.qq=qq.clone();save(&saved);}

    let since=Instant::now();
    let reply=query(&qq,&saved.device);
    let Ok(mut gate)=GATE.lock()else{return out("service",&qq)};
    if gate.epoch!=epoch{
        return gate.session.as_ref().map_or_else(||out("",""),|s|s.view(""))
    }
    match reply{
        Ok(r) if r.status=="ok"=>{
            if !gate.session.as_ref().is_some_and(|s|s.subject==r.subject){gate.epoch+=1;}
            let session=Session{qq,subject:r.subject,key:r.key,since,lease:r.lease,beat:r.beat};
            let view=session.view("");
            gate.session=Some(session);
            view
        }
        // 只有服务器签过名的答复才能让人退出。
        Ok(r)=>{
            gate.epoch+=1;gate.session=None;
            out(match r.status.as_str(){"unknown"=>"unknown","disabled"=>"disabled","locked"=>"locked","devices"=>"devices","outdated"=>"outdated",_=>"service"},&qq)
        }
        // 断网不退出，在有效期内继续用；到期后界面停住并自动重连。
        Err(reason)=>match gate.session.as_ref(){
            Some(s) if op=="beat"=>s.view(reason),
            _=>out(reason,&qq),
        },
    }
}

fn valid_qq(s:&str)->bool{(5..=12).contains(&s.len())&&s.bytes().all(|b|b.is_ascii_digit())&&!s.starts_with('0')}
fn hex(s:&str,len:usize)->bool{s.len()==len&&s.bytes().all(|b|matches!(b,b'0'..=b'9'|b'a'..=b'f'))}

// ---- 本机记录：%LOCALAPPDATA%\MahjongTech\Consumer\login.json ----
#[derive(Serialize,Deserialize,Default)]
#[serde(default)]
struct Saved{qq:String,device:String}
fn home()->Option<PathBuf>{
    Some(super::os::home())
}
fn load()->Saved{
    home().and_then(|d|fs::read(d.join("login.json")).ok())
        .and_then(|b|serde_json::from_slice(&b).ok()).unwrap_or_default()
}
/// 写不进去时只是下次要重新输入 QQ 号，不妨碍这次登录。
fn save(saved:&Saved){
    let (Some(dir),Ok(text))=(home(),serde_json::to_vec(saved))else{return};
    let part=dir.join("login.json.part");
    let _=fs::create_dir_all(&dir).and_then(|_|fs::write(&part,text)).and_then(|_|fs::rename(&part,dir.join("login.json")));
}

// ---- 和登录服务通信 ----
#[derive(Deserialize)]
struct Reply{
    nonce:String,device:String,qq:String,status:String,
    #[serde(default)] subject:String,
    #[serde(default)] key:String,
    #[serde(default)] lease:u64,
    #[serde(default)] beat:u64,
}
#[derive(Deserialize)]
struct Envelope{body:String,signature:String}

fn query(qq:&str,device:&str)->Check<Reply>{
    let nonce=super::os::token().map_err(|_|"service")?;
    let ask=serde_json::json!({"qq":qq,"device":device,"nonce":nonce,"version":env!("CARGO_PKG_VERSION")}).to_string();
    let start=Instant::now();
    let mut last="offline";
    for host in HOSTS.split_whitespace(){
        // 4：跟随 Windows 的代理设置，开着代理软件也能连。1：直连，代理设置失效时兜底。
        for access in [4,1]{
            if start.elapsed()>Duration::from_secs(20){return Err(last)}
            match post(host,access,ask.as_bytes()).and_then(|raw|open(&raw,&nonce,device,qq)){
                Ok(reply)=>return Ok(reply),
                Err(reason)=>last=reason,
            }
        }
    }
    Err(last)
}
fn open(raw:&[u8],nonce:&str,device:&str,qq:&str)->Check<Reply>{
    let letter:Envelope=serde_json::from_slice(raw).map_err(|_|"service")?;
    if !verify(&letter.body,&letter.signature){return Err("service")}
    let r:Reply=serde_json::from_str(&letter.body).map_err(|_|"service")?;
    if r.nonce!=nonce||r.device!=device||r.qq!=qq{return Err("service")}
    if r.status=="ok"&&(!hex(&r.subject,64)||!hex(&r.key,64)||!(60..=86_400).contains(&r.lease)||r.beat<30||r.beat>=r.lease){return Err("service")}
    Ok(r)
}

#[link(name="bcrypt")]
extern "system"{
    fn BCryptOpenAlgorithmProvider(a:*mut isize,n:*const u16,provider:*const u16,flags:u32)->i32;
    fn BCryptImportKeyPair(a:isize,b:isize,kind:*const u16,k:*mut isize,buf:*const u8,len:u32,flags:u32)->i32;
    fn BCryptVerifySignature(k:isize,pad:isize,h:*const u8,hn:u32,s:*const u8,sn:u32,flags:u32)->i32;
    fn BCryptDestroyKey(k:isize)->i32;
    fn BCryptCloseAlgorithmProvider(a:isize,flags:u32)->i32;
}
fn wide(s:&str)->Vec<u16>{s.encode_utf16().chain([0]).collect()}
/// 校验云端的其他内容（公告、新闻）。签名是 128 位十六进制。
pub(super) fn verify(body:&str,signature:&str)->bool{
    let mut mark=[0u8;64];
    hex(signature,128)&&mark.iter_mut().enumerate().all(|(i,b)|u8::from_str_radix(&signature[i*2..i*2+2],16).map(|v|*b=v).is_ok())
        &&signed(body.as_bytes(),&mark)
}
pub(super) fn signed(body:&[u8],signature:&[u8;64])->bool{
    let h=Sha256::digest(body);
    let (mut a,mut k)=(0isize,0isize);
    unsafe{
        if BCryptOpenAlgorithmProvider(&mut a,wide("ECDSA_P256").as_ptr(),null(),0)!=0{return false}
        let mut ok=false;
        if BCryptImportKeyPair(a,0,wide("ECCPUBLICBLOB").as_ptr(),&mut k,KEY.as_ptr(),72,0)==0{
            ok=BCryptVerifySignature(k,0,h.as_ptr(),32,signature.as_ptr(),64,0)==0;
            BCryptDestroyKey(k);
        }
        BCryptCloseAlgorithmProvider(a,0);
        ok
    }
}

struct Http(Internet);
impl Drop for Http{fn drop(&mut self){unsafe{WinHttpCloseHandle(self.0);}}}
impl Http{fn new(h:Internet)->Check<Self>{if h.is_null(){Err(failure())}else{Ok(Self(h))}}}
fn failure()->&'static str{
    match std::io::Error::last_os_error().raw_os_error(){
        Some(12175|12037|12038|12045|12057|12169|12170|12179)=>"tls",
        _=>"offline",
    }
}
fn post(host:&str,access:u32,data:&[u8])->Check<Vec<u8>>{
    const LIMIT:usize=8192;
    unsafe{
        let session=Http::new(WinHttpOpen(wide(concat!("MahjongTech-Consumer/",env!("CARGO_PKG_VERSION"))).as_ptr(),access,null(),null(),0))?;
        WinHttpSetTimeouts(session.0,5000,6000,8000,10_000);
        let conn=Http::new(WinHttpConnect(session.0,wide(host).as_ptr(),443,0))?;
        // 0x00800000：只走 HTTPS，证书由 Windows 校验
        let request=Http::new(WinHttpOpenRequest(conn.0,wide("POST").as_ptr(),wide("/v1/login").as_ptr(),null(),null(),null(),0x0080_0000))?;
        // 不带 cookie、不跟随跳转
        if WinHttpSetOption(request.0,63,&3,4)==0{return Err("service")}
        let headers=wide("Content-Type: application/json\r\n");
        if WinHttpSendRequest(request.0,headers.as_ptr(),(headers.len()-1)as u32,data.as_ptr(),data.len()as u32,data.len()as u32,0)==0||
            WinHttpReceiveResponse(request.0,null_mut())==0{return Err(failure())}
        let (mut status,mut size)=(0u32,4u32);
        if WinHttpQueryHeaders(request.0,0x2000_0000|19,null(),&mut status,&mut size,null_mut())==0{return Err(failure())}
        if status!=200{return Err("service")}
        let mut buf=vec![0u8;LIMIT];
        let mut n=0;
        loop{
            if n==LIMIT{return Err("service")}
            let mut got=0u32;
            if WinHttpReadData(request.0,buf[n..].as_mut_ptr(),(LIMIT-n)as u32,&mut got)==0{return Err(failure())}
            if got==0{buf.truncate(n);return Ok(buf)}
            n+=got as usize;
        }
    }
}

#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn qq_format(){
        for s in ["10001","123456789012"]{assert!(valid_qq(s),"{s}")}
        for s in ["","1234","01234","1234567890123","12a45","１２３４５"]{assert!(!valid_qq(s),"{s}")}
    }
    /// 连真实服务：cargo test -- --ignored
    #[test]
    #[ignore]
    fn live_reply_cannot_be_changed(){
        let (nonce,device)=("0".repeat(32),"1".repeat(32));
        let ask=format!(r#"{{"qq":"10000","device":"{device}","nonce":"{nonce}","version":"test"}}"#);
        let host=HOSTS.split_whitespace().next().unwrap();
        let raw=post(host,4,ask.as_bytes()).unwrap();
        assert_eq!(open(&raw,&nonce,&device,"10000").ok().unwrap().status,"unknown");
        assert!(open(&raw,&"2".repeat(32),&device,"10000").is_err(),"别的随机数");
        assert!(open(&raw,&nonce,&device,"10001").is_err(),"别的 QQ");
        let forged=String::from_utf8(raw).unwrap().replace("unknown","ok");
        assert!(open(forged.as_bytes(),&nonce,&device,"10000").is_err(),"改过的答复");
    }
}
