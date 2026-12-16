use std::ffi::{c_void, OsStr};
use std::fs;
use std::io;
use std::mem::size_of;
use std::os::windows::ffi::OsStrExt;
use std::path::{Component, Path, PathBuf};

use windows::core::PCWSTR;
use windows::Win32::Foundation::{CloseHandle, HANDLE};
use windows::Win32::Security::{
    GetTokenInformation, TokenElevation, TOKEN_ELEVATION, TOKEN_QUERY,
};
use windows::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
use windows::Win32::System::Com::CoTaskMemFree;
use windows::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};
use windows::Win32::UI::Shell::{
    SHGetKnownFolderPath, FOLDERID_Desktop, FOLDERID_Profile, FOLDERID_Programs, KF_FLAG_DEFAULT,
};

pub fn normalize_install_dir(raw: &str) -> Result<PathBuf, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err("安装路径不能为空".to_string());
    }
    if has_invalid_path_component(trimmed) {
        return Err("安装路径不能包含 .、.. 或尾部点/空格的部件".to_string());
    }
    let normalized_separators = trimmed.replace('/', "\\");

    let mut path = PathBuf::from(&normalized_separators);
    if !path.is_absolute() {
        let current_dir = std::env::current_dir().map_err(|e| format!("获取当前目录失败: {e}"))?;
        path = current_dir.join(path);
        path = PathBuf::from(path.to_string_lossy().replace('/', "\\"));
    }

    let text = path.to_string_lossy().into_owned();
    let trimmed_text = trim_trailing_separators(&text);
    Ok(PathBuf::from(trimmed_text.to_string()))
}

pub fn validate_install_dir(path: &Path) -> bool {
    let Some(text) = path.to_str() else {
        return false;
    };
    if text.trim().is_empty() || text.contains('"') {
        return false;
    }
    if !path.is_absolute() {
        return false;
    }
    if has_invalid_path_component(text) {
        return false;
    }
    if !path
        .components()
        .any(|component| matches!(component, Component::Normal(_)))
    {
        return false;
    }

    let normalized = text.replace('/', "\\").to_lowercase();
    let system_root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".to_string());
    let system_root = system_root
        .trim_end_matches(['\\', '/'])
        .replace('/', "\\")
        .to_lowercase();
    let system32 = format!("{system_root}\\system32");
    for critical in [system_root, system32] {
        if normalized == critical || normalized.starts_with(&format!("{critical}\\")) {
            return false;
        }
    }
    true
}

pub fn requires_admin(path: &Path) -> bool {
    let probe_dir = nearest_existing_dir(path);
    if !probe_dir.exists() {
        return true;
    }
    let probe_file = probe_dir.join(".write_test_temp_file");
    if fs::File::create(&probe_file).is_err() {
        return true;
    }
    fs::remove_file(&probe_file).is_err()
}

pub fn free_space_mb(path: &Path) -> u64 {
    let probe_dir = nearest_existing_dir(path);
    let wide = to_wide(probe_dir.as_os_str());
    let mut available = 0u64;
    let result = unsafe {
        GetDiskFreeSpaceExW(PCWSTR(wide.as_ptr()), Some(&mut available), None, None)
    };
    if result.is_ok() {
        available / (1024 * 1024)
    } else {
        0
    }
}

pub fn user_profile_dir() -> Result<PathBuf, String> {
    known_folder(&FOLDERID_Profile)
}

pub fn desktop_dir() -> Result<PathBuf, String> {
    known_folder(&FOLDERID_Desktop)
}

pub fn start_menu_programs_dir() -> Result<PathBuf, String> {
    known_folder(&FOLDERID_Programs)
}

pub fn user_config_dir() -> Result<PathBuf, String> {
    Ok(user_profile_dir()?.join(".color_card"))
}

pub fn is_elevated() -> bool {
    unsafe {
        let mut token = HANDLE::default();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token).is_err() {
            return false;
        }
        let mut elevation = TOKEN_ELEVATION::default();
        let mut returned_length = 0u32;
        let result = GetTokenInformation(
            token,
            TokenElevation,
            Some(&mut elevation as *mut TOKEN_ELEVATION as *mut c_void),
            size_of::<TOKEN_ELEVATION>() as u32,
            &mut returned_length,
        );
        let _ = CloseHandle(token);
        result.is_ok() && elevation.TokenIsElevated != 0
    }
}

fn known_folder(folder_id: &windows::core::GUID) -> Result<PathBuf, String> {
    let raw = unsafe { SHGetKnownFolderPath(folder_id, KF_FLAG_DEFAULT, None) }
        .map_err(|error| error.message())?;
    let text = unsafe { raw.to_string() };
    unsafe { CoTaskMemFree(Some(raw.0 as *const c_void)) };
    text.map(PathBuf::from).map_err(|error| error.to_string())
}

pub(crate) fn remove_dir_if_exists(path: &Path) -> Result<(), String> {
    match fs::remove_dir_all(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(format!("删除目录失败: {error}")),
    }
}

pub(crate) fn normalize_path_for_compare(path: &Path) -> String {
    let text = path.to_string_lossy().replace('/', "\\");
    let trimmed = text.trim_end_matches('\\');
    if trimmed.is_empty() {
        text.to_lowercase()
    } else {
        trimmed.to_lowercase()
    }
}

fn has_invalid_path_component(text: &str) -> bool {
    text.split(['/', '\\'])
        .any(|component| component.ends_with('.') || component.ends_with(' '))
}

fn nearest_existing_dir(path: &Path) -> PathBuf {
    let mut probe_dir = path.to_path_buf();
    while !probe_dir.exists() {
        match probe_dir.parent() {
            Some(parent) if parent != probe_dir && !parent.as_os_str().is_empty() => {
                probe_dir = parent.to_path_buf();
            }
            _ => break,
        }
    }
    probe_dir
}

pub(crate) fn trim_trailing_separators(text: &str) -> &str {
    let mut end = text.len();
    while end > 0 && text.as_bytes()[end - 1] == b'\\' {
        if is_drive_root(&text[..end]) {
            break;
        }
        end -= 1;
    }
    &text[..end]
}

fn is_drive_root(text: &str) -> bool {
    let bytes = text.as_bytes();
    bytes.len() == 3 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' && bytes[2] == b'\\'
}

fn to_wide(value: &OsStr) -> Vec<u16> {
    value.encode_wide().chain(std::iter::once(0)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::test_util::TempDir;

    #[test]
    fn normalize_is_absolute_and_trims_trailing_separators() {
        assert!(normalize_install_dir("").is_err());
        assert!(normalize_install_dir("   ").is_err());
        assert!(normalize_install_dir(r"C:\a\..\b").is_err());
        assert!(normalize_install_dir(r"C:\a\.\b").is_err());
        assert!(normalize_install_dir("foo/../bar").is_err());
        assert!(normalize_install_dir(r"C:\Windows.\app").is_err());
        assert!(normalize_install_dir(r"C:\foo \bar").is_err());

        assert_eq!(
            normalize_install_dir(r"C:\Program Files\取色卡\\"),
            Ok(PathBuf::from(r"C:\Program Files\取色卡"))
        );
        assert_eq!(
            normalize_install_dir("D:/data/app/"),
            Ok(PathBuf::from(r"D:\data\app"))
        );
        assert_eq!(normalize_install_dir(r"C:\"), Ok(PathBuf::from(r"C:\")));
        assert_eq!(normalize_install_dir("C:/"), Ok(PathBuf::from(r"C:\")));

        let relative = normalize_install_dir(r"relative\app\").unwrap();
        assert!(relative.is_absolute());
        assert!(relative.ends_with(r"relative\app"));
    }

    #[test]
    fn validate_rejects_empty_relative_root_and_system_dirs() {
        assert!(validate_install_dir(Path::new(r"C:\Users\Test\App\取色卡")));
        assert!(validate_install_dir(Path::new(r"C:\WindowsApps\app")));
        assert!(validate_install_dir(Path::new(r"C:\Users\Windows\app")));

        for bad in [
            "",
            "   ",
            r"relative\path",
            r"C:\",
            "C:\\bad\"name",
            r"C:\Windows",
            r"C:\Windows\app",
            r"c:\windows\system32\app",
            r"C:\Windows\System32",
            r"C:\Windows.\app",
            r"C:\Windows.\System32\app",
            r"C:\foo \bar",
            r"C:\foo.\bar",
            r"C:\foo\..\bar",
            r"C:\foo\.\bar",
        ] {
            assert!(!validate_install_dir(Path::new(bad)), "应拒绝: {bad}");
        }
    }

    #[test]
    fn requires_admin_false_for_writable_temp_and_nested_missing_path() {
        let temp = TempDir::new("admin-check");
        assert!(!requires_admin(temp.path()));
        assert!(!requires_admin(&temp.path().join("not-yet").join("install")));
        assert!(!temp.path().join(".write_test_temp_file").exists());
    }

    #[test]
    fn free_space_is_positive_for_existing_and_missing_paths() {
        let temp = TempDir::new("free-space");
        assert!(free_space_mb(temp.path()) > 0);
        assert!(free_space_mb(&temp.path().join("missing").join("install")) > 0);
        assert!(free_space_mb(Path::new(r"C:\")) > 0);
    }

    #[test]
    fn known_folders_return_absolute_paths() {
        for result in [user_profile_dir(), desktop_dir(), start_menu_programs_dir()] {
            let path = result.unwrap();
            assert!(path.is_absolute(), "{}", path.display());
            assert!(!path.as_os_str().is_empty());
        }
        assert!(user_profile_dir().unwrap().exists());
        assert!(user_config_dir().unwrap().ends_with(".color_card"));
    }

    #[test]
    fn elevated_probe_returns_bool() {
        let _ = is_elevated();
    }

    #[test]
    fn remove_dir_if_exists_is_idempotent() {
        let temp = TempDir::new("remove-dir");
        let target = temp.path().join(".color_card");
        fs::create_dir_all(target.join("logs")).unwrap();
        fs::write(target.join("logs").join("a.log"), b"x").unwrap();
        remove_dir_if_exists(&target).unwrap();
        assert!(!target.exists());
        remove_dir_if_exists(&target).unwrap();
    }
}
