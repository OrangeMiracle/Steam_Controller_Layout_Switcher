mod catalog;
pub mod convert;
pub use deploy::copy;
pub mod deploy;
#[cfg(windows)]
pub mod guard;
#[cfg(windows)]
pub mod hajimi;
mod platform;
pub mod preferences;
mod scan;
pub use scan::fetch::{request_layout, LayoutChange, LayoutRequest};
pub use scan::schemes::{prepare_scheme, scheme_counts, schemes, Scheme};

pub use platform::{
    device_status, discover, last_loaded, lock, omit_default_renderer_from_children, release,
};
pub(crate) use scan::resolve;
pub use scan::{scan, Game, Layout, Library};

/// Recheck the live account and configuration path without rescanning games.
pub fn verify_account(lib: &Library) -> Result<(), String> {
    let current = if lib.follows_preferences {
        resolve(
            preferences::configured_root()?.as_deref(),
            platform::environment_account()?,
        )?
    } else {
        resolve(Some(&lib.root), Some(lib.account))?
    };
    if current.root != lib.root || current.account != lib.account || current.config != lib.config {
        return Err("Steam 安装目录或当前账号已变更，请刷新后重试".into());
    }
    Ok(())
}
