mod catalog;
pub mod convert;
pub mod deploy;
#[cfg(windows)]
pub mod guard;
#[cfg(windows)]
pub mod hajimi;
mod platform;
mod scan;

pub use platform::{
    device_status, discover, last_loaded, lock, omit_default_renderer_from_children, release,
};
pub(crate) use scan::resolve;
pub use scan::{scan, Game, Layout, Library};
