use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

use winreg::enums::HKEY_CURRENT_USER;
use winreg::RegKey;

use crate::core::registry::RegistryTarget;

static COUNTER: AtomicU64 = AtomicU64::new(0);

pub(crate) fn unique_suffix(prefix: &str) -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let counter = COUNTER.fetch_add(1, Ordering::SeqCst);
    format!("{prefix}-{}-{nanos}-{counter}", std::process::id())
}

pub(crate) struct TempDir {
    path: std::path::PathBuf,
}

impl TempDir {
    pub(crate) fn new(prefix: &str) -> Self {
        let path = std::env::temp_dir().join(format!("cc-test-{}", unique_suffix(prefix)));
        std::fs::create_dir_all(&path).expect("创建测试临时目录失败");
        Self { path }
    }

    pub(crate) fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.path);
    }
}

pub(crate) fn fixture_bytes(name: &str) -> Vec<u8> {
    let path = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("fixtures")
        .join(name);
    std::fs::read(&path).unwrap_or_else(|e| panic!("读取夹具 {} 失败: {e}", path.display()))
}

pub(crate) fn create_junction(link: &Path, target: &Path) {
    let status = std::process::Command::new("cmd")
        .args(["/C", "mklink", "/J"])
        .arg(link)
        .arg(target)
        .status()
        .expect("启动 mklink 失败");
    assert!(
        status.success(),
        "创建目录联接失败：{} -> {}",
        link.display(),
        target.display()
    );
}

pub(crate) struct TestRegistry {
    base_key: String,
    software_key: String,
    uninstall_key: String,
    app_id: String,
}

impl TestRegistry {
    pub(crate) fn new() -> Self {
        let base_key = format!(r"Software\{}", unique_suffix("ColorCardInstallerTest"));
        Self {
            software_key: format!(r"{}\Software", base_key),
            uninstall_key: format!(r"{}\Uninstall", base_key),
            app_id: "{TEST-APP-ID}".to_string(),
            base_key,
        }
    }

    pub(crate) fn target(&self) -> RegistryTarget {
        RegistryTarget {
            root: RegKey::predef(HKEY_CURRENT_USER),
            software_key: self.software_key.clone(),
            uninstall_key: self.uninstall_key.clone(),
            app_id: self.app_id.clone(),
        }
    }
}

impl Drop for TestRegistry {
    fn drop(&mut self) {
        let root = RegKey::predef(HKEY_CURRENT_USER);
        let _ = root.delete_subkey_all(&self.base_key);
    }
}
