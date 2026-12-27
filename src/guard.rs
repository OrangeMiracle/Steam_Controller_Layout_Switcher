//! Read-only device discovery and launcher session monitoring. GUI owns all URI dispatch.
use std::{
    fs::{self, File},
    io::{Read, Seek, SeekFrom},
    mem::{size_of, zeroed},
    path::{Path, PathBuf},
    ptr::{null, null_mut},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use windows_sys::Win32::{
    Devices::{DeviceAndDriverInstallation::*, HumanInterfaceDevice::*, Properties::*},
    Foundation::{CloseHandle, HANDLE, INVALID_HANDLE_VALUE},
    Storage::FileSystem::{CreateFileW, FILE_SHARE_READ, FILE_SHARE_WRITE, OPEN_EXISTING},
    System::Diagnostics::ToolHelp::*,
};

pub(crate) const GAME: u32 = 2622380;
mod telemetry;
const CONNECTED: DEVPROPKEY = DEVPROPKEY {
    fmtid: windows_sys::core::GUID::from_u128(0x83da6326_97a6_4088_9453_a1923f573b29),
    pid: 15,
};

fn property<const N: usize>(node: u32, key: &DEVPROPKEY, kind: u32) -> Option<[u8; N]> {
    let mut result = [0; N];
    let mut len = N as u32;
    let mut ty = 0;
    // The CM API receives a byte buffer and its exact capacity.
    let rc =
        unsafe { CM_Get_DevNode_PropertyW(node, key, &mut ty, result.as_mut_ptr(), &mut len, 0) };
    (rc == 0 && ty == kind && len == N as u32).then_some(result)
}

fn bluetooth(node: u32) -> Option<u8> {
    let container = |n| property::<16>(n, &DEVPKEY_Device_ContainerId, DEVPROP_TYPE_GUID);
    let id = container(node)?;
    if id == [0; 16] {
        return None;
    }
    let mut current = node;
    let mut online = false;
    let mut battery = None;
    // A paired device may retain a started HID node while offline. Never use
    // DN_STARTED as evidence of a live BLE link, or cross into the host adapter.
    for _ in 0..6 {
        if let Some([value]) = property::<1>(
            current,
            &DEVPKEY_DeviceContainer_IsConnected,
            DEVPROP_TYPE_BOOLEAN,
        )
        .or_else(|| property::<1>(current, &CONNECTED, DEVPROP_TYPE_BOOLEAN))
        {
            if value == 0 {
                return None;
            }
            online = true;
        }
        let key = DEVPROPKEY {
            fmtid: windows_sys::core::GUID::from_u128(0x104ea319_6ee2_4701_bd47_8ddbf425bbe5),
            pid: 2,
        };
        if let Some([pct @ 0..=100]) = property::<1>(current, &key, DEVPROP_TYPE_BYTE) {
            battery = Some(pct);
        }
        let mut parent = 0;
        if unsafe { CM_Get_Parent(&mut parent, current, 0) } != 0 || container(parent) != Some(id) {
            break;
        }
        current = parent;
    }
    online.then_some(battery.unwrap_or(255))
}

#[derive(Default)]
struct Devices {
    usb: bool,
    ble1: bool,
    ble2: bool,
    receiver: bool,
    other: bool,
    battery: Option<u8>,
    wired_level: Option<u8>,
    puck: Option<telemetry::Reading>,
}
impl Devices {
    fn add(&mut self, pid: u16, bt: Option<u8>) {
        match pid {
            0x1302 | 0x1101 | 0x1102 => self.usb = true,
            0x1304 | 0x1305 | 0x1142 => self.receiver = true,
            0x1105 | 0x1106 if bt.is_some() => self.ble1 = true,
            0x1303 if bt.is_some() => {
                self.ble2 = true;
                self.battery = self.battery.or(bt.filter(|p| *p <= 100));
            }
            _ => {}
        }
    }
    fn triton_only(&self) -> bool {
        self.ble2 && !self.usb && !self.ble1
    }
    fn third_party_only(&self) -> bool {
        self.other && !(self.usb || self.ble1 || self.ble2 || self.receiver)
    }
    fn label(&self) -> String {
        let mut labels = Vec::new();
        if self.usb {
            labels.push(match self.wired_level {
                Some(p) => format!("Steam 手柄 USB {p}%"),
                None => "Steam 手柄 USB".to_owned(),
            });
        }
        if self.ble1 {
            labels.push("一代蓝牙".to_owned());
        }
        if self.ble2 {
            labels.push(match self.battery {
                Some(p) => format!("二代蓝牙 {p}%"),
                None => "二代蓝牙".to_owned(),
            });
        }
        if let Some(reading) = self.puck {
            labels.push(reading.label());
        } else if self.receiver {
            labels.push("已检测到 2.4G 接收器（连接待确认）".to_owned());
        }
        if self.third_party_only() {
            labels.push("检测到第三方手柄".to_owned());
        }
        if labels.is_empty() {
            "未检测到 Steam 手柄".to_owned()
        } else {
            labels.join(" · ")
        }
    }
}

struct InfoSet(HDEVINFO);
impl Drop for InfoSet {
    fn drop(&mut self) {
        unsafe {
            SetupDiDestroyDeviceInfoList(self.0);
        }
    }
}
struct Handle(HANDLE);
impl Drop for Handle {
    fn drop(&mut self) {
        unsafe {
            CloseHandle(self.0);
        }
    }
}

fn devices(sample: bool) -> Option<Devices> {
    let mut result = Devices::default();
    let mut slots = Vec::new();
    // SAFETY: each Win32 structure has its ABI-specific size, and all handles
    // stay alive for the duration of their queries. Session checks use metadata only.
    unsafe {
        let mut guid = zeroed();
        HidD_GetHidGuid(&mut guid);
        let set = SetupDiGetClassDevsW(
            &guid,
            null(),
            null_mut(),
            DIGCF_PRESENT | DIGCF_DEVICEINTERFACE,
        );
        if set == -1 {
            return None;
        }
        let set = InfoSet(set);
        for index in 0.. {
            let mut iface: SP_DEVICE_INTERFACE_DATA = zeroed();
            iface.cbSize = size_of::<SP_DEVICE_INTERFACE_DATA>() as u32;
            if SetupDiEnumDeviceInterfaces(set.0, null(), &guid, index, &mut iface) == 0 {
                if windows_sys::Win32::Foundation::GetLastError()
                    != windows_sys::Win32::Foundation::ERROR_NO_MORE_ITEMS
                {
                    return None;
                }
                break;
            }
            let mut info: SP_DEVINFO_DATA = zeroed();
            info.cbSize = size_of::<SP_DEVINFO_DATA>() as u32;
            // DWORD-aligned storage for the flexible WCHAR DevicePath array.
            let mut buf = [0u32; 1024];
            let detail = buf.as_mut_ptr().cast::<SP_DEVICE_INTERFACE_DETAIL_DATA_W>();
            (*detail).cbSize = size_of::<SP_DEVICE_INTERFACE_DETAIL_DATA_W>() as u32;
            if SetupDiGetDeviceInterfaceDetailW(
                set.0,
                &iface,
                detail,
                std::mem::size_of_val(&buf) as u32,
                null_mut(),
                &mut info,
            ) == 0
            {
                continue;
            }
            let path = std::ptr::addr_of!((*detail).DevicePath).cast::<u16>();
            let h = CreateFileW(
                path,
                0,
                FILE_SHARE_READ | FILE_SHARE_WRITE,
                null(),
                OPEN_EXISTING,
                0,
                null_mut(),
            );
            if h == INVALID_HANDLE_VALUE {
                continue;
            }
            let h = Handle(h);
            let mut attr: HIDD_ATTRIBUTES = zeroed();
            attr.Size = size_of::<HIDD_ATTRIBUTES>() as u32;
            if HidD_GetAttributes(h.0, &mut attr) == 0 {
                continue;
            }
            if attr.VendorID == 0x28de {
                let pid = attr.ProductID;
                let bt = match pid {
                    0x1303 | 0x1105 | 0x1106 => bluetooth(info.DevInst),
                    _ => None,
                };
                result.add(pid, bt);
                if sample && matches!(pid, 0x1302 | 0x1304 | 0x1305) {
                    if let Some(slot) = telemetry::Slot::open(h.0, path, pid) {
                        slots.push(slot);
                    }
                }
            } else if !result.other {
                let mut data = 0;
                if HidD_GetPreparsedData(h.0, &mut data) != 0 {
                    let mut caps = zeroed();
                    if HidP_GetCaps(data, &mut caps) == HIDP_STATUS_SUCCESS
                        && caps.UsagePage == 1
                        && matches!(caps.Usage, 4 | 5)
                    {
                        result.other = true;
                    }
                    HidD_FreePreparsedData(data);
                }
            }
        }
    }
    telemetry::sample(slots, &mut result);
    Some(result)
}

pub fn device_status() -> String {
    devices(true)
        .map(|d| d.label())
        .unwrap_or_else(|| "手柄检测失败".to_owned())
}
pub fn third_party_only() -> bool {
    devices(false).is_some_and(|d| d.third_party_only())
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    None,
    Release,
    Reassert(u32),
    /// Steam logged another owner's command. Forget the local slot without /0.
    TakenOver,
    Stop,
}

pub(crate) fn filetime() -> u64 {
    116444736000000000
        + (SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos()
            / 100) as u64
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) struct LanRecord {
    pub pid: u32,
    pub created: u64,
}

pub(crate) fn record(bytes: &[u8], run: &str, start: u64, now: u64) -> Option<LanRecord> {
    let value: serde_json::Value = serde_json::from_slice(bytes).ok()?;
    if value["runId"].as_str()? != run {
        return None;
    }
    let created = value["creation"]
        .as_u64()
        .or_else(|| value["creation"].as_str()?.parse().ok())?;
    let pid = u32::try_from(value["pid"].as_u64()?).ok()?;
    (pid != 0 && (start..=now).contains(&created)).then_some(LanRecord { pid, created })
}
fn sdl_ready(log: &[u8]) -> bool {
    const TAG: &[u8] = b"LANSTEAM|PAD_SDL init=1";
    log.windows(TAG.len())
        .enumerate()
        .any(|(i, s)| s == TAG && log.get(i + TAG.len()).map_or(true, u8::is_ascii_whitespace))
}
pub(crate) fn prefix(path: PathBuf) -> Option<Vec<u8>> {
    let mut buf = Vec::new();
    File::open(path)
        .ok()?
        .take(4096)
        .read_to_end(&mut buf)
        .ok()?;
    Some(buf)
}

pub(crate) fn running(launcher: &str) -> Option<(bool, Vec<u32>)> {
    let mut active = false;
    let mut games = Vec::new();
    processes(|name, pid, _| match name {
        "nightreign.exe" => games.push(pid),
        "hajimimod.exe" | "nightreignmodlauncher.exe" => active = true,
        _ if name == launcher => active = true,
        _ => {}
    })?;
    Some((active, games))
}

pub(crate) fn processes(mut visit: impl FnMut(&str, u32, u32)) -> Option<()> {
    // Only process names and IDs from a snapshot. Never open the game.
    unsafe {
        let snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if snap == INVALID_HANDLE_VALUE {
            return None;
        }
        let snap = Handle(snap);
        let mut entry: PROCESSENTRY32W = zeroed();
        entry.dwSize = size_of::<PROCESSENTRY32W>() as u32;
        if Process32FirstW(snap.0, &mut entry) == 0 {
            return None;
        }
        loop {
            let len = entry.szExeFile.iter().position(|&c| c == 0)?;
            let name = String::from_utf16_lossy(&entry.szExeFile[..len]).to_ascii_lowercase();
            visit(&name, entry.th32ProcessID, entry.th32ParentProcessID);
            if Process32NextW(snap.0, &mut entry) == 0 {
                return (windows_sys::Win32::Foundation::GetLastError()
                    == windows_sys::Win32::Foundation::ERROR_NO_MORE_FILES)
                    .then_some(());
            }
        }
    }
}

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
enum Event {
    Launcher,
    Direct,
    Other,
    Command(u32),
    Shell(u32),
    Echo(u32),
}
fn parse(line: &str) -> Option<Event> {
    let line = line.to_ascii_lowercase();
    let (head, tail) = line.split_once("steam://forceinputappid/")?;
    let id = tail
        .split(|c: char| c == '"' || c.is_whitespace())
        .next()?
        .parse::<u32>()
        .ok();
    if head.contains("execcommandline:") {
        return Some(match id {
            Some(GAME) if head.trim_end().ends_with(" --") => Event::Launcher,
            Some(GAME) => Event::Direct,
            Some(id) if head.trim_end().ends_with(" --") => Event::Shell(id),
            Some(id) => Event::Command(id),
            _ => Event::Other,
        });
    }
    head.contains("executesteamurl:")
        .then(|| id.map(Event::Echo).unwrap_or(Event::Other))
}

struct Tail {
    path: PathBuf,
    at: u64,
    created: Option<SystemTime>,
    fragment: Vec<u8>,
}
impl Tail {
    fn new(path: PathBuf) -> Self {
        let meta = fs::metadata(&path).ok();
        Self {
            at: meta.as_ref().map_or(0, fs::Metadata::len),
            created: meta.and_then(|m| m.created().ok()),
            path,
            fragment: Vec::new(),
        }
    }
    // Inspect only the captured prefix, leaving the incremental cursor intact.
    // A matching ExecuteSteamURL alone cannot identify the command's source.
    fn last_direct_game(&self) -> Option<bool> {
        let mut stream = File::open(&self.path).ok()?;
        let start = self.at.saturating_sub(262144);
        stream.seek(SeekFrom::Start(start)).ok()?;
        let mut bytes = vec![0; (self.at - start) as usize];
        stream.read_exact(&mut bytes).ok()?;
        if !bytes.ends_with(b"\n") {
            return None;
        }
        let text = String::from_utf8_lossy(&bytes);
        let mut lines = text.lines();
        if start != 0 {
            lines.next();
        }
        let mut events = lines.rev().filter_map(parse);
        let mut last = events.next()?;
        if last == Event::Echo(GAME) {
            last = events.next()?;
        }
        Some(last == Event::Direct)
    }
    fn appended(&mut self) -> Option<Vec<Event>> {
        let mut stream = File::open(&self.path).ok()?;
        let meta = stream.metadata().ok()?;
        let created = meta.created().ok();
        // Fail closed on rotation, truncation or an excessive backlog.
        if self.created.is_some() && self.created != created
            || meta.len().checked_sub(self.at)? > 262144
        {
            return None;
        }
        self.created = created;
        stream.seek(SeekFrom::Start(self.at)).ok()?;
        self.at += stream
            .take(meta.len() - self.at)
            .read_to_end(&mut self.fragment)
            .ok()? as u64;
        if self.fragment.len() > 270336 {
            return None;
        }
        let end = self
            .fragment
            .iter()
            .rposition(|c| *c == b'\n')
            .map_or(0, |n| n + 1);
        let events = String::from_utf8_lossy(&self.fragment[..end])
            .lines()
            .filter_map(parse)
            .collect();
        self.fragment.drain(..end);
        Some(events)
    }
}

pub struct Guard {
    console: Tail,
    runs: PathBuf,
    launcher: String,
    start: u64,
    pending: Option<(Instant, Event)>,
    preheld_game: bool,
    taken_over: bool,
    held: Option<u32>,
    finished: bool,
    dir_stamp: Option<SystemTime>,
    latest: Option<PathBuf>,
}
impl Guard {
    /// Construct only after successfully starting a mapped launcher.
    pub fn new(steam_root: &Path, launcher_exe: &Path) -> Self {
        Self {
            start: filetime(),
            console: Tail::new(steam_root.join("logs/console_log.txt")),
            runs: launcher_exe
                .with_file_name("Launcher")
                .join("App/Data/Runs"),
            launcher: launcher_exe
                .file_name()
                .unwrap_or_default()
                .to_string_lossy()
                .to_ascii_lowercase(),
            pending: None,
            preheld_game: false,
            taken_over: false,
            held: None,
            finished: false,
            dir_stamp: None,
            latest: None,
        }
    }
    /// Only pass a slot actually dispatched by this GUI. A saved selection or
    /// a historical log entry on its own is never evidence of ownership.
    pub fn new_with_held(steam_root: &Path, launcher_exe: &Path, held: Option<u32>) -> Self {
        let mut guard = Self::new(steam_root, launcher_exe);
        guard.held = held;
        guard.finished = held.unwrap_or_default() == 0;
        guard.preheld_game = held == Some(GAME) && guard.console.last_direct_game() == Some(true);
        guard
    }
    // Game presence needs a fresh launcher record. Only controller actions
    // additionally require the LAN controller log to report SDL readiness.
    pub(crate) fn lan_pid(&mut self) -> Option<u32> {
        let stamp = fs::metadata(&self.runs).ok()?.modified().ok()?;
        if self.dir_stamp != Some(stamp) {
            self.latest = fs::read_dir(&self.runs)
                .ok()?
                .filter_map(Result::ok)
                .filter(|d| d.file_name().len() == 32 && d.file_type().is_ok_and(|ty| ty.is_dir()))
                .max_by_key(|d| d.metadata().and_then(|m| m.created()).ok())
                .map(|d| d.path());
            self.dir_stamp = Some(stamp);
        }
        let run = self.latest.as_ref()?;
        let json = prefix(run.join("lan-native.json"))?;
        record(&json, run.file_name()?.to_str()?, self.start, filetime()).map(|r| r.pid)
    }
    fn lan(&mut self, pid: u32) -> Option<()> {
        if self.lan_pid()? != pid {
            return None;
        }
        let run = self.latest.as_ref()?;
        sdl_ready(&prefix(run.join("lan-steam.log"))?).then_some(())
    }

    fn observe(&mut self, events: Vec<Event>, held: u32, now: Instant) -> bool {
        if self.held.replace(held).is_some_and(|old| old != held) {
            return false;
        }
        // A shell command is external even for the same slot. Malformed
        // lines, a matching direct echo and missing evidence prove nothing.
        self.taken_over |= events.iter().any(|event| match *event {
            Event::Shell(_) | Event::Launcher => true,
            Event::Command(id) | Event::Echo(id) => id != held,
            Event::Direct => held != GAME,
            Event::Other => false,
        });
        for event in events {
            // A fresh command after an already confirmed lock could be from
            // another owner, including another direct invocation of steam.exe.
            if self.preheld_game {
                return false;
            }
            match event {
                Event::Other | Event::Command(_) | Event::Shell(_) => return false,
                Event::Launcher if held == GAME => return false,
                Event::Echo(GAME) if self.pending.is_some() => {}
                Event::Echo(id) if id == held && self.pending.is_none() => {}
                Event::Echo(_) => return false,
                Event::Direct if held != GAME => return false,
                _ if self.pending.is_some_and(|(_, prev)| prev != event) => return false,
                _ => {
                    self.pending.get_or_insert((now, event));
                }
            }
        }
        !self
            .pending
            .is_some_and(|(when, _)| now.duration_since(when) > Duration::from_secs(15))
    }
    fn decision(&self, held: u32, d: &Devices) -> Action {
        match self.pending {
            None if self.preheld_game && held == GAME && d.triton_only() => Action::Release,
            Some((_, Event::Direct)) if held == GAME && d.triton_only() => Action::Release,
            Some((_, Event::Launcher))
                if held != GAME && held != 0 && !d.ble2 && (d.usb || d.ble1 || d.receiver) =>
            {
                Action::Reassert(held)
            }
            _ => Action::Stop,
        }
    }

    pub fn tick(&mut self, held: Option<u32>) -> Action {
        if self.finished {
            return Action::Stop;
        }
        if held.is_none() || held == Some(0) || self.held.is_some_and(|old| Some(old) != held) {
            self.finished = true;
            return Action::Stop;
        }
        let action = match self.check(held).unwrap_or(Action::Stop) {
            Action::Stop if self.taken_over => Action::TakenOver,
            action => action,
        };
        self.finished = action != Action::None;
        action
    }
    fn check(&mut self, held: Option<u32>) -> Option<Action> {
        let held = held.filter(|id| *id != 0)?;
        let events = self.console.appended()?;
        let now = Instant::now();
        if !self.observe(events, held, now) {
            return None;
        }
        let (active, games) = running(&self.launcher)?;
        if games.is_empty() && !active || games.len() > 1 {
            return None;
        }
        if let [pid] = games.as_slice() {
            // Wait for the launcher to finish writing its record and for any
            // external ownership change to arrive before requesting an action.
            let ready = self.preheld_game
                || self.pending.is_some_and(|(since, _)| {
                    now.duration_since(since) >= Duration::from_millis(400)
                });
            if ready && self.console.fragment.is_empty() && self.lan(*pid).is_some() {
                let d = devices(false)?;
                // Enumeration may take time. Recheck for a takeover before dispatch.
                let extra = self.console.appended()?;
                if !extra.is_empty() || !self.console.fragment.is_empty() {
                    self.observe(extra, held, Instant::now());
                    return None;
                }
                return Some(self.decision(held, &d));
            }
        }
        Some(Action::None)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    #[ignore = "requires a live controller"]
    fn live_device() {
        println!("{}", device_status());
    }
    #[test]
    fn only_online_triton() {
        let mut d = Devices::default();
        d.add(0x1303, None);
        d.add(0x1304, None);
        assert!(!d.triton_only());
        assert!(!d.label().contains("蓝牙"));
        d.add(0x1303, Some(77));
        assert!(d.triton_only());
        assert!(d.label().contains("77%"));
        d.add(0x1106, Some(40));
        assert!(!d.triton_only());
        let mut other = Devices {
            other: true,
            ..Default::default()
        };
        assert!(other.third_party_only());
        other.add(0x1302, None);
        assert!(!other.third_party_only());
    }
    #[test]
    fn session_evidence() {
        let data = br#"{"runId":"abc","creation":"123","pid":42}"#;
        assert_eq!(
            record(data, "abc", 100, 124),
            Some(LanRecord {
                pid: 42,
                created: 123
            })
        );
        assert_eq!(record(data, "abc", 124, 125), None);
        assert_eq!(record(data, "abc", 100, 122), None);
        assert_eq!(record(data, "def", 100, 124), None);
        assert!(sdl_ready(b"LANSTEAM|PAD_SDL init=1\r\n"));
        assert!(!sdl_ready(b"LANSTEAM|PAD_SDL init=10"));
    }
    fn fixture() -> Guard {
        let root = std::env::temp_dir().join(format!("scs-guard-test-{}", std::process::id()));
        Guard::new(&root, &root.join("fixture.exe"))
    }
    #[test]
    fn ownership() {
        let shell = parse("ExecCommandLine: steam.exe -- steam://forceinputappid/2622380").unwrap();
        let own = parse("ExecCommandLine: steam.exe steam://forceinputappid/2622380").unwrap();
        let echo = parse("ExecuteSteamURL: steam://forceinputappid/2622380").unwrap();
        let mut g = fixture();
        let now = Instant::now();
        let bt = Devices {
            ble2: true,
            ..Default::default()
        };
        let usb = Devices {
            usb: true,
            ..Default::default()
        };
        assert!(g.observe(vec![shell, echo], 400, now));
        assert_eq!(g.decision(400, &bt), Action::Stop);
        assert_eq!(g.decision(400, &usb), Action::Reassert(400));
        assert!(!g.observe(vec![Event::Other], 400, now));
        let mut g = fixture();
        assert!(g.observe(vec![own, echo], GAME, now));
        assert_eq!(g.decision(GAME, &bt), Action::Release);
        assert_eq!(g.decision(GAME, &usb), Action::Stop);
        assert!(!g.observe(vec![shell], GAME, now));
        assert_eq!(g.tick(None), Action::Stop);
        assert_eq!(g.tick(Some(GAME)), Action::Stop);
    }
    #[test]
    fn prelaunch_ownership_requires_gui_and_log_and_no_takeover() {
        let root =
            std::env::temp_dir().join(format!("scs-session-{}-{}", std::process::id(), filetime()));
        let logs = root.join("logs");
        let path = logs.join("console_log.txt");
        fs::create_dir(&root).unwrap();
        fs::create_dir(&logs).unwrap();
        let direct = "ExecCommandLine: steam.exe steam://forceinputappid/2622380\nExecuteSteamURL: steam://forceinputappid/2622380\n";
        fs::write(&path, direct).unwrap();
        let make = |held| Guard::new_with_held(&root, &root.join("fixture.exe"), held);
        let bt = Devices {
            ble2: true,
            ..Default::default()
        };
        let mut g = make(Some(GAME));
        assert_eq!(g.decision(GAME, &bt), Action::Release);
        assert_eq!(make(None).tick(Some(GAME)), Action::Stop);
        assert_eq!(make(Some(GAME)).tick(None), Action::Stop);
        assert_eq!(make(Some(GAME)).tick(Some(400)), Action::Stop);
        assert!(!g.observe(vec![Event::Launcher], GAME, Instant::now()));
        for takeover in [
            "ExecCommandLine: steam.exe -- steam://forceinputappid/2622380\nExecuteSteamURL: steam://forceinputappid/2622380\n",
            "ExecCommandLine: steam.exe steam://forceinputappid/0\n",
            "ExecuteSteamURL: steam://forceinputappid/400\n",
        ] {
            fs::write(&path,format!("{direct}{takeover}")).unwrap();
            assert_eq!(make(Some(GAME)).decision(GAME,&bt),Action::Stop);
        }
        fs::remove_file(path).unwrap();
        fs::remove_dir(logs).unwrap();
        fs::remove_dir(root).unwrap();
    }
    #[test]
    fn explicit_takeover_forgets_slot_but_uncertainty_only_stops() {
        use std::io::Write;
        let path = std::env::temp_dir().join(format!(
            "scs-takeover-{}-{}",
            std::process::id(),
            filetime()
        ));
        let mut f = File::create_new(&path).unwrap();
        for (command, expected) in [
            (
                "ExecCommandLine: steam.exe -- steam://forceinputappid/2622380",
                Action::TakenOver,
            ),
            (
                "ExecCommandLine: steam.exe steam://forceinputappid/400",
                Action::TakenOver,
            ),
            (
                "ExecuteSteamURL: steam://forceinputappid/0",
                Action::TakenOver,
            ),
            (
                "ExecCommandLine: steam.exe steam://forceinputappid/invalid",
                Action::Stop,
            ),
            (
                "ExecuteSteamURL: steam://forceinputappid/2622380",
                Action::Stop,
            ),
        ] {
            let mut guard = fixture();
            guard.preheld_game = true;
            guard.held = Some(GAME);
            guard.console = Tail::new(path.clone());
            writeln!(f, "{command}").unwrap();
            assert_eq!(guard.tick(Some(GAME)), expected);
            assert_eq!(guard.tick(Some(GAME)), Action::Stop);
        }
        drop(f);
        fs::remove_file(path).unwrap();
    }
    #[test]
    fn skip_history_and_join_partial_lines() {
        use std::io::Write;
        let path =
            std::env::temp_dir().join(format!("scs-tail-{}-{}", std::process::id(), filetime()));
        let mut f = File::create_new(&path).unwrap();
        writeln!(f, "ExecCommandLine: steam://forceinputappid/0").unwrap();
        let mut tail = Tail::new(path.clone());
        write!(f, "ExecCommandLine: steam://forceinput").unwrap();
        assert!(tail.appended().unwrap().is_empty());
        writeln!(f, "appid/2622380").unwrap();
        assert_eq!(tail.appended().unwrap(), vec![Event::Direct]);
        assert!(tail.appended().unwrap().is_empty());
        drop(f);
        fs::remove_file(path).unwrap();
    }
}
