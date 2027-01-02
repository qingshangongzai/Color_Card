use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::core::payload;

pub const MANIFEST_FILE_NAME: &str = "install-manifest.json";

const MANIFEST_WRITE_ERROR: &str = "写入安装清单失败";
const MANIFEST_SERIALIZE_ERROR: &str = "序列化安装清单失败";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ManifestEntry {
    pub relative: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Manifest {
    pub entries: Vec<ManifestEntry>,
}

pub fn manifest_path(install_dir: &Path) -> PathBuf {
    install_dir.join(MANIFEST_FILE_NAME)
}

pub fn write_manifest(install_dir: &Path, manifest: &Manifest) -> Result<(), String> {
    let content = serde_json::to_string(manifest)
        .map_err(|_| MANIFEST_SERIALIZE_ERROR.to_string())?;
    fs::write(manifest_path(install_dir), content)
        .map_err(|error| format!("{MANIFEST_WRITE_ERROR}：{error}"))
}

/// 清单缺失、解析失败、结构非法或任一条目路径非法时返回 None。
pub fn read_manifest(install_dir: &Path) -> Option<Manifest> {
    let content = fs::read_to_string(manifest_path(install_dir)).ok()?;
    let manifest: Manifest = serde_json::from_str(&content).ok()?;
    manifest
        .entries
        .iter()
        .all(|entry| is_safe_entry(&entry.relative))
        .then_some(manifest)
}

pub fn is_safe_entry(relative: &str) -> bool {
    payload::is_safe_relative_path(relative)
}

pub fn manifest_from_members(members: &[payload::PayloadMember]) -> Manifest {
    Manifest {
        entries: members
            .iter()
            .map(|member| ManifestEntry {
                relative: member.relative.replace('\\', "/"),
            })
            .collect(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::constants::APP_EXE_NAME;
    use crate::core::test_util::{fixture_bytes, TempDir};

    #[test]
    fn write_and_read_manifest_round_trips_entries() {
        let temp = TempDir::new("manifest-roundtrip");
        let install_dir = temp.path().join("install");
        fs::create_dir_all(&install_dir).unwrap();
        let manifest = Manifest {
            entries: vec![
                ManifestEntry {
                    relative: APP_EXE_NAME.to_string(),
                },
                ManifestEntry {
                    relative: "sub/data.txt".to_string(),
                },
            ],
        };

        write_manifest(&install_dir, &manifest).unwrap();

        assert_eq!(manifest_path(&install_dir), install_dir.join(MANIFEST_FILE_NAME));
        assert_eq!(read_manifest(&install_dir), Some(manifest));
    }

    #[test]
    fn write_manifest_uses_only_relative_entries() {
        let temp = TempDir::new("manifest-shape");
        let install_dir = temp.path().join("install");
        fs::create_dir_all(&install_dir).unwrap();
        let members = payload::payload_members(&fixture_bytes("payload_valid_lzma.zip")).unwrap();
        let manifest = manifest_from_members(&members);

        write_manifest(&install_dir, &manifest).unwrap();

        let raw: serde_json::Value = serde_json::from_str(
            &fs::read_to_string(manifest_path(&install_dir)).unwrap(),
        )
        .unwrap();
        let entries = raw["entries"].as_array().unwrap();
        let mut relatives: Vec<&str> = entries
            .iter()
            .map(|entry| entry["relative"].as_str().unwrap())
            .collect();
        relatives.sort_unstable();
        assert_eq!(
            relatives,
            vec![APP_EXE_NAME, "sub/data.txt", "sub/deep/empty.bin"]
        );
        assert!(entries
            .iter()
            .all(|entry| entry.as_object().unwrap().len() == 1));
        assert!(!entries
            .iter()
            .any(|entry| entry["relative"] == MANIFEST_FILE_NAME));
    }

    #[test]
    fn read_manifest_returns_none_when_missing_or_corrupt() {
        let temp = TempDir::new("manifest-corrupt");
        let install_dir = temp.path().join("install");
        assert_eq!(read_manifest(&install_dir), None);

        fs::create_dir_all(&install_dir).unwrap();
        for content in [
            "not json",
            "{}",
            "{\"entries\":null}",
            "{\"entries\":[{\"relative\":1}]}",
            "{\"entries\":[{}]}",
        ] {
            fs::write(manifest_path(&install_dir), content).unwrap();
            assert_eq!(
                read_manifest(&install_dir),
                None,
                "应拒绝结构非法的清单: {content}"
            );
        }
    }

    #[test]
    fn read_manifest_rejects_whole_manifest_with_unsafe_entry() {
        let temp = TempDir::new("manifest-unsafe");
        let install_dir = temp.path().join("install");
        fs::create_dir_all(&install_dir).unwrap();
        for bad in [
            "../escape.txt",
            "/rooted.txt",
            "C:/drive.txt",
            "sub/a:stream",
            "CON",
            "sub/../x",
        ] {
            let manifest = Manifest {
                entries: vec![
                    ManifestEntry {
                        relative: APP_EXE_NAME.to_string(),
                    },
                    ManifestEntry {
                        relative: bad.to_string(),
                    },
                ],
            };
            fs::write(
                manifest_path(&install_dir),
                serde_json::to_string(&manifest).unwrap(),
            )
            .unwrap();
            assert_eq!(read_manifest(&install_dir), None, "应拒绝条目: {bad}");
        }
    }

    #[test]
    fn safe_entry_uses_shared_relative_path_rules() {
        assert!(is_safe_entry(APP_EXE_NAME));
        assert!(is_safe_entry("sub/data.txt"));
        assert!(!is_safe_entry(""));
        assert!(!is_safe_entry("../escape.txt"));
        assert!(!is_safe_entry("sub/file:stream"));
        assert!(!is_safe_entry("sub/CON"));
    }
}
