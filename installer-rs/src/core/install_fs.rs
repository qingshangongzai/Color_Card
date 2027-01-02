use std::collections::BTreeSet;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use crate::constants::{APP_EXE_NAME, UNINSTALL_EXE_NAME};
use crate::core::manifest::{self, Manifest};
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

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct RemovePlan {
    pub files: Vec<PathBuf>,
    pub total_bytes: u64,
}

pub fn plan_from_manifest(install_dir: &Path, manifest: &Manifest) -> RemovePlan {
    let mut plan = RemovePlan::default();
    let mut seen = BTreeSet::new();
    for entry in &manifest.entries {
        if !manifest::is_safe_entry(&entry.relative) {
            continue;
        }
        let path = install_dir.join(&entry.relative);
        if !seen.insert(normalize_path_for_compare(&path)) {
            continue;
        }
        push_existing_file(&mut plan, path);
    }
    plan
}

pub fn plan_from_markers(install_dir: &Path) -> RemovePlan {
    let mut plan = RemovePlan::default();
    for name in [APP_EXE_NAME, UNINSTALL_EXE_NAME] {
        push_existing_file(&mut plan, install_dir.join(name));
    }
    plan
}

fn push_existing_file(plan: &mut RemovePlan, path: PathBuf) {
    let Ok(metadata) = fs::metadata(&path) else {
        return;
    };
    if metadata.is_file() {
        plan.total_bytes = plan.total_bytes.saturating_add(metadata.len());
        plan.files.push(path);
    }
}

/// 从路径根开始逐级检查已存在前缀，遇到目录联接或符号链接即返回错误。
pub fn ensure_no_reparse(path: &Path) -> Result<(), String> {
    let mut prefixes: Vec<&Path> = path
        .ancestors()
        .filter(|ancestor| !ancestor.as_os_str().is_empty())
        .collect();
    prefixes.reverse();
    for prefix in prefixes {
        match fs::symlink_metadata(prefix) {
            Ok(metadata) if metadata.file_type().is_symlink() => {
                return Err(format!("路径包含目录联接或符号链接：{}", prefix.display()));
            }
            Ok(_) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => break,
            Err(error) => {
                return Err(format!("无法检查路径 {}：{error}", prefix.display()));
            }
        }
    }
    Ok(())
}

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct RemoveOutcome {
    pub failed: Vec<PathBuf>,
    pub error: Option<String>,
}

pub fn remove_planned_files(
    install_dir: &Path,
    plan: &RemovePlan,
    timeout: Duration,
    retry_interval: Duration,
) -> RemoveOutcome {
    for path in std::iter::once(install_dir).chain(plan.files.iter().map(PathBuf::as_path)) {
        if let Err(error) = ensure_no_reparse(path) {
            return RemoveOutcome {
                failed: Vec::new(),
                error: Some(error),
            };
        }
    }

    let deadline = Instant::now() + timeout;
    let mut pending: Vec<&PathBuf> = plan.files.iter().collect();
    let mut failed = Vec::new();
    loop {
        let mut retry = Vec::new();
        for file in pending {
            match fs::remove_file(file) {
                Ok(()) => {}
                Err(error) if error.kind() == io::ErrorKind::NotFound => {}
                Err(_) => retry.push(file),
            }
        }
        if retry.is_empty() {
            break;
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            failed = retry.into_iter().cloned().collect();
            break;
        }
        std::thread::sleep(retry_interval.min(remaining));
        pending = retry;
    }
    RemoveOutcome {
        failed,
        error: None,
    }
}

/// 自底向上清理删除计划内文件在安装目录下变空的父级子目录，不处理安装目录本身。
pub fn prune_empty_dirs(install_dir: &Path, plan: &RemovePlan) -> Result<(), String> {
    let mut directories = BTreeSet::new();
    for file in &plan.files {
        let Ok(relative) = file.strip_prefix(install_dir) else {
            continue;
        };
        let mut current = relative.parent();
        while let Some(parent) = current {
            if parent.as_os_str().is_empty() {
                break;
            }
            directories.insert(install_dir.join(parent));
            current = parent.parent();
        }
    }

    let mut directories: Vec<PathBuf> = directories.into_iter().collect();
    directories.sort_by_key(|dir| std::cmp::Reverse(dir.components().count()));
    for directory in directories {
        if ensure_no_reparse(&directory).is_err() {
            continue;
        }
        match fs::remove_dir(&directory) {
            Ok(()) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) if error.kind() == io::ErrorKind::DirectoryNotEmpty => {}
            Err(error) => {
                return Err(format!("无法清理空目录 {}：{error}", directory.display()));
            }
        }
    }
    Ok(())
}

pub fn remove_dir_if_empty(install_dir: &Path) -> Result<bool, String> {
    if ensure_no_reparse(install_dir).is_err() {
        return Ok(false);
    }
    let mut entries = match fs::read_dir(install_dir) {
        Ok(entries) => entries,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(false),
        Err(error) => {
            return Err(format!(
                "无法读取安装目录 {}：{error}",
                install_dir.display()
            ));
        }
    };
    if entries.next().is_some() {
        return Ok(false);
    }
    match fs::remove_dir(install_dir) {
        Ok(()) => Ok(true),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(error) if error.kind() == io::ErrorKind::DirectoryNotEmpty => Ok(false),
        Err(error) => Err(format!(
            "无法删除空安装目录 {}：{error}",
            install_dir.display()
        )),
    }
}

#[cfg(test)]
mod tests {
    use std::fs::{self, OpenOptions};
    use std::os::windows::fs::OpenOptionsExt;
    use std::path::PathBuf;
    use std::time::{Duration, Instant};

    use super::*;
    use crate::core::manifest::ManifestEntry;
    use crate::core::test_util::{create_junction, TempDir};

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

    fn entry(relative: &str) -> ManifestEntry {
        ManifestEntry {
            relative: relative.to_string(),
        }
    }

    #[test]
    fn plan_from_manifest_collects_only_existing_files_with_actual_sizes() {
        let temp = TempDir::new("plan-manifest");
        let root = temp.path().join("install");
        fs::create_dir_all(root.join("sub")).unwrap();
        fs::write(root.join(APP_EXE_NAME), vec![0u8; 10]).unwrap();
        fs::write(root.join("sub").join("data.txt"), vec![0u8; 7]).unwrap();
        fs::write(root.join("user.txt"), vec![0u8; 5]).unwrap();
        fs::create_dir_all(root.join("empty-dir")).unwrap();
        let manifest = Manifest {
            entries: vec![
                entry(APP_EXE_NAME),
                entry("sub/data.txt"),
                entry("missing.bin"),
                entry("sub"),
                entry("../escape.txt"),
            ],
        };

        let plan = plan_from_manifest(&root, &manifest);

        assert_eq!(
            plan.files,
            vec![root.join(APP_EXE_NAME), root.join("sub").join("data.txt")]
        );
        assert_eq!(plan.total_bytes, 17);
    }

    #[test]
    fn plan_from_manifest_deduplicates_entries() {
        let temp = TempDir::new("plan-duplicates");
        let root = temp.path().join("install");
        fs::create_dir_all(root.join("sub")).unwrap();
        fs::write(root.join("a.bin"), vec![0u8; 5]).unwrap();
        fs::write(root.join("sub").join("b.bin"), vec![0u8; 7]).unwrap();
        let manifest = Manifest {
            entries: vec![
                entry("a.bin"),
                entry("a.bin"),
                entry("A.BIN"),
                entry("sub/b.bin"),
                entry("sub\\b.bin"),
            ],
        };

        let plan = plan_from_manifest(&root, &manifest);

        assert_eq!(
            plan.files,
            vec![root.join("a.bin"), root.join("sub").join("b.bin")]
        );
        assert_eq!(plan.total_bytes, 12);
    }

    #[test]
    fn plan_from_markers_collects_only_existing_marker_files() {
        let temp = TempDir::new("plan-markers");
        let root = temp.path().join("install");
        fs::create_dir_all(&root).unwrap();
        assert_eq!(plan_from_markers(&root), RemovePlan::default());

        fs::write(root.join(APP_EXE_NAME), vec![0u8; 10]).unwrap();
        fs::write(root.join(UNINSTALL_EXE_NAME), vec![0u8; 4]).unwrap();
        fs::write(root.join("user.txt"), vec![0u8; 5]).unwrap();

        let plan = plan_from_markers(&root);

        assert_eq!(
            plan.files,
            vec![root.join(APP_EXE_NAME), root.join(UNINSTALL_EXE_NAME)]
        );
        assert_eq!(plan.total_bytes, 14);
    }

    #[test]
    fn remove_planned_files_deletes_only_planned_files() {
        let temp = TempDir::new("remove-planned");
        let root = temp.path().join("install");
        fs::create_dir_all(root.join("sub")).unwrap();
        fs::write(root.join("a.bin"), vec![0u8; 5]).unwrap();
        fs::write(root.join("sub").join("old.bin"), vec![0u8; 3]).unwrap();
        fs::write(root.join("user.txt"), vec![0u8; 1]).unwrap();
        let plan = plan_from_manifest(
            &root,
            &Manifest {
                entries: vec![
                    entry("a.bin"),
                    entry("sub/old.bin"),
                    entry("missing.bin"),
                ],
            },
        );

        let outcome = remove_planned_files(
            &root,
            &plan,
            Duration::from_secs(1),
            Duration::from_millis(10),
        );

        assert_eq!(outcome, RemoveOutcome::default());
        assert!(!root.join("a.bin").exists());
        assert!(!root.join("sub").join("old.bin").exists());
        assert!(root.join("sub").exists());
        assert!(root.join("user.txt").exists());
    }

    #[test]
    fn remove_planned_files_treats_missing_files_as_deleted() {
        let temp = TempDir::new("remove-missing");
        let root = temp.path().join("install");
        fs::create_dir_all(&root).unwrap();
        let plan = RemovePlan {
            files: vec![root.join("missing.bin")],
            total_bytes: 0,
        };

        let outcome = remove_planned_files(
            &root,
            &plan,
            Duration::from_millis(100),
            Duration::from_millis(10),
        );

        assert_eq!(outcome, RemoveOutcome::default());
    }

    #[test]
    fn remove_planned_files_reports_locked_files_after_deadline() {
        let temp = TempDir::new("remove-locked");
        let root = temp.path().join("install");
        fs::create_dir_all(&root).unwrap();
        fs::write(root.join("locked.bin"), vec![0u8; 5]).unwrap();
        fs::write(root.join("other.bin"), vec![0u8; 3]).unwrap();
        fs::write(root.join("user.txt"), vec![0u8; 1]).unwrap();
        let plan = plan_from_manifest(
            &root,
            &Manifest {
                entries: vec![entry("locked.bin"), entry("other.bin")],
            },
        );
        let handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(root.join("locked.bin"))
            .unwrap();

        let started = Instant::now();
        let outcome = remove_planned_files(
            &root,
            &plan,
            Duration::from_millis(150),
            Duration::from_millis(20),
        );
        let elapsed = started.elapsed();
        drop(handle);

        assert_eq!(outcome.failed, vec![root.join("locked.bin")]);
        assert!(outcome.error.is_none());
        assert!(root.join("locked.bin").exists());
        assert!(!root.join("other.bin").exists());
        assert!(root.join("user.txt").exists());
        assert!(elapsed >= Duration::from_millis(100), "elapsed={elapsed:?}");
    }

    #[test]
    fn remove_planned_files_shares_one_deadline_across_locked_files() {
        let temp = TempDir::new("remove-shared-deadline");
        let root = temp.path().join("install");
        fs::create_dir_all(&root).unwrap();
        let first = root.join("first.bin");
        let second = root.join("second.bin");
        fs::write(&first, vec![0u8; 5]).unwrap();
        fs::write(&second, vec![0u8; 5]).unwrap();
        let plan = plan_from_manifest(
            &root,
            &Manifest {
                entries: vec![entry("first.bin"), entry("second.bin")],
            },
        );
        let _first_handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&first)
            .unwrap();
        let _second_handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&second)
            .unwrap();

        let started = Instant::now();
        let outcome = remove_planned_files(
            &root,
            &plan,
            Duration::from_millis(400),
            Duration::from_millis(30),
        );
        let elapsed = started.elapsed();

        assert_eq!(outcome.failed, vec![first, second]);
        assert!(outcome.error.is_none());
        assert!(elapsed >= Duration::from_millis(350), "elapsed={elapsed:?}");
        assert!(elapsed < Duration::from_millis(800), "elapsed={elapsed:?}");
    }

    #[test]
    fn remove_planned_files_rejects_reparse_before_deleting_anything() {
        let temp = TempDir::new("remove-reparse");
        let root = temp.path().join("install");
        let target = temp.path().join("target");
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(&target).unwrap();
        fs::write(root.join("planned.bin"), vec![0u8; 5]).unwrap();
        fs::write(root.join("user.txt"), vec![0u8; 1]).unwrap();
        fs::write(target.join("inside.bin"), vec![0u8; 3]).unwrap();
        create_junction(&root.join("link"), &target);
        let plan = RemovePlan {
            files: vec![root.join("planned.bin"), root.join("link").join("inside.bin")],
            total_bytes: 8,
        };

        let outcome = remove_planned_files(
            &root,
            &plan,
            Duration::from_secs(1),
            Duration::from_millis(10),
        );

        assert!(outcome.error.is_some());
        assert!(outcome.failed.is_empty());
        assert!(root.join("planned.bin").exists());
        assert!(root.join("user.txt").exists());
        assert!(target.join("inside.bin").exists());
    }

    #[test]
    fn remove_planned_files_rejects_linked_install_dir() {
        let temp = TempDir::new("remove-linked-root");
        let root = temp.path().join("install");
        let link = temp.path().join("install-link");
        fs::create_dir_all(&root).unwrap();
        fs::write(root.join("planned.bin"), vec![0u8; 5]).unwrap();
        fs::write(root.join("user.txt"), vec![0u8; 1]).unwrap();
        create_junction(&link, &root);
        let plan = RemovePlan {
            files: vec![link.join("planned.bin")],
            total_bytes: 5,
        };

        let outcome = remove_planned_files(
            &link,
            &plan,
            Duration::from_secs(1),
            Duration::from_millis(10),
        );

        assert!(outcome.error.is_some());
        assert!(outcome.failed.is_empty());
        assert!(root.join("planned.bin").exists());
        assert!(root.join("user.txt").exists());
    }

    #[test]
    fn prune_empty_dirs_removes_only_emptied_child_directories() {
        let temp = TempDir::new("prune-empty");
        let root = temp.path().join("install");
        fs::create_dir_all(root.join("sub").join("deep")).unwrap();
        fs::create_dir_all(root.join("top").join("deep")).unwrap();
        fs::write(root.join("sub").join("deep").join("old.bin"), b"x").unwrap();
        fs::write(root.join("sub").join("keep.txt"), b"keep").unwrap();
        fs::write(root.join("top").join("deep").join("old.bin"), b"x").unwrap();
        fs::write(root.join("keep.txt"), b"keep").unwrap();
        let plan = RemovePlan {
            files: vec![
                root.join("sub").join("deep").join("old.bin"),
                root.join("top").join("deep").join("old.bin"),
            ],
            total_bytes: 2,
        };
        let outcome = remove_planned_files(
            &root,
            &plan,
            Duration::from_secs(1),
            Duration::from_millis(10),
        );
        assert_eq!(outcome, RemoveOutcome::default());

        assert_eq!(prune_empty_dirs(&root, &plan), Ok(()));

        assert!(!root.join("sub").join("deep").exists());
        assert!(root.join("sub").join("keep.txt").exists());
        assert!(!root.join("top").exists());
        assert!(root.join("keep.txt").exists());
        assert!(root.exists());
    }

    #[test]
    fn prune_empty_dirs_skips_directories_reached_through_links() {
        let temp = TempDir::new("prune-link");
        let root = temp.path().join("install");
        let target = temp.path().join("target");
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(target.join("sub")).unwrap();
        create_junction(&root.join("link"), &target);
        let plan = RemovePlan {
            files: vec![root.join("link").join("sub").join("old.bin")],
            total_bytes: 0,
        };

        assert_eq!(prune_empty_dirs(&root, &plan), Ok(()));

        assert!(target.join("sub").exists());
        assert!(root.join("link").exists());
    }

    #[test]
    fn remove_dir_if_empty_handles_missing_non_empty_and_linked_dirs() {
        let temp = TempDir::new("remove-dir-empty");
        let missing = temp.path().join("missing");
        assert_eq!(remove_dir_if_empty(&missing), Ok(false));

        let empty = temp.path().join("empty");
        fs::create_dir_all(&empty).unwrap();
        assert_eq!(remove_dir_if_empty(&empty), Ok(true));
        assert!(!empty.exists());

        let non_empty = temp.path().join("non-empty");
        fs::create_dir_all(&non_empty).unwrap();
        fs::write(non_empty.join("keep.txt"), b"keep").unwrap();
        assert_eq!(remove_dir_if_empty(&non_empty), Ok(false));
        assert!(non_empty.join("keep.txt").exists());

        let target = temp.path().join("target");
        fs::create_dir_all(&target).unwrap();
        fs::write(target.join("keep.txt"), b"keep").unwrap();
        let link = temp.path().join("link");
        create_junction(&link, &target);
        assert_eq!(remove_dir_if_empty(&link), Ok(false));
        assert!(link.exists());
        assert!(target.join("keep.txt").exists());
    }

    #[test]
    fn ensure_no_reparse_accepts_normal_paths_and_missing_tails() {
        let temp = TempDir::new("reparse-ok");
        let root = temp.path().join("root");
        fs::create_dir_all(root.join("deep")).unwrap();

        assert_eq!(ensure_no_reparse(&root), Ok(()));
        assert_eq!(ensure_no_reparse(&root.join("deep")), Ok(()));
        assert_eq!(
            ensure_no_reparse(&root.join("missing").join("tail")),
            Ok(())
        );
    }

    #[test]
    fn ensure_no_reparse_rejects_link_components() {
        let temp = TempDir::new("reparse-link");
        let target = temp.path().join("target");
        fs::create_dir_all(target.join("deep")).unwrap();
        let link = temp.path().join("link");
        create_junction(&link, &target);
        let root = temp.path().join("root");
        fs::create_dir_all(root.join("nested")).unwrap();
        create_junction(&root.join("nested").join("link"), &target);

        assert!(ensure_no_reparse(&link).is_err());
        assert!(ensure_no_reparse(&link.join("missing")).is_err());
        assert!(ensure_no_reparse(&link.join("deep")).is_err());
        assert!(ensure_no_reparse(&root.join("nested").join("link").join("deep")).is_err());
    }
}
