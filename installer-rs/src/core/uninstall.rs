use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use crate::cli::{parse_cli_path, split_option};
use crate::constants::{APP_EXE_NAME, UNINSTALL_COPY_PREFIX, UNINSTALL_EXE_NAME};
use crate::core::install_fs::{self, RemovePlan};
use crate::core::manifest;
use crate::core::process;
use crate::core::registry::RegistryTarget;
use crate::core::shell::{self, normalize_path_for_compare};
use crate::core::shortcut;
use crate::elevation::{path_arg_value, quote_path_arg};
use crate::progress::{self, Progress};

const FILES_TIMEOUT: Duration = Duration::from_secs(10);
const FILES_RETRY_INTERVAL: Duration = Duration::from_millis(200);
const NOT_FOUND_ERROR: &str = "未找到取色卡的安装信息";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UninstallOptions {
    pub install_dir: PathBuf,
    pub delete_config: bool,
}

pub struct UninstallContext {
    pub registry: RegistryTarget,
    pub exe_name: String,
    pub desktop_dir: PathBuf,
    pub start_menu_programs_dir: PathBuf,
    pub user_config_dir: PathBuf,
    pub files_timeout: Duration,
    pub files_retry_interval: Duration,
}

impl UninstallContext {
    pub fn production() -> Result<Self, String> {
        Ok(Self {
            registry: RegistryTarget::production(),
            exe_name: APP_EXE_NAME.to_string(),
            desktop_dir: shell::desktop_dir()?,
            start_menu_programs_dir: shell::start_menu_programs_dir()?,
            user_config_dir: shell::user_config_dir()?,
            files_timeout: FILES_TIMEOUT,
            files_retry_interval: FILES_RETRY_INTERVAL,
        })
    }
}

#[derive(Debug, PartialEq, Eq)]
pub struct UninstallWorkerArgs {
    pub install_dir: PathBuf,
    pub delete_config: bool,
    pub progress_file: PathBuf,
}

#[derive(Debug, Default, PartialEq, Eq)]
pub struct UninstallUiArgs {
    pub install_dir: Option<PathBuf>,
}

pub fn plan_uninstall(install_dir: &Path) -> RemovePlan {
    let mut plan = match manifest::read_manifest(install_dir) {
        Some(manifest) => install_fs::plan_from_manifest(install_dir, &manifest),
        None => install_fs::plan_from_markers(install_dir),
    };
    let excluded = [
        normalize_path_for_compare(&install_dir.join(UNINSTALL_EXE_NAME)),
        normalize_path_for_compare(&manifest::manifest_path(install_dir)),
    ];
    let mut total_bytes = 0u64;
    plan.files.retain(|file| {
        let normalized = normalize_path_for_compare(file);
        if excluded.contains(&normalized) {
            return false;
        }
        total_bytes = total_bytes.saturating_add(
            fs::metadata(file).map(|metadata| metadata.len()).unwrap_or(0),
        );
        true
    });
    plan.total_bytes = total_bytes;
    plan
}

pub fn has_valid_manifest(install_dir: &Path) -> bool {
    manifest::read_manifest(install_dir).is_some()
}

pub fn run_uninstall(
    options: &UninstallOptions,
    context: &UninstallContext,
    sink: &dyn Fn(Progress),
) -> Result<(), String> {
    let install_dir = &options.install_dir;
    if install_dir.exists() && !is_installed_dir(install_dir) {
        return fail(sink, 0, NOT_FOUND_ERROR);
    }
    if let Err(error) = install_fs::ensure_no_reparse(install_dir) {
        return fail(sink, 0, &error);
    }

    sink(Progress::new("close", 0, "正在关闭程序..."));
    if install_dir.exists() {
        process::kill_app_processes(install_dir, &context.exe_name);
    }

    // 先删文件：失败时保留快捷方式与注册表入口，避免卸载失败后入口丢失。
    sink(Progress::new("files", 20, "正在删除程序文件..."));
    if install_dir.exists() {
        if let Err(error) = remove_install_files(install_dir, context) {
            return fail(sink, 20, &error);
        }
    }

    let (mut errors, warnings) = remove_shell_integration(options, context, sink);
    if !errors.is_empty() {
        errors.extend(warnings);
        let summary = errors.join("；");
        sink(Progress::error(100, summary.clone()));
        return Err(summary);
    }
    let mut done = Progress::done("done", 100, "卸载完成！");
    done.warnings = warnings;
    sink(done);
    Ok(())
}

fn remove_install_files(
    install_dir: &Path,
    context: &UninstallContext,
) -> Result<(), String> {
    let plan = plan_uninstall(install_dir);
    let outcome = install_fs::remove_planned_files(
        install_dir,
        &plan,
        context.files_timeout,
        context.files_retry_interval,
    );
    if let Some(error) = outcome.error {
        return Err(with_restore_result(install_dir, error));
    }
    if !outcome.failed.is_empty() {
        let message = format!(
            "无法删除 {} 个程序文件，请关闭相关程序后重试",
            outcome.failed.len()
        );
        return Err(with_restore_result(install_dir, message));
    }
    remove_remaining_files(install_dir, &plan)
        .map_err(|error| with_restore_result(install_dir, error))
}

fn remove_shell_integration(
    options: &UninstallOptions,
    context: &UninstallContext,
    sink: &dyn Fn(Progress),
) -> (Vec<String>, Vec<String>) {
    let mut errors = Vec::new();
    let mut warnings = Vec::new();

    sink(Progress::new("shortcut", 40, "正在删除快捷方式..."));
    if let Err(error) = shortcut::remove_desktop_shortcut(&context.desktop_dir) {
        errors.push(error);
    }
    if let Err(error) = shortcut::remove_start_menu_dir(&context.start_menu_programs_dir) {
        errors.push(error);
    }

    sink(Progress::new("registry", 60, "正在删除注册表项..."));
    if let Err(error) = context.registry.remove_install_info() {
        errors.push(format!(
            "删除安装信息失败: {error}，请手动清理注册表项"
        ));
    }
    if let Err(error) = context.registry.remove_uninstall_entry() {
        errors.push(format!(
            "删除卸载条目失败: {error}，请手动清理卸载注册表项"
        ));
    }

    if options.delete_config {
        sink(Progress::new("config", 80, "正在删除用户配置..."));
        if shell::remove_dir_if_exists(&context.user_config_dir).is_err() {
            warnings.push(format!(
                "卸载完成，但用户配置未能删除，请手动删除 {}",
                context.user_config_dir.display()
            ));
        }
    }
    (errors, warnings)
}

fn remove_remaining_files(install_dir: &Path, plan: &RemovePlan) -> Result<(), String> {
    remove_file_if_missing(&manifest::manifest_path(install_dir))?;
    remove_file_if_missing(&install_dir.join(UNINSTALL_EXE_NAME))?;
    install_fs::prune_empty_dirs(install_dir, plan)?;
    install_fs::remove_dir_if_empty(install_dir)?;
    Ok(())
}

fn remove_file_if_missing(path: &Path) -> Result<(), String> {
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(format!("无法删除 {}：{error}", path.display())),
    }
}

fn with_restore_result(install_dir: &Path, error: String) -> String {
    match restore_uninstaller_if_missing(install_dir) {
        Ok(()) => error,
        Err(restore_error) => format!("{error}；{restore_error}"),
    }
}

/// 文件删除部分失败时，若安装目录仍在且 `uninstall.exe` 已被移除，
/// 把当前运行的卸载器副本回拷，保持快捷方式与卸载注册表入口可用。
fn restore_uninstaller_if_missing(install_dir: &Path) -> Result<(), String> {
    let target = install_dir.join(UNINSTALL_EXE_NAME);
    if !install_dir.is_dir() || target.exists() {
        return Ok(());
    }
    let current_exe = std::env::current_exe().map_err(|error| format!("卸载入口恢复失败: {error}"))?;
    fs::copy(&current_exe, &target)
        .map(|_| ())
        .map_err(|error| format!("卸载入口恢复失败（{}）: {error}", target.display()))
}

/// 当前卸载器是否从安装目录内启动：目录内有安装证据，或目录与注册表安装路径一致。
pub fn should_relaunch_from_install_dir(
    self_dir: &Path,
    registered_install_path: Option<&Path>,
) -> bool {
    if has_install_evidence(self_dir) {
        return true;
    }
    registered_install_path.is_some_and(|registered| {
        shell::normalize_path_for_compare(registered)
            == shell::normalize_path_for_compare(self_dir)
    })
}

pub fn detect_install_dir(self_dir: &Path, registry: &RegistryTarget) -> Option<PathBuf> {
    if has_install_evidence(self_dir) {
        Some(self_dir.to_path_buf())
    } else {
        registry.get_install_path()
    }
}

pub fn prepare_temp_copy_and_relaunch(
    current_exe: &Path,
    install_dir: &Path,
    temp_dir: &Path,
) -> Result<PathBuf, String> {
    let args = relaunch_args(install_dir)?;
    let copy_path = temp_dir.join(format!("{UNINSTALL_COPY_PREFIX}{}.exe", std::process::id()));
    fs::copy(current_exe, &copy_path).map_err(|error| format!("复制卸载程序失败: {error}"))?;
    let mut command = std::process::Command::new(&copy_path);
    // 避免副本及其 worker 继承安装目录作为工作目录（Windows 不允许删除进程当前目录）
    command.current_dir(temp_dir);
    command.args(&args);
    if let Err(error) = command.spawn() {
        let _ = fs::remove_file(&copy_path);
        return Err(format!("启动卸载程序失败: {error}"));
    }
    Ok(copy_path)
}

pub fn uninstall_worker_args_vector(
    install_dir: &Path,
    delete_config: bool,
    progress_file: &Path,
) -> Result<Vec<String>, String> {
    let mut parts = vec![
        "--uninstall-worker".to_string(),
        format!("--install-dir={}", quote_path_arg(install_dir)?),
    ];
    if delete_config {
        parts.push("--delete-config".to_string());
    }
    parts.push(format!(
        "--progress-file={}",
        quote_path_arg(progress_file)?
    ));
    Ok(parts)
}

pub fn build_uninstall_worker_args(
    install_dir: &Path,
    delete_config: bool,
    progress_file: &Path,
) -> Result<String, String> {
    Ok(uninstall_worker_args_vector(install_dir, delete_config, progress_file)?.join(" "))
}

pub fn parse_uninstall_ui_args(args: &[String]) -> Result<UninstallUiArgs, String> {
    let mut install_dir = None;
    for arg in args {
        match arg.as_str() {
            "--uninstall-ui" => {}
            _ => {
                let Some((key, value)) = split_option(arg) else {
                    return Err(format!("未知参数: {arg}"));
                };
                if key != "install-dir" {
                    return Err(format!("未知参数: {arg}"));
                }
                let path = parse_cli_path(value, "安装目录")?;
                shell::validate_install_dir_reason(&path)?;
                install_dir = Some(path);
            }
        }
    }
    Ok(UninstallUiArgs { install_dir })
}

pub fn parse_uninstall_worker_args(args: &[String]) -> Result<UninstallWorkerArgs, String> {
    let mut worker = false;
    let mut delete_config = false;
    let mut install_dir = None;
    let mut progress_file = None;

    for arg in args {
        match arg.as_str() {
            "--uninstall-worker" => worker = true,
            "--delete-config" => delete_config = true,
            _ => {
                let Some((key, value)) = split_option(arg) else {
                    return Err(format!("未知参数: {arg}"));
                };
                match key {
                    "install-dir" => {
                        let path = parse_cli_path(value, "安装目录")?;
                        shell::validate_install_dir_reason(&path)?;
                        install_dir = Some(path);
                    }
                    "progress-file" => {
                        progress_file = Some(parse_cli_path(value, "进度文件路径")?);
                    }
                    _ => return Err(format!("未知参数: {arg}")),
                }
            }
        }
    }

    if !worker {
        return Err("缺少 --uninstall-worker".to_string());
    }
    Ok(UninstallWorkerArgs {
        install_dir: install_dir.ok_or_else(|| "缺少 --install-dir".to_string())?,
        delete_config,
        progress_file: progress_file.ok_or_else(|| "缺少 --progress-file".to_string())?,
    })
}

pub fn run_uninstall_worker(args: &[String]) -> i32 {
    let parsed = match parse_uninstall_worker_args(args) {
        Ok(parsed) => parsed,
        Err(error) => {
            progress::append_error_log(&format!("卸载 worker 参数解析失败: {error}"));
            return 1;
        }
    };
    let progress_file = parsed.progress_file;
    let sink = |update: Progress| {
        if let Err(error) = progress::write_progress(&progress_file, &update) {
            progress::append_error_log(&format!("写入进度文件失败: {error}"));
        }
    };
    let context = match UninstallContext::production() {
        Ok(context) => context,
        Err(error) => {
            sink(Progress::error(0, error.clone()));
            progress::append_error_log(&format!("初始化卸载环境失败: {error}"));
            return 1;
        }
    };
    let options = UninstallOptions {
        install_dir: parsed.install_dir,
        delete_config: parsed.delete_config,
    };
    match run_uninstall(&options, &context, &sink) {
        Ok(()) => 0,
        Err(error) => {
            progress::append_error_log(&format!("卸载失败: {error}"));
            1
        }
    }
}

fn has_install_evidence(path: &Path) -> bool {
    path.join(APP_EXE_NAME).exists()
        || path.join(UNINSTALL_EXE_NAME).exists()
        || manifest::manifest_path(path).is_file()
}

fn is_installed_dir(path: &Path) -> bool {
    shell::validate_install_dir(path) && has_install_evidence(path)
}

fn relaunch_args(install_dir: &Path) -> Result<Vec<String>, String> {
    let value = path_arg_value(install_dir)?;
    Ok(vec![
        "--uninstall-ui".to_string(),
        format!("--install-dir={value}"),
    ])
}

fn fail(sink: &dyn Fn(Progress), percent: u32, reason: &str) -> Result<(), String> {
    sink(Progress::error(percent, reason));
    Err(reason.to_string())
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
    use crate::core::test_util::{create_junction, TempDir, TestRegistry};
    use winreg::enums::HKEY_CURRENT_USER;
    use winreg::RegKey;

    struct UninstallFixture {
        temp: TempDir,
        registry: TestRegistry,
        desktop: PathBuf,
        programs: PathBuf,
        user_config: PathBuf,
    }

    impl UninstallFixture {
        fn new(prefix: &str) -> Self {
            let temp = TempDir::new(prefix);
            let desktop = temp.path().join("Desktop");
            let programs = temp.path().join("Programs");
            let user_config = temp.path().join(".color_card");
            Self {
                temp,
                registry: TestRegistry::new(),
                desktop,
                programs,
                user_config,
            }
        }

        fn context(&self) -> UninstallContext {
            self.context_with_timeouts(Duration::from_secs(1), Duration::from_millis(50))
        }

        fn context_with_timeouts(
            &self,
            files_timeout: Duration,
            files_retry_interval: Duration,
        ) -> UninstallContext {
            UninstallContext {
                registry: self.registry.target(),
                exe_name: APP_EXE_NAME.to_string(),
                desktop_dir: self.desktop.clone(),
                start_menu_programs_dir: self.programs.clone(),
                user_config_dir: self.user_config.clone(),
                files_timeout,
                files_retry_interval,
            }
        }

        fn setup_installed(&self) -> PathBuf {
            let install_dir = self.temp.path().join("install");
            fs::create_dir_all(install_dir.join("sub")).unwrap();
            fs::write(install_dir.join(APP_EXE_NAME), b"app").unwrap();
            fs::write(install_dir.join(UNINSTALL_EXE_NAME), b"uninstall").unwrap();
            fs::write(install_dir.join("sub").join("data.txt"), b"data").unwrap();
            manifest::write_manifest(
                &install_dir,
                &Manifest {
                    entries: vec![
                        entry(APP_EXE_NAME),
                        entry(UNINSTALL_EXE_NAME),
                        entry("sub/data.txt"),
                    ],
                },
            )
            .unwrap();

            self.register_install(&install_dir);

            fs::create_dir_all(self.user_config.join("logs")).unwrap();
            fs::write(self.user_config.join("config.toml"), b"keep").unwrap();
            install_dir
        }

        fn register_install(&self, install_dir: &Path) {
            let exe_path = install_dir.join(APP_EXE_NAME);
            shortcut::create_desktop_shortcut(&self.desktop, &exe_path).unwrap();
            shortcut::create_start_menu_shortcut(&self.programs, &exe_path).unwrap();
            shortcut::create_uninstall_shortcut(
                &self.programs,
                &install_dir.join(UNINSTALL_EXE_NAME),
            )
            .unwrap();

            let registry = self.registry.target();
            registry.write_install_info(install_dir, "1.0.0").unwrap();
            registry
                .write_uninstall_entry(install_dir, 10, "1.0.0")
                .unwrap();
        }
    }

    fn entry(relative: &str) -> ManifestEntry {
        ManifestEntry {
            relative: relative.to_string(),
        }
    }

    fn run_with_events(
        options: &UninstallOptions,
        context: &UninstallContext,
    ) -> (Result<(), String>, Vec<Progress>) {
        let events = RefCell::new(Vec::new());
        let result = run_uninstall(options, context, &|progress| {
            events.borrow_mut().push(progress);
        });
        (result, events.into_inner())
    }

    fn assert_removed(fixture: &UninstallFixture) {
        assert!(!fixture.desktop.join("取色卡.lnk").exists());
        assert!(!fixture.programs.join("取色卡").exists());
        let registry = fixture.registry.target();
        assert_eq!(registry.get_install_path(), None);
        let uninstall_key = format!(r"{}\{}", registry.uninstall_key, registry.app_id);
        assert!(RegKey::predef(HKEY_CURRENT_USER)
            .open_subkey(&uninstall_key)
            .is_err());
    }

    #[test]
    fn uninstall_removes_files_shortcuts_and_registry_but_keeps_config() {
        let fixture = UninstallFixture::new("flow-uninstall-keep");
        let install_dir = fixture.setup_installed();
        let context = fixture.context();
        let options = UninstallOptions {
            install_dir: install_dir.clone(),
            delete_config: false,
        };

        let (result, events) = run_with_events(&options, &context);
        result.unwrap();

        assert!(!install_dir.exists());
        assert_removed(&fixture);
        assert!(fixture.user_config.join("config.toml").exists());
        let steps: Vec<&str> = events.iter().map(|event| event.step.as_str()).collect();
        assert_eq!(
            steps,
            vec!["close", "files", "shortcut", "registry", "done"]
        );
        assert!(events
            .windows(2)
            .all(|pair| pair[0].percent <= pair[1].percent));
        assert_eq!(events[0].percent, 0);
        let last = events.last().unwrap();
        assert_eq!(last.percent, 100);
        assert!(last.done);
        assert_eq!(last.message, "卸载完成！");
        assert_eq!(last.error, None);
    }

    #[test]
    fn uninstall_delete_config_removes_user_config_directory() {
        let fixture = UninstallFixture::new("flow-uninstall-config");
        let install_dir = fixture.setup_installed();
        let context = fixture.context();
        let options = UninstallOptions {
            install_dir: install_dir.clone(),
            delete_config: true,
        };

        let (result, events) = run_with_events(&options, &context);
        result.unwrap();

        assert!(!install_dir.exists());
        assert!(!fixture.user_config.exists());
        assert_removed(&fixture);
        let steps: Vec<&str> = events.iter().map(|event| event.step.as_str()).collect();
        assert_eq!(
            steps,
            vec!["close", "files", "shortcut", "registry", "config", "done"]
        );
    }

    #[test]
    fn uninstall_skips_files_when_install_dir_is_missing() {
        let fixture = UninstallFixture::new("flow-uninstall-missing");
        let install_dir = fixture.temp.path().join("gone");
        let exe_path = install_dir.join(APP_EXE_NAME);
        shortcut::create_desktop_shortcut(&fixture.desktop, &exe_path).unwrap();
        shortcut::create_start_menu_shortcut(&fixture.programs, &exe_path).unwrap();
        fixture
            .registry
            .target()
            .write_install_info(&install_dir, "1.0.0")
            .unwrap();
        let context = fixture.context();
        let options = UninstallOptions {
            install_dir,
            delete_config: false,
        };

        let (result, events) = run_with_events(&options, &context);
        result.unwrap();

        assert_removed(&fixture);
        assert!(events.iter().any(|event| event.step == "files"));
        assert_eq!(events.last().unwrap().step, "done");
    }

    #[test]
    fn uninstall_rejects_existing_directory_without_install_markers() {
        let fixture = UninstallFixture::new("flow-uninstall-invalid");
        let install_dir = fixture.temp.path().join("install");
        fs::create_dir_all(&install_dir).unwrap();
        fs::write(install_dir.join("note.txt"), b"keep").unwrap();
        fixture
            .registry
            .target()
            .write_install_info(&install_dir, "1.0.0")
            .unwrap();
        let context = fixture.context();
        let options = UninstallOptions {
            install_dir: install_dir.clone(),
            delete_config: false,
        };

        let (result, events) = run_with_events(&options, &context);
        assert_eq!(result, Err(NOT_FOUND_ERROR.to_string()));
        assert_eq!(
            fs::read_to_string(install_dir.join("note.txt")).unwrap(),
            "keep"
        );
        assert_eq!(
            fixture.registry.target().get_install_path(),
            Some(install_dir)
        );
        let last = events.last().unwrap();
        assert_eq!(last.step, "error");
        assert_eq!(last.error, Some(NOT_FOUND_ERROR.to_string()));
    }

    #[test]
    fn uninstall_closes_running_app_before_deleting_files() {
        let fixture = UninstallFixture::new("flow-uninstall-running");
        let install_dir = fixture.temp.path().join("install");
        fs::create_dir_all(&install_dir).unwrap();
        let exe_copy = install_dir.join(APP_EXE_NAME);
        fs::copy(std::env::current_exe().unwrap(), &exe_copy).unwrap();
        fs::write(install_dir.join(UNINSTALL_EXE_NAME), b"uninstall").unwrap();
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

        let context =
            fixture.context_with_timeouts(Duration::from_secs(2), Duration::from_millis(50));
        let options = UninstallOptions {
            install_dir: install_dir.clone(),
            delete_config: false,
        };
        let (result, _) = run_with_events(&options, &context);
        result.unwrap();

        let status = wait_child_exit(&mut child);
        assert!(!status.success());
        assert!(!app_processes(&install_dir, APP_EXE_NAME).contains(&pid));
        assert!(!install_dir.exists());
    }

    #[test]
    fn uninstall_file_failure_keeps_shortcuts_registry_and_uninstaller_entry() {
        let fixture = UninstallFixture::new("flow-uninstall-file-fail");
        let install_dir = fixture.setup_installed();
        let start_link = fixture.programs.join("取色卡").join("取色卡.lnk");
        let locked_file = install_dir.join("sub").join("data.txt");
        let locked_handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&locked_file)
            .unwrap();

        let context =
            fixture.context_with_timeouts(Duration::from_millis(300), Duration::from_millis(50));
        let options = UninstallOptions {
            install_dir: install_dir.clone(),
            delete_config: false,
        };
        let (result, events) = run_with_events(&options, &context);
        let error = result.unwrap_err();
        drop(locked_handle);

        assert!(error.contains("1 个程序文件"), "error={error}");
        assert!(fixture.desktop.join("取色卡.lnk").exists());
        assert!(start_link.exists());
        assert_eq!(
            fixture.registry.target().get_install_path(),
            Some(install_dir.clone())
        );
        assert!(install_dir.join(UNINSTALL_EXE_NAME).is_file());
        assert!(manifest::manifest_path(&install_dir).is_file());
        let steps: Vec<&str> = events.iter().map(|event| event.step.as_str()).collect();
        assert_eq!(steps, vec!["close", "files", "error"]);
        let last = events.last().unwrap();
        assert_eq!(last.step, "error");
        assert!(last.done);
        assert_eq!(last.error, Some(error));
    }

    #[test]
    fn uninstall_aggregates_shortcut_and_registry_errors_after_files_removed() {
        let fixture = UninstallFixture::new("flow-uninstall-aggregate");
        let install_dir = fixture.setup_installed();
        let start_link = fixture.programs.join("取色卡").join("取色卡.lnk");
        let start_handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&start_link)
            .unwrap();
        let mut context = fixture.context();
        let invalid_key = format!(r"Software\{}", "x".repeat(300));
        context.registry = RegistryTarget {
            root: RegKey::predef(HKEY_CURRENT_USER),
            software_key: invalid_key.clone(),
            uninstall_key: invalid_key,
            app_id: "{TEST-APP-ID}".to_string(),
        };
        let options = UninstallOptions {
            install_dir: install_dir.clone(),
            delete_config: false,
        };
        let (result, events) = run_with_events(&options, &context);
        let error = result.unwrap_err();
        drop(start_handle);

        assert!(error.contains("删除开始菜单目录失败"), "error={error}");
        assert!(error.contains("删除安装信息失败"), "error={error}");
        assert!(!install_dir.exists());
        assert!(!fixture.desktop.join("取色卡.lnk").exists());
        let last = events.last().unwrap();
        assert_eq!(last.step, "error");
        assert!(last.done);
        assert_eq!(last.error, Some(error));
    }

    #[test]
    fn uninstall_config_delete_failure_becomes_warning_and_succeeds() {
        let fixture = UninstallFixture::new("flow-uninstall-config-warn");
        let install_dir = fixture.setup_installed();
        let config_file = fixture.user_config.join("config.toml");
        let config_handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&config_file)
            .unwrap();
        let context = fixture.context();
        let options = UninstallOptions {
            install_dir: install_dir.clone(),
            delete_config: true,
        };
        let (result, events) = run_with_events(&options, &context);
        let expected_warning = format!(
            "卸载完成，但用户配置未能删除，请手动删除 {}",
            fixture.user_config.display()
        );
        drop(config_handle);

        result.unwrap();
        assert!(!install_dir.exists());
        assert_removed(&fixture);
        assert!(config_file.exists());
        let last = events.last().unwrap();
        assert_eq!(last.step, "done");
        assert!(last.done);
        assert_eq!(last.percent, 100);
        assert_eq!(last.error, None);
        assert_eq!(last.warnings, vec![expected_warning]);
    }

    #[test]
    fn uninstall_merges_config_warning_into_fatal_error_summary() {
        let fixture = UninstallFixture::new("flow-uninstall-config-fatal");
        let install_dir = fixture.setup_installed();
        let config_file = fixture.user_config.join("config.toml");
        let config_handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&config_file)
            .unwrap();
        let start_link = fixture.programs.join("取色卡").join("取色卡.lnk");
        let start_handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&start_link)
            .unwrap();
        let context = fixture.context();
        let options = UninstallOptions {
            install_dir,
            delete_config: true,
        };
        let (result, events) = run_with_events(&options, &context);
        let error = result.unwrap_err();
        drop(start_handle);
        drop(config_handle);

        assert!(error.contains("删除开始菜单目录失败"), "error={error}");
        assert!(
            error.contains(&format!(
                "卸载完成，但用户配置未能删除，请手动删除 {}",
                fixture.user_config.display()
            )),
            "error={error}"
        );
        let last = events.last().unwrap();
        assert_eq!(last.step, "error");
        assert_eq!(last.error, Some(error));
        assert!(last.warnings.is_empty());
    }

    #[test]
    fn relaunch_from_install_dir_accepts_registered_path_without_app_exe() {
        let temp = TempDir::new("uninstall-relaunch-dir");
        let self_dir = temp.path();
        assert!(!should_relaunch_from_install_dir(self_dir, None));
        assert!(!should_relaunch_from_install_dir(
            self_dir,
            Some(Path::new(r"C:\Other\Color Card"))
        ));
        assert!(should_relaunch_from_install_dir(self_dir, Some(self_dir)));

        let upper = PathBuf::from(self_dir.to_string_lossy().to_uppercase());
        assert!(should_relaunch_from_install_dir(self_dir, Some(&upper)));
        let with_separator = PathBuf::from(format!("{}\\", self_dir.display()));
        assert!(should_relaunch_from_install_dir(self_dir, Some(&with_separator)));

        let manifest_only = temp.path().join("manifest-only");
        fs::create_dir_all(&manifest_only).unwrap();
        fs::write(manifest::manifest_path(&manifest_only), b"{\"entries\":[]}").unwrap();
        assert!(should_relaunch_from_install_dir(&manifest_only, None));

        let uninstaller_only = temp.path().join("uninstaller-only");
        fs::create_dir_all(&uninstaller_only).unwrap();
        fs::write(uninstaller_only.join(UNINSTALL_EXE_NAME), b"uninstall").unwrap();
        assert!(should_relaunch_from_install_dir(&uninstaller_only, None));

        fs::write(self_dir.join(APP_EXE_NAME), b"app").unwrap();
        assert!(should_relaunch_from_install_dir(self_dir, None));
    }

    #[test]
    fn detect_install_dir_prefers_self_dir_then_registry() {
        let fixture = UninstallFixture::new("flow-uninstall-detect");
        let self_dir = fixture.temp.path().join("app-dir");
        fs::create_dir_all(&self_dir).unwrap();
        fs::write(self_dir.join(APP_EXE_NAME), b"exe").unwrap();
        let registry = fixture.registry.target();
        let registry_dir = fixture.temp.path().join("registry-dir");
        registry.write_install_info(&registry_dir, "1.0.0").unwrap();

        assert_eq!(
            detect_install_dir(&self_dir, &registry),
            Some(self_dir.clone())
        );

        let empty_dir = fixture.temp.path().join("empty");
        fs::create_dir_all(&empty_dir).unwrap();
        assert_eq!(
            detect_install_dir(&empty_dir, &registry),
            Some(registry_dir)
        );

        registry.remove_install_info().unwrap();
        assert_eq!(detect_install_dir(&empty_dir, &registry), None);
    }

    #[test]
    fn parse_and_build_uninstall_worker_args() {
        let built = build_uninstall_worker_args(
            Path::new(r"C:\Program Files\取色卡\"),
            true,
            Path::new(r"C:\Temp\progress.json"),
        )
        .unwrap();
        assert_eq!(
            built,
            r#"--uninstall-worker --install-dir="C:\Program Files\取色卡" --delete-config --progress-file="C:\Temp\progress.json""#
        );

        let parsed = parse_uninstall_worker_args(&[
            "--uninstall-worker".to_string(),
            r#"--install-dir="C:\Program Files\取色卡""#.to_string(),
            "--delete-config".to_string(),
            r#"--progress-file="C:\Temp\progress.json""#.to_string(),
        ])
        .unwrap();
        assert_eq!(
            parsed.install_dir,
            PathBuf::from(r"C:\Program Files\取色卡")
        );
        assert!(parsed.delete_config);
        assert_eq!(
            parsed.progress_file,
            PathBuf::from(r"C:\Temp\progress.json")
        );

        assert!(parse_uninstall_worker_args(&[
            "--uninstall-worker".to_string(),
            r"--install-dir=C:\Windows\app".to_string(),
            r"--progress-file=C:\Temp\progress.json".to_string(),
        ])
        .is_err());
        assert!(parse_uninstall_worker_args(&[
            "--uninstall-worker".to_string(),
            r#"--install-dir=C:\bad"dir"#.to_string(),
            r"--progress-file=C:\Temp\progress.json".to_string(),
        ])
        .is_err());
        assert!(parse_uninstall_worker_args(&[
            "--uninstall-worker".to_string(),
            r"--install-dir=C:\Temp\app".to_string(),
        ])
        .is_err());
        assert!(parse_uninstall_worker_args(&[
            "--uninstall-worker".to_string(),
            r"--install-dir=C:\Temp\app".to_string(),
            "--unknown".to_string(),
            r"--progress-file=C:\Temp\progress.json".to_string(),
        ])
        .is_err());
    }

    #[test]
    fn worker_arg_vector_matches_built_command_line_and_roundtrips() {
        let dir = Path::new(r"C:\Program Files\取色卡");
        let progress = Path::new(r"C:\Temp\progress.json");
        let vector = uninstall_worker_args_vector(dir, true, progress).unwrap();
        assert_eq!(
            vector.join(" "),
            r#"--uninstall-worker --install-dir="C:\Program Files\取色卡" --delete-config --progress-file="C:\Temp\progress.json""#
        );
        let parsed = parse_uninstall_worker_args(&vector).unwrap();
        assert_eq!(parsed.install_dir, dir);
        assert!(parsed.delete_config);
        assert_eq!(parsed.progress_file, progress);

        let without_config = uninstall_worker_args_vector(dir, false, progress).unwrap();
        assert!(!without_config.iter().any(|arg| arg == "--delete-config"));
        assert!(!parse_uninstall_worker_args(&without_config)
            .unwrap()
            .delete_config);
    }

    #[test]
    fn parse_uninstall_ui_args_accepts_ui_flag_and_optional_dir() {
        assert_eq!(
            parse_uninstall_ui_args(&[]).unwrap(),
            UninstallUiArgs { install_dir: None }
        );
        assert_eq!(
            parse_uninstall_ui_args(&[
                "--uninstall-ui".to_string(),
                r#"--install-dir="C:\Program Files\取色卡""#.to_string(),
            ])
            .unwrap(),
            UninstallUiArgs {
                install_dir: Some(PathBuf::from(r"C:\Program Files\取色卡"))
            }
        );
        assert_eq!(
            parse_uninstall_ui_args(&["--uninstall-ui".to_string()]).unwrap(),
            UninstallUiArgs { install_dir: None }
        );
        assert!(parse_uninstall_ui_args(&["--unknown".to_string()]).is_err());
        assert!(parse_uninstall_ui_args(&[
            "--uninstall-ui".to_string(),
            r#"--install-dir=C:\Windows\app"#.to_string(),
        ])
        .is_err());
        assert!(parse_uninstall_ui_args(&[
            "--uninstall-ui".to_string(),
            r#"--install-dir=C:\bad"dir"#.to_string(),
        ])
        .is_err());
    }

    #[test]
    fn relaunch_args_quoting_and_copy_failure() {
        let args = relaunch_args(Path::new(r"C:\Program Files\取色卡\")).unwrap();
        assert_eq!(
            args,
            vec![
                "--uninstall-ui".to_string(),
                r"--install-dir=C:\Program Files\取色卡".to_string()
            ]
        );

        let temp = TempDir::new("uninstall-relaunch");
        let result = prepare_temp_copy_and_relaunch(
            Path::new(r"C:\nonexistent\uninstall.exe"),
            Path::new(r"C:\Program Files\取色卡"),
            temp.path(),
        );
        assert!(result.is_err());
        assert!(!temp
            .path()
            .join(format!("{UNINSTALL_COPY_PREFIX}{}.exe", std::process::id()))
            .exists());
    }

    #[test]
    fn plan_uninstall_excludes_uninstaller_and_manifest_with_actual_sizes() {
        let temp = TempDir::new("uninstall-plan");
        let root = temp.path().join("install");
        fs::create_dir_all(root.join("sub")).unwrap();
        fs::write(root.join(APP_EXE_NAME), vec![0u8; 10]).unwrap();
        fs::write(root.join(UNINSTALL_EXE_NAME), vec![0u8; 4]).unwrap();
        fs::write(root.join("sub").join("data.txt"), vec![0u8; 7]).unwrap();
        manifest::write_manifest(
            &root,
            &Manifest {
                entries: vec![
                    entry(APP_EXE_NAME),
                    entry(UNINSTALL_EXE_NAME),
                    entry(manifest::MANIFEST_FILE_NAME),
                    entry("sub/data.txt"),
                    entry("missing.bin"),
                ],
            },
        )
        .unwrap();

        let plan = plan_uninstall(&root);

        assert!(has_valid_manifest(&root));
        assert_eq!(
            plan.files,
            vec![root.join(APP_EXE_NAME), root.join("sub").join("data.txt")]
        );
        assert_eq!(plan.total_bytes, 17);

        let degraded = temp.path().join("degraded");
        fs::create_dir_all(&degraded).unwrap();
        fs::write(degraded.join(APP_EXE_NAME), vec![0u8; 3]).unwrap();
        fs::write(degraded.join(UNINSTALL_EXE_NAME), vec![0u8; 4]).unwrap();
        fs::write(degraded.join("user.txt"), vec![0u8; 5]).unwrap();
        let plan = plan_uninstall(&degraded);
        assert!(!has_valid_manifest(&degraded));
        assert_eq!(plan.files, vec![degraded.join(APP_EXE_NAME)]);
        assert_eq!(plan.total_bytes, 3);
    }

    #[test]
    fn uninstall_manifest_deletes_only_planned_files_and_keeps_user_files() {
        let fixture = UninstallFixture::new("flow-uninstall-keep-user");
        let install_dir = fixture.setup_installed();
        fs::write(install_dir.join("user.txt"), b"keep").unwrap();
        fs::create_dir_all(install_dir.join("user-dir")).unwrap();
        fs::write(install_dir.join("user-dir").join("keep.txt"), b"keep").unwrap();
        let context = fixture.context();
        let options = UninstallOptions {
            install_dir: install_dir.clone(),
            delete_config: false,
        };

        let (result, _) = run_with_events(&options, &context);
        result.unwrap();

        assert!(!install_dir.join(APP_EXE_NAME).exists());
        assert!(!install_dir.join("sub").exists());
        assert!(!install_dir.join(UNINSTALL_EXE_NAME).exists());
        assert!(!manifest::manifest_path(&install_dir).exists());
        assert!(install_dir.join("user.txt").exists());
        assert!(install_dir.join("user-dir").join("keep.txt").exists());
        assert!(install_dir.exists());
        assert_removed(&fixture);
    }

    #[test]
    fn uninstall_missing_or_invalid_manifest_only_removes_marker_files() {
        for (prefix, manifest_content) in [
            ("flow-uninstall-no-manifest", None),
            ("flow-uninstall-bad-manifest", Some("not json")),
        ] {
            let fixture = UninstallFixture::new(prefix);
            let install_dir = fixture.temp.path().join("install");
            fs::create_dir_all(install_dir.join("sub")).unwrap();
            fs::write(install_dir.join(APP_EXE_NAME), b"app").unwrap();
            fs::write(install_dir.join(UNINSTALL_EXE_NAME), b"uninstall").unwrap();
            fs::write(install_dir.join("note.txt"), b"keep").unwrap();
            fs::write(install_dir.join("sub").join("keep.txt"), b"keep").unwrap();
            if let Some(content) = manifest_content {
                fs::write(manifest::manifest_path(&install_dir), content).unwrap();
            }
            fixture.register_install(&install_dir);
            let context = fixture.context();
            let options = UninstallOptions {
                install_dir: install_dir.clone(),
                delete_config: false,
            };

            let (result, _) = run_with_events(&options, &context);
            result.unwrap();

            assert!(!install_dir.join(APP_EXE_NAME).exists());
            assert!(!install_dir.join(UNINSTALL_EXE_NAME).exists());
            assert!(!manifest::manifest_path(&install_dir).exists());
            assert!(install_dir.join("note.txt").exists());
            assert!(install_dir.join("sub").join("keep.txt").exists());
            assert!(install_dir.exists());
            assert_removed(&fixture);
        }
    }

    #[test]
    fn manifest_only_directory_is_detected_and_cleaned_by_manifest() {
        let fixture = UninstallFixture::new("flow-uninstall-manifest-only");
        let install_dir = fixture.temp.path().join("install");
        fs::create_dir_all(install_dir.join("sub")).unwrap();
        fs::write(install_dir.join("sub").join("data.txt"), b"data").unwrap();
        manifest::write_manifest(
            &install_dir,
            &Manifest {
                entries: vec![entry("sub/data.txt")],
            },
        )
        .unwrap();
        fixture.register_install(&install_dir);

        assert!(is_installed_dir(&install_dir));
        assert_eq!(
            detect_install_dir(&install_dir, &fixture.registry.target()),
            Some(install_dir.clone())
        );
        assert!(should_relaunch_from_install_dir(&install_dir, None));

        let context = fixture.context();
        let options = UninstallOptions {
            install_dir: install_dir.clone(),
            delete_config: false,
        };
        let (result, _) = run_with_events(&options, &context);
        result.unwrap();

        assert!(!install_dir.exists());
        assert_removed(&fixture);
    }

    #[test]
    fn uninstall_rejects_linked_install_dir_before_deleting_anything() {
        let fixture = UninstallFixture::new("flow-uninstall-linked-root");
        let real_dir = fixture.temp.path().join("real-install");
        let install_dir = fixture.temp.path().join("install");
        fs::create_dir_all(&real_dir).unwrap();
        fs::write(real_dir.join(APP_EXE_NAME), b"app").unwrap();
        fs::write(real_dir.join(UNINSTALL_EXE_NAME), b"uninstall").unwrap();
        manifest::write_manifest(
            &real_dir,
            &Manifest {
                entries: vec![entry(APP_EXE_NAME)],
            },
        )
        .unwrap();
        create_junction(&install_dir, &real_dir);
        fixture.register_install(&install_dir);
        let context = fixture.context();
        let options = UninstallOptions {
            install_dir: install_dir.clone(),
            delete_config: false,
        };

        let (result, events) = run_with_events(&options, &context);
        let error = result.unwrap_err();

        assert!(error.contains("目录联接或符号链接"), "error={error}");
        assert!(real_dir.join(APP_EXE_NAME).is_file());
        assert!(real_dir.join(UNINSTALL_EXE_NAME).is_file());
        assert!(manifest::manifest_path(&real_dir).is_file());
        assert!(fixture.desktop.join("取色卡.lnk").exists());
        assert_eq!(
            fixture.registry.target().get_install_path(),
            Some(install_dir)
        );
        let steps: Vec<&str> = events.iter().map(|event| event.step.as_str()).collect();
        assert_eq!(steps, vec!["error"]);
    }

    #[test]
    fn uninstall_rejects_planned_file_through_link_before_deleting_anything() {
        let fixture = UninstallFixture::new("flow-uninstall-linked-plan");
        let install_dir = fixture.temp.path().join("install");
        let target = fixture.temp.path().join("target");
        fs::create_dir_all(&install_dir).unwrap();
        fs::create_dir_all(&target).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"app").unwrap();
        fs::write(install_dir.join(UNINSTALL_EXE_NAME), b"uninstall").unwrap();
        fs::write(install_dir.join("planned.bin"), b"plan").unwrap();
        fs::write(target.join("inside.bin"), b"inside").unwrap();
        create_junction(&install_dir.join("link"), &target);
        manifest::write_manifest(
            &install_dir,
            &Manifest {
                entries: vec![entry("planned.bin"), entry("link/inside.bin")],
            },
        )
        .unwrap();
        fixture.register_install(&install_dir);
        let context = fixture.context();
        let options = UninstallOptions {
            install_dir: install_dir.clone(),
            delete_config: false,
        };

        let (result, events) = run_with_events(&options, &context);
        let error = result.unwrap_err();

        assert!(error.contains("目录联接或符号链接"), "error={error}");
        assert!(install_dir.join(APP_EXE_NAME).is_file());
        assert!(install_dir.join(UNINSTALL_EXE_NAME).is_file());
        assert!(install_dir.join("planned.bin").is_file());
        assert!(manifest::manifest_path(&install_dir).is_file());
        assert!(target.join("inside.bin").is_file());
        assert!(fixture.desktop.join("取色卡.lnk").exists());
        assert_eq!(
            fixture.registry.target().get_install_path(),
            Some(install_dir)
        );
        let steps: Vec<&str> = events.iter().map(|event| event.step.as_str()).collect();
        assert_eq!(steps, vec!["close", "files", "error"]);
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
