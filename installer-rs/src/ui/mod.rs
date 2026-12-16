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

use std::ffi::c_void;

use windows::core::BOOL;
use windows::Win32::Foundation::HWND;
use windows::Win32::Graphics::Dwm::{
    DwmSetWindowAttribute, DWMWINDOWATTRIBUTE, DWMWA_CLOAK, DWMWA_TRANSITIONS_FORCEDISABLED,
};

fn set_dwm_bool(hwnd: HWND, attribute: DWMWINDOWATTRIBUTE, value: bool) {
    let flag = BOOL::from(value);
    unsafe {
        let _ = DwmSetWindowAttribute(
            hwnd,
            attribute,
            &flag as *const BOOL as *const c_void,
            std::mem::size_of::<BOOL>() as u32,
        );
    }
}

/// 显示前关闭本窗口 DWM 过渡并遮罩，待首帧绘制完成后由 `reveal_window` 一次性显示。
pub(crate) fn prepare_window_show(hwnd: HWND) {
    set_dwm_bool(hwnd, DWMWA_TRANSITIONS_FORCEDISABLED, true);
    set_dwm_bool(hwnd, DWMWA_CLOAK, true);
}

pub(crate) fn reveal_window(hwnd: HWND) {
    set_dwm_bool(hwnd, DWMWA_CLOAK, false);
}
