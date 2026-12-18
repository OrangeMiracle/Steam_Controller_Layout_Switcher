use crate::convert::{parse, Node, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    path::{Path, PathBuf},
};

#[derive(Clone, Debug)]
pub struct Library {
    pub root: PathBuf,
    pub account: u32,
    pub config: PathBuf,
    pub games: Vec<Game>,
}
#[derive(Clone, Debug)]
pub struct Game {
    pub id: u32,
    pub name: String,
    pub installed: bool,
    pub layout: Option<Layout>,
}
#[derive(Clone, Debug)]
pub struct Layout {
    pub path: PathBuf,
    pub title: String,
    pub siapi: bool,
}

#[cfg(windows)]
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

#[cfg(windows)]
fn automatic() -> Result<(PathBuf, Option<u32>), String> {
    use std::os::windows::ffi::OsStringExt;
    if let Some(mut path) = registry(r"Software\Valve\Steam", "SteamPath", 2) {
        if path.last() == Some(&0) {
            path.pop();
        }
        let root = PathBuf::from(std::ffi::OsString::from_wide(&path));
        if root.is_absolute() && root.join("steamapps").is_dir() {
            let active = registry(r"Software\Valve\Steam\ActiveProcess", "ActiveUser", 16)
                .filter(|x| x.len() == 2)
                .map(|x| u32::from(x[0]) | (u32::from(x[1]) << 16))
                .filter(|n| *n != 0);
            return Ok((root, active));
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

fn choose_root(paths: impl IntoIterator<Item = PathBuf>) -> Result<(PathBuf, Option<u32>), String> {
    let roots: BTreeSet<_> = paths
        .into_iter()
        .filter(|p| p.is_absolute() && p.join("steamapps").is_dir())
        .filter_map(|p| p.canonicalize().ok())
        .collect();
    if roots.len() != 1 {
        return Err("未找到唯一的 Steam 安装目录，请指定 --root".into());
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

fn libraries(root: &Path) -> Vec<PathBuf> {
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
    if !file.try_exists().map_err(|e| e.to_string())? {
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
        Some(p) => (p.to_owned(), None),
        None => automatic()?,
    };
    if !root.is_absolute() || !root.join("steamapps").is_dir() {
        return Err("请指定包含 steamapps 的 Steam 绝对路径".into());
    }
    let apps = libraries(&root);
    let current = match active {
        Some(a) => a,
        None => match login(&root)? {
            Some(a) => a,
            None => unique_local(&root, &apps)?,
        },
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
        if linked(p) {
            return Err(format!("账号目录不能是链接 {}", p.display()));
        }
    }
    Ok((
        Library {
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
    if linked(&path) || linked(path.parent()?) || !path.is_file() {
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

fn template(lib: &Library, aid: u32, reference: &str) -> Option<PathBuf> {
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
        d if d == format!("cloud_{aid}") => lib.config.join(aid.to_string()),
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

// A broken explicit reference must not silently activate an unrelated autosave.
fn selections(lib: &Library, apps: &[PathBuf]) -> BTreeMap<u32, Option<PathBuf>> {
    let mut files = entries(&lib.config)
        .filter_map(|path| {
            let stem = path.file_stem()?.to_str()?.to_ascii_lowercase();
            let slot = stem.strip_prefix("configset_")?;
            let priority = match slot {
                NEPTUNE => 1,
                TRITON => 2,
                x if x.starts_with("fx") => 0,
                _ => return None,
            };
            (path.extension()?.eq_ignore_ascii_case("vdf") && !linked(&path))
                .then(|| (priority, slot.to_string(), path))
        })
        .collect::<Vec<_>>();
    files.sort();
    let mut selected = BTreeMap::new();
    for (_, slot, file) in files {
        let Ok(n) = vdf(&file) else { continue };
        let Some(config) = block(&n, "controller_config") else {
            continue;
        };
        for (key, v) in config {
            let (Some(aid), Value::Block(entry)) = (id(key), v) else {
                continue;
            };
            if selected.contains_key(&aid) {
                continue;
            }
            let pub_id = field(entry, "workshop");
            let reference = field(entry, "template");
            let path = if !matches!(pub_id, "" | "0") {
                workshop(apps, pub_id)
            } else if !reference.is_empty() {
                template(lib, aid, reference)
            } else if field(entry, "autosave") == "1" && matches!(slot.as_str(), NEPTUNE | TRITON) {
                Some(lib.config.join(key).join(format!("{slot}.vdf")))
            } else {
                continue;
            };
            selected.insert(aid, path);
        }
    }
    selected
}

fn account_apps(n: &Node, ids: &mut BTreeSet<u32>) {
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
    let mut selected = selections(&lib, &apps);
    let mut ids: BTreeSet<_> = installed.keys().chain(selected.keys()).copied().collect();
    let local = lib
        .root
        .join(format!("userdata/{}/config/localconfig.vdf", lib.account));
    if !linked(&local) && !linked(local.parent().unwrap()) {
        if let Ok(n) = vdf(&local) {
            account_apps(&n, &mut ids);
        }
    }
    for folder in entries(&lib.config).filter(|p| p.is_dir() && !linked(p)) {
        if let Some(aid) = folder.file_name().and_then(|n| n.to_str()).and_then(id) {
            if folder.join(".sc_proxy_marker").exists() {
                ids.remove(&aid);
                continue;
            }
            ids.insert(aid);
            selected.entry(aid).or_insert_with(|| {
                [NEPTUNE, TRITON]
                    .map(|s| folder.join(format!("{s}.vdf")))
                    .into_iter()
                    .find(|p| p.is_file())
            });
        }
    }
    let mut names = crate::catalog::names(&lib.root, &ids);
    for id in ids {
        let layout = selected.remove(&id).flatten().and_then(inspect);
        let acf = installed.remove(&id);
        let installed = acf.is_some();
        let name = match id {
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
        if layout.is_none()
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
