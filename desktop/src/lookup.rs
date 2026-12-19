//! A user-initiated read is independent of the jobs that must finish on exit.
use super::{scan, widgets::LOOKUP_HINT, Kind, Library, Scan, State, Ui, TASK_DIED};
use gtk::{gio, glib, prelude::*};
use scs::LayoutChange;
use std::{
    cell::Cell,
    path::{Path, PathBuf},
    rc::Rc,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::Duration,
};

const IO_LIMIT: Duration = Duration::from_secs(10);
const DELAYS: [u64; 12] = [1, 1, 2, 3, 4, 5, 5, 5, 5, 5, 5, 3];
const LIMIT: Duration = Duration::from_secs(45);

pub(super) struct Lookup {
    task: glib::JoinHandle<()>,
    cancelled: Arc<AtomicBool>,
    returned: Rc<Cell<bool>>,
}

// Only the most recently requested game is watched. No polling after LIMIT.
pub(super) struct Follow {
    _monitors: Vec<gio::FileMonitor>,
    task: Option<glib::JoinHandle<()>>,
    dirty: bool,
}

struct Refresh {
    scan: Scan,
    change: Option<LayoutChange>,
    directories: Vec<PathBuf>,
}

fn local_directory(lib: &Library, id: u32) -> PathBuf {
    let key = lib
        .games
        .iter()
        .find(|g| g.id == id)
        .and_then(|g| g.config_key.as_deref());
    match key {
        Some(key) => lib.config.join(key),
        None => lib.config.join(id.to_string()),
    }
}

fn related(path: &Path, lib: &Library, id: u32) -> bool {
    let remote = lib
        .root
        .join(format!("userdata/{}/241100/remote", lib.account));
    let local = local_directory(lib, id);
    if remote.starts_with(path) || local.starts_with(path) {
        return true;
    }
    let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
        return false;
    };
    let name = name.to_ascii_lowercase();
    name.ends_with(".vdf")
        && (path.parent() == Some(&local)
            || (path.parent() == Some(&lib.config) && name.starts_with("configset_"))
            || (path.parent() == Some(&remote) && name.ends_with("_controller_config.vdf")))
}

// Watch the closest existing directory while Steam creates the rest. Never
// follow a link or a Windows junction, even in a partially-created tree.
fn watch_parent(dir: &Path) -> Option<PathBuf> {
    if !dir.is_absolute() {
        return None;
    }
    let mut parent = PathBuf::new();
    for part in dir.components() {
        let path = parent.join(part);
        if matches!(part, std::path::Component::Normal(_)) {
            let meta = match path.symlink_metadata() {
                Ok(meta) => meta,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => break,
                Err(_) => return None,
            };
            if !meta.is_dir() || meta.is_symlink() {
                return None;
            }
            #[cfg(windows)]
            {
                use std::os::windows::fs::MetadataExt;
                if meta.file_attributes() & 0x400 != 0 {
                    return None;
                }
            }
        } else if matches!(part, std::path::Component::ParentDir) {
            return None;
        }
        parent = path;
    }
    parent.parent().is_some().then_some(parent)
}

fn directories(lib: &Library, id: u32) -> Vec<PathBuf> {
    let mut paths = Vec::new();
    for dir in [
        lib.config.clone(),
        local_directory(lib, id),
        lib.root
            .join(format!("userdata/{}/241100/remote", lib.account)),
    ] {
        if let Some(parent) = watch_parent(&dir) {
            if !paths.contains(&parent) {
                paths.push(parent);
            }
        }
    }
    paths
}

async fn verified_scan(
    lib: Arc<Library>,
    id: u32,
    change: Option<LayoutChange>,
) -> Result<Refresh, String> {
    let verified = gio::spawn_blocking(move || {
        let fresh = scan()?;
        if !same_target(&lib, &fresh.lib, id) {
            return Err("账号、目录或游戏已变更，请刷新。".to_owned());
        }
        let directories = directories(&fresh.lib, id);
        // Steam can replace a just-written file again while we scan. Only
        // attribute the change if the exact content is still selectable.
        let change = change.filter(|c| c.verify(&fresh.lib, id).is_ok());
        scs::verify_account(&lib)?;
        Ok(Refresh {
            scan: fresh,
            change,
            directories,
        })
    });
    glib::future_with_timeout(IO_LIMIT, verified)
        .await
        .map_err(|_| "布局复核超时，请按 F5 刷新。")?
        .map_err(|_| TASK_DIED)?
}

async fn await_open<T>(
    opening: impl std::future::Future<Output = T>,
    cancelled: &AtomicBool,
    limit: Duration,
) -> Result<T, &'static str> {
    glib::future_with_timeout(limit, opening)
        .await
        .map_err(|_| {
            cancelled.store(true, Ordering::Release);
            "打开请求超时，无法确认是否已发送。请检查 Steam 后刷新。"
        })
}

fn describe(change: &LayoutChange) -> String {
    let source = if change.cloud {
        "关联云端布局的本地缓存"
    } else {
        "Steam 当前布局"
    };
    let action = if change.updated { "更新" } else { "新增" };
    format!(
        "检测到{source}{action}「{}」。可在「选择方案」中查看。",
        change.title
    )
}

// Do not attribute the result of a background read to a new account, even
// when the same AppID is present in both libraries.
fn same_target(old: &Library, new: &Library, id: u32) -> bool {
    old.account == new.account
        && old.root == new.root
        && old.config == new.config
        && new.games.iter().any(|game| game.id == id)
}

impl State {
    fn stop_lookup(&mut self) -> bool {
        let following = self.follow.is_some();
        if let Some(task) = self.follow.take().and_then(|f| f.task) {
            task.abort();
        }
        if let Some(lookup) = self.lookup.take() {
            // Aborting a GTK future alone doesn't stop an in-flight blocking read.
            lookup.cancelled.store(true, Ordering::Release);
            lookup.task.abort();
            return true;
        }
        following
    }
}

impl Ui {
    pub(super) fn returned_to_layout(self: &Rc<Self>) {
        let mut st = self.state.borrow_mut();
        if let Some(lookup) = &st.lookup {
            lookup.returned.set(true);
            return;
        }
        let Some(follow) = &mut st.follow else { return };
        follow.dirty = true;
        if follow.task.is_some() {
            return;
        }
        let weak = Rc::downgrade(self);
        follow.task = Some(glib::spawn_future_local(async move {
            // Coalesce Steam's burst of index and per-game file replacements.
            glib::timeout_future(Duration::from_millis(650)).await;
            let Some(ui) = weak.upgrade() else { return };
            let (Some(lib), Some(game)) = (ui.library(), ui.selected()) else {
                return;
            };
            if let Some(follow) = ui.state.borrow_mut().follow.as_mut() {
                follow.dirty = false;
            } else {
                return;
            }
            let result = verified_scan(lib, game.id, None).await;
            let Some(follow) = ui.state.borrow_mut().follow.take() else {
                return;
            };
            match result {
                Ok(refresh) => {
                    ui.apply_layout(game.id, refresh, false);
                    if follow.dirty {
                        ui.returned_to_layout();
                    }
                }
                Err(reason) => ui.message(Kind::Note, &format!("自动刷新已停止。{reason}")),
            }
        }));
    }

    fn apply_layout(self: &Rc<Self>, id: u32, refresh: Refresh, report: bool) {
        let lib = refresh.scan.lib.clone();
        let count = self.selected_count();
        {
            let mut st = self.state.borrow_mut();
            st.epoch += 1;
            st.scanning = true;
        }
        self.scanned(Ok(refresh.scan), None);
        if !self.selected().is_some_and(|g| g.id == id) {
            return;
        }
        let mut monitors = vec![];
        for dir in refresh.directories {
            let Ok(monitor) = gio::File::for_path(dir)
                .monitor_directory(gio::FileMonitorFlags::WATCH_MOVES, gio::Cancellable::NONE)
            else {
                continue;
            };
            let weak = Rc::downgrade(self);
            let lib = lib.clone();
            monitor.connect_changed(move |_, file, other, _| {
                if [Some(file), other]
                    .into_iter()
                    .flatten()
                    .filter_map(|f| f.path())
                    .any(|p| related(&p, &lib, id))
                {
                    if let Some(ui) = weak.upgrade() {
                        ui.returned_to_layout();
                    }
                }
            });
            monitors.push(monitor);
        }
        self.state.borrow_mut().follow = Some(Follow {
            _monitors: monitors,
            task: None,
            dirty: false,
        });
        let (kind, text) = match refresh.change {
            Some(change) => (Kind::Good, describe(&change)),
            None if self.selected_count() > 0 => (
                Kind::Note,
                format!(
                    "已刷新游戏库，此游戏有 {} 套本地方案。可在「选择方案」中查看。",
                    self.selected_count()
                ),
            ),
            None => (
                Kind::Note,
                "已刷新游戏库，暂未找到此游戏的本地方案。可在 Steam 查看个人布局，返回时自动复查。"
                    .to_owned(),
            ),
        };
        super::display(&self.detail.lookup_hint, &text);
        if report || self.selected_count() != count {
            self.message(kind, &format!("AppID {id} · {text}"));
        }
    }

    pub(super) fn cancel_lookup(&self) {
        if self.state.borrow_mut().stop_lookup() {
            self.detail.lookup_hint.set_text(LOOKUP_HINT);
            self.detail.lookup_hint.set_tooltip_text(None);
        }
    }

    pub(super) fn find_layout(self: &Rc<Self>) {
        if self.pages.visible_child_name().as_deref() != Some("home")
            || !self.detail.lookup.is_sensitive()
        {
            return;
        }
        let (Some(lib), Some(game)) = (self.library(), self.selected()) else {
            return;
        };
        self.cancel_lookup();
        if self.drawer.is_open() {
            self.close_drawer();
        }
        self.detail.lookup_hint.set_tooltip_text(None);
        self.detail
            .lookup_hint
            .set_text("正在请求 Steam 打开此游戏的手柄布局…");
        let ui = self.clone();
        let cancelled = Arc::new(AtomicBool::new(false));
        let token = cancelled.clone();
        let returned = Rc::new(Cell::new(false));
        let wake = returned.clone();
        let task = glib::spawn_future_local(async move {
            let result = ui.watch_layout(lib, game.id, token, wake).await;
            ui.state.borrow_mut().lookup = None;
            match result {
                Ok(refresh) => ui.apply_layout(game.id, refresh, true),
                Err(reason) => {
                    let text = format!("查找已停止。{reason}");
                    super::display(&ui.detail.lookup_hint, &text);
                    ui.message(Kind::Bad, &format!("AppID {} · {text}", game.id));
                }
            }
            ui.sync();
        });
        self.state.borrow_mut().lookup = Some(Lookup {
            task,
            cancelled,
            returned,
        });
        self.sync();
    }

    async fn watch_layout(
        &self,
        lib: Arc<Library>,
        id: u32,
        cancelled: Arc<AtomicBool>,
        returned: Rc<Cell<bool>>,
    ) -> Result<Refresh, String> {
        let target = lib.clone();
        let token = cancelled.clone();
        let opening = gio::spawn_blocking(move || scs::request_layout(&target, id, &token));
        let request = await_open(opening, &cancelled, IO_LIMIT)
            .await?
            .map_err(|_| TASK_DIED)?
            .map_err(|reason| format!("未能打开 Steam 布局。{reason}"))?;
        self.detail.lookup_hint.set_text(
            "已发送打开请求，最多检查 45 秒。可在 Steam 查看个人布局，返回窗口时自动刷新游戏库。",
        );
        let change = glib::future_with_timeout(LIMIT, Self::observe(request, returned))
            .await
            .unwrap_or(Ok(None))?;
        self.detail
            .lookup_hint
            .set_text("正在重新读取游戏库，核对布局来源和文件内容…");
        verified_scan(lib, id, change).await
    }

    async fn observe(
        mut request: scs::LayoutRequest,
        returned: Rc<Cell<bool>>,
    ) -> Result<Option<LayoutChange>, String> {
        for seconds in DELAYS {
            glib::timeout_future(Duration::from_secs(seconds)).await;
            let (next, change) = gio::spawn_blocking(move || {
                let result = request.check();
                (request, result)
            })
            .await
            .map_err(|_| TASK_DIED)?;
            request = next;
            if let Some(change) = change? {
                return Ok(Some(change));
            }
            if request.needs_refresh() || returned.get() {
                break;
            }
        }
        Ok(None)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Closing, Game};

    #[test]
    fn open_timeout_cancels_the_snapshot_without_reporting_a_missing_layout() {
        let context = glib::MainContext::new();
        let cancelled = AtomicBool::new(false);
        let error = context
            .block_on(await_open(
                std::future::pending::<()>(),
                &cancelled,
                Duration::ZERO,
            ))
            .unwrap_err();
        assert!(cancelled.load(Ordering::Acquire));
        assert!(error.contains("无法确认是否已发送"));
    }

    #[test]
    fn lookup_is_bounded_and_never_delays_exit() {
        assert!(Duration::from_secs(DELAYS.iter().sum()) <= LIMIT);
        let context = glib::MainContext::new();
        let cancelled = Arc::new(AtomicBool::new(false));
        let mut state = State {
            lookup: Some(Lookup {
                task: context.spawn(std::future::pending()),
                cancelled: cancelled.clone(),
                returned: Default::default(),
            }),
            ..State::default()
        };
        let source = state.lookup.as_ref().unwrap().task.source().clone();
        assert_eq!(state.closing_action(), Closing::Exit);
        assert!(state.stop_lookup());
        assert!(cancelled.load(Ordering::Acquire));
        assert!(source.is_destroyed());
        assert!(!state.stop_lookup());
    }

    #[test]
    fn switching_games_cancels_pending_late_refresh() {
        let context = glib::MainContext::new();
        let task = context.spawn(std::future::pending());
        let source = task.source().clone();
        let mut state = State {
            follow: Some(Follow {
                _monitors: vec![],
                task: Some(task),
                dirty: true,
            }),
            ..State::default()
        };
        assert_eq!(state.closing_action(), Closing::Exit);
        state.stop_lookup();
        assert!(source.is_destroyed());
        assert!(state.follow.is_none());
    }

    #[test]
    fn only_selected_config_and_current_account_cache_trigger_refresh() {
        let lib = Library {
            root: "steam".into(),
            config: "steam/configs/123/config".into(),
            follows_preferences: false,
            account: 123,
            games: vec![],
        };
        for path in [
            "steam/configs/123",
            "steam/configs/123/config/42",
            "steam/configs/123/config/42/controller_neptune.vdf",
            "steam/configs/123/config/configset_fx1.vdf",
            "steam/userdata/123/241100",
            "steam/userdata/123/241100/remote/1234_controller_config.vdf",
        ] {
            assert!(related(Path::new(path), &lib, 42), "{path}");
        }
        for path in [
            "steam/configs/123/config/43/controller_neptune.vdf",
            "steam/configs/123/config/42/pending.tmp",
            "steam/configs/456/config/configset_fx1.vdf",
            "steam/userdata/456/241100/remote/1234_controller_config.vdf",
            "steam/userdata/123/241100/remote/unrelated.vdf",
        ] {
            assert!(!related(Path::new(path), &lib, 42), "{path}");
        }
    }

    #[test]
    fn uninstalled_game_is_valid_only_in_the_original_library() {
        let lib = Library {
            root: "steam".into(),
            config: "cfg".into(),
            follows_preferences: true,
            account: 123,
            games: vec![Game {
                id: 42,
                name: "game".into(),
                installed: false,
                shortcut: false,
                config_key: Some("42".into()),
                layout: None,
            }],
        };
        assert!(same_target(&lib, &lib, 42));
        assert!(!same_target(&lib, &lib, 43));
        let mut other = lib.clone();
        other.account += 1;
        assert!(!same_target(&lib, &other, 42));
        other = lib.clone();
        other.root.push("other");
        assert!(!same_target(&lib, &other, 42));
        other = lib.clone();
        other.config.push("other");
        assert!(!same_target(&lib, &other, 42));
    }

    #[test]
    fn report_only_the_observed_cache_or_current_file() {
        let mut change = LayoutChange {
            cloud: true,
            updated: false,
            title: "A".into(),
            path: "layout.vdf".into(),
            fingerprint: 0,
        };
        assert!(describe(&change).contains("本地缓存新增「A」"));
        change.cloud = false;
        change.updated = true;
        assert!(describe(&change).contains("Steam 当前布局更新「A」"));
    }
}
