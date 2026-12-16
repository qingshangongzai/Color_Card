use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde::{Deserialize, Serialize};

use crate::constants::{ERROR_LOG_FILE_NAME, PROGRESS_FILE_PREFIX};

pub const POLL_INTERVAL: Duration = Duration::from_millis(200);

#[derive(Serialize, Deserialize, Clone, Debug, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Progress {
    pub step: String,
    pub percent: u32,
    pub message: String,
    pub done: bool,
    pub error: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub warnings: Vec<String>,
}

impl Progress {
    pub fn new(step: &str, percent: u32, message: impl Into<String>) -> Self {
        Self {
            step: step.to_string(),
            percent,
            message: message.into(),
            done: false,
            error: None,
            warnings: Vec::new(),
        }
    }

    pub fn done(step: &str, percent: u32, message: impl Into<String>) -> Self {
        Self {
            step: step.to_string(),
            percent,
            message: message.into(),
            done: true,
            error: None,
            warnings: Vec::new(),
        }
    }

    pub fn error(percent: u32, error: impl Into<String>) -> Self {
        let error = error.into();
        Self {
            step: "error".to_string(),
            percent,
            message: error.clone(),
            done: true,
            error: Some(error),
            warnings: Vec::new(),
        }
    }
}

pub fn progress_file_path(pid: u32) -> PathBuf {
    std::env::temp_dir().join(format!("{PROGRESS_FILE_PREFIX}{pid}.json"))
}

pub fn write_progress(path: &Path, progress: &Progress) -> Result<(), String> {
    let tmp_path = tmp_path_for(path);
    let data = serde_json::to_vec(progress).map_err(|error| error.to_string())?;
    fs::write(&tmp_path, data).map_err(|error| format!("写入进度文件失败: {error}"))?;
    fs::rename(&tmp_path, path).map_err(|error| format!("替换进度文件失败: {error}"))
}

pub fn read_progress(path: &Path) -> Option<Progress> {
    let bytes = fs::read(path).ok()?;
    serde_json::from_slice(&bytes).ok()
}

pub fn cleanup_progress(path: &Path) {
    let _ = fs::remove_file(path);
    let _ = fs::remove_file(tmp_path_for(path));
}

pub struct ProgressPoller {
    path: PathBuf,
    last: Option<Progress>,
}

impl ProgressPoller {
    pub fn new(path: impl Into<PathBuf>) -> Self {
        Self {
            path: path.into(),
            last: None,
        }
    }

    pub fn poll(&mut self) -> Option<Progress> {
        let current = read_progress(&self.path)?;
        if self.last.as_ref() == Some(&current) {
            return None;
        }
        self.last = Some(current.clone());
        Some(current)
    }

    pub fn last(&self) -> Option<&Progress> {
        self.last.as_ref()
    }
}

pub fn append_error_log(message: &str) {
    let path = std::env::temp_dir().join(ERROR_LOG_FILE_NAME);
    append_log_line(&path, message);
}

fn append_log_line(path: &Path, message: &str) {
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(file, "{message}");
    }
}

fn tmp_path_for(path: &Path) -> PathBuf {
    let mut text = path.as_os_str().to_os_string();
    text.push(".tmp");
    PathBuf::from(text)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::test_util::TempDir;

    #[test]
    fn progress_roundtrip_uses_atomic_replace_and_camel_case_json() {
        let temp = TempDir::new("progress-roundtrip");
        let path = temp.path().join("progress.json");
        let first = Progress::new("extract", 42, "正在解压程序文件...");

        write_progress(&path, &first).unwrap();
        assert!(!tmp_path_for(&path).exists());
        let text = fs::read_to_string(&path).unwrap();
        assert!(text.contains("\"step\":\"extract\""));
        assert!(text.contains("\"percent\":42"));
        assert!(text.contains("\"done\":false"));
        assert!(text.contains("\"error\":null"));
        assert!(!text.contains("warnings"));
        assert_eq!(read_progress(&path), Some(first));

        let failed = Progress::error(80, "注册表写入失败");
        write_progress(&path, &failed).unwrap();
        assert!(!tmp_path_for(&path).exists());
        assert_eq!(read_progress(&path), Some(failed));
    }

    #[test]
    fn warnings_serialize_only_when_present_and_roundtrip() {
        let temp = TempDir::new("progress-warnings");
        let path = temp.path().join("progress.json");
        let mut done = Progress::done("done", 100, "卸载完成！");
        done.warnings = vec!["卸载完成，但用户配置未能删除，请手动删除 X".to_string()];
        write_progress(&path, &done).unwrap();
        let text = fs::read_to_string(&path).unwrap();
        assert!(text.contains("\"warnings\":[\"卸载完成，但用户配置未能删除，请手动删除 X\"]"));
        assert_eq!(read_progress(&path), Some(done));

        let legacy = r#"{"step":"done","percent":100,"message":"卸载完成！","done":true,"error":null}"#;
        fs::write(&path, legacy).unwrap();
        let parsed = read_progress(&path).unwrap();
        assert!(parsed.warnings.is_empty());
    }

    #[test]
    fn read_progress_tolerates_missing_and_corrupt_files() {
        let temp = TempDir::new("progress-corrupt");
        assert_eq!(read_progress(&temp.path().join("missing.json")), None);

        let corrupt = temp.path().join("corrupt.json");
        fs::write(&corrupt, b"{not json").unwrap();
        assert_eq!(read_progress(&corrupt), None);
    }

    #[test]
    fn poller_emits_only_changed_progress_and_cleanup_removes_files() {
        let temp = TempDir::new("progress-poller");
        let path = temp.path().join("progress.json");
        let mut poller = ProgressPoller::new(&path);
        assert_eq!(poller.poll(), None);

        let first = Progress::new("close", 0, "正在准备安装...");
        write_progress(&path, &first).unwrap();
        assert_eq!(poller.poll(), Some(first.clone()));
        assert_eq!(poller.poll(), None);
        assert_eq!(poller.last(), Some(&first));

        let second = Progress::done("done", 100, "安装完成！");
        write_progress(&path, &second).unwrap();
        assert_eq!(poller.poll(), Some(second.clone()));
        assert_eq!(poller.last(), Some(&second));

        cleanup_progress(&path);
        assert!(!path.exists());
    }

    #[test]
    fn progress_file_path_uses_temp_prefix_and_pid() {
        let path = progress_file_path(1234);
        let name = path.file_name().unwrap().to_string_lossy();
        assert_eq!(name, format!("{PROGRESS_FILE_PREFIX}1234.json"));
        assert_eq!(path.parent().unwrap(), std::env::temp_dir());
    }

    #[test]
    fn append_log_line_appends_each_message() {
        let temp = TempDir::new("progress-log");
        let path = temp.path().join("error.log");
        append_log_line(&path, "第一行");
        append_log_line(&path, "第二行");
        assert_eq!(fs::read_to_string(&path).unwrap(), "第一行\n第二行\n");
    }
}
