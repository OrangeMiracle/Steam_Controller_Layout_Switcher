//! Desktop preferences, independent of Steam, account state and launcher.txt.
mod last_lock;
pub use last_lock::LastLock;

use std::{
    env, fs,
    io::{self, Write},
    path::{Path, PathBuf},
};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Preferences {
    pub release_on_exit: bool,
    pub animations: bool,
    pub launcher_compat: bool,
    pub auto_set_ingame_status: bool,
    pub close_to_tray: bool,
}

impl Default for Preferences {
    fn default() -> Self {
        Self {
            release_on_exit: true,
            animations: true,
            launcher_compat: true,
            auto_set_ingame_status: false,
            close_to_tray: false,
        }
    }
}

fn config_path() -> Result<PathBuf, String> {
    let absolute = |key| {
        env::var_os(key)
            .map(PathBuf::from)
            .filter(|p| p.is_absolute())
    };
    #[cfg(windows)]
    let base = absolute("LOCALAPPDATA");
    #[cfg(not(windows))]
    let base = absolute("XDG_CONFIG_HOME").or_else(|| absolute("HOME").map(|p| p.join(".config")));
    base.map(|p| p.join("scs/preferences.ini"))
        .ok_or_else(|| "无法确定用户配置目录".into())
}

impl Preferences {
    /// Only hide after the platform has confirmed a working tray icon.
    pub fn should_hide_on_close(&self, tray_available: bool) -> bool {
        self.close_to_tray && tray_available
    }

    pub fn load() -> Result<Self, String> {
        let file = config_path()?;
        Self::read_from(&file).map_err(|e| format!("读取设置失败（{}）{e}", file.display()))
    }

    fn read_from(file: &Path) -> io::Result<Self> {
        let mut prefs = Self::default();
        let data = match fs::read_to_string(file) {
            Ok(data) => data,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(prefs),
            Err(e) => return Err(e),
        };
        for line in data.lines() {
            let Some((key, value)) = line.split_once('=') else {
                continue;
            };
            let Ok(value) = value.trim().parse::<bool>() else {
                continue;
            };
            match key.trim() {
                "release_on_exit" => prefs.release_on_exit = value,
                "animations" => prefs.animations = value,
                "launcher_compat" => prefs.launcher_compat = value,
                "auto_set_ingame_status" => prefs.auto_set_ingame_status = value,
                "close_to_tray" => prefs.close_to_tray = value,
                _ => {}
            }
        }
        Ok(prefs)
    }

    pub fn save(&self) -> Result<(), String> {
        let file = config_path()?;
        self.write_to(&file)
            .map_err(|e| format!("保存设置失败（{}）{e}", file.display()))
    }

    fn write_to(&self, file: &Path) -> io::Result<()> {
        atomic_write(file, |out| {
            writeln!(out, "release_on_exit={}", self.release_on_exit)?;
            writeln!(out, "animations={}", self.animations)?;
            writeln!(out, "launcher_compat={}", self.launcher_compat)?;
            writeln!(out, "auto_set_ingame_status={}", self.auto_set_ingame_status)?;
            writeln!(out, "close_to_tray={}", self.close_to_tray)?;
            Ok(())
        })
    }
}

fn atomic_write(
    file: &Path,
    write: impl FnOnce(&mut fs::File) -> io::Result<()>,
) -> io::Result<()> {
    fs::create_dir_all(file.parent().unwrap())?;
    // Commit by rename so a failed update cannot truncate the old settings.
    let tmp = file.with_extension(format!(
        "{}.{}.tmp",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos()
    ));
    let mut out = fs::File::create_new(&tmp)?;
    let result = (|| {
        write(&mut out)?;
        out.sync_all()?;
        drop(out);
        fs::rename(&tmp, file)
    })();
    if result.is_err() {
        let _ = fs::remove_file(tmp);
    }
    result
}

fn root_file() -> Result<PathBuf, String> {
    Ok(config_path()?.with_file_name("steam-root.txt"))
}

/// Saved selection, independent of per-process SCS_STEAM_ROOT overrides.
pub fn steam_root() -> Result<Option<PathBuf>, String> {
    Ok(read_root(&root_file()?)?.manual())
}

#[derive(Debug, PartialEq)]
enum RootChoice {
    Inherit,
    Automatic,
    Manual(PathBuf),
}

impl RootChoice {
    fn manual(self) -> Option<PathBuf> {
        match self {
            Self::Manual(path) => Some(path),
            _ => None,
        }
    }
    fn selected(self, environment: Option<PathBuf>) -> Option<PathBuf> {
        match self {
            Self::Inherit => environment,
            choice => choice.manual(),
        }
    }
}

pub fn uses_environment() -> Result<bool, String> {
    Ok(read_root(&root_file()?)? == RootChoice::Inherit && env::var_os("SCS_STEAM_ROOT").is_some())
}

pub(crate) fn configured_root() -> Result<Option<PathBuf>, String> {
    Ok(read_root(&root_file()?)?.selected(env::var_os("SCS_STEAM_ROOT").map(PathBuf::from)))
}

fn read_root(file: &Path) -> Result<RootChoice, String> {
    let data = match fs::read_to_string(file) {
        Ok(data) => data,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(RootChoice::Inherit),
        Err(e) => return Err(format!("读取 Steam 目录设置失败（{}）{e}", file.display())),
    };
    let path = PathBuf::from(
        data.trim_start_matches('\u{feff}')
            .trim_end_matches(['\r', '\n']),
    );
    if path == Path::new("auto") {
        return Ok(RootChoice::Automatic);
    }
    if !path.is_absolute() {
        return Err("已保存的 Steam 目录无效，请重新选择或恢复自动检测".into());
    }
    Ok(RootChoice::Manual(path))
}

/// Validate before replacing the last good preference. Reset never depends on
/// Steam being installed or a user currently being logged in.
pub fn set_steam_root(root: Option<&Path>) -> Result<(), String> {
    let account = if root.is_some() {
        crate::platform::environment_account()?
    } else {
        None
    };
    save_root(&root_file()?, root, account)
}

fn save_root(file: &Path, root: Option<&Path>, account: Option<u32>) -> Result<(), String> {
    let Some(root) = root else {
        // Persist explicit auto, otherwise an inherited invalid variable would win again.
        return atomic_write(file, |out| out.write_all(b"auto"))
            .map_err(|e| format!("保存自动检测模式失败 {e}"));
    };
    let root = crate::scan::normalize_root(root)?;
    if !root.join("userdata").is_dir() && !root.join("config/loginusers.vdf").is_file() {
        return Err("请选择 Steam 客户端安装目录，不能只选游戏库目录".into());
    }
    let lib = crate::resolve(Some(&root), account)?;
    crate::deploy::inspect(&lib.config, true)?;
    let value = root
        .to_str()
        .filter(|s| !s.contains(['\r', '\n']))
        .ok_or("目录无法保存为单行 Unicode 路径")?;
    atomic_write(file, |out| out.write_all(value.as_bytes()))
        .map_err(|e| format!("保存 Steam 目录失败 {e}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn desktop_root_overrides_are_persistent_and_validated() {
        let base = env::temp_dir().join(format!("scs-root-{}", std::process::id()));
        let root = base.join("模拟 Steam");
        let file = base.join("scs/steam-root.txt");
        let bad = base.join("unavailable");
        let effective = || read_root(&file).unwrap().selected(Some(bad.clone()));
        assert_eq!(effective(), Some(bad.clone()));
        fs::create_dir_all(root.join("steamapps")).unwrap();
        assert!(save_root(&file, Some(&root), None).is_err());
        fs::create_dir_all(root.join("userdata/42")).unwrap();
        save_root(&file, Some(&root.join("steamapps/..")), Some(42)).unwrap();
        let canonical = crate::scan::normalize_root(&root).unwrap();
        assert_eq!(effective(), Some(canonical.clone()));
        assert!(save_root(&file, Some(&bad), None).is_err());
        assert!(save_root(&file, Some(&root), Some(43)).is_err());
        assert_eq!(effective(), Some(canonical));
        let lib = crate::scan(Some(&root), None).unwrap();
        assert!(!lib.config.exists());
        assert!(crate::scheme_counts(&lib).unwrap().is_empty());
        assert!(crate::verify_account(&lib).is_ok());
        assert!(!root.join("steamapps/common").exists());
        fs::remove_dir_all(&root).unwrap();
        save_root(&file, None, None).unwrap();
        assert_eq!(effective(), None);
        assert_eq!(read_root(&file).unwrap(), RootChoice::Automatic);
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn closing_requires_opt_in_and_a_working_tray() {
        let mut prefs = Preferences::default();
        assert!(!prefs.should_hide_on_close(true));
        prefs.close_to_tray = true;
        assert!(!prefs.should_hide_on_close(false));
        assert!(prefs.should_hide_on_close(true));
    }

    #[test]
    fn isolated_settings_round_trip() -> io::Result<()> {
        let dir = env::temp_dir().join(format!("scs-prefs-{}", std::process::id()));
        fs::create_dir(&dir)?;
        let file = dir.join("preferences.ini");
        assert_eq!(Preferences::read_from(&file)?, Preferences::default());
        assert!(!Preferences::default().auto_set_ingame_status);
        fs::write(
            &file,
            "animations = false\r\nunknown=true\r\nclose_to_tray=invalid",
        )?;
        assert_eq!(
            Preferences::read_from(&file)?,
            Preferences {
                animations: false,
                ..Preferences::default()
            }
        );
        let changed = Preferences {
            release_on_exit: false,
            animations: false,
            launcher_compat: false,
            auto_set_ingame_status: true,
            close_to_tray: true,
        };
        changed.write_to(&file)?;
        assert_eq!(Preferences::read_from(&file)?, changed);
        Preferences::default().write_to(&file)?;
        assert_eq!(Preferences::read_from(&file)?, Preferences::default());
        fs::remove_file(file)?;
        fs::remove_dir(dir)
    }
}
