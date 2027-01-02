pub mod flow;
pub mod install_fs;
pub mod install_path;
pub mod manifest;
pub mod payload;
pub mod process;
pub mod registry;
pub mod shell;
pub mod shortcut;
pub mod uninstall;
pub mod version;

use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

static UNIQUE_COUNTER: AtomicU64 = AtomicU64::new(0);

pub(crate) fn unique_suffix(prefix: &str) -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_nanos())
        .unwrap_or(0);
    let counter = UNIQUE_COUNTER.fetch_add(1, Ordering::SeqCst);
    format!("{prefix}-{}-{nanos}-{counter}", std::process::id())
}

#[cfg(test)]
pub(crate) mod test_util;
