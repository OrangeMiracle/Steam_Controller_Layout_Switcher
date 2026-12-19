//! Device reads are independent of the Steam library and of layout requests.
use super::Ui;
use gtk::{gio, glib, prelude::*};
use std::{rc::Rc, time::Duration};

#[derive(Default)]
pub(super) struct Monitor {
    pub details: String,
    reading: bool,
    pending: bool,
    retry: Option<glib::JoinHandle<()>>,
    #[cfg(target_os = "linux")]
    hid: Option<gio::FileMonitor>,
    #[cfg(target_os = "linux")]
    bus: Option<(gio::DBusConnection, Vec<gio::SignalSubscriptionId>)>,
}

#[cfg(target_os = "linux")]
impl Drop for Monitor {
    fn drop(&mut self) {
        if let Some((bus, ids)) = self.bus.take() {
            for id in ids {
                bus.signal_unsubscribe(id);
            }
        }
    }
}

impl Ui {
    pub(super) fn recheck_device(self: &Rc<Self>) {
        {
            let mut st = self.state.borrow_mut();
            if st.exiting || st.closing {
                return;
            }
            if st.devices.reading {
                st.devices.pending = true;
                return;
            }
            st.devices.reading = true;
        }
        self.retest.set_sensitive(false);
        let weak = Rc::downgrade(self);
        glib::spawn_future_local(async move {
            let device = gio::spawn_blocking(scs::device_status)
                .await
                .unwrap_or_else(|_| "设备检测失败".into());
            let Some(ui) = weak.upgrade() else { return };
            let pending = {
                let mut st = ui.state.borrow_mut();
                if st.exiting {
                    return;
                }
                st.devices.reading = false;
                st.devices.details.clone_from(&device);
                std::mem::take(&mut st.devices.pending)
            };
            let summary = if device.starts_with("无法读取 HID 设备") {
                "无法读取手柄设备，请查看「状态与日志」"
            } else {
                &device
            };
            ui.device.set_text(summary);
            ui.device.set_tooltip_text(Some(&device));
            ui.retest.set_sensitive(true);
            if pending {
                ui.recheck_device();
            }
        });
    }

    // Connection notifications can precede HID enumeration and battery setup.
    // Collapse a burst into one short series, with no timer left running.
    pub(super) fn device_changed(self: &Rc<Self>) {
        let mut st = self.state.borrow_mut();
        if st.exiting || st.closing {
            return;
        }
        if let Some(task) = st.devices.retry.take() {
            task.abort();
        }
        let weak = Rc::downgrade(self);
        st.devices.retry = Some(glib::spawn_future_local(async move {
            for delay in [250, 1250, 3500] {
                glib::timeout_future(Duration::from_millis(delay)).await;
                let Some(ui) = weak.upgrade() else { return };
                ui.recheck_device();
            }
        }));
    }

    #[cfg(target_os = "linux")]
    pub(super) fn watch_devices(self: &Rc<Self>) {
        // /dev hotplug also covers USB and works without a system bus.
        if let Ok(monitor) = gio::File::for_path("/dev")
            .monitor_directory(gio::FileMonitorFlags::NONE, gio::Cancellable::NONE)
        {
            let weak = Rc::downgrade(self);
            monitor.connect_changed(move |_, file, _, event| {
                if matches!(
                    event,
                    gio::FileMonitorEvent::Created | gio::FileMonitorEvent::Deleted
                ) && file
                    .basename()
                    .is_some_and(|path| path.to_string_lossy().starts_with("hidraw"))
                {
                    if let Some(ui) = weak.upgrade() {
                        ui.device_changed();
                    }
                }
            });
            self.state.borrow_mut().devices.hid = Some(monitor);
        }
        let weak = Rc::downgrade(self);
        glib::spawn_future_local(async move {
            let Ok(bus) = gio::bus_get_future(gio::BusType::System).await else {
                return;
            };
            let Some(ui) = weak.upgrade() else { return };
            let changes = bus.signal_subscribe(
                Some("org.bluez"),
                Some("org.freedesktop.DBus.Properties"),
                Some("PropertiesChanged"),
                None,
                None,
                gio::DBusSignalFlags::NONE,
                move |_, _, _, _, _, args| {
                    if let Some(ui) = weak.upgrade() {
                        match bluez_event(args) {
                            Some(Event::Connection) => ui.device_changed(),
                            Some(Event::Battery) => ui.recheck_device(),
                            None => (),
                        }
                    }
                },
            );
            let weak = Rc::downgrade(&ui);
            let resume = bus.signal_subscribe(
                Some("org.freedesktop.login1"),
                Some("org.freedesktop.login1.Manager"),
                Some("PrepareForSleep"),
                Some("/org/freedesktop/login1"),
                None,
                gio::DBusSignalFlags::NONE,
                move |_, _, _, _, _, args| {
                    if args.get::<(bool,)>() == Some((false,)) {
                        if let Some(ui) = weak.upgrade() {
                            ui.device_changed();
                        }
                    }
                },
            );
            ui.state.borrow_mut().devices.bus = Some((bus, vec![changes, resume]));
        });
    }
}

#[cfg(any(target_os = "linux", test))]
#[derive(Debug, PartialEq)]
enum Event {
    Connection,
    Battery,
}

#[cfg(any(target_os = "linux", test))]
fn bluez_event(args: &glib::Variant) -> Option<Event> {
    if args.type_().as_str() != "(sa{sv}as)" {
        return None;
    }
    let changed = glib::VariantDict::new(Some(&args.child_value(1)));
    let has =
        |key| changed.contains(key) || args.child_value(2).iter().any(|v| v.str() == Some(key));
    match args.child_value(0).str()? {
        "org.bluez.Device1" if has("Connected") || has("ServicesResolved") => {
            Some(Event::Connection)
        }
        "org.bluez.Battery1" if has("Percentage") => Some(Event::Battery),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ignore_discovery_noise_but_recheck_disconnects_and_battery() {
        let signal = |iface: &str, key: &str| {
            let props = glib::VariantDict::new(None);
            props.insert(key, false);
            (iface, props, Vec::<String>::new()).to_variant()
        };
        assert_eq!(bluez_event(&signal("org.bluez.Device1", "RSSI")), None);
        assert_eq!(
            bluez_event(&signal("org.bluez.Device1", "Connected")),
            Some(Event::Connection)
        );
        assert_eq!(
            bluez_event(&signal("org.bluez.Battery1", "Percentage")),
            Some(Event::Battery)
        );
    }
}
