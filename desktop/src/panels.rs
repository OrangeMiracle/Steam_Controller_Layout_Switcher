//! In-window pages share the same focus chain and work without positioning
//! popups on Wayland. No polling or frame callbacks when idle.
use super::{
    widgets::{badge, button, clipped, column, display, label, line, wrapped},
    GameRow, Held, Kind, LastLock, Preferences, State, Ui, TASK_DIED,
};
use gtk::{gio, glib, prelude::*, Align, PolicyType, StackTransitionType};
use scs::Scheme;
use std::{
    cell::{Cell, RefCell},
    rc::Rc,
    sync::Arc,
};

fn switch_row(body: &gtk::Box, name: &str, description: &str) -> (gtk::Switch, gtk::Label) {
    let row = line(16);
    row.add_css_class("preference");
    let copy = column(4, "copy");
    copy.set_hexpand(true);
    copy.append(&label(name, "strong"));
    let hint = wrapped(description, "caption");
    copy.append(&hint);
    let toggle = gtk::Switch::new();
    toggle.set_valign(Align::Center);
    toggle.update_property(&[gtk::accessible::Property::Label(name)]);
    row.append(&copy);
    row.append(&toggle);
    body.append(&row);
    (toggle, hint)
}

pub(super) struct Settings {
    pub panel: gtk::ScrolledWindow,
    pub directory: super::directory::Controls,
    pub open: gtk::Button,
    pub back: gtk::Button,
    pub quit: gtk::Button,
    pub choose: gtk::Button,
    animations: gtk::Switch,
    compat: gtk::Switch,
    ingame: gtk::Switch,
    release: gtk::Switch,
    tray: gtk::Switch,
    tray_hint: gtk::Label,
    info: gtk::Label,
    system_animations: bool,
}

impl Settings {
    pub fn new() -> Self {
        let open = button(
            if cfg!(windows) {
                "preferences-system-symbolic"
            } else {
                "emblem-system-symbolic"
            },
            "设置",
            "quiet",
        );
        open.set_tooltip_text(Some("设置  (Ctrl+,)"));
        let body = column(8, "preferences");
        let bar = line(12);
        let back = button("go-previous-symbolic", "返回", "tonal");
        let heading = label("设置", "headline");
        heading.set_hexpand(true);
        let choose = button("", "选择并锁定方案  ›", "picker");
        bar.append(&back);
        bar.append(&heading);
        bar.append(&choose);
        body.append(&bar);
        let directory = super::directory::Controls::new(&body);
        let (release, _) = switch_row(
            &body,
            "退出时交还给 Steam",
            "仅交还本窗口持有的锁定。关闭此项后，退出前请手动交还。",
        );
        let (tray, tray_hint) = switch_row(&body, "关闭窗口时最小化到托盘", "");
        let (compat, _) = switch_row(
            &body,
            "基米包兼容守护",
            if cfg!(windows) {
                "从这里启动基米包时监测控制权变化。关闭会停止本次守护，重新开启后下次启动生效。"
            } else {
                "仅 Windows 支持基米包启动和兼容守护。"
            },
        );
        let (ingame, _) = switch_row(
            &body,
            "尝试在 Steam 显示「游戏中」",
            if cfg!(windows) {
                "锁定请求发出后，尝试为原游戏显示「游戏中」。已有锁定时开启会立即尝试。无需启动游戏，关掉游戏后仍保持联动，直到交还、切换锁定、关闭此项或退出切换器。非 Steam 快捷方式不支持。失败不影响锁定，详情见「状态与日志」。"
            } else {
                "仅 Windows 支持锁定方案时联动 Steam 状态。"
            },
        );
        let (animations, _) = switch_row(
            &body,
            "界面动效",
            "启用页面滑动、方案侧栏和按钮过渡。遵循系统的减少动画设置。",
        );
        let bottom = line(16);
        let info = wrapped("设置自动保存", "caption");
        info.set_hexpand(true);
        let quit = button(
            if cfg!(windows) {
                "application-exit-symbolic"
            } else {
                ""
            },
            "彻底退出程序",
            "danger",
        );
        quit.set_tooltip_text(Some("彻底退出  (Ctrl+Q)"));
        bottom.append(&info);
        bottom.append(&quit);
        body.append(&bottom);
        let panel = gtk::ScrolledWindow::builder()
            .hscrollbar_policy(PolicyType::Automatic)
            .vexpand(true)
            .child(&body)
            .build();
        Self {
            panel,
            directory,
            open,
            back,
            quit,
            choose,
            animations,
            compat,
            ingame,
            release,
            tray,
            tray_hint,
            info,
            system_animations: gtk::Settings::default()
                .is_some_and(|s| s.is_gtk_enable_animations()),
        }
    }

    fn apply(&self, prefs: Preferences) {
        if let Some(s) = gtk::Settings::default() {
            s.set_gtk_enable_animations(self.system_animations && prefs.animations);
        }
        self.animations.set_active(prefs.animations);
        self.compat
            .set_active(cfg!(windows) && prefs.launcher_compat);
        self.ingame
            .set_active(cfg!(windows) && prefs.auto_set_ingame_status);
        self.release.set_active(prefs.release_on_exit);
        self.tray.set_active(prefs.close_to_tray);
    }

    fn error(&self, reason: &str) {
        self.info.set_css_classes(&["error"]);
        self.info.set_text(reason);
    }
}

pub(super) struct Drawer {
    pub stack: gtk::Stack,
    pub back: gtk::Button,
    pub lock: gtk::Button,
    pub copy: gtk::Button,
    pub actions: gtk::Box,
    pub lookup: gtk::Button,
    title: gtk::Label,
    count: gtk::Label,
    list: gtk::ListBox,
    hint: gtk::Label,
    entries: RefCell<Vec<Scheme>>,
    restore: RefCell<Option<String>>,
    pub last: RefCell<Option<LastLock>>,
    pending: Cell<bool>,
    revision: Cell<u64>,
}

impl Drawer {
    pub fn new(detail: &gtk::Box) -> Self {
        let stack = gtk::Stack::new();
        stack.set_transition_type(StackTransitionType::SlideLeftRight);
        stack.set_transition_duration(260);
        stack.add_named(detail, Some("detail"));
        let panel = column(10, "drawer");
        let head = line(10);
        let back = button("go-previous-symbolic", "返回", "tonal");
        let title = clipped("", "headline");
        let count = badge("", "multi");
        head.append(&back);
        head.append(&title);
        head.append(&count);
        panel.append(&head);
        let list = gtk::ListBox::new();
        list.add_css_class("schemes");
        list.set_selection_mode(gtk::SelectionMode::Single);
        let scroll = gtk::ScrolledWindow::builder()
            .child(&list)
            .vexpand(true)
            .min_content_height(120)
            .hscrollbar_policy(PolicyType::Never)
            .build();
        panel.append(&scroll);
        let hint = wrapped("", "caption");
        panel.append(&hint);
        let copy = button("edit-copy-symbolic", "复制到…", "tonal");
        copy.set_tooltip_text(Some("将选中方案复制给其他游戏或非 Steam 软件"));
        let lock = button("changes-prevent-symbolic", "锁定选中方案", "primary");
        let (actions, lookup) = super::widgets::layout_actions(&lock);
        actions.add_css_class("scheme-actions");
        actions.insert_child_after(&copy, Some(&lookup));
        panel.append(&actions);
        stack.add_named(&panel, Some("drawer"));
        Self {
            stack,
            back,
            lock,
            copy,
            actions,
            lookup,
            title,
            count,
            list,
            hint,
            entries: Default::default(),
            restore: Default::default(),
            last: Default::default(),
            revision: Cell::new(0),
            pending: Cell::new(false),
        }
    }

    pub fn is_open(&self) -> bool {
        self.stack.visible_child_name().as_deref() == Some("drawer")
    }

    pub(super) fn selected(&self) -> Option<Scheme> {
        self.entries
            .borrow()
            .get(self.list.selected_row()?.index() as usize)
            .cloned()
    }

    pub fn selected_id(&self) -> Option<String> {
        self.selected().filter(|_| self.is_open()).map(|s| s.id)
    }

    pub fn restore_id(&self, id: Option<String>) {
        self.restore.replace(id);
    }

    fn clear(&self) {
        self.revision.set(self.revision.get() + 1);
        self.entries.borrow_mut().clear();
        while let Some(row) = self.list.first_child() {
            self.list.remove(&row);
        }
        self.lock.set_sensitive(false);
        self.copy.set_sensitive(false);
        self.count.set_visible(false);
    }

    fn fill(&self, entries: Vec<Scheme>, held: Option<&Held>, restore: Option<String>) {
        self.count.set_text(&format!("{} 套", entries.len()));
        self.count.set_visible(true);
        let mut selected = None;
        for (i, scheme) in entries.iter().enumerate() {
            let row = column(4, "scheme-item");
            let head = line(8);
            let name = clipped("", "strong");
            display(&name, &scheme.layout.title);
            head.append(&name);
            if scheme.current {
                head.append(&badge("Steam 当前布局", "scheme"));
                selected = Some(i);
            } else {
                head.append(&badge(&scheme.source, "multi"));
            }
            if held.is_some_and(|h| {
                h.scheme
                    .as_ref()
                    .map_or(scheme.current, |id| *id == scheme.id)
            }) {
                selected = Some(i);
            }
            row.append(&head);
            let desc = line(8);
            let kind = if scheme.layout.siapi {
                "SIAPI"
            } else {
                "通用"
            };
            let source = if scheme.current {
                "直接锁定"
            } else if scheme.can_auto_xinput {
                "关联方案 · XInput 代理"
            } else {
                "关联方案 · 无法安全转换"
            };
            desc.append(&label(&format!("{kind}   ·   {source}   ·"), "caption"));
            let path = clipped("", "caption");
            path.set_ellipsize(gtk::pango::EllipsizeMode::Middle);
            display(&path, &scheme.layout.path.display().to_string());
            desc.append(&path);
            row.append(&desc);
            self.list.append(&row);
        }
        let selected = restore
            .and_then(|id| entries.iter().position(|s| s.id == id))
            .or(selected);
        self.entries.replace(entries);
        if let Some(index) = selected {
            if let Some(row) = self.list.row_at_index(index as i32) {
                self.list.select_row(Some(&row));
                if self.last.borrow().is_some() {
                    row.grab_focus();
                }
            }
        } else {
            self.hint.set_text(if self.entries.borrow().is_empty() {
                "此游戏没有可用的 Steam 当前布局或关联方案。"
            } else {
                "未找到当前布局，请选择关联方案。"
            });
        }
    }
}

impl Ui {
    pub(super) fn preferences(&self) -> Preferences {
        self.state.borrow().prefs
    }

    pub(super) fn load_preferences(&self) {
        match Preferences::load() {
            Ok(prefs) => self.state.borrow_mut().prefs = prefs,
            Err(e) => self.settings.error(&format!("{e}，已使用默认值。")),
        }
        self.settings.apply(self.preferences());
        self.update_tray_hint(false);
    }

    pub(super) fn update_tray_hint(&self, available: bool) {
        let hint = &self.settings.tray_hint;
        if available {
            hint.set_text("托盘已就绪。开启后，按 × 隐藏窗口，按 Ctrl+Q 彻底退出。");
            return;
        }
        #[cfg(target_os = "linux")]
        {
            // The platform reports a short user-facing summary first. Keep
            // raw D-Bus details in the log, out of the switch's layout.
            let report = super::port::tray_diagnostic();
            let summary = report
                .lines()
                .next()
                .filter(|s| !s.trim().is_empty())
                .unwrap_or("正在检查桌面托盘服务。");
            hint.set_text(&format!("{summary}按 × 将退出。详情见「状态与日志」。"));
        }
        #[cfg(windows)]
        hint.set_text("未检测到可用托盘，按 × 将退出程序。");
    }

    fn save_preferences(&self) {
        let s = &self.settings;
        let previous = self.preferences();
        let next = Preferences {
            animations: s.animations.is_active(),
            close_to_tray: s.tray.is_active(),
            launcher_compat: if cfg!(windows) {
                s.compat.is_active()
            } else {
                previous.launcher_compat
            },
            auto_set_ingame_status: if cfg!(windows) {
                s.ingame.is_active()
            } else {
                previous.auto_set_ingame_status
            },
            release_on_exit: s.release.is_active(),
        };
        if previous == next {
            return;
        }
        if let Err(e) = next.save() {
            s.apply(previous);
            s.error(&format!("设置未更改。{e}"));
            return;
        }
        {
            let mut state = self.state.borrow_mut();
            state.prefs = next;
            if previous.launcher_compat && !next.launcher_compat {
                state.ownership += 1;
            }
            #[cfg(windows)]
            if previous.auto_set_ingame_status != next.auto_set_ingame_status {
                state.sync_ingame();
            }
        }
        s.apply(next);
        self.sync();
        s.info.set_css_classes(&["success"]);
        s.info.set_text("设置已保存");
    }

    pub(super) fn connect_panels(self: &Rc<Self>) {
        let s = &self.settings;
        for toggle in [&s.animations, &s.release, &s.compat, &s.ingame, &s.tray] {
            let weak = Rc::downgrade(self);
            toggle.connect_active_notify(move |_| {
                if let Some(ui) = weak.upgrade() {
                    ui.save_preferences();
                }
            });
        }
        let weak = Rc::downgrade(self);
        self.browser.list.connect_activate(move |_, index| {
            if let Some(ui) = weak.upgrade() {
                ui.selection.set_selected(index);
                ui.open_schemes();
            }
        });
        let weak = Rc::downgrade(self);
        self.drawer.list.connect_row_selected(move |_, row| {
            if let Some(ui) = weak.upgrade() {
                if row.is_some()
                    && ui
                        .drawer
                        .last
                        .borrow()
                        .as_ref()
                        .is_some_and(|r| ui.drawer.selected_id().as_ref() != Some(&r.scheme))
                {
                    ui.drawer.last.take();
                }
                ui.sync();
            }
        });
    }

    pub(super) fn sync_panels(&self, st: &State, selectable: bool) {
        let s = &self.settings;
        let launcher_ready = cfg!(windows) && !st.closing && !st.launch_busy && st.job.is_none();
        s.compat.set_sensitive(launcher_ready);
        s.ingame
            .set_sensitive(cfg!(windows) && !st.closing && st.job.is_none());
        s.tray
            .set_sensitive(!st.closing && (st.tray_available || st.prefs.close_to_tray));
        s.release.set_sensitive(!st.closing);
        s.choose.set_sensitive(selectable);
        self.detail.schemes.set_sensitive(selectable);
        self.drawer.lock.set_sensitive(false);
        self.drawer.copy.set_sensitive(false);
        if let Some(scheme) = self.drawer.selected() {
            let identified = self.selected().is_some_and(|g| g.config_key.is_some());
            self.drawer.copy.set_sensitive(selectable && identified);
            let message = if !identified {
                "配置名称不安全或归属不明确，已停用复制。请在 Steam 中检查快捷方式名称后刷新。"
            } else if scheme.current {
                if scheme.layout.siapi {
                    "直接锁定当前布局。跨游戏时，SIAPI 专属动作可能失效。"
                } else {
                    "直接锁定 Steam 当前布局，不写入文件。"
                }
            } else if scheme.can_auto_xinput {
                "锁定前会确认写入独立的 XInput 代理槽。保留原游戏布局。"
            } else {
                "该关联方案无法安全转换为纯 XInput，不能锁定。可改选 Steam 当前布局。"
            };
            self.drawer.hint.set_text(message);
            self.drawer.lock.set_sensitive(
                selectable && (scheme.current || (identified && scheme.can_auto_xinput)),
            );
        }
    }

    pub(super) fn home(self: &Rc<Self>) {
        self.pages.set_visible_child_name("home");
    }

    pub(super) fn show_settings(self: &Rc<Self>) {
        self.present();
        self.pages.set_visible_child_name("settings");
        self.settings.back.grab_focus();
    }

    pub(super) fn back(self: &Rc<Self>) {
        if self.pages.visible_child_name().as_deref() == Some("settings") {
            self.home();
        } else if self.drawer.is_open() {
            self.close_drawer();
        }
    }

    pub(super) fn close_drawer(self: &Rc<Self>) {
        self.drawer.last.take();
        self.drawer.stack.set_visible_child_name("detail");
        self.detail.schemes.grab_focus();
    }

    pub(super) fn selected_count(&self) -> usize {
        self.selection
            .selected_item()
            .and_downcast::<glib::BoxedAnyObject>()
            .map_or(0, |obj| obj.borrow::<GameRow>().schemes)
    }

    pub(super) fn open_schemes(self: &Rc<Self>) {
        self.present();
        self.home();
        if self.selected().is_none() {
            self.message(Kind::Note, "请先在列表中选择游戏。");
            return;
        }
        self.drawer.stack.set_visible_child_name("drawer");
        self.drawer.back.grab_focus();
        self.read_schemes();
    }

    // At most one read in flight. While the user arrows through games,
    // coalesce any number of changes to the latest request.
    pub(super) fn read_schemes(self: &Rc<Self>) {
        let drawer = &self.drawer;
        drawer.clear();
        let (Some(game), Some(lib)) = (self.selected(), self.library()) else {
            drawer.last.take();
            drawer.title.set_text("未选择游戏");
            drawer.hint.set_text("请选择游戏以查看方案。");
            return;
        };
        display(&drawer.title, &game.name);
        if drawer
            .last
            .borrow()
            .as_ref()
            .is_some_and(|r| r.game != game.id)
        {
            drawer.last.take();
        }
        drawer.hint.set_text("正在读取当前布局与关联方案…");
        if self.state.borrow().scanning || drawer.pending.replace(true) {
            return;
        }
        let restore = drawer.restore.take();
        let mut last = drawer.last.borrow().clone();
        let rev = drawer.revision.get();
        let ui = self.clone();
        glib::spawn_future_local(async move {
            let result = gio::spawn_blocking(move || {
                let entries = scs::schemes(&lib, game.id)?;
                if let Some(record) = &mut last {
                    scs::verify_account(&lib)?;
                    record.scheme = record.match_scheme(&entries)?.id.clone();
                }
                Ok::<_, String>((entries, last))
            })
            .await
            .unwrap_or_else(|_| Err(TASK_DIED.into()));
            let drawer = &ui.drawer;
            drawer.pending.set(false);
            if !drawer.is_open() || ui.state.borrow().exiting {
                return;
            }
            if rev != drawer.revision.get() {
                ui.read_schemes();
                return;
            }
            match result {
                Ok((entries, last)) => {
                    let held = ui.state.borrow().held.clone().filter(|h| h.game == game.id);
                    let restore = last.as_ref().map(|r| r.scheme.clone()).or(restore);
                    if let Some(record) = &last {
                        ui.message(
                            Kind::Note,
                            &format!("已选中「{}」，本次选择未改变锁定状态。", record.title),
                        );
                    }
                    drawer.last.replace(last);
                    drawer.fill(entries, held.as_ref(), restore);
                }
                Err(e) => {
                    if drawer.last.borrow().is_some() {
                        drawer
                            .hint
                            .set_text(&format!("{e}。请返回后手动选择其他方案。"));
                    } else {
                        drawer.hint.set_text(&e);
                    }
                    ui.message(Kind::Bad, &format!("方案读取失败，{e}"));
                }
            }
            ui.sync();
        });
    }

    pub(super) fn lock_scheme(self: &Rc<Self>) {
        let (Some(game), Some(lib), Some(scheme)) =
            (self.selected(), self.library(), self.drawer.selected())
        else {
            return;
        };
        if scheme.current {
            self.send_lock(game);
            return;
        }
        if !scheme.can_auto_xinput {
            return;
        }
        let body = format!("{}  ·  AppID {}\n{}  ·  {}\n{}\n\n将在账号 {} 下写入或复用独立的纯 XInput 代理布局，更新设备索引并请求锁定。原游戏布局保持不变。",game.name,game.id,scheme.source,scheme.layout.title,scheme.layout.path.display(),lib.account);
        let request = Held {
            game: game.id,
            dispatch: game.id,
            title: format!("{}  ·  {}", game.name, scheme.layout.title),
            scheme: Some(scheme.id),
        };
        let ui = self.clone();
        let epoch = self.state.borrow().epoch;
        self.confirm(
            "确认使用 XInput 代理",
            &body,
            "写入并锁定",
            move || {
                if epoch != ui.state.borrow().epoch
                    || ui.state.borrow().scanning
                    || !ui
                        .library()
                        .is_some_and(|current| Arc::ptr_eq(&current, &lib))
                {
                    ui.message(Kind::Note, "游戏库或控制权已变化，请重新选择方案。");
                    return;
                }
                ui.dispatch_lock(request, true);
            },
        );
    }
}
