use std::ffi::OsStr;
use std::fs;
use std::io;
use std::os::windows::ffi::OsStrExt;
use std::path::{Path, PathBuf};

use windows::core::{Interface, PCWSTR};
use windows::Win32::System::Com::{
    CoCreateInstance, CoInitializeEx, IPersistFile, CLSCTX_INPROC_SERVER, COINIT_APARTMENTTHREADED,
};
use windows::Win32::UI::Shell::{IShellLinkW, ShellLink};

use crate::constants::APP_NAME;

pub fn desktop_shortcut_exists(desktop_dir: &Path) -> bool {
    desktop_shortcut_path(desktop_dir).is_file()
}

pub fn start_menu_shortcut_exists(programs_dir: &Path) -> bool {
    start_menu_shortcut_path(programs_dir).is_file()
}

pub fn create_desktop_shortcut(desktop_dir: &Path, exe_path: &Path) -> Result<(), String> {
    let shortcut_path = desktop_shortcut_path(desktop_dir);
    write_shortcut(
        &shortcut_path,
        exe_path,
        "",
        &format!("启动 {APP_NAME}"),
        &working_dir_for(exe_path),
    )
}

pub fn create_start_menu_shortcut(programs_dir: &Path, exe_path: &Path) -> Result<(), String> {
    let shortcut_path = start_menu_shortcut_path(programs_dir);
    write_shortcut(
        &shortcut_path,
        exe_path,
        "",
        &format!("启动 {APP_NAME}"),
        &working_dir_for(exe_path),
    )
}

pub fn create_uninstall_shortcut(
    programs_dir: &Path,
    uninstall_exe: &Path,
) -> Result<(), String> {
    let shortcut_path = programs_dir.join(APP_NAME).join("卸载.lnk");
    write_shortcut(
        &shortcut_path,
        uninstall_exe,
        "",
        &format!("卸载 {APP_NAME}"),
        &working_dir_for(uninstall_exe),
    )
}

pub fn remove_desktop_shortcut(desktop_dir: &Path) -> Result<(), String> {
    remove_file_if_exists(&desktop_shortcut_path(desktop_dir))
}

pub fn remove_start_menu_dir(programs_dir: &Path) -> Result<(), String> {
    let program_group = programs_dir.join(APP_NAME);
    match fs::remove_dir_all(&program_group) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(format!(
            "删除开始菜单目录失败: {error}，请手动删除开始菜单中的「{APP_NAME}」文件夹"
        )),
    }
}

fn desktop_shortcut_path(desktop_dir: &Path) -> PathBuf {
    desktop_dir.join(format!("{APP_NAME}.lnk"))
}

fn start_menu_shortcut_path(programs_dir: &Path) -> PathBuf {
    programs_dir
        .join(APP_NAME)
        .join(format!("{APP_NAME}.lnk"))
}

fn write_shortcut(
    shortcut_path: &Path,
    target: &Path,
    arguments: &str,
    description: &str,
    working_dir: &Path,
) -> Result<(), String> {
    if let Some(parent) = shortcut_path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("创建快捷方式目录失败: {e}"))?;
    }
    ensure_com_initialized()?;

    let link: IShellLinkW = unsafe { CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER) }
        .map_err(win_error)?;
    let target_wide = to_wide(target.as_os_str());
    let arguments_wide = to_wide(OsStr::new(arguments));
    let description_wide = to_wide(OsStr::new(description));
    let working_wide = to_wide(working_dir.as_os_str());
    let path_wide = to_wide(shortcut_path.as_os_str());

    unsafe {
        link.SetPath(PCWSTR(target_wide.as_ptr())).map_err(win_error)?;
        link.SetArguments(PCWSTR(arguments_wide.as_ptr()))
            .map_err(win_error)?;
        link.SetDescription(PCWSTR(description_wide.as_ptr()))
            .map_err(win_error)?;
        link.SetWorkingDirectory(PCWSTR(working_wide.as_ptr()))
            .map_err(win_error)?;
        let persist: IPersistFile = link.cast().map_err(win_error)?;
        persist
            .Save(PCWSTR(path_wide.as_ptr()), true)
            .map_err(win_error)?;
    }
    Ok(())
}

fn remove_file_if_exists(path: &Path) -> Result<(), String> {
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(format!(
            "删除桌面快捷方式失败: {error}，请手动删除桌面上的「{APP_NAME}」快捷方式"
        )),
    }
}

fn working_dir_for(target: &Path) -> PathBuf {
    target.parent().map(Path::to_path_buf).unwrap_or_default()
}

fn ensure_com_initialized() -> Result<(), String> {
    let result = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED) };
    if result.is_err() {
        return Err(format!("初始化 COM 失败: {}", result.message()));
    }
    Ok(())
}

fn to_wide(value: &OsStr) -> Vec<u16> {
    value.encode_wide().chain(std::iter::once(0)).collect()
}

fn win_error(error: windows::core::Error) -> String {
    error.message()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::test_util::TempDir;
    use windows::Win32::System::Com::STGM_READ;

    fn from_wide_buffer(buffer: &[u16]) -> String {
        let len = buffer.iter().position(|c| *c == 0).unwrap_or(buffer.len());
        String::from_utf16_lossy(&buffer[..len])
    }

    fn read_shortcut(path: &Path) -> (String, String, String, String) {
        ensure_com_initialized().unwrap();
        let link: IShellLinkW = unsafe { CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER) }
            .unwrap();
        let persist: IPersistFile = link.cast().unwrap();
        let path_wide = to_wide(path.as_os_str());
        unsafe {
            persist
                .Load(PCWSTR(path_wide.as_ptr()), STGM_READ)
                .unwrap();
        }

        let mut target = [0u16; 1024];
        let mut arguments = [0u16; 1024];
        let mut description = [0u16; 1024];
        let mut working_dir = [0u16; 1024];
        unsafe {
            link.GetPath(&mut target, std::ptr::null_mut(), 0).unwrap();
            link.GetArguments(&mut arguments).unwrap();
            link.GetDescription(&mut description).unwrap();
            link.GetWorkingDirectory(&mut working_dir).unwrap();
        }
        (
            from_wide_buffer(&target),
            from_wide_buffer(&arguments),
            from_wide_buffer(&description),
            from_wide_buffer(&working_dir),
        )
    }

    #[test]
    fn creates_and_removes_desktop_start_menu_and_uninstall_shortcuts() {
        let temp = TempDir::new("shortcut");
        let desktop = temp.path().join("Desktop");
        let programs = temp
            .path()
            .join("AppData")
            .join("Roaming")
            .join("Start Menu")
            .join("Programs");
        let install_dir = temp.path().join("install");
        let exe_path = install_dir.join("Color Card.exe");
        let uninstall_exe = install_dir.join("uninstall.exe");

        create_desktop_shortcut(&desktop, &exe_path).unwrap();
        let desktop_link = desktop.join("取色卡.lnk");
        assert!(desktop_link.exists());
        assert!(desktop_shortcut_exists(&desktop));
        assert!(!start_menu_shortcut_exists(&programs));
        let (target, args, desc, work) = read_shortcut(&desktop_link);
        assert_eq!(PathBuf::from(&target), exe_path);
        assert_eq!(args, "");
        assert_eq!(desc, "启动 取色卡");
        assert_eq!(PathBuf::from(&work), install_dir);

        create_start_menu_shortcut(&programs, &exe_path).unwrap();
        let start_link = programs.join("取色卡").join("取色卡.lnk");
        assert!(start_link.exists());
        assert!(start_menu_shortcut_exists(&programs));
        let (target, args, desc, work) = read_shortcut(&start_link);
        assert_eq!(PathBuf::from(&target), exe_path);
        assert_eq!(args, "");
        assert_eq!(desc, "启动 取色卡");
        assert_eq!(PathBuf::from(&work), install_dir);

        create_uninstall_shortcut(&programs, &uninstall_exe).unwrap();
        let uninstall_link = programs.join("取色卡").join("卸载.lnk");
        assert!(uninstall_link.exists());
        let (target, args, desc, work) = read_shortcut(&uninstall_link);
        assert_eq!(PathBuf::from(&target), uninstall_exe);
        assert_eq!(args, "");
        assert_eq!(desc, "卸载 取色卡");
        assert_eq!(PathBuf::from(&work), install_dir);

        remove_desktop_shortcut(&desktop).unwrap();
        assert!(!desktop_link.exists());
        assert!(!desktop_shortcut_exists(&desktop));
        remove_desktop_shortcut(&desktop).unwrap();

        remove_start_menu_dir(&programs).unwrap();
        assert!(!programs.join("取色卡").exists());
        assert!(!start_menu_shortcut_exists(&programs));
        remove_start_menu_dir(&programs).unwrap();
    }
}
