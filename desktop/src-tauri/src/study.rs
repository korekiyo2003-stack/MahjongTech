//! 牌谱：列表、导入、统计、离线复盘。分析由沙盒里的 study/study.py 完成，只处理已经结束的对局。
use super::{
    net,
    os::{self, Res},
    runtime,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::{BufRead, BufReader},
    path::{Path, PathBuf},
    process::Child,
    sync::{
        atomic::{AtomicBool, Ordering::Relaxed},
        Mutex,
    },
};
use tauri::{AppHandle, Emitter};

static JOB: Mutex<Option<Child>> = Mutex::new(None);
static STOP: AtomicBool = AtomicBool::new(false);

fn replays() -> PathBuf {
    os::home().join("replays")
}
/// 界面按了取消。下载模型和复盘共用。
pub fn cancelled() -> bool {
    STOP.swap(false, Relaxed)
}
fn ours(file: &str) -> Res<PathBuf> {
    let p = fs::canonicalize(file).map_err(|_| "找不到这份牌谱")?;
    let root = fs::canonicalize(replays()).map_err(|_| "找不到这份牌谱")?;
    if p.starts_with(&root) && p.is_file() { Ok(PathBuf::from(file)) } else { Err("找不到这份牌谱".into()) }
}

pub fn handle(app: &AppHandle, owner: isize, op: &str, file: Option<String>, seat: u8, force: bool, texts: Option<Vec<(String, String)>>) -> Res<Value> {
    let seat = seat.to_string();
    match op {
        "list" | "stats" | "strategy" => {
            fs::create_dir_all(replays()).map_err(|e| e.to_string())?;
            let out = runtime::run(&["study/study.py", op, "--seat", &seat], "读取牌谱")?;
            serde_json::from_str(out.lines().last().unwrap_or("")).map_err(|_| "读取牌谱没有成功".into())
        }
        "analyze" => {
            let file = ours(&file.unwrap_or_default())?;
            let file = file.to_string_lossy();
            let mut args = vec!["study/study.py", "analyze", &file, "--seat", &seat];
            if force {
                args.push("--force");
            }
            analyze(app, &args)
        }
        // 复盘回放要用整份牌谱
        "read" => fs::read_to_string(ours(&file.unwrap_or_default())?).map(Value::String).map_err(|e| format!("读不了这份牌谱：{e}")),
        "stop" => {
            STOP.store(true, Relaxed);
            if let Some(mut c) = JOB.lock().unwrap_or_else(|e| e.into_inner()).take() {
                let _ = c.kill();
                let _ = c.wait();
            }
            Ok(Value::Null)
        }
        // 点按钮选文件，或者把文件拖进窗口
        "import" => {
            let texts = match texts {
                Some(t) => t,
                None => os::pick(owner, "选择牌谱文件", "牌谱 (*.jsonl;*.json)|*.jsonl;*.json", true)
                    .into_iter()
                    .filter(|p| fs::metadata(p).is_ok_and(|m| m.len() <= 8 << 20))
                    .filter_map(|p| Some((p.file_name()?.to_string_lossy().into_owned(), fs::read_to_string(&p).ok()?)))
                    .collect(),
            };
            let (mut added, mut bad) = (Vec::new(), Vec::new());
            for (name, text) in texts {
                match import(&name, &text) {
                    Ok(p) => added.push(p),
                    Err(e) => bad.push(format!("{name}：{e}")),
                }
            }
            Ok(json!({"added": added, "bad": bad}))
        }
        "drop" => {
            fs::remove_file(ours(&file.unwrap_or_default())?).map_err(|e| format!("删不掉：{e}"))?;
            Ok(Value::Null)
        }
        _ => Err("不支持这个操作".into()),
    }
}

/// 只收 MJAI 格式（每行一个事件，或一个事件数组）。内容相同的牌谱不重复存。
fn parse_replay(text: &str) -> Res<Vec<Value>> {
    if text.len() > 8 << 20 {
        return Err("牌谱大小超过 8 MB".into());
    }
    let text = text.trim_start_matches('\u{feff}').trim();
    let events: Vec<Value> = if text.starts_with('[') {
        serde_json::from_str(text).map_err(|_| "不是 MJAI 牌谱")?
    } else {
        text.lines().filter(|l| !l.trim().is_empty()).map(serde_json::from_str).collect::<Result<_, _>>().map_err(|_| "不是 MJAI 牌谱")?
    };
    let mut started = false;
    for (i, event) in events.iter().enumerate() {
        let n = i + 1;
        let kind = event.get("type").and_then(Value::as_str).filter(|s| !s.trim().is_empty())
            .ok_or_else(|| format!("第 {n} 个事件缺少类型"))?;
        if kind == "start_kyoku" {
            started = true;
            if event.get("scores").is_none() {
                return Err(format!("第 {n} 个事件缺少起始分数"));
            }
        }
        for key in ["scores", "deltas"] {
            if let Some(value) = event.get(key) {
                if value.as_array().is_none_or(|a| a.len() != 4 || !a.iter().all(Value::is_i64)) {
                    return Err(format!("第 {n} 个事件的 {key} 必须是四人整数分数"));
                }
            }
        }
        for key in ["seat", "oya", "actor", "target"] {
            if let Some(value) = event.get(key) {
                if !matches!(value.as_u64(), Some(0..=3)) {
                    return Err(format!("第 {n} 个事件的 {key} 座位无效"));
                }
            }
        }
    }
    if !started {
        return Err("不是 MJAI 牌谱，里面没有对局".into());
    }
    Ok(events)
}

fn import(name: &str, text: &str) -> Res<PathBuf> {
    let events = parse_replay(text)?;
    let body: String = events.iter().map(|e| format!("{e}\n")).collect();
    let id = &net::hex(Sha256::digest(body.as_bytes()))[..8];
    let stem: String = Path::new(name).file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default().chars().filter(|c| !r#"<>:"/\|?*"#.contains(*c) && !c.is_control()).take(60).collect();
    let dir = replays().join("imported");
    let twin = fs::read_dir(&dir).into_iter().flatten().flatten().find(|f| f.file_name().to_string_lossy().ends_with(&format!("{id}.jsonl")));
    if twin.is_some() {
        return Err("已经导入过".into());
    }
    let path = dir.join(format!("{}.{id}.jsonl", if stem.is_empty() { "牌谱" } else { stem.trim() }));
    fs::create_dir_all(&dir).and_then(|_| fs::write(&path, body)).map_err(|e| format!("写不进磁盘：{e}"))?;
    Ok(path)
}

fn analyze(app: &AppHandle, args: &[&str]) -> Res<Value> {
    STOP.store(false, Relaxed);
    let out = {
        let mut job = JOB.lock().unwrap_or_else(|e| e.into_inner());
        if job.as_mut().is_some_and(|c| matches!(c.try_wait(), Ok(None))) {
            return Err("上一份牌谱还在分析".into());
        }
        let mut child = runtime::python(args)?.spawn().map_err(|e| format!("复盘启动不了：{e}"))?;
        os::tie(&child);
        let out = child.stdout.take().ok_or("复盘启动不了")?;
        if let Some(err) = child.stderr.take() {
            std::thread::spawn(move || BufReader::new(err).lines().map_while(Result::ok).for_each(|l| runtime::log("study.log", &l)));
        }
        *job = Some(child);
        out
    };
    let mut result = Err("复盘中途退出了，请重试".to_string());
    for line in BufReader::new(out).lines().map_while(Result::ok) {
        let Ok(mut v) = serde_json::from_str::<Value>(&line) else { continue };
        match v["type"].as_str() {
            Some("progress") => drop(app.emit("review", v)),
            Some("result") => result = Ok(v["review"].take()),
            Some("error") => result = Err(v["message"].as_str().unwrap_or("复盘失败").into()),
            _ => {}
        }
    }
    if let Some(mut c) = JOB.lock().unwrap_or_else(|e| e.into_inner()).take() {
        let _ = c.wait();
    }
    if STOP.swap(false, Relaxed) { Err("已取消".into()) } else { result }
}

#[cfg(test)]
mod tests {
    use super::parse_replay;

    #[test]
    fn validates_all_events_in_array_and_json_lines() {
        let start = r#"{"type":"start_kyoku","scores":[25000,25000,25000,25000]}"#;
        assert!(parse_replay(&format!("[{start},{{\"type\":\"end_kyoku\"}}]")).is_ok());
        assert!(parse_replay(&format!("{start}\n{start}")).is_ok());
        for bad in ["3", "null", "{}", r#"{"type":"start_kyoku","scores":[0,0,0,"x"]}"#,
                    r#"{"type":"hora","deltas":[1,2,3]}"#, r#"{"type":"dahai","actor":4}"#] {
            assert!(parse_replay(&format!("{start}\n{bad}")).is_err(), "{bad}");
        }
    }
}
