use super::{Kind, Ui, TASK_DIED};
use gtk::{gio, glib, prelude::*};
use scs::guard::{Action, Guard};
use std::{
    cell::RefCell,
    fs,
    os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle},
    path::{Path, PathBuf},
    rc::{Rc, Weak},
    time::Duration,
};
use windows_sys::core::{w, PCWSTR};
use windows_sys::Win32::{
    Foundation::{GetLastError, ERROR_ALREADY_EXISTS, WAIT_OBJECT_0},
    System::Threading::{
        CreateEventW, CreateMutexW, OpenEventW, SetEvent, WaitForSingleObject, EVENT_MODIFY_STATE,
        INFINITE,
    },
    UI::WindowsAndMessaging::{MessageBoxW, MB_ICONINFORMATION},
};

const SHOW: PCWSTR = w!(r"Local\SteamControllerSwitcher_M3_ShowEvent");

fn notify_existing() {
    // Only signal the window event. No Steam ownership is transferred.
    unsafe {
        let event = OpenEventW(EVENT_MODIFY_STATE, 0, SHOW);
        if !event.is_null() {
            let event = OwnedHandle::from_raw_handle(event);
            if SetEvent(event.as_raw_handle()) != 0 {
                return;
            }
        }
        MessageBoxW(
            std::ptr::null_mut(),
            w!("无法唤起已有窗口。请从任务栏或托盘打开正在运行的切换器，如需交还方案，请在原窗口操作。"),
            w!("Steam 手柄方案切换器"),
            MB_ICONINFORMATION,
        );
    }
}

fn listen(window: &gtk::ApplicationWindow) {
    let raw = unsafe { CreateEventW(std::ptr::null(), 0, 0, SHOW) };
    if raw.is_null() {
        return;
    }
    let event = unsafe { OwnedHandle::from_raw_handle(raw) };
    let weak = glib::SendWeakRef::from(window.downgrade());
    // One process-lifetime waiter, asleep in the kernel between activations.
    // Access the GTK weak reference only on the main thread.
    let _ = std::thread::Builder::new()
        .name("show-window".into())
        .spawn(move || {
            while unsafe { WaitForSingleObject(event.as_raw_handle(), INFINITE) } == WAIT_OBJECT_0 {
                let weak = weak.clone();
                glib::idle_add_once(move || {
                    if let Some(window) = weak.upgrade() {
                        window.unminimize();
                        window.present();
                    }
                });
            }
        });
}

pub(super) fn instance() -> Option<impl Sized> {
    // Share the original Windows launcher's per-session name. Holding the
    // handle keeps the named object alive without acquiring the mutex.
    let name = w!(r"Local\SteamControllerSwitcher_M3_Singleton");
    unsafe {
        let handle = CreateMutexW(std::ptr::null(), 0, name);
        if handle.is_null() {
            notify_existing();
            return None;
        }
        let existing = GetLastError() == ERROR_ALREADY_EXISTS;
        let handle = OwnedHandle::from_raw_handle(handle);
        if existing {
            notify_existing();
            return None;
        }
        Some(handle)
    }
}

fn settings() -> Option<PathBuf> {
    let base = PathBuf::from(std::env::var_os("LOCALAPPDATA")?);
    base.is_absolute().then(|| base.join("scs/launcher.txt"))
}

fn valid(path: &Path) -> bool {
    path.is_absolute()
        && path
            .extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("exe"))
}

fn save(path: &Path) -> Result<(), String> {
    let file = settings().ok_or("LOCALAPPDATA 不可用")?;
    fs::create_dir_all(file.parent().unwrap()).map_err(|e| e.to_string())?;
    fs::write(file, path.to_str().ok_or("路径编码无效")?).map_err(|e| e.to_string())
}

pub(super) fn install(ui: &Rc<Ui>) {
    listen(&ui.window);
    let path = settings()
        .and_then(|file| fs::read_to_string(file).ok())
        .map(|s| PathBuf::from(s.trim_end()))
        .filter(|p| valid(p) && p.is_file());
    ui.set_launcher_path(path.as_deref());
    let selected = Rc::new(RefCell::new(path));
    let weak = Rc::downgrade(ui);
    let target = selected.clone();
    ui.launcher.choose.connect_clicked(move |_| {
        let Some(ui) = weak.upgrade() else { return };
        let target = target.clone();
        glib::spawn_future_local(async move {
            let picker = gtk::FileChooserNative::new(
                Some("选择基米包启动器"),
                Some(&ui.window),
                gtk::FileChooserAction::Open,
                Some("选择"),
                Some("取消"),
            );
            picker.set_modal(true);
            let filter = gtk::FileFilter::new();
            filter.add_suffix("exe");
            picker.add_filter(&filter);
            if picker.run_future().await != gtk::ResponseType::Accept {
                return;
            }
            let Some(path) = picker.file().and_then(|f| f.path()).filter(|p| valid(p)) else {
                ui.message(Kind::Bad, "请选择本地 .exe 启动器。");
                return;
            };
            if let Err(e) = save(&path) {
                ui.message(Kind::Bad, &format!("路径仅本次有效，保存失败，{e}"));
            }
            ui.set_launcher_path(Some(&path));
            target.replace(Some(path));
        });
    });

    let weak = Rc::downgrade(ui);
    ui.launcher.start.connect_clicked(move |_| {
        if let (Some(ui), Some(exe)) = (weak.upgrade(), selected.borrow().clone()) {
            preview(ui, exe);
        }
    });
}

fn preview(ui: Rc<Ui>, exe: PathBuf) {
    let Some(lib) = ui.library() else { return };
    let root = lib.root.clone();
    let static_only = ui.launcher.static_only.is_active();
    let epoch = ui.epoch();
    ui.set_launch_busy(true);
    glib::spawn_future_local(async move {
        let path = exe.clone();
        let result = gio::spawn_blocking(move || scs::hajimi::preview(&lib, &path, static_only))
            .await
            .unwrap_or_else(|_| Err(TASK_DIED.into()));
        // Cancel and Escape both dismiss the shared dialog without a callback.
        ui.set_launch_busy(false);
        if ui.state.borrow().closing || epoch != ui.epoch() {
            return;
        }
        match result {
            Err(e) => ui.message(Kind::Bad, &format!("无法预览，{e}")),
            Ok(launch) => {
                let summary = launch.summary.clone();
                let owner = ui.clone();
                ui.confirm("确认启动基米包", &summary, "启动", move || {
                    if owner.epoch() != epoch || owner.state.borrow().closing {
                        owner.message(Kind::Note, "窗口状态已变化，请重新预览。");
                        return;
                    }
                    start(owner, launch, root, exe);
                });
            }
        }
    });
}

fn start(ui: Rc<Ui>, launch: scs::hajimi::Launch, root: PathBuf, exe: PathBuf) {
    ui.state.borrow_mut().epoch += 1;
    let ownership = ui.next_ownership();
    let held = ui.held();
    ui.set_launch_busy(true);
    glib::spawn_future_local(async move {
        let result = gio::spawn_blocking(move || {
            let mapped = launch.mapped;
            launch.start()?;
            Ok((mapped && held.is_some()).then(|| Guard::new_with_held(&root, &exe, held)))
        })
        .await
        .unwrap_or_else(|_| Err::<_, String>(TASK_DIED.into()));
        ui.set_launch_busy(false);
        if ui.state.borrow().closing {
            return;
        }
        match result {
            Err(e) => ui.message(Kind::Bad, &e),
            Ok(guard) => {
                ui.message(Kind::Good, "已启动基米包启动器。");
                if let Some(guard) = guard {
                    glib::spawn_future_local(monitor(Rc::downgrade(&ui), ownership, guard));
                }
            }
        }
    });
}

async fn monitor(owner: Weak<Ui>, ownership: u64, mut guard: Guard) {
    loop {
        glib::timeout_future(Duration::from_millis(500)).await;
        let Some(ui) = owner.upgrade() else { return };
        if ui.ownership() != ownership || ui.state.borrow().closing {
            return;
        }
        // A refresh can replace the library without changing the held slot.
        // Read the latest events after the UI is ready to dispatch again.
        if ui.guard_busy() {
            continue;
        }
        let held = ui.held();
        let Ok((next, action)) = gio::spawn_blocking(move || {
            let action = guard.tick(held);
            (guard, action)
        })
        .await
        else {
            ui.message(Kind::Bad, "兼容守护异常终止。");
            return;
        };
        // A manual release or a newer lock may have started during tick.
        match action {
            Action::None => guard = next,
            Action::Release => return ui.guard_release(ownership),
            Action::Reassert(id) => return ui.guard_reassert(ownership, id),
            Action::TakenOver => return ui.guard_taken_over(ownership),
            Action::Stop => return,
        }
    }
}
