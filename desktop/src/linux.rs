//! GTK selects native Wayland on GNOME and honors the user's GDK_BACKEND.
use gtk::prelude::*;
use std::rc::Rc;

pub(super) fn instance() -> Option<impl Sized> {
    // GtkApplication forwards activation to the primary window over the session bus.
    Some(())
}

pub(super) fn install(ui: &Rc<super::Ui>) {
    // Disable the parent so later refreshes cannot re-enable individual controls.
    ui.launcher.panel.set_sensitive(false);
    super::display(&ui.launcher.path, "Linux 暂不支持基米包");
}
