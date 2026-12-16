pub mod clipboard;
pub mod d2d;
pub mod dialog;
pub mod input;
pub mod page;
pub mod text;
pub mod theme;
pub mod widgets;
pub mod install;
pub mod uninstall;

pub use install::run_installer;
pub use uninstall::run_uninstall_entry;
