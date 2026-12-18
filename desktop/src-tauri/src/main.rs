#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
//! 麻将科技消费端。除了登录和公告，其他命令都要求已登录。
mod cert;
mod chain;
mod env_center;
mod feed;
mod game;
mod hud_window;
mod login;
mod menu;
mod net;
mod os;
mod place;
mod platform_api;
mod repair;
mod routes;
mod runtime;
mod settings;
mod startup;
mod study;
mod tray;
mod update;
mod webview2_preflight;

use os::Res;
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent};

fn main() {
    startup::run()
}

/// 会阻塞的活放到线程池里做。
async fn work<T: Send + 'static>(f: impl FnOnce() -> Res<T> + Send + 'static) -> Res<T> {
    tauri::async_runtime::spawn_blocking(f).await.map_err(|_| "内部错误，请重试".to_string())?
}

#[tauri::command]
async fn login(op: String, qq: String) -> Res<login::View> {
    startup::opened();
    work(move || {
        let v = login::perform(&op, &qq);
        // 退出登录或账号被停用，中继也跟着停
        if v.state == "out" {
            if chain::relay_running() {
                chain::stop();
            }
            runtime::close_scripts();
        } else if v.state == "in" && op != "beat" {
            std::thread::spawn(runtime::open_scripts);
        }
        Ok(v)
    })
    .await
}
#[tauri::command]
async fn board(app: AppHandle, fresh: bool) -> Res<Value> {
    work(move || {
        let v = feed::board(fresh)?;
        let _ = app.emit("update", update::state());
        Ok(v)
    })
    .await
}
#[tauri::command]
async fn picture(sha: String) -> Res<String> {
    work(move || feed::picture(&sha)).await
}
#[tauri::command]
async fn route(mode: Option<String>) -> Res<Value> {
    work(move || routes::handle(mode)).await
}
#[tauri::command]
async fn open_link(target: String) -> Res<()> {
    work(move || os::open(&target)).await
}

#[tauri::command]
async fn snapshot() -> Res<Value> {
    work(|| Ok(json!({"settings": settings::get(), "chain": chain::chain(), "status": chain::status(), "runtime": runtime::state(),
        "models": feed::models(), "version": env!("CARGO_PKG_VERSION")}))).await
}
#[tauri::command]
async fn refresh() -> Res<Value> {
    work(|| Ok(chain::status())).await
}
#[tauri::command]
async fn save(change: Value) -> Res<settings::Settings> {
    work(move || settings::patch(change)).await
}
#[tauri::command]
fn run(app: AppHandle, op: String, step: Option<String>) -> Res<()> {
    chain::run(app, &op, step.as_deref())
}
#[tauri::command]
async fn read_log(service: String, lines: usize) -> Res<Value> {
    work(move || Ok(chain::read_log(&service, lines.min(2000)))).await
}
/// op：check 检查；fix 补齐缺的；all 全部重装；stop 取消下载；tables 更新皮肤数据；cert / uncert 证书
#[tauri::command]
async fn environment(app: AppHandle, op: String) -> Res<Value> {
    work(move || {
        match op.as_str() {
            "check" => {}
            "fix" => chain::install(&app, false, |_| ())?,
            "all" => {
                chain::stop();
                chain::install(&app, true, |_| ())?
            }
            "stop" => runtime::cancel(),
            "tables" => return runtime::update_tables(),
            "cert" => cert::install()?,
            "uncert" => {
                chain::stop();
                cert::remove()?
            }
            _ => return Err("不支持这个操作".into()),
        }
        let _ = app.emit("status", chain::status());
        Ok(runtime::state())
    })
    .await
}
/// 安装位置。op：pick 选文件夹并给出说明；plan 用填写的位置；move 搬过去并重新打开；forget 改回默认
#[tauri::command]
async fn place(app: AppHandle, window: WebviewWindow, op: String, path: Option<String>) -> Res<Value> {
    let owner = window.hwnd().map_or(0, |h| h.0 as isize);
    work(move || {
        let path = path.unwrap_or_default();
        match op.as_str() {
            "pick" => os::pick_folder(owner, "选择安装位置，会在里面新建 MahjongTech 文件夹").map_or(Ok(Value::Null), |p| place::plan(&p.to_string_lossy())),
            "plan" => place::plan(&path),
            "move" => place::relocate(&app, &path).map(|_| Value::Null),
            "forget" => place::forget(&app).map(|_| Value::Null),
            _ => Err("不支持这个操作".into()),
        }
    })
    .await
}
/// op：run 一键恢复；last 上次结果；report 生成诊断文件并打开所在文件夹
#[tauri::command]
async fn recover(app: AppHandle, op: String) -> Res<Value> {
    work(move || match op.as_str() {
        "run" => repair::run(&app),
        "last" => Ok(repair::state()),
        "report" => repair::report(&app.package_info().version.to_string()).map(Value::String),
        _ => Err("不支持这个操作".into()),
    })
    .await
}
/// 软件更新。op：state 现在的情况；check 问一次服务器；get 下载；apply 换上并重新打开；file 用本机的程序文件更新
#[tauri::command]
async fn update(app: AppHandle, window: WebviewWindow, op: String) -> Res<Value> {
    let owner = window.hwnd().map_or(0, |h| h.0 as isize);
    work(move || update::handle(&app, owner, &op)).await
}
/// op：scan 自动查找；pick 手动选择；set 保存一个位置；launch 启动
#[tauri::command]
async fn game(window: WebviewWindow, op: String, path: Option<String>) -> Res<Value> {
    let owner = window.hwnd().map_or(0, |h| h.0 as isize);
    work(move || {
        let keep = |p: &str| {
            game::check(p)?;
            Ok(json!(settings::patch(json!({"game": p, "web": false}))?))
        };
        match op.as_str() {
            "scan" => Ok(game::scan()),
            "pick" => match os::pick(owner, "选择雀魂客户端", &format!("雀魂客户端|{}", game::EXE), false).first() {
                Some(p) => keep(&p.to_string_lossy()),
                None => Ok(Value::Null),
            },
            "set" => keep(&path.unwrap_or_default()),
            _ => Err("不支持这个操作".into()),
        }
    })
    .await
}
#[tauri::command]
async fn model(app: AppHandle, op: String, id: String) -> Res<Value> {
    work(move || match op.as_str() {
        "get" => {
            study::cancelled(); // 清掉上一次留下的取消
            let last = std::sync::atomic::AtomicU64::new(0);
            feed::model_get(&id, &|done, total| {
                let now = os::now_ms();
                if done == total || now > last.load(std::sync::atomic::Ordering::Relaxed) + 200 {
                    last.store(now, std::sync::atomic::Ordering::Relaxed);
                    let _ = app.emit("model", json!({"id": id, "done": done, "total": total}));
                }
                !study::cancelled()
            })
        }
        "drop" => feed::model_drop(&id),
        _ => Err("不支持这个操作".into()),
    })
    .await
}
/// 牌谱：list / stats / strategy / analyze / import / drop / stop
#[tauri::command]
async fn replay(app: AppHandle, window: WebviewWindow, op: String, file: Option<String>, seat: Option<u8>, force: Option<bool>, texts: Option<Vec<(String, String)>>) -> Res<Value> {
    let owner = window.hwnd().map_or(0, |h| h.0 as isize);
    work(move || study::handle(&app, owner, &op, file, seat.unwrap_or(0).min(3), force.unwrap_or(false), texts)).await
}
#[tauri::command]
async fn open_hud(app: AppHandle) -> Res<Value> {
    work(move || tray::open_hud(&app, false)).await
}
#[tauri::command]
async fn restart_hud(app: AppHandle) -> Res<Value> {
    work(move || tray::restart_hud(&app)).await
}
#[tauri::command]
async fn close_hud(app: AppHandle) -> Res<bool> {
    work(move || Ok(tray::close_hud(&app))).await
}
#[tauri::command]
async fn hud_state(app: AppHandle) -> Res<Value> {
    work(move || Ok(tray::hud_state_with_app(Some(&app)))).await
}
#[tauri::command]
async fn hud_overlay_op(app: AppHandle, window: WebviewWindow, op: String, value: Option<Value>) -> Res<Value> {
    let val = value.unwrap_or(Value::Null);
    match op.as_str() {
        "start_drag" | "end_drag" | "get_state" | "set_opacity" | "set_topmost"
        | "hover_interactive" | "set_interactive_rects" | "popup_open" => {
            hud_window::op(&app, &window, &op, val)
        }
        _ => work(move || hud_window::op(&app, &window, &op, val)).await,
    }
}
#[tauri::command]
async fn env_center_scan(app: AppHandle, deep: Option<bool>) -> Res<Value> {
    work(move || Ok(env_center::scan(Some(&app), deep.unwrap_or(false)))).await
}
#[tauri::command]
async fn env_center_action(app: AppHandle, op: String, target: Option<String>) -> Res<Value> {
    work(move || env_center::action(&app, &op, target.as_deref())).await
}
#[tauri::command]
async fn env_center_launch(app: AppHandle) -> Res<Value> {
    work(move || env_center::launch_and_verify(&app)).await
}
#[tauri::command]
async fn hud_prefs_load() -> Res<Value> {
    work(tray::hud_prefs_load).await
}
#[tauri::command]
async fn hud_prefs_save(patch: Value) -> Res<Value> {
    work(move || tray::hud_prefs_save(patch)).await
}
/// 关窗口的去处由界面决定后回到这里。
#[tauri::command]
fn leave(app: AppHandle, how: String) {
    match (how.as_str(), app.get_webview_window("main")) {
        ("minimize", Some(w)) => drop(w.hide()),
        _ => tray::quit_all(&app),
    }
}

// 恢复、诊断、线路切换、更新、环境中心基础检查和悬浮窗原生壳操作不用二次鉴权
const OPEN_TO_ALL: [&str; 11] = ["update", "login", "board", "picture", "open_link", "leave", "recover", "route", "env_center_scan", "env_center_action", "hud_overlay_op"];

pub fn launch() {
    let handler: Box<dyn Fn(tauri::ipc::Invoke) -> bool + Send + Sync> = Box::new(tauri::generate_handler![login, board, picture, route, open_link, snapshot, refresh, save, run, read_log, environment, place, recover, game, model, replay, leave, update, open_hud, restart_hud, close_hud, hud_state, hud_overlay_op, hud_prefs_load, hud_prefs_save, env_center_scan, env_center_action, env_center_launch]);
    let result = tauri::Builder::default()
        .invoke_handler(move |invoke: tauri::ipc::Invoke| {
            let name = invoke.message.command();
            if !name.starts_with("plugin:") && !OPEN_TO_ALL.contains(&name) && !login::active() {
                invoke.resolver.reject("请先登录");
                return true;
            }
            handler(invoke)
        })
        .on_window_event(|w, e| {
            // 仅主窗口关闭触发整体退出或最小化；悬浮窗关闭只隐藏/销毁自己
            if w.label() != "main" {
                return;
            }
            if let WindowEvent::CloseRequested { api, .. } = e {
                if chain::relay_running() {
                    let how = if login::active() { settings::get().exit } else { "quit".into() };
                    match how.as_str() {
                        "quit" => {
                            api.prevent_close();
                            tray::quit_all(w.app_handle());
                        }
                        "minimize" => {
                            api.prevent_close();
                            let _ = w.hide();
                        }
                        _ => {
                            api.prevent_close();
                            let _ = w.unminimize();
                            let _ = w.emit("closing", ());
                        }
                    }
                } else {
                    // 即使中继未开，也要确保关闭主窗口时回收本程序拉起的悬浮窗和后端（P1-09）
                    api.prevent_close();
                    tray::quit_all(w.app_handle());
                }
            }
        })
        .setup(|app| {
            // 小屏幕或放大到 150% 以上的笔记本放不下默认大小，按屏幕能放下的来
            let (wide, high) = app.primary_monitor().ok().flatten().map_or((1280.0, 820.0), |m| {
                let room = m.work_area().size.to_logical::<f64>(m.scale_factor());
                (room.width - 24.0, room.height - 56.0)
            });
            let main = WebviewWindowBuilder::new(app, "main", WebviewUrl::default())
                .title(startup::TITLE)
                .inner_size(wide.min(1280.0), high.min(820.0))
                .min_inner_size(wide.min(960.0), high.min(620.0))
                .decorations(false)
                .disable_drag_drop_handler() // 不关掉的话，网页收不到拖进来的文件
                .shadow(true)
                .center()
                .data_directory(os::home().join("webview"))
                .additional_browser_args(&startup::browser_args())
                .background_color(tauri::window::Color(11, 13, 20, 255))
                .build()?;
            // 还是挤的话把内容缩小一点，不让按钮被挤出去
            let fit = (wide / 1060.0).min(high / 640.0);
            if fit < 1.0 {
                let _ = main.set_zoom(fit.max(0.6));
            }
            // 上次没正常退出时留下的脚本，登录后会重新解开
            runtime::close_scripts();
            tray::build(app.handle())?;
            let app = app.handle().clone();
            update::watch(app.clone());
            // 登录后每 3 秒看一次各项状态并同步刷新右下角托盘菜单。
            std::thread::spawn(move || loop {
                std::thread::sleep(std::time::Duration::from_secs(3));
                tray::refresh(&app);
                let shown = app.get_webview_window("main").is_some_and(|w| w.is_visible().unwrap_or(false) && !w.is_minimized().unwrap_or(false));
                if shown && login::active() {
                    let _ = app.emit("status", chain::status());
                    let _ = app.emit("hud-state", tray::hud_state_with_app(Some(&app)));
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!());
    let Ok(app) = result else { startup::fail(false) };
    app.run(|_, e| {
        if let tauri::RunEvent::Exit = e {
            runtime::close_scripts();
        }
    });
}
