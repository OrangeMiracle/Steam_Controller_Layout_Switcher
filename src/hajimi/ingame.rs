//! Optional presence for the source AppID of an active layout lock.
//! Only the disposable child receives the AppID and loads Steamworks.
use super::*;

use std::{
    io::{Read, Write},
    os::windows::{
        ffi::{OsStrExt, OsStringExt},
        io::AsRawHandle,
        process::CommandExt,
    },
    process::{self, Child, Stdio},
    sync::{
        mpsc::{self, Receiver, RecvTimeoutError, Sender},
        Mutex,
    },
    thread,
    time::{Duration, Instant},
};
use windows_sys::Win32::{
    Security::{
        Cryptography::{szOID_ORGANIZATION_NAME, CertGetNameStringW, CERT_NAME_ATTR_TYPE},
        WinTrust::*,
    },
    System::{LibraryLoader::*, SystemInformation::GetSystemDirectoryW},
};

const WORKER: &str = "--ingame-worker";

const ATTEMPT: &str = "正在尝试连接 Steam 游戏状态。";
const READY: &str = "Steam API 已初始化，无法确认好友列表显示。";
const FAILED: &str = "游戏状态助手启动失败或已断开。";
const ENDED: &str = "本次游戏状态联动已结束。";
const GRACE: Duration = Duration::from_secs(15);
const TICK: Duration = Duration::from_secs(1);

#[derive(Default)]
struct State {
    generation: u64,
    // Dropping the sole sender wakes the observer, including during startup.
    cancel: Option<Sender<()>>,
    message: &'static str,
    app: Option<u32>,
}
impl State {
    fn stop(&mut self) {
        self.generation = self.generation.wrapping_add(1);
        self.cancel = None;
        self.app = None;
        self.message = "";
    }
    fn diagnostics(&self) -> String {
        match self.app {
            Some(app) => format!("AppID {app} · {}", self.message),
            None => self.message.to_owned(),
        }
    }
    fn report(&mut self, generation: u64, message: &'static str) {
        if self.generation == generation {
            self.message = message;
        }
    }
}
static STATE: Mutex<State> = Mutex::new(State {
    generation: 0,
    cancel: None,
    message: "",
    app: None,
});

pub fn ingame_diagnostics() -> String {
    STATE.lock().unwrap().diagnostics()
}
pub fn stop_ingame() {
    STATE.lock().unwrap().stop();
}

fn valid_app(app: u32) -> bool {
    !matches!(
        app,
        0 | 7 | 760 | 769 | 228980 | 241100 | 413080 | 413090 | 443510 | 0x8000_0000..
    )
}

fn target(lib: &Library, app: u32) -> Result<(), &'static str> {
    let game = lib
        .games
        .iter()
        .find(|g| g.id == app)
        .ok_or("未找到锁定方案对应的游戏。")?;
    if game.shortcut {
        return Err("非 Steam 快捷方式不支持游戏状态联动。");
    }
    let name = game.name.to_ascii_lowercase();
    if !valid_app(app)
        || [
            "steam linux runtime",
            "steamworks common redistributables",
            "proton ",
            "proton-",
        ]
        .iter()
        .any(|p| name.starts_with(p))
    {
        return Err("Steam 内部布局、工具或无效 AppID 不支持游戏状态联动。");
    }
    Ok(())
}

// Serialize helper lifetimes off the UI thread. Stale lock requests are
// discarded before spawning and again before sending the startup byte.
static HELPER: Mutex<()> = Mutex::new(());
pub fn start_ingame(lib: &Library, app: u32) {
    let (tx, rx) = mpsc::channel();
    let generation = {
        let mut state = STATE.lock().unwrap();
        state.stop();
        if let Err(reason) = target(lib, app) {
            state.message = reason;
            return;
        }
        state.app = Some(app);
        state.message = ATTEMPT;
        state.cancel = Some(tx);
        state.generation
    };
    let session = Session {
        root: lib.root.clone(),
        account: lib.account,
        app,
        generation,
    };
    if thread::Builder::new()
        .name("lock-status".into())
        .spawn(move || {
            let _exclusive = HELPER.lock().unwrap();
            if !session.current() {
                return;
            }
            let outcome = session.observe(rx);
            STATE.lock().unwrap().report(generation, outcome);
        })
        .is_err()
    {
        STATE.lock().unwrap().report(generation, FAILED);
    }
}

struct Session {
    root: PathBuf,
    account: u32,
    app: u32,
    generation: u64,
}
impl Session {
    fn current(&self) -> bool {
        STATE.lock().unwrap().generation == self.generation
    }
    fn observe(&self, rx: Receiver<()>) -> &'static str {
        if crate::scan::active_for(&self.root) != Some(self.account) {
            return failure(Some(4));
        }
        if !self.current() {
            return ENDED;
        }
        let Some(mut worker) = self.spawn() else {
            return FAILED;
        };
        let start = Instant::now();
        let (tx, ack) = mpsc::channel();
        let mut output = worker.stdout.take().unwrap();
        let reader = thread::Builder::new().spawn(move || {
            let mut byte = [0];
            if output.read_exact(&mut byte).is_ok() && byte == [1] {
                let _ = tx.send(());
            }
        });
        let mut ready = false;
        let mut last_check = Instant::now();
        let outcome = loop {
            if rx.recv_timeout(if ready { Duration::from_secs(5) } else { TICK })
                != Err(RecvTimeoutError::Timeout)
            {
                break ENDED;
            }
            if last_check.elapsed() >= Duration::from_secs(5) {
                last_check = Instant::now();
                if crate::scan::active_for(&self.root) != Some(self.account) {
                    break failure(Some(4));
                }
            }
            match worker.try_wait() {
                Ok(Some(status)) => return failure(status.code()),
                Err(_) => break FAILED,
                _ => {}
            }
            if !ready && ack.try_recv().is_ok() {
                ready = true;
                STATE.lock().unwrap().report(self.generation, READY);
            }
            if reader.is_err() {
                break FAILED;
            }
            if !ready && start.elapsed() > GRACE {
                break "等待助手初始化超时，已停止本轮尝试。";
            }
        };
        // EOF requests Shutdown. Only terminate our own stuck helper.
        drop(worker.stdin.take());
        for _ in 0..20 {
            if matches!(worker.try_wait(), Ok(Some(_))) {
                return outcome;
            }
            thread::sleep(Duration::from_millis(100));
        }
        let _ = worker.kill();
        let _ = worker.wait();
        outcome
    }

    fn spawn(&self) -> Option<Child> {
        let mut system = [0; 512];
        let n = unsafe { GetSystemDirectoryW(system.as_mut_ptr(), system.len() as u32) } as usize;
        if n == 0 || n >= system.len() {
            return None;
        }
        let mut cmd = Command::new(env::current_exe().ok()?);
        crate::platform::prepare_child(&mut cmd);
        cmd.arg(WORKER)
            .arg(self.app.to_string())
            .arg(self.account.to_string())
            .arg(&self.root)
            .creation_flags(0x08000000)
            .env("SteamAppId", self.app.to_string())
            .env("SteamGameId", self.app.to_string())
            .current_dir(std::ffi::OsString::from_wide(&system[..n]))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        let mut worker = cmd.spawn().ok()?;
        let authorized = {
            let state = STATE.lock().unwrap();
            state.generation == self.generation && worker.stdin.as_mut()?.write_all(&[1]).is_ok()
        };
        if !authorized {
            drop(worker.stdin.take());
            let _ = worker.wait();
            return None;
        }
        Some(worker)
    }
}
fn failure(code: Option<i32>) -> &'static str {
    match code {
        Some(2) => "未找到可用的 Steam API 组件，请检查 Steam 库清单和游戏安装。",
        Some(5) => "无法限制 DLL 搜索目录，助手已停止。",
        Some(6) => "Steam API 路径不受支持或文件无法安全打开。",
        Some(7) => "Steam API 未通过 Valve 签名验证。",
        Some(8) => "已验证签名，但加载 Steam API 动态库失败。",
        Some(9) => "Steam API 缺少初始化或关闭入口。",
        Some(3) => "Steam API 初始化失败，请检查 Steam 登录与游戏许可。",
        Some(4) => "Steam 登录账号或目录不匹配，联动已停止。",
        _ => FAILED,
    }
}

/// Call before the GUI singleton or GTK initialization.
pub fn run_ingame_worker() -> bool {
    let mut args = env::args_os().skip(1);
    if !args.next().is_some_and(|a| a == WORKER) {
        return false;
    }
    let app = args.next().and_then(|a| a.to_str()?.parse::<u32>().ok());
    let account = args.next().and_then(|a| a.to_str()?.parse::<u32>().ok());
    let (Some(app), Some(account), Some(root), None) = (app, account, args.next(), args.next())
    else {
        process::exit(1)
    };
    let expected = app.to_string();
    if !valid_app(app)
        || account == 0
        || !Path::new(&root).is_absolute()
        || !["SteamAppId", "SteamGameId"]
            .iter()
            .all(|k| env::var(k).ok().as_deref() == Some(expected.as_str()))
    {
        process::exit(1)
    }
    let mut byte = [0];
    if io::stdin().read_exact(&mut byte).is_err() || byte != [1] {
        process::exit(1)
    }
    let (tx, rx) = mpsc::channel();
    // EOF is delivered even on parent crash. Fail closed if Steamworks hangs
    // during initialization or shutdown after that EOF.
    thread::spawn(move || {
        let _ = io::stdin().read(&mut byte);
        let _ = tx.send(());
        thread::sleep(Duration::from_secs(3));
        process::exit(1);
    });
    process::exit(worker(Path::new(&root), account, app, rx));
}

fn worker(root: &Path, account: u32, app: u32, rx: Receiver<()>) -> i32 {
    if crate::scan::active_for(root) != Some(account) {
        return 4;
    }
    if unsafe { SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32) } == 0 {
        return 5;
    }
    let Some(path) = game_api(&crate::scan::libraries(root), app) else {
        return 2;
    };
    let (init, shutdown) = match load(&path) {
        Ok(api) => api,
        Err(code) => return code,
    };
    if rx.try_recv().is_ok() || crate::scan::active_for(root) != Some(account) {
        return 4;
    }
    api_session(
        || unsafe { init() },
        || unsafe { shutdown() },
        io::stdout().lock(),
        rx,
    )
}

fn api_session(
    init: impl FnOnce() -> bool,
    shutdown: impl FnOnce(),
    mut stdout: impl Write,
    rx: Receiver<()>,
) -> i32 {
    if !init() {
        return 3;
    }
    if stdout.write_all(&[1]).and_then(|_| stdout.flush()).is_ok() {
        let _ = rx.recv();
    }
    shutdown();
    0
}

fn install(apps: &Path, app: u32) -> Option<PathBuf> {
    let path = apps.join(format!("appmanifest_{app}.acf"));
    let mut text = String::new();
    fs::File::open(path)
        .ok()?
        .take(1_048_577)
        .read_to_string(&mut text)
        .ok()?;
    if text.len() > 1_048_576 {
        return None;
    }
    let tree = crate::convert::parse(text.trim_start_matches('\u{feff}')).ok()?;
    let state = group(&tree, "AppState")?;
    if field(state, "appid") != app.to_string() || matches!(field(state, "StateFlags"), "0" | "1") {
        return None;
    }
    let dir = field(state, "installdir");
    if dir.is_empty() || dir.contains(['/', '\\', ':']) || dir.ends_with(['.', ' ']) {
        return None;
    }
    Some(apps.join("common").join(dir))
}

fn game_api(libraries: &[PathBuf], app: u32) -> Option<PathBuf> {
    // The component source never changes the AppID passed to Steamworks.
    for source in [app, crate::guard::GAME] {
        let mut dirs = libraries.iter().filter_map(|apps| install(apps, source));
        if let Some(base) = dirs.next() {
            if dirs.next().is_some() {
                return None;
            }
            for sub in [
                "Game",
                "",
                "bin/win64",
                "bin/x64",
                "bin",
                "x64",
                "Binaries/Win64",
            ] {
                let path = base.join(sub).join("steam_api64.dll");
                if path.is_file() {
                    return Some(path);
                }
            }
        }
        if app == crate::guard::GAME {
            break;
        }
    }
    None
}

type Init = unsafe extern "C" fn() -> bool;
type Shutdown = unsafe extern "C" fn();

fn load(path: &Path) -> Result<(Init, Shutdown), i32> {
    use std::path::{Component, Prefix};
    if !path.is_absolute()
        || !matches!(path.components().next(),Some(Component::Prefix(p)) if matches!(p.kind(),Prefix::Disk(_)))
    {
        return Err(6);
    }
    for p in path.ancestors() {
        if p.symlink_metadata().map_err(|_| 6)?.file_attributes() & 0x400 != 0 {
            return Err(6);
        }
    }
    // Deny write/delete sharing until the signed image has been mapped.
    let file = fs::OpenOptions::new()
        .read(true)
        .share_mode(1)
        .open(path)
        .map_err(|_| 6)?;
    let wide: Vec<_> = path.as_os_str().encode_wide().chain([0]).collect();
    if !trusted(&file, &wide) {
        return Err(7);
    }
    // Exact absolute DLL path, only system dependencies. The worker exits
    // directly after Shutdown, keeping this module mapped for both calls.
    unsafe {
        let dll = LoadLibraryExW(
            wide.as_ptr(),
            std::ptr::null_mut(),
            LOAD_LIBRARY_SEARCH_SYSTEM32,
        );
        if dll.is_null() {
            return Err(8);
        }
        let init = GetProcAddress(dll, c"SteamAPI_Init".as_ptr().cast()).ok_or(9)?;
        let shutdown = GetProcAddress(dll, c"SteamAPI_Shutdown".as_ptr().cast()).ok_or(9)?;
        Ok((
            std::mem::transmute::<unsafe extern "system" fn() -> isize, Init>(init),
            std::mem::transmute::<unsafe extern "system" fn() -> isize, Shutdown>(shutdown),
        ))
    }
}

fn trusted(file: &fs::File, wide: &[u16]) -> bool {
    use std::{
        mem::{size_of, zeroed},
        ptr::null_mut,
    };
    // Use the leaf signer from the very chain WinVerifyTrust validated.
    unsafe {
        let mut info = WINTRUST_FILE_INFO {
            cbStruct: size_of::<WINTRUST_FILE_INFO>() as u32,
            pcwszFilePath: wide.as_ptr(),
            hFile: file.as_raw_handle(),
            pgKnownSubject: null_mut(),
        };
        let mut action = WINTRUST_ACTION_GENERIC_VERIFY_V2;
        let mut data = WINTRUST_DATA {
            cbStruct: size_of::<WINTRUST_DATA>() as u32,
            dwUIChoice: WTD_UI_NONE,
            dwUnionChoice: WTD_CHOICE_FILE,
            Anonymous: WINTRUST_DATA_0 { pFile: &mut info },
            dwStateAction: WTD_STATEACTION_VERIFY,
            dwProvFlags: WTD_CACHE_ONLY_URL_RETRIEVAL | WTD_DISABLE_MD2_MD4,
            ..zeroed()
        };
        let valid = WinVerifyTrustEx(null_mut(), &mut action, &mut data) == 0
            && !data.hWVTStateData.is_null()
            && (|| {
                let provider = WTHelperProvDataFromStateData(data.hWVTStateData);
                if provider.is_null() {
                    return false;
                }
                let signer = WTHelperGetProvSignerFromChain(provider, 0, 0, 0);
                if signer.is_null() {
                    return false;
                }
                let cert = WTHelperGetProvCertFromChain(signer, 0);
                if cert.is_null() || (*cert).pCert.is_null() {
                    return false;
                }
                let mut name = [0; 128];
                let n = CertGetNameStringW(
                    (*cert).pCert,
                    CERT_NAME_ATTR_TYPE,
                    0,
                    szOID_ORGANIZATION_NAME.cast(),
                    name.as_mut_ptr(),
                    name.len() as u32,
                ) as usize;
                n > 1
                    && n <= name.len()
                    && matches!(
                        String::from_utf16_lossy(&name[..n - 1]).as_str(),
                        "Valve Corp." | "Valve Corporation"
                    )
            })();
        data.dwStateAction = WTD_STATEACTION_CLOSE;
        WinVerifyTrustEx(null_mut(), &mut action, &mut data);
        valid
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn shutdown_only_after_successful_init_including_parent_disconnect() {
        let mut output = Vec::new();
        let (tx, rx) = mpsc::channel();
        drop(tx);
        let mut stopped = false;
        assert_eq!(api_session(|| true, || stopped = true, &mut output, rx), 0);
        assert!(stopped);
        assert_eq!(output, [1]);
        output.clear();
        let (_tx, rx) = mpsc::channel();
        assert_eq!(api_session(|| false, || panic!(), &mut output, rx), 3);
        assert!(output.is_empty());
    }
    #[test]
    fn cancellation_rejects_stale_results() {
        let (tx, rx) = mpsc::channel();
        let mut state = State {
            app: Some(4000),
            cancel: Some(tx),
            message: ATTEMPT,
            ..State::default()
        };
        assert!(state.diagnostics().contains("4000"));
        state.stop();
        assert!(rx.recv().is_err());
        state.report(0, READY);
        assert!(state.diagnostics().is_empty());
    }

    #[test]
    fn only_original_steam_game_is_eligible_even_if_not_installed() {
        let mut lib = Library {
            root: PathBuf::new(),
            account: 42,
            config: PathBuf::new(),
            follows_preferences: false,
            games: vec![crate::Game {
                id: 12345,
                name: "My game".into(),
                installed: false,
                shortcut: false,
                config_key: None,
                layout: None,
            }],
        };
        assert!(target(&lib, 12345).is_ok());
        assert!(target(&lib, 400).is_err());
        lib.games[0].shortcut = true;
        assert!(target(&lib, 12345).is_err());
        lib.games[0].shortcut = false;
        for id in [
            0, 7, 760, 769, 228980, 241100, 413080, 413090, 443510, 0x80000001,
        ] {
            lib.games[0].id = id;
            assert!(target(&lib, id).is_err());
        }
    }

    #[test]
    fn manifest_lookup_is_bounded_and_signature_is_mandatory() {
        let dir = env::temp_dir().join(format!(
            "scs-component-{}-{}",
            process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let libs = std::slice::from_ref(&dir);
        let create = |sub: &str| {
            let folder = dir.join("common").join(sub);
            fs::create_dir_all(&folder).unwrap();
            let path = folder.join("steam_api64.dll");
            fs::write(&path, b"invalid").unwrap();
            path
        };
        let write = |app: u32, id: u32, folder: &str| {
            fs::write(
                dir.join(format!("appmanifest_{app}.acf")),
                format!(
                    r#""AppState" {{ "appid" "{id}" "StateFlags" "4" "installdir" "{folder}" }}"#
                ),
            )
            .unwrap();
        };
        let fallback = create("ELDEN RING NIGHTREIGN/Game");
        assert!(game_api(libs, 12345).is_none());
        write(2622380, 2622380, "ELDEN RING NIGHTREIGN");
        assert_eq!(game_api(libs, 12345), Some(fallback.clone()));
        assert_eq!(game_api(libs, 2622380), Some(fallback));
        let own = create("Example/bin/win64");
        for bad in ["..", "../Example", "C:/Example", "Example.", "Example "] {
            write(12345, 12345, bad);
            assert!(install(&dir, 12345).is_none());
        }
        write(12345, 400, "Example");
        assert!(install(&dir, 12345).is_none());
        write(12345, 12345, "Example");
        assert_eq!(game_api(libs, 12345), Some(own.clone()));
        assert!(matches!(load(&own), Err(7)));
        assert!(game_api(&[dir.clone(), dir.clone()], 12345).is_none());
        fs::remove_dir_all(dir).unwrap();
    }
}
