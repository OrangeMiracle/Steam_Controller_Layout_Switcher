//! Pick from the entire account, even when the main list is filtered to layouts.
//! Neither selecting a destination nor previewing it writes files or takes control.
use super::{
    protected,
    widgets::{button, clipped, column, display, game_factory, label, line, wrapped},
    Game, GameRow, Job, Kind, Library, Ui, TASK_DIED,
};
use gtk::{gio, glib, prelude::*};
use scs::copy::{execute, preview, CopyMode, CopyPlan};
use std::{rc::Rc, sync::Arc};

fn available(source: u32, game: &Game) -> bool {
    game.id != source && !protected(game.id) && game.config_key.is_some()
}

fn targets(source: u32, query: &str) -> gtk::CustomFilter {
    let query = query.trim().to_lowercase();
    gtk::CustomFilter::new(move |item| {
        let row = item
            .downcast_ref::<glib::BoxedAnyObject>()
            .unwrap()
            .borrow::<GameRow>();
        available(source, row.game()) && row.search.contains(&query)
    })
}

impl Ui {
    pub(super) fn copy_scheme(self: &Rc<Self>) {
        let (Some(lib), Some(game), Some(scheme)) =
            (self.library(), self.selected(), self.drawer.selected())
        else {
            return;
        };
        if !self.drawer.is_open() || !self.drawer.copy.is_sensitive() || game.config_key.is_none() {
            return;
        }
        self.cancel_lookup();
        self.sync();
        let source = game.id;
        let epoch = self.state.borrow().epoch;
        let dlg = gtk::Window::builder()
            .title("复制方案到其他游戏或软件")
            .transient_for(&self.window)
            .destroy_with_parent(true)
            .modal(true)
            .default_width(560)
            .default_height(570)
            .build();
        let body = column(12, "dialog-body");
        let controls = column(10, "copy-controls");
        let from = column(4, "layout-card");
        let app = clipped("", "eyebrow");
        let kind = if game.shortcut { "非 Steam" } else { "Steam" };
        display(
            &app,
            &format!("来源  ·  {kind}  ·  {}  ({source})", game.name),
        );
        let title = clipped("", "strong");
        display(
            &title,
            &format!("{}  ·  {}", scheme.source, scheme.layout.title),
        );
        from.append(&app);
        from.append(&title);
        controls.append(&from);
        controls.append(&label("复制到", "headline"));
        let search = gtk::SearchEntry::builder()
            .placeholder_text("搜索游戏、非 Steam 软件或 AppID")
            .hexpand(true)
            .build();
        search.add_css_class("game-search");
        controls.append(&search);

        // Share the scan and virtualized row factory but never the source selection.
        let model = gtk::FilterListModel::new(self.model().model(), Some(targets(source, "")));
        let selection = gtk::SingleSelection::builder()
            .autoselect(false)
            .can_unselect(true)
            .model(&model)
            .build();
        selection.set_selected(gtk::INVALID_LIST_POSITION);
        let list = gtk::ListView::new(
            Some(selection.clone()),
            Some(game_factory(&selection, true)),
        );
        list.add_css_class("games");
        let scroll = gtk::ScrolledWindow::builder()
            .child(&list)
            .min_content_height(112)
            .hscrollbar_policy(gtk::PolicyType::Never)
            .vexpand(true)
            .build();
        let empty = wrapped("没有可用目标。请检查搜索词，或先将软件添加到 Steam 后刷新。来源本身、受保护和配置冲突的项目不可选。", "caption");
        empty.set_visible(model.n_items() == 0);
        controls.append(&scroll);
        controls.append(&empty);
        let convert = gtk::CheckButton::with_label("转换为 XInput 兼容布局");
        controls.append(&convert);
        if scheme.layout.siapi {
            controls.append(&wrapped(
                "含 SIAPI 游戏专用动作，原样复制到 Parsec 等软件后，部分按键可能无响应。",
                "warning",
            ));
        }
        controls.append(&wrapped("默认保留原映射。转换会保留键鼠绑定，部分动作和图层可能变化。复制会更改目标当前布局，确认前可查看备份和覆盖范围。", "caption"));
        body.append(&controls);
        let error = wrapped("", "error");
        error.set_visible(false);
        body.append(&error);
        let actions = line(8);
        actions.set_halign(gtk::Align::End);
        let cancel = button("", "取消", "tonal");
        let next = button("", "预览复制", "primary");
        next.set_sensitive(false);
        actions.append(&cancel);
        actions.append(&next);
        body.append(&actions);
        dlg.set_child(Some(&body));
        Self::escape_closes(&dlg);
        let weak = dlg.downgrade();
        cancel.connect_clicked(move |_| {
            if let Some(dlg) = weak.upgrade() {
                dlg.close();
            }
        });
        let selected = selection.clone();
        search.connect_changed(move |search| {
            selected.set_selected(gtk::INVALID_LIST_POSITION);
            model.set_filter(Some(&targets(source, &search.text())));
            empty.set_visible(model.n_items() == 0);
        });
        let submit = next.downgrade();
        let hint = error.clone();
        selection.connect_selected_item_notify(move |selected| {
            hint.set_visible(false);
            if let Some(next) = submit.upgrade() {
                next.set_sensitive(selected.selected_item().is_some());
            }
        });
        let weak = dlg.downgrade();
        let owner = Rc::downgrade(self);
        next.connect_clicked(move |next| {
            let Some(item) = selection
                .selected_item()
                .and_downcast::<glib::BoxedAnyObject>()
            else {
                return;
            };
            let target = item.borrow::<GameRow>().game().id;
            let mode = if convert.is_active() {
                CopyMode::XInput
            } else {
                CopyMode::Native
            };
            controls.set_sensitive(false);
            next.set_sensitive(false);
            error.set_css_classes(&["caption"]);
            error.set_text("正在核对账号、方案与目标文件…");
            error.set_visible(true);
            let (owner, weak, controls, next, error) = (
                owner.clone(),
                weak.clone(),
                controls.clone(),
                next.clone(),
                error.clone(),
            );
            let (lib, scheme) = (lib.clone(), scheme.clone());
            glib::spawn_future_local(async move {
                let snapshot = lib.clone();
                let result =
                    gio::spawn_blocking(move || preview(&snapshot, source, &scheme, target, mode))
                        .await
                        .unwrap_or_else(|_| Err(TASK_DIED.into()));
                // Escape, Cancel or closing the parent discards late previews.
                let (Some(ui), Some(dlg)) =
                    (owner.upgrade(), weak.upgrade().filter(|d| d.is_visible()))
                else {
                    return;
                };
                if !ui.copy_current(&lib, epoch) {
                    dlg.close();
                    ui.message(Kind::Note, "游戏库或窗口状态已变化，请重新选择方案。");
                    return;
                }
                match result {
                    Ok(plan) => {
                        dlg.close();
                        let summary = plan.summary.clone();
                        let writer = ui.clone();
                        ui.confirm("确认复制方案", &summary, "确认复制", move || {
                            writer.write_copy(lib, epoch, target, plan);
                        });
                    }
                    Err(reason) => {
                        error.set_css_classes(&["error"]);
                        display(&error, &format!("无法预览，{reason}"));
                        controls.set_sensitive(true);
                        next.set_sensitive(true);
                    }
                }
            });
        });
        dlg.present();
        search.grab_focus();
    }

    fn copy_current(&self, lib: &Arc<Library>, epoch: u64) -> bool {
        let st = self.state.borrow();
        !st.closing
            && !st.exiting
            && !st.scanning
            && st.epoch == epoch
            && st
                .library
                .as_ref()
                .is_some_and(|current| Arc::ptr_eq(lib, current))
    }

    fn write_copy(self: &Rc<Self>, lib: Arc<Library>, epoch: u64, target: u32, plan: CopyPlan) {
        if !self.copy_current(&lib, epoch) || !self.begin(Job::Copy) {
            self.message(Kind::Note, "操作已变化，请重新预览。未写入方案。");
            return;
        }
        self.message(Kind::Note, "正在复核并写入目标布局…");
        let ui = self.clone();
        glib::spawn_future_local(async move {
            let result = gio::spawn_blocking(move || execute(&lib, &plan))
                .await
                .unwrap_or_else(|_| Err(TASK_DIED.into()));
            let success = result.is_ok();
            match result {
                Ok(path) => ui.message(
                    Kind::Good,
                    &format!(
                        "已复制到 AppID {target}，未自动锁定。请在 Steam 中确认。{}",
                        path.display()
                    ),
                ),
                Err(reason) => ui.message(Kind::Bad, &format!("复制失败，{reason}")),
            }
            ui.finish();
            if success && !ui.state.borrow().closing {
                ui.refresh_target(Some(target));
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn destination_may_be_an_empty_shortcut_but_not_protected_or_ambiguous() {
        let mut game = Game {
            id: 2304404200,
            name: "Parsec".into(),
            shortcut: true,
            installed: true,
            config_key: Some("parsec".into()),
            layout: None,
        };
        assert!(available(2622380, &game));
        assert!(!available(game.id, &game));
        game.config_key = None;
        assert!(!available(2622380, &game));
        game.shortcut = false;
        game.installed = false;
        for id in [570, 2622380, 413080] {
            game.id = id;
            game.config_key = Some(id.to_string());
            assert_eq!(available(730, &game), id == 570);
        }
    }
}
