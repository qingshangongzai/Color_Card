//! 剪贴板：CF_UNICODETEXT 读写。

use windows::Win32::Foundation::{HGLOBAL, HANDLE};
use windows::Win32::System::DataExchange::{
    CloseClipboard, EmptyClipboard, GetClipboardData, OpenClipboard, SetClipboardData,
};
use windows::Win32::System::Memory::{GlobalAlloc, GlobalLock, GlobalUnlock, GMEM_MOVEABLE};
use windows::Win32::System::Ole::CF_UNICODETEXT;

pub fn get_text() -> Option<Vec<u16>> {
    unsafe {
        OpenClipboard(None).ok()?;
        let result = GetClipboardData(CF_UNICODETEXT.0 as u32)
            .ok()
            .and_then(|handle| {
                let ptr = GlobalLock(HGLOBAL(handle.0)) as *const u16;
                if ptr.is_null() {
                    return None;
                }
                let mut len = 0usize;
                while *ptr.add(len) != 0 {
                    len += 1;
                }
                let units = std::slice::from_raw_parts(ptr, len).to_vec();
                let _ = GlobalUnlock(HGLOBAL(handle.0));
                Some(units)
            });
        let _ = CloseClipboard();
        result
    }
}

pub fn set_text(units: &[u16]) {
    unsafe {
        if OpenClipboard(None).is_err() {
            return;
        }
        let _ = EmptyClipboard();
        let bytes = (units.len() + 1) * 2;
        if let Ok(handle) = GlobalAlloc(GMEM_MOVEABLE, bytes) {
            let ptr = GlobalLock(handle) as *mut u16;
            if !ptr.is_null() {
                std::ptr::copy_nonoverlapping(units.as_ptr(), ptr, units.len());
                *ptr.add(units.len()) = 0;
                let _ = GlobalUnlock(handle);
                let _ = SetClipboardData(CF_UNICODETEXT.0 as u32, Some(HANDLE(handle.0)));
            }
        }
        let _ = CloseClipboard();
    }
}
