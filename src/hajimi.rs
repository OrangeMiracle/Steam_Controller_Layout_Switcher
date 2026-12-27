//! Windows LAN launcher. Only the independent status worker loads Steamworks.
mod buttons;
mod ingame;
pub use ingame::{ingame_diagnostics, run_ingame_worker, start_ingame, stop_ingame};
mod layout;
mod source;

use crate::{
    convert::{Node, Value},
    guard, Library,
};
use sha2::{Digest, Sha256};
use std::{
    env, fs, io,
    os::windows::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    process::Command,
};
use windows_sys::Win32::Globalization::{MultiByteToWideChar, WideCharToMultiByte, CP_ACP};

fn groups<'a>(node: &'a Node, name: &str) -> Vec<&'a Node> {
    node.iter()
        .filter_map(|(k, v)| match v {
            Value::Block(g) if k.eq_ignore_ascii_case(name) => Some(g),
            _ => None,
        })
        .collect()
}
fn group<'a>(node: &'a Node, name: &str) -> Option<&'a Node> {
    let mut values = node.iter().filter(|(k, _)| k.eq_ignore_ascii_case(name));
    match (values.next(), values.next()) {
        (Some((_, Value::Block(g))), None) => Some(g),
        _ => None,
    }
}
fn field<'a>(node: &'a Node, name: &str) -> &'a str {
    node.iter()
        .find_map(|(k, v)| match v {
            Value::Text(s) if k.eq_ignore_ascii_case(name) => Some(s.as_str()),
            _ => None,
        })
        .unwrap_or("")
}

// SDL uses GetEnvironmentVariableA and LoadLibraryA and splits on commas.
fn compatible(path: &str) -> bool {
    if path.is_empty() || path.contains([',', '\0']) || path.encode_utf16().count() >= 260 {
        return false;
    }
    let wide: Vec<_> = path.encode_utf16().collect();
    let mut bytes = [0; 260];
    let mut decoded = [0; 260];
    unsafe {
        let n = WideCharToMultiByte(
            CP_ACP,
            0,
            wide.as_ptr(),
            wide.len() as i32,
            bytes.as_mut_ptr(),
            260,
            std::ptr::null(),
            std::ptr::null_mut(),
        );
        if !(1..260).contains(&n) {
            return false;
        }
        let count = MultiByteToWideChar(CP_ACP, 0, bytes.as_ptr(), n, decoded.as_mut_ptr(), 260);
        count as usize == wide.len() && decoded[..wide.len()] == wide
    }
}

fn verified() -> Result<(PathBuf, fs::File), String> {
    const HASH: &str = "2586748029f52eb103311f79fa1b7563ca670abe804f3a65504a89dd0e219dcc";
    let dll = env::current_exe()
        .map_err(|e| e.to_string())?
        .with_file_name("SwitcherSDL3.dll");
    let bad =
        "请将随附的 SwitcherSDL3.dll 与程序放在同一短英文路径中，避免链接或逗号。可改用静态映射。";
    if !dll.is_absolute() || !dll.to_str().is_some_and(compatible) {
        return Err(bad.into());
    }
    for path in dll.ancestors() {
        if path.symlink_metadata().map_err(|_| bad)?.file_attributes() & 0x400 != 0 {
            return Err(bad.into());
        }
    }
    let mut file = fs::OpenOptions::new()
        .read(true)
        .share_mode(1)
        .open(&dll)
        .map_err(|_| bad)?;
    let mut hash = Sha256::new();
    io::copy(&mut file, &mut hash).map_err(|e| e.to_string())?;
    if format!("{:x}", hash.finalize()) != HASH {
        return Err("SwitcherSDL3.dll SHA-256 校验失败，请使用完整安装包或静态映射。".into());
    }
    Ok((dll, file))
}

fn check_env(pulse: bool, get: impl Fn(&str) -> Option<String>) -> Result<(), String> {
    for key in [
        "SDL_GAMECONTROLLERCONFIG",
        "SDL_GAMECONTROLLERCONFIG_FILE",
        "SDL_GAMECONTROLLER_IGNORE_DEVICES",
        "SDL_GAMECONTROLLER_IGNORE_DEVICES_EXCEPT",
        "SDL_JOYSTICK_BLACKLIST_DEVICES",
        "SDL_HIDAPI_IGNORE_DEVICES",
        "SDL3_DYNAMIC_API",
        "SCS_START_PRESS",
    ] {
        if get(key).is_some_and(|s| !s.is_empty()) {
            return Err(format!("检测到已有 {key}，请使用原启动方式。"));
        }
    }
    if pulse {
        let value = get("SDL_JOYSTICK_HIDAPI_STEAM")
            .filter(|v| !v.is_empty())
            .or_else(|| get("SDL_JOYSTICK_HIDAPI"))
            .unwrap_or_default();
        if value.starts_with('0') || value.eq_ignore_ascii_case("false") {
            return Err("开始按压需要 HIDAPI，请改用静态映射。".into());
        }
    }
    Ok(())
}

#[derive(PartialEq, Eq)]
pub struct Launch {
    pub summary: String,
    pub mapped: bool,
    root: PathBuf,
    config: PathBuf,
    account: u32,
    exe: PathBuf,
    identity: PathBuf,
    static_only: bool,
    mapping: Option<(PathBuf, layout::Mapping)>,
}

pub fn preview(lib: &Library, exe: &Path, static_only: bool) -> Result<Launch, String> {
    prepare(lib, exe, static_only).map(|(launch, _)| launch)
}

type VerifiedLibrary = (PathBuf, fs::File);

fn prepare(
    lib: &Library,
    exe: &Path,
    static_only: bool,
) -> Result<(Launch, Option<VerifiedLibrary>), String> {
    if !exe.is_absolute()
        || !exe
            .extension()
            .is_some_and(|e| e.eq_ignore_ascii_case("exe"))
        || !exe.is_file()
    {
        return Err("请选择有效的启动器 .exe 绝对路径。".into());
    }
    let identity = exe.canonicalize().map_err(|e| e.to_string())?;
    let name = exe
        .file_name()
        .ok_or("无效启动器路径")?
        .to_string_lossy()
        .to_ascii_lowercase();
    let (running, games) = guard::running(&name).ok_or("无法检查游戏进程。")?;
    if running || !games.is_empty() {
        return Err("请先退出启动器和游戏。".into());
    }
    let mut summary = format!("启动器：{}\n账号：{}\n", exe.display(), lib.account);
    let mut library = None;
    let mapping = if guard::third_party_only() {
        summary.push_str("仅检测到第三方手柄，将普通启动，不添加 SDL 手柄映射。");
        None
    } else {
        let (path, tree) = source::current(&lib.config)?;
        let map = layout::convert(&tree, static_only)?;
        check_env(map.pulse.is_some(), |k| {
            env::var_os(k).map(|v| v.to_string_lossy().into_owned())
        })?;
        if map.pulse.is_some() {
            library = Some(verified()?);
        }
        summary.push_str(&format!("布局来源：{}\n", path.display()));
        summary.push_str(&map.summary);
        Some((path, map))
    };
    Ok((
        Launch {
            summary,
            mapped: mapping.is_some(),
            root: lib.root.clone(),
            account: lib.account,
            config: lib.config.clone(),
            exe: exe.to_owned(),
            identity,
            static_only,
            mapping,
        },
        library,
    ))
}

impl Launch {
    pub fn start(self) -> Result<(), String> {
        let lib = crate::discover()?;
        if lib.root != self.root || lib.config != self.config || lib.account != self.account {
            return Err("Steam 账号或目录已变化，请刷新后重试。".into());
        }
        let (fresh, library) = prepare(&lib, &self.exe, self.static_only)?;
        if fresh != self {
            return Err("启动条件或布局已变化，请重新预览。".into());
        }
        let mut cmd = Command::new(&self.exe);
        crate::platform::prepare_child(&mut cmd);
        cmd.current_dir(self.exe.parent().ok_or("缺少启动器目录。")?);
        // Keep the verified library open without write/delete sharing through CreateProcess.
        if let Some((_, map)) = self.mapping {
            cmd.env("SDL_GAMECONTROLLERCONFIG", map.config);
            if let Some(pulse) = map.pulse {
                let (path, _) = library.as_ref().ok_or("缺少已核验的 SDL3 库。")?;
                cmd.env("SDL3_DYNAMIC_API", path)
                    .env("SCS_START_PRESS", pulse);
            }
        }
        cmd.spawn().map_err(|e| format!("启动失败，{e}"))?;
        drop(library);
        Ok(())
    }
}

#[cfg(test)]
mod tests;
