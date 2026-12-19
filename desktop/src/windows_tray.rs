//! GTK's Win32 message pump dispatches messages for this hidden top-level
//! window too. A message-only HWND would miss Explorer's TaskbarCreated.
use super::Ui;
use gtk::glib;
use std::{
    cell::RefCell,
    mem::{size_of, zeroed},
    ptr::{null, null_mut},
    rc::{Rc, Weak},
};
use windows_sys::{
    core::w,
    Win32::{
        Foundation::{HWND, LPARAM, LRESULT, POINT, WPARAM},
        System::LibraryLoader::GetModuleHandleW,
        UI::{Shell::*, WindowsAndMessaging::*},
    },
};

const CALLBACK: u32 = WM_APP + 23;
const CLASS: *const u16 = w!("SteamControllerSwitcher.Tray");
thread_local! {
    static TRAY: RefCell<Option<Rc<Tray>>> = const { RefCell::new(None) };
}

struct Tray {
    data: NOTIFYICONDATAW,
    recreated: u32,
    owner: Weak<Ui>,
}

impl Drop for Tray {
    fn drop(&mut self) {
        unsafe {
            Shell_NotifyIconW(NIM_DELETE, &self.data);
            DestroyWindow(self.data.hWnd);
            DestroyIcon(self.data.hIcon);
            UnregisterClassW(CLASS, GetModuleHandleW(null()));
        }
    }
}

// CreateIconFromResourceEx takes one image, without the ICO directory.
fn icon_image(bytes: &[u8]) -> Option<&[u8]> {
    let count = u16::from_le_bytes(bytes.get(4..6)?.try_into().ok()?);
    let (entries, _) = bytes[6..].as_chunks::<16>();
    let entry = entries
        .iter()
        .take(count.into())
        .find(|e| e[..2] == [32, 32])?;
    let length = u32::from_le_bytes(entry[8..12].try_into().ok()?) as usize;
    let offset = u32::from_le_bytes(entry[12..16].try_into().ok()?) as usize;
    bytes.get(offset..offset.checked_add(length)?)
}

fn create(ui: &Rc<Ui>) -> Option<Tray> {
    let image = icon_image(include_bytes!("../../assets/app_icon.ico"))?;
    unsafe {
        let module = GetModuleHandleW(null());
        let recreated = RegisterWindowMessageW(w!("TaskbarCreated"));
        let class = WNDCLASSW {
            lpfnWndProc: Some(window_proc),
            hInstance: module,
            lpszClassName: CLASS,
            ..zeroed()
        };
        if module.is_null() || recreated == 0 || RegisterClassW(&class) == 0 {
            return None;
        }
        let hwnd = CreateWindowExW(
            WS_EX_TOOLWINDOW,
            CLASS,
            null(),
            WS_POPUP,
            0,
            0,
            0,
            0,
            null_mut(),
            null_mut(),
            module,
            null(),
        );
        if hwnd.is_null() {
            UnregisterClassW(CLASS, module);
            return None;
        }
        let icon =
            CreateIconFromResourceEx(image.as_ptr(), image.len() as u32, 1, 0x30000, 32, 32, 0);
        if icon.is_null() {
            DestroyWindow(hwnd);
            UnregisterClassW(CLASS, module);
            return None;
        }
        let mut tip = [0; 128];
        for (dest, unit) in tip
            .iter_mut()
            .zip("Steam 手柄方案切换器 · 右键打开菜单".encode_utf16())
        {
            *dest = unit;
        }
        Some(Tray {
            data: NOTIFYICONDATAW {
                cbSize: size_of::<NOTIFYICONDATAW>() as u32,
                hWnd: hwnd,
                uID: 1,
                uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP,
                uCallbackMessage: CALLBACK,
                hIcon: icon,
                szTip: tip,
                ..zeroed()
            },
            recreated,
            owner: Rc::downgrade(ui),
        })
    }
}

pub(super) fn install(ui: &Rc<Ui>) {
    TRAY.with(|slot| slot.replace(create(ui).map(Rc::new)));
    ui.set_tray_available(can_hide());
}

pub(crate) fn shutdown() {
    drop(TRAY.with(|slot| slot.take()));
}

// Verify again at close, even if Explorer previously accepted the icon.
pub(crate) fn can_hide() -> bool {
    TRAY.with(|slot| slot.borrow().clone())
        .is_some_and(|tray| unsafe {
            Shell_NotifyIconW(NIM_MODIFY, &tray.data) != 0
                || Shell_NotifyIconW(NIM_ADD, &tray.data) != 0
        })
}

unsafe extern "system" fn window_proc(hwnd: HWND, msg: u32, w: WPARAM, l: LPARAM) -> LRESULT {
    if msg == WM_CLOSE {
        return 0;
    }
    if (msg == WM_DEVICECHANGE && w as u32 == DBT_DEVNODES_CHANGED)
        || (msg == WM_POWERBROADCAST
            && matches!(w as u32, PBT_APMRESUMEAUTOMATIC | PBT_APMRESUMESUSPEND))
    {
        glib::idle_add_local_once(|| {
            if let Some(ui) = TRAY.with(|slot| slot.borrow().as_ref()?.owner.upgrade()) {
                ui.device_changed();
            }
        });
        return DefWindowProcW(hwnd, msg, w, l);
    }
    // DestroyWindow also dispatches messages during thread-local teardown.
    let recreated = TRAY
        .try_with(|slot| slot.borrow().as_ref().is_some_and(|t| msg == t.recreated))
        .unwrap_or(false);
    if recreated
        || (msg == CALLBACK
            && w == 1
            && matches!(l as u32, WM_LBUTTONUP | WM_LBUTTONDBLCLK | WM_RBUTTONUP))
    {
        // Avoid re-entering GTK or borrowing UI state inside Win32 callbacks.
        glib::idle_add_local_once(move || {
            let Some(tray) = TRAY.with(|slot| slot.borrow().clone()) else {
                return;
            };
            let Some(ui) = tray.owner.upgrade() else {
                return;
            };
            if recreated {
                ui.set_tray_available(can_hide());
            } else if l as u32 == WM_RBUTTONUP {
                popup(&ui, tray.data.hWnd);
            } else {
                ui.present();
            }
        });
        return 0;
    }
    DefWindowProcW(hwnd, msg, w, l)
}

fn popup(ui: &Rc<Ui>, hwnd: HWND) {
    let library = ui.library();
    let mut games = Vec::new();
    if let Some(lib) = &library {
        games.extend(
            lib.games
                .iter()
                .filter(|g| g.layout.as_ref().is_some_and(|p| !p.siapi)),
        );
        games.sort_by_key(|g| match g.id {
            2622380 => 0,
            413080 => 1,
            443510 | 769 | 241100 | 413090 => 4,
            _ if g.installed => 2,
            _ => 3,
        });
        games.truncate(12);
    }
    let busy = ui.guard_busy() || ui.state.borrow().closing;
    let selected = unsafe {
        let mut point: POINT = zeroed();
        if GetCursorPos(&mut point) == 0 {
            return ui.present();
        }
        let menu = CreatePopupMenu();
        if menu.is_null() {
            return ui.present();
        }
        let add = |id, label: &str, flags| {
            let label: Vec<_> = label.replace('&', "&&").encode_utf16().chain([0]).collect();
            AppendMenuW(menu, flags, id, label.as_ptr());
        };
        let disabled = if busy { MF_GRAYED } else { 0 };
        add(1, "显示主窗口", MF_STRING);
        add(2, "交还给 Steam", disabled);
        add(0, "", MF_SEPARATOR);
        for (index, game) in games.iter().enumerate() {
            let title = game
                .layout
                .as_ref()
                .map_or("", |layout| layout.title.as_str());
            let name: String = format!("{} · {title}", game.name)
                .chars()
                .filter(|c| !c.is_control())
                .take(42)
                .collect();
            let checked = if ui.held() == Some(game.id) {
                MF_CHECKED
            } else {
                0
            };
            add(
                index + 10,
                &format!("锁定  {name}  ({})", game.id),
                disabled | checked,
            );
        }
        add(3, "当前游戏的方案…", MF_STRING);
        add(4, "设置…", MF_STRING);
        add(0, "", MF_SEPARATOR);
        add(5, "退出程序", MF_STRING);
        SetForegroundWindow(hwnd);
        let id = TrackPopupMenu(
            menu,
            TPM_RETURNCMD | TPM_NONOTIFY | TPM_RIGHTBUTTON | TPM_BOTTOMALIGN,
            point.x,
            point.y,
            0,
            hwnd,
            null(),
        );
        PostMessageW(hwnd, WM_NULL, 0, 0);
        DestroyMenu(menu);
        id
    };
    match selected {
        1 => ui.present(),
        2 => ui.release(),
        3 => ui.open_schemes(),
        4 => ui.show_settings(),
        5 => ui.quit(),
        id if id >= 10 && !busy => {
            if let Some(&game) = games.get((id - 10) as usize) {
                ui.send_lock(game.clone());
            }
        }
        _ => {}
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn embedded_icon_has_a_32px_image() {
        let image = super::icon_image(include_bytes!("../../assets/app_icon.ico")).unwrap();
        assert!(!image.is_empty());
        assert!(super::icon_image(&[0; 6]).is_none());
        unsafe {
            let icon = super::CreateIconFromResourceEx(
                image.as_ptr(),
                image.len() as u32,
                1,
                0x30000,
                32,
                32,
                0,
            );
            assert!(!icon.is_null());
            assert_ne!(super::DestroyIcon(icon), 0);
        }
    }
}
