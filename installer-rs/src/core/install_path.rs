use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use crate::constants::APP_NAME;
use crate::core::install_fs;
use crate::core::shell;

const SUBDIR_CONFLICT_ERROR: &str = "该目录已存在且包含其他文件，请更换安装位置";
const VERIFY_NON_EMPTY_ERROR: &str = "目标目录包含非取色卡文件，无法安装";
const REUSE_EMPTY_TEXT: &str = "卸载时只删除取色卡自己的文件，该目录中的其他文件会保留";
const REUSE_UPDATE_TEXT: &str = "将更新该目录中的取色卡，只替换取色卡自己的文件";

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PathPlan {
    Reuse(PathBuf),
    CreateSubdir(PathBuf),
}

impl PathPlan {
    pub fn path(&self) -> &Path {
        match self {
            PathPlan::Reuse(path) | PathPlan::CreateSubdir(path) => path,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DirState {
    Missing,
    Empty,
    NonEmpty,
}

pub fn dir_state(path: &Path) -> Result<DirState, String> {
    match fs::metadata(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(DirState::Missing),
        Err(error) => Err(format!("无法访问目录 {}：{error}", path.display())),
        Ok(metadata) if !metadata.is_dir() => {
            Err(format!("路径不是目录：{}", path.display()))
        }
        Ok(_) => {
            let mut entries = fs::read_dir(path)
                .map_err(|error| format!("无法读取目录 {}：{error}", path.display()))?;
            if entries.next().is_none() {
                Ok(DirState::Empty)
            } else {
                Ok(DirState::NonEmpty)
            }
        }
    }
}

pub fn resolve_install_path(raw: &str) -> Result<PathPlan, String> {
    let path = shell::normalize_install_dir(raw)?;
    shell::validate_install_dir_reason(&path)?;
    install_fs::ensure_no_reparse(&path)?;
    if install_fs::is_install_marker(&path) {
        return Ok(PathPlan::Reuse(path));
    }
    match dir_state(&path)? {
        DirState::Missing | DirState::Empty => Ok(PathPlan::Reuse(path)),
        DirState::NonEmpty => resolve_subdir(&path),
    }
}

fn resolve_subdir(path: &Path) -> Result<PathPlan, String> {
    let candidate = path.join(APP_NAME);
    install_fs::ensure_no_reparse(&candidate)?;
    match dir_state(&candidate)? {
        DirState::Missing | DirState::Empty => Ok(PathPlan::CreateSubdir(candidate)),
        DirState::NonEmpty if install_fs::is_install_marker(&candidate) => {
            Ok(PathPlan::Reuse(candidate))
        }
        DirState::NonEmpty => Err(SUBDIR_CONFLICT_ERROR.to_string()),
    }
}

pub fn describe_plan(plan: &PathPlan) -> String {
    match plan {
        PathPlan::CreateSubdir(_) => {
            format!("该目录包含其他文件，将在其下新建「{APP_NAME}」文件夹")
        }
        PathPlan::Reuse(path) if install_fs::is_install_marker(path) => {
            REUSE_UPDATE_TEXT.to_string()
        }
        PathPlan::Reuse(_) => REUSE_EMPTY_TEXT.to_string(),
    }
}

/// 只读复核最终安装目录：不存在、空目录或含标记文件放行，其余拒绝。
pub fn verify_resolved_dir(path: &Path) -> Result<(), String> {
    install_fs::ensure_no_reparse(path)?;
    match dir_state(path)? {
        DirState::Missing | DirState::Empty => Ok(()),
        DirState::NonEmpty if install_fs::is_install_marker(path) => Ok(()),
        DirState::NonEmpty => Err(VERIFY_NON_EMPTY_ERROR.to_string()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::constants::UNINSTALL_EXE_NAME;
    use crate::core::test_util::{create_junction, TempDir};

    fn deny_dir_listing(dir: &Path) {
        let status = std::process::Command::new("icacls")
            .arg(dir)
            .args(["/deny", "*S-1-1-0:(R)"])
            .status()
            .expect("启动 icacls 失败");
        assert!(status.success(), "拒绝目录读取权限失败");
    }

    fn restore_dir_listing(dir: &Path) {
        let status = std::process::Command::new("icacls")
            .arg(dir)
            .args(["/remove:d", "*S-1-1-0"])
            .status()
            .expect("启动 icacls 失败");
        assert!(status.success(), "恢复目录读取权限失败");
    }

    #[test]
    fn dir_state_distinguishes_missing_empty_non_empty_non_dir_and_unreadable() {
        let temp = TempDir::new("dir-state");
        assert_eq!(dir_state(&temp.path().join("missing")), Ok(DirState::Missing));

        let empty = temp.path().join("empty");
        fs::create_dir(&empty).unwrap();
        assert_eq!(dir_state(&empty), Ok(DirState::Empty));

        let non_empty = temp.path().join("non-empty");
        fs::create_dir(&non_empty).unwrap();
        fs::write(non_empty.join("file.txt"), b"x").unwrap();
        assert_eq!(dir_state(&non_empty), Ok(DirState::NonEmpty));

        let file = temp.path().join("file.txt");
        fs::write(&file, b"x").unwrap();
        assert!(dir_state(&file).is_err());

        let unreadable = temp.path().join("unreadable");
        fs::create_dir(&unreadable).unwrap();
        deny_dir_listing(&unreadable);
        let state = dir_state(&unreadable);
        restore_dir_listing(&unreadable);
        assert!(state.is_err(), "无法读取目录应返回 Err: {state:?}");
    }

    #[test]
    fn resolve_install_path_handles_missing_empty_and_marker_directories() {
        let temp = TempDir::new("resolve-basic");
        let missing = temp.path().join("missing");
        assert_eq!(
            resolve_install_path(&missing.to_string_lossy()),
            Ok(PathPlan::Reuse(missing.clone()))
        );

        let empty = temp.path().join("empty");
        fs::create_dir(&empty).unwrap();
        assert_eq!(
            resolve_install_path(&empty.to_string_lossy()),
            Ok(PathPlan::Reuse(empty.clone()))
        );

        let installed = temp.path().join("installed");
        fs::create_dir(&installed).unwrap();
        fs::write(installed.join("Color Card.exe"), b"exe").unwrap();
        fs::write(installed.join("user.txt"), b"keep").unwrap();
        assert_eq!(
            resolve_install_path(&installed.to_string_lossy()),
            Ok(PathPlan::Reuse(installed.clone()))
        );

        let uninstall_only = temp.path().join("uninstall-only");
        fs::create_dir(&uninstall_only).unwrap();
        fs::write(uninstall_only.join(UNINSTALL_EXE_NAME), b"uninstaller").unwrap();
        fs::write(uninstall_only.join("user.txt"), b"keep").unwrap();
        assert_eq!(
            resolve_install_path(&uninstall_only.to_string_lossy()),
            Ok(PathPlan::Reuse(uninstall_only))
        );
    }

    #[test]
    fn resolve_install_path_creates_subdir_for_foreign_non_empty_dir() {
        let temp = TempDir::new("resolve-subdir");
        let selected = temp.path().join("selected");
        fs::create_dir(&selected).unwrap();
        fs::write(selected.join("user.txt"), b"keep").unwrap();

        let expected = PathPlan::CreateSubdir(selected.join(APP_NAME));
        assert_eq!(
            resolve_install_path(&selected.to_string_lossy()),
            Ok(expected)
        );

        fs::create_dir(selected.join(APP_NAME)).unwrap();
        assert_eq!(
            resolve_install_path(&selected.to_string_lossy()),
            Ok(PathPlan::CreateSubdir(selected.join(APP_NAME)))
        );
    }

    #[test]
    fn resolve_install_path_reuses_marker_subdir_and_rejects_foreign_subdir() {
        let temp = TempDir::new("resolve-subdir-conflict");
        let selected = temp.path().join("selected");
        fs::create_dir_all(selected.join(APP_NAME)).unwrap();
        fs::write(selected.join("user.txt"), b"keep").unwrap();
        let subdir = selected.join(APP_NAME);
        fs::write(subdir.join("Color Card.exe"), b"exe").unwrap();
        assert_eq!(
            resolve_install_path(&selected.to_string_lossy()),
            Ok(PathPlan::Reuse(subdir.clone()))
        );

        fs::remove_file(subdir.join("Color Card.exe")).unwrap();
        fs::write(subdir.join("other.txt"), b"other").unwrap();
        assert_eq!(
            resolve_install_path(&selected.to_string_lossy()),
            Err(SUBDIR_CONFLICT_ERROR.to_string())
        );
    }

    #[test]
    fn resolve_install_path_rejects_invalid_and_linked_paths() {
        let temp = TempDir::new("resolve-links");
        assert!(resolve_install_path("  ").is_err());
        assert!(resolve_install_path(r"C:\").is_err());
        assert!(resolve_install_path(r"C:\Windows\app").is_err());

        let target = temp.path().join("target");
        fs::create_dir_all(target.join(APP_NAME)).unwrap();
        fs::write(target.join("user.txt"), b"keep").unwrap();
        let link = temp.path().join("link");
        create_junction(&link, &target);
        assert!(resolve_install_path(&link.to_string_lossy()).is_err());

        let nested = temp.path().join("nested");
        fs::create_dir(&nested).unwrap();
        fs::write(nested.join("user.txt"), b"keep").unwrap();
        create_junction(&nested.join(APP_NAME), &target);
        assert!(resolve_install_path(&nested.to_string_lossy()).is_err());

        let parent_link = temp.path().join("parent-link");
        create_junction(&parent_link, &target);
        assert!(resolve_install_path(&parent_link.join("sub").to_string_lossy()).is_err());
    }

    #[test]
    fn describe_plan_matches_each_plan_kind() {
        let temp = TempDir::new("describe-plan");
        let missing = temp.path().join("missing");
        assert_eq!(
            describe_plan(&PathPlan::Reuse(missing)),
            REUSE_EMPTY_TEXT
        );
        let installed = temp.path().join("installed");
        fs::create_dir(&installed).unwrap();
        fs::write(installed.join(UNINSTALL_EXE_NAME), b"uninstaller").unwrap();
        assert_eq!(
            describe_plan(&PathPlan::Reuse(installed)),
            REUSE_UPDATE_TEXT
        );
        assert_eq!(
            describe_plan(&PathPlan::CreateSubdir(temp.path().join(APP_NAME))),
            format!("该目录包含其他文件，将在其下新建「{APP_NAME}」文件夹")
        );
    }

    #[test]
    fn verify_resolved_dir_accepts_missing_empty_and_marker_dirs() {
        let temp = TempDir::new("verify-dir-ok");
        let missing = temp.path().join("missing");
        assert_eq!(verify_resolved_dir(&missing), Ok(()));

        let empty = temp.path().join("empty");
        fs::create_dir(&empty).unwrap();
        assert_eq!(verify_resolved_dir(&empty), Ok(()));

        let installed = temp.path().join("installed");
        fs::create_dir(&installed).unwrap();
        fs::write(installed.join("Color Card.exe"), b"exe").unwrap();
        fs::write(installed.join("user.txt"), b"keep").unwrap();
        assert_eq!(verify_resolved_dir(&installed), Ok(()));
    }

    #[test]
    fn verify_resolved_dir_rejects_foreign_non_dir_unreadable_and_linked_inputs() {
        let temp = TempDir::new("verify-dir-bad");
        let foreign = temp.path().join("foreign");
        fs::create_dir(&foreign).unwrap();
        fs::write(foreign.join("user.txt"), b"keep").unwrap();
        assert_eq!(
            verify_resolved_dir(&foreign),
            Err(VERIFY_NON_EMPTY_ERROR.to_string())
        );

        let file = temp.path().join("file.txt");
        fs::write(&file, b"x").unwrap();
        assert!(verify_resolved_dir(&file).is_err());

        let unreadable = temp.path().join("unreadable");
        fs::create_dir(&unreadable).unwrap();
        deny_dir_listing(&unreadable);
        let result = verify_resolved_dir(&unreadable);
        restore_dir_listing(&unreadable);
        assert!(result.is_err(), "无法读取目录应返回 Err: {result:?}");

        let target = temp.path().join("target");
        fs::create_dir(&target).unwrap();
        let link = temp.path().join("link");
        create_junction(&link, &target);
        assert!(verify_resolved_dir(&link).is_err());
        assert!(verify_resolved_dir(&link.join("missing")).is_err());
    }
}
