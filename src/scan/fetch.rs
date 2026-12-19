//! Observe local files only. An editor request is never proof of a cloud download.
use super::*;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::SystemTime;

#[derive(Debug)]
pub struct LayoutChange {
    pub path: PathBuf,
    pub fingerprint: u64,
    pub title: String,
    pub updated: bool,
    pub cloud: bool,
}

fn fingerprint(text: &str) -> u64 {
    let mut hash = DefaultHasher::new();
    text.hash(&mut hash);
    hash.finish()
}

impl LayoutChange {
    pub fn verify(&self, fresh: &Library, game: u32) -> Result<(), String> {
        crate::verify_account(fresh)?;
        let listed = schemes::schemes(fresh, game)?.iter().any(|s| {
            s.layout.path == self.path
                && if self.cloud {
                    s.id.starts_with("cloud:")
                } else {
                    s.current
                }
        });
        if !listed
            || !schemes::read_layout(&self.path)
                .is_some_and(|(text, _)| fingerprint(&text) == self.fingerprint)
        {
            return Err("检测到的布局已变更或不再可用，请刷新".into());
        }
        Ok(())
    }
}

#[derive(Debug)]
pub struct LayoutRequest {
    lib: Library,
    game: u32,
    apps: Vec<PathBuf>,
    shortcuts: Shortcuts,
    displayed: Option<Layout>,
    needs_refresh: bool,
    before: BTreeMap<PathBuf, u64>,
    remote_seen: BTreeMap<PathBuf, RemoteStamp>,
}

#[derive(Debug, PartialEq)]
struct RemoteStamp {
    modified: SystemTime,
    len: u64,
    // Steam can restore the original mtime after replacing a cached file.
    #[cfg(unix)]
    changed: (i64, i64, u64),
}

impl RemoteStamp {
    fn read(meta: &fs::Metadata) -> Option<Self> {
        #[cfg(unix)]
        use std::os::unix::fs::MetadataExt;
        Some(Self {
            modified: meta.modified().ok()?,
            len: meta.len(),
            #[cfg(unix)]
            changed: (meta.ctime(), meta.ctime_nsec(), meta.ino()),
        })
    }
}

pub fn request_layout(
    lib: &Library,
    game: u32,
    cancelled: &AtomicBool,
) -> Result<LayoutRequest, String> {
    if cancelled.load(Ordering::Acquire) {
        return Err("已取消查找".into());
    }
    let request = LayoutRequest::snapshot(lib, game)?;
    crate::platform::open_editor(&lib.root, game, cancelled)?;
    Ok(request)
}

impl LayoutRequest {
    pub(super) fn snapshot(lib: &Library, game: u32) -> Result<Self, String> {
        if game == 0 || !lib.games.iter().any(|g| g.id == game) {
            return Err("请选择当前账号游戏库中的有效游戏".into());
        }
        crate::verify_account(lib)?;
        let (mut fresh, mut apps) = open(Some(&lib.root), Some(lib.account))?;
        apps.sort_by_key(|p| !fresh.config.starts_with(p));
        fresh.follows_preferences = lib.follows_preferences;
        let mut shortcuts = Shortcuts::read(&fresh);
        let key = lib
            .games
            .iter()
            .find(|g| g.id == game)
            .and_then(|g| g.config_key.as_deref())
            .ok_or("游戏配置目录存在歧义，请刷新")?;
        if shortcuts.observe(key, true) != Some(game) {
            return Err("快捷方式已变更，请刷新".into());
        }
        let mut request = Self {
            shortcuts,
            lib: fresh,
            game,
            apps,
            displayed: lib
                .games
                .iter()
                .find(|g| g.id == game)
                .and_then(|g| g.layout.clone()),
            needs_refresh: false,
            before: BTreeMap::new(),
            remote_seen: BTreeMap::new(),
        };
        request.observe(true)?;
        // Revalidate membership after reading the cache, never on the poll timer.
        let current = scan(Some(&lib.root), Some(lib.account))?;
        if current.config != lib.config
            || request.lib.config != lib.config
            || !current
                .games
                .iter()
                .any(|g| g.id == game && g.config_key.as_deref() == Some(key))
        {
            return Err("游戏或配置目录已变更，请刷新".into());
        }
        crate::verify_account(&request.lib)?;
        Ok(request)
    }

    /// Returns a new or changed local layout, never an acknowledgement from Steam.
    pub fn check(&mut self) -> Result<Option<LayoutChange>, String> {
        crate::verify_account(&self.lib)?;
        self.needs_refresh = false;
        let change = self.observe(false)?;
        if change.is_some() || self.needs_refresh {
            crate::verify_account(&self.lib)?;
        }
        Ok(change)
    }

    /// A usable selection differs from the UI snapshot. This is not evidence
    /// of a new file or download. Re-scan and validate the target before display.
    pub fn needs_refresh(&self) -> bool {
        self.needs_refresh
    }

    fn observe(&mut self, initial: bool) -> Result<Option<LayoutChange>, String> {
        // An index may select an existing file (including a shared template or
        // workshop item) even when there is no per-game directory.
        let mut selected = selections(&self.lib, &self.apps, Some(self.game), &mut self.shortcuts);
        let local = self.lib.config.join(
            self.shortcuts
                .key(self.game)
                .ok_or("配置目录存在歧义，请刷新")?,
        );
        let selected = selected
            .remove(&self.game)
            .unwrap_or_else(|| autosave(&local));
        if let Some(path) = selected.as_ref().filter(|p| p.parent() != Some(&local)) {
            if let Some((text, tree)) = schemes::read_layout(path) {
                let map = block(&tree, "controller_mappings").unwrap();
                if usable(map, self.game, false, &self.shortcuts) {
                    let hash = fingerprint(&text);
                    if initial {
                        self.before.insert(path.clone(), hash);
                    } else {
                        self.needs_refresh =
                            self.differs(path, map) || self.before.get(path) != Some(&hash);
                    }
                }
            }
        }
        let remote = self
            .lib
            .root
            .join(format!("userdata/{}/241100/remote", self.lib.account));
        for (dir, cloud) in [(local, false), (remote, true)] {
            if !crate::deploy::inspect(&dir, true)? {
                continue;
            }
            for entry in fs::read_dir(&dir).map_err(|e| e.to_string())? {
                let path = entry.map_err(|e| e.to_string())?.path();
                let Some(name) = path.file_name().and_then(|s| s.to_str()) else {
                    continue;
                };
                let mut remote_stamp = None;
                if cloud {
                    if !name.ends_with("_controller_config.vdf") {
                        continue;
                    }
                    // All titles share a single remote directory. Skip parsing unchanged files.
                    let Ok(meta) = path.symlink_metadata() else {
                        continue;
                    };
                    if let Some(stamp) = RemoteStamp::read(&meta) {
                        if self.remote_seen.get(&path) == Some(&stamp) {
                            continue;
                        }
                        remote_stamp = Some(stamp);
                    }
                } else if !name.to_ascii_lowercase().ends_with(".vdf")
                    || (!initial && selected.as_ref() != Some(&path))
                {
                    continue;
                }
                let Some((text, tree)) = schemes::read_layout(&path) else {
                    continue;
                };
                if let Some(stamp) = remote_stamp {
                    self.remote_seen.insert(path.clone(), stamp);
                }
                let map = block(&tree, "controller_mappings").unwrap();
                if !usable(map, self.game, cloud, &self.shortcuts) {
                    continue;
                }
                let fingerprint = fingerprint(&text);
                if initial {
                    self.before.insert(path, fingerprint);
                } else if !cloud && self.before.get(&path) == Some(&fingerprint) {
                    self.needs_refresh = self.differs(&path, map);
                } else if self.before.get(&path) != Some(&fingerprint) {
                    let label = title(map);
                    return Ok(Some(LayoutChange {
                        title: if label.is_empty() { name.into() } else { label },
                        fingerprint,
                        updated: self.before.contains_key(&path),
                        path,
                        cloud,
                    }));
                }
            }
        }
        Ok(None)
    }

    fn differs(&self, path: &Path, map: &Node) -> bool {
        self.displayed.as_ref().is_none_or(|old| {
            let label = title(map);
            old.path != path || (!label.is_empty() && old.title != label)
        })
    }
}

fn usable(map: &Node, game: u32, cloud: bool, shortcuts: &Shortcuts) -> bool {
    schemes::association(map, shortcuts).map_or(!cloud, |id| id == game)
        && crate::convert::has_active_output(map)
}
