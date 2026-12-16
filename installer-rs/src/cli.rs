use std::path::PathBuf;

use crate::core::shell;

pub fn split_option(arg: &str) -> Option<(&str, &str)> {
    let rest = arg.strip_prefix("--")?;
    rest.split_once('=')
}

pub fn dequote(value: &str) -> String {
    let trimmed = value.trim();
    if trimmed.len() >= 2 && trimmed.starts_with('"') && trimmed.ends_with('"') {
        trimmed[1..trimmed.len() - 1].to_string()
    } else {
        trimmed.to_string()
    }
}

pub fn parse_cli_path(value: &str, label: &str) -> Result<PathBuf, String> {
    let text = dequote(value);
    if text.contains('"') {
        return Err(format!("{label}不能包含引号"));
    }
    shell::normalize_install_dir(&text).map_err(|error| format!("{label}无效: {error}"))
}
