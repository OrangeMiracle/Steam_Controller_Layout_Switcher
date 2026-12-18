//! URI 请求只表示系统处理程序收到命令，实际布局需在 Steam 内确认。
use crate::Library;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};

static APP_RENDERER: AtomicBool = AtomicBool::new(false);

/// Call only when the desktop app supplied GSK_RENDERER itself at startup.
pub fn omit_default_renderer_from_children() {
    APP_RENDERER.store(true, Ordering::Relaxed);
}

pub(crate) fn prepare_child(command: &mut std::process::Command) {
    if APP_RENDERER.load(Ordering::Relaxed) {
        command.env_remove("GSK_RENDERER");
    }
}

pub fn discover() -> Result<Library, String> {
    let root = std::env::var_os("SCS_STEAM_ROOT").map(PathBuf::from);
    let account = std::env::var_os("SCS_ACCOUNT")
        .map(|value| {
            value
                .to_str()
                .and_then(nonzero_id)
                .ok_or("SCS_ACCOUNT 必须是非零十进制账号 ID")
        })
        .transpose()?;
    crate::scan(root.as_deref(), account)
}

fn nonzero_id(s: &str) -> Option<u32> {
    s.parse()
        .ok()
        .filter(|id| *id != 0 && s.bytes().all(|b| b.is_ascii_digit()))
}

fn layout_path(lib: &Library, id: u32) -> Result<&Path, String> {
    lib.games
        .iter()
        .find(|game| game.id == id)
        .and_then(|game| game.layout.as_ref())
        .map(|layout| layout.path.as_path())
        .filter(|path| path.is_file())
        .ok_or_else(|| format!("当前账号没有 AppID {id} 的可用布局"))
}

pub fn lock(lib: &Library, id: u32) -> Result<(), String> {
    if id == 0 {
        return Err("AppID 0 仅用于交还控制权".into());
    }
    let previous = layout_path(lib, id)?;
    // 保留 --root，但不能用旧账号覆盖登录状态。
    let current = crate::scan(Some(&lib.root), None)?;
    if current.account != lib.account
        || current.root != lib.root
        || current.config != lib.config
        || layout_path(&current, id)? != previous
    {
        return Err("Steam 账号、目录或布局已切换，请刷新后重试".into());
    }
    #[cfg(windows)]
    return lock_registered_client(&current.root, id);
    #[cfg(not(windows))]
    dispatch(id)
}

// Steam logs direct requests without the "--" inserted by its protocol handler.
// This distinction lets the launcher guard recognize our own lock request.
#[cfg(windows)]
fn lock_registered_client(root: &Path, id: u32) -> Result<(), String> {
    use std::{ffi::OsString, os::windows::ffi::OsStringExt, process::Command};
    use windows_sys::Win32::UI::Shell::{
        AssocQueryStringW, ASSOCF_IS_PROTOCOL, ASSOCSTR_EXECUTABLE,
    };

    let mut buf = vec![0u16; 32768];
    let mut count = buf.len() as u32;
    // SAFETY: the inputs are static NUL-terminated strings and count gives the
    // writable length of buf in wide characters, including the terminator.
    let hr = unsafe {
        AssocQueryStringW(
            ASSOCF_IS_PROTOCOL,
            ASSOCSTR_EXECUTABLE,
            windows_sys::w!("steam"),
            windows_sys::w!("open"),
            buf.as_mut_ptr(),
            &mut count,
        )
    };
    if hr != 0 || count < 2 || count as usize > buf.len() {
        return Err(format!("无法识别已注册的 Steam 协议处理程序（{hr:#x}）"));
    }
    let exe = PathBuf::from(OsString::from_wide(&buf[..count as usize - 1]));
    let dir = checked_client_dir(root, &exe)?;
    // Neither --root nor any game metadata supplies the executable path.
    let mut command = Command::new(exe);
    prepare_child(&mut command);
    command
        .current_dir(dir)
        .arg(format!("steam://forceinputappid/{id}"))
        .spawn()
        .map_err(|e| format!("无法启动已注册的 Steam 客户端（{e}）"))?;
    Ok(())
}

#[cfg(windows)]
fn checked_client_dir(root: &Path, exe: &Path) -> Result<PathBuf, String> {
    use std::path::{Component, Prefix};
    if !exe.is_absolute()
        || !matches!(exe.components().next(), Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_)))
        || !exe
            .file_name()
            .is_some_and(|name| name.eq_ignore_ascii_case("steam.exe"))
    {
        return Err("Steam 协议未关联到本地 steam.exe".into());
    }
    let binary = exe
        .canonicalize()
        .map_err(|e| format!("无法确认 Steam 程序路径（{e}）"))?;
    let dir = root
        .canonicalize()
        .map_err(|e| format!("无法确认 Steam 目录（{e}）"))?;
    if !binary.is_file()
        || binary.parent() != Some(&dir)
        || !binary
            .file_name()
            .is_some_and(|name| name.eq_ignore_ascii_case("steam.exe"))
    {
        return Err("扫描目录与系统注册的 Steam 客户端不符，已取消锁定".into());
    }
    Ok(dir)
}

pub fn release() -> Result<(), String> {
    dispatch(0)
}

#[cfg(windows)]
fn dispatch(id: u32) -> Result<(), String> {
    use std::ptr::{null, null_mut};
    use windows_sys::Win32::UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNOACTIVATE};
    let uri: Vec<u16> = format!("steam://forceinputappid/{id}\0")
        .encode_utf16()
        .collect();
    // SAFETY: URI 是本地构造且以 NUL 结束的 UTF-16 字符串，在调用期间有效。
    let code = unsafe {
        ShellExecuteW(
            null_mut(),
            windows_sys::w!("open"),
            uri.as_ptr(),
            null(),
            null(),
            SW_SHOWNOACTIVATE,
        )
    } as isize;
    if code <= 32 {
        return Err(format!(
            "ShellExecuteW 调用失败（{code}），请检查 Steam 协议关联"
        ));
    }
    Ok(())
}

#[cfg(target_os = "linux")]
fn dispatch(id: u32) -> Result<(), String> {
    use std::process::{Command, Stdio};
    let mut command = Command::new("xdg-open");
    prepare_child(&mut command);
    let status = command
        .arg(format!("steam://forceinputappid/{id}"))
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map_err(|e| format!("无法执行 xdg-open，请检查 xdg-utils 安装情况（{e}）"))?;
    if !status.success() {
        return Err(format!(
            "xdg-open 失败（{status}），请检查图形会话和 Steam 协议关联"
        ));
    }
    Ok(())
}

#[cfg(not(any(windows, target_os = "linux")))]
fn dispatch(_: u32) -> Result<(), String> {
    Err("此平台暂不支持 Steam URI".into())
}

#[cfg(windows)]
pub fn device_status() -> String {
    crate::guard::device_status()
}

#[cfg(target_os = "linux")]
pub fn device_status() -> String {
    hid::status(Path::new("/sys/bus/hid/devices"))
}

#[cfg(not(any(windows, target_os = "linux")))]
pub fn device_status() -> String {
    "此平台暂不支持设备识别".into()
}

#[cfg(any(test, target_os = "linux"))]
mod hid {
    use std::{collections::BTreeMap, fs, path::Path};

    fn model(name: &str) -> Option<&'static str> {
        // Linux HID 设备目录以 BUS:VID:PID.instance 命名。
        let (id, _) = name.split_once('.')?;
        let mut parts = id.split(':').map(|s| u16::from_str_radix(s, 16).ok());
        let (bus, vendor, pid) = (parts.next()??, parts.next()??, parts.next()??);
        if vendor != 0x28de || parts.next().is_some() {
            return None;
        }
        Some(match (bus, pid) {
            (3, 0x1101 | 0x1102) => "Steam Controller 一代 USB",
            (5, 0x1105 | 0x1106) => "Steam Controller 一代蓝牙",
            (3, 0x1142) => "一代 2.4G 接收器",
            (3, 0x1302) => "Steam Controller 二代 USB",
            (5, 0x1303) => "Steam Controller 二代蓝牙",
            (3, 0x1304 | 0x1305) => "二代 2.4G 接收器或底座",
            _ => return None,
        })
    }

    fn battery(path: &Path) -> Option<u8> {
        let read = |key| fs::read_to_string(path.join(key)).ok();
        if read("present").is_some_and(|s| s.trim() == "0")
            || read("type").is_some_and(|s| s.trim() != "Battery")
        {
            return None;
        }
        read("capacity")?.trim().parse().ok().filter(|n| *n <= 100)
    }

    fn read_error(kind: std::io::ErrorKind) -> String {
        use std::io::ErrorKind;
        match kind {
            ErrorKind::NotFound => "系统设备列表不可用（sysfs）",
            ErrorKind::PermissionDenied => "无权读取系统设备列表",
            _ => "读取系统设备列表失败",
        }
        .into()
    }

    pub(super) fn status(base: &Path) -> String {
        let entries = match fs::read_dir(base) {
            Ok(entries) => entries,
            Err(e) => return read_error(e.kind()),
        };
        // A failed enumeration must not be reported as an empty device list.
        let mut failure = None;
        let label = describe(entries.filter_map(|entry| match entry {
            Ok(entry) => Some((entry.file_name(), entry.path())),
            Err(e) => {
                failure = Some(e.kind());
                None
            }
        }));
        failure.map_or(label, read_error)
    }

    #[test]
    fn unavailable_denied_and_empty_are_distinct() {
        let dir = std::env::temp_dir().join(format!("scs-sysfs-{}", std::process::id()));
        std::fs::create_dir(&dir).unwrap();
        assert_eq!(status(&dir.join("missing")), "系统设备列表不可用（sysfs）");
        assert_eq!(
            read_error(std::io::ErrorKind::PermissionDenied),
            "无权读取系统设备列表"
        );
        assert_eq!(status(&dir), "未识别到 Steam 手柄或接收器");
        std::fs::remove_dir(dir).unwrap();
    }

    pub(super) fn describe(
        entries: impl IntoIterator<Item = (std::ffi::OsString, std::path::PathBuf)>,
    ) -> String {
        // 同型号的多个 HID 接口合并展示，不据此推算手柄数量。
        let mut devices = BTreeMap::new();
        for (id, path) in entries {
            let Some(name) = model(&id.to_string_lossy()) else {
                continue;
            };
            let levels = devices.entry(name).or_insert_with(Vec::new);
            if let Ok(supplies) = fs::read_dir(path.join("power_supply")) {
                levels.extend(supplies.flatten().filter_map(|p| battery(&p.path())));
            }
        }
        if devices.is_empty() {
            return "未识别到 Steam 手柄或接收器".into();
        }
        devices
            .into_iter()
            .map(|(name, mut levels)| {
                if levels.is_empty() {
                    return if name.contains("接收器") {
                        format!("{name}（手柄连接未知）")
                    } else {
                        format!("{name}（电量未知）")
                    };
                }
                levels.sort_unstable();
                let readings = levels.iter().map(|n| format!("{n}%")).collect::<Vec<_>>();
                format!("{name}（电量 {}）", readings.join("、"))
            })
            .collect::<Vec<_>>()
            .join("，")
    }
}

pub fn last_loaded(root: &Path) -> Option<String> {
    const LIMIT: u64 = 64 * 1024;
    let account = crate::resolve(Some(root), None).ok()?.account;
    let mut file = File::open(root.join("logs/console_log.txt")).ok()?;
    let start = file.metadata().ok()?.len().saturating_sub(LIMIT);
    file.seek(SeekFrom::Start(start)).ok()?;
    let mut bytes = Vec::new();
    file.take(LIMIT).read_to_end(&mut bytes).ok()?;
    bytes.retain(|b| *b != 0);
    let text = String::from_utf8_lossy(&bytes);
    let complete = if start == 0 {
        text.as_ref()
    } else {
        text.split_once('\n')?.1
    };
    // Steam 的控制台日志在不同账号间共享。仅显示带明确归属的布局。
    complete
        .lines()
        .rev()
        .find_map(|line| loaded(line, account))
}

fn loaded(line: &str, account: u32) -> Option<String> {
    let (_, config) = line.split_once("Loaded Config for ")?;
    let (_, details) = config.split_once(" for App ID ")?;
    let (app, details) = details.split_once(", Controller ")?;
    let (controller, path) = details.split_once(':')?;
    let id = nonzero_id(app)?;
    if matches!(id, 769 | 443510) || controller.parse::<u32>().ok()? == u32::MAX {
        return None;
    }
    let path = path.trim().trim_matches('"').replace('\\', "/");
    let lower = path.to_ascii_lowercase();
    if !lower.ends_with(".vdf")
        || lower.ends_with("/empty.vdf")
        || path.chars().any(char::is_control)
    {
        return None;
    }
    let mut owned = false;
    let mut parts = lower.split('/').filter(|s| !s.is_empty());
    while let Some(part) = parts.next() {
        match part {
            ".." => return None,
            "userdata" | "steam controller configs" => {
                if nonzero_id(parts.next()?)? != account {
                    return None;
                }
                owned = true;
            }
            _ => {}
        }
    }
    owned.then(|| format!("AppID {id} · {path}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(windows)]
    #[test]
    fn registered_client_must_match_scan_directory() {
        let dir = std::env::temp_dir().join(format!("scs-client-{}", std::process::id()));
        std::fs::create_dir(&dir).unwrap();
        let registered = dir.join("Steam.exe");
        std::fs::write(&registered, []).unwrap();
        assert!(checked_client_dir(&dir, &registered).is_ok());
        assert!(checked_client_dir(dir.parent().unwrap(), &registered).is_err());
        assert!(checked_client_dir(&dir, Path::new("steam.exe")).is_err());
        assert!(checked_client_dir(&dir, &dir.join("handler.exe")).is_err());
        std::fs::remove_file(registered).unwrap();
        std::fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn strict_ids() {
        assert_eq!(nonzero_id("42"), Some(42));
        for bad in ["", "0", "+1", "-1", "1/2", "4294967296"] {
            assert_eq!(nonzero_id(bad), None);
        }
    }

    #[test]
    fn log_requires_account_and_filters_background_layers() {
        let line = r#"[01:02:03] Loaded Config for Local Selection Path for App ID 570, Controller 1: "D:\Steam Controller Configs\42\config\570\pad.vdf""#;
        assert_eq!(
            loaded(line, 42).unwrap(),
            "AppID 570 · D:/Steam Controller Configs/42/config/570/pad.vdf"
        );
        assert!(loaded(line, 89).is_none());
        for (key, value) in [
            ("570", "769"),
            ("570", "443510"),
            ("1:", "4294967295:"),
            ("pad.vdf", "Empty.vdf"),
            ("pad.vdf", "../userdata/89/pad.vdf"),
            ("Steam Controller Configs", "other"),
        ] {
            assert!(loaded(&line.replace(key, value), 42).is_none());
        }
    }

    #[test]
    fn receiver_is_not_a_connected_controller() {
        let base = std::env::temp_dir().join(format!("scs-hid-{}", std::process::id()));
        std::fs::create_dir(&base).unwrap();
        let supply = base.join("receiver/power_supply/pad");
        std::fs::create_dir_all(&supply).unwrap();
        let status = || {
            hid::describe([
                ("0003:28DE:1304.0001".into(), base.join("receiver")),
                ("0003:FFFF:1302.0002".into(), base.join("other")),
            ])
        };
        std::fs::write(supply.join("capacity"), "101").unwrap();
        assert_eq!(status(), "二代 2.4G 接收器或底座（手柄连接未知）");
        std::fs::write(supply.join("capacity"), "73\n").unwrap();
        assert!(status().contains("73%"));
        std::fs::write(supply.join("present"), "0").unwrap();
        assert!(!status().contains('%'));
        std::fs::remove_dir_all(base).unwrap();
    }
}
