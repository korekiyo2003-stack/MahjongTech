//! The web UI cannot explain a missing WebView2 runtime: report through USER32 first.
/// 窗口标题。控制台的标题多「 · 控制台」，按整串找窗口时不会认错。
pub(super) const TITLE:&str="Q群592911491";
#[link(name = "user32")]
extern "system" {
    fn MessageBoxW(owner:isize, body:*const u16, title:*const u16, flags:u32)->i32;
    fn FindWindowW(class:*const u16, title:*const u16)->isize;
    fn ShowWindow(window:isize, command:i32)->i32;
    fn SetForegroundWindow(window:isize)->i32;
}
#[link(name = "kernel32")]
extern "system" { fn CreateMutexW(security:*const u8, owner:i32, name:*const u16)->isize; }
fn wide(s:&str)->Vec<u16>{s.encode_utf16().chain(Some(0)).collect()}

/// 已经开着一个时，把它显示到前面，这次不再打开。
fn already_open()->bool{
    let (name,title)=(wide("Local\\MahjongTech.Consumer"),wide(TITLE));
    unsafe{
        // 句柄留到进程结束，由系统释放。
        if CreateMutexW(std::ptr::null(),0,name.as_ptr())==0||
            std::io::Error::last_os_error().raw_os_error()!=Some(183){return false}
        let window=FindWindowW(std::ptr::null(),title.as_ptr());
        if window!=0{ShowWindow(window,9);SetForegroundWindow(window);}
    }
    true
}
pub(super) fn fail(missing:bool)->!{
    let message=if missing {
        "Microsoft Edge WebView2 Runtime 无法使用。\n请从 Microsoft 官方网站安装或修复 Evergreen x64 运行时，再重新打开本程序。\n\nWebView2 を利用できません。Microsoft 公式サイトで Evergreen x64 をインストールまたは修復し、再起動してください。\n\nhttps://developer.microsoft.com/microsoft-edge/webview2/"
    }else{
        "无法打开消费端窗口。请确认 Windows 账户的本地数据目录可写，且 WebView2 可用，再重新打开程序。\n\nウィンドウを開けませんでした。ローカル保存先の書き込み権限と WebView2 を確認し、再起動してください。"
    };
    let (text,title)=(wide(message),wide(concat!("麻将科技 · ",env!("CARGO_PKG_VERSION"))));
    // Both UTF-16 buffers are terminated and live through the blocking call.
    unsafe{MessageBoxW(0,text.as_ptr(),title.as_ptr(),0x10);}
    std::process::exit(if missing{20}else{21});
}
static NO_GPU:std::sync::atomic::AtomicBool=std::sync::atomic::AtomicBool::new(false);
/// 界面内核的启动参数。前两项是 Tauri 的默认值；不走环境变量，管理员身份运行时系统不认那个。
pub(super) fn browser_args()->String{
    let gpu=if NO_GPU.load(std::sync::atomic::Ordering::SeqCst){" --disable-gpu"}else{""};
    format!("--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection --autoplay-policy=no-user-gesture-required{gpu}")
}
/// 上次打开后界面一直没起来的次数。界面第一次和后端说话时清零。
fn mark()->std::path::PathBuf{super::os::home().join("open.txt")}
pub(super) fn opened(){
    super::update::opened();
    let _=std::fs::remove_file(mark());
    let old=super::os::home().join("webview.old");
    if old.is_dir(){super::os::clear(&old);}
}
/// 连续打不开时自己换办法：第二次起清掉界面缓存，第三次起关掉显卡加速。
fn rescue(){
    let n:u32=std::fs::read_to_string(mark()).ok().and_then(|t|t.trim().parse().ok()).unwrap_or(0);
    if n>=2{
        let web=super::os::home().join("webview");
        let _=std::fs::remove_dir_all(web.with_extension("old"));
        let _=std::fs::rename(&web,web.with_extension("old"));
        super::runtime::log("crash.log",&format!("{} | 连续 {n} 次没有打开界面，已重置界面缓存",super::os::now_ms()));
    }
    if n>=3{
        NO_GPU.store(true,std::sync::atomic::Ordering::SeqCst);
    }
    let _=super::os::write(&mark(),(n+1).to_string().as_bytes());
}
pub(super) fn run(){
    std::panic::set_hook(Box::new(|e|super::runtime::log("crash.log",&format!("{} | {} | {e}",super::os::now_ms(),env!("CARGO_PKG_VERSION")))));
    let args:Vec<String>=std::env::args().collect();
    if args.get(1).is_some_and(|a|a=="--guard"){return super::update::guard(&args[2..])}
    // 换安装位置后重新打开：先等上一个退出，文件才不被占用
    if let Some(pid)=args.iter().position(|a|a=="--after").and_then(|i|args.get(i+1)).and_then(|p|p.parse().ok()){
        super::os::wait_exit(pid,20_000);
        std::thread::sleep(std::time::Duration::from_millis(800));
    }
    if already_open(){return}
    if !super::webview2_preflight::ensure_runtime(||matches!(tauri::webview_version(),Ok(v) if !v.trim().is_empty())){
        std::process::exit(20);
    }
    super::place::settle();
    // 上次已经下载好的新版，趁现在没在用换上
    if super::update::settle(){return}
    rescue();
    if let Err(e)=super::menu::apply(super::settings::get().start_menu){super::runtime::log("chain.log",&format!("{} | 开始菜单 | {e}",super::os::now_ms()))}
    super::launch();
}
