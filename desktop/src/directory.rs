//! Editing the Steam installation is separate from choosing a game library.
//! Serialize it with lock, deployment, launch, and refresh operations.
use super::{
    widgets::{button, clipped, column, display, label, line, wrapped},
    Job, Kind, State, Ui, TASK_DIED,
};
use gtk::{gio, glib, prelude::*};
use scs::preferences;
use std::{path::PathBuf, rc::Rc};

#[derive(Default)]
pub(super) enum Source {
    #[default]
    Unknown,
    Automatic,
    Manual(PathBuf),
    Environment(PathBuf),
}

impl Source {
    pub fn read() -> Self {
        if preferences::uses_environment() == Ok(true) {
            if let Some(path) = std::env::var_os("SCS_STEAM_ROOT") {
                return Self::Environment(path.into());
            }
        }
        match preferences::steam_root() {
            Ok(Some(path)) => Self::Manual(path),
            Ok(None) => Self::Automatic,
            Err(_) => Self::Unknown,
        }
    }
}

pub(super) struct Controls {
    pub row: gtk::Box,
    pub choose: gtk::Button,
    pub reset: gtk::Button,
    source: gtk::Label,
    path: gtk::Label,
    hint: gtk::Label,
}

impl Controls {
    pub fn new(body: &gtk::Box) -> Self {
        let card = column(6, "preference");
        let row = line(10);
        let heading = column(4, "copy");
        let title = line(8);
        title.append(&label("Steam 安装目录", "strong"));
        let source = label("", "eyebrow");
        title.append(&source);
        heading.append(&title);
        let path = clipped("", "caption");
        path.set_selectable(true);
        path.set_ellipsize(gtk::pango::EllipsizeMode::Middle);
        heading.append(&path);
        row.append(&heading);
        let actions = line(8);
        let reset = button("", "恢复自动检测", "quiet");
        let choose = button("", "选择目录", "tonal");
        choose.set_tooltip_text(Some("选择 Steam 安装目录  (Ctrl+O)"));
        actions.append(&reset);
        actions.append(&choose);
        row.append(&actions);
        card.append(&row);
        let hint = wrapped("", "caption");
        hint.set_max_width_chars(80);
        card.append(&hint);
        body.append(&card);
        Self {
            row,
            choose,
            reset,
            source,
            path,
            hint,
        }
    }
}

impl State {
    fn directory_blocked(&self) -> Option<&'static str> {
        if self.held.is_some() {
            Some("请先点击「交还给 Steam」，再切换安装目录。")
        } else if self.scanning || self.job.is_some() || self.launch_busy || self.closing {
            Some("请等待当前操作完成。")
        } else {
            None
        }
    }
}

impl Ui {
    pub(super) fn sync_directory(&self, st: &State) {
        let card = &self.settings.directory;
        let (source, path) = match &st.directory {
            Source::Unknown => ("未读取", None),
            Source::Automatic => ("自动检测", None),
            Source::Manual(path) => ("手动选择", Some(path)),
            Source::Environment(path) => ("环境变量", Some(path)),
        };
        let path = st
            .library
            .as_ref()
            .map(|lib| &lib.root)
            .or(path)
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| {
                if st.scanning {
                    "检测中…"
                } else {
                    "未定位到 Steam 安装目录"
                }
                .to_owned()
            });
        card.source.set_text(source);
        if card.path.text() != path {
            display(&card.path, &path);
        }
        let blocked = st.directory_blocked();
        card.choose.set_sensitive(blocked.is_none());
        card.reset
            .set_sensitive(blocked.is_none() && !matches!(st.directory, Source::Automatic));
        self.browser
            .choose_directory
            .set_sensitive(blocked.is_none());
        self.browser.choose_directory.set_tooltip_text(blocked);
        let (class, message) = if st.job == Some(Job::SaveDirectory) {
            ("caption", "正在验证并保存目录设置…")
        } else if st.held.is_some() {
            ("warning", blocked.unwrap_or_default())
        } else if let Some((kind, text)) = &st.directory_notice {
            (
                match kind {
                    Kind::Bad => "error",
                    Kind::Good => "success",
                    Kind::Note => "caption",
                },
                text.as_str(),
            )
        } else if matches!(st.directory, Source::Environment(_)) && st.scan_error.is_some() {
            ("warning","无法从 SCS_STEAM_ROOT 指定的位置读取 Steam。选择目录或恢复自动检测后，切换器将忽略该变量。")
        } else if cfg!(target_os = "linux") && matches!(st.directory, Source::Manual(_)) {
            (
                "caption",
                "查找布局时会打开系统默认的 Steam 客户端，可能与手选目录不同。",
            )
        } else if st.missing_config {
            (
                "caption",
                "已找到 Steam。可在游戏库中选中游戏，点击「查找 Steam 布局」。",
            )
        } else if cfg!(target_os = "linux") {
            (
                "caption",
                "请选择含 steamapps 和 userdata 的目录。按 Ctrl+H 可显示隐藏文件夹。",
            )
        } else {
            (
                "caption",
                "请选择含 steamapps 和 userdata 的 Steam 安装目录。",
            )
        };
        card.hint.set_css_classes(&[class]);
        card.hint.set_text(message);
    }

    fn begin_directory(&self, job: Job) -> bool {
        let blocked = self.state.borrow().directory_blocked();
        if let Some(message) = blocked {
            self.message(Kind::Note, message);
            return false;
        }
        self.state.borrow_mut().directory_notice = None;
        self.begin(job)
    }

    pub(super) fn pick_directory(self: &Rc<Self>) {
        if !self.begin_directory(Job::PickDirectory) {
            return;
        }
        let ui = self.clone();
        glib::spawn_future_local(async move {
            let picker = gtk::FileChooserNative::new(
                Some("选择 Steam 安装目录"),
                Some(&ui.window),
                gtk::FileChooserAction::SelectFolder,
                Some("选择目录"),
                Some("取消"),
            );
            picker.set_modal(true);
            if let Some(lib) = ui.library() {
                let _ = picker.set_current_folder(Some(&gio::File::for_path(&lib.root)));
            }
            let response = picker.run_future().await;
            if ui.state.borrow().closing {
                return;
            }
            if response != gtk::ResponseType::Accept {
                ui.directory_error(Kind::Note, "已取消选择，目录设置未更改。".into());
            } else if let Some(path) = picker.file().and_then(|file| file.path()) {
                ui.state.borrow_mut().job = Some(Job::SaveDirectory);
                ui.sync();
                ui.save_directory(Some(path));
            } else {
                ui.directory_error(Kind::Bad, "请选择本机文件夹，目录设置未更改。".into());
            }
        });
    }

    pub(super) fn reset_directory(self: &Rc<Self>) {
        if self.begin_directory(Job::SaveDirectory) {
            self.save_directory(None);
        }
    }

    fn directory_error(self: &Rc<Self>, kind: Kind, message: String) {
        self.message(kind, &message);
        self.state.borrow_mut().directory_notice = Some((kind, message));
        self.finish();
    }

    fn save_directory(self: &Rc<Self>, path: Option<PathBuf>) {
        let ui = self.clone();
        glib::spawn_future_local(async move {
            let manual = path.is_some();
            let result = gio::spawn_blocking(move || preferences::set_steam_root(path.as_deref()))
                .await
                .unwrap_or_else(|_| Err(TASK_DIED.into()));
            if let Err(reason) = result {
                ui.directory_error(Kind::Bad, format!("目录设置未更改。{reason}"));
                return;
            }
            // Retire the old snapshot before reenabling actions, even if
            // auto-detection subsequently fails or selects the same account.
            {
                let mut st = ui.state.borrow_mut();
                st.scanned_account(None);
                st.library = None;
                st.loaded = None;
                st.scan_error = None;
                st.missing_config = false;
                st.directory = Source::Unknown;
            }
            ui.model().set_model(None::<&gio::ListStore>);
            ui.account.set_text("正在读取账号");
            ui.account.set_tooltip_text(None);
            ui.finish();
            if !ui.state.borrow().closing {
                ui.refresh();
                let message = if manual {
                    "已保存 Steam 安装目录，正在刷新游戏库。"
                } else {
                    "已恢复自动检测，正在刷新游戏库。"
                };
                ui.message(Kind::Good, message);
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn choose_works_after_scan_error_but_never_during_writes_or_a_lock() {
        let mut state = State {
            scan_error: Some("Steam not found".into()),
            ..State::default()
        };
        assert!(state.directory_blocked().is_none());
        state.directory = Source::Environment("test".into());
        assert!(state.directory_blocked().is_none());
        state.directory = Source::Automatic;
        state.job = Some(Job::Deploy);
        assert!(state.directory_blocked().is_some());
        state.job = None;
        state.held = Some(crate::Held {
            game: 42,
            dispatch: 42,
            title: String::new(),
            scheme: None,
        });
        assert!(state.directory_blocked().is_some());
    }
}
