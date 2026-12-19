//! GTK and StatusNotifierItem share the application's session bus and main loop.
use super::Ui;
use gtk::{
    gio,
    glib::{self, Variant},
    prelude::*,
};
use std::{
    cell::{Cell, RefCell},
    collections::HashMap,
    rc::{Rc, Weak},
    time::Duration,
};

const WATCHER: &str = "org.kde.StatusNotifierWatcher";
const WATCH_PATH: &str = "/StatusNotifierWatcher";
const ITEM: &str = "/StatusNotifierItem";
const MENU: &str = "/Menu";
const PROPERTIES: &str = "org.freedesktop.DBus.Properties";

thread_local! {
    static CLEANUP: RefCell<Option<Box<dyn FnOnce()>>> = const { RefCell::new(None) };
    static DIAGNOSTIC: RefCell<String> = RefCell::new("正在检测系统托盘…".into());
}

pub(super) fn tray_diagnostic() -> String {
    DIAGNOSTIC.with_borrow(Clone::clone)
}

fn report(ui: &Rc<Ui>, available: bool, message: String) {
    DIAGNOSTIC.set(message);
    ui.set_tray_available(available);
}

pub(super) fn instance() -> Option<impl Sized> {
    // GtkApplication forwards activation to the primary window over the session bus.
    Some(())
}

pub(super) fn install(ui: &Rc<Ui>) {
    ui.launcher.panel.set_sensitive(false);
    super::display(&ui.launcher.path, "Linux 暂不支持基米包");
    report(ui, false, "正在检测系统托盘…".into());
    if let Some(bus) = ui
        .window
        .application()
        .and_then(|app| app.dbus_connection())
    {
        if let Err(err) = export(&bus, ui) {
            report(
                ui,
                false,
                format!("无法创建托盘图标，请重新启动切换器。\nD-Bus 导出失败：{err}"),
            );
        }
    } else {
        report(
            ui,
            false,
            "无法连接桌面会话，请从应用菜单启动切换器。\nGtkApplication 没有会话 D-Bus 连接。"
                .into(),
        );
    }
}

pub(super) fn shutdown() {
    if let Some(cleanup) = CLEANUP.take() {
        cleanup();
    }
}

// Read the bundled 32-bit DIB directly so this works without an ICO loader.
// The ICO stores bottom-up BGRA, SNI uses top-down network-order ARGB.
fn icon_pixmap() -> Option<Variant> {
    let ico = include_bytes!("../../assets/app_icon.ico");
    let count = u16::from_le_bytes(ico.get(4..6)?.try_into().ok()?);
    let entry = ico[6..]
        .chunks_exact(16)
        .take(count.into())
        .find(|e| e[..2] == [32, 32])?;
    let offset = u32::from_le_bytes(entry[12..16].try_into().ok()?) as usize;
    let dib = ico.get(offset..)?;
    // BITMAPINFOHEADER, 32 x (32 + mask), one plane, 32 bpp, uncompressed.
    if dib.get(..20)?
        != [
            40, 0, 0, 0, 32, 0, 0, 0, 64, 0, 0, 0, 1, 0, 32, 0, 0, 0, 0, 0,
        ]
    {
        return None;
    }
    let mut argb = Vec::with_capacity(32 * 32 * 4);
    for row in dib.get(40..40 + 32 * 32 * 4)?.chunks_exact(32 * 4).rev() {
        for pixel in row.chunks_exact(4) {
            argb.extend_from_slice(&[pixel[3], pixel[2], pixel[1], pixel[0]]);
        }
    }
    Some(vec![(32, 32, argb)].to_variant())
}

fn export(bus: &gio::DBusConnection, ui: &Rc<Ui>) -> Result<(), glib::Error> {
    let node = gio::DBusNodeInfo::for_xml(include_str!("linux_tray.xml"))?;
    let item = node.lookup_interface("org.kde.StatusNotifierItem").unwrap();
    let menu = node.lookup_interface("com.canonical.dbusmenu").unwrap();
    let weak = Rc::downgrade(ui);
    let pixmap = icon_pixmap();
    let item_id = bus
        .register_object(ITEM, &item)
        .property(move |_, _, _, _, key| match key {
            "Category" => "ApplicationStatus".to_variant(),
            "Id" => "scs-desktop".to_variant(),
            "Title" => "Steam 手柄方案切换器".to_variant(),
            "Status" => "Active".to_variant(),
            "WindowId" => 0i32.to_variant(),
            "IconName" => if pixmap.is_some() { "" } else { "input-gaming" }.to_variant(),
            "IconPixmap" => pixmap
                .clone()
                .unwrap_or_else(|| Vec::<(i32, i32, Vec<u8>)>::new().to_variant()),
            "ToolTip" => (
                "",
                Vec::<(i32, i32, Vec<u8>)>::new(),
                "Steam 手柄方案切换器",
                "",
            )
                .to_variant(),
            "ItemIsMenu" => false.to_variant(),
            "Menu" => glib::variant::ObjectPath::try_from(MENU)
                .unwrap()
                .to_variant(),
            _ => unreachable!(),
        })
        .method_call(move |_, _, _, _, method, _, reply| {
            reply.return_value(None);
            if method != "Scroll" {
                if let Some(ui) = weak.upgrade() {
                    ui.present();
                }
            }
        })
        .build()?;
    let weak = Rc::downgrade(ui);
    let menu_id = bus
        .register_object(MENU, &menu)
        .property(|_, _, _, _, key| match key {
            "Version" => 4u32.to_variant(),
            "TextDirection" => "ltr".to_variant(),
            "Status" => "normal".to_variant(),
            "IconThemePath" => Vec::<String>::new().to_variant(),
            _ => unreachable!(),
        })
        .method_call(
            move |_, _, _, _, method, args, reply| match menu_call(&weak, method, &args) {
                Some(result) => reply.return_value(Some(&result)),
                None => reply.return_dbus_error(
                    "com.canonical.dbusmenu.Error.UnknownProperty",
                    "Unknown property",
                ),
            },
        )
        .build();
    let menu_id = match menu_id {
        Ok(id) => id,
        Err(err) => {
            let _ = bus.unregister_object(item_id);
            return Err(err);
        }
    };

    let watch = Rc::new(Watch {
        ui: Rc::downgrade(ui),
        service: format!("org.kde.StatusNotifierItem-{}-1", std::process::id()),
        unique: bus
            .unique_name()
            .expect("session bus has a unique name")
            .into(),
        ..Default::default()
    });
    let signals = watch.clone();
    let subscription = bus.signal_subscribe(
        Some(WATCHER),
        None,
        None,
        Some(WATCH_PATH),
        None,
        gio::DBusSignalFlags::NONE,
        move |bus, sender, _, iface, name, args| {
            if !signals.owned.get() || signals.owner.borrow().as_str() != sender {
                return;
            }
            if (iface, name) == (WATCHER, "StatusNotifierHostRegistered") {
                signals.retries.set(0);
                signals.register(bus);
                return;
            }
            if !signals.registered.get() {
                return;
            }
            let own_item = || {
                args.get::<(String,)>()
                    .is_some_and(|(id,)| signals.ours(&id))
            };
            match (iface, name) {
                (WATCHER, "StatusNotifierHostUnregistered") => {
                    signals.failed(bus, "桌面托盘宿主已退出，请检查桌面面板或托盘扩展。", false)
                }
                (WATCHER, "StatusNotifierItemUnregistered") if own_item() => {
                    signals.failed(bus, "托盘图标已被移除，请检查托盘扩展。", true)
                }

                (WATCHER, "StatusNotifierItemRegistered") if own_item() => signals.verify(bus),
                (PROPERTIES, "PropertiesChanged")
                    if args.n_children() > 0 && args.child_value(0).str() == Some(WATCHER) =>
                {
                    signals.verify(bus)
                }
                _ => (),
            }
        },
    );
    // Ubuntu's AppIndicators may echo the registration argument verbatim.
    // A bare object path is shared by many applications, so own a distinct SNI name.
    let acquired = watch.clone();
    let lost = watch.clone();
    let service_id = gio::bus_own_name_on_connection(
        bus,
        &watch.service,
        gio::BusNameOwnerFlags::DO_NOT_QUEUE,
        move |bus, _| {
            acquired.owned.set(true);
            acquired.register(&bus);
        },
        move |_, _| {
            lost.owned.set(false);
            lost.reset("无法取得托盘服务名，请重新启动切换器。");
        },
    );
    let appeared = watch.clone();
    let vanished = watch.clone();
    let id = gio::bus_watch_name_on_connection(
        bus,
        WATCHER,
        gio::BusNameWatcherFlags::NONE,
        move |bus, _, owner| {
            appeared.owner.replace(owner.into());
            appeared.register(&bus);
        },
        move |_, _| {
            vanished.owner.borrow_mut().clear();
            vanished.reset("未检测到托盘服务。请检查是否只启用了一个托盘扩展。");
        },
    );
    let bus = bus.clone();
    CLEANUP.set(Some(Box::new(move || {
        gio::bus_unwatch_name(id);
        bus.signal_unsubscribe(subscription);
        gio::bus_unown_name(service_id);
        watch.next();
        let _ = bus.unregister_object(menu_id);
        let _ = bus.unregister_object(item_id);
    })));
    Ok(())
}

// Address the unique watcher owner. Every request or loss invalidates previous
// replies and delayed retries, even if the same shell reacquires the name.
#[derive(Default)]
struct Watch {
    ui: Weak<Ui>,
    service: String,
    unique: String,
    owned: Cell<bool>,
    owner: RefCell<String>,
    serial: Cell<u64>,
    registered: Cell<bool>,
    retries: Cell<usize>,
}

impl Watch {
    fn ours(&self, id: &str) -> bool {
        // Better Tray Icons separates the unique name and object path with '@'.
        let name = match id.strip_suffix(ITEM) {
            Some(prefix) => prefix.strip_suffix('@').unwrap_or(prefix),
            None => id,
        };
        !name.is_empty() && (name == self.unique || name == self.service)
    }

    fn confirmed(&self, reply: &Variant) -> Result<(), &'static str> {
        let (props,) = reply
            .get::<(HashMap<String, Variant>,)>()
            .ok_or("托盘服务的属性格式不正确。")?;
        match props
            .get("IsStatusNotifierHostRegistered")
            .and_then(Variant::get::<bool>)
        {
            Some(true) => (),
            Some(false) => return Err("尚无托盘宿主，请检查桌面面板或托盘扩展。"),
            None => return Err("托盘服务未提供有效的宿主状态。"),
        }
        let ids = props
            .get("RegisteredStatusNotifierItems")
            .and_then(Variant::get::<Vec<String>>)
            .ok_or("托盘服务未提供有效的图标列表。")?;
        if !ids.iter().any(|id| self.ours(id)) {
            return Err("托盘宿主尚未确认本程序的图标，请检查托盘扩展。");
        }
        Ok(())
    }

    fn status(&self, available: bool, message: &str) {
        if let Some(ui) = self.ui.upgrade() {
            let owner = self.owner.borrow();
            let owner = if owner.is_empty() {
                "无"
            } else {
                owner.as_str()
            };
            report(
                &ui,
                available,
                format!(
                    "{message}\n{WATCHER} = {owner}\n{} = {}{ITEM}",
                    self.service, self.unique
                ),
            );
        }
    }

    fn next(&self) -> u64 {
        let serial = self.serial.get() + 1;
        self.serial.set(serial);
        serial
    }

    fn reset(&self, message: &str) {
        self.next();
        self.registered.set(false);
        self.retries.set(0);
        self.status(false, message);
    }

    fn failed(self: &Rc<Self>, bus: &gio::DBusConnection, message: &str, register: bool) {
        let serial = self.next();
        self.status(false, message);
        // Some watchers reply before constructing their item proxy. Give them
        // time to publish the item, even if the registration signal is missed.
        let attempt = self.retries.get();
        let Some(&delay) = [250, 750, 2000, 5000].get(attempt) else {
            return;
        };
        self.retries.set(attempt + 1);
        let watch = self.clone();
        let bus = bus.clone();
        glib::timeout_add_local_once(Duration::from_millis(delay), move || {
            if watch.serial.get() != serial {
                return;
            }
            if register {
                watch.register(&bus);
            } else {
                watch.verify(&bus);
            }
        });
    }

    fn register(self: &Rc<Self>, bus: &gio::DBusConnection) {
        if !self.owned.get() || self.owner.borrow().is_empty() {
            return;
        }
        let serial = self.next();
        let watch = self.clone();
        let connection = bus.clone();
        bus.call(
            Some(&self.owner.borrow()),
            WATCH_PATH,
            WATCHER,
            "RegisterStatusNotifierItem",
            Some(&(self.service.as_str(),).to_variant()),
            Some(glib::VariantTy::UNIT),
            gio::DBusCallFlags::NONE,
            5000,
            gio::Cancellable::NONE,
            move |result| {
                if serial != watch.serial.get() {
                    return;
                }
                match result {
                    Ok(_) => {
                        watch.registered.set(true);
                        watch.verify(&connection);
                    }
                    Err(err) => watch.failed(
                        &connection,
                        &format!(
                            "托盘图标注册失败，请检查托盘扩展。\nRegisterStatusNotifierItem：{err}"
                        ),
                        true,
                    ),
                }
            },
        );
    }

    fn verify(self: &Rc<Self>, bus: &gio::DBusConnection) {
        let serial = self.next();
        let watch = self.clone();
        let connection = bus.clone();
        bus.call(
            Some(&self.owner.borrow()),
            WATCH_PATH,
            PROPERTIES,
            "GetAll",
            Some(&(WATCHER,).to_variant()),
            None,
            gio::DBusCallFlags::NONE,
            5000,
            gio::Cancellable::NONE,
            move |result| {
                if serial != watch.serial.get() {
                    return;
                }
                match result {
                    Err(err) => watch.failed(
                        &connection,
                        &format!("无法读取托盘状态，请检查托盘扩展。\nGetAll：{err}"),
                        false,
                    ),
                    Ok(reply) => match watch.confirmed(&reply) {
                        Ok(()) => {
                            watch.retries.set(0);
                            watch.status(true, "托盘宿主已确认本程序的图标。");
                        }
                        Err(reason) => watch.failed(&connection, reason, watch.retries.get() >= 2),
                    },
                }
            },
        );
    }
}

const ACTIONS: &[(i32, &str)] = &[
    (1, "打开主面板"),
    (2, "交还给 Steam"),
    (3, "已有方案"),
    (4, "设置"),
    (5, "退出程序"),
];

fn properties(id: i32) -> HashMap<&'static str, Variant> {
    if id == 0 {
        return HashMap::from([("children-display", "submenu".to_variant())]);
    }
    ACTIONS
        .iter()
        .find(|action| action.0 == id)
        .map(|(_, label)| {
            HashMap::from([
                ("label", label.to_variant()),
                ("enabled", true.to_variant()),
                ("visible", true.to_variant()),
            ])
        })
        .unwrap_or_default()
}

fn event(ui: &Weak<Ui>, args: &Variant) {
    if args.child_value(1).str() != Some("clicked") {
        return;
    }
    let Some(ui) = ui.upgrade() else { return };
    match args.child_get::<i32>(0) {
        1 => ui.present(),
        2 => ui.release(),
        3 => ui.open_schemes(),
        4 => ui.show_settings(),
        5 => ui.quit(),
        _ => (),
    }
}

fn menu_call(ui: &Weak<Ui>, method: &str, args: &Variant) -> Option<Variant> {
    let empty = Vec::<i32>::new();
    Some(match method {
        "GetLayout" => {
            let parent = args.child_get::<i32>(0);
            let mut children = Vec::<Variant>::new();
            if parent == 0 && args.child_get::<i32>(1) != 0 {
                for &(id, _) in ACTIONS {
                    children.push((id, properties(id), Vec::<Variant>::new()).to_variant());
                }
            }
            (1u32, (parent, properties(parent), children)).to_variant()
        }
        "GetGroupProperties" => {
            let ids = args.child_get::<Vec<i32>>(0);
            let group = std::iter::once(0)
                .chain(ACTIONS.iter().map(|action| action.0))
                .filter(|id| ids.is_empty() || ids.contains(id))
                .map(|id| (id, properties(id)))
                .collect::<Vec<_>>();
            (group,).to_variant()
        }
        "GetProperty" => {
            let prop =
                properties(args.child_get(0)).remove(args.child_get::<String>(1).as_str())?;
            (prop,).to_variant()
        }
        "Event" => {
            event(ui, args);
            ().to_variant()
        }
        "EventGroup" => {
            for entry in args.child_value(0).iter() {
                event(ui, &entry);
            }
            (empty,).to_variant()
        }
        "AboutToShow" => (false,).to_variant(),
        "AboutToShowGroup" => (&empty, &empty).to_variant(),
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn require_host_and_exact_registered_item() {
        let watch = Watch {
            unique: ":1.2".into(),
            service: "org.kde.StatusNotifierItem-42-1".into(),
            ..Default::default()
        };
        let check = |host: bool, id: &str| {
            let props = HashMap::from([
                ("IsStatusNotifierHostRegistered", host.to_variant()),
                ("RegisteredStatusNotifierItems", vec![id].to_variant()),
            ]);
            watch.confirmed(&(props,).to_variant()).is_ok()
        };
        assert!(check(true, ":1.2/StatusNotifierItem"));
        assert!(check(true, ":1.2"));
        assert!(!check(false, ":1.2/StatusNotifierItem"));
        assert!(!check(true, ":1.20/StatusNotifierItem"));
        assert!(!check(true, ":1.2/Other"));
        assert!(watch.confirmed(&().to_variant()).is_err());
        assert!(check(true, ":1.2@/StatusNotifierItem"));
        assert!(check(true, "org.kde.StatusNotifierItem-42-1"));
        assert!(check(
            true,
            "org.kde.StatusNotifierItem-42-1/StatusNotifierItem"
        ));
        assert!(!check(true, "/StatusNotifierItem"));
        assert!(!check(true, ":1.20@/StatusNotifierItem"));
        assert!(!check(true, ":1.2@/Other"));
        assert!(!check(true, "org.kde.StatusNotifierItem-42-11"));
        assert!(!check(false, "org.kde.StatusNotifierItem-42-1"));
    }

    #[test]
    fn bundled_tray_icon_has_visible_argb_pixels() {
        let pixmap = icon_pixmap().unwrap();
        assert_eq!(pixmap.type_().as_str(), "a(iiay)");
        let (width, height, pixels) = pixmap.child_get::<(i32, i32, Vec<u8>)>(0);
        assert_eq!((width, height), (32, 32));
        assert_eq!(pixels.len(), 32 * 32 * 4);
        assert!(pixels.chunks_exact(4).any(|pixel| pixel[0] == 255));
    }

    #[test]
    fn watcher_loss_invalidates_pending_work() {
        let watch = Watch::default();
        watch.registered.set(true);
        watch.retries.set(4);
        let pending = watch.next();
        watch.reset("test");
        assert_ne!(pending, watch.serial.get());
        assert_eq!(watch.retries.get(), 0);
        assert!(!watch.registered.get());
    }

    #[test]
    fn tray_layout_matches_dbusmenu_signature() {
        gio::DBusNodeInfo::for_xml(include_str!("linux_tray.xml")).unwrap();
        let args = (0, -1, Vec::<String>::new()).to_variant();
        let layout = menu_call(&Weak::new(), "GetLayout", &args).unwrap();
        assert_eq!(layout.type_().as_str(), "(u(ia{sv}av))");
        let children = layout.child_value(1).child_value(2);
        assert_eq!(children.n_children(), ACTIONS.len());
        for child in children.iter() {
            assert_eq!(child.as_variant().unwrap().type_().as_str(), "(ia{sv}av)");
        }
    }
}
