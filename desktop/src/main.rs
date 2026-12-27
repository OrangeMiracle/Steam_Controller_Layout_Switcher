//! Steam 手柄方案切换器 — shared GTK desktop entry point.
#![cfg_attr(windows, windows_subsystem = "windows")]

mod copy;
mod device;
mod directory;
mod lookup;
mod panels;
#[cfg(target_os = "linux")]
#[path = "linux.rs"]
mod port;
#[cfg(windows)]
#[path = "windows.rs"]
mod port;
mod widgets;

use gtk::{gdk, gio, glib, prelude::*};
use panels::{Drawer, Settings};
use scs::{
    preferences::{LastLock, Preferences},
    Game, Library,
};
use std::{cell::RefCell, collections::VecDeque, rc::Rc, sync::Arc};
use widgets::{button, column, display, wrapped, Browser, Detail, Launcher};

const TASK_DIED: &str = "后台任务异常终止";
const IDLE_NOTICE: &str = "锁定与交还仅发送请求，请在 Steam 中确认实际输入。";
type Confirmation<'a> = (&'a str, Box<dyn FnOnce()>);

fn protected(id: u32) -> bool {
    scs::deploy::check_target(id).is_err()
}

// One copy of the library across GTK's virtual list and background jobs.
struct GameRow {
    lib: Arc<Library>,
    index: usize,
    search: String,
    schemes: usize,
}

impl GameRow {
    fn game(&self) -> &Game {
        &self.lib.games[self.index]
    }
}

struct Scan {
    lib: Arc<Library>,
    last: Result<Option<LastLock>, String>,
    rows: Vec<GameRow>,
    loaded: Option<String>,
    warning: Option<String>,
    missing_config: bool,
}

fn scan() -> Result<Scan, String> {
    let mut lib = scs::discover()?;
    lib.games
        .sort_by_cached_key(|g| (!g.installed, g.name.to_lowercase(), g.id));
    let loaded = scs::last_loaded(&lib.root);
    let missing_config = lib.config.try_exists().is_ok_and(|exists| !exists);
    let counts = scs::scheme_counts(&lib);
    let warning = counts.as_ref().err().cloned();
    let lib = Arc::new(lib);
    let rows = lib
        .games
        .iter()
        .enumerate()
        .map(|(index, g)| {
            let title = g.layout.as_ref().map_or("", |l| l.title.as_str());
            let search = format!("{} {} {title}", g.id, g.name).to_lowercase();
            GameRow {
                lib: lib.clone(),
                index,
                search,
                schemes: counts
                    .as_ref()
                    .ok()
                    .and_then(|map| map.get(&g.id))
                    .copied()
                    .unwrap_or_else(|| usize::from(g.layout.is_some())),
            }
        })
        .collect();
    Ok(Scan {
        last: LastLock::load(&lib),
        lib,
        rows,
        loaded,
        warning,
        missing_config,
    })
}

#[derive(Clone, Copy)]
enum Kind {
    Good,
    Bad,
    Note,
}

#[derive(Clone, Copy, PartialEq)]
enum Job {
    Lock,
    Release,
    Deploy,
    Copy,
    PickDirectory,
    SaveDirectory,
}

// Steam's URI handler does not acknowledge actual controller input. Keep
// the dispatch state independent of both connected devices and game selection.
const REQUEST_HINT: &str = "仅显示本次接管请求状态，实际输入请在游戏中确认。";

async fn control_request<T: Send + 'static>(
    request: impl FnOnce() -> Result<T, String> + Send + 'static,
) -> Result<T, String> {
    use std::time::{Duration, Instant};
    let started = Instant::now();
    let result = gio::spawn_blocking(request)
        .await
        .unwrap_or_else(|_| Err(TASK_DIED.into()));
    // Commit successful locks and releases immediately so Steam presence
    // follows the dispatch. Keep the pending state visible on fast failures.
    if result.is_ok() {
        return result;
    }
    if let Some(rest) = Duration::from_millis(420).checked_sub(started.elapsed()) {
        glib::timeout_future(rest).await;
    }
    result
}

#[derive(Debug, PartialEq, Eq)]
enum Closing {
    Wait,
    Release,
    Exit,
}

#[derive(Clone)]
struct Held {
    game: u32,
    dispatch: u32,
    title: String,
    scheme: Option<String>,
}

#[derive(Default)]
struct State {
    library: Option<Arc<Library>>,
    directory: directory::Source,
    directory_notice: Option<(Kind, String)>,
    devices: device::Monitor,
    loaded: Option<String>,
    scan_error: Option<String>,
    missing_config: bool,
    scanning: bool,
    lookup: Option<lookup::Lookup>,
    follow: Option<lookup::Follow>,
    job: Option<Job>,
    // Only a completed dispatch from this window can establish ownership.
    held: Option<Held>,
    last: Option<LastLock>,
    idle_status: Option<&'static str>,
    // A refresh invalidates launch previews, but a guard must survive F5.
    epoch: u64,
    ownership: u64,
    closing: bool,
    close_timer: Option<glib::SourceId>,
    slow_exit: bool,
    exiting: bool,
    tray_available: bool,
    prefs: Preferences,
    launch_busy: bool,
    has_launcher: bool,
    events: VecDeque<String>,
}

impl State {
    // Commit ownership only after dispatch succeeds. A failed request keeps
    // the previous lock and its presence, as does simply selecting a scheme.
    fn set_held(&mut self, held: Option<Held>) {
        self.held = held;
        #[cfg(windows)]
        if self.prefs.auto_set_ingame_status {
            self.sync_ingame();
        }
    }

    #[cfg(windows)]
    fn ingame_target(&self) -> Option<(&Library, u32)> {
        if !self.prefs.auto_set_ingame_status || self.closing || self.exiting {
            return None;
        }
        // dispatch may be an XInput proxy. Only game identifies the source.
        Some((self.library.as_deref()?, self.held.as_ref()?.game))
    }

    #[cfg(windows)]
    fn sync_ingame(&self) {
        match self.ingame_target() {
            Some((lib, game)) => scs::hajimi::start_ingame(lib, game),
            None => scs::hajimi::stop_ingame(),
        }
    }

    fn control(&self) -> (&'static str, &'static str) {
        match self.job {
            Some(Job::Lock) => ("获取接管权限中", "pending"),
            Some(Job::Release) => ("归还接管权限中", "pending"),
            _ if self.held.is_some() => ("软件接管", "owned"),
            _ => match self.idle_status {
                Some(exception) => (exception, "pending"),
                None => ("Steam 控制", "steam"),
            },
        }
    }

    fn closing_action(&self) -> Closing {
        // Selecting a folder has no side effects or ownership. A tray exit
        // may cancel the native picker, but must wait for any pending commit.
        if self.job == Some(Job::PickDirectory) {
            Closing::Exit
        } else if self.job.is_some() || self.launch_busy {
            Closing::Wait
        } else if self.held.is_none() || !self.prefs.release_on_exit {
            Closing::Exit
        } else if self.scanning {
            Closing::Wait
        } else {
            Closing::Release
        }
    }

    fn scanned_account(&mut self, next: Option<&Library>) -> bool {
        if let (Some(old), Some(new)) = (self.library.as_ref(), next) {
            if old.account == new.account && old.root == new.root && old.config == new.config {
                return true;
            }
        }
        // /0 acts on the active Steam client. Never carry a previous account's
        // automatic release across a change or an unverified scan.
        self.ownership += 1;
        if self.held.is_some() || self.idle_status.is_some() {
            self.set_held(None);
            self.idle_status = Some("控制权待确认");
        }
        self.events.clear();
        false
    }

    #[cfg(windows)]
    fn taken_over(&mut self, ownership: u64) -> bool {
        if ownership != self.ownership || self.held.is_none() {
            return false;
        }
        self.set_held(None);
        self.idle_status = Some("控制权已由其他程序接管");
        self.ownership += 1;
        self.epoch += 1;
        true
    }
}

struct Ui {
    window: gtk::ApplicationWindow,
    account: gtk::Label,
    refresh: gtk::Button,
    hero: gtk::Box,
    status: gtk::Label,
    control_detail: gtk::Label,
    device: gtk::Label,
    retest: gtk::Button,
    release: gtk::Button,
    force_exit: gtk::Button,
    browser: Browser,
    detail: Detail,
    launcher: Launcher,
    notice: gtk::Label,
    logs: gtk::Button,
    pages: gtk::Stack,
    settings: Settings,
    drawer: Drawer,
    selection: gtk::SingleSelection,
    state: RefCell<State>,
}

impl Ui {
    fn new(app: &gtk::Application) -> Rc<Self> {
        let model = gtk::FilterListModel::new(None::<gio::ListStore>, None::<gtk::CustomFilter>);
        let selection = gtk::SingleSelection::new(Some(model));
        let ui = Rc::new(widgets::build(app, &selection));
        ui.load_preferences();
        ui.connect();
        ui.filter();
        ui.selection_changed();
        port::install(&ui);
        #[cfg(target_os = "linux")]
        ui.watch_devices();
        ui.window.present();
        ui.refresh();
        let weak = Rc::downgrade(&ui);
        ui.window.connect_is_active_notify(move |window| {
            if window.is_active() {
                if let Some(ui) = weak.upgrade() {
                    ui.recheck_device();
                    ui.returned_to_layout();
                }
            }
        });
        ui
    }

    fn connect(self: &Rc<Self>) {
        self.connect_panels();
        for (button, callback) in [
            (&self.refresh, Self::refresh as fn(&Rc<Self>)),
            (&self.retest, Self::recheck_device),
            (&self.release, Self::release),
            (&self.force_exit, Self::ask_force_exit),
            (&self.detail.lock, Self::lock),
            (&self.browser.last, Self::select_last),
            (&self.detail.lookup, Self::find_layout),
            (&self.drawer.lookup, Self::find_layout),
            (&self.detail.deploy, Self::ask_deploy),
            (&self.logs, Self::show_logs),
            (&self.settings.open, Self::show_settings),
            (&self.settings.back, Self::home),
            (&self.settings.quit, Self::quit),
            (&self.settings.choose, Self::open_schemes),
            (&self.settings.directory.choose, Self::pick_directory),
            (&self.settings.directory.reset, Self::reset_directory),
            (&self.browser.choose_directory, Self::pick_directory),
            (&self.browser.show_library, |ui: &Rc<Self>| {
                ui.browser.all.set_active(true)
            }),
            (&self.detail.schemes, Self::open_schemes),
            (&self.drawer.back, Self::close_drawer),
            (&self.drawer.lock, Self::lock_scheme),
            (&self.drawer.copy, Self::copy_scheme),
        ] {
            let weak = Rc::downgrade(self);
            button.connect_clicked(move |_| {
                if let Some(ui) = weak.upgrade() {
                    callback(&ui);
                }
            });
        }
        for (name, callback) in [
            ("refresh", Self::refresh as fn(&Rc<Self>)),
            ("find", |ui: &Rc<Self>| {
                ui.home();
                ui.browser.search.grab_focus();
            }),
            ("settings", Self::show_settings),
            ("directory", Self::pick_directory),
            ("schemes", Self::open_schemes),
            ("find-layout", Self::find_layout),
            ("back", Self::back),
            ("close", Self::quit),
        ] {
            let action = gio::SimpleAction::new(name, None);
            let weak = Rc::downgrade(self);
            action.connect_activate(move |_, _| {
                if let Some(ui) = weak.upgrade() {
                    callback(&ui);
                }
            });
            self.window.add_action(&action);
        }
        let weak = Rc::downgrade(self);
        self.browser.plans.connect_toggled(move |_| {
            if let Some(ui) = weak.upgrade() {
                ui.filter();
            }
        });
        let weak = Rc::downgrade(self);
        self.browser.search.connect_search_changed(move |_| {
            if let Some(ui) = weak.upgrade() {
                ui.filter();
            }
        });
        let weak = Rc::downgrade(self);
        self.selection.connect_selected_item_notify(move |_| {
            if let Some(ui) = weak.upgrade() {
                // Replacing the store can briefly select its first row. Wait
                // for scanned() to restore the original game and drawer once.
                if !ui.state.borrow().scanning {
                    ui.selection_changed();
                }
            }
        });
        let weak = Rc::downgrade(self);
        self.window.connect_close_request(move |_| {
            weak.upgrade()
                .map_or(glib::Propagation::Proceed, |ui| ui.close_request())
        });
    }

    fn model(&self) -> gtk::FilterListModel {
        self.selection.model().and_downcast().unwrap()
    }

    fn selected(&self) -> Option<Game> {
        self.selection
            .selected_item()
            .and_downcast::<glib::BoxedAnyObject>()
            .map(|o| o.borrow::<GameRow>().game().clone())
    }

    fn selection_changed(self: &Rc<Self>) {
        self.cancel_lookup();
        let count = self.selected_count();
        self.detail.show(self.selected().as_ref(), count);
        if self.drawer.is_open() {
            self.read_schemes();
        }
        self.sync();
    }

    fn filter(&self) {
        let plans = self.browser.plans.is_active();
        let search = self.browser.search.text().trim().to_lowercase();
        let filter = gtk::CustomFilter::new(move |o| {
            let row = o
                .downcast_ref::<glib::BoxedAnyObject>()
                .unwrap()
                .borrow::<GameRow>();
            (!plans || row.schemes > 0) && row.search.contains(&search)
        });
        self.model().set_filter(Some(&filter));
        self.show_results();
    }

    fn show_results(&self) {
        let st = self.state.borrow();
        let count = self.selection.n_items();
        let b = &self.browser;
        let searching = !b.search.text().trim().is_empty();
        b.count.set_visible(searching && !st.scanning);
        b.count.set_text(&format!("匹配 {count} 项"));
        b.choose_directory
            .set_visible(!st.scanning && st.scan_error.is_some());
        b.show_library.set_visible(
            !st.scanning
                && b.plans.is_active()
                && count == 0
                && st.library.as_ref().is_some_and(|lib| !lib.games.is_empty()),
        );
        let guidance;
        let empty = if st.scanning {
            "正在读取 Steam 游戏库…"
        } else if let Some(reason) = st.scan_error.as_deref() {
            reason
        } else if count != 0 {
            b.stack.set_visible_child_name("list");
            return;
        } else if searching {
            "没有匹配项，请更换关键词或切换到游戏库。"
        } else if st.missing_config {
            guidance = format!("已找到 Steam\n{}\n\n当前账号尚未生成手柄布局目录。可在游戏库中选中游戏，点击「查找 Steam 布局」。",st.library.as_ref().map_or(String::new(),|lib| lib.root.display().to_string()));
            &guidance
        } else if b.plans.is_active() {
            "未找到本地方案。请切换到游戏库，选择游戏并查找 Steam 布局。"
        } else {
            "当前账号的游戏库为空。"
        };
        b.empty.set_text(empty);
        b.stack.set_visible_child_name("empty");
    }

    fn refresh(self: &Rc<Self>) {
        self.refresh_target(None);
    }

    fn refresh_target(self: &Rc<Self>, target: Option<u32>) {
        {
            let mut st = self.state.borrow_mut();
            if st.scanning || st.job.is_some() || st.launch_busy || st.closing {
                return;
            }
            st.scanning = true;
            st.directory_notice = None;
            st.epoch += 1;
        }
        self.cancel_lookup();
        self.recheck_device();
        self.show_results();
        self.sync();
        let ui = self.clone();
        glib::spawn_future_local(async move {
            let (source, result) = gio::spawn_blocking(|| (directory::Source::read(), scan()))
                .await
                .unwrap_or_else(|_| (directory::Source::Unknown, Err(TASK_DIED.into())));
            ui.state.borrow_mut().directory = source;
            ui.scanned(result, target);
        });
    }

    fn scanned(self: &Rc<Self>, result: Result<Scan, String>, target: Option<u32>) {
        if self.state.borrow().exiting {
            return;
        }
        let old_id = self.selected().map(|g| g.id);
        let scheme = self.drawer.selected_id();
        let store = gio::ListStore::new::<glib::BoxedAnyObject>();
        let mut restore = false;
        match result {
            Ok(Scan {
                lib,
                last,
                rows,
                loaded,
                warning,
                missing_config,
            }) => {
                let account = format!("账号  {}", lib.account);
                self.account.set_text(&account);
                self.account
                    .set_tooltip_text(Some(&format!("{account}\n{}", lib.root.display())));
                let plans = rows.iter().filter(|g| g.schemes > 0).count();
                self.browser.plans.set_label(&format!("已有方案  {plans}"));
                self.browser
                    .all
                    .set_label(&format!("游戏库  {}", lib.games.len()));
                let objects: Vec<_> = rows.into_iter().map(glib::BoxedAnyObject::new).collect();
                store.splice(0, 0, &objects);
                let mut st = self.state.borrow_mut();
                restore = st.scanned_account(Some(&lib));
                if !restore {
                    self.notice.set_css_classes(&["caption"]);
                    display(&self.notice, IDLE_NOTICE);
                }
                st.library = Some(lib);
                st.loaded = loaded;
                st.scan_error = None;
                st.missing_config = missing_config;
                drop(st);
                self.set_last(last);
                if let Some(reason) = warning {
                    self.message(Kind::Bad, &format!("无法统计关联方案，{reason}"));
                }
            }
            Err(e) => {
                display(&self.account, "未读取到账号");
                self.browser.plans.set_label("已有方案");
                self.browser.all.set_label("游戏库");
                let mut st = self.state.borrow_mut();
                st.scanned_account(None);
                st.library = None;
                st.loaded = None;
                st.missing_config = false;
                st.scan_error = Some(match &st.directory {
                    directory::Source::Environment(path) => format!("无法读取 SCS_STEAM_ROOT 指定的目录\n{}\n\n{e}\n请选择 Steam 目录，或在设置中恢复自动检测。",path.display()),
                    _ => format!("{e}\n\n请检查 Steam 目录和登录账号。"),
                });
                drop(st);
                self.set_last(Ok(None));
                self.message(Kind::Bad, &format!("扫描失败，{e}"));
            }
        }
        if let Some(id) = target.filter(|_| restore) {
            // A source-only search, or the "已有方案" filter, can hide a
            // newly written shortcut. Show the exact destination after copy.
            self.browser.search.set_text(&id.to_string());
            self.browser.all.set_active(true);
            self.filter();
        }
        self.model().set_model(Some(&store));
        if let Some(id) = target.or(old_id).filter(|_| restore) {
            self.select_game(id);
        }
        if !restore {
            self.drawer.last.take();
        }
        self.state.borrow_mut().scanning = false;
        self.drawer
            .restore_id(scheme.filter(|_| {
                target.is_none() && restore && old_id == self.selected().map(|g| g.id)
            }));
        self.show_results();
        self.selection_changed();
        if target.is_some()
            && (!restore || target != self.selected().map(|g| g.id))
            && self.library().is_some()
        {
            self.message(
                Kind::Note,
                "写入后账号或目标已变化，请刷新并在 Steam 中确认。",
            );
        }
        let closing = self.state.borrow().closing;
        if closing {
            self.quit();
        }
    }

    fn library(&self) -> Option<Arc<Library>> {
        self.state.borrow().library.clone()
    }

    fn select_game(&self, id: u32) -> bool {
        let Some(index) = (0..self.selection.n_items()).find(|&i| {
            self.selection
                .item(i)
                .and_downcast::<glib::BoxedAnyObject>()
                .is_some_and(|obj| obj.borrow::<GameRow>().game().id == id)
        }) else {
            return false;
        };
        self.selection.set_selected(index);
        true
    }

    fn set_last(&self, result: Result<Option<LastLock>, String>) {
        let (title, hint) = match &result {
            Ok(Some(record)) => (record.title.as_str(), "选中上次锁定的方案，不会自动锁定"),
            Ok(None) => ("暂无记录", "成功发送锁定请求后可在这里快速选择"),
            Err(reason) => {
                self.message(Kind::Note, reason);
                (reason.as_str(), "请刷新或重新选择方案")
            }
        };
        self.browser.last_title.set_text(title);
        self.browser
            .last
            .set_tooltip_text(Some(&format!("{title}\n{hint}")));
        self.browser
            .last
            .update_property(&[gtk::accessible::Property::Label(&format!(
                "选择上次锁定方案  {title}"
            ))]);
        self.state.borrow_mut().last = result.ok().flatten();
    }

    fn select_last(self: &Rc<Self>) {
        let Some(record) = self.state.borrow().last.clone() else {
            return;
        };
        // Avoid starting a drawer read for an intermediate selection as the
        // search and filter change. An AppID substring alone is ambiguous.
        self.drawer.stack.set_visible_child_name("detail");
        self.browser.search.set_text(&record.game.to_string());
        self.browser.all.set_active(true);
        self.filter();
        if !self.select_game(record.game) {
            self.message(Kind::Note, "上次锁定的游戏不在当前游戏库中，请刷新。");
            return;
        }
        self.drawer.last.replace(Some(record));
        self.open_schemes();
    }

    #[cfg(windows)]
    fn held(&self) -> Option<u32> {
        self.state.borrow().held.as_ref().map(|h| h.dispatch)
    }

    fn sync(&self) {
        let game = self.selected();
        let st = self.state.borrow();
        let ready = st.job.is_none() && !st.launch_busy && !st.closing;
        let active = ready && !st.scanning && st.library.is_some();
        self.browser.last.set_sensitive(active && st.last.is_some());
        self.refresh.set_sensitive(ready && !st.scanning);
        self.release.set_sensitive(ready);
        self.release.set_visible(!st.slow_exit);
        self.sync_directory(&st);
        self.force_exit.set_visible(st.slow_exit);
        self.sync_panels(&st, active && game.is_some());
        let can_lookup =
            active && game.as_ref().is_some_and(|g| g.config_key.is_some()) && st.lookup.is_none();
        self.detail.lookup.set_sensitive(can_lookup);
        self.drawer.lookup.set_sensitive(can_lookup);
        self.detail
            .lock
            .set_sensitive(active && game.as_ref().is_some_and(|g| g.layout.is_some()));
        self.detail.deploy.set_sensitive(
            active
                && game.is_some_and(|g| !g.shortcut && g.config_key.is_some() && !protected(g.id)),
        );
        self.launcher
            .start
            .set_sensitive(cfg!(windows) && active && st.has_launcher);
        self.launcher.choose.set_sensitive(cfg!(windows) && ready);
        self.launcher
            .static_only
            .set_sensitive(cfg!(windows) && ready);
        let (status, tone) = st.control();
        self.hero.set_css_classes(&["hero", tone]);
        self.status.set_text(status);
        let detail = match (&st.held, st.job) {
            (Some(h), job) if job != Some(Job::Lock) => {
                if h.game != h.dispatch {
                    format!("代理锁定  ·  {}  ({} → {})", h.title, h.game, h.dispatch)
                } else {
                    format!("{}  ({})", h.title, h.game)
                }
            }
            _ => REQUEST_HINT.into(),
        };
        display(&self.control_detail, &detail);
    }

    fn message(&self, kind: Kind, text: &str) {
        if matches!(kind, Kind::Bad) && !self.window.is_visible() {
            self.present();
        }
        let style = match kind {
            Kind::Good => "success",
            Kind::Bad => "error",
            Kind::Note => "caption",
        };
        self.notice.set_css_classes(&[style]);
        display(&self.notice, text);
        let time = glib::DateTime::now_local()
            .and_then(|t| t.format("%H:%M:%S"))
            .unwrap_or_default();
        let mut state = self.state.borrow_mut();
        state.events.push_front(format!("{time}    {text}"));
        state.events.truncate(60);
    }

    // Serialize writes and URI dispatch, and let pending jobs finish on close.
    fn begin(&self, job: Job) -> bool {
        {
            let mut st = self.state.borrow_mut();
            if st.job.is_some()
                || st.launch_busy
                || (job != Job::Release && st.closing)
                || (job != Job::Release && st.scanning)
            {
                return false;
            }
            st.epoch += 1;
            if matches!(job, Job::Release | Job::Lock) {
                st.ownership += 1;
            }
            st.job = Some(job);
        }
        self.cancel_lookup();
        self.sync();
        true
    }

    fn finish(self: &Rc<Self>) {
        let closing = {
            let mut st = self.state.borrow_mut();
            st.job = None;
            st.closing
        };
        self.sync();
        if closing {
            self.quit();
        }
    }

    fn lock(self: &Rc<Self>) {
        if self.state.borrow().scanning {
            return;
        }
        if let Some(g) = self.selected() {
            self.send_lock(g);
        }
    }

    fn send_lock(self: &Rc<Self>, g: Game) {
        if self.state.borrow().scanning {
            return;
        }
        let Some(layout) = g.layout else { return };
        self.dispatch_lock(
            Held {
                game: g.id,
                dispatch: g.id,
                title: format!("{}  ·  {}", g.name, layout.title),
                scheme: None,
            },
            true,
        );
    }

    fn dispatch_lock(self: &Rc<Self>, mut request: Held, manual: bool) {
        let Some(lib) = self.library() else { return };
        if !self.begin(Job::Lock) {
            return;
        }
        let expected = self
            .drawer
            .last
            .borrow()
            .clone()
            .filter(|r| self.drawer.is_open() && r.game == request.game);
        let ownership = self.state.borrow().ownership;
        let ui = self.clone();
        glib::spawn_future_local(async move {
            let title = request.title.clone();
            match control_request(move || {
                // Guard reassertions use a previously verified slot. Only a
                // manual request should prepare a proxy or replace history.
                let record = if manual {
                    let record = LastLock::capture(&lib, request.game, request.scheme.as_deref())?;
                    if expected.is_some_and(|last| !last.matches(&record)) {
                        return Err("上次锁定方案已变更，请刷新后重新选择。".into());
                    }
                    Some(record)
                } else {
                    None
                };
                if let Some(key) = request.scheme.as_deref().filter(|_| manual) {
                    request.dispatch = scs::prepare_scheme(&lib, request.game, key)?;
                }
                scs::lock(&lib, request.dispatch)?;
                let warning = record.as_ref().and_then(|r| r.save().err());
                Ok::<_, String>((request, record, warning))
            })
            .await
            {
                Ok((held, record, warning)) if ui.state.borrow().ownership == ownership => {
                    {
                        let mut st = ui.state.borrow_mut();
                        st.set_held(Some(held));
                        st.idle_status = None;
                    }
                    if record.is_some() {
                        ui.set_last(Ok(record));
                    }
                    if let Some(reason) = warning {
                        ui.message(
                            Kind::Note,
                            &format!("锁定请求已发送。上次方案仅本次可用，{reason}"),
                        );
                    } else {
                        ui.message(
                            Kind::Good,
                            &format!("已发送「{title}」的锁定请求，请在游戏中确认输入。"),
                        );
                    }
                }
                Ok(_) => ui.message(Kind::Note, "账号或目录无法确认，已停止自动交还。"),
                Err(e) => ui.message(Kind::Bad, &format!("锁定失败，{e}")),
            }
            ui.finish();
        });
    }

    fn release(self: &Rc<Self>) {
        self.dispatch_release(false);
    }

    fn dispatch_release(self: &Rc<Self>, automatic: bool) {
        if !self.begin(Job::Release) {
            return;
        }
        let lib = self.library();
        let ui = self.clone();
        glib::spawn_future_local(async move {
            match control_request(move || {
                // The client may have switched accounts since the last refresh.
                // Explicit hand-back remains available even without a library.
                if automatic {
                    if let Err(e) = lib
                        .as_deref()
                        .ok_or_else(|| "未读取到账号".to_owned())
                        .and_then(scs::verify_account)
                    {
                        return Ok(Some(e));
                    }
                }
                scs::release().map(|_| None)
            })
            .await
            {
                Ok(Some(e)) => {
                    let mut st = ui.state.borrow_mut();
                    st.set_held(None);
                    st.idle_status = Some("账号或目录无法确认");
                    drop(st);
                    ui.message(Kind::Note, &format!("已跳过自动交还，{e}"));
                }
                Ok(None) => {
                    let mut st = ui.state.borrow_mut();
                    st.set_held(None);
                    st.idle_status = None;
                    drop(st);
                    ui.message(Kind::Good, "已向 Steam 发送交还请求，请确认实际输入。");
                }
                Err(e) => {
                    let closing = {
                        let mut st = ui.state.borrow_mut();
                        if let Some(timer) = st.close_timer.take() {
                            timer.remove();
                        }
                        st.slow_exit = false;
                        std::mem::take(&mut st.closing)
                    };
                    ui.message(Kind::Bad, &format!("交还失败，请重试。{e}"));
                    if closing {
                        ui.present();
                        let owner = ui.clone();
                        let ownership = ui.state.borrow().ownership;
                        ui.confirm(
                            "未能交还给 Steam",
                            &format!(
                                "{e}\n\n取消可返回窗口重试。强制退出可能使手柄继续使用旧方案。"
                            ),
                            "强制退出",
                            move || {
                                if owner.state.borrow().ownership == ownership {
                                    owner.exit_now();
                                } else {
                                    owner.quit();
                                }
                            },
                        );
                    }
                }
            }
            ui.finish();
        });
    }

    fn quit(self: &Rc<Self>) {
        self.state.borrow_mut().closing = true;
        if self.close_request() == glib::Propagation::Proceed {
            self.window.destroy();
        }
    }

    // A platform handler (e.g. xdg-open) may never return. Keep the window
    // reachable during shutdown, without a background timer while idle.
    fn watch_close(self: &Rc<Self>) {
        let mut st = self.state.borrow_mut();
        if st.close_timer.is_some() || st.slow_exit {
            return;
        }
        let weak = Rc::downgrade(self);
        st.close_timer = Some(glib::timeout_add_local_once(
            std::time::Duration::from_secs(8),
            move || {
                let Some(ui) = weak.upgrade() else {
                    return;
                };
                let mut st = ui.state.borrow_mut();
                st.close_timer = None;
                if !st.closing || st.exiting {
                    return;
                }
                st.slow_exit = true;
                drop(st);
                ui.present();
                ui.sync();
                ui.message(Kind::Bad, "退出仍在等待操作完成。可继续等待或强制退出。");
            },
        ));
    }

    fn ask_force_exit(self: &Rc<Self>) {
        let ui = self.clone();
        self.confirm(
            "强制退出程序",
            "操作尚未结束。强制退出可能中断写入，或使手柄继续使用旧方案。取消可继续等待。",
            "强制退出",
            move || {
                if ui.state.borrow().slow_exit {
                    ui.exit_now();
                }
            },
        );
    }

    fn exit_now(&self) {
        if std::mem::replace(&mut self.state.borrow_mut().exiting, true) {
            return;
        }
        port::shutdown();
        if let Some(app) = self.window.application() {
            app.quit();
        }
    }

    fn present(&self) {
        if !self.state.borrow().exiting {
            self.window.unminimize();
            self.window.present();
        }
    }

    fn set_tray_available(&self, available: bool) {
        let lost = {
            let mut st = self.state.borrow_mut();
            let previous = std::mem::replace(&mut st.tray_available, available);
            previous && !available && !st.closing && !st.exiting
        };
        self.update_tray_hint(available);
        if !self.state.borrow().exiting {
            self.sync();
        }
        if lost && !self.window.is_visible() {
            self.present();
            self.message(Kind::Note, "系统托盘已不可用，窗口已恢复。");
        }
    }

    fn close_request(self: &Rc<Self>) -> glib::Propagation {
        let hide = {
            let st = self.state.borrow();
            !st.closing && st.prefs.should_hide_on_close(st.tray_available)
        };
        #[cfg(windows)]
        let hide = hide && port::can_hide();
        if hide {
            self.window.set_visible(false);
            return glib::Propagation::Stop;
        }
        self.cancel_lookup();
        let action = {
            let mut st = self.state.borrow_mut();
            st.closing = true;
            st.closing_action()
        };
        match action {
            Closing::Exit => {
                self.exit_now();
                return glib::Propagation::Proceed;
            }
            Closing::Wait => {
                self.message(Kind::Note, "正在等待本次操作完成后退出…");
                self.sync();
            }
            Closing::Release => self.dispatch_release(true),
        }
        self.watch_close();
        glib::Propagation::Stop
    }

    fn ask_deploy(self: &Rc<Self>) {
        let (Some(lib), Some(g)) = (self.library(), self.selected()) else {
            return;
        };
        if protected(g.id) || g.shortcut || g.config_key.is_none() {
            return;
        }
        let text = format!("{}\nAppID {}   ·   Steam 账号 {}\n\n将「自用SC」转换为纯 XInput 方案，写入目标游戏的布局和配置索引。已有文件会先备份。\n\n目标目录\n{}",
            g.name, g.id, lib.account, lib.config.join(g.id.to_string()).display());
        let ui = self.clone();
        self.confirm("确认部署方案", &text, "确认写入", move || {
            if !ui
                .library()
                .is_some_and(|current| Arc::ptr_eq(&lib, &current))
                || protected(g.id)
                || !ui.begin(Job::Deploy)
            {
                return;
            }
            ui.message(Kind::Note, "正在转换并写入方案…");
            glib::spawn_future_local(async move {
                let result = gio::spawn_blocking(move || scs::deploy::deploy(&lib, g.id))
                    .await
                    .unwrap_or_else(|_| Err(TASK_DIED.into()));
                let success = result.is_ok();
                match result {
                    Ok(path) => ui.message(
                        Kind::Good,
                        &format!("已写入方案，请在 Steam 中确认。{}", path.display()),
                    ),
                    Err(e) => ui.message(Kind::Bad, &format!("部署失败，{e}")),
                }
                ui.finish();
                if success {
                    ui.refresh();
                }
            });
        });
    }

    fn show_logs(self: &Rc<Self>) {
        let st = self.state.borrow();
        let device = if st.devices.details.is_empty() {
            "正在读取设备…"
        } else {
            &st.devices.details
        };
        // Copy only the visible platform diagnostic, never the Steam account,
        // layout paths or operation history from the rest of this dialog.
        #[cfg(target_os = "linux")]
        let (report, caption, copied) = (
            format!(
                "Linux 托盘诊断  ·  scs-desktop {}\n{}",
                env!("CARGO_PKG_VERSION"),
                port::tray_diagnostic()
            ),
            "复制托盘诊断",
            "已复制托盘诊断",
        );
        #[cfg(windows)]
        let (report, caption, copied) = (
            port::ingame_report(
                st.prefs.auto_set_ingame_status,
                &scs::hajimi::ingame_diagnostics(),
            ),
            "复制联动诊断",
            "已复制联动诊断",
        );
        let mut info = format!("{report}\n");
        #[cfg(windows)]
        if st.prefs.auto_set_ingame_status {
            info.push_str("联动跟随锁定，关闭游戏不会停止联动。重新打开本窗口可刷新进度，实际显示请在 Steam 好友列表中确认。\n");
        }
        let copy = button("", caption, "quiet");
        copy.connect_clicked(move |button| {
            button.clipboard().set_text(&report);
            button.set_label(copied);
            button.update_property(&[gtk::accessible::Property::Label(copied)]);
        });
        info.push_str(&format!("\n手柄设备（只读）\n{device}\n\n"));
        if let Some(lib) = &st.library {
            info.push_str(&format!(
                "Steam 账号  {}\n安装目录    {}\n配置目录    {}\n\nSteam 日志中最近加载的布局（刷新时读取）\n{}\n\n",
                lib.account, lib.root.display(), lib.config.display(),
                st.loaded.as_deref().unwrap_or("暂无可归属到当前账号的记录")
            ));
        }
        info.push_str("本次操作记录（最新在前）\n");
        if st.events.is_empty() {
            info.push_str("暂无操作");
        }
        for entry in &st.events {
            info.push_str(entry);
            info.push('\n');
        }
        drop(st);
        self.dialog("状态与日志", &info, None, Some(copy));
    }

    fn confirm(&self, title: &str, body: &str, action: &str, callback: impl FnOnce() + 'static) {
        self.dialog(title, body, Some((action, Box::new(callback))), None);
    }

    fn dialog(
        &self,
        title: &str,
        text: &str,
        confirm: Option<Confirmation<'_>>,
        extra_action: Option<gtk::Button>,
    ) {
        let dlg = gtk::Window::builder()
            .title(title)
            .transient_for(&self.window)
            .destroy_with_parent(true)
            .modal(true)
            .default_width(if confirm.is_some() { 480 } else { 600 })
            .build();
        let body = column(16, "dialog-body");
        let details = wrapped(text, "dialog-text");
        details.set_selectable(true);
        details.set_valign(gtk::Align::Start);
        let scroll = gtk::ScrolledWindow::builder()
            .child(&details)
            .hscrollbar_policy(gtk::PolicyType::Never)
            .propagate_natural_height(true)
            .max_content_height(360)
            .vexpand(true)
            .build();
        body.append(&scroll);
        let actions = gtk::Box::new(gtk::Orientation::Horizontal, 8);
        actions.set_halign(gtk::Align::End);
        if let Some(extra_action) = extra_action {
            actions.append(&extra_action);
        }
        let cancel = button(
            "",
            if confirm.is_some() {
                "取消"
            } else {
                "关闭"
            },
            "tonal",
        );
        let weak = dlg.downgrade();
        cancel.connect_clicked(move |_| {
            if let Some(d) = weak.upgrade() {
                d.close();
            }
        });
        actions.append(&cancel);
        if let Some((name, callback)) = confirm {
            let accept = button("", name, "primary");
            let weak = dlg.downgrade();
            let slot = RefCell::new(Some(callback));
            accept.connect_clicked(move |_| {
                if let Some(callback) = slot.take() {
                    if let Some(d) = weak.upgrade() {
                        d.close();
                    }
                    callback();
                }
            });
            actions.append(&accept);
        }
        body.append(&actions);
        dlg.set_child(Some(&body));
        Self::escape_closes(&dlg);
        // Otherwise GTK initially focuses and selects the entire preview label.
        gtk::prelude::GtkWindowExt::set_focus(&dlg, Some(&cancel));
        dlg.present();
    }

    fn escape_closes(dlg: &gtk::Window) {
        let keys = gtk::EventControllerKey::new();
        let weak = dlg.downgrade();
        keys.connect_key_pressed(move |_, key, _, _| {
            if key == gdk::Key::Escape {
                if let Some(d) = weak.upgrade() {
                    d.close();
                }
                return glib::Propagation::Stop;
            }
            glib::Propagation::Proceed
        });
        dlg.add_controller(keys);
    }
}

#[cfg(windows)]
impl Ui {
    fn set_launcher_path(&self, path: Option<&std::path::Path>) {
        let name = path
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| "未选择启动器".into());
        display(&self.launcher.path, &name);
        self.state.borrow_mut().has_launcher = path.is_some();
        self.sync();
    }

    fn set_launch_busy(self: &Rc<Self>, busy: bool) {
        if busy {
            self.cancel_lookup();
        }
        self.state.borrow_mut().launch_busy = busy;
        self.sync();
        if !busy && self.state.borrow().closing {
            self.quit();
        }
    }

    fn epoch(&self) -> u64 {
        self.state.borrow().epoch
    }

    fn ownership(&self) -> u64 {
        self.state.borrow().ownership
    }

    fn next_ownership(&self) -> u64 {
        let mut st = self.state.borrow_mut();
        st.ownership += 1;
        st.ownership
    }

    fn guard_busy(&self) -> bool {
        let st = self.state.borrow();
        st.scanning || st.launch_busy || st.job.is_some()
    }

    fn guard_taken_over(&self, ownership: u64) {
        let changed = self.state.borrow_mut().taken_over(ownership);
        if changed {
            self.sync();
            self.message(Kind::Note, "检测到外部接管，退出时将保留当前控制权。");
        }
    }

    fn guard_can_dispatch(&self, ownership: u64) -> bool {
        let st = self.state.borrow();
        if ownership != st.ownership || st.held.is_none() || st.closing {
            return false;
        }
        if st.job.is_some() || st.launch_busy {
            drop(st);
            self.message(
                Kind::Note,
                "当前操作尚未完成，已跳过守护请求，请检查手柄输入。",
            );
            return false;
        }
        true
    }

    fn guard_release(self: &Rc<Self>, ownership: u64) {
        if self.guard_can_dispatch(ownership) {
            if self.state.borrow().scanning {
                self.message(
                    Kind::Note,
                    "正在核对 Steam 账号，已跳过自动交还，请检查手柄输入。",
                );
                return;
            }
            self.dispatch_release(true);
        }
    }

    fn guard_reassert(self: &Rc<Self>, ownership: u64, id: u32) {
        if self.held() != Some(id) {
            return;
        }
        // Reassert is evidence that the launcher took the slot. A failed
        // reassert must never leave /0 armed against the launcher's lock.
        let can_send = self.guard_can_dispatch(ownership);
        let previous = self.state.borrow().held.clone();
        self.guard_taken_over(ownership);
        if !can_send {
            return;
        }
        // Re-use the validated dispatch ID. A proxy isn't itself a library game.
        if let Some(held) = previous {
            self.dispatch_lock(held, false);
        }
    }
}

fn main() -> glib::ExitCode {
    #[cfg(windows)]
    if scs::hajimi::run_ingame_worker() {
        return glib::ExitCode::SUCCESS;
    }
    // Set the process default before GTK (or any of our worker threads) starts.
    // An explicit renderer, including an empty setting, belongs to the user.
    if std::env::var_os("GSK_RENDERER").is_none() {
        std::env::set_var("GSK_RENDERER", "cairo");
        scs::omit_default_renderer_from_children();
    }
    let Some(_instance) = port::instance() else {
        return glib::ExitCode::SUCCESS;
    };
    let app = gtk::Application::builder()
        .application_id("org.steamcontrollerswitcher.Desktop")
        .build();
    app.connect_startup(|app| {
        if let Some(settings) = gtk::Settings::default() {
            settings.set_gtk_application_prefer_dark_theme(true);
        }
        if let Some(display) = gdk::Display::default() {
            let provider = gtk::CssProvider::new();
            provider.load_from_data(include_str!("style.css"));
            gtk::style_context_add_provider_for_display(
                &display,
                &provider,
                gtk::STYLE_PROVIDER_PRIORITY_APPLICATION,
            );
        }
        app.set_accels_for_action("win.refresh", &["F5", "<Primary>r"]);
        app.set_accels_for_action("win.find", &["<Primary>f"]);
        app.set_accels_for_action("win.close", &["<Primary>q"]);
        app.set_accels_for_action("win.settings", &["<Primary>comma"]);
        app.set_accels_for_action("win.directory", &["<Primary>o"]);
        app.set_accels_for_action("win.schemes", &["<Primary>l"]);
        app.set_accels_for_action("win.find-layout", &["<Primary><Shift>l"]);
        app.set_accels_for_action("win.back", &["Escape"]);
    });
    let main_ui: RefCell<Option<Rc<Ui>>> = RefCell::default();
    app.connect_activate(move |app| {
        if let Some(ui) = main_ui.borrow().as_ref() {
            ui.present();
            return;
        }
        main_ui.replace(Some(Ui::new(app)));
    });
    app.run()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(windows)]
    #[test]
    fn presence_follows_the_locked_game_even_when_a_proxy_was_dispatched() {
        let mut state = State {
            library: Some(Arc::new(Library {
                follows_preferences: false,
                account: 42,
                root: "steam".into(),
                config: "steam/config/42".into(),
                games: vec![],
            })),
            ..State::default()
        };
        state.prefs.auto_set_ingame_status = true;
        assert!(state.ingame_target().is_none());
        state.prefs.auto_set_ingame_status = false;
        state.set_held(Some(Held {
            game: 570,
            dispatch: 620,
            title: "proxy".into(),
            scheme: Some("cloud:scheme".into()),
        }));
        assert!(state.ingame_target().is_none());
        state.prefs.auto_set_ingame_status = true;
        let (library, game) = state.ingame_target().unwrap();
        assert_eq!((library.account, game), (42, 570));
        state.closing = true;
        assert!(state.ingame_target().is_none());
        state.closing = false;
        state.library = None;
        assert!(state.ingame_target().is_none());
    }

    #[test]
    fn request_state_preserves_the_last_owner_until_success() {
        let mut state = State::default();
        assert_eq!(state.control(), ("Steam 控制", "steam"));
        state.job = Some(Job::Lock);
        assert_eq!(state.control(), ("获取接管权限中", "pending"));
        state.job = None; // failed lock
        assert_eq!(state.control(), ("Steam 控制", "steam"));
        state.held = Some(Held {
            game: 570,
            dispatch: 620,
            title: "game".into(),
            scheme: Some("workshop:61".into()),
        });
        assert_eq!(state.control(), ("软件接管", "owned"));
        state.job = Some(Job::Copy);
        assert_eq!(state.control(), ("软件接管", "owned"));
        assert_eq!(state.closing_action(), Closing::Wait);
        state.job = Some(Job::Release);
        assert_eq!(state.control(), ("归还接管权限中", "pending"));
        state.job = None; // failed hand-back
        assert_eq!(state.control(), ("软件接管", "owned"));
        state.held = None;
        assert_eq!(state.control(), ("Steam 控制", "steam"));
        state.idle_status = Some("外部接管");
        assert_eq!(state.control(), ("外部接管", "pending"));
    }

    #[test]
    fn even_an_immediate_failure_yields_the_ui_before_restoring_state() {
        let context = glib::MainContext::new();
        let started = std::time::Instant::now();
        let result = context.block_on(control_request(|| Err::<(), _>("failed".into())));
        assert_eq!(result, Err("failed".into()));
        assert!(started.elapsed() >= std::time::Duration::from_millis(400));
    }

    #[test]
    fn closing_waits_for_writes_and_releases_a_held_proxy_only_once() {
        let mut state = State::default();
        assert_eq!(state.closing_action(), Closing::Exit);
        state.job = Some(Job::Lock);
        assert_eq!(state.closing_action(), Closing::Wait);
        state.job = None;
        state.held = Some(Held {
            game: 570,
            dispatch: 620,
            title: "proxy".into(),
            scheme: Some("cloud:scheme".into()),
        });
        assert_eq!(state.closing_action(), Closing::Release);
        state.scanning = true;
        assert_eq!(state.closing_action(), Closing::Wait);
        state.scanning = false;
        state.prefs.release_on_exit = false;
        assert_eq!(state.closing_action(), Closing::Exit);
        state.prefs.release_on_exit = true;
        state.job = Some(Job::Release);
        assert_eq!(state.closing_action(), Closing::Wait);
        state.held = None;
        state.job = None;
        assert_eq!(state.closing_action(), Closing::Exit);
    }

    #[test]
    fn only_a_verified_same_account_preserves_the_lock() {
        let lib = Library {
            follows_preferences: false,
            account: 42,
            root: "steam".into(),
            config: "steam/config/42".into(),
            games: vec![],
        };
        let mut state = State {
            library: Some(Arc::new(lib.clone())),
            held: Some(Held {
                game: 570,
                dispatch: 570,
                title: "game".into(),
                scheme: None,
            }),
            ownership: 7,
            ..State::default()
        };
        assert!(state.scanned_account(Some(&lib)));
        assert_eq!(state.ownership, 7);
        assert!(state.held.is_some());
        for next in [
            None,
            Some(Library {
                account: 43,
                ..lib.clone()
            }),
            Some(Library {
                root: "other".into(),
                ..lib.clone()
            }),
            Some(Library {
                config: "other/config".into(),
                ..lib.clone()
            }),
        ] {
            let previous = state.ownership;
            state.held = Some(Held {
                game: 570,
                dispatch: 570,
                title: "game".into(),
                scheme: None,
            });
            assert!(!state.scanned_account(next.as_ref()));
            assert!(state.held.is_none());
            assert_ne!(state.ownership, previous);
        }
    }
}
