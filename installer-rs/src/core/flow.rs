use std::cell::Cell;
use std::collections::BTreeSet;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use crate::cli::{parse_cli_path, split_option};
use crate::constants::{APP_EXE_NAME, UNINSTALL_EXE_NAME};
use crate::core::install_fs::{self, RemovePlan};
use crate::core::install_path;
use crate::core::manifest;
use crate::core::payload::{self, PayloadMember, MISSING_PAYLOAD_ERROR};
use crate::core::process;
use crate::core::registry::RegistryTarget;
use crate::core::shell;
use crate::core::shortcut;
use crate::elevation::quote_path_arg;
use crate::progress::{self, Progress};

const BYTES_PER_MB: f64 = 1024.0 * 1024.0;
const POST_FILE_PHASE_ERROR: &str =
    "程序文件已更新，但注册表或快捷方式写入失败，可能影响「应用和功能」与快捷方式，请重新运行安装程序或手动检查。";
const ROLLBACK_SUCCESS_ERROR: &str =
    "程序文件已恢复原状，注册表与快捷方式未改动，可重新运行安装程序重试。";
const ROLLBACK_PROGRESS_MESSAGE: &str = "正在恢复原安装...";
const CONFLICT_HEADER: &str = "安装路径中存在与取色卡程序文件冲突的其他文件或目录，无法安装：";
const MANIFEST_MISSING_NOTE: &str = "未找到安装清单，无法判断这些文件的归属";
const STAGING_PREFIX: &str = ".color-card-staging-";
const STAGING_CREATE_ATTEMPTS: u32 = 8;
const STAGING_VERIFY_ERROR: &str = "程序文件解压校验失败，请重新下载安装程序";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SpaceReport {
    pub required: Option<u64>,
    pub available: Option<u64>,
}

impl SpaceReport {
    pub fn text(&self) -> String {
        format!(
            "所需空间：{}    可用空间：{}",
            format_mb(self.required),
            format_mb(self.available)
        )
    }
}

pub fn format_mb(bytes: Option<u64>) -> String {
    match bytes {
        Some(bytes) => format!("{:.1} MB", bytes as f64 / BYTES_PER_MB),
        None => "-- MB".to_string(),
    }
}

/// 每个非空文件按目标磁盘簇大小向上取整占用空间；簇大小无效时返回 None。
pub fn allocated_bytes(file_sizes: &[u64], cluster: u64) -> Option<u64> {
    if cluster == 0 {
        return None;
    }
    let mut total = 0u64;
    for &size in file_sizes {
        if size == 0 {
            continue;
        }
        total = total.saturating_add(size.div_ceil(cluster).saturating_mul(cluster));
    }
    Some(total)
}

pub fn space_report(install_path: &Path, file_sizes: Option<&[u64]>) -> SpaceReport {
    let available = shell::free_space_bytes(install_path);
    let required = file_sizes.and_then(|sizes| {
        shell::cluster_size_bytes(install_path).and_then(|cluster| allocated_bytes(sizes, cluster))
    });
    SpaceReport {
        required,
        available,
    }
}

pub fn ensure_space_available(install_path: &Path, file_sizes: Option<&[u64]>) -> Result<(), String> {
    let report = space_report(install_path, file_sizes);
    ensure_space_bytes(report.required, report.available)
}

pub fn ensure_space_bytes(required: Option<u64>, available: Option<u64>) -> Result<(), String> {
    match (required, available) {
        (Some(required), Some(available)) if available < required => Err(format!(
            "磁盘空间不足：需要 {}，可用 {}",
            format_mb(Some(required)),
            format_mb(Some(available))
        )),
        _ => Ok(()),
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct InstallOptions {
    pub install_path: PathBuf,
    pub desktop_shortcut: bool,
    pub start_menu_shortcut: bool,
}

pub struct InstallContext<'a> {
    pub registry: RegistryTarget,
    pub exe_name: String,
    pub payload: &'a [u8],
    pub version: String,
    pub desktop_dir: PathBuf,
    pub start_menu_programs_dir: PathBuf,
}

impl<'a> InstallContext<'a> {
    pub fn production(payload: &'a [u8]) -> Result<Self, String> {
        Ok(Self {
            registry: RegistryTarget::production(),
            exe_name: APP_EXE_NAME.to_string(),
            payload,
            version: env!("CC_DISPLAY_VERSION").to_string(),
            desktop_dir: shell::desktop_dir()?,
            start_menu_programs_dir: shell::start_menu_programs_dir()?,
        })
    }
}

#[derive(Debug, PartialEq, Eq)]
pub struct ElevatedInstallArgs {
    pub install_path: PathBuf,
    pub desktop_shortcut: bool,
    pub start_menu_shortcut: bool,
    pub progress_file: PathBuf,
}

pub fn run_install(
    options: &InstallOptions,
    context: &InstallContext<'_>,
    sink: &dyn Fn(Progress),
) -> Result<(), String> {
    sink(Progress::new("close", 0, "正在准备..."));
    let install_dir = options.install_path.as_path();
    if let Err(error) = install_path::verify_resolved_dir(install_dir) {
        return fail(sink, 0, &error);
    }
    if let Err(error) = ensure_install_space(install_dir, context.payload) {
        return fail(sink, 0, &error);
    }

    if install_dir.exists() {
        process::kill_app_processes(install_dir, &context.exe_name);
    }

    let members = match validate_payload(context.payload) {
        Ok(members) => members,
        Err(error) => return fail(sink, 0, &error),
    };
    let (old_plan, manifest_missing) = load_old_plan(install_dir);
    let (staging, size_kb) = stage_and_replace_files(
        install_dir,
        context.payload,
        &members,
        &old_plan,
        manifest_missing,
        sink,
    )?;
    commit_registry_and_shortcuts(
        options,
        context,
        install_dir,
        &staging,
        size_kb,
        sink,
    )?;

    let _ = install_fs::prune_empty_dirs(install_dir, &old_plan);
    cleanup_staging(&staging);
    sink(Progress::done("done", 100, "完成！"));
    Ok(())
}

fn stage_and_replace_files(
    install_dir: &Path,
    payload: &[u8],
    members: &[PayloadMember],
    old_plan: &RemovePlan,
    manifest_missing: bool,
    sink: &dyn Fn(Progress),
) -> Result<(PathBuf, u32), String> {
    let staging = match create_staging_dir(install_dir) {
        Ok(staging) => staging,
        Err(error) => return Err(report_error(sink, 0, &error)),
    };
    let last_percent = Cell::new(0u32);
    if let Err(error) = prepare_staging(
        payload,
        &staging,
        install_dir,
        members,
        old_plan,
        sink,
        &last_percent,
    ) {
        cleanup_staging(&staging);
        return Err(report_error(sink, last_percent.get(), &error));
    }
    let size_kb = install_fs::calculate_size_kb(&staging);
    let percent = last_percent.get();
    if let Err(error) = run_file_phase(
        install_dir,
        &staging,
        members,
        old_plan,
        manifest_missing,
        sink,
        percent,
    ) {
        return Err(report_error(sink, percent, &error));
    }
    Ok((staging, size_kb))
}

fn commit_registry_and_shortcuts(
    options: &InstallOptions,
    context: &InstallContext<'_>,
    install_dir: &Path,
    staging: &Path,
    size_kb: u32,
    sink: &dyn Fn(Progress),
) -> Result<(), String> {
    sink(Progress::new("registry", 80, "正在写入注册表..."));
    if let Err(error) = write_registry_entries(context, install_dir, size_kb) {
        cleanup_staging(staging);
        progress::append_error_log(&format!("注册表写入失败：{error}"));
        return fail(sink, 80, POST_FILE_PHASE_ERROR);
    }

    sink(Progress::new("shortcut", 90, "正在创建快捷方式..."));
    if let Err(error) = create_shortcuts(options, context, install_dir) {
        cleanup_staging(staging);
        progress::append_error_log(&format!("快捷方式创建失败：{error}"));
        return fail(sink, 90, POST_FILE_PHASE_ERROR);
    }
    Ok(())
}

fn ensure_install_space(install_dir: &Path, payload: &[u8]) -> Result<(), String> {
    let file_sizes = payload::payload_file_sizes(payload);
    ensure_space_available(install_dir, file_sizes.as_deref())
}

fn validate_payload(payload: &[u8]) -> Result<Vec<PayloadMember>, String> {
    let members = payload::payload_members(payload)?;
    for required in [APP_EXE_NAME, UNINSTALL_EXE_NAME] {
        if !members.iter().any(|member| member.relative == required) {
            return Err(MISSING_PAYLOAD_ERROR.to_string());
        }
    }
    Ok(members)
}

fn load_old_plan(install_dir: &Path) -> (RemovePlan, bool) {
    match manifest::read_manifest(install_dir) {
        Some(manifest) => (install_fs::plan_from_manifest(install_dir, &manifest), false),
        None => (install_fs::plan_from_markers(install_dir), true),
    }
}

fn write_registry_entries(
    context: &InstallContext<'_>,
    install_dir: &Path,
    size_kb: u32,
) -> Result<(), String> {
    context
        .registry
        .write_install_info(install_dir, &context.version)
        .and_then(|()| {
            context
                .registry
                .write_uninstall_entry(install_dir, size_kb, &context.version)
        })
}

fn create_shortcuts(
    options: &InstallOptions,
    context: &InstallContext<'_>,
    install_dir: &Path,
) -> Result<(), String> {
    let exe_path = install_dir.join(&context.exe_name);
    let uninstall_exe = install_dir.join(UNINSTALL_EXE_NAME);
    if options.desktop_shortcut {
        shortcut::create_desktop_shortcut(&context.desktop_dir, &exe_path)?;
    }
    if options.start_menu_shortcut {
        shortcut::create_start_menu_shortcut(&context.start_menu_programs_dir, &exe_path)?;
    }
    shortcut::create_uninstall_shortcut(&context.start_menu_programs_dir, &uninstall_exe)
}

pub fn create_staging_dir(install_dir: &Path) -> Result<PathBuf, String> {
    if let Some(parent) = install_dir.parent() {
        match create_staging_with(parent, staging_name) {
            Ok(staging) => return Ok(staging),
            Err(StagingError::Rejected(error)) => return Err(error),
            Err(StagingError::Unavailable) => {}
        }
    }
    match create_staging_with(&std::env::temp_dir(), staging_name) {
        Ok(staging) => Ok(staging),
        Err(StagingError::Rejected(error)) => Err(error),
        Err(StagingError::Unavailable) => Err("无法创建临时目录".to_string()),
    }
}

fn staging_name() -> String {
    format!("{STAGING_PREFIX}{}", crate::core::unique_suffix("staging"))
}

enum StagingError {
    Rejected(String),
    Unavailable,
}

fn create_staging_with<F>(parent: &Path, mut next_name: F) -> Result<PathBuf, StagingError>
where
    F: FnMut() -> String,
{
    for _ in 0..STAGING_CREATE_ATTEMPTS {
        let candidate = parent.join(next_name());
        match fs::create_dir(&candidate) {
            Ok(()) => {
                if let Err(error) = install_fs::ensure_no_reparse(&candidate) {
                    let _ = fs::remove_dir(&candidate);
                    return Err(StagingError::Rejected(error));
                }
                return Ok(candidate);
            }
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
            Err(_) => return Err(StagingError::Unavailable),
        }
    }
    Err(StagingError::Unavailable)
}

fn prepare_staging(
    payload: &[u8],
    staging: &Path,
    install_dir: &Path,
    members: &[PayloadMember],
    old_plan: &RemovePlan,
    sink: &dyn Fn(Progress),
    last_percent: &Cell<u32>,
) -> Result<(), String> {
    check_staging_space(staging, install_dir, members, old_plan)?;
    payload::extract_payload_checked(
        payload,
        staging,
        &|percent, message| {
            let mapped = percent * 4 / 5;
            last_percent.set(mapped);
            sink(Progress::new("extract", mapped, message));
        },
        &|target| install_fs::ensure_no_reparse(target),
    )?;
    verify_staging(staging, members)
}

fn check_staging_space(
    staging: &Path,
    install_dir: &Path,
    members: &[PayloadMember],
    old_plan: &RemovePlan,
) -> Result<(), String> {
    if shell::same_volume(staging, install_dir) {
        return Ok(());
    }
    let Some(cluster) = shell::cluster_size_bytes(staging) else {
        return Ok(());
    };
    let member_sizes: Vec<u64> = members.iter().map(|member| member.size).collect();
    let new_bytes = allocated_bytes(&member_sizes, cluster);
    let backup_bytes = allocated_bytes(&backup_sizes(install_dir, old_plan), cluster);
    let required = match (new_bytes, backup_bytes) {
        (Some(new_bytes), Some(backup_bytes)) => Some(new_bytes.saturating_add(backup_bytes)),
        _ => None,
    };
    ensure_space_bytes(required, shell::free_space_bytes(staging))
}

fn backup_sizes(install_dir: &Path, old_plan: &RemovePlan) -> Vec<u64> {
    let mut sizes: Vec<u64> = old_plan
        .files
        .iter()
        .filter_map(|path| fs::metadata(path).ok())
        .map(|metadata| metadata.len())
        .collect();
    if let Ok(metadata) = fs::metadata(manifest::manifest_path(install_dir)) {
        if metadata.is_file() {
            sizes.push(metadata.len());
        }
    }
    sizes
}

pub fn verify_staging(staging: &Path, members: &[PayloadMember]) -> Result<(), String> {
    install_fs::ensure_no_reparse(staging)?;
    let mut files = Vec::new();
    collect_staging_files(staging, &mut files)?;
    if files.len() != members.len() {
        return Err(STAGING_VERIFY_ERROR.to_string());
    }
    for member in members {
        let target = payload::join_relative(staging, &member.relative);
        install_fs::ensure_no_reparse(&target)?;
        let metadata = fs::metadata(&target).map_err(|_| STAGING_VERIFY_ERROR.to_string())?;
        if !metadata.is_file() {
            return Err(STAGING_VERIFY_ERROR.to_string());
        }
    }
    for required in [APP_EXE_NAME, UNINSTALL_EXE_NAME] {
        let path = staging.join(required);
        install_fs::ensure_no_reparse(&path)?;
        fs::File::open(&path).map_err(|_| STAGING_VERIFY_ERROR.to_string())?;
    }
    Ok(())
}

fn collect_staging_files(dir: &Path, out: &mut Vec<PathBuf>) -> Result<(), String> {
    let entries =
        fs::read_dir(dir).map_err(|error| format!("读取解压目录失败：{error}"))?;
    for entry in entries {
        let entry = entry.map_err(|error| format!("读取解压目录失败：{error}"))?;
        let path = entry.path();
        let file_type = entry
            .file_type()
            .map_err(|error| format!("读取解压目录失败：{error}"))?;
        if file_type.is_symlink() {
            return Err(format!(
                "解压目录包含目录联接或符号链接：{}",
                path.display()
            ));
        }
        if file_type.is_dir() {
            collect_staging_files(&path, out)?;
        } else if file_type.is_file() {
            out.push(path);
        }
    }
    Ok(())
}

fn cleanup_staging(staging: &Path) {
    if install_fs::ensure_no_reparse(staging).is_err() {
        progress::append_error_log(&format!("跳过清理临时目录：{}", staging.display()));
        return;
    }
    match fs::remove_dir_all(staging) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => progress::append_error_log(&format!(
            "清理临时目录失败 {}：{error}",
            staging.display()
        )),
    }
}

fn run_file_phase(
    install_dir: &Path,
    staging: &Path,
    members: &[PayloadMember],
    old_plan: &RemovePlan,
    manifest_missing: bool,
    sink: &dyn Fn(Progress),
    percent: u32,
) -> Result<(), String> {
    let mut txn = FileTxn::new(install_dir, staging, members, old_plan);
    if let Err(error) = txn.preflight() {
        return abort_before_writes(txn, error);
    }
    if let Err(error) = txn.ensure_install_dir() {
        return abort_file_phase(txn, sink, percent, error);
    }
    let conflicts = txn.detect_conflicts();
    if !conflicts.is_empty() {
        let message = format_conflict_error(&conflicts, manifest_missing);
        return abort_before_writes(txn, message);
    }
    if let Err(error) = txn.move_old_files() {
        return abort_file_phase(txn, sink, percent, error);
    }
    if let Err(error) = txn.move_new_files() {
        return abort_file_phase(txn, sink, percent, error);
    }
    if let Err(error) = txn.write_new_manifest() {
        return abort_file_phase(txn, sink, percent, error);
    }
    Ok(())
}

struct FileTxn<'a> {
    install_dir: &'a Path,
    staging: &'a Path,
    backup_dir: PathBuf,
    members: &'a [PayloadMember],
    old_plan: &'a RemovePlan,
    created_dirs: Vec<PathBuf>,
    moved_old: Vec<(PathBuf, PathBuf)>,
    written_new: Vec<PathBuf>,
}

impl<'a> FileTxn<'a> {
    fn new(
        install_dir: &'a Path,
        staging: &'a Path,
        members: &'a [PayloadMember],
        old_plan: &'a RemovePlan,
    ) -> Self {
        Self {
            install_dir,
            staging,
            backup_dir: staging.join("backup"),
            members,
            old_plan,
            created_dirs: Vec::new(),
            moved_old: Vec::new(),
            written_new: Vec::new(),
        }
    }

    fn preflight(&self) -> Result<(), String> {
        install_path::verify_resolved_dir(self.install_dir)?;
        install_fs::ensure_no_reparse(&manifest::manifest_path(self.install_dir))?;
        install_fs::ensure_no_reparse(self.staging)?;
        for file in &self.old_plan.files {
            install_fs::ensure_no_reparse(file)?;
        }
        for member in self.members {
            let target = payload::join_relative(self.install_dir, &member.relative);
            install_fs::ensure_no_reparse(&target)?;
            let source = payload::join_relative(self.staging, &member.relative);
            install_fs::ensure_no_reparse(&source)?;
        }
        Ok(())
    }

    fn ensure_install_dir(&mut self) -> Result<(), String> {
        match fs::metadata(self.install_dir) {
            Ok(metadata) if metadata.is_dir() => Ok(()),
            Ok(_) => Err(format!("目标路径不是目录：{}", self.install_dir.display())),
            Err(error) if error.kind() == io::ErrorKind::NotFound => {
                install_fs::ensure_no_reparse(self.install_dir)?;
                for dir in missing_directories(self.install_dir) {
                    install_fs::ensure_no_reparse(&dir)?;
                    fs::create_dir(&dir).map_err(|error| {
                        format!("创建安装目录失败 {}：{error}", dir.display())
                    })?;
                    self.created_dirs.push(dir);
                }
                Ok(())
            }
            Err(error) => Err(format!("无法访问安装目录：{error}")),
        }
    }

    fn detect_conflicts(&self) -> Vec<String> {
        let old_files: BTreeSet<String> = self
            .old_plan
            .files
            .iter()
            .map(|path| shell::normalize_path_for_compare(path))
            .collect();
        let mut conflicts = Vec::new();
        for member in self.members {
            let target = payload::join_relative(self.install_dir, &member.relative);
            match fs::metadata(&target) {
                Ok(metadata) if metadata.is_dir() => {
                    push_unique(&mut conflicts, target.display().to_string());
                }
                Ok(_) if !old_files.contains(&shell::normalize_path_for_compare(&target)) => {
                    push_unique(&mut conflicts, target.display().to_string());
                }
                _ => {}
            }
            self.collect_parent_conflicts(&target, &mut conflicts);
        }
        conflicts
    }

    fn collect_parent_conflicts(&self, target: &Path, conflicts: &mut Vec<String>) {
        let mut current = target.parent();
        while let Some(parent) = current {
            if parent == self.install_dir {
                break;
            }
            match fs::metadata(parent) {
                Ok(metadata) if !metadata.is_dir() => {
                    push_unique(conflicts, parent.display().to_string());
                }
                _ => {}
            }
            current = parent.parent();
        }
    }

    fn move_old_files(&mut self) -> Result<(), String> {
        install_fs::ensure_no_reparse(&self.backup_dir)?;
        fs::create_dir(&self.backup_dir)
            .map_err(|error| format!("创建备份目录失败：{error}"))?;
        let manifest_target = manifest::manifest_path(self.install_dir);
        if manifest_target.is_file() {
            self.move_old_entry(&manifest_target)?;
        }
        let files = self.old_plan.files.clone();
        for file in files {
            if file.is_file() {
                self.move_old_entry(&file)?;
            }
        }
        Ok(())
    }

    fn move_old_entry(&mut self, source: &Path) -> Result<(), String> {
        let relative = source
            .strip_prefix(self.install_dir)
            .map_err(|_| format!("无法定位旧文件：{}", source.display()))?;
        let backup = self.backup_dir.join(relative);
        install_fs::ensure_no_reparse(source)?;
        install_fs::ensure_no_reparse(&backup)?;
        move_file(source, &backup)?;
        self.moved_old.push((source.to_path_buf(), backup));
        Ok(())
    }

    fn move_new_files(&mut self) -> Result<(), String> {
        let members = self.members.to_vec();
        for member in members {
            let target = payload::join_relative(self.install_dir, &member.relative);
            install_fs::ensure_no_reparse(&target)?;
            self.ensure_parent_dirs(&target)?;
            install_fs::ensure_no_reparse(&target)?;
            let source = payload::join_relative(self.staging, &member.relative);
            install_fs::ensure_no_reparse(&source)?;
            move_file(&source, &target)?;
            self.written_new.push(target);
        }
        Ok(())
    }

    fn ensure_parent_dirs(&mut self, target: &Path) -> Result<(), String> {
        let Some(parent) = target.parent() else {
            return Ok(());
        };
        let Ok(relative) = parent.strip_prefix(self.install_dir) else {
            return Ok(());
        };
        let mut current = self.install_dir.to_path_buf();
        for component in relative.components() {
            current.push(component);
            match fs::metadata(&current) {
                Ok(metadata) if metadata.is_dir() => {}
                Ok(_) => return Err(format!("目标路径不是目录：{}", current.display())),
                Err(error) if error.kind() == io::ErrorKind::NotFound => {
                    fs::create_dir(&current).map_err(|error| {
                        format!("创建目录失败 {}：{error}", current.display())
                    })?;
                    self.created_dirs.push(current.clone());
                }
                Err(error) => {
                    return Err(format!("无法访问目录 {}：{error}", current.display()));
                }
            }
        }
        Ok(())
    }

    fn write_new_manifest(&mut self) -> Result<(), String> {
        let target = manifest::manifest_path(self.install_dir);
        install_fs::ensure_no_reparse(&target)?;
        let new_manifest = manifest::manifest_from_members(self.members);
        if let Err(error) = manifest::write_manifest(self.install_dir, &new_manifest) {
            if target.is_file() {
                self.written_new.push(target);
            }
            return Err(error);
        }
        self.written_new.push(target);
        Ok(())
    }

    fn rollback(&mut self) -> Vec<String> {
        let mut unrestored = Vec::new();
        let written = std::mem::take(&mut self.written_new);
        for path in written.into_iter().rev() {
            if let Err(reason) = remove_rollback_file(&path) {
                unrestored.push(reason);
            }
        }
        let moved = std::mem::take(&mut self.moved_old);
        for (original, backup) in moved.into_iter().rev() {
            if let Err(reason) = restore_rollback_file(&backup, &original) {
                unrestored.push(reason);
            }
        }
        let dirs = std::mem::take(&mut self.created_dirs);
        for dir in dirs.into_iter().rev() {
            if let Err(reason) = remove_rollback_dir(&dir) {
                unrestored.push(reason);
            }
        }
        unrestored
    }
}

fn missing_directories(path: &Path) -> Vec<PathBuf> {
    let mut missing = Vec::new();
    let mut current = path.to_path_buf();
    while !current.exists() {
        missing.push(current.clone());
        let Some(parent) = current.parent() else {
            break;
        };
        if parent == current {
            break;
        }
        current = parent.to_path_buf();
    }
    missing.into_iter().rev().collect()
}

fn push_unique(conflicts: &mut Vec<String>, value: String) {
    if !conflicts.contains(&value) {
        conflicts.push(value);
    }
}

fn format_conflict_error(conflicts: &[String], manifest_missing: bool) -> String {
    let mut header = CONFLICT_HEADER.to_string();
    if manifest_missing {
        header.push_str(MANIFEST_MISSING_NOTE);
        header.push('。');
    }
    std::iter::once(header)
        .chain(conflicts.iter().cloned())
        .collect::<Vec<_>>()
        .join("\n")
}

fn move_file(source: &Path, dest: &Path) -> Result<(), String> {
    if let Some(parent) = dest.parent() {
        fs::create_dir_all(parent)
            .map_err(|error| format!("创建目录失败 {}：{error}", parent.display()))?;
    }
    if shell::same_volume(source, dest) {
        return fs::rename(source, dest)
            .map_err(|error| format!("移动文件失败 {}：{error}", source.display()));
    }
    if let Err(error) = fs::copy(source, dest) {
        let _ = fs::remove_file(dest);
        return Err(format!("复制文件失败 {}：{error}", source.display()));
    }
    if let Err(error) = fs::remove_file(source) {
        let _ = fs::remove_file(dest);
        return Err(format!("移除旧文件失败 {}：{error}", source.display()));
    }
    Ok(())
}

fn remove_rollback_file(path: &Path) -> Result<(), String> {
    if let Err(error) = install_fs::ensure_no_reparse(path) {
        return Err(format!("{}（{error}）", path.display()));
    }
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(format!("{}（删除失败：{error}）", path.display())),
    }
}

fn restore_rollback_file(backup: &Path, original: &Path) -> Result<(), String> {
    install_fs::ensure_no_reparse(original)
        .and_then(|()| install_fs::ensure_no_reparse(backup))
        .map_err(|error| format!("{}（{error}）", original.display()))?;
    if !backup.exists() {
        return Err(format!(
            "{}（备份文件缺失：{}）",
            original.display(),
            backup.display()
        ));
    }
    move_file(backup, original)
        .map_err(|error| format!("{}（恢复失败：{error}）", original.display()))
}

fn remove_rollback_dir(dir: &Path) -> Result<(), String> {
    if let Err(error) = install_fs::ensure_no_reparse(dir) {
        return Err(format!("{}（{error}）", dir.display()));
    }
    match fs::remove_dir(dir) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::DirectoryNotEmpty => Ok(()),
        Err(error) => Err(format!("{}（删除目录失败：{error}）", dir.display())),
    }
}

fn rollback_failure_message(unrestored: &[String], staging: &Path) -> String {
    let header = format!(
        "安装失败，以下项目未能恢复（备份保留在 {}）：",
        staging.display()
    );
    std::iter::once(header)
        .chain(unrestored.iter().cloned())
        .collect::<Vec<_>>()
        .join("\n")
}

fn abort_before_writes(mut txn: FileTxn<'_>, error: String) -> Result<(), String> {
    let unrestored = txn.rollback();
    if !unrestored.is_empty() {
        let message = rollback_failure_message(&unrestored, txn.staging);
        progress::append_error_log(&format!("回滚失败：{message}"));
        return Err(message);
    }
    cleanup_staging(txn.staging);
    Err(error)
}

fn abort_file_phase(
    mut txn: FileTxn<'_>,
    sink: &dyn Fn(Progress),
    percent: u32,
    error: String,
) -> Result<(), String> {
    sink(Progress::new("rollback", percent, ROLLBACK_PROGRESS_MESSAGE));
    let unrestored = txn.rollback();
    if !unrestored.is_empty() {
        let message = rollback_failure_message(&unrestored, txn.staging);
        progress::append_error_log(&format!("回滚失败：{message}"));
        return Err(message);
    }
    cleanup_staging(txn.staging);
    progress::append_error_log(&format!("文件阶段失败，已回滚：{error}"));
    Err(ROLLBACK_SUCCESS_ERROR.to_string())
}

pub fn build_elevated_install_args(
    install_path: &Path,
    desktop_shortcut: bool,
    start_menu_shortcut: bool,
    progress_file: &Path,
) -> Result<String, String> {
    let mut parts = vec![
        "--elevated-install".to_string(),
        format!("--install-path={}", quote_path_arg(install_path)?),
    ];
    if desktop_shortcut {
        parts.push("--desktop-shortcut".to_string());
    }
    if start_menu_shortcut {
        parts.push("--start-menu-shortcut".to_string());
    }
    parts.push(format!(
        "--progress-file={}",
        quote_path_arg(progress_file)?
    ));
    Ok(parts.join(" "))
}

pub fn parse_elevated_install_args(args: &[String]) -> Result<ElevatedInstallArgs, String> {
    let mut elevated = false;
    let mut desktop_shortcut = false;
    let mut start_menu_shortcut = false;
    let mut install_path = None;
    let mut progress_file = None;

    for arg in args {
        match arg.as_str() {
            "--elevated-install" => elevated = true,
            "--desktop-shortcut" => desktop_shortcut = true,
            "--start-menu-shortcut" => start_menu_shortcut = true,
            _ => {
                let Some((key, value)) = split_option(arg) else {
                    return Err(format!("未知参数: {arg}"));
                };
                match key {
                    "install-path" => {
                        let path = parse_cli_path(value, "安装路径")?;
                        shell::validate_install_dir_reason(&path)?;
                        install_path = Some(path);
                    }
                    "progress-file" => {
                        progress_file = Some(parse_cli_path(value, "进度文件路径")?);
                    }
                    _ => return Err(format!("未知参数: {arg}")),
                }
            }
        }
    }

    if !elevated {
        return Err("缺少 --elevated-install".to_string());
    }
    Ok(ElevatedInstallArgs {
        install_path: install_path.ok_or_else(|| "缺少 --install-path".to_string())?,
        desktop_shortcut,
        start_menu_shortcut,
        progress_file: progress_file.ok_or_else(|| "缺少 --progress-file".to_string())?,
    })
}

pub fn run_elevated_install_worker(args: &[String], payload: &[u8]) -> i32 {
    let parsed = match parse_elevated_install_args(args) {
        Ok(parsed) => parsed,
        Err(error) => {
            progress::append_error_log(&format!("安装 worker 参数解析失败: {error}"));
            return 1;
        }
    };
    let progress_file = parsed.progress_file;
    let sink = |update: Progress| {
        if let Err(error) = progress::write_progress(&progress_file, &update) {
            progress::append_error_log(&format!("写入进度文件失败: {error}"));
        }
    };
    let context = match InstallContext::production(payload) {
        Ok(context) => context,
        Err(error) => {
            sink(Progress::error(0, error.clone()));
            progress::append_error_log(&format!("初始化安装环境失败: {error}"));
            return 1;
        }
    };
    let options = InstallOptions {
        install_path: parsed.install_path,
        desktop_shortcut: parsed.desktop_shortcut,
        start_menu_shortcut: parsed.start_menu_shortcut,
    };
    match run_install(&options, &context, &sink) {
        Ok(()) => 0,
        Err(error) => {
            progress::append_error_log(&format!("安装失败: {error}"));
            1
        }
    }
}

fn fail(sink: &dyn Fn(Progress), percent: u32, reason: &str) -> Result<(), String> {
    Err(report_error(sink, percent, reason))
}

fn report_error(sink: &dyn Fn(Progress), percent: u32, reason: &str) -> String {
    sink(Progress::error(percent, reason));
    reason.to_string()
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;
    use std::fs::{self, OpenOptions};
    use std::os::windows::fs::OpenOptionsExt;
    use std::process::{Child, Command, Stdio};
    use std::time::{Duration, Instant};

    use super::*;
    use crate::core::manifest::{Manifest, ManifestEntry};
    use crate::core::process::app_processes;
    use crate::core::test_util::{create_junction, fixture_bytes, TempDir, TestRegistry};
    use winreg::enums::HKEY_CURRENT_USER;
    use winreg::RegKey;

    const VALID_PAYLOAD: &str = "payload_valid_with_uninstall_lzma.zip";

    struct FlowFixture {
        temp: TempDir,
        registry: TestRegistry,
        desktop: PathBuf,
        programs: PathBuf,
    }

    impl FlowFixture {
        fn new(prefix: &str) -> Self {
            let temp = TempDir::new(prefix);
            let desktop = temp.path().join("Desktop");
            let programs = temp.path().join("Programs");
            Self {
                temp,
                registry: TestRegistry::new(),
                desktop,
                programs,
            }
        }

        fn install_dir(&self) -> PathBuf {
            self.temp.path().join("install")
        }

        fn context<'a>(&self, payload: &'a [u8], version: &str) -> InstallContext<'a> {
            InstallContext {
                registry: self.registry.target(),
                exe_name: APP_EXE_NAME.to_string(),
                payload,
                version: version.to_string(),
                desktop_dir: self.desktop.clone(),
                start_menu_programs_dir: self.programs.clone(),
            }
        }
    }

    fn run_with_events(
        options: &InstallOptions,
        context: &InstallContext<'_>,
    ) -> (Result<(), String>, Vec<Progress>) {
        let events = RefCell::new(Vec::new());
        let result = run_install(options, context, &|progress| {
            events.borrow_mut().push(progress);
        });
        (result, events.into_inner())
    }

    fn full_options(install_dir: &Path) -> InstallOptions {
        InstallOptions {
            install_path: install_dir.to_path_buf(),
            desktop_shortcut: true,
            start_menu_shortcut: true,
        }
    }

    fn write_manifest_entries(dir: &Path, relatives: &[&str]) {
        let manifest = Manifest {
            entries: relatives
                .iter()
                .map(|relative| ManifestEntry {
                    relative: relative.to_string(),
                })
                .collect(),
        };
        manifest::write_manifest(dir, &manifest).unwrap();
    }

    fn staging_dirs_in(dir: &Path) -> Vec<PathBuf> {
        let Ok(entries) = fs::read_dir(dir) else {
            return Vec::new();
        };
        entries
            .flatten()
            .map(|entry| entry.path())
            .filter(|path| {
                path.file_name()
                    .map(|name| name.to_string_lossy().starts_with(STAGING_PREFIX))
                    .unwrap_or(false)
            })
            .collect()
    }

    fn payload_member(index: usize, relative: &str, size: u64) -> PayloadMember {
        PayloadMember {
            index,
            relative: relative.to_string(),
            size,
        }
    }

    #[test]
    fn space_allocation_matches_cluster_rounding() {
        assert_eq!(allocated_bytes(&[0, 1, 4095, 4096, 4097], 4096), Some(20480));
        assert_eq!(allocated_bytes(&[0], 4096), Some(0));
        assert_eq!(allocated_bytes(&[1], 0), None);
        let empty: [u64; 0] = [];
        assert_eq!(allocated_bytes(&empty, 4096), Some(0));
    }

    #[test]
    fn space_report_formats_decimal_mb_and_unknown_values() {
        let one_mb = 1024 * 1024;
        assert_eq!(format_mb(Some(one_mb)), "1.0 MB");
        assert_eq!(format_mb(None), "-- MB");
        assert_eq!(
            SpaceReport {
                required: Some(one_mb),
                available: Some(2 * one_mb),
            }
            .text(),
            "所需空间：1.0 MB    可用空间：2.0 MB"
        );
        assert_eq!(
            SpaceReport {
                required: None,
                available: Some(one_mb),
            }
            .text(),
            "所需空间：-- MB    可用空间：1.0 MB"
        );
    }

    #[test]
    fn space_check_compares_bytes_and_skips_when_unknown() {
        let one_mb = 1024 * 1024;
        assert_eq!(ensure_space_bytes(Some(one_mb), Some(one_mb)), Ok(()));
        assert_eq!(
            ensure_space_bytes(Some(2 * one_mb), Some(one_mb)),
            Err("磁盘空间不足：需要 2.0 MB，可用 1.0 MB".to_string())
        );
        assert_eq!(ensure_space_bytes(None, Some(0)), Ok(()));
        assert_eq!(ensure_space_bytes(Some(one_mb), None), Ok(()));

        let temp = TempDir::new("flow-space-ok");
        assert_eq!(ensure_space_available(temp.path(), None), Ok(()));
        assert_eq!(
            ensure_space_available(temp.path(), Some(&[1024 * 1024])),
            Ok(())
        );
    }

    #[test]
    fn full_install_extracts_payload_writes_registry_and_shortcuts() {
        let fixture = FlowFixture::new("flow-install-ok");
        let install_dir = fixture.install_dir();
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "9.9.9");

        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        result.unwrap();

        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"fake-app-exe-bytes".repeat(64)
        );
        assert_eq!(
            fs::read_to_string(install_dir.join("sub").join("data.txt")).unwrap(),
            "嵌套文件"
        );
        assert_eq!(
            fs::read(install_dir.join(UNINSTALL_EXE_NAME)).unwrap(),
            b"fake-uninstall-exe"
        );
        assert!(!install_dir.join(".portable").exists());
        assert!(!install_dir.join("app").exists());
        let manifest = manifest::read_manifest(&install_dir).unwrap();
        let mut relatives: Vec<String> = manifest
            .entries
            .into_iter()
            .map(|entry| entry.relative)
            .collect();
        relatives.sort();
        assert_eq!(
            relatives,
            vec![
                APP_EXE_NAME.to_string(),
                "sub/data.txt".to_string(),
                "sub/deep/empty.bin".to_string(),
                UNINSTALL_EXE_NAME.to_string(),
            ]
        );

        assert!(fixture.desktop.join("取色卡.lnk").exists());
        assert!(fixture.programs.join("取色卡").join("取色卡.lnk").exists());
        assert!(fixture.programs.join("取色卡").join("卸载.lnk").exists());

        let registry = fixture.registry.target();
        assert_eq!(registry.get_install_path(), Some(install_dir.clone()));
        let uninstall_key_path = format!(r"{}\{}", registry.uninstall_key, registry.app_id);
        let key = RegKey::predef(HKEY_CURRENT_USER)
            .open_subkey(&uninstall_key_path)
            .unwrap();
        let version: String = key.get_value("DisplayVersion").unwrap();
        assert_eq!(version, "9.9.9");
        let uninstall_string: String = key.get_value("UninstallString").unwrap();
        assert_eq!(
            uninstall_string,
            format!("\"{}\"", install_dir.join(UNINSTALL_EXE_NAME).display())
        );
        let size_kb: u32 = key.get_value("EstimatedSize").unwrap();
        assert!(size_kb > 0);
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());

        assert!(events
            .windows(2)
            .all(|pair| pair[0].percent <= pair[1].percent));
        assert_eq!(events[0].step, "close");
        assert_eq!(events[0].percent, 0);
        assert_eq!(events[0].message, "正在准备...");
        assert!(events
            .iter()
            .any(|event| event.step == "registry" && event.percent == 80));
        assert!(events
            .iter()
            .any(|event| event.step == "shortcut" && event.percent == 90));
        let last = events.last().unwrap();
        assert_eq!(last.step, "done");
        assert_eq!(last.percent, 100);
        assert!(last.done);
        assert_eq!(last.error, None);
        assert_eq!(last.message, "完成！");
    }

    #[test]
    fn install_creates_missing_parent_directories() {
        let fixture = FlowFixture::new("flow-install-nested");
        let install_dir = fixture.temp.path().join("missing-parent").join("install");
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "1.0.0");

        let (result, _) = run_with_events(&full_options(&install_dir), &context);
        result.unwrap();

        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"fake-app-exe-bytes".repeat(64)
        );
        assert!(install_dir.join(manifest::MANIFEST_FILE_NAME).is_file());
        assert_eq!(
            fixture.registry.target().get_install_path(),
            Some(install_dir)
        );
    }

    #[test]
    fn update_removes_old_plan_files_and_preserves_user_files() {
        let fixture = FlowFixture::new("flow-install-update");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(install_dir.join("old")).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        fs::write(install_dir.join("old.txt"), b"old").unwrap();
        fs::write(install_dir.join("old").join("nested.txt"), b"old").unwrap();
        fs::write(install_dir.join("user.txt"), b"keep").unwrap();
        write_manifest_entries(&install_dir, &[APP_EXE_NAME, "old.txt", "old/nested.txt"]);
        let user_config = fixture.temp.path().join(".color_card");
        fs::create_dir_all(&user_config).unwrap();
        fs::write(user_config.join("config.toml"), b"keep").unwrap();
        fixture
            .registry
            .target()
            .write_install_info(&install_dir, "0.9.0")
            .unwrap();

        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "2.0.0");
        let (result, _) = run_with_events(&full_options(&install_dir), &context);
        result.unwrap();

        assert!(!install_dir.join("old.txt").exists());
        assert!(!install_dir.join("old").exists());
        assert_eq!(
            fs::read_to_string(install_dir.join("user.txt")).unwrap(),
            "keep"
        );
        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"fake-app-exe-bytes".repeat(64)
        );
        assert_eq!(
            fs::read_to_string(user_config.join("config.toml")).unwrap(),
            "keep"
        );
        let registry = fixture.registry.target();
        let key = RegKey::predef(HKEY_CURRENT_USER)
            .open_subkey(&registry.software_key)
            .unwrap();
        let version: String = key.get_value("Version").unwrap();
        assert_eq!(version, "2.0.0");
        assert!(fixture.desktop.join("取色卡.lnk").exists());
        assert!(fixture.programs.join("取色卡").join("取色卡.lnk").exists());
        assert!(fixture.programs.join("取色卡").join("卸载.lnk").exists());
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
    }

    #[test]
    fn running_app_process_is_closed_before_replacing_files() {
        let fixture = FlowFixture::new("flow-install-running");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(&install_dir).unwrap();
        let exe_copy = install_dir.join(APP_EXE_NAME);
        fs::copy(std::env::current_exe().unwrap(), &exe_copy).unwrap();
        let mut child = Command::new(&exe_copy)
            .args([
                "--exact",
                "core::process::tests::sleep_helper",
                "--nocapture",
            ])
            .env("CC_TEST_SLEEP_HELPER", "1")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let pid = child.id();
        wait_until_matched(&install_dir, &mut child, pid);

        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "1.0.0");
        let (result, _) = run_with_events(&full_options(&install_dir), &context);
        result.unwrap();

        let status = wait_child_exit(&mut child);
        assert!(!status.success());
        assert!(!app_processes(&install_dir, APP_EXE_NAME).contains(&pid));
        assert_eq!(
            fs::read(install_dir.join("Color Card.exe")).unwrap(),
            b"fake-app-exe-bytes".repeat(64)
        );
    }

    #[test]
    fn rule_creates_subdir_for_foreign_directory_and_worker_rejects_foreign_target() {
        let fixture = FlowFixture::new("flow-install-guard");
        let selected = fixture.install_dir();
        fs::create_dir_all(&selected).unwrap();
        fs::write(selected.join("user.txt"), b"keep").unwrap();
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "1.0.0");

        let plan = install_path::resolve_install_path(&selected.to_string_lossy()).unwrap();
        assert_eq!(
            plan,
            install_path::PathPlan::CreateSubdir(selected.join("取色卡"))
        );

        let (result, _) = run_with_events(&full_options(&selected), &context);
        assert_eq!(result, Err("目标目录包含非取色卡文件，无法安装".to_string()));
        assert_eq!(
            fs::read_to_string(selected.join("user.txt")).unwrap(),
            "keep"
        );
        assert_eq!(fixture.registry.target().get_install_path(), None);
        assert!(!fixture.desktop.join("取色卡.lnk").exists());

        let subdir = plan.path().to_path_buf();
        let (result, _) = run_with_events(&full_options(&subdir), &context);
        result.unwrap();
        assert_eq!(
            fs::read_to_string(selected.join("user.txt")).unwrap(),
            "keep"
        );
        assert_eq!(
            fs::read(subdir.join(APP_EXE_NAME)).unwrap(),
            b"fake-app-exe-bytes".repeat(64)
        );
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
    }

    #[test]
    fn registered_directory_without_marker_uses_rule_and_worker_rejects_foreign_target() {
        let fixture = FlowFixture::new("flow-install-guard-registered");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(&install_dir).unwrap();
        fs::write(install_dir.join("user.txt"), b"keep").unwrap();
        fixture
            .registry
            .target()
            .write_install_info(&install_dir, "1.0.0")
            .unwrap();
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "2.0.0");

        let plan = install_path::resolve_install_path(&install_dir.to_string_lossy()).unwrap();
        assert_eq!(
            plan,
            install_path::PathPlan::CreateSubdir(install_dir.join("取色卡"))
        );
        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        assert!(result.is_err());
        assert_eq!(
            fs::read_to_string(install_dir.join("user.txt")).unwrap(),
            "keep"
        );
        assert!(!install_dir.join(APP_EXE_NAME).exists());
        assert_eq!(
            fixture.registry.target().get_installed_version(),
            Some("1.0.0".to_string())
        );
        assert_eq!(events.last().unwrap().step, "error");
    }

    #[test]
    fn shortcut_flags_control_recreation_during_update() {
        let fixture = FlowFixture::new("flow-update-shortcut-flags");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(&install_dir).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "2.0.0");
        let options = InstallOptions {
            install_path: install_dir,
            desktop_shortcut: false,
            start_menu_shortcut: false,
        };

        let (result, _) = run_with_events(&options, &context);
        result.unwrap();
        assert!(!fixture.desktop.join("取色卡.lnk").exists());
        assert!(!fixture.programs.join("取色卡").join("取色卡.lnk").exists());
        assert!(fixture.programs.join("取色卡").join("卸载.lnk").exists());
    }

    #[test]
    fn missing_payload_fails_before_clearing_existing_install() {
        let fixture = FlowFixture::new("flow-install-no-payload");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(&install_dir).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        fs::write(install_dir.join("keep.txt"), b"keep").unwrap();
        let payload: Vec<u8> = Vec::new();
        let context = fixture.context(&payload, "1.0.0");

        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        assert_eq!(result, Err(MISSING_PAYLOAD_ERROR.to_string()));
        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"old-exe"
        );
        assert_eq!(
            fs::read_to_string(install_dir.join("keep.txt")).unwrap(),
            "keep"
        );
        assert_eq!(
            events.last().unwrap().error,
            Some(MISSING_PAYLOAD_ERROR.to_string())
        );
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
    }

    #[test]
    fn payload_missing_required_files_or_corrupt_is_rejected_without_changes() {
        let cases: [(&str, Vec<u8>, &str); 2] = [
            (
                "missing-uninstall",
                fixture_bytes("payload_valid_lzma.zip"),
                MISSING_PAYLOAD_ERROR,
            ),
            (
                "corrupt",
                b"not a zip archive".to_vec(),
                "程序文件解压失败",
            ),
        ];
        for (name, payload, expected) in cases {
            let fixture = FlowFixture::new(&format!("flow-payload-{name}"));
            let install_dir = fixture.install_dir();
            fs::create_dir_all(&install_dir).unwrap();
            fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
            fs::write(install_dir.join("keep.txt"), b"keep").unwrap();
            let context = fixture.context(&payload, "1.0.0");

            let (result, events) = run_with_events(&full_options(&install_dir), &context);
            assert_eq!(result, Err(expected.to_string()), "{name}");
            assert_eq!(
                fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
                b"old-exe"
            );
            assert_eq!(
                fs::read_to_string(install_dir.join("keep.txt")).unwrap(),
                "keep"
            );
            assert!(staging_dirs_in(fixture.temp.path()).is_empty());
            assert_eq!(fixture.registry.target().get_install_path(), None);
            assert!(!fixture.desktop.join("取色卡.lnk").exists());
            assert_eq!(events.last().unwrap().error, Some(expected.to_string()));
        }
    }

    #[test]
    fn staging_verify_failure_leaves_install_dir_untouched() {
        let fixture = FlowFixture::new("flow-staging-verify");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(&install_dir).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        fs::write(install_dir.join("keep.txt"), b"keep").unwrap();
        let payload = fixture_bytes("payload_duplicate_members_lzma.zip");
        let context = fixture.context(&payload, "1.0.0");

        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        assert_eq!(result, Err(STAGING_VERIFY_ERROR.to_string()));
        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"old-exe"
        );
        assert_eq!(
            fs::read_to_string(install_dir.join("keep.txt")).unwrap(),
            "keep"
        );
        assert!(!install_dir.join("sub").exists());
        assert!(!install_dir.join(UNINSTALL_EXE_NAME).exists());
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
        assert_eq!(fixture.registry.target().get_install_path(), None);
        assert_eq!(
            events.last().unwrap().error,
            Some(STAGING_VERIFY_ERROR.to_string())
        );
    }

    #[test]
    fn file_phase_failure_rolls_back_locked_old_file() {
        let fixture = FlowFixture::new("flow-install-locked");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(&install_dir).unwrap();
        let locked = install_dir.join(APP_EXE_NAME);
        fs::write(&locked, b"lock me").unwrap();
        fs::write(install_dir.join("user.txt"), b"keep").unwrap();
        let handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&locked)
            .unwrap();
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "1.0.0");

        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        drop(handle);

        assert_eq!(result, Err(ROLLBACK_SUCCESS_ERROR.to_string()));
        assert_eq!(fs::read(&locked).unwrap(), b"lock me");
        assert_eq!(
            fs::read_to_string(install_dir.join("user.txt")).unwrap(),
            "keep"
        );
        assert!(!install_dir.join(UNINSTALL_EXE_NAME).exists());
        assert_eq!(fixture.registry.target().get_install_path(), None);
        assert!(!fixture.desktop.join("取色卡.lnk").exists());
        assert!(events.iter().any(|event| {
            event.step == "rollback" && event.message == ROLLBACK_PROGRESS_MESSAGE
        }));
        assert_eq!(
            events.last().unwrap().error,
            Some(ROLLBACK_SUCCESS_ERROR.to_string())
        );
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
    }

    #[test]
    fn file_phase_failure_restores_old_manifest() {
        let fixture = FlowFixture::new("flow-rollback-manifest");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(&install_dir).unwrap();
        let locked = install_dir.join(APP_EXE_NAME);
        fs::write(&locked, b"old-exe").unwrap();
        fs::write(install_dir.join("old.txt"), b"old").unwrap();
        write_manifest_entries(&install_dir, &[APP_EXE_NAME, "old.txt"]);
        let original_manifest = fs::read(manifest::manifest_path(&install_dir)).unwrap();
        let handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&locked)
            .unwrap();
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "2.0.0");

        let (result, _) = run_with_events(&full_options(&install_dir), &context);
        drop(handle);

        assert_eq!(result, Err(ROLLBACK_SUCCESS_ERROR.to_string()));
        assert_eq!(
            fs::read(manifest::manifest_path(&install_dir)).unwrap(),
            original_manifest
        );
        assert_eq!(fs::read(&locked).unwrap(), b"old-exe");
        assert_eq!(
            fs::read_to_string(install_dir.join("old.txt")).unwrap(),
            "old"
        );
        assert_eq!(fixture.registry.target().get_install_path(), None);
        assert!(!fixture.desktop.join("取色卡.lnk").exists());
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
    }

    #[test]
    fn write_manifest_failure_rolls_back_new_files() {
        let fixture = FlowFixture::new("flow-manifest-fail");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(install_dir.join(manifest::MANIFEST_FILE_NAME)).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "1.0.0");

        let (result, events) = run_with_events(&full_options(&install_dir), &context);

        assert_eq!(result, Err(ROLLBACK_SUCCESS_ERROR.to_string()));
        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"old-exe"
        );
        assert!(!install_dir.join("sub").exists());
        assert!(!install_dir.join(UNINSTALL_EXE_NAME).exists());
        assert!(install_dir.join(manifest::MANIFEST_FILE_NAME).is_dir());
        assert_eq!(fixture.registry.target().get_install_path(), None);
        assert!(!fixture.desktop.join("取色卡.lnk").exists());
        assert!(events
            .iter()
            .any(|event| event.step == "rollback"));
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
    }

    #[test]
    fn conflict_with_foreign_same_name_file_aborts_without_writes() {
        let fixture = FlowFixture::new("flow-conflict-file");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(install_dir.join("sub")).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        fs::write(install_dir.join("sub").join("data.txt"), b"user-data").unwrap();
        write_manifest_entries(&install_dir, &[APP_EXE_NAME]);
        let old_manifest = fs::read(manifest::manifest_path(&install_dir)).unwrap();
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "2.0.0");

        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        let error = result.unwrap_err();
        let conflict_path = install_dir.join("sub").join("data.txt").display().to_string();

        assert!(error.contains(&conflict_path), "{error}");
        assert!(!error.contains(MANIFEST_MISSING_NOTE), "{error}");
        assert_ne!(error, ROLLBACK_SUCCESS_ERROR);
        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"old-exe"
        );
        assert_eq!(
            fs::read_to_string(install_dir.join("sub").join("data.txt")).unwrap(),
            "user-data"
        );
        assert_eq!(
            fs::read(manifest::manifest_path(&install_dir)).unwrap(),
            old_manifest
        );
        assert_eq!(fixture.registry.target().get_install_path(), None);
        assert!(!fixture.desktop.join("取色卡.lnk").exists());
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
        assert_eq!(events.last().unwrap().error.as_deref(), Some(error.as_str()));
    }

    #[test]
    fn conflict_with_incompatible_file_type_aborts_without_writes() {
        let payload = fixture_bytes(VALID_PAYLOAD);

        let fixture = FlowFixture::new("flow-conflict-type-dir");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(&install_dir).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        fs::write(install_dir.join("sub"), b"user-file").unwrap();
        write_manifest_entries(&install_dir, &[APP_EXE_NAME]);
        let context = fixture.context(&payload, "2.0.0");
        let (result, _) = run_with_events(&full_options(&install_dir), &context);
        let error = result.unwrap_err();
        assert!(
            error.contains(&install_dir.join("sub").display().to_string()),
            "{error}"
        );
        assert_eq!(
            fs::read_to_string(install_dir.join("sub")).unwrap(),
            "user-file"
        );
        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"old-exe"
        );
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());

        let fixture = FlowFixture::new("flow-conflict-type-file");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(install_dir.join("sub").join("data.txt")).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        write_manifest_entries(&install_dir, &[APP_EXE_NAME]);
        let context = fixture.context(&payload, "2.0.0");
        let (result, _) = run_with_events(&full_options(&install_dir), &context);
        let error = result.unwrap_err();
        assert!(
            error.contains(
                &install_dir
                    .join("sub")
                    .join("data.txt")
                    .display()
                    .to_string()
            ),
            "{error}"
        );
        assert!(install_dir.join("sub").join("data.txt").is_dir());
        assert_eq!(fixture.registry.target().get_install_path(), None);
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
    }

    #[test]
    fn conflict_with_invalid_manifest_includes_ownership_note() {
        let fixture = FlowFixture::new("flow-conflict-note");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(install_dir.join("sub")).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        fs::write(install_dir.join("sub").join("data.txt"), b"user-data").unwrap();
        fs::write(manifest::manifest_path(&install_dir), b"not json").unwrap();
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "2.0.0");

        let (result, _) = run_with_events(&full_options(&install_dir), &context);
        let error = result.unwrap_err();

        assert!(
            error.contains(
                &install_dir
                    .join("sub")
                    .join("data.txt")
                    .display()
                    .to_string()
            ),
            "{error}"
        );
        assert!(error.contains(MANIFEST_MISSING_NOTE), "{error}");
        assert_eq!(
            fs::read_to_string(install_dir.join("sub").join("data.txt")).unwrap(),
            "user-data"
        );
        assert_eq!(
            fs::read(manifest::manifest_path(&install_dir)).unwrap(),
            b"not json"
        );
        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"old-exe"
        );
    }

    #[test]
    fn upgrade_with_missing_or_invalid_manifest_keeps_non_marker_files() {
        for invalid in [false, true] {
            let prefix = if invalid {
                "flow-upgrade-invalid-manifest"
            } else {
                "flow-upgrade-no-manifest"
            };
            let fixture = FlowFixture::new(prefix);
            let install_dir = fixture.install_dir();
            fs::create_dir_all(&install_dir).unwrap();
            fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
            fs::write(install_dir.join("other.txt"), b"other").unwrap();
            fs::write(install_dir.join("keep.txt"), b"keep").unwrap();
            if invalid {
                fs::write(manifest::manifest_path(&install_dir), b"broken").unwrap();
            }
            let payload = fixture_bytes(VALID_PAYLOAD);
            let context = fixture.context(&payload, "2.0.0");

            let (result, _) = run_with_events(&full_options(&install_dir), &context);
            result.unwrap();

            assert_eq!(
                fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
                b"fake-app-exe-bytes".repeat(64)
            );
            assert_eq!(
                fs::read_to_string(install_dir.join("other.txt")).unwrap(),
                "other"
            );
            assert_eq!(
                fs::read_to_string(install_dir.join("keep.txt")).unwrap(),
                "keep"
            );
            assert!(install_dir.join(UNINSTALL_EXE_NAME).is_file());
            let manifest = manifest::read_manifest(&install_dir).unwrap();
            let mut relatives: Vec<String> = manifest
                .entries
                .into_iter()
                .map(|entry| entry.relative)
                .collect();
            relatives.sort();
            assert_eq!(
                relatives,
                vec![
                    APP_EXE_NAME.to_string(),
                    "sub/data.txt".to_string(),
                    "sub/deep/empty.bin".to_string(),
                    UNINSTALL_EXE_NAME.to_string(),
                ]
            );
            assert_eq!(
                fixture.registry.target().get_install_path(),
                Some(install_dir.clone())
            );
            assert!(staging_dirs_in(fixture.temp.path()).is_empty());
        }
    }

    #[test]
    fn registry_write_failure_stops_before_shortcuts() {
        let fixture = FlowFixture::new("flow-install-registry-fail");
        let install_dir = fixture.install_dir();
        let payload = fixture_bytes(VALID_PAYLOAD);
        let mut context = fixture.context(&payload, "1.0.0");
        let invalid_key = format!(r"Software\{}", "x".repeat(300));
        context.registry = RegistryTarget {
            root: RegKey::predef(HKEY_CURRENT_USER),
            software_key: invalid_key.clone(),
            uninstall_key: invalid_key,
            app_id: "{TEST-APP-ID}".to_string(),
        };

        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        assert_eq!(result, Err(POST_FILE_PHASE_ERROR.to_string()));
        assert_ne!(POST_FILE_PHASE_ERROR, ROLLBACK_SUCCESS_ERROR);
        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"fake-app-exe-bytes".repeat(64)
        );
        assert!(install_dir.join(manifest::MANIFEST_FILE_NAME).is_file());
        assert!(install_dir.join(UNINSTALL_EXE_NAME).is_file());
        assert!(!fixture.desktop.join("取色卡.lnk").exists());
        assert!(!fixture.programs.join("取色卡").exists());
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
        let last = events.last().unwrap();
        assert_eq!(last.step, "error");
        assert_eq!(last.percent, 80);
        assert_eq!(last.error, Some(POST_FILE_PHASE_ERROR.to_string()));
    }

    #[test]
    fn shortcut_failure_stops_after_registry_step() {
        let fixture = FlowFixture::new("flow-install-shortcut-fail");
        let install_dir = fixture.install_dir();
        let blocking = fixture.temp.path().join("desktop-file");
        fs::write(&blocking, b"block").unwrap();
        let payload = fixture_bytes(VALID_PAYLOAD);
        let mut context = fixture.context(&payload, "1.0.0");
        context.desktop_dir = blocking;

        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        assert_eq!(result, Err(POST_FILE_PHASE_ERROR.to_string()));
        assert_ne!(POST_FILE_PHASE_ERROR, ROLLBACK_SUCCESS_ERROR);
        assert_eq!(
            fixture.registry.target().get_install_path(),
            Some(install_dir.clone())
        );
        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"fake-app-exe-bytes".repeat(64)
        );
        assert!(install_dir.join(manifest::MANIFEST_FILE_NAME).is_file());
        assert!(!fixture.programs.join("取色卡").exists());
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
        let last = events.last().unwrap();
        assert_eq!(last.step, "error");
        assert_eq!(last.percent, 90);
    }

    #[test]
    fn rollback_failure_keeps_staging_and_reports_unrestored_items() {
        let temp = TempDir::new("flow-rollback-fail");
        let install_dir = temp.path().join("install");
        let staging = temp.path().join("staging");
        let backup_dir = staging.join("backup");
        fs::create_dir_all(&install_dir).unwrap();
        fs::create_dir_all(&backup_dir).unwrap();
        let locked_new = install_dir.join(APP_EXE_NAME);
        fs::write(&locked_new, b"new").unwrap();
        let backup_file = backup_dir.join("old-blocked");
        fs::write(&backup_file, b"old").unwrap();
        let blocked_original = install_dir.join("old-blocked");
        fs::create_dir_all(&blocked_original).unwrap();
        let handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&locked_new)
            .unwrap();
        let members = Vec::new();
        let old_plan = RemovePlan::default();
        let mut txn = FileTxn::new(&install_dir, &staging, &members, &old_plan);
        txn.written_new.push(locked_new.clone());
        txn.moved_old
            .push((blocked_original.clone(), backup_file.clone()));
        let events = RefCell::new(Vec::new());

        let result = abort_file_phase(
            txn,
            &|progress| events.borrow_mut().push(progress),
            80,
            "boom".to_string(),
        );
        let message = result.unwrap_err();
        drop(handle);

        assert!(
            message.contains(&locked_new.display().to_string()),
            "{message}"
        );
        assert!(
            message.contains(&staging.display().to_string()),
            "{message}"
        );
        assert!(!message.contains("程序文件已恢复原状"), "{message}");
        assert!(staging.exists());
        assert!(backup_file.exists());
        assert!(events
            .borrow()
            .iter()
            .any(|event| event.step == "rollback"));
    }

    #[test]
    fn reparse_old_plan_file_rejected_before_moving_anything() {
        let fixture = FlowFixture::new("flow-reparse-old-plan");
        let install_dir = fixture.install_dir();
        let external = fixture.temp.path().join("external");
        fs::create_dir_all(&install_dir).unwrap();
        fs::create_dir_all(&external).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        fs::write(install_dir.join("old.txt"), b"old").unwrap();
        fs::write(external.join("data.txt"), b"external-data").unwrap();
        create_junction(&install_dir.join("sub"), &external);
        write_manifest_entries(&install_dir, &[APP_EXE_NAME, "old.txt", "sub/data.txt"]);
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "2.0.0");

        let (result, _) = run_with_events(&full_options(&install_dir), &context);
        let error = result.unwrap_err();

        assert!(error.contains("目录联接或符号链接"), "{error}");
        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"old-exe"
        );
        assert_eq!(
            fs::read_to_string(install_dir.join("old.txt")).unwrap(),
            "old"
        );
        assert_eq!(
            fs::read_to_string(external.join("data.txt")).unwrap(),
            "external-data"
        );
        assert_eq!(fixture.registry.target().get_install_path(), None);
        assert!(!fixture.desktop.join("取色卡.lnk").exists());
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
    }

    #[test]
    fn reparse_manifest_path_rejected_before_moving_anything() {
        let fixture = FlowFixture::new("flow-reparse-manifest");
        let install_dir = fixture.install_dir();
        let external = fixture.temp.path().join("external-manifest");
        fs::create_dir_all(&install_dir).unwrap();
        fs::create_dir_all(&external).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        fs::write(external.join("keep.txt"), b"keep").unwrap();
        create_junction(&manifest::manifest_path(&install_dir), &external);
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "2.0.0");

        let (result, _) = run_with_events(&full_options(&install_dir), &context);
        let error = result.unwrap_err();

        assert!(error.contains("目录联接或符号链接"), "{error}");
        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"old-exe"
        );
        assert_eq!(
            fs::read_to_string(external.join("keep.txt")).unwrap(),
            "keep"
        );
        assert_eq!(fs::read_dir(&external).unwrap().count(), 1);
        assert_eq!(fixture.registry.target().get_install_path(), None);
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
    }

    #[test]
    fn reparse_payload_target_rejected_before_moving_or_writing() {
        let fixture = FlowFixture::new("flow-reparse-target");
        let install_dir = fixture.install_dir();
        let external = fixture.temp.path().join("external-target");
        fs::create_dir_all(&install_dir).unwrap();
        fs::create_dir_all(&external).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        fs::write(external.join("inside.txt"), b"inside").unwrap();
        create_junction(&install_dir.join("sub"), &external);
        write_manifest_entries(&install_dir, &[APP_EXE_NAME]);
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "2.0.0");

        let (result, _) = run_with_events(&full_options(&install_dir), &context);
        let error = result.unwrap_err();

        assert!(error.contains("目录联接或符号链接"), "{error}");
        assert_eq!(
            fs::read(install_dir.join(APP_EXE_NAME)).unwrap(),
            b"old-exe"
        );
        assert_eq!(
            fs::read_to_string(external.join("inside.txt")).unwrap(),
            "inside"
        );
        assert!(!external.join("data.txt").exists());
        assert_eq!(fixture.registry.target().get_install_path(), None);
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
    }

    #[test]
    fn run_install_rejects_linked_install_dir_before_changes() {
        let fixture = FlowFixture::new("flow-reparse-install-dir");
        let real = fixture.temp.path().join("real-install");
        fs::create_dir_all(&real).unwrap();
        fs::write(real.join(APP_EXE_NAME), b"old-exe").unwrap();
        let link = fixture.temp.path().join("install-link");
        create_junction(&link, &real);
        let payload = fixture_bytes(VALID_PAYLOAD);
        let context = fixture.context(&payload, "1.0.0");

        let (result, events) = run_with_events(&full_options(&link), &context);
        let error = result.unwrap_err();

        assert!(error.contains("目录联接或符号链接"), "{error}");
        assert_eq!(events[0].step, "close");
        let last = events.last().unwrap();
        assert_eq!(last.step, "error");
        assert_eq!(last.percent, 0);
        assert_eq!(fs::read(real.join(APP_EXE_NAME)).unwrap(), b"old-exe");
        assert_eq!(fixture.registry.target().get_install_path(), None);
        assert!(!fixture.desktop.join("取色卡.lnk").exists());
        assert!(staging_dirs_in(fixture.temp.path()).is_empty());
    }

    #[test]
    fn preflight_rejects_linked_staging_source() {
        let temp = TempDir::new("flow-preflight-staging-link");
        let install_dir = temp.path().join("install");
        let staging = temp.path().join("staging");
        let external = temp.path().join("external");
        fs::create_dir_all(&install_dir).unwrap();
        fs::create_dir_all(&staging).unwrap();
        fs::create_dir_all(&external).unwrap();
        create_junction(&staging.join("sub"), &external);
        let members = vec![payload_member(0, "sub/data.txt", 4)];
        let old_plan = RemovePlan::default();
        let txn = FileTxn::new(&install_dir, &staging, &members, &old_plan);

        let error = txn.preflight().unwrap_err();

        assert!(error.contains("目录联接或符号链接"), "{error}");
        assert!(!external.join("data.txt").exists());
    }

    #[test]
    fn create_staging_dir_uses_random_suffix_and_exclusive_dirs() {
        let temp = TempDir::new("staging-create");
        let install_dir = temp.path().join("install");
        let first = create_staging_dir(&install_dir).unwrap();
        let second = create_staging_dir(&install_dir).unwrap();

        assert_ne!(first, second);
        assert_eq!(first.parent(), Some(temp.path()));
        assert_eq!(second.parent(), Some(temp.path()));
        for dir in [&first, &second] {
            let name = dir.file_name().unwrap().to_string_lossy().into_owned();
            assert!(name.starts_with(STAGING_PREFIX), "{name}");
            assert!(name.len() > STAGING_PREFIX.len());
            assert!(dir.is_dir());
        }
        fs::remove_dir_all(&first).unwrap();
        fs::remove_dir_all(&second).unwrap();

        let missing_parent = temp.path().join("missing").join("install");
        let fallback = create_staging_dir(&missing_parent).unwrap();
        assert_eq!(fallback.parent(), Some(std::env::temp_dir().as_path()));
        let _ = fs::remove_dir_all(&fallback);
    }

    #[test]
    fn create_staging_with_retries_occupied_names_without_following_links() {
        let temp = TempDir::new("staging-retry");
        let parent = temp.path().join("parent");
        fs::create_dir(&parent).unwrap();
        let occupied_dir = parent.join("occupied-dir");
        fs::create_dir(&occupied_dir).unwrap();
        let target = temp.path().join("target");
        fs::create_dir(&target).unwrap();
        create_junction(&parent.join("occupied-link"), &target);
        let names = ["occupied-dir", "occupied-link", "fresh-dir"];
        let mut index = 0usize;

        let staging = create_staging_with(&parent, || {
            let name = names[index];
            index += 1;
            name.to_string()
        })
        .ok()
        .unwrap();

        assert_eq!(staging, parent.join("fresh-dir"));
        assert!(staging.is_dir());
        assert!(occupied_dir.is_dir());
        assert_eq!(fs::read_dir(&target).unwrap().count(), 0);
    }

    #[test]
    fn create_staging_dir_rejects_linked_parent() {
        let temp = TempDir::new("staging-link-parent");
        let target = temp.path().join("target");
        fs::create_dir(&target).unwrap();
        let link_parent = temp.path().join("link-parent");
        create_junction(&link_parent, &target);

        assert!(create_staging_dir(&link_parent.join("install")).is_err());
        assert_eq!(fs::read_dir(&target).unwrap().count(), 0);
    }

    #[test]
    fn backup_sizes_include_existing_old_manifest() {
        let temp = TempDir::new("backup-sizes");
        let install_dir = temp.path().join("install");
        fs::create_dir_all(&install_dir).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), vec![0u8; 10]).unwrap();
        fs::write(install_dir.join("user.txt"), vec![0u8; 5]).unwrap();
        write_manifest_entries(&install_dir, &[APP_EXE_NAME]);
        let manifest_len = fs::metadata(manifest::manifest_path(&install_dir))
            .unwrap()
            .len();
        let old_plan = RemovePlan {
            files: vec![install_dir.join(APP_EXE_NAME)],
            total_bytes: 10,
        };

        let sizes = backup_sizes(&install_dir, &old_plan);
        assert!(sizes.contains(&10));
        assert!(sizes.contains(&manifest_len));
        assert!(!sizes.contains(&5));

        fs::remove_file(manifest::manifest_path(&install_dir)).unwrap();
        assert_eq!(backup_sizes(&install_dir, &old_plan), vec![10]);
    }

    #[test]
    fn verify_staging_rejects_count_mismatch_and_missing_required_file() {
        let temp = TempDir::new("verify-staging");
        let staging = temp.path().join("staging");
        fs::create_dir_all(staging.join("sub")).unwrap();
        fs::write(staging.join(APP_EXE_NAME), b"exe").unwrap();
        fs::write(staging.join(UNINSTALL_EXE_NAME), b"uninstaller").unwrap();
        fs::write(staging.join("sub").join("data.txt"), b"data").unwrap();
        let members = vec![
            payload_member(0, APP_EXE_NAME, 3),
            payload_member(1, UNINSTALL_EXE_NAME, 11),
            payload_member(2, "sub/data.txt", 4),
        ];
        assert_eq!(verify_staging(&staging, &members), Ok(()));

        fs::write(staging.join("extra.txt"), b"extra").unwrap();
        assert_eq!(
            verify_staging(&staging, &members),
            Err(STAGING_VERIFY_ERROR.to_string())
        );
        fs::remove_file(staging.join("extra.txt")).unwrap();
        fs::remove_file(staging.join("sub").join("data.txt")).unwrap();
        assert_eq!(
            verify_staging(&staging, &members),
            Err(STAGING_VERIFY_ERROR.to_string())
        );

        let staging2 = temp.path().join("staging2");
        fs::create_dir_all(&staging2).unwrap();
        fs::write(staging2.join(APP_EXE_NAME), b"exe").unwrap();
        fs::write(staging2.join("other.bin"), b"other").unwrap();
        let other_members = vec![
            payload_member(0, APP_EXE_NAME, 3),
            payload_member(1, "other.bin", 5),
        ];
        assert_eq!(
            verify_staging(&staging2, &other_members),
            Err(STAGING_VERIFY_ERROR.to_string())
        );
    }

    #[test]
    fn extract_payload_checked_rejects_linked_target_before_writing_external() {
        let temp = TempDir::new("extract-guarded");
        let staging = temp.path().join("staging");
        let external = temp.path().join("external");
        fs::create_dir_all(&staging).unwrap();
        fs::create_dir_all(&external).unwrap();
        fs::write(external.join("keep.txt"), b"keep").unwrap();
        create_junction(&staging.join("sub"), &external);
        let payload = fixture_bytes(VALID_PAYLOAD);

        let result = payload::extract_payload_checked(
            &payload,
            &staging,
            &|_, _| {},
            &|target| install_fs::ensure_no_reparse(target),
        );

        assert!(result.is_err());
        assert_eq!(
            fs::read_to_string(external.join("keep.txt")).unwrap(),
            "keep"
        );
        assert!(!external.join("data.txt").exists());
        assert!(!external.join("deep").exists());
    }

    #[test]
    fn parse_and_build_elevated_install_args() {
        let args = build_elevated_install_args(
            Path::new(r"C:\Program Files\取色卡\"),
            true,
            true,
            Path::new(r"C:\Temp\progress.json"),
        )
        .unwrap();
        assert_eq!(
            args,
            r#"--elevated-install --install-path="C:\Program Files\取色卡" --desktop-shortcut --start-menu-shortcut --progress-file="C:\Temp\progress.json""#
        );

        let parsed = parse_elevated_install_args(&[
            "--elevated-install".to_string(),
            r#"--install-path="C:\Program Files\取色卡""#.to_string(),
            "--desktop-shortcut".to_string(),
            "--start-menu-shortcut".to_string(),
            r#"--progress-file="C:\Temp\progress.json""#.to_string(),
        ])
        .unwrap();
        assert_eq!(
            parsed.install_path,
            PathBuf::from(r"C:\Program Files\取色卡")
        );
        assert!(parsed.desktop_shortcut);
        assert!(parsed.start_menu_shortcut);
        assert_eq!(
            parsed.progress_file,
            PathBuf::from(r"C:\Temp\progress.json")
        );

        assert!(parse_elevated_install_args(&[
            "--elevated-install".to_string(),
            r"--install-path=C:\Windows\app".to_string(),
            r"--progress-file=C:\Temp\progress.json".to_string(),
        ])
        .is_err());
        assert!(parse_elevated_install_args(&[
            "--elevated-install".to_string(),
            r#"--install-path=C:\bad"dir"#.to_string(),
            r"--progress-file=C:\Temp\progress.json".to_string(),
        ])
        .is_err());
        assert!(parse_elevated_install_args(&[
            "--elevated-install".to_string(),
            r"--install-path=C:\Temp\app".to_string(),
        ])
        .is_err());
        assert!(parse_elevated_install_args(&[
            "--elevated-install".to_string(),
            r"--install-path=C:\Temp\app".to_string(),
            "--bogus".to_string(),
            r"--progress-file=C:\Temp\progress.json".to_string(),
        ])
        .is_err());
    }

    fn wait_until_matched(dir: &Path, child: &mut Child, pid: u32) {
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline {
            if app_processes(dir, APP_EXE_NAME).contains(&pid) {
                return;
            }
            if let Ok(Some(status)) = child.try_wait() {
                panic!("helper exited early: {status:?}");
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        let _ = child.kill();
        let _ = child.wait();
        panic!("未等待到匹配进程 {pid}");
    }

    fn wait_child_exit(child: &mut Child) -> std::process::ExitStatus {
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            match child.try_wait().unwrap() {
                Some(status) => return status,
                None if Instant::now() >= deadline => {
                    let _ = child.kill();
                    let _ = child.wait();
                    panic!("子进程未被终止");
                }
                None => std::thread::sleep(Duration::from_millis(50)),
            }
        }
    }
}
