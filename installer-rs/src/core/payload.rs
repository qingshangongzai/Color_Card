use std::fs;
use std::io::{self, Cursor, Read, Seek};
use std::path::{Path, PathBuf};

use crate::constants::{PAYLOAD_APP_PREFIX, PORTABLE_MARKER};

pub const MISSING_PAYLOAD_ERROR: &str = "安装包不完整，请重新下载安装程序";
const EXTRACT_ERROR: &str = "程序文件解压失败";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PayloadMember {
    pub index: usize,
    pub relative: String,
    pub size: u64,
}

pub fn is_safe_member(name: &str) -> bool {
    let Some(relative) = name.strip_prefix(PAYLOAD_APP_PREFIX) else {
        return false;
    };
    is_safe_relative_path(relative)
}

pub fn is_safe_relative_path(relative: &str) -> bool {
    if relative.is_empty() || relative.starts_with('/') || relative.starts_with('\\') {
        return false;
    }
    if relative.contains(':') {
        return false;
    }

    let mut has_component = false;
    for component in relative.split(['/', '\\']) {
        if component.is_empty() || component == "." || component == ".." {
            return false;
        }
        if is_reserved_device_name(component) {
            return false;
        }
        has_component = true;
    }
    has_component
}

pub fn payload_file_sizes(payload: &[u8]) -> Option<Vec<u64>> {
    if payload.is_empty() {
        return None;
    }
    let mut archive = zip::ZipArchive::new(Cursor::new(payload)).ok()?;
    let members = collect_members(&mut archive).ok()?;
    if members.is_empty() {
        return None;
    }
    Some(members.into_iter().map(|member| member.size).collect())
}

pub fn payload_members(payload: &[u8]) -> Result<Vec<PayloadMember>, String> {
    if payload.is_empty() {
        return Err(MISSING_PAYLOAD_ERROR.to_string());
    }
    let mut archive = zip::ZipArchive::new(Cursor::new(payload))
        .map_err(|_| EXTRACT_ERROR.to_string())?;
    let members = collect_members(&mut archive)?;
    if members.is_empty() {
        return Err(EXTRACT_ERROR.to_string());
    }
    Ok(members)
}

pub fn extract_payload(
    payload: &[u8],
    dst: &Path,
    progress: &dyn Fn(u32, &str),
) -> Result<(), String> {
    extract_payload_checked(payload, dst, progress, &|_| Ok(()))
}

pub fn extract_payload_checked(
    payload: &[u8],
    dst: &Path,
    progress: &dyn Fn(u32, &str),
    before_write: &dyn Fn(&Path) -> Result<(), String>,
) -> Result<(), String> {
    if payload.is_empty() {
        return Err(MISSING_PAYLOAD_ERROR.to_string());
    }
    let mut archive = zip::ZipArchive::new(Cursor::new(payload))
        .map_err(|_| EXTRACT_ERROR.to_string())?;
    let members = collect_members(&mut archive)?;
    if members.is_empty() {
        return Err(EXTRACT_ERROR.to_string());
    }
    extract_members(&mut archive, &members, dst, progress, before_write)
}

fn collect_members<R: Read + Seek>(
    archive: &mut zip::ZipArchive<R>,
) -> Result<Vec<PayloadMember>, String> {
    let mut members = Vec::new();
    for index in 0..archive.len() {
        let file = archive
            .by_index(index)
            .map_err(|_| EXTRACT_ERROR.to_string())?;
        if file.is_dir() {
            continue;
        }
        let name = file
            .name()
            .map_err(|_| EXTRACT_ERROR.to_string())?
            .into_owned();
        let Some(relative) = name.strip_prefix(PAYLOAD_APP_PREFIX) else {
            continue;
        };
        if relative == PORTABLE_MARKER || !is_safe_member(&name) {
            continue;
        }
        members.push(PayloadMember {
            index,
            relative: relative.to_string(),
            size: file.size(),
        });
    }
    Ok(members)
}

fn extract_members<R: Read + Seek>(
    archive: &mut zip::ZipArchive<R>,
    members: &[PayloadMember],
    dst: &Path,
    progress: &dyn Fn(u32, &str),
    before_write: &dyn Fn(&Path) -> Result<(), String>,
) -> Result<(), String> {
    let total_bytes: u64 = members.iter().map(|member| member.size).sum();
    let mut extracted_bytes: u64 = 0;
    progress(0, "正在解压程序文件...");

    for member in members {
        let mut file = archive
            .by_index(member.index)
            .map_err(|_| EXTRACT_ERROR.to_string())?;
        let target = join_relative(dst, &member.relative);
        before_write(&target)?;
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent).map_err(|_| EXTRACT_ERROR.to_string())?;
        }
        let mut out = fs::File::create(&target).map_err(|_| EXTRACT_ERROR.to_string())?;
        let written = io::copy(&mut file, &mut out).map_err(|_| EXTRACT_ERROR.to_string())?;
        extracted_bytes = extracted_bytes.saturating_add(written);

        let percent = if total_bytes == 0 {
            100
        } else {
            (extracted_bytes.min(total_bytes) * 100 / total_bytes) as u32
        };
        progress(percent, &format!("正在解压程序文件... {percent}%"));
    }

    progress(100, "解压完成");
    Ok(())
}

pub(crate) fn join_relative(dst: &Path, relative: &str) -> PathBuf {
    let mut target = dst.to_path_buf();
    for component in relative.split(['/', '\\']) {
        target.push(component);
    }
    target
}

fn is_reserved_device_name(component: &str) -> bool {
    let stem = component
        .split('.')
        .next()
        .unwrap_or("")
        .trim_end_matches([' ', '.'])
        .to_ascii_uppercase();
    if matches!(stem.as_str(), "CON" | "PRN" | "AUX" | "NUL") {
        return true;
    }
    let bytes = stem.as_bytes();
    bytes.len() == 4
        && (stem.starts_with("COM") || stem.starts_with("LPT"))
        && (b'1'..=b'9').contains(&bytes[3])
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use super::*;
    use crate::core::test_util::{fixture_bytes, TempDir};

    #[test]
    fn safe_member_accepts_valid_app_entries() {
        assert!(is_safe_member("app/Color Card.exe"));
        assert!(is_safe_member("app/sub/data.txt"));
        assert!(is_safe_member("app/console.txt"));
    }

    #[test]
    fn safe_member_rejects_escape_root_drive_and_reserved_names() {
        for bad in [
            "app/",
            "app/..",
            "app/../x",
            "app/a/../x",
            "app/a\\..\\x",
            "app/C:/x",
            "app//x",
            r"app\\server\share\x",
            "app/foo:bar",
            "app/CON",
            "app/nul.txt",
            "app/sub/COM1.log",
            "app/sub/LPT9",
            "app/PRN.",
            "../app/x",
            "appx/file.txt",
        ] {
            assert!(!is_safe_member(bad), "应拒绝: {bad}");
        }
    }

    #[test]
    fn extract_valid_lzma_fixture_flattens_and_tracks_progress() {
        let temp = TempDir::new("payload-valid");
        let dst = temp.path().join("install");
        let payload = fixture_bytes("payload_valid_lzma.zip");
        let events = RefCell::new(Vec::<(u32, String)>::new());

        extract_payload(&payload, &dst, &|percent, message| {
            events.borrow_mut().push((percent, message.to_string()));
        })
        .unwrap();

        assert_eq!(
            fs::read(dst.join("Color Card.exe")).unwrap(),
            b"fake-app-exe-bytes".repeat(64)
        );
        assert_eq!(
            fs::read_to_string(dst.join("sub").join("data.txt")).unwrap(),
            "嵌套文件"
        );
        let empty = dst.join("sub").join("deep").join("empty.bin");
        assert!(empty.exists());
        assert_eq!(fs::read(&empty).unwrap(), b"");
        assert!(!dst.join("launcher.exe").exists());
        assert!(!dst.join(".portable").exists());
        assert!(!dst.join("app").exists());

        let events = events.into_inner();
        let percents: Vec<u32> = events.iter().map(|(p, _)| *p).collect();
        assert_eq!(percents, vec![0, 98, 100, 100, 100]);
        assert!(percents.windows(2).all(|w| w[0] <= w[1]));
        assert_eq!(events[0].1, "正在解压程序文件...");
        assert_eq!(events[1].1, "正在解压程序文件... 98%");
        assert_eq!(events.last().unwrap().1, "解压完成");
    }

    #[test]
    fn extract_invalid_members_are_not_written() {
        let temp = TempDir::new("payload-invalid");
        let dst = temp.path().join("install");
        let payload = fixture_bytes("payload_invalid_members_lzma.zip");

        extract_payload(&payload, &dst, &|_, _| {}).unwrap();

        assert_eq!(fs::read_to_string(dst.join("safe.txt")).unwrap(), "ok");
        for written in [
            dst.join("escape.txt"),
            fmt_path(temp.path(), "escape.txt"),
            dst.join("drive.txt"),
            dst.join("rooted.txt"),
            dst.join("escape2.txt"),
            fmt_path(temp.path(), "escape2.txt"),
            dst.join("CON"),
            dst.join("nul.txt"),
            dst.join("sub").join("COM1.log"),
            dst.join("colon:name.txt"),
        ] {
            assert!(!written.exists(), "非法条目不应写出: {}", written.display());
        }
        let files = collect_files(&dst);
        assert_eq!(files, vec!["safe.txt".to_string()]);
    }

    #[test]
    fn extract_rejects_empty_corrupt_and_missing_app_payloads() {
        let temp = TempDir::new("payload-errors");
        let dst = temp.path().join("install");
        let record = |_: u32, _: &str| {};

        assert_eq!(
            extract_payload(b"", &dst, &record),
            Err("安装包不完整，请重新下载安装程序".to_string())
        );
        assert_eq!(
            extract_payload(b"not a zip archive", &dst, &record),
            Err("程序文件解压失败".to_string())
        );
        assert_eq!(
            extract_payload(&fixture_bytes("payload_no_app_stored.zip"), &dst, &record),
            Err("程序文件解压失败".to_string())
        );
        assert_eq!(
            extract_payload(&fixture_bytes("payload_only_marker_lzma.zip"), &dst, &record),
            Err("程序文件解压失败".to_string())
        );
        assert!(!dst.exists());
    }

    #[test]
    fn payload_file_sizes_cover_only_extractable_members() {
        let mut sizes = payload_file_sizes(&fixture_bytes("payload_valid_lzma.zip")).unwrap();
        sizes.sort_unstable();
        assert_eq!(sizes, vec![0, 12, 1152]);
        assert_eq!(
            payload_file_sizes(&fixture_bytes("payload_invalid_members_lzma.zip")),
            Some(vec![2])
        );
        assert_eq!(
            payload_file_sizes(&fixture_bytes("payload_only_marker_lzma.zip")),
            None
        );
        assert_eq!(payload_file_sizes(b""), None);
        assert_eq!(payload_file_sizes(b"not a zip"), None);
    }

    #[test]
    fn payload_members_match_extractable_entries() {
        let members = payload_members(&fixture_bytes("payload_valid_lzma.zip")).unwrap();
        let mut names: Vec<&str> = members.iter().map(|m| m.relative.as_str()).collect();
        names.sort_unstable();
        assert_eq!(
            names,
            vec!["Color Card.exe", "sub/data.txt", "sub/deep/empty.bin"]
        );
        let mut sizes: Vec<u64> = members.iter().map(|m| m.size).collect();
        sizes.sort_unstable();
        assert_eq!(sizes, vec![0, 12, 1152]);
        assert_eq!(
            payload_members(b""),
            Err(MISSING_PAYLOAD_ERROR.to_string())
        );
        assert_eq!(
            payload_members(b"not a zip"),
            Err(EXTRACT_ERROR.to_string())
        );
        assert_eq!(
            payload_members(&fixture_bytes("payload_only_marker_lzma.zip")),
            Err(EXTRACT_ERROR.to_string())
        );
    }

    #[test]
    fn safe_relative_path_rejects_unsafe_entries_without_prefix() {
        assert!(is_safe_relative_path("Color Card.exe"));
        assert!(is_safe_relative_path("sub/data.txt"));
        for bad in [
            "",
            "/rooted.txt",
            "\\rooted.txt",
            "C:/drive.txt",
            "../escape.txt",
            "sub/../escape.txt",
            "sub//file.txt",
            "sub/file:stream",
            "CON",
            "sub/COM1.log",
        ] {
            assert!(!is_safe_relative_path(bad), "应拒绝: {bad}");
        }
    }

    fn fmt_path(base: &Path, name: &str) -> PathBuf {
        base.join(name)
    }

    fn collect_files(root: &Path) -> Vec<String> {
        fn walk(root: &Path, dir: &Path, out: &mut Vec<String>) {
            for entry in fs::read_dir(dir).unwrap().flatten() {
                let path = entry.path();
                if path.is_dir() {
                    walk(root, &path, out);
                } else {
                    out.push(
                        path.strip_prefix(root)
                            .unwrap()
                            .to_string_lossy()
                            .replace('\\', "/"),
                    );
                }
            }
        }
        let mut out = Vec::new();
        walk(root, root, &mut out);
        out.sort();
        out
    }
}
