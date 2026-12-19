//! URI 请求只表示系统处理程序收到命令，实际布局需在 Steam 内确认。
use crate::Library;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;
#[cfg(windows)]
use std::path::PathBuf;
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
    let mut lib = crate::scan(
        crate::preferences::configured_root()?.as_deref(),
        environment_account()?,
    )?;
    lib.follows_preferences = true;
    Ok(lib)
}

pub(crate) fn environment_account() -> Result<Option<u32>, String> {
    std::env::var_os("SCS_ACCOUNT")
        .map(|value| {
            value
                .to_str()
                .and_then(nonzero_id)
                .ok_or_else(|| "SCS_ACCOUNT 必须是非零十进制账号 ID".to_owned())
        })
        .transpose()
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
    if crate::deploy::proxy::prepared(lib, id)? {
        #[cfg(windows)]
        return lock_registered_client(&lib.root, id);
        #[cfg(not(windows))]
        return dispatch(id);
    }
    let previous = layout_path(lib, id)?;
    // 保留 --root，但不能用旧账号覆盖登录状态。
    crate::verify_account(lib)?;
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
    open_registered_client(root, &format!("steam://forceinputappid/{id}"), None)
}

#[cfg(windows)]
fn open_registered_client(
    root: &Path,
    uri: &str,
    cancelled: Option<&AtomicBool>,
) -> Result<(), String> {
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
    if cancelled.is_some_and(|flag| flag.load(Ordering::Acquire)) {
        return Err("已取消查找".into());
    }
    command
        .current_dir(dir)
        .arg(uri)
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
        return Err("扫描目录与系统注册的 Steam 客户端不符，已取消请求".into());
    }
    Ok(dir)
}

pub(crate) fn open_editor(_root: &Path, id: u32, cancelled: &AtomicBool) -> Result<(), String> {
    if cancelled.load(Ordering::Acquire) {
        return Err("已取消查找".into());
    }
    let uri = format!("steam://currentcontrollerconfig/{id}");
    #[cfg(windows)]
    return open_registered_client(_root, &uri, Some(cancelled));
    #[cfg(target_os = "linux")]
    return dispatch_editor(&uri, cancelled);
    #[cfg(not(any(windows, target_os = "linux")))]
    dispatch_uri(&uri)
}

#[cfg(not(windows))]
fn dispatch(id: u32) -> Result<(), String> {
    dispatch_uri(&format!("steam://forceinputappid/{id}"))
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
fn xdg(uri: &str) -> std::process::Command {
    use std::process::{Command, Stdio};
    let mut command = Command::new("xdg-open");
    prepare_child(&mut command);
    command
        .arg(uri)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    command
}

#[cfg(target_os = "linux")]
fn dispatch_uri(uri: &str) -> Result<(), String> {
    let status = xdg(uri)
        .status()
        .map_err(|e| format!("无法执行 xdg-open，请检查 xdg-utils 安装情况（{e}）"))?;
    xdg_result(status)
}

#[cfg(target_os = "linux")]
fn xdg_result(status: std::process::ExitStatus) -> Result<(), String> {
    if !status.success() {
        return Err(format!(
            "xdg-open 失败（{status}），请检查图形会话和 Steam 协议关联"
        ));
    }
    Ok(())
}

#[cfg(target_os = "linux")]
fn dispatch_editor(uri: &str, cancelled: &AtomicBool) -> Result<(), String> {
    use std::{
        thread,
        time::{Duration, Instant},
    };
    let mut command = xdg(uri);
    if cancelled.load(Ordering::Acquire) {
        return Err("已取消查找".into());
    }
    let mut child = command
        .spawn()
        .map_err(|e| format!("无法执行 xdg-open，请检查 xdg-utils 安装情况（{e}）"))?;
    let start = Instant::now();
    loop {
        if let Some(status) = child.try_wait().map_err(|e| e.to_string())? {
            return xdg_result(status);
        }
        let stopped = cancelled.load(Ordering::Acquire);
        if stopped || start.elapsed() >= Duration::from_secs(3) {
            // Some handlers live as long as Steam. Never terminate the handler.
            reap_later(child);
            return if stopped {
                Err("已取消查找".into())
            } else {
                Ok(())
            };
        }
        thread::sleep(Duration::from_millis(50));
    }
}

// A single temporary reaper handles all slow openers without tying up GTK workers.
#[cfg(target_os = "linux")]
fn reap_later(child: std::process::Child) {
    use std::{sync::Mutex, thread, time::Duration};
    static CHILDREN: Mutex<Vec<std::process::Child>> = Mutex::new(Vec::new());
    let mut queue = CHILDREN.lock().unwrap();
    queue.push(child);
    if queue.len() == 1 {
        thread::spawn(|| loop {
            thread::sleep(Duration::from_secs(5));
            let mut queue = CHILDREN.lock().unwrap();
            queue.retain_mut(|child| matches!(child.try_wait(), Ok(None)));
            if queue.is_empty() {
                break;
            }
        });
    }
}

#[cfg(not(any(windows, target_os = "linux")))]
fn dispatch_uri(_: &str) -> Result<(), String> {
    Err("此平台暂不支持 Steam URI".into())
}

#[cfg(windows)]
pub fn device_status() -> String {
    crate::guard::device_status()
}

#[cfg(target_os = "linux")]
pub fn device_status() -> String {
    hid::status(Path::new("/sys/bus/hid/devices"), hid::bluez)
}

#[cfg(not(any(windows, target_os = "linux")))]
pub fn device_status() -> String {
    "此平台暂不支持设备识别".into()
}

#[cfg(any(test, target_os = "linux"))]
mod hid {
    use serde_json::Value;
    use std::{collections::BTreeMap, fs, path::Path};

    fn model(name: &str) -> Option<&'static str> {
        // Linux HID 设备目录以 BUS:VID:PID.instance 命名。
        let (id, _) = name.split_once('.')?;
        let mut parts = id.split(':').map(|s| u16::from_str_radix(s, 16).ok());
        let (bus, vendor, pid) = (parts.next()??, parts.next()??, parts.next()??);
        if parts.next().is_some() {
            return None;
        }
        identify(bus, vendor, pid)
    }

    fn identify(bus: u16, vendor: u16, pid: u16) -> Option<&'static str> {
        if vendor != 0x28de {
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

    #[cfg(target_os = "linux")]
    pub(super) fn bluez() -> Option<Value> {
        // Read one snapshot from the running service. No discovery, activation or pairing.
        let mut command = std::process::Command::new("/usr/bin/busctl");
        super::prepare_child(&mut command);
        let output = command
            .args([
                "--system",
                "--auto-start=no",
                "--timeout=1s",
                "--json=short",
                "call",
                "org.bluez",
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "GetManagedObjects",
            ])
            .stderr(std::process::Stdio::null())
            .output()
            .ok()?;
        if !output.status.success() {
            return None;
        }
        serde_json::from_slice(&output.stdout).ok()
    }

    pub(super) fn status(base: &Path, snapshot: impl FnOnce() -> Option<Value>) -> String {
        let entries = fs::read_dir(base);
        // A failed enumeration must not be reported as an empty device list.
        let mut failure = entries.as_ref().err().map(std::io::Error::kind);
        let entries = entries
            .into_iter()
            .flatten()
            .filter_map(|entry| match entry {
                Ok(entry) => Some((entry.file_name(), entry.path())),
                Err(e) => {
                    failure = Some(e.kind());
                    None
                }
            });
        describe(entries, snapshot).unwrap_or_else(|| {
            failure.map_or_else(|| "未识别到 Steam 手柄或接收器".into(), read_error)
        })
    }

    #[test]
    fn bluez_battery_and_connection_follow_the_same_controller() {
        // Anonymized Ubuntu busctl snapshot. The live HID node had no power_supply.
        let mut snapshot = serde_json::json!({
            "type": "a{oa{sa{sv}}}",
            "data": [{
                "/controller": {
                    "org.bluez.Device1": {
                        "Address": {"type":"s", "data":"AA:BB:CC:DD:EE:FF"},
                        "Modalias": {"type":"s", "data":"usb:v28DEp1303d0100"},
                        "Connected": {"type":"b", "data":true}
                    },
                    "org.bluez.Battery1": {"Percentage":{"type":"y","data":98}}
                },
                "/other": {
                    "org.bluez.Device1": {
                        "Modalias": {"type":"s", "data":"usb:vFFFFp1303d0100"},
                        "Connected": {"type":"b", "data":true}
                    },
                    "org.bluez.Battery1": {"Percentage":{"type":"y","data":1}}
                }
            }]
        });
        let dir = std::env::temp_dir().join(format!("scs-ble-{}", std::process::id()));
        let probe = |data: &Value| {
            describe([("0005:28DE:1303.0008".into(), dir.clone())], || {
                Some(data.clone())
            })
        };
        let label = "Steam Controller 二代蓝牙（电量 98%）";
        assert_eq!(
            status(&dir.join("missing"), || Some(snapshot.clone())),
            label
        );
        fs::create_dir(&dir).unwrap();
        fs::write(dir.join("uevent"), "HID_UNIQ=aa:bb:cc:dd:ee:ff\n").unwrap();
        assert_eq!(probe(&snapshot).as_deref(), Some(label));
        snapshot["data"][0]["/controller"]["org.bluez.Device1"]["Connected"]["data"] = false.into();
        assert_eq!(probe(&snapshot), None);
        assert_eq!(describe([], || Some(snapshot.clone())), None);
        snapshot["data"][0]["/controller"]["org.bluez.Device1"]["Connected"]["data"] = true.into();
        snapshot["data"][0]["/controller"]["org.bluez.Battery1"]["Percentage"]["data"] = 101.into();
        assert_eq!(
            probe(&snapshot).unwrap(),
            "Steam Controller 二代蓝牙（电量未知）"
        );
        let power = dir.join("power_supply/pad");
        fs::create_dir_all(&power).unwrap();
        fs::write(power.join("capacity"), "73").unwrap();
        let sysfs = "Steam Controller 二代蓝牙（电量 73%）";
        assert_eq!(probe(&snapshot).unwrap(), sysfs); // invalid percentage
        assert_eq!(probe(&Value::Null).unwrap(), sysfs);
        assert_eq!(
            describe([("0005:28DE:1303.0008".into(), dir.clone())], || None).unwrap(),
            sysfs
        );
        // Capacity can linger across disconnect. A fresh BlueZ snapshot wins by address.
        snapshot["data"][0]["/controller"]["org.bluez.Device1"]["Connected"]["data"] = false.into();
        assert_eq!(probe(&snapshot), None);
        snapshot["data"][0]["/controller"]["org.bluez.Device1"]["Connected"]["data"] = true.into();
        snapshot["data"][0]["/controller"]["org.bluez.Battery1"]["Percentage"]["data"] = 98.into();
        assert_eq!(probe(&snapshot).unwrap(), label);
        snapshot["data"][0]["/controller"]["org.bluez.Device1"]["Address"]["data"] =
            "AA:BB:CC:DD:EE:00".into();
        assert_eq!(
            probe(&snapshot).unwrap(),
            "Steam Controller 二代蓝牙（电量 73%、98%）"
        );
        fs::remove_file(dir.join("uevent")).unwrap();
        snapshot["data"][0]["/controller"]["org.bluez.Device1"]["Address"] = Value::Null;
        snapshot["data"][0]["/controller"]["org.bluez.Device1"]["Connected"]["data"] = false.into();
        assert_eq!(probe(&snapshot).unwrap(), sysfs);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn unavailable_denied_and_empty_are_distinct() {
        let dir = std::env::temp_dir().join(format!("scs-sysfs-{}", std::process::id()));
        std::fs::create_dir(&dir).unwrap();
        assert_eq!(
            status(&dir.join("missing"), || None),
            "系统设备列表不可用（sysfs）"
        );
        assert_eq!(
            read_error(std::io::ErrorKind::PermissionDenied),
            "无权读取系统设备列表"
        );
        assert_eq!(status(&dir, || None), "未识别到 Steam 手柄或接收器");
        std::fs::remove_dir(dir).unwrap();
    }

    // Device1.Modalias uses the USB vendor-ID namespace even for BLE.
    // Never identify a device by a user-editable Bluetooth display name.
    fn bluetooth_model(alias: &str) -> Option<&'static str> {
        let alias = alias.to_ascii_lowercase();
        let (vendor, product) = alias.strip_prefix("usb:v")?.split_once('p')?;
        if vendor.len() != 4 || product.len() != 9 || product.get(4..5)? != "d" {
            return None;
        }
        let hex = |s: &str| u16::from_str_radix(s, 16).ok();
        hex(product.get(5..)?)?;
        identify(5, hex(vendor)?, hex(product.get(..4)?)?)
    }

    type Devices = BTreeMap<&'static str, Vec<u8>>;

    fn merge_bluez(snapshot: &Value, bluetooth: &mut BTreeMap<(&'static str, String), Vec<u8>>) {
        if snapshot["type"] != "a{oa{sa{sv}}}" {
            return;
        }
        let Some(objects) = snapshot["data"][0].as_object() else {
            return;
        };
        for interfaces in objects.values() {
            let device = &interfaces["org.bluez.Device1"];
            let Some(name) = device["Modalias"]["data"]
                .as_str()
                .and_then(bluetooth_model)
            else {
                continue;
            };
            // Without a valid address a paired device cannot supersede a HID reading.
            let Some(address) = device["Address"]["data"].as_str() else {
                continue;
            };
            if address.len() != 17
                || !address
                    .split(':')
                    .all(|part| part.len() == 2 && part.bytes().all(|b| b.is_ascii_hexdigit()))
            {
                continue;
            }
            let key = (name, address.to_ascii_lowercase());
            match device["Connected"]["data"].as_bool() {
                Some(true) => {
                    let levels = bluetooth.entry(key).or_default();
                    let percentage = &interfaces["org.bluez.Battery1"]["Percentage"]["data"];
                    if let Some(n) = percentage.as_u64().filter(|&n| n <= 100) {
                        levels.clear();
                        levels.push(n as u8);
                    }
                }
                Some(false) => {
                    bluetooth.remove(&key);
                }
                None => {}
            }
        }
    }

    pub(super) fn describe(
        entries: impl IntoIterator<Item = (std::ffi::OsString, std::path::PathBuf)>,
        snapshot: impl FnOnce() -> Option<Value>,
    ) -> Option<String> {
        // 同型号的多个 HID 接口合并展示，不据此推算手柄数量。
        let mut devices = Devices::new();
        let mut bluetooth = BTreeMap::new();
        for (id, path) in entries {
            let Some(name) = model(&id.to_string_lossy()) else {
                continue;
            };
            let levels = if name.ends_with("蓝牙") {
                // Only use the address in memory to match this HID interface to Device1.
                let address = fs::read_to_string(path.join("uevent")).unwrap_or_default();
                let address = address
                    .lines()
                    .find_map(|line| line.strip_prefix("HID_UNIQ="))
                    .unwrap_or_default()
                    .to_ascii_lowercase();
                bluetooth.entry((name, address)).or_insert_with(Vec::new)
            } else {
                devices.entry(name).or_default()
            };
            if let Ok(supplies) = fs::read_dir(path.join("power_supply")) {
                levels.extend(supplies.flatten().filter_map(|p| battery(&p.path())));
            }
        }
        // One snapshot per requested refresh, even if sysfs still has an old capacity.
        if let Some(data) = snapshot() {
            merge_bluez(&data, &mut bluetooth);
        }
        for ((name, _), levels) in bluetooth {
            devices.entry(name).or_default().extend(levels);
        }
        if devices.is_empty() {
            return None;
        }
        Some(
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
                .join("，"),
        )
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
            hid::describe(
                [
                    ("0003:28DE:1304.0001".into(), base.join("receiver")),
                    ("0003:FFFF:1302.0002".into(), base.join("other")),
                ],
                || None,
            )
            .unwrap()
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
