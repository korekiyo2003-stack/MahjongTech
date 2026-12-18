//! 本机设置，存在 settings.json。皮肤开关另写一份给中继，改了马上生效。
use super::os::{self, Res};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{fs, sync::Mutex};

#[derive(Clone, Serialize, Deserialize, PartialEq, Debug)]
#[serde(default)]
pub struct Settings {
    /// 皮肤中继的端口；被占用时自动换一个并存回来
    pub port: u16,
    /// true = 网页版雀魂，false = 客户端
    pub web: bool,
    /// 下载来源：auto / official / cn
    pub mirror: String,
    /// 登录与看板连接线路：auto / cn_a / cn_b / overseas
    pub route: String,
    /// 客户端 EXE 的路径；空 = 还没找到
    pub game: String,
    /// 网页版地址
    pub site: String,
    pub launch_game: bool,
    pub auto_up: bool,
    /// true = 自动下载新版，下次打开时换上；false = 只提醒
    pub auto_update: bool,
    /// 开始菜单里有没有图标；没有的话 Windows 搜索搜不到
    pub start_menu: bool,
    /// 关窗口时：ask / quit / minimize
    pub exit: String,
    pub hide_male: bool,
    pub hide_female: bool,
    pub random_star_char: bool,
    pub random_all_char: bool,
    pub collect_replays: bool,
}
impl Default for Settings {
    fn default() -> Self {
        Settings {
            port: 7878,
            web: false,
            mirror: "auto".into(),
            route: "auto".into(),
            game: String::new(),
            site: super::game::SITES[0].into(),
            launch_game: true,
            auto_up: false,
            auto_update: true,
            start_menu: true,
            exit: "ask".into(),
            hide_male: false,
            hide_female: false,
            random_star_char: false,
            random_all_char: false,
            collect_replays: true,
        }
    }
}
static NOW: Mutex<Option<Settings>> = Mutex::new(None);

pub fn get() -> Settings {
    let mut now = NOW.lock().unwrap_or_else(|e| e.into_inner());
    // 设置坏了就用上一次保存时留的备份
    let read = |name: &str| fs::read(os::home().join(name)).ok().and_then(|b| serde_json::from_slice(&b).ok());
    now.get_or_insert_with(|| read("settings.json").or_else(|| read("settings.bak")).unwrap_or_default()).clone()
}
/// 从硬盘重新读，读不出来就用默认值。
pub fn reload() {
    *NOW.lock().unwrap_or_else(|e| e.into_inner()) = None;
}
/// 全部改回默认值。
pub fn reset() -> Res<Settings> {
    *NOW.lock().unwrap_or_else(|e| e.into_inner()) = Some(Settings::default());
    patch(json!({}))
}
/// 只改传进来的字段。
pub fn patch(change: Value) -> Res<Settings> {
    let mut all = serde_json::to_value(get()).map_err(|e| e.to_string())?;
    let (Some(all_map), Some(new)) = (all.as_object_mut(), change.as_object()) else { return Err("设置格式不对".into()) };
    for (k, v) in new {
        if !all_map.contains_key(k) {
            return Err(format!("没有这个设置：{k}"));
        }
        all_map.insert(k.clone(), v.clone());
    }
    let s: Settings = serde_json::from_value(all).map_err(|_| "设置的值不对")?;
    if s.port < 1024 {
        return Err("端口请填 1024 到 65535".into());
    }
    if !["auto", "official", "cn"].contains(&s.mirror.as_str())
        || !["auto", "cn_a", "cn_b", "overseas"].contains(&s.route.as_str())
        || !["ask", "quit", "minimize"].contains(&s.exit.as_str())
        || !super::game::SITES.contains(&s.site.as_str())
    {
        return Err("设置的值不对".into());
    }
    let text = serde_json::to_string_pretty(&s).map_err(|e| e.to_string())?;
    os::write(&os::home().join("settings.json"), text.as_bytes())?;
    let _ = os::write(&os::home().join("settings.bak"), text.as_bytes());
    *NOW.lock().unwrap_or_else(|e| e.into_inner()) = Some(s.clone());
    if change.get("start_menu").is_some() {
        super::menu::apply(s.start_menu)?;
    }
    flags(&s)?;
    Ok(s)
}
/// 写给皮肤中继的开关，每次都写全。
pub fn flags(s: &Settings) -> Res<()> {
    let base = json!({"hide_male": s.hide_male, "hide_female": s.hide_female, "random_star_char": s.random_star_char || s.random_all_char,
        "random_all_char": s.random_all_char, "collect_replays": s.collect_replays});
    os::write(&super::runtime::relay_data().join("skin-flags.json"), json!({ "base": base }).to_string().as_bytes())
}

#[link(name = "kernel32")]
extern "system" {
    fn GetUserDefaultGeoName(buf: *mut u16, len: i32) -> i32;
}
/// 是否优先用国内镜像。自动时看 Windows 的地区设置。
pub fn prefer_cn() -> bool {
    match get().mirror.as_str() {
        "cn" => true,
        "official" => false,
        _ => {
            let mut b = [0u16; 8];
            unsafe { GetUserDefaultGeoName(b.as_mut_ptr(), 8) };
            b[..2] == [b'C' as u16, b'N' as u16]
        }
    }
}
