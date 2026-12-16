use std::cell::Cell;
use std::path::{Path, PathBuf};

use crate::cli::{parse_cli_path, split_option};
use crate::constants::{APP_EXE_NAME, UNINSTALL_EXE_NAME};
use crate::core::install_fs;
use crate::core::payload::{self, MISSING_PAYLOAD_ERROR};
use crate::core::process;
use crate::core::registry::RegistryTarget;
use crate::core::shell;
use crate::core::shortcut;
use crate::elevation::quote_path_arg;
use crate::progress::{self, Progress};

const BYTES_PER_MB: f64 = 1024.0 * 1024.0;
pub(crate) const SAFE_CLEAR_ERROR: &str = "目标目录包含非应用文件，请确认安装路径或更换为空目录";
const REGISTRY_WRITE_ERROR: &str = "注册表写入失败，请检查账户权限后重试";
const SHORTCUT_CREATE_ERROR: &str = "快捷方式创建失败，请确认桌面和开始菜单目录可写后重试";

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

pub fn check_safe_to_clear(install_path: &Path, registry: &RegistryTarget) -> Result<(), String> {
    let registry_path = registry.get_install_path();
    if install_fs::ensure_safe_to_clear(install_path, registry_path.as_deref()) {
        Ok(())
    } else {
        Err(SAFE_CLEAR_ERROR.to_string())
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
    let install_path = &options.install_path;
    sink(Progress::new("close", 0, "正在准备..."));
    let file_sizes = payload::payload_file_sizes(context.payload);
    if let Err(error) = ensure_space_available(install_path, file_sizes.as_deref()) {
        return fail(sink, 0, &error);
    }

    if install_path.exists() {
        process::kill_app_processes(install_path, &context.exe_name);
    }

    let registry_path = context.registry.get_install_path();
    if !install_fs::ensure_safe_to_clear(install_path, registry_path.as_deref()) {
        return fail(sink, 0, SAFE_CLEAR_ERROR);
    }
    if context.payload.is_empty() {
        return fail(sink, 0, MISSING_PAYLOAD_ERROR);
    }
    if let Err(error) = install_fs::clear_install_path(install_path) {
        return fail(sink, 0, &error);
    }

    let last_percent = Cell::new(0u32);
    if let Err(error) =
        payload::extract_payload(context.payload, install_path, &|percent, message| {
            let mapped = percent * 4 / 5;
            last_percent.set(mapped);
            sink(Progress::new("extract", mapped, message));
        })
    {
        return fail(sink, last_percent.get(), &error);
    }

    sink(Progress::new("registry", 80, "正在写入注册表..."));
    let size_kb = install_fs::calculate_size_kb(install_path);
    let registry_result = context
        .registry
        .write_install_info(install_path, &context.version)
        .and_then(|()| {
            context
                .registry
                .write_uninstall_entry(install_path, size_kb, &context.version)
        });
    if registry_result.is_err() {
        return fail(sink, 80, REGISTRY_WRITE_ERROR);
    }

    sink(Progress::new("shortcut", 90, "正在创建快捷方式..."));
    let exe_path = install_path.join(&context.exe_name);
    let uninstall_exe = install_path.join(UNINSTALL_EXE_NAME);
    let shortcut_result = (|| -> Result<(), String> {
        if options.desktop_shortcut {
            shortcut::create_desktop_shortcut(&context.desktop_dir, &exe_path)?;
        }
        if options.start_menu_shortcut {
            shortcut::create_start_menu_shortcut(&context.start_menu_programs_dir, &exe_path)?;
        }
        shortcut::create_uninstall_shortcut(&context.start_menu_programs_dir, &uninstall_exe)?;
        Ok(())
    })();
    if shortcut_result.is_err() {
        return fail(sink, 90, SHORTCUT_CREATE_ERROR);
    }

    sink(Progress::done("done", 100, "完成！"));
    Ok(())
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
    use crate::core::process::app_processes;
    use crate::core::test_util::{fixture_bytes, TempDir, TestRegistry};
    use winreg::enums::HKEY_CURRENT_USER;
    use winreg::RegKey;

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
        assert_eq!(
            ensure_space_bytes(Some(one_mb), Some(one_mb)),
            Ok(())
        );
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
        let payload = fixture_bytes("payload_valid_lzma.zip");
        let context = fixture.context(&payload, "9.9.9");

        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        result.unwrap();

        assert_eq!(
            fs::read(install_dir.join("Color Card.exe")).unwrap(),
            b"fake-app-exe-bytes".repeat(64)
        );
        assert_eq!(
            fs::read_to_string(install_dir.join("sub").join("data.txt")).unwrap(),
            "嵌套文件"
        );
        assert!(!install_dir.join(".portable").exists());
        assert!(!install_dir.join("app").exists());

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
    fn update_clears_old_files_and_preserves_user_config() {
        let fixture = FlowFixture::new("flow-install-update");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(install_dir.join("old")).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        fs::write(install_dir.join("old.txt"), b"old").unwrap();
        fs::write(install_dir.join("old").join("nested.txt"), b"old").unwrap();
        let user_config = fixture.temp.path().join(".color_card");
        fs::create_dir_all(&user_config).unwrap();
        fs::write(user_config.join("config.toml"), b"keep").unwrap();
        fixture
            .registry
            .target()
            .write_install_info(&install_dir, "0.9.0")
            .unwrap();

        let payload = fixture_bytes("payload_valid_lzma.zip");
        let context = fixture.context(&payload, "2.0.0");
        let (result, _) = run_with_events(&full_options(&install_dir), &context);
        result.unwrap();

        assert!(!install_dir.join("old.txt").exists());
        assert!(!install_dir.join("old").exists());
        assert_eq!(
            fs::read(install_dir.join("Color Card.exe")).unwrap(),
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

        let payload = fixture_bytes("payload_valid_lzma.zip");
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
    fn guard_rejects_non_app_directory_without_clearing() {
        let fixture = FlowFixture::new("flow-install-guard");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(&install_dir).unwrap();
        fs::write(install_dir.join("user.txt"), b"keep").unwrap();
        let payload = fixture_bytes("payload_valid_lzma.zip");
        let context = fixture.context(&payload, "1.0.0");

        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        assert_eq!(result, Err(SAFE_CLEAR_ERROR.to_string()));
        assert_eq!(
            fs::read_to_string(install_dir.join("user.txt")).unwrap(),
            "keep"
        );
        assert!(!fixture.desktop.join("取色卡.lnk").exists());
        assert_eq!(fixture.registry.target().get_install_path(), None);
        let last = events.last().unwrap();
        assert_eq!(last.step, "error");
        assert!(last.done);
        assert_eq!(last.error, Some(SAFE_CLEAR_ERROR.to_string()));
    }

    #[test]
    fn guard_rejects_registered_directory_without_install_marker() {
        let fixture = FlowFixture::new("flow-install-guard-registered");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(&install_dir).unwrap();
        fs::write(install_dir.join("user.txt"), b"keep").unwrap();
        fixture
            .registry
            .target()
            .write_install_info(&install_dir, "1.0.0")
            .unwrap();
        let payload = fixture_bytes("payload_valid_lzma.zip");
        let context = fixture.context(&payload, "2.0.0");

        let (result, _) = run_with_events(&full_options(&install_dir), &context);
        assert_eq!(result, Err(SAFE_CLEAR_ERROR.to_string()));
        assert_eq!(
            fs::read_to_string(install_dir.join("user.txt")).unwrap(),
            "keep"
        );
    }

    #[test]
    fn shortcut_flags_control_recreation_during_update() {
        let fixture = FlowFixture::new("flow-update-shortcut-flags");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(&install_dir).unwrap();
        fs::write(install_dir.join(APP_EXE_NAME), b"old-exe").unwrap();
        let payload = fixture_bytes("payload_valid_lzma.zip");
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
    }

    #[test]
    fn clear_failure_reports_fixed_message_after_retries() {
        let fixture = FlowFixture::new("flow-install-locked");
        let install_dir = fixture.install_dir();
        fs::create_dir_all(&install_dir).unwrap();
        let locked = install_dir.join(APP_EXE_NAME);
        fs::write(&locked, b"lock me").unwrap();
        let handle = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&locked)
            .unwrap();
        let payload = fixture_bytes("payload_valid_lzma.zip");
        let context = fixture.context(&payload, "1.0.0");

        let started = Instant::now();
        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        let elapsed = started.elapsed();
        drop(handle);

        assert_eq!(
            result,
            Err("无法清空目标目录，请关闭相关程序后重试".to_string())
        );
        assert!(locked.exists());
        assert!(elapsed >= Duration::from_millis(900), "elapsed={elapsed:?}");
        assert_eq!(
            events.last().unwrap().error,
            Some("无法清空目标目录，请关闭相关程序后重试".to_string())
        );
    }

    #[test]
    fn registry_write_failure_stops_before_shortcuts() {
        let fixture = FlowFixture::new("flow-install-registry-fail");
        let install_dir = fixture.install_dir();
        let payload = fixture_bytes("payload_valid_lzma.zip");
        let mut context = fixture.context(&payload, "1.0.0");
        let invalid_key = format!(r"Software\{}", "x".repeat(300));
        context.registry = RegistryTarget {
            root: RegKey::predef(HKEY_CURRENT_USER),
            software_key: invalid_key.clone(),
            uninstall_key: invalid_key,
            app_id: "{TEST-APP-ID}".to_string(),
        };

        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        assert_eq!(result, Err(REGISTRY_WRITE_ERROR.to_string()));
        assert!(install_dir.join(APP_EXE_NAME).exists());
        assert!(!fixture.desktop.join("取色卡.lnk").exists());
        assert!(!fixture.programs.join("取色卡").exists());
        let last = events.last().unwrap();
        assert_eq!(last.step, "error");
        assert_eq!(last.percent, 80);
        assert_eq!(last.error, Some(REGISTRY_WRITE_ERROR.to_string()));
    }

    #[test]
    fn shortcut_failure_stops_after_registry_step() {
        let fixture = FlowFixture::new("flow-install-shortcut-fail");
        let install_dir = fixture.install_dir();
        let blocking = fixture.temp.path().join("desktop-file");
        fs::write(&blocking, b"block").unwrap();
        let payload = fixture_bytes("payload_valid_lzma.zip");
        let mut context = fixture.context(&payload, "1.0.0");
        context.desktop_dir = blocking;

        let (result, events) = run_with_events(&full_options(&install_dir), &context);
        assert_eq!(result, Err(SHORTCUT_CREATE_ERROR.to_string()));
        assert_eq!(
            fixture.registry.target().get_install_path(),
            Some(install_dir)
        );
        assert!(!fixture.programs.join("取色卡").exists());
        let last = events.last().unwrap();
        assert_eq!(last.step, "error");
        assert_eq!(last.percent, 90);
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
