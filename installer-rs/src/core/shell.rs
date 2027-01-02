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
use windows::Win32::Storage::FileSystem::{
    GetDiskFreeSpaceExW, GetDiskFreeSpaceW, GetVolumePathNameW,
};
use windows::Win32::System::Com::CoTaskMemFree;
use windows::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};
use windows::Win32::UI::Shell::{
    SHGetKnownFolderPath, FOLDERID_Desktop, FOLDERID_Profile, FOLDERID_Programs, KF_FLAG_DEFAULT,
};

use crate::core::unique_suffix;

const PROBE_CREATE_ATTEMPTS: u32 = 8;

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
    validate_install_dir_reason(path).is_ok()
}

pub fn validate_install_dir_reason(path: &Path) -> Result<(), String> {
    let Some(text) = path.to_str() else {
        return Err("安装路径包含无效字符".to_string());
    };
    if text.trim().is_empty() {
        return Err("安装路径不能为空".to_string());
    }
    if text.contains('"') {
        return Err("安装路径不能包含引号".to_string());
    }
    if !path.is_absolute() {
        return Err("安装路径必须是绝对路径".to_string());
    }
    if has_invalid_path_component(text) {
        return Err("安装路径不能包含 .、.. 或尾部点/空格的部件".to_string());
    }
    if !path
        .components()
        .any(|component| matches!(component, Component::Normal(_)))
    {
        return Err("不能直接安装到磁盘根目录".to_string());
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
            return Err("不能安装到 Windows 或 System32 目录".to_string());
        }
    }
    Ok(())
}

pub fn requires_admin(path: &Path) -> bool {
    let probe_dir = nearest_existing_dir(path);
    if !probe_dir.exists() {
        return true;
    }
    let Some(probe_file) = create_probe_file(&probe_dir) else {
        return true;
    };
    fs::remove_file(&probe_file).is_err()
}

fn create_probe_file(dir: &Path) -> Option<PathBuf> {
    for _ in 0..PROBE_CREATE_ATTEMPTS {
        let name = format!(".color-card-{}", unique_suffix("probe"));
        let probe_file = dir.join(name);
        match fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&probe_file)
        {
            Ok(_) => return Some(probe_file),
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(_) => return None,
        }
    }
    None
}

pub fn free_space_bytes(path: &Path) -> Option<u64> {
    let probe_dir = nearest_existing_dir(path);
    let wide = to_wide(probe_dir.as_os_str());
    let mut available = 0u64;
    let result = unsafe {
        GetDiskFreeSpaceExW(PCWSTR(wide.as_ptr()), Some(&mut available), None, None)
    };
    result.ok().map(|()| available)
}

pub fn same_volume(left: &Path, right: &Path) -> bool {
    match (volume_root(left), volume_root(right)) {
        (Some(left), Some(right)) => left.eq_ignore_ascii_case(&right),
        _ => false,
    }
}

fn volume_root(path: &Path) -> Option<String> {
    let probe_dir = nearest_existing_dir(path);
    let wide = to_wide(probe_dir.as_os_str());
    let mut buffer = vec![0u16; 1024];
    let result = unsafe { GetVolumePathNameW(PCWSTR(wide.as_ptr()), &mut buffer) };
    result.ok()?;
    let length = buffer.iter().position(|unit| *unit == 0).unwrap_or(0);
    Some(String::from_utf16_lossy(&buffer[..length]))
}

pub fn cluster_size_bytes(path: &Path) -> Option<u64> {
    let probe_dir = nearest_existing_dir(path);
    let wide = to_wide(probe_dir.as_os_str());
    let mut sectors_per_cluster = 0u32;
    let mut bytes_per_sector = 0u32;
    let result = unsafe {
        GetDiskFreeSpaceW(
            PCWSTR(wide.as_ptr()),
            Some(&mut sectors_per_cluster),
            Some(&mut bytes_per_sector),
            None,
            None,
        )
    };
    result.ok()?;
    let cluster = u64::from(sectors_per_cluster) * u64::from(bytes_per_sector);
    (cluster > 0).then_some(cluster)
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

    fn entry_names(dir: &Path) -> Vec<String> {
        let mut names: Vec<String> = fs::read_dir(dir)
            .unwrap()
            .flatten()
            .map(|entry| entry.file_name().to_string_lossy().into_owned())
            .collect();
        names.sort();
        names
    }

    #[test]
    fn requires_admin_false_for_writable_temp_and_nested_missing_path() {
        let temp = TempDir::new("admin-check");
        assert!(!requires_admin(temp.path()));
        assert_eq!(entry_names(temp.path()), Vec::<String>::new());
        assert!(!requires_admin(&temp.path().join("not-yet").join("install")));
        assert_eq!(entry_names(temp.path()), Vec::<String>::new());
        assert!(!temp.path().join(".write_test_temp_file").exists());
    }

    #[test]
    fn requires_admin_ignores_preplaced_fixed_probe_dir_and_readonly_file() {
        let temp = TempDir::new("admin-preplaced");
        let preplaced_dir = temp.path().join(".write_test_temp_file");
        fs::create_dir(&preplaced_dir).unwrap();
        let readonly_dir = temp.path().join("readonly");
        fs::create_dir(&readonly_dir).unwrap();
        let readonly_file = readonly_dir.join(".write_test_temp_file");
        fs::write(&readonly_file, b"lock").unwrap();
        set_readonly_attr(&readonly_file, true);

        let before = entry_names(&readonly_dir);
        assert!(!requires_admin(&readonly_dir));
        assert_eq!(entry_names(&readonly_dir), before);
        assert!(!requires_admin(temp.path()));
        assert_eq!(
            entry_names(temp.path()),
            vec![".write_test_temp_file".to_string(), "readonly".to_string()]
        );

        set_readonly_attr(&readonly_file, false);
    }

    fn set_readonly_attr(path: &Path, readonly: bool) {
        let flag = if readonly { "+R" } else { "-R" };
        let status = std::process::Command::new("attrib")
            .arg(flag)
            .arg(path)
            .status()
            .expect("启动 attrib 失败");
        assert!(status.success(), "设置只读属性失败");
    }

    #[test]
    fn same_volume_detects_matching_and_missing_paths() {
        let temp = TempDir::new("same-volume");
        let nested = temp.path().join("missing").join("install");
        assert!(same_volume(temp.path(), &nested));
        assert!(same_volume(temp.path(), temp.path()));
    }

    #[test]
    fn free_space_and_cluster_size_are_positive_for_existing_and_missing_paths() {
        let temp = TempDir::new("free-space");
        assert!(free_space_bytes(temp.path()).unwrap() > 0);
        assert!(free_space_bytes(&temp.path().join("missing").join("install")).unwrap() > 0);
        assert!(free_space_bytes(Path::new(r"C:\")).unwrap() > 0);
        let cluster = cluster_size_bytes(temp.path()).unwrap();
        assert!(cluster >= 512, "cluster={cluster}");
        assert_eq!(
            cluster_size_bytes(&temp.path().join("missing").join("install")),
            Some(cluster)
        );
    }

    #[test]
    fn validate_reason_reports_specific_messages() {
        assert_eq!(
            validate_install_dir_reason(Path::new("")),
            Err("安装路径不能为空".to_string())
        );
        assert_eq!(
            validate_install_dir_reason(Path::new(r"relative\path")),
            Err("安装路径必须是绝对路径".to_string())
        );
        assert_eq!(
            validate_install_dir_reason(Path::new(r#"C:\bad"name"#)),
            Err("安装路径不能包含引号".to_string())
        );
        assert_eq!(
            validate_install_dir_reason(Path::new(r"C:\")),
            Err("不能直接安装到磁盘根目录".to_string())
        );
        assert_eq!(
            validate_install_dir_reason(Path::new(r"C:\Windows\app")),
            Err("不能安装到 Windows 或 System32 目录".to_string())
        );
        assert_eq!(
            validate_install_dir_reason(Path::new(r"C:\foo\..\bar")),
            Err("安装路径不能包含 .、.. 或尾部点/空格的部件".to_string())
        );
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
