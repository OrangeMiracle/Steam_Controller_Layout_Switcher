pub(crate) mod fetch;
pub(crate) mod schemes;
mod shortcuts;
use crate::convert::{parse, Node, Value};
pub(crate) use shortcuts::safe_key;
use shortcuts::Shortcuts;
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    path::{Path, PathBuf},
};

#[derive(Clone, Debug)]
pub struct Library {
    pub root: PathBuf,
    pub follows_preferences: bool,
    pub account: u32,
    pub config: PathBuf,
    pub games: Vec<Game>,
}
#[derive(Clone, Debug)]
pub struct Game {
    pub id: u32,
    pub name: String,
    pub installed: bool,
    pub shortcut: bool,
    /// Exact directory/index key. None when the mapping cannot be trusted.
    pub config_key: Option<String>,
    pub layout: Option<Layout>,
}
#[derive(Clone, Debug)]
pub struct Layout {
    pub path: PathBuf,
    pub title: String,
    pub siapi: bool,
}

#[cfg(all(windows, not(test)))]
fn registry(key: &str, field: &str, kind: u32) -> Option<Vec<u16>> {
    #[link(name = "advapi32")]
    extern "system" {
        fn RegGetValueW(
            hkey: isize,
            key: *const u16,
            field: *const u16,
            flags: u32,
            ty: *mut u32,
            data: *mut u16,
            len: *mut u32,
        ) -> i32;
    }
    let wide = |s: &str| s.encode_utf16().chain([0]).collect::<Vec<_>>();
    let mut data = vec![0; 32768];
    let mut len = (data.len() * 2) as u32;
    // HKCU, restricted to REG_SZ or REG_DWORD by the caller.
    let status = unsafe {
        RegGetValueW(
            -2147483647,
            wide(key).as_ptr(),
            wide(field).as_ptr(),
            kind,
            std::ptr::null_mut(),
            data.as_mut_ptr(),
            &mut len,
        )
    };
    if status != 0 {
        return None;
    }
    data.truncate(len as usize / 2);
    Some(data)
}

#[cfg(all(windows, not(test)))]
fn registered_client() -> Option<(PathBuf, u32)> {
    use std::os::windows::ffi::OsStringExt;
    let mut path = registry(r"Software\Valve\Steam", "SteamPath", 2)?;
    if path.last() == Some(&0) {
        path.pop();
    }
    let root = PathBuf::from(std::ffi::OsString::from_wide(&path));
    let active = registry(r"Software\Valve\Steam\ActiveProcess", "ActiveUser", 16)
        .filter(|x| x.len() == 2)
        .map(|x| u32::from(x[0]) | (u32::from(x[1]) << 16))
        .unwrap_or(0);
    Some((root, active))
}

#[cfg(test)]
thread_local! {
    static MOCK_CLIENT: std::cell::RefCell<Option<(PathBuf,u32)>> = const {std::cell::RefCell::new(None)};
}

#[cfg(test)]
fn registered_client() -> Option<(PathBuf, u32)> {
    MOCK_CLIENT.with_borrow(Clone::clone)
}

#[cfg(any(windows, test))]
pub(crate) fn active_for(root: &Path) -> Option<u32> {
    let (registered, active) = registered_client()?;
    if active == 0 || !registered.is_absolute() {
        return None;
    }
    if registered == root || registered.canonicalize().ok()? == root.canonicalize().ok()? {
        Some(active)
    } else {
        None
    }
}

#[cfg(all(not(windows), not(test)))]
fn active_for(_: &Path) -> Option<u32> {
    None
}

#[cfg(windows)]
fn automatic() -> Result<(PathBuf, Option<u32>), String> {
    if let Some((root, active)) = registered_client() {
        if root.is_absolute() && root.join("steamapps").is_dir() {
            return Ok((normalize_root(&root)?, (active != 0).then_some(active)));
        }
    }
    choose_root(
        ["ProgramFiles(x86)", "ProgramFiles"]
            .into_iter()
            .filter_map(env::var_os)
            .map(|p| PathBuf::from(p).join("Steam")),
    )
}

#[cfg(not(windows))]
fn automatic() -> Result<(PathBuf, Option<u32>), String> {
    let mut paths = Vec::new();
    if let Some(home) = env::var_os("HOME").map(PathBuf::from) {
        for suffix in [
            ".steam/steam",
            ".steam/root",
            ".steam/debian-installation",
            ".local/share/Steam",
            ".local/share/steam",
            "snap/steam/common/.local/share/Steam",
            "snap/steam/common/.steam/steam",
            "snap/steam/common/.steam/root",
            "snap/steam/current/.local/share/Steam",
            ".var/app/com.valvesoftware.Steam/.steam/root",
            ".var/app/com.valvesoftware.Steam/.local/share/Steam",
            ".var/app/com.valvesoftware.Steam/.steam/steam",
        ] {
            paths.push(home.join(suffix));
        }
    }
    if let Some(data) = env::var_os("XDG_DATA_HOME") {
        paths.push(PathBuf::from(data).join("Steam"));
    }
    choose_root(paths)
}

/// Resolve installation aliases once, before enforcing link isolation below it.
pub(crate) fn normalize_root(path: &Path) -> Result<PathBuf, String> {
    if !path.is_absolute() || !path.join("steamapps").is_dir() {
        return Err(format!(
            "请选择包含 steamapps 的 Steam 安装目录（{}）",
            path.display()
        ));
    }
    let canonical = path
        .canonicalize()
        .map_err(|e| format!("无法确认 Steam 安装目录（{}）{e}", path.display()))?;
    #[cfg(windows)]
    if let Some(drive) = canonical
        .to_str()
        .and_then(|p| p.strip_prefix(r"\\?\"))
        .filter(|s| s.as_bytes().get(1) == Some(&b':'))
    {
        return Ok(PathBuf::from(drive));
    }
    Ok(canonical)
}

fn choose_root(paths: impl IntoIterator<Item = PathBuf>) -> Result<(PathBuf, Option<u32>), String> {
    let roots: BTreeSet<_> = paths
        .into_iter()
        .filter_map(|p| normalize_root(&p).ok())
        .collect();
    if roots.len() != 1 {
        return Err("未找到唯一的 Steam 安装目录，请在设置中手动选择，或指定 --root".into());
    }
    Ok((roots.into_iter().next().unwrap(), None))
}

fn id(s: &str) -> Option<u32> {
    s.parse()
        .ok()
        .filter(|n: &u32| *n != 0 && n.to_string() == s)
}

fn value<'a>(n: &'a Node, key: &str) -> Option<&'a Value> {
    n.iter()
        .find(|(k, _)| k.eq_ignore_ascii_case(key))
        .map(|(_, v)| v)
}
fn block<'a>(n: &'a Node, key: &str) -> Option<&'a Node> {
    match value(n, key)? {
        Value::Block(b) => Some(b),
        _ => None,
    }
}
fn field<'a>(n: &'a Node, key: &str) -> &'a str {
    match value(n, key) {
        Some(Value::Text(s)) => s.trim(),
        _ => "",
    }
}
fn vdf(path: &Path) -> Result<Node, String> {
    let s = fs::read_to_string(path).map_err(|e| format!("{} {e}", path.display()))?;
    parse(s.trim_start_matches('\u{feff}'))
}

pub(crate) fn libraries(root: &Path) -> Vec<PathBuf> {
    let mut apps = vec![root.join("steamapps")];
    for file in ["steamapps/libraryfolders.vdf", "config/libraryfolders.vdf"] {
        let Ok(n) = vdf(&root.join(file)) else {
            continue;
        };
        for (key, v) in block(&n, "libraryfolders").unwrap_or(&n) {
            if key.parse::<u32>().is_err() {
                continue;
            }
            let raw = match v {
                Value::Text(t) => t.as_str(),
                Value::Block(b) => field(b, "path"),
            };
            let path = Path::new(raw).join("steamapps");
            if path.is_absolute()
                && path.is_dir()
                && !apps
                    .iter()
                    .any(|p| p == &path || p.canonicalize().ok() == path.canonicalize().ok())
            {
                apps.push(path);
            }
        }
        break;
    }
    apps
}

fn login(root: &Path) -> Result<Option<u32>, String> {
    let file = root.join("config/loginusers.vdf");
    if !crate::deploy::inspect(&file, false)? {
        return Ok(None);
    }
    let n = vdf(&file)?;
    let users = block(&n, "users").ok_or("无法识别 Steam 登录记录")?;
    let mut ranked = Vec::new();
    for (sid, user) in users {
        let Value::Block(info) = user else {
            return Err("登录记录无效".into());
        };
        let uid = sid
            .parse::<u64>()
            .ok()
            .and_then(|v| v.checked_sub(76561197960265728))
            .and_then(|v| u32::try_from(v).ok())
            .filter(|v| *v != 0)
            .ok_or("SteamID 无效")?;
        let score = (
            field(info, "MostRecent") == "1",
            field(info, "Timestamp").parse::<u64>().unwrap_or_default(),
            field(info, "AutoLogin") == "1",
        );
        ranked.push((score, uid));
    }
    ranked.sort_unstable();
    match ranked.pop() {
        Some((score, _)) if ranked.last().is_some_and(|x| x.0 == score) => {
            Err("多个 Steam 账号的登录记录相同，无法确认当前账号".into())
        }
        Some((_, uid)) => Ok(Some(uid)),
        None => Ok(None),
    }
}

const BASE: &str = "common/Steam Controller Configs";

fn unique_local(root: &Path, apps: &[PathBuf]) -> Result<u32, String> {
    let mut ids = BTreeSet::new();
    for base in std::iter::once(root.join("userdata")).chain(apps.iter().map(|p| p.join(BASE))) {
        let entries = match fs::read_dir(base) {
            Ok(e) => e,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            Err(e) => return Err(e.to_string()),
        };
        for item in entries {
            let item = item.map_err(|e| e.to_string())?;
            if item.path().is_dir() {
                ids.extend(id(&item.file_name().to_string_lossy()));
            }
        }
    }
    if ids.len() != 1 {
        return Err("无法确认唯一的 Steam 账号，请先登录".into());
    }
    Ok(*ids.first().unwrap())
}

fn open(root: Option<&Path>, account: Option<u32>) -> Result<(Library, Vec<PathBuf>), String> {
    let (root, active) = match root {
        Some(p) => {
            let root = normalize_root(p)?;
            let active = active_for(&root);
            (root, active)
        }
        None => automatic()?,
    };
    if !root.is_absolute() || !root.join("steamapps").is_dir() {
        return Err("请指定包含 steamapps 的 Steam 绝对路径".into());
    }
    let apps = libraries(&root);
    let current = match (active, login(&root)?) {
        (Some(a), Some(saved)) if a != saved => {
            return Err("Steam 活动账号与登录记录不一致，请等待登录完成后再刷新".into())
        }
        (Some(a), _) | (_, Some(a)) => a,
        (None, None) => unique_local(&root, &apps)?,
    };
    if account.is_some_and(|a| a != current) {
        return Err("指定账号与当前 Steam 账号不符".into());
    }
    let user = current.to_string();
    let mut candidates = Vec::new();
    for app in &apps {
        let dir = app.join(BASE).join(&user);
        let config = dir.join("config");
        let manifest = app.join("appmanifest_241100.acf").is_file();
        let rank = (
            manifest,
            config.is_dir(),
            dir.is_dir(),
            app == &apps[0] && !manifest && !dir.is_dir(),
        );
        candidates.push((rank, config));
    }
    candidates.sort();
    let (rank, config) = candidates.pop().unwrap();
    if candidates.last().is_some_and(|x| x.0 == rank) {
        return Err("多个 Steam 库包含该账号的手柄配置，无法确定当前库".into());
    }
    if !rank.2 && !root.join("userdata").join(&user).is_dir() {
        return Err("当前 Steam 账号缺少本机数据".into());
    }
    for p in [
        config.parent().unwrap(),
        &config,
        &root.join("userdata").join(&user),
    ] {
        crate::deploy::inspect(p, true)?;
    }
    Ok((
        Library {
            follows_preferences: false,
            root,
            account: current,
            config,
            games: vec![],
        },
        apps,
    ))
}

fn linked(path: &Path) -> bool {
    let Ok(m) = path.symlink_metadata() else {
        return false;
    };
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        m.file_attributes() & 0x400 != 0
    }
    #[cfg(not(windows))]
    {
        m.is_symlink()
    }
}

pub(crate) fn resolve(root: Option<&Path>, account: Option<u32>) -> Result<Library, String> {
    open(root, account).map(|x| x.0)
}

fn title(n: &Node) -> String {
    let raw = field(n, "title");
    let Some(key) = raw.strip_prefix('#') else {
        return raw.into();
    };
    if let Some(loc) = block(n, "localization") {
        let languages = ["schinese", "tchinese", "english"]
            .into_iter()
            .filter_map(|lang| block(loc, lang))
            .chain(loc.iter().filter_map(|(_, v)| match v {
                Value::Block(b) => Some(b),
                _ => None,
            }));
        for lang in languages {
            let translation = field(lang, key);
            if !translation.is_empty() {
                return translation.into();
            }
        }
    }
    if key.eq_ignore_ascii_case("library_controllersavedefaulttitle") {
        "社区默认手柄布局".into()
    } else {
        raw.into()
    }
}

fn siapi(n: &Node) -> bool {
    n.iter().any(|(key, v)| match v {
        Value::Block(b) => (key.eq_ignore_ascii_case("gameactions") && !b.is_empty()) || siapi(b),
        Value::Text(t) => {
            key.eq_ignore_ascii_case("binding")
                && t.split_whitespace().any(|w| {
                    w.eq_ignore_ascii_case("game_action")
                        || w.eq_ignore_ascii_case("game_action_analog")
                })
        }
    })
}

fn inspect(path: PathBuf) -> Option<Layout> {
    if !crate::deploy::inspect(&path, false).ok()? || path.metadata().ok()?.len() > 2_097_152 {
        return None;
    }
    let n = vdf(&path).ok()?;
    let mapping = block(&n, "controller_mappings")?;
    let mut title = title(mapping);
    if title.is_empty() {
        title = path.file_name()?.to_string_lossy().into_owned();
    }
    Some(Layout {
        path,
        title,
        siapi: siapi(mapping),
    })
}

fn template(lib: &Library, key: &str, reference: &str) -> Option<PathBuf> {
    let normalized = reference.replace('\\', "/");
    let (dir, name) = normalized.rsplit_once('/').unwrap_or(("", &normalized));
    if normalized.starts_with('/')
        || name.is_empty()
        || matches!(name, "." | "..")
        || name.contains([':', '\0'])
    {
        return None;
    }
    let mut folder = match dir.to_ascii_lowercase().as_str() {
        "" | "templates" | "controller_base/templates" => {
            lib.root.join("controller_base/templates")
        }
        d if d.to_lowercase() == format!("cloud_{}", key.to_lowercase()) => lib.config.join(key),
        _ => return None,
    };
    folder.push(if name.to_lowercase().ends_with(".vdf") {
        name.to_owned()
    } else {
        format!("{name}.vdf")
    });
    Some(folder)
}

fn workshop(apps: &[PathBuf], published: &str) -> Option<PathBuf> {
    let item = published.parse::<u64>().ok()?;
    if item == 0 || item.to_string() != published {
        return None;
    }
    for app in apps {
        let dir = app.join("workshop/content/241100").join(published);
        let mut files = entries(&dir).filter(|p| {
            p.is_file()
                && p.extension()
                    .is_some_and(|s| s.eq_ignore_ascii_case("vdf") || s.eq_ignore_ascii_case("bin"))
        });
        if let Some(first) = files.next() {
            return files.next().is_none().then_some(first);
        }
    }
    None
}

fn entries(path: &Path) -> impl Iterator<Item = PathBuf> {
    fs::read_dir(path)
        .into_iter()
        .flatten()
        .flatten()
        .map(|e| e.path())
}

const NEPTUNE: &str = "controller_neptune";
const TRITON: &str = "controller_triton";

// An FX autosave belongs to the device named by the index, even if the
// layout's controller_type is Triton. Keep serial casing on Linux.
pub(crate) fn autosave_name(slot: &str) -> Option<String> {
    let lower = slot.to_ascii_lowercase();
    if matches!(lower.as_str(), NEPTUNE | TRITON) {
        Some(format!("{lower}.vdf"))
    } else if lower.starts_with("fx")
        && slot.len() > 2
        && slot
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
    {
        Some(format!("{slot}.vdf"))
    } else {
        None
    }
}

fn autosave(folder: &Path) -> Option<PathBuf> {
    [NEPTUNE, TRITON]
        .into_iter()
        .map(|slot| folder.join(format!("{slot}.vdf")))
        .find(|p| p.is_file())
}

// A broken explicit reference must not silently activate an unrelated autosave.
fn selections(
    lib: &Library,
    apps: &[PathBuf],
    only: Option<u32>,
    shortcuts: &mut Shortcuts,
) -> BTreeMap<u32, Option<PathBuf>> {
    let mut files = entries(&lib.config)
        .filter_map(|path| {
            let stem = path.file_stem()?.to_str()?;
            let lower = stem.to_ascii_lowercase();
            let priority = match lower.strip_prefix("configset_")? {
                NEPTUNE => 1,
                TRITON => 2,
                x if x.starts_with("fx") => 0,
                _ if !shortcuts.names.is_empty() => 3,
                _ => return None,
            };
            let slot = stem["configset_".len()..].to_string();
            (path.extension()?.eq_ignore_ascii_case("vdf")
                && crate::deploy::inspect(&path, false).unwrap_or(false))
            .then_some((priority, slot, path))
        })
        .collect::<Vec<_>>();
    files.sort();
    let mut selected = BTreeMap::new();
    for (priority, slot, file) in files {
        let Ok(n) = vdf(&file) else { continue };
        let Some(config) = block(&n, "controller_config") else {
            continue;
        };
        let mut seen = BTreeSet::new();
        for (key, v) in config {
            let (Some(aid), Value::Block(entry)) = (shortcuts.observe(key, false), v) else {
                continue;
            };
            if shortcuts.names.contains_key(&aid) && !seen.insert(aid) {
                shortcuts.blocked.insert(aid);
                continue;
            }
            if priority == 3
                || only.is_some_and(|game| game != aid)
                || (priority != 0 && selected.contains_key(&aid))
            {
                continue;
            }
            let folder = shortcuts.key(aid).unwrap_or_else(|| aid.to_string());
            let pub_id = field(entry, "workshop");
            let reference = field(entry, "template");
            let path = if !matches!(pub_id, "" | "0") {
                workshop(apps, pub_id)
            } else if !reference.is_empty() {
                template(lib, &folder, reference)
            } else if field(entry, "autosave") == "1" {
                autosave_name(&slot).map(|name| lib.config.join(folder).join(name))
            } else {
                continue;
            };
            // Equal-priority FX devices must agree. Never resolve a conflict
            // by filesystem order or fall back to a generic autosave.
            let current = selected.entry(aid).or_insert_with(|| path.clone());
            if *current != path {
                *current = None;
            }
        }
    }
    selected
}

pub(crate) fn account_apps(n: &Node, ids: &mut BTreeSet<u32>) {
    for (key, v) in n {
        if let Value::Block(children) = v {
            if key.eq_ignore_ascii_case("apps") {
                ids.extend(children.iter().filter_map(|(key, _)| id(key)));
            } else {
                account_apps(children, ids)
            }
        }
    }
}

fn manifests(apps: &[PathBuf]) -> BTreeMap<u32, String> {
    let mut installed = BTreeMap::new();
    for path in apps.iter().flat_map(|p| entries(p)) {
        let Some(aid) = path
            .file_name()
            .and_then(|s| s.to_str())
            .and_then(|s| s.strip_prefix("appmanifest_")?.strip_suffix(".acf"))
            .and_then(id)
        else {
            continue;
        };
        let Ok(n) = vdf(&path) else { continue };
        let Some(state) = block(&n, "AppState") else {
            continue;
        };
        if id(field(state, "appid")) != Some(aid) || matches!(field(state, "StateFlags"), "0" | "1")
        {
            continue;
        }
        installed
            .entry(aid)
            .or_insert_with(|| field(state, "name").into());
    }
    installed
}

pub fn scan(root: Option<&Path>, account: Option<u32>) -> Result<Library, String> {
    let (mut lib, mut apps) = open(root, account)?;
    apps.sort_by_key(|p| !lib.config.starts_with(p));
    let mut installed = manifests(&apps);
    let mut shortcuts = Shortcuts::read(&lib);
    let folders: Vec<_> = entries(&lib.config)
        .filter(|p| p.is_dir() && !linked(p))
        .collect();
    for folder in &folders {
        if let Some(key) = folder.file_name().and_then(|n| n.to_str()) {
            shortcuts.observe(key, true);
        }
    }
    let mut selected = selections(&lib, &apps, None, &mut shortcuts);
    let mut ids: BTreeSet<_> = installed.keys().chain(selected.keys()).copied().collect();
    let local = lib
        .root
        .join(format!("userdata/{}/config/localconfig.vdf", lib.account));
    if crate::deploy::inspect(&local, false).unwrap_or(false) {
        if let Ok(n) = vdf(&local) {
            account_apps(&n, &mut ids);
        }
    }
    ids.extend(shortcuts.names.keys().copied());
    for folder in folders {
        if let Some(aid) = folder
            .file_name()
            .and_then(|n| n.to_str())
            .and_then(|k| shortcuts.lookup(k))
        {
            if folder.join(".sc_proxy_marker").exists() && crate::deploy::proxy::intact(&lib, aid) {
                if crate::deploy::proxy::available(&lib, aid, true).is_ok() {
                    ids.remove(&aid);
                    continue;
                }
                // Never offer an untouched proxy as the game's own layout.
                if selected
                    .get(&aid)
                    .is_none_or(|p| p.as_ref() == Some(&folder.join("controller_neptune.vdf")))
                {
                    let triton = folder.join("controller_triton.vdf");
                    selected.insert(aid, triton.is_file().then_some(triton));
                }
            }
            ids.insert(aid);
            selected.entry(aid).or_insert_with(|| autosave(&folder));
        }
    }
    let mut names = crate::catalog::names(&lib.root, &ids);
    for id in ids {
        let shortcut = shortcuts.names.contains_key(&id);
        let config_key = shortcuts
            .key(id)
            .filter(|_| !shortcut || !installed.contains_key(&id));
        let layout = selected
            .remove(&id)
            .flatten()
            .filter(|_| !shortcut || config_key.is_some())
            .and_then(inspect);
        let acf = installed.remove(&id);
        let installed = acf.is_some() || shortcut;
        let name = match id {
            _ if shortcut => shortcuts.names.remove(&id).unwrap(),
            413080 => "Steam 桌面布局".into(),
            443510 => "Guide 组合键".into(),
            769 => "Steam 大屏幕基础界面".into(),
            241100 => "Steam 手柄配置中心".into(),
            413090 => "Steam 大屏幕旧版布局".into(),
            _ => names
                .remove(&id)
                .or(acf)
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| format!("AppID {id}")),
        };
        if !shortcut
            && layout.is_none()
            && (matches!(id, 7 | 760 | 228980 | 241100)
                || [
                    "steam linux runtime",
                    "steamworks common redistributables",
                    "proton ",
                    "proton-",
                ]
                .iter()
                .any(|prefix| name.to_ascii_lowercase().starts_with(prefix)))
        {
            continue;
        }
        lib.games.push(Game {
            id,
            name,
            installed,
            shortcut,
            config_key,
            layout,
        });
    }
    Ok(lib)
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Steam(PathBuf);
    impl Steam {
        fn new(label: &str) -> Self {
            let path = env::temp_dir().join(format!(
                "scs-scan-{}-{}-{}",
                std::process::id(),
                label,
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap()
                    .as_nanos()
            ));
            fs::create_dir(&path).unwrap();
            fs::create_dir_all(path.join("steamapps")).unwrap();
            fs::create_dir_all(path.join("userdata/42/config")).unwrap();
            Self(path)
        }
        fn write(&self, path: &str, text: &str) {
            let p = self.0.join(path);
            fs::create_dir_all(p.parent().unwrap()).unwrap();
            fs::write(p, text).unwrap()
        }
    }
    impl Drop for Steam {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    const CFG: &str = "steamapps/common/Steam Controller Configs/42/config";
    const ORIGINAL: &str = "controller_mappings { title original }";
    const PARSEC: u32 = 2304404200;

    #[test]
    fn fx_autosave_requires_the_exact_device_file_and_agreement() {
        let s = Steam::new("fx-autosave");
        let index = "controller_config {2622380 {autosave 1}}";
        for slot in ["controller_neptune", "FXabc123"] {
            s.write(&format!("{CFG}/configset_{slot}.vdf"), index);
        }
        s.write(&format!("{CFG}/2622380/controller_neptune.vdf"), ORIGINAL);
        let current = || {
            scan(Some(&s.0), None)
                .unwrap()
                .games
                .into_iter()
                .find(|g| g.id == 2622380)
                .unwrap()
                .layout
                .map(|l| l.path)
        };
        assert_eq!(current(), None);
        let device = format!("{CFG}/2622380/FXabc123.vdf");
        s.write(&device, ORIGINAL);
        assert!(current().unwrap().ends_with(device));
        s.write(&format!("{CFG}/configset_FXdef.vdf"), index);
        s.write(&format!("{CFG}/2622380/FXdef.vdf"), ORIGINAL);
        assert_eq!(current(), None);
    }

    fn shortcut_data(rows: &[(u32, &str)]) -> Vec<u8> {
        let mut bytes = b"\0shortcuts\0".to_vec();
        for (index, (aid, name)) in rows.iter().enumerate() {
            bytes.extend(format!("\0{index}\0\x02AppId\0").as_bytes());
            bytes.extend(aid.to_le_bytes());
            bytes.extend(
                format!("\x01AppName\0{name}\0\0tags\0\x01AppName\0ignored\0\x08\x08").as_bytes(),
            );
        }
        bytes.extend([8, 8]);
        bytes
    }

    #[test]
    fn shortcuts_without_local_layout_and_named_schemes() {
        let s = Steam::new("shortcut");
        fs::write(
            s.0.join("userdata/42/config/shortcuts.vdf"),
            shortcut_data(&[(PARSEC, "Parsec")]),
        )
        .unwrap();
        s.write(
            "steamapps/appmanifest_10.acf",
            "AppState {appid 10 name Parsec}",
        );
        s.write(
            "config/loginusers.vdf",
            "users {76561197960265770 {MostRecent 1}}",
        );
        fs::create_dir_all(s.0.join("userdata/43/config")).unwrap();
        fs::write(
            s.0.join("userdata/43/config/shortcuts.vdf"),
            shortcut_data(&[(PARSEC + 1, "Other")]),
        )
        .unwrap();
        let lib = scan(Some(&s.0), None).unwrap();
        assert_eq!(lib.games.len(), 2);
        let game = &lib.games[1];
        assert!(!lib.games[0].shortcut && game.shortcut && game.layout.is_none());
        assert_eq!(game.id, PARSEC);
        assert_eq!(game.name, "Parsec");
        assert_eq!(game.config_key.as_deref(), Some("parsec"));
        s.write(&format!("{CFG}/Parsec/controller_neptune.vdf"), ORIGINAL);
        s.write(&format!("{CFG}/Parsec/other.vdf"), ORIGINAL);
        s.write(
            &format!("{CFG}/configset_controller_neptune.vdf"),
            "controller_config {parsec {autosave 1}}",
        );
        s.write(
            &format!("{CFG}/configset_other.vdf"),
            r#"controller_config {Parsec {template "cloud_parsec/other"}}"#,
        );
        s.write(
            "userdata/42/241100/remote/01_controller_config.vdf",
            &CLOUD.replace("2622380", "Parsec"),
        );
        let lib = scan(Some(&s.0), None).unwrap();
        assert_eq!(lib.games[1].config_key.as_deref(), Some("Parsec"));
        let list = crate::schemes(&lib, PARSEC).unwrap();
        assert_eq!(list.len(), 3);
        assert!(list[0].current);
        assert_eq!(list[1].source, "本地");
        assert_eq!(list[2].source, "云端");
        assert!(crate::schemes(&lib, 10).unwrap().is_empty());
    }

    #[test]
    fn shortcut_aliases_are_unique_or_read_only() {
        for key in [
            PARSEC.to_string(),
            (PARSEC as i32).to_string(),
            ((u64::from(PARSEC) << 32) | 0x02000000).to_string(),
        ] {
            let s = Steam::new("alias");
            let path = s.0.join("userdata/42/config/shortcuts.vdf");
            fs::write(&path, shortcut_data(&[(PARSEC, "Parsec")])).unwrap();
            s.write(&format!("{CFG}/{key}/controller_neptune.vdf"), ORIGINAL);
            let lib = scan(Some(&s.0), None).unwrap();
            assert_eq!(lib.games.len(), 1);
            assert_eq!(lib.games[0].config_key.as_ref(), Some(&key));
            assert!(lib.games[0].layout.is_some());
            s.write(&format!("{CFG}/parsec/controller_neptune.vdf"), ORIGINAL);
            let lib = scan(Some(&s.0), None).unwrap();
            assert!(lib.games[0].config_key.is_none() && lib.games[0].layout.is_none());
        }
    }

    #[test]
    fn shortcut_rejects_dangerous_ambiguous_and_incomplete_records() {
        let s = Steam::new("invalid");
        let path = s.0.join("userdata/42/config/shortcuts.vdf");
        let bytes = shortcut_data(&[
            (PARSEC, "Test"),
            (PARSEC + 1, "test"),
            (PARSEC + 2, "../foo"),
            (PARSEC + 3, "413080"),
            (PARSEC + 4, "COM1.vdf"),
        ]);
        fs::write(&path, &bytes).unwrap();
        let lib = scan(Some(&s.0), None).unwrap();
        assert_eq!(lib.games.len(), 5);
        assert!(lib.games.iter().all(|g| g.config_key.is_none()));
        fs::write(&path, &bytes[..bytes.len() - 4]).unwrap();
        assert!(scan(Some(&s.0), None).unwrap().games.is_empty());
    }
    const CLOUD: &str = r#"controller_mappings { title Personal url "usercloud://2622380/custom"
        group { id 1 mode four_buttons inputs { binding "game_action set pad_r_thumb, , " } }
        preset { group_source_bindings { 1 "button_diamond active" } } }"#;

    #[test]
    fn fetch_uninstalled_without_config_and_reject_stale_account() {
        let s = Steam::new("fetch");
        s.write("userdata/42/config/localconfig.vdf", "apps { 2622380 {} }");
        let lib = scan(Some(&s.0), None).unwrap();
        assert!(!lib.games[0].installed);
        assert!(fetch::LayoutRequest::snapshot(&lib, 0).is_err());
        assert!(fetch::LayoutRequest::snapshot(&lib, 99).is_err());
        assert!(
            crate::request_layout(&lib, 2622380, &std::sync::atomic::AtomicBool::new(true))
                .is_err()
        );
        let mut request = fetch::LayoutRequest::snapshot(&lib, 2622380).unwrap();
        assert!(request.check().unwrap().is_none());
        assert!(!lib.config.exists());
        s.write(
            &format!("{CFG}/configset_controller_neptune.vdf"),
            "controller_config { 2622380 { autosave 1 } }",
        );
        s.write(&format!("{CFG}/23/controller_neptune.vdf"), ORIGINAL);
        let path = format!("{CFG}/2622380/controller_neptune.vdf");
        s.write(&path, "controller_mappings {");
        assert!(request.check().unwrap().is_none());
        s.write(&path, ORIGINAL);
        assert!(request.check().unwrap().is_none());
        let valid = CLOUD.replace("Personal", "First");
        s.write(&path, &valid);
        let new = request.check().unwrap().unwrap();
        assert!(!new.cloud && !new.updated);
        let fresh = scan(Some(&s.0), None).unwrap();
        new.verify(&fresh, 2622380).unwrap();
        let mut request = fetch::LayoutRequest::snapshot(&lib, 2622380).unwrap();
        s.write(&path, &valid);
        assert!(request.check().unwrap().is_none());
        s.write(&path, CLOUD);
        assert!(new.verify(&fresh, 2622380).is_err());
        assert!(request.check().unwrap().unwrap().updated);
        assert_eq!(fs::read_to_string(s.0.join(path)).unwrap(), CLOUD);
        s.write(
            "config/loginusers.vdf",
            "users {76561197960265820 {MostRecent 1}}",
        );
        assert!(request.check().is_err());
    }

    #[test]
    fn fetch_refreshes_stale_snapshot_and_reselected_files_without_claiming_download() {
        let s = Steam::new("fetch-reselect");
        let game = 2622380;
        s.write("userdata/42/config/localconfig.vdf", "apps { 2622380 {} }");
        let stale = scan(Some(&s.0), None).unwrap();
        s.write(&format!("{CFG}/{game}/controller_neptune.vdf"), CLOUD);
        s.write(&format!("{CFG}/{game}/controller_triton.vdf"), CLOUD);
        let mut request = fetch::LayoutRequest::snapshot(&stale, game).unwrap();
        assert!(request.check().unwrap().is_none());
        assert!(request.needs_refresh());

        let current = scan(Some(&s.0), None).unwrap();
        let mut request = fetch::LayoutRequest::snapshot(&current, game).unwrap();
        assert!(request.check().unwrap().is_none());
        assert!(!request.needs_refresh());
        let index = format!("{CFG}/configset_FX123.vdf");
        s.write(
            &index,
            "controller_config {2622380 {template CLOUD_2622380/controller_triton}}",
        );
        assert!(request.check().unwrap().is_none());
        assert!(request.needs_refresh());
        let current = scan(Some(&s.0), None).unwrap();
        assert!(current.games[0]
            .layout
            .as_ref()
            .unwrap()
            .path
            .ends_with("controller_triton.vdf"));
    }

    #[test]
    fn fetch_refreshes_workshop_without_game_folder_only_after_valid_write() {
        let s = Steam::new("fetch-workshop");
        s.write("userdata/42/config/localconfig.vdf", "apps { 2622380 {} }");
        let lib = scan(Some(&s.0), None).unwrap();
        let mut request = fetch::LayoutRequest::snapshot(&lib, 2622380).unwrap();
        s.write(
            &format!("{CFG}/configset_FX123.vdf"),
            "controller_config {2622380 {workshop 123}}",
        );
        let item = "steamapps/workshop/content/241100/123/layout.bin";
        for invalid in [ORIGINAL, &CLOUD.replace("2622380", "99")] {
            s.write(item, invalid);
            assert!(request.check().unwrap().is_none());
            assert!(!request.needs_refresh());
        }
        s.write(item, CLOUD);
        assert!(request.check().unwrap().is_none());
        assert!(request.needs_refresh());
        assert!(!lib.config.join("2622380").exists());
    }

    #[test]
    #[cfg(unix)]
    fn fetch_detects_same_size_remote_replacement_with_preserved_mtime() {
        let s = Steam::new("fetch-mtime");
        s.write("userdata/42/config/localconfig.vdf", "apps { 2622380 {} }");
        let file = "userdata/42/241100/remote/01_controller_config.vdf";
        s.write(file, CLOUD);
        let path = s.0.join(file);
        let time = path.metadata().unwrap().modified().unwrap();
        let lib = scan(Some(&s.0), None).unwrap();
        let mut request = fetch::LayoutRequest::snapshot(&lib, 2622380).unwrap();
        let tmp = s.0.join("incoming");
        fs::write(&tmp, CLOUD.replace("Personal", "Replaced")).unwrap();
        fs::File::open(&tmp).unwrap().set_modified(time).unwrap();
        fs::rename(tmp, path).unwrap();
        let change = request.check().unwrap().unwrap();
        assert!(change.cloud && change.updated);
        assert_eq!(change.title, "Replaced");
    }

    #[test]
    fn fetch_requires_new_matching_account_file_not_title_or_template() {
        let s = Steam::new("fetch-remote");
        s.write("userdata/42/config/localconfig.vdf", "apps { 2622380 {} }");
        s.write(
            "config/loginusers.vdf",
            "users {76561197960265770 {MostRecent 1}}",
        );
        let remote = "userdata/42/241100/remote";
        s.write(&format!("{remote}/01_controller_config.vdf"), CLOUD);
        let lib = scan(Some(&s.0), None).unwrap();
        let mut request = fetch::LayoutRequest::snapshot(&lib, 2622380).unwrap();
        s.write("userdata/99/241100/remote/02_controller_config.vdf", CLOUD);
        s.write(
            &format!("{remote}/03_controller_config.vdf"),
            &CLOUD.replace("2622380", "99"),
        );
        s.write(&format!("{remote}/04_controller_config.vdf"), ORIGINAL);
        s.write(
            &format!("{remote}/06_controller_config.vdf"),
            r#"controller_mappings { title Fake url "usercloud://2622380/custom" }"#,
        );
        s.write(
            &format!("{remote}/07_controller_config.vdf"),
            &CLOUD.replace("button_diamond active", "button_diamond inactive"),
        );
        s.write("controller_base/templates/global.vdf", CLOUD);
        s.write(
            &format!("{CFG}/configset_controller_neptune.vdf"),
            "controller_config { 2622380 { template global } }",
        );
        s.write(&format!("{CFG}/2622380/controller_neptune.vdf"), ORIGINAL);
        assert!(request.check().unwrap().is_none());
        assert!(request.needs_refresh());
        s.write(&format!("{remote}/05_controller_config.vdf"), CLOUD);
        let change = request.check().unwrap().unwrap();
        assert!(change.cloud && !change.updated);
        assert_eq!(change.title, "Personal");
        change.verify(&lib, 2622380).unwrap();
        fs::remove_file(&change.path).unwrap();
        assert!(change.verify(&lib, 2622380).is_err());
    }

    fn scheme_fixture(label: &str) -> Steam {
        let s = Steam::new(label);
        s.write(&format!("{CFG}/2622380/controller_neptune.vdf"), ORIGINAL);
        s.write(&format!("{CFG}/413080/controller_neptune.vdf"), ORIGINAL);
        s.write(&format!("{CFG}/2622380/extra.vdf"), CLOUD);
        s.write("controller_base/templates/global.vdf", CLOUD);
        s.write("userdata/42/241100/remote/01_controller_config.vdf", CLOUD);
        s.write(
            "userdata/42/241100/remote/02_controller_config.vdf",
            &CLOUD.replace("2622380", "222"),
        );
        s.write(
            "userdata/42/config/localconfig.vdf",
            "apps { 10 {} 11 {} 12 {} 13 {} 2622380 {} 413080 {} }",
        );
        s.write(&format!("{CFG}/10/controller_neptune.vdf"), ORIGINAL);
        s.write(
            &format!("{CFG}/configset_fxA.vdf"),
            "controller_config {11 {workshop 99}}",
        );
        s.write(
            &format!("{CFG}/configset_controller_neptune.vdf"),
            "controller_config {413080 {autosave 1} 12 {template custom}}",
        );
        s
    }

    #[test]
    fn last_lock_follows_the_same_file_when_steam_changes_current_layout() {
        use crate::preferences::LastLock;
        let s = scheme_fixture("last-role");
        let game = 2622380;
        let lib = scan(Some(&s.0), None).unwrap();
        let old = LastLock::capture(&lib, game, None).unwrap();
        s.write(&format!("{CFG}/2622380/controller_other.vdf"), ORIGINAL);
        s.write(
            &format!("{CFG}/configset_controller_neptune.vdf"),
            "controller_config {2622380 {template cloud_2622380/controller_other}}",
        );
        let fresh = scan(Some(&s.0), None).unwrap();
        let mut items = crate::schemes(&fresh, game).unwrap();
        let restored = old.match_scheme(&items).unwrap();
        assert!(!restored.current);
        assert_eq!(restored.id, "personal:2622380:controller_neptune.vdf");
        let mut updated = LastLock::capture(&fresh, game, Some(&restored.id)).unwrap();
        updated.title = "Localized name".into();
        assert!(old.matches(&updated));
        assert!(!old.matches(&LastLock::capture(&fresh, game, None).unwrap()));
        items.push(restored.clone());
        assert!(old.match_scheme(&items).is_err());
    }

    #[test]
    fn last_lock_recovers_source_after_proxy_and_rejects_replacements() {
        use crate::preferences::LastLock;
        let s = scheme_fixture("last-lock");
        let file = s.0.join("scs/last-lock.json");
        let lib = scan(Some(&s.0), None).unwrap();
        let game = 2622380;
        let sid = "cloud:01_controller_config.vdf";
        assert_eq!(LastLock::read_from(&lib, &file).unwrap(), None);
        let current = LastLock::capture(&lib, game, None).unwrap();
        current.write_to(&file).unwrap();
        let cloud = LastLock::capture(&lib, game, Some(sid)).unwrap();
        assert_eq!(
            LastLock::read_from(&lib, &file).unwrap(),
            Some(current.clone())
        );
        assert_ne!(crate::prepare_scheme(&lib, game, sid).unwrap(), game);
        cloud.write_to(&file).unwrap();
        let mut fresh = scan(Some(&s.0), None).unwrap();
        let record = LastLock::read_from(&fresh, &file).unwrap().unwrap();
        assert_eq!(record, cloud);
        let items = crate::schemes(&fresh, game).unwrap();
        assert_eq!(record.match_scheme(&items).unwrap().id, sid);
        assert!(current.match_scheme(&items).unwrap().current);
        assert!(record.match_scheme(&items[..1]).is_err());
        let remote = "userdata/42/241100/remote/01_controller_config.vdf";
        s.write(remote, &format!("{CLOUD}\n"));
        assert!(record.match_scheme(&items).is_err());
        fs::remove_file(s.0.join(remote)).unwrap();
        assert!(record.match_scheme(&items).is_err());
        fresh.account = 43;
        assert_eq!(LastLock::read_from(&fresh, &file).unwrap(), None);
        fresh.account = 42;
        fresh.root.push("other");
        assert_eq!(LastLock::read_from(&fresh, &file).unwrap(), None);
        fresh.root.pop();
        fresh.games.retain(|g| g.id != game);
        assert!(LastLock::read_from(&fresh, &file).is_err());
        fs::write(&file, "{").unwrap();
        assert!(LastLock::read_from(&lib, &file).is_err());
    }

    #[test]
    fn schemes_require_registration_and_game_association() {
        let s = scheme_fixture("registered");
        s.write(
            "userdata/42/ugc/241100_subscriptions.vdf",
            "subscribedfiles { 0 {publishedfileid 55} 1 {publishedfileid 66 disabled_locally 1} }",
        );
        for item in [55, 66, 77, 99] {
            s.write(
                &format!("steamapps/workshop/content/241100/{item}/layout.bin"),
                CLOUD,
            );
        }
        let lib = scan(Some(&s.0), None).unwrap();
        let list = crate::schemes(&lib, 2622380).unwrap();
        assert_eq!(crate::scheme_counts(&lib).unwrap()[&2622380], 3);
        assert!(list[0].current);
        assert_eq!(list[1].id, "workshop:55");
        assert_eq!(list[2].id, "cloud:01_controller_config.vdf");
        assert!(list[2].layout.siapi && list[2].can_auto_xinput);
        assert_ne!(list[1].layout.title, list[2].layout.title);
        assert!(crate::prepare_scheme(&lib, 2622380, "workshop:77").is_err());
    }

    #[test]
    fn proxy_preserves_originals_and_rejects_modified_slot() {
        let s = scheme_fixture("proxy");
        let lib = scan(Some(&s.0), None).unwrap();
        let sid = "cloud:01_controller_config.vdf";
        let slot = crate::prepare_scheme(&lib, 2622380, sid).unwrap();
        assert_eq!(slot, 13);
        assert!(crate::deploy::proxy::prepared(&lib, slot).unwrap());
        let fresh = scan(Some(&s.0), None).unwrap();
        assert!(!fresh.games.iter().any(|g| g.id == slot));
        assert_eq!(crate::prepare_scheme(&fresh, 2622380, "").unwrap(), 2622380);
        let path = lib.config.join("13/controller_neptune.vdf");
        let text = fs::read_to_string(&path).unwrap();
        assert!(text.contains("Personal") && !text.contains("game_action"));
        assert!(entries(&lib.config).any(|p| p.extension().is_some_and(|s| s == "bak")));
        s.write(
            "userdata/42/241100/remote/03_controller_config.vdf",
            &CLOUD.replace("Personal", "Second"),
        );
        assert_eq!(
            crate::prepare_scheme(&fresh, 2622380, "cloud:03_controller_config.vdf").unwrap(),
            slot
        );
        assert!(fs::read_to_string(&path).unwrap().contains("Second"));
        assert!(entries(&lib.config.join("13")).any(|p| p.extension().is_some_and(|s| s == "bak")));
        s.write(
            "steamapps/appmanifest_13.acf",
            "AppState { appid 13 StateFlags 4 name New }",
        );
        let rescanned = scan(Some(&s.0), None).unwrap();
        assert!(rescanned
            .games
            .iter()
            .any(|g| g.id == slot && g.installed && g.layout.is_none()));
        assert!(crate::prepare_scheme(&rescanned, 2622380, sid).is_err());
        fs::remove_file(s.0.join("steamapps/appmanifest_13.acf")).unwrap();
        s.write(
            &format!("{CFG}/configset_fxB.vdf"),
            "controller_config {13 {template user}}",
        );
        s.write("controller_base/templates/user.vdf", ORIGINAL);
        let rebound = scan(Some(&s.0), None).unwrap();
        assert!(rebound
            .games
            .iter()
            .any(|g| g.id == slot && g.layout.as_ref().is_some_and(|l| l.title == "original")));
        assert!(crate::prepare_scheme(&rebound, 2622380, sid).is_err());
        fs::remove_file(lib.config.join("configset_fxB.vdf")).unwrap();
        fs::write(&path, ORIGINAL).unwrap();
        let edited = scan(Some(&s.0), None).unwrap();
        assert!(edited
            .games
            .iter()
            .any(|g| g.id == slot && g.layout.as_ref().is_some_and(|l| l.title == "original")));
        assert!(crate::deploy::proxy::prepared(&lib, slot).is_err());
        assert!(crate::prepare_scheme(&fresh, 2622380, sid).is_err());
        assert_eq!(fs::read_to_string(path).unwrap(), ORIGINAL);
        for aid in [10, 2622380, 413080] {
            assert_eq!(
                fs::read_to_string(lib.config.join(format!("{aid}/controller_neptune.vdf")))
                    .unwrap(),
                ORIGINAL
            );
        }
    }

    #[test]
    fn removed_index_entry_never_revives_untouched_proxy_as_local() {
        let s = scheme_fixture("removed-index");
        let proxy = "controller_mappings {title old_proxy}";
        let neptune = format!("{CFG}/13/controller_neptune.vdf");
        s.write(&neptune, proxy);
        s.write(
            &format!("{CFG}/13/.sc_proxy_marker"),
            &format!("SCS-1 42 13 2622380 workshop:55\n{proxy}"),
        );
        let layout = || {
            scan(Some(&s.0), None)
                .unwrap()
                .games
                .into_iter()
                .find(|g| g.id == 13)
                .unwrap()
                .layout
        };
        assert!(layout().is_none());
        s.write(&format!("{CFG}/13/controller_triton.vdf"), ORIGINAL);
        assert_eq!(layout().unwrap().title, "original");
        s.write(&neptune, "controller_mappings {title personal}");
        assert_eq!(layout().unwrap().title, "personal");
    }

    #[test]
    fn active_user_conflict_rejects_stale_login_only_for_registered_root() {
        let s = scheme_fixture("client");
        s.write(
            "config/loginusers.vdf",
            "users {76561197960265770 {MostRecent 1}}",
        );
        let lib = scan(Some(&s.0), None).unwrap();
        MOCK_CLIENT.set(Some((s.0.clone(), 43)));
        assert!(scan(Some(&s.0), None).is_err());
        assert!(crate::deploy::check_account(&lib).is_err());
        assert!(crate::prepare_scheme(&lib, 2622380, "cloud:01_controller_config.vdf").is_err());
        assert!(!lib.config.join("13").exists());
        MOCK_CLIENT.set(Some((s.0.join("steamapps"), 43)));
        assert!(crate::deploy::check_account(&lib).is_ok());
        MOCK_CLIENT.set(Some((s.0.clone(), 0)));
        assert!(crate::deploy::check_account(&lib).is_ok());
        MOCK_CLIENT.set(None);
    }

    #[test]
    fn reject_shared_cloud_file_and_stale_account() {
        let s = scheme_fixture("shared");
        let lib = scan(Some(&s.0), None).unwrap();
        fs::hard_link(
            s.0.join("userdata/42/241100/remote/01_controller_config.vdf"),
            s.0.join("alias"),
        )
        .unwrap();
        assert_eq!(crate::schemes(&lib, 2622380).unwrap().len(), 1);
        s.write(
            "config/loginusers.vdf",
            "users {76561197960265820 {MostRecent 1}}",
        );
        assert!(crate::prepare_scheme(&lib, 2622380, "").is_err());
        assert!(!lib.config.join("13").exists());
    }

    #[cfg(unix)]
    #[test]
    fn linux_root_aliases_are_deduplicated_but_account_links_are_rejected() {
        use std::os::unix::fs::symlink;
        let s = Steam::new("aliases");
        let aliases = s.0.join(".steam");
        fs::create_dir(&aliases).unwrap();
        let steam = aliases.join("steam");
        let root = aliases.join("root");
        symlink(&s.0, &steam).unwrap();
        symlink(&s.0, &root).unwrap();
        let expected = s.0.canonicalize().unwrap();
        assert_eq!(
            choose_root([steam.clone(), root, s.0.clone()]).unwrap().0,
            expected
        );
        assert_eq!(scan(Some(&steam), None).unwrap().root, expected);
        fs::create_dir_all(s.0.join("steamapps/common")).unwrap();
        symlink(
            s.0.join("userdata"),
            s.0.join("steamapps/common/Steam Controller Configs"),
        )
        .unwrap();
        assert!(scan(Some(&steam), None).is_err());
    }

    #[test]
    fn unknown_or_ambiguous_account_never_uses_a_stale_profile() {
        let s = Steam::new("unknown");
        assert_eq!(resolve(Some(&s.0), None).unwrap().account, 42);
        fs::create_dir(s.0.join("userdata/92")).unwrap();
        assert!(resolve(Some(&s.0), Some(42)).is_err());
        s.write("config/loginusers.vdf",r#""users" { "76561197960265770" {"MostRecent" "1"} "76561197960265820" {"MostRecent" "1"} }"#);
        assert!(resolve(Some(&s.0), None).is_err());
        s.write(
            "config/loginusers.vdf",
            r#""users" { "76561197960265821" {"MostRecent" "1"} }"#,
        );
        assert!(resolve(Some(&s.0), None).is_err());
    }

    #[test]
    fn multi_library_and_selected_workshop_are_account_scoped() {
        let s = Steam::new("library");
        let second = s.0.join("lib two");
        s.write(
            "steamapps/libraryfolders.vdf",
            &format!(
                r#""LibraryFolders" {{ "1" {{"path" "{}"}} }}"#,
                second.to_string_lossy().replace('\\', "/")
            ),
        );
        let config = "steamapps/common/Steam Controller Configs/42/config";
        s.write(
            &format!("{config}/1/controller_neptune.vdf"),
            r#""controller_mappings" {"title" "old"}"#,
        );
        s.write(&format!("lib two/{config}/configset_fx1.vdf"),r#""controller_config" {"2" {"workshop" "55"} "3" {"template" "templates/base"} "4" {"template" "cloud_3/other"}}"#);
        assert!(scan(Some(&s.0), None).is_err());
        s.write(
            "lib two/steamapps/appmanifest_241100.acf",
            r#""AppState" {"appid" "241100"}"#,
        );
        s.write(
            "userdata/42/config/localconfig.vdf",
            r#""UserLocalConfigStore" {"Software" {"Apps" {"5" {}}}}"#,
        );
        s.write("steamapps/workshop/content/241100/55/layout_legacy.bin",r##""controller_mappings" {"title" "#test" "localization" {"english" {"test" "name"} "schinese" {"TEST" "中文"}} "binding" "game_action_analog group aim"}"##);
        s.write(
            "controller_base/templates/base.vdf",
            r#""controller_mappings" {"title" "template"}"#,
        );
        s.write(
            &format!("lib two/{config}/4/controller_neptune.vdf"),
            r#""controller_mappings" {"title" "stale"}"#,
        );
        let lib = scan(Some(&s.0), Some(42)).unwrap();
        assert_eq!(lib.config, second.join(config));
        assert_eq!(
            lib.games.iter().map(|g| g.id).collect::<Vec<_>>(),
            [2, 3, 4, 5]
        );
        let workshop = lib.games[0].layout.as_ref().unwrap();
        assert!(workshop.siapi);
        assert_eq!(workshop.title, "中文");
        assert_eq!(lib.games[1].layout.as_ref().unwrap().title, "template");
        assert!(lib.games[2].layout.is_none());
        assert!(!lib.games[3].installed);
    }
}
