//! 开始菜单里的「麻将科技」。软件是单个文件，没有安装步骤，不登记的话 Windows 搜索里搜不到。
//! 程序换了位置，下次打开时图标跟着改；在设置里关掉就删除。
use super::os::{self, Res};
use std::{
    ffi::c_void,
    path::{Path, PathBuf},
    ptr::null_mut,
};

// 带上英文名，打「麻将」和打「mahjong」都能搜到
const NAME: &str = "麻将科技 MahjongTech.lnk";

#[link(name = "ole32")]
extern "system" {
    fn CoInitializeEx(reserved: *mut c_void, kind: u32) -> i32;
    fn CoUninitialize();
    fn CoCreateInstance(class: *const [u32; 4], outer: *mut c_void, context: u32, id: *const [u32; 4], out: *mut *mut c_void) -> i32;
}
// GUID 按内存里的样子写成 4 个小端整数
const SHELL_LINK: [u32; 4] = [0x0002_1401, 0, 0x0000_00C0, 0x4600_0000];
const LINK_W: [u32; 4] = [0x0002_14F9, 0, 0x0000_00C0, 0x4600_0000];
const PERSIST_FILE: [u32; 4] = [0x0000_010B, 0, 0x0000_00C0, 0x4600_0000];

/// 一个 COM 指针，离开作用域时释放。
struct Com(*mut c_void);
impl Com {
    /// 第 n 个方法的地址
    unsafe fn at(&self, n: usize) -> usize {
        *(*(self.0 as *const *const usize)).add(n)
    }
    unsafe fn text(&self, n: usize, s: &[u16]) -> i32 {
        let f: extern "system" fn(*mut c_void, *const u16) -> i32 = std::mem::transmute(self.at(n));
        f(self.0, s.as_ptr())
    }
}
impl Drop for Com {
    fn drop(&mut self) {
        unsafe {
            let f: extern "system" fn(*mut c_void) -> u32 = std::mem::transmute(self.at(2));
            f(self.0);
        }
    }
}

/// 开一个线程，读出图标现在指向哪里；给了 target 就改成它。
fn link(file: &Path, target: Option<&Path>) -> Option<PathBuf> {
    let (file, target) = (file.to_path_buf(), target.map(Path::to_path_buf));
    std::thread::spawn(move || unsafe {
        if CoInitializeEx(null_mut(), 2) < 0 {
            return None;
        }
        let done = (|| {
            let mut p = null_mut();
            if CoCreateInstance(&SHELL_LINK, null_mut(), 1, &LINK_W, &mut p) < 0 {
                return None;
            }
            let shell = Com(p);
            let mut p = null_mut();
            let query: extern "system" fn(*mut c_void, *const [u32; 4], *mut *mut c_void) -> i32 = std::mem::transmute(shell.at(0));
            if query(shell.0, &PERSIST_FILE, &mut p) < 0 {
                return None;
            }
            let (disk, path) = (Com(p), os::wide(&file));
            let Some(target) = target else {
                let load: extern "system" fn(*mut c_void, *const u16, u32) -> i32 = std::mem::transmute(disk.at(5));
                let get: extern "system" fn(*mut c_void, *mut u16, i32, *mut c_void, u32) -> i32 = std::mem::transmute(shell.at(3));
                let mut b = [0u16; 1024];
                if load(disk.0, path.as_ptr(), 0) < 0 || get(shell.0, b.as_mut_ptr(), b.len() as i32, null_mut(), 0) < 0 {
                    return None;
                }
                return Some(PathBuf::from(String::from_utf16_lossy(&b[..b.iter().position(|c| *c == 0).unwrap_or(0)])));
            };
            // 20 SetPath、9 SetWorkingDirectory、7 SetDescription
            let folder = target.parent().unwrap_or(&target);
            if shell.text(20, &os::wide(&target)) < 0 || shell.text(9, &os::wide(folder)) < 0 || shell.text(7, &os::wide("麻将科技 · Q群592911491")) < 0 {
                return None;
            }
            let save: extern "system" fn(*mut c_void, *const u16, i32) -> i32 = std::mem::transmute(disk.at(6));
            (save(disk.0, path.as_ptr(), 1) >= 0).then_some(target)
        })();
        CoUninitialize();
        done
    })
    .join()
    .ok()
    .flatten()
}

fn folder() -> Option<PathBuf> {
    Some(PathBuf::from(std::env::var_os("APPDATA")?).join(r"Microsoft\Windows\Start Menu\Programs")).filter(|d| d.is_dir())
}
/// 照设置登记或删除。
pub fn apply(on: bool) -> Res<()> {
    let file = folder().ok_or("找不到开始菜单的文件夹")?.join(NAME);
    if !on {
        return if file.exists() { std::fs::remove_file(&file).map_err(|e| format!("开始菜单的图标删不掉：{e}")) } else { Ok(()) };
    }
    let me = std::env::current_exe().map_err(|e| e.to_string())?;
    // 在压缩包里直接双击时程序在临时文件夹，关掉就没了，不登记
    if me.starts_with(std::env::temp_dir()) || (file.exists() && link(&file, None).is_some_and(|p| p == me)) {
        return Ok(());
    }
    link(&file, Some(&me)).map(|_| ()).ok_or_else(|| "开始菜单的图标没有建成".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn writes_chinese_paths() {
        let dir = std::env::temp_dir().join("麻将 菜单测试 中文");
        std::fs::create_dir_all(&dir).unwrap();
        let (file, exe) = (dir.join(NAME), dir.join("麻将科技 한국.exe"));
        std::fs::write(&exe, b"x").unwrap();
        assert_eq!(link(&file, Some(&exe)), Some(exe.clone()));
        // 读回来的文件夹可能是长短两种写法，只比文件名
        assert_eq!(link(&file, None).unwrap().file_name(), exe.file_name());
        let _ = std::fs::remove_dir_all(dir);
    }
}
