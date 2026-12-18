//! Shared GTK view. All dynamic text comes from plain labels, never markup.
use super::{GameRow, Ui};
use gtk::{glib, pango::EllipsizeMode, prelude::*, Align, Orientation, PolicyType};

pub(super) fn column(spacing: i32, class: &str) -> gtk::Box {
    let b = gtk::Box::new(Orientation::Vertical, spacing);
    b.add_css_class(class);
    b
}

fn line(spacing: i32) -> gtk::Box {
    gtk::Box::new(Orientation::Horizontal, spacing)
}

pub(super) fn label(text: &str, class: &str) -> gtk::Label {
    let l = gtk::Label::new(Some(text));
    l.set_xalign(0.0);
    l.add_css_class(class);
    l
}

pub(super) fn wrapped(text: &str, class: &str) -> gtk::Label {
    let l = label(text, class);
    l.set_wrap(true);
    l.set_wrap_mode(gtk::pango::WrapMode::WordChar);
    l.set_max_width_chars(48);
    l
}

fn clipped(text: &str, class: &str) -> gtk::Label {
    let l = label(text, class);
    l.set_ellipsize(EllipsizeMode::End);
    l.set_max_width_chars(1);
    l.set_hexpand(true);
    l.set_single_line_mode(true);
    l
}

pub(super) fn display(l: &gtk::Label, text: &str) {
    l.set_text(text);
    l.set_tooltip_text(Some(text));
}

pub(super) fn button(icon: &str, text: &str, style: &str) -> gtk::Button {
    let b = gtk::Button::new();
    b.add_css_class("action");
    b.add_css_class(style);
    b.set_valign(Align::Center);
    let content = line(8);
    content.set_halign(Align::Center);
    if !icon.is_empty() && gtk::IconTheme::for_display(&b.display()).has_icon(icon) {
        content.append(&gtk::Image::from_icon_name(icon));
    }
    content.append(&gtk::Label::new(Some(text)));
    b.set_child(Some(&content));
    b.update_property(&[gtk::accessible::Property::Label(text)]);
    b
}

// Some GTK installations lack a symbolic gamepad. Use the same scalable
// silhouette everywhere. GTK caches the drawing between invalidations.
fn controller_mark() -> gtk::DrawingArea {
    let mark = gtk::DrawingArea::new();
    mark.add_css_class("controller");
    mark.set_valign(Align::Center);
    mark.set_draw_func(|area, cr, width, height| {
        let ink = area.style_context().color();
        cr.set_source_rgb(ink.red().into(), ink.green().into(), ink.blue().into());
        cr.scale(width as f64 / 52.0, height as f64 / 52.0);
        cr.set_fill_rule(gtk::cairo::FillRule::EvenOdd);
        cr.move_to(18.0, 15.0);
        cr.line_to(34.0, 15.0);
        cr.curve_to(40.0, 15.0, 41.0, 19.0, 43.5, 31.5);
        cr.curve_to(44.5, 37.0, 40.0, 40.0, 36.0, 36.5);
        cr.line_to(31.5, 32.0);
        cr.line_to(20.5, 32.0);
        cr.line_to(16.0, 36.5);
        cr.curve_to(12.0, 40.0, 7.5, 37.0, 8.5, 31.5);
        cr.curve_to(11.0, 19.0, 12.0, 15.0, 18.0, 15.0);
        cr.close_path();
        cr.rectangle(14.0, 22.5, 9.0, 2.5);
        cr.rectangle(17.25, 19.25, 2.5, 3.25);
        cr.rectangle(17.25, 25.0, 2.5, 3.25);
        for (x, y) in [(31.0, 25.5), (35.5, 21.5)] {
            cr.new_sub_path();
            cr.arc(x, y, 1.95, 0.0, std::f64::consts::TAU);
        }
        let _ = cr.fill();
    });
    mark
}

fn badge(text: &str, style: &str) -> gtk::Label {
    let l = label(text, style);
    l.add_css_class("badge");
    l.set_valign(Align::Center);
    l
}

fn avatar() -> gtk::Label {
    let l = label("", "avatar");
    l.set_xalign(0.5);
    l.set_valign(Align::Center);
    l
}

fn bind_avatar(l: &gtk::Label, g: &scs::Game) {
    let initial = g
        .name
        .trim()
        .chars()
        .next()
        .unwrap_or('?')
        .to_uppercase()
        .to_string();
    l.set_text(&initial);
    let colors = ["mint", "periwinkle", "orchid", "peach"];
    l.set_css_classes(&["avatar", colors[g.id as usize % colors.len()]]);
}

fn game_factory() -> gtk::SignalListItemFactory {
    let factory = gtk::SignalListItemFactory::new();
    factory.connect_setup(|_, obj| {
        let item = obj.downcast_ref::<gtk::ListItem>().unwrap();
        let row = line(10);
        let text = column(3, "row-copy");
        text.append(&clipped("", "strong"));
        text.append(&clipped("", "caption"));
        row.append(&avatar());
        row.append(&text);
        row.append(&badge("", "scheme"));
        item.set_child(Some(&row));
    });
    factory.connect_bind(|_, obj| {
        let item = obj.downcast_ref::<gtk::ListItem>().unwrap();
        let Some(data) = item.item().and_downcast::<glib::BoxedAnyObject>() else {
            return;
        };
        let data = data.borrow::<GameRow>();
        let g = data.game();
        let row = item.child().unwrap();
        let letter = row.first_child().and_downcast::<gtk::Label>().unwrap();
        let text = letter.next_sibling().unwrap();
        let name = text.first_child().and_downcast::<gtk::Label>().unwrap();
        let sub = text.last_child().and_downcast::<gtk::Label>().unwrap();
        let status = row.last_child().and_downcast::<gtk::Label>().unwrap();
        bind_avatar(&letter, g);
        display(&name, &g.name);
        let title = g
            .layout
            .as_ref()
            .map(|l| l.title.as_str())
            .filter(|s| !s.is_empty())
            .unwrap_or(if g.installed {
                "已安装"
            } else {
                "未安装"
            });
        sub.set_text(&format!("{}   ·   {title}", g.id));
        let (tag, style) = if super::protected(g.id) {
            ("受保护", "protected")
        } else if g.layout.as_ref().is_some_and(|l| l.siapi) {
            ("SIAPI", "siapi")
        } else if g.layout.is_some() {
            ("有方案", "scheme")
        } else {
            ("", "neutral")
        };
        status.set_css_classes(&["badge", style]);
        status.set_text(tag);
        status.set_visible(!tag.is_empty());
    });
    factory
}

pub(super) struct Browser {
    pub panel: gtk::Box,
    pub plans: gtk::ToggleButton,
    pub all: gtk::ToggleButton,
    pub search: gtk::SearchEntry,
    pub count: gtk::Label,
    pub stack: gtk::Stack,
    pub empty: gtk::Label,
}

impl Browser {
    fn new(selection: &gtk::SingleSelection) -> Self {
        let panel = column(10, "browser");
        let modes = line(3);
        modes.add_css_class("segments");
        modes.set_homogeneous(true);
        let plans = gtk::ToggleButton::with_label("已有方案");
        let all = gtk::ToggleButton::with_label("游戏库");
        all.set_group(Some(&plans));
        plans.set_active(true);
        modes.append(&plans);
        modes.append(&all);
        let count = label("", "caption");
        count.set_xalign(1.0);
        count.set_hexpand(true);
        let head = line(8);
        head.append(&modes);
        head.append(&count);
        panel.append(&head);
        let search = gtk::SearchEntry::builder()
            .placeholder_text("搜索游戏、方案或 AppID")
            .width_chars(8)
            .hexpand(true)
            .build();
        search.add_css_class("game-search");
        search.set_tooltip_text(Some("搜索游戏名称、方案或 AppID  (Ctrl+F)"));
        panel.append(&search);

        let list = gtk::ListView::new(Some(selection.clone()), Some(game_factory()));
        list.add_css_class("games");
        let scroll = gtk::ScrolledWindow::builder()
            .child(&list)
            .hscrollbar_policy(PolicyType::Never)
            .vexpand(true)
            .build();
        let empty = wrapped("正在读取 Steam 游戏库…", "caption");
        empty.set_justify(gtk::Justification::Center);
        empty.set_xalign(0.5);
        empty.set_valign(Align::Center);
        let stack = gtk::Stack::new();
        stack.set_transition_type(gtk::StackTransitionType::None);
        stack.set_vexpand(true);
        stack.set_size_request(-1, 163);
        stack.add_named(&empty, Some("empty"));
        stack.add_named(&scroll, Some("list"));
        panel.append(&stack);
        Self {
            panel,
            plans,
            all,
            search,
            count,
            stack,
            empty,
        }
    }
}

pub(super) struct Detail {
    pub panel: gtk::Box,
    letter: gtk::Label,
    title: gtk::Label,
    info: gtk::Label,
    protected: gtk::Label,
    layout: gtk::Label,
    path: gtk::Label,
    pub lock: gtk::Button,
    pub deploy: gtk::Button,
    hint: gtk::Label,
}

impl Detail {
    fn new() -> Self {
        let panel = column(12, "detail");
        let title = clipped("", "headline");
        let info = clipped("", "caption");
        let identity = column(4, "identity");
        identity.append(&title);
        identity.append(&info);
        let head = line(12);
        let letter = avatar();
        let protected = badge("受保护", "protected");
        head.append(&letter);
        head.append(&identity);
        head.append(&protected);
        panel.append(&head);

        let layout = clipped("", "strong");
        let path = clipped("", "caption");
        path.set_ellipsize(EllipsizeMode::Middle);
        path.set_selectable(true);
        let card = column(5, "layout-card");
        card.append(&label("Steam 输入方案", "eyebrow"));
        card.append(&layout);
        card.append(&path);
        panel.append(&card);

        let lock = button("changes-prevent-symbolic", "锁定此方案", "primary");
        let deploy = button("document-save-as-symbolic", "转换并部署「自用SC」", "tonal");
        let hint = wrapped("", "caption");
        hint.set_valign(Align::End);
        hint.set_vexpand(true);
        panel.append(&lock);
        panel.append(&hint);
        panel.append(&deploy);
        Self {
            panel,
            letter,
            title,
            info,
            protected,
            layout,
            path,
            lock,
            deploy,
            hint,
        }
    }

    pub fn show(&self, game: Option<&scs::Game>) {
        let read_only = game.is_some_and(|g| super::protected(g.id));
        self.protected.set_visible(read_only);
        self.letter.set_visible(game.is_some());
        if let Some(g) = game {
            bind_avatar(&self.letter, g);
            display(&self.title, &g.name);
            let installed = if g.installed {
                "已安装"
            } else {
                "未安装"
            };
            let api = if g.layout.as_ref().is_some_and(|l| l.siapi) {
                "   ·   SIAPI"
            } else {
                ""
            };
            display(
                &self.info,
                &format!("AppID {}   ·   {installed}{api}", g.id),
            );
        } else {
            display(&self.title, "请选择游戏");
            display(&self.info, "选中后可查看方案和文件位置");
        }

        if let Some(l) = game.and_then(|g| g.layout.as_ref()) {
            display(
                &self.layout,
                if l.title.is_empty() {
                    "未命名方案"
                } else {
                    &l.title
                },
            );
            display(&self.path, &l.path.display().to_string());
        } else {
            display(
                &self.layout,
                if game.is_some() {
                    "尚无本地方案"
                } else {
                    "—"
                },
            );
            display(&self.path, "仅可锁定已有的本地方案");
        }
        self.hint.set_text(if read_only {
            "原始方案受保护，可锁定，禁止写入。"
        } else {
            "部署会写入纯 XInput 方案，并备份已有文件。"
        });
        self.hint
            .set_css_classes(&[if read_only { "warning" } else { "caption" }]);
    }
}

pub(super) struct Launcher {
    pub panel: gtk::Box,
    pub path: gtk::Label,
    pub choose: gtk::Button,
    pub static_only: gtk::CheckButton,
    pub start: gtk::Button,
}

impl Launcher {
    fn new() -> Self {
        let panel = line(10);
        panel.add_css_class("launcher");
        let title = line(12);
        title.append(&label("基米包", "strong"));
        let path = clipped("未选择启动器", "caption");
        path.set_ellipsize(EllipsizeMode::Middle);
        title.append(&path);
        let controls = line(10);
        let static_only = gtk::CheckButton::with_label("仅静态映射");
        static_only.set_tooltip_text(Some("跳过单键开始按压，不使用定制 SDL 库"));
        let choose = button("", "选择启动器", "quiet");
        let start = button("media-playback-start-symbolic", "启动", "tonal");
        start.set_sensitive(false);
        controls.append(&static_only);
        controls.append(&choose);
        controls.append(&start);
        panel.append(&title);
        panel.append(&controls);
        Self {
            panel,
            path,
            choose,
            static_only,
            start,
        }
    }
}

pub(super) fn build(app: &gtk::Application, selection: &gtk::SingleSelection) -> Ui {
    let window = gtk::ApplicationWindow::builder()
        .application(app)
        .title("Steam 手柄方案切换器")
        .default_width(1000)
        .default_height(680)
        .icon_name("input-gaming")
        .build();
    let header = gtk::HeaderBar::new();
    let title = label("Steam 手柄方案切换器", "strong");
    header.set_title_widget(Some(&title));
    let account = label("正在读取账号", "caption");
    account.set_ellipsize(EllipsizeMode::End);
    account.set_max_width_chars(22);
    header.pack_start(&account);
    let refresh = button("view-refresh-symbolic", "刷新", "quiet");
    refresh.set_tooltip_text(Some("刷新游戏库、设备和日志  (F5)"));
    header.pack_end(&refresh);
    window.set_titlebar(Some(&header));

    let body = column(12, "body");
    let hero = line(14);
    hero.add_css_class("hero");
    let glyph = controller_mark();
    let summary = column(4, "summary");
    let status = clipped("本次未锁定方案", "headline");
    let device = clipped("正在读取设备…", "subtle");
    summary.append(&status);
    summary.append(&device);
    let release = button("changes-allow-symbolic", "交还给 Steam", "release");
    release.set_tooltip_text(Some("发送交还控制权请求，扫描失败时也可使用"));
    hero.append(&glyph);
    hero.append(&summary);
    hero.append(&release);
    body.append(&hero);

    let browser = Browser::new(selection);
    let detail = Detail::new();
    let split = line(12);
    split.set_homogeneous(true);
    split.set_vexpand(true);
    split.append(&browser.panel);
    split.append(&detail.panel);
    let launcher = Launcher::new();

    // Reflow only when crossing a breakpoint. No tick callbacks or resize timers.
    let launcher_panel = launcher.panel.clone();
    let content = column(12, "workspace");
    content.append(&split);
    content.append(&launcher.panel);
    let scroll = gtk::ScrolledWindow::builder()
        .child(&content)
        .hscrollbar_policy(PolicyType::Automatic)
        .vexpand(true)
        .build();
    body.append(&scroll);
    window.connect_realize(move |w| {
        if let Some(surface) = w.surface() {
            let (split, launcher, hero, glyph, title) = (
                split.clone(),
                launcher_panel.clone(),
                hero.clone(),
                glyph.clone(),
                title.clone(),
            );
            surface.connect_layout(move |_, width, _| {
                let compact = width < 790;
                let orientation = if compact {
                    Orientation::Vertical
                } else {
                    Orientation::Horizontal
                };
                if split.orientation() != orientation {
                    split.set_orientation(orientation);
                    split.set_homogeneous(!compact);
                    launcher.set_orientation(orientation);
                }
                let hero_orientation = if width < 480 {
                    Orientation::Vertical
                } else {
                    Orientation::Horizontal
                };
                if hero.orientation() != hero_orientation {
                    hero.set_orientation(hero_orientation);
                }
                glyph.set_visible(width >= 520);
                title.set_visible(width >= 650);
            });
        }
    });

    let footer = line(8);
    let notice = clipped(super::IDLE_NOTICE, "caption");
    let logs = button("view-list-symbolic", "状态与日志", "quiet");
    footer.append(&notice);
    footer.append(&logs);
    body.append(&footer);
    window.set_child(Some(&body));
    Ui {
        window,
        status,
        device,
        account,
        refresh,
        release,
        notice,
        logs,
        launcher,
        browser,
        detail,
        selection: selection.clone(),
        state: Default::default(),
    }
}
