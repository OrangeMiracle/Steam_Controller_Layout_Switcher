//! Steam 手柄方案切换器 — shared GTK desktop entry point.
#![cfg_attr(windows, windows_subsystem = "windows")]

#[cfg(target_os = "linux")]
#[path = "linux.rs"]
mod port;
#[cfg(windows)]
#[path = "windows.rs"]
mod port;
mod widgets;

use gtk::{gdk, gio, glib, prelude::*};
use scs::{Game, Library};
use std::{cell::RefCell, collections::VecDeque, rc::Rc, sync::Arc};
use widgets::{button, column, display, wrapped, Browser, Detail, Launcher};

const TASK_DIED: &str = "后台任务异常终止";
const IDLE_NOTICE: &str = "锁定与交还仅发送请求，请在 Steam 中确认实际输入。";
type Confirmation<'a> = (&'a str, Box<dyn FnOnce()>);

fn protected(id: u32) -> bool {
    matches!(id, 2_622_380 | 413_080)
}

// One copy of the library across GTK's virtual list and background jobs.
struct GameRow {
    lib: Arc<Library>,
    index: usize,
    search: String,
}

impl GameRow {
    fn game(&self) -> &Game {
        &self.lib.games[self.index]
    }
}

struct Scan {
    lib: Arc<Library>,
    rows: Vec<GameRow>,
    loaded: Option<String>,
}

fn scan() -> Result<Scan, String> {
    let mut lib = scs::discover()?;
    lib.games
        .sort_by_cached_key(|g| (!g.installed, g.name.to_lowercase(), g.id));
    let loaded = scs::last_loaded(&lib.root);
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
            }
        })
        .collect();
    Ok(Scan { lib, rows, loaded })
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
}

#[derive(Default)]
struct State {
    library: Option<Arc<Library>>,
    device_details: String,
    loaded: Option<String>,
    scan_error: Option<String>,
    scanning: bool,
    job: Option<Job>,
    // Only a completed dispatch from this window can establish ownership.
    held: Option<(u32, String)>,
    idle_status: Option<&'static str>,
    // A refresh invalidates launch previews, but a guard must survive F5.
    epoch: u64,
    ownership: u64,
    closing: bool,
    launch_busy: bool,
    has_launcher: bool,
    events: VecDeque<String>,
}

impl State {
    fn scanned_account(&mut self, next: Option<&Library>) -> bool {
        if let (Some(old), Some(new)) = (self.library.as_ref(), next) {
            if old.account == new.account && old.root == new.root && old.config == new.config {
                return true;
            }
        }
        // /0 acts on the active Steam client. Never carry a previous account's
        // automatic release across a change or an unverified scan.
        self.ownership += 1;
        self.held = None;
        self.idle_status = None;
        self.events.clear();
        false
    }

    #[cfg(windows)]
    fn taken_over(&mut self, ownership: u64) -> bool {
        if ownership != self.ownership || self.held.is_none() {
            return false;
        }
        self.held = None;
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
    status: gtk::Label,
    device: gtk::Label,
    release: gtk::Button,
    browser: Browser,
    detail: Detail,
    launcher: Launcher,
    notice: gtk::Label,
    logs: gtk::Button,
    selection: gtk::SingleSelection,
    state: RefCell<State>,
}

impl Ui {
    fn new(app: &gtk::Application) -> Rc<Self> {
        let model = gtk::FilterListModel::new(None::<gio::ListStore>, None::<gtk::CustomFilter>);
        let selection = gtk::SingleSelection::new(Some(model));
        let ui = Rc::new(widgets::build(app, &selection));
        ui.connect();
        ui.filter();
        ui.selection_changed();
        port::install(&ui);
        ui.window.present();
        ui.refresh();
        ui
    }

    fn connect(self: &Rc<Self>) {
        for (button, callback) in [
            (&self.refresh, Self::refresh as fn(&Rc<Self>)),
            (&self.release, Self::release),
            (&self.detail.lock, Self::lock),
            (&self.detail.deploy, Self::ask_deploy),
            (&self.logs, Self::show_logs),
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
                ui.browser.search.grab_focus();
            }),
            ("close", |ui: &Rc<Self>| ui.window.close()),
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
                ui.selection_changed();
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

    fn selection_changed(&self) {
        self.detail.show(self.selected().as_ref());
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
            (!plans || row.game().layout.is_some()) && row.search.contains(&search)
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
        let empty = if st.scanning {
            "正在读取 Steam 游戏库…"
        } else if let Some(reason) = st.scan_error.as_deref() {
            reason
        } else if count != 0 {
            b.stack.set_visible_child_name("list");
            return;
        } else if searching {
            "没有匹配项，请更换关键词或切换到游戏库。"
        } else if b.plans.is_active() {
            "未找到本地方案，请切换到游戏库选择部署目标。"
        } else {
            "当前账号的游戏库为空。"
        };
        b.empty.set_text(empty);
        b.stack.set_visible_child_name("empty");
    }

    fn refresh(self: &Rc<Self>) {
        {
            let mut st = self.state.borrow_mut();
            if st.scanning || st.job.is_some() || st.launch_busy || st.closing {
                return;
            }
            st.scanning = true;
            st.epoch += 1;
        }
        self.show_results();
        self.sync();
        let ui = self.clone();
        glib::spawn_future_local(async move {
            let (device, result) = gio::spawn_blocking(|| (scs::device_status(), scan()))
                .await
                .unwrap_or_else(|_| ("设备检测失败".into(), Err(TASK_DIED.into())));
            // Keep OS diagnostics in the detail view, away from the main status.
            let summary = if device.starts_with("无法读取 HID 设备") {
                "无法读取手柄设备，请查看「状态与日志」"
            } else {
                &device
            };
            ui.device.set_text(summary);
            ui.device.set_tooltip_text(Some(&device));
            ui.state.borrow_mut().device_details = device;
            ui.scanned(result);
        });
    }

    fn scanned(&self, result: Result<Scan, String>) {
        let old_id = self.selected().map(|g| g.id);
        let store = gio::ListStore::new::<glib::BoxedAnyObject>();
        let mut restore = false;
        match result {
            Ok(Scan { lib, rows, loaded }) => {
                let account = format!("账号  {}", lib.account);
                self.account.set_text(&account);
                self.account
                    .set_tooltip_text(Some(&format!("{account}\n{}", lib.root.display())));
                let plans = lib.games.iter().filter(|g| g.layout.is_some()).count();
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
            }
            Err(e) => {
                display(&self.account, "未读取到账号");
                self.browser.plans.set_label("已有方案");
                self.browser.all.set_label("游戏库");
                let mut st = self.state.borrow_mut();
                st.scanned_account(None);
                st.library = None;
                st.loaded = None;
                st.scan_error = Some(format!("{e}\n\n请检查 Steam 目录和账号后刷新。"));
                drop(st);
                self.message(Kind::Bad, &format!("扫描失败，{e}"));
            }
        }
        self.model().set_model(Some(&store));
        if let Some(id) = old_id.filter(|_| restore) {
            if let Some(index) = (0..self.selection.n_items()).find(|&i| {
                self.selection
                    .item(i)
                    .and_downcast::<glib::BoxedAnyObject>()
                    .is_some_and(|obj| obj.borrow::<GameRow>().game().id == id)
            }) {
                self.selection.set_selected(index);
            }
        }
        self.state.borrow_mut().scanning = false;
        self.show_results();
        self.selection_changed();
        let closing = self.state.borrow().closing;
        if closing {
            self.window.close();
        }
    }

    fn library(&self) -> Option<Arc<Library>> {
        self.state.borrow().library.clone()
    }

    fn held(&self) -> Option<u32> {
        self.state.borrow().held.as_ref().map(|(id, _)| *id)
    }

    fn sync(&self) {
        let game = self.selected();
        let st = self.state.borrow();
        let ready = st.job.is_none() && !st.launch_busy && !st.closing;
        let active = ready && !st.scanning && st.library.is_some();
        self.refresh.set_sensitive(ready && !st.scanning);
        self.release.set_sensitive(ready);
        self.detail
            .lock
            .set_sensitive(active && game.as_ref().is_some_and(|g| g.layout.is_some()));
        self.detail
            .deploy
            .set_sensitive(active && game.is_some_and(|g| !protected(g.id)));
        self.launcher.start.set_sensitive(active && st.has_launcher);
        self.launcher.choose.set_sensitive(ready);
        self.launcher.static_only.set_sensitive(ready);
        let status = match st.job {
            Some(Job::Lock) => "正在请求锁定…".into(),
            Some(Job::Release) => "正在交还给 Steam…".into(),
            _ => match &st.held {
                Some((id, name)) => format!("已请求锁定  ·  {name}  ({id})"),
                None => st.idle_status.unwrap_or("本次未锁定方案").into(),
            },
        };
        display(&self.status, &status);
        if self.held().is_some() {
            self.release.add_css_class("held");
        } else {
            self.release.remove_css_class("held");
        }
    }

    fn message(&self, kind: Kind, text: &str) {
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
                || (job == Job::Deploy && st.scanning)
            {
                return false;
            }
            st.epoch += 1;
            if matches!(job, Job::Release | Job::Lock) {
                st.ownership += 1;
            }
            st.job = Some(job);
        }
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
            self.window.close();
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
        let Some(lib) = self.library() else { return };
        if g.layout.is_none() || !self.begin(Job::Lock) {
            return;
        }
        let id = g.id;
        let ownership = self.state.borrow().ownership;
        let ui = self.clone();
        glib::spawn_future_local(async move {
            match gio::spawn_blocking(move || scs::lock(&lib, id))
                .await
                .unwrap_or_else(|_| Err(TASK_DIED.into()))
            {
                Ok(()) if ui.state.borrow().ownership == ownership => {
                    ui.state.borrow_mut().held = Some((id, g.name.clone()));
                    ui.message(
                        Kind::Good,
                        &format!("已发送「{}」的锁定请求，请在游戏中确认输入。", g.name),
                    );
                }
                Ok(()) => ui.message(Kind::Note, "账号或目录无法确认，已停止自动交还。"),
                Err(e) => ui.message(Kind::Bad, &format!("锁定失败，{e}")),
            }
            ui.finish();
        });
    }

    fn release(self: &Rc<Self>) {
        if !self.begin(Job::Release) {
            return;
        }
        let ui = self.clone();
        glib::spawn_future_local(async move {
            match gio::spawn_blocking(scs::release)
                .await
                .unwrap_or_else(|_| Err(TASK_DIED.into()))
            {
                Ok(()) => {
                    let mut st = ui.state.borrow_mut();
                    st.held = None;
                    st.idle_status = Some("已发送交还请求");
                    drop(st);
                    ui.message(Kind::Good, "已向 Steam 发送交还请求，请确认实际输入。");
                }
                Err(e) => {
                    ui.state.borrow_mut().closing = false;
                    ui.message(Kind::Bad, &format!("交还失败，请重试。{e}"));
                }
            }
            ui.finish();
        });
    }

    fn close_request(self: &Rc<Self>) -> glib::Propagation {
        let waiting = {
            let mut st = self.state.borrow_mut();
            let waiting = st.job.is_some() || st.launch_busy || (st.scanning && st.held.is_some());
            if !waiting && st.held.is_none() {
                return glib::Propagation::Proceed;
            }
            st.closing = true;
            waiting
        };
        if waiting {
            self.message(
                Kind::Note,
                "正在等待操作完成，关闭前会交还本窗口锁定的方案。",
            );
            self.sync();
        } else {
            self.release();
        }
        glib::Propagation::Stop
    }

    fn ask_deploy(self: &Rc<Self>) {
        let (Some(lib), Some(g)) = (self.library(), self.selected()) else {
            return;
        };
        if protected(g.id) {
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
        let device = if st.device_details.is_empty() {
            "正在读取设备…"
        } else {
            &st.device_details
        };
        let mut info = format!("手柄设备（只读）\n{device}\n\n");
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
        self.dialog("状态与日志", &info, None);
    }

    fn confirm(&self, title: &str, body: &str, action: &str, callback: impl FnOnce() + 'static) {
        self.dialog(title, body, Some((action, Box::new(callback))));
    }

    fn dialog(&self, title: &str, text: &str, confirm: Option<Confirmation<'_>>) {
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
        dlg.present();
        cancel.grab_focus();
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
        self.state.borrow_mut().launch_busy = busy;
        self.sync();
        if !busy && self.state.borrow().closing {
            self.window.close();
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
            self.release();
        }
    }

    fn guard_reassert(self: &Rc<Self>, ownership: u64, id: u32) {
        if self.held() != Some(id) {
            return;
        }
        // Reassert is evidence that the launcher took the slot. A failed
        // reassert must never leave /0 armed against the launcher's lock.
        let can_send = self.guard_can_dispatch(ownership);
        self.guard_taken_over(ownership);
        if !can_send {
            return;
        }
        // A tick can finish during F5. scs::lock revalidates the account and
        // path before dispatch, including when given the pre-refresh snapshot.
        let game = self.library().and_then(|lib| {
            lib.games
                .iter()
                .find(|g| g.id == id && g.layout.is_some())
                .cloned()
        });
        if let Some(game) = game {
            self.send_lock(game);
        } else {
            self.message(Kind::Bad, "未找到当前方案，守护无法补发锁定请求。");
        }
    }
}

fn main() -> glib::ExitCode {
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
    });
    let main_ui: RefCell<Option<Rc<Ui>>> = RefCell::default();
    app.connect_activate(move |app| {
        if let Some(ui) = main_ui.borrow().as_ref() {
            ui.window.present();
            return;
        }
        main_ui.replace(Some(Ui::new(app)));
    });
    app.run()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_verified_same_account_preserves_the_lock() {
        let lib = Library {
            account: 42,
            root: "steam".into(),
            config: "steam/config/42".into(),
            games: vec![],
        };
        let mut state = State {
            library: Some(Arc::new(lib.clone())),
            held: Some((570, "game".into())),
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
            state.held = Some((570, "game".into()));
            assert!(!state.scanned_account(next.as_ref()));
            assert!(state.held.is_none());
            assert_ne!(state.ownership, previous);
        }
    }
}
