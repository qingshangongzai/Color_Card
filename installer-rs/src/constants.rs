pub const APP_NAME: &str = "取色卡";
pub const APP_NAME_EN: &str = "Color Card";
pub const DISPLAY_NAME: &str = "取色卡 - Color Card";
pub const PUBLISHER: &str = "浮晓 HXiao Studio";
pub const APP_EXE_NAME: &str = "Color Card.exe";
pub const INSTALLER_EXE_NAME: &str = "installer.exe";
pub const UNINSTALL_EXE_NAME: &str = "uninstall.exe";
pub const APP_ID: &str = "{8EBD3944-B989-4878-B943-DE4558FDF22C}";
pub const REGISTRY_KEY: &str = r"Software\Color Card";
pub const UNINSTALL_KEY: &str =
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall";
pub const PAYLOAD_APP_PREFIX: &str = "app/";
pub const PORTABLE_MARKER: &str = ".portable";
pub const REQUIRED_SPACE_MB: u64 = 150;
pub const WINDOW_TITLE_INSTALLER: &str = "取色卡安装向导";
pub const WINDOW_TITLE_UNINSTALL: &str = "卸载 取色卡";
pub const WINDOW_CLASS_INSTALLER: &str = "ColorCardInstaller";
pub const WINDOW_CLASS_UNINSTALL: &str = "ColorCardUninstaller";
pub const AUMID_INSTALLER: &str = "HXiaoStudio.ColorCard.Installer";
pub const AUMID_UNINSTALL: &str = "HXiaoStudio.ColorCard.Uninstaller";
pub const PROGRESS_FILE_PREFIX: &str = "color-card-installer-progress-";
pub const UNINSTALL_COPY_PREFIX: &str = "color-card-uninstall-";
pub const ERROR_LOG_FILE_NAME: &str = "color-card-installer.log";

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fixed_constants_match_contract() {
        assert_eq!(APP_NAME, "取色卡");
        assert_eq!(APP_NAME_EN, "Color Card");
        assert_eq!(DISPLAY_NAME, "取色卡 - Color Card");
        assert_eq!(PUBLISHER, "浮晓 HXiao Studio");
        assert_eq!(APP_EXE_NAME, "Color Card.exe");
        assert_eq!(INSTALLER_EXE_NAME, "installer.exe");
        assert_eq!(UNINSTALL_EXE_NAME, "uninstall.exe");
        assert_eq!(APP_ID, "{8EBD3944-B989-4878-B943-DE4558FDF22C}");
        assert_eq!(REGISTRY_KEY, r"Software\Color Card");
        assert_eq!(
            UNINSTALL_KEY,
            r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
        );
        assert_eq!(PAYLOAD_APP_PREFIX, "app/");
        assert_eq!(PORTABLE_MARKER, ".portable");
        assert_eq!(REQUIRED_SPACE_MB, 150);
        assert_eq!(WINDOW_TITLE_INSTALLER, "取色卡安装向导");
        assert_eq!(WINDOW_TITLE_UNINSTALL, "卸载 取色卡");
        assert_eq!(WINDOW_CLASS_INSTALLER, "ColorCardInstaller");
        assert_eq!(WINDOW_CLASS_UNINSTALL, "ColorCardUninstaller");
        assert_eq!(AUMID_INSTALLER, "HXiaoStudio.ColorCard.Installer");
        assert_eq!(AUMID_UNINSTALL, "HXiaoStudio.ColorCard.Uninstaller");
        assert_eq!(PROGRESS_FILE_PREFIX, "color-card-installer-progress-");
        assert_eq!(UNINSTALL_COPY_PREFIX, "color-card-uninstall-");
        assert_eq!(ERROR_LOG_FILE_NAME, "color-card-installer.log");
    }

    #[test]
    fn version_env_matches_version_txt() {
        let version_txt = include_str!("../../version.txt");
        let lines: Vec<&str> = version_txt.lines().map(str::trim).collect();
        assert_eq!(lines.len(), 6);
        assert_eq!(env!("CC_DISPLAY_VERSION"), lines[0]);
        assert_eq!(env!("CC_FILE_VERSION"), lines[1]);
        assert_eq!(env!("CC_PRODUCT_VERSION"), lines[2]);
        assert_eq!(env!("CC_COMPANY"), lines[3]);
        assert_eq!(env!("CC_COPYRIGHT"), lines[4]);
        assert_eq!(env!("CC_PRODUCT_NAME"), lines[5]);
        assert_eq!(PUBLISHER, lines[3]);
    }
}
