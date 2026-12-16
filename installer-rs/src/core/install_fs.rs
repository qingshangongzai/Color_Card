use std::fs;
use std::path::Path;
use std::time::Duration;

use crate::constants::{APP_EXE_NAME, UNINSTALL_EXE_NAME};
use crate::core::shell::normalize_path_for_compare;

const CLEAR_RETRY_TIMES: u32 = 3;
const CLEAR_RETRY_INTERVAL: Duration = Duration::from_millis(500);
const CLEAR_FAILED_ERROR: &str = "无法清空目标目录，请关闭相关程序后重试";

pub fn is_install_marker(path: &Path) -> bool {
    path.join(APP_EXE_NAME).is_file() || path.join(UNINSTALL_EXE_NAME).is_file()
}

pub fn ensure_safe_to_clear(install_path: &Path, registry_install_path: Option<&Path>) -> bool {
    if !install_path.exists() {
        return true;
    }
    let mut entries = match fs::read_dir(install_path) {
        Ok(entries) => entries,
        Err(_) => return false,
    };
    if entries.next().is_none() {
        return true;
    }
    if install_path.join(APP_EXE_NAME).is_file() {
        return true;
    }
    let Some(registry_path) = registry_install_path else {
        return false;
    };
    paths_equal_ignore_case(registry_path, install_path)
        && install_path.join(UNINSTALL_EXE_NAME).is_file()
}

pub fn has_existing_entries(path: &Path) -> bool {
    match fs::read_dir(path) {
        Ok(mut entries) => entries.next().is_some(),
        Err(_) => false,
    }
}

pub fn clear_install_path(path: &Path) -> Result<(), String> {
    if !path.exists() {
        return Ok(());
    }
    for attempt in 0..CLEAR_RETRY_TIMES {
        match fs::remove_dir_all(path) {
            Ok(()) => return Ok(()),
            Err(_) if attempt + 1 < CLEAR_RETRY_TIMES => {
                std::thread::sleep(CLEAR_RETRY_INTERVAL);
            }
            Err(_) => {}
        }
    }
    Err(CLEAR_FAILED_ERROR.to_string())
}

pub fn calculate_size_kb(path: &Path) -> u32 {
    let bytes = dir_size_bytes(path);
    (bytes / 1024).min(u32::MAX as u64) as u32
}

fn dir_size_bytes(path: &Path) -> u64 {
    let Ok(entries) = fs::read_dir(path) else {
        return 0;
    };
    let mut total = 0u64;
    for entry in entries.flatten() {
        let Ok(metadata) = entry.metadata() else {
            continue;
        };
        if metadata.is_dir() {
            total = total.saturating_add(dir_size_bytes(&entry.path()));
        } else if metadata.is_file() {
            total = total.saturating_add(metadata.len());
        }
    }
    total
}

fn paths_equal_ignore_case(left: &Path, right: &Path) -> bool {
    normalize_path_for_compare(left) == normalize_path_for_compare(right)
}

#[cfg(test)]
mod tests {
    use std::fs::{self, OpenOptions};
    use std::os::windows::fs::OpenOptionsExt;
    use std::path::PathBuf;
    use std::time::{Duration, Instant};

    use super::*;
    use crate::core::test_util::TempDir;

    #[test]
    fn safe_to_clear_conditions() {
        let temp = TempDir::new("safe-clear");
        let missing = temp.path().join("missing");
        assert!(ensure_safe_to_clear(&missing, None));

        let empty = temp.path().join("empty");
        fs::create_dir_all(&empty).unwrap();
        assert!(ensure_safe_to_clear(&empty, None));

        let non_empty = temp.path().join("non-empty");
        fs::create_dir_all(&non_empty).unwrap();
        fs::write(non_empty.join("user-file.txt"), b"keep").unwrap();
        assert!(!ensure_safe_to_clear(&non_empty, None));
        assert!(!ensure_safe_to_clear(
            &non_empty,
            Some(Path::new(r"C:\Some\Other\Path"))
        ));

        let upper = PathBuf::from(non_empty.to_string_lossy().to_uppercase());
        let with_separator = PathBuf::from(format!("{}\\", non_empty.display()));
        assert!(!ensure_safe_to_clear(&non_empty, Some(&upper)));
        assert!(!ensure_safe_to_clear(&non_empty, Some(&with_separator)));

        fs::write(non_empty.join(UNINSTALL_EXE_NAME), b"uninstaller").unwrap();
        assert!(ensure_safe_to_clear(&non_empty, Some(&upper)));
        assert!(ensure_safe_to_clear(&non_empty, Some(&with_separator)));
        assert!(!ensure_safe_to_clear(&non_empty, None));

        fs::write(non_empty.join(APP_EXE_NAME), b"exe").unwrap();
        assert!(ensure_safe_to_clear(&non_empty, None));
        assert!(is_install_marker(&non_empty));
        assert!(!is_install_marker(&temp.path().join("missing")));
    }

    #[test]
    fn has_existing_entries_distinguishes_missing_empty_and_non_empty() {
        let temp = TempDir::new("existing-entries");
        let missing = temp.path().join("missing");
        assert!(!has_existing_entries(&missing));

        let empty = temp.path().join("empty");
        fs::create_dir_all(&empty).unwrap();
        assert!(!has_existing_entries(&empty));

        let nested_only = temp.path().join("nested-only");
        fs::create_dir_all(nested_only.join("child")).unwrap();
        assert!(has_existing_entries(&nested_only));

        let with_file = temp.path().join("with-file");
        fs::create_dir_all(&with_file).unwrap();
        fs::write(with_file.join("file.txt"), b"x").unwrap();
        assert!(has_existing_entries(&with_file));
        assert!(!has_existing_entries(&with_file.join("file.txt")));
    }

    #[test]
    fn clear_install_path_removes_directory_or_skips_missing() {
        let temp = TempDir::new("clear-ok");
        let missing = temp.path().join("missing");
        assert_eq!(clear_install_path(&missing), Ok(()));

        let target = temp.path().join("target");
        fs::create_dir_all(target.join("nested")).unwrap();
        fs::write(target.join("nested").join("file.txt"), b"x").unwrap();
        assert_eq!(clear_install_path(&target), Ok(()));
        assert!(!target.exists());
    }

    #[test]
    fn clear_install_path_retries_then_reports_fixed_message() {
        let temp = TempDir::new("clear-locked");
        let target = temp.path().join("target");
        fs::create_dir_all(&target).unwrap();
        let locked = target.join("locked.bin");
        fs::write(&locked, b"lock me").unwrap();
        let handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&locked)
            .unwrap();

        let started = Instant::now();
        let result = clear_install_path(&target);
        let elapsed = started.elapsed();

        drop(handle);
        assert_eq!(result, Err("无法清空目标目录，请关闭相关程序后重试".to_string()));
        assert!(target.exists());
        assert!(elapsed >= Duration::from_millis(900), "elapsed={elapsed:?}");
        assert!(elapsed < Duration::from_secs(5), "elapsed={elapsed:?}");

        assert_eq!(clear_install_path(&target), Ok(()));
        assert!(!target.exists());
    }

    #[test]
    fn retry_contract_matches_existing_behavior() {
        assert_eq!(CLEAR_RETRY_TIMES, 3);
        assert_eq!(CLEAR_RETRY_INTERVAL, Duration::from_millis(500));
    }

    #[test]
    fn calculate_size_kb_sums_nested_files() {
        let temp = TempDir::new("size-kb");
        let root = temp.path().join("install");
        fs::create_dir_all(root.join("sub")).unwrap();
        fs::write(root.join("a.bin"), vec![0u8; 2048]).unwrap();
        fs::write(root.join("sub").join("b.bin"), vec![0u8; 1024]).unwrap();
        fs::write(root.join("sub").join("c.bin"), vec![0u8; 500]).unwrap();
        assert_eq!(calculate_size_kb(&root), 3);
        assert_eq!(calculate_size_kb(&temp.path().join("missing")), 0);
    }
}
