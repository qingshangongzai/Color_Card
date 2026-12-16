use std::io;
use std::path::{Path, PathBuf};

use windows::Win32::Foundation::SYSTEMTIME;
use windows::Win32::System::SystemInformation::GetLocalTime;
use winreg::enums::HKEY_CURRENT_USER;
use winreg::RegKey;

use crate::constants::{
    APP_ID, APP_EXE_NAME, DISPLAY_NAME, PUBLISHER, REGISTRY_KEY, UNINSTALL_EXE_NAME,
    UNINSTALL_KEY,
};

pub struct RegistryTarget {
    pub root: RegKey,
    pub software_key: String,
    pub uninstall_key: String,
    pub app_id: String,
}

impl RegistryTarget {
    pub fn production() -> Self {
        Self {
            root: RegKey::predef(HKEY_CURRENT_USER),
            software_key: REGISTRY_KEY.to_string(),
            uninstall_key: UNINSTALL_KEY.to_string(),
            app_id: APP_ID.to_string(),
        }
    }

    pub fn get_install_path(&self) -> Option<PathBuf> {
        let key = self.root.open_subkey(&self.software_key).ok()?;
        let value: String = key.get_value("InstallPath").ok()?;
        if value.is_empty() {
            None
        } else {
            Some(PathBuf::from(value))
        }
    }

    pub fn write_install_info(&self, install_path: &Path, version: &str) -> Result<(), String> {
        let (key, _) = self
            .root
            .create_subkey(&self.software_key)
            .map_err(error_text)?;
        let install_path = install_path.to_string_lossy().into_owned();
        key.set_value("AppId", &self.app_id)
            .map_err(error_text)?;
        key.set_value("InstallPath", &install_path)
            .map_err(error_text)?;
        key.set_value("Version", &version.to_string())
            .map_err(error_text)?;
        key.set_value("CompanyName", &PUBLISHER.to_string())
            .map_err(error_text)?;
        Ok(())
    }

    pub fn write_uninstall_entry(
        &self,
        install_path: &Path,
        size_kb: u32,
        version: &str,
    ) -> Result<(), String> {
        let subkey = self.uninstall_subkey_path();
        let (key, _) = self.root.create_subkey(&subkey).map_err(error_text)?;
        let install_dir = install_path.to_string_lossy().into_owned();
        let app_exe = install_path.join(APP_EXE_NAME).to_string_lossy().into_owned();
        let uninstall_exe = install_path
            .join(UNINSTALL_EXE_NAME)
            .to_string_lossy()
            .into_owned();
        let uninstall_string = format!("\"{uninstall_exe}\"");
        let install_date = install_date_string(unsafe { GetLocalTime() });

        key.set_value("DisplayName", &DISPLAY_NAME.to_string())
            .map_err(error_text)?;
        key.set_value("DisplayVersion", &version.to_string())
            .map_err(error_text)?;
        key.set_value("Publisher", &PUBLISHER.to_string())
            .map_err(error_text)?;
        key.set_value("InstallDate", &install_date)
            .map_err(error_text)?;
        key.set_value("InstallLocation", &install_dir)
            .map_err(error_text)?;
        key.set_value("UninstallString", &uninstall_string)
            .map_err(error_text)?;
        key.set_value("DisplayIcon", &app_exe)
            .map_err(error_text)?;
        key.set_value("EstimatedSize", &size_kb)
            .map_err(error_text)?;
        key.set_value("NoModify", &1u32).map_err(error_text)?;
        key.set_value("NoRepair", &1u32).map_err(error_text)?;
        Ok(())
    }

    pub fn remove_install_info(&self) -> Result<(), String> {
        delete_key_idempotent(&self.root, &self.software_key)
    }

    pub fn remove_uninstall_entry(&self) -> Result<(), String> {
        delete_key_idempotent(&self.root, &self.uninstall_subkey_path())
    }

    fn uninstall_subkey_path(&self) -> String {
        format!(r"{}\{}", self.uninstall_key, self.app_id)
    }
}

fn delete_key_idempotent(root: &RegKey, subkey: &str) -> Result<(), String> {
    match root.delete_subkey_all(subkey) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.to_string()),
    }
}

fn install_date_string(time: SYSTEMTIME) -> String {
    format!("{:04}{:02}{:02}", time.wYear, time.wMonth, time.wDay)
}

fn error_text(error: io::Error) -> String {
    error.to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::test_util::unique_suffix;
    use crate::constants::REGISTRY_KEY;
    use winreg::enums::RegType;

    struct TestRegistry {
        target: RegistryTarget,
        base_key: String,
    }

    impl TestRegistry {
        fn new() -> Self {
            let base_key = format!(r"Software\{}", unique_suffix("ColorCardInstallerTest"));
            let target = RegistryTarget {
                root: RegKey::predef(HKEY_CURRENT_USER),
                software_key: format!(r"{}\Software", base_key),
                uninstall_key: format!(r"{}\Uninstall", base_key),
                app_id: "{TEST-APP-ID}".to_string(),
            };
            Self { target, base_key }
        }
    }

    impl Drop for TestRegistry {
        fn drop(&mut self) {
            let root = RegKey::predef(HKEY_CURRENT_USER);
            let _ = root.delete_subkey_all(&self.base_key);
        }
    }

    fn assert_reg_sz(key: &RegKey, name: &str, expected: &str) {
        let raw = key.get_raw_value(name).unwrap_or_else(|e| panic!("{name}: {e}"));
        assert_eq!(raw.vtype, RegType::REG_SZ, "{name} 类型");
        let value: String = key.get_value(name).unwrap();
        assert_eq!(value, expected, "{name} 值");
    }

    fn assert_reg_dword(key: &RegKey, name: &str, expected: u32) {
        let raw = key.get_raw_value(name).unwrap_or_else(|e| panic!("{name}: {e}"));
        assert_eq!(raw.vtype, RegType::REG_DWORD, "{name} 类型");
        let value: u32 = key.get_value(name).unwrap();
        assert_eq!(value, expected, "{name} 值");
    }

    #[test]
    fn production_target_uses_contract_constants() {
        let target = RegistryTarget::production();
        assert_eq!(target.software_key, REGISTRY_KEY);
        assert_eq!(target.uninstall_key, UNINSTALL_KEY);
        assert_eq!(target.app_id, APP_ID);
    }

    #[test]
    fn write_read_and_remove_registry_entries() {
        let registry = TestRegistry::new();
        let target = &registry.target;
        let root = RegKey::predef(HKEY_CURRENT_USER);
        let install_dir = Path::new(r"C:\Program Files\取色卡");

        assert_eq!(target.get_install_path(), None);

        target.write_install_info(install_dir, "1.2.3").unwrap();
        assert_eq!(target.get_install_path(), Some(install_dir.to_path_buf()));

        let key = root.open_subkey(&target.software_key).unwrap();
        assert_reg_sz(&key, "AppId", &target.app_id);
        assert_reg_sz(&key, "InstallPath", r"C:\Program Files\取色卡");
        assert_reg_sz(&key, "Version", "1.2.3");
        assert_reg_sz(&key, "CompanyName", PUBLISHER);
        drop(key);

        target
            .write_uninstall_entry(install_dir, 12345, "1.2.3")
            .unwrap();
        let uninstall_key_path = format!(r"{}\{}", target.uninstall_key, target.app_id);
        let key = root.open_subkey(&uninstall_key_path).unwrap();
        assert_reg_sz(&key, "DisplayName", DISPLAY_NAME);
        assert_reg_sz(&key, "DisplayVersion", "1.2.3");
        assert_reg_sz(&key, "Publisher", PUBLISHER);
        let expected_date = install_date_string(unsafe { GetLocalTime() });
        assert_reg_sz(&key, "InstallDate", &expected_date);
        assert_eq!(expected_date.len(), 8);
        assert!(expected_date.bytes().all(|b| b.is_ascii_digit()));
        assert_reg_sz(&key, "InstallLocation", r"C:\Program Files\取色卡");
        assert_reg_sz(
            &key,
            "UninstallString",
            r#""C:\Program Files\取色卡\uninstall.exe""#,
        );
        assert_reg_sz(
            &key,
            "DisplayIcon",
            r"C:\Program Files\取色卡\Color Card.exe",
        );
        assert_reg_dword(&key, "EstimatedSize", 12345);
        assert_reg_dword(&key, "NoModify", 1);
        assert_reg_dword(&key, "NoRepair", 1);
        drop(key);

        target.remove_install_info().unwrap();
        assert!(root.open_subkey(&target.software_key).is_err());
        assert_eq!(target.get_install_path(), None);
        target.remove_install_info().unwrap();

        target.remove_uninstall_entry().unwrap();
        assert!(root.open_subkey(&uninstall_key_path).is_err());
        target.remove_uninstall_entry().unwrap();
    }

    #[test]
    fn get_install_path_ignores_missing_or_empty_values() {
        let registry = TestRegistry::new();
        let target = &registry.target;
        assert_eq!(target.get_install_path(), None);

        let (key, _) = target
            .root
            .create_subkey(&target.software_key)
            .unwrap();
        key.set_value("InstallPath", &String::new()).unwrap();
        assert_eq!(target.get_install_path(), None);
    }
}
