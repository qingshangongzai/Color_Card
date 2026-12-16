use std::ffi::OsStr;
use std::mem::size_of;
use std::os::windows::ffi::OsStrExt;
use std::path::Path;

use windows::core::{w, HRESULT, PCWSTR};
use windows::Win32::Foundation::{CloseHandle, ERROR_CANCELLED};
use windows::Win32::System::Threading::{GetExitCodeProcess, WaitForSingleObject, INFINITE};
use windows::Win32::UI::Shell::{ShellExecuteExW, SEE_MASK_NOCLOSEPROCESS, SHELLEXECUTEINFOW};
use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;

use crate::core::shell::trim_trailing_separators;

pub const UAC_CANCELLED_ERROR: &str = "用户拒绝了 UAC 提权请求";

pub fn path_arg_value(path: &Path) -> Result<String, String> {
    let text = path
        .to_str()
        .ok_or_else(|| "路径不是有效的 UTF-8".to_string())?;
    if text.contains('"') {
        return Err("路径不能包含引号".to_string());
    }
    Ok(trim_trailing_separators(text).to_string())
}

pub fn quote_path_arg(path: &Path) -> Result<String, String> {
    Ok(format!("\"{}\"", path_arg_value(path)?))
}

pub fn shell_error_message(code: u32) -> String {
    shell_error_message_from_hresult(HRESULT::from_win32(code))
}

fn shell_error_message_from_hresult(code: HRESULT) -> String {
    if code == HRESULT::from_win32(ERROR_CANCELLED.0) {
        UAC_CANCELLED_ERROR.to_string()
    } else {
        format!("启动提权进程失败: {}", code.message())
    }
}

pub fn shell_execute_runas_wait(exe: &Path, args: &str) -> Result<u32, String> {
    let exe_wide = to_wide(exe.as_os_str());
    let args_wide = to_wide(OsStr::new(args));
    let mut info = SHELLEXECUTEINFOW {
        cbSize: size_of::<SHELLEXECUTEINFOW>() as u32,
        fMask: SEE_MASK_NOCLOSEPROCESS,
        lpVerb: w!("runas"),
        lpFile: PCWSTR(exe_wide.as_ptr()),
        lpParameters: PCWSTR(args_wide.as_ptr()),
        nShow: SW_SHOWNORMAL.0,
        ..Default::default()
    };
    unsafe { ShellExecuteExW(&mut info) }
        .map_err(|error| shell_error_message_from_hresult(error.code()))?;
    if info.hProcess.is_invalid() {
        return Err("提权进程未返回句柄".to_string());
    }
    unsafe {
        WaitForSingleObject(info.hProcess, INFINITE);
        let mut exit_code = 0u32;
        let result = GetExitCodeProcess(info.hProcess, &mut exit_code);
        let _ = CloseHandle(info.hProcess);
        result.map_err(|error| format!("获取提权进程退出码失败: {}", error.message()))?;
        Ok(exit_code)
    }
}

fn to_wide(value: &OsStr) -> Vec<u16> {
    value.encode_wide().chain(std::iter::once(0)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quote_path_arg_trims_trailing_separators_and_preserves_drive_root() {
        assert_eq!(
            quote_path_arg(Path::new(r"C:\Program Files\取色卡\")).unwrap(),
            r#""C:\Program Files\取色卡""#
        );
        assert_eq!(quote_path_arg(Path::new(r"C:\")).unwrap(), r#""C:\""#);
        assert_eq!(quote_path_arg(Path::new(r"C:\a\\")).unwrap(), r#""C:\a""#);
        assert!(quote_path_arg(Path::new(r#"C:\bad"path"#)).is_err());
    }

    #[test]
    fn cancelled_error_maps_to_fixed_message() {
        assert_eq!(
            shell_error_message(ERROR_CANCELLED.0),
            "用户拒绝了 UAC 提权请求"
        );
        assert_ne!(shell_error_message(2), "用户拒绝了 UAC 提权请求");
    }
}
