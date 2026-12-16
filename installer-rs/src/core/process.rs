use std::mem::size_of;
use std::path::Path;

use windows::core::PWSTR;
use windows::Win32::Foundation::{CloseHandle, HANDLE};
use windows::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
};
use windows::Win32::System::Threading::{
    OpenProcess, QueryFullProcessImageNameW, TerminateProcess, WaitForSingleObject,
    PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE, PROCESS_TERMINATE,
};

use crate::core::shell::normalize_path_for_compare;

const KILL_WAIT_TIMEOUT_MS: u32 = 5_000;

pub fn app_processes(install_dir: &Path, exe_name: &str) -> Vec<u32> {
    let expected = normalize_path_for_compare(&install_dir.join(exe_name));
    let current_pid = std::process::id();
    let mut entries = snapshot_processes();
    let parent_pid = entries
        .iter()
        .find(|(pid, _)| *pid == current_pid)
        .map(|(_, parent)| *parent);

    entries.retain(|(pid, _)| *pid != current_pid && Some(*pid) != parent_pid);
    entries
        .into_iter()
        .filter_map(|(pid, _)| {
            let image = query_image_path(pid)?;
            let image = normalize_path_for_compare(Path::new(&image));
            (image == expected).then_some(pid)
        })
        .collect()
}

pub fn kill_app_processes(install_dir: &Path, exe_name: &str) {
    for pid in app_processes(install_dir, exe_name) {
        unsafe {
            let Ok(handle) =
                OpenProcess(PROCESS_TERMINATE | PROCESS_SYNCHRONIZE, false, pid)
            else {
                continue;
            };
            let handle = OwnedHandle(handle);
            let _ = TerminateProcess(handle.0, 1);
            let _ = WaitForSingleObject(handle.0, KILL_WAIT_TIMEOUT_MS);
        }
    }
}

fn snapshot_processes() -> Vec<(u32, u32)> {
    let mut entries = Vec::new();
    unsafe {
        let Ok(snapshot) = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) else {
            return entries;
        };
        let snapshot = OwnedHandle(snapshot);
        let mut entry = PROCESSENTRY32W {
            dwSize: size_of::<PROCESSENTRY32W>() as u32,
            ..Default::default()
        };
        if Process32FirstW(snapshot.0, &mut entry).is_err() {
            return entries;
        }
        loop {
            entries.push((entry.th32ProcessID, entry.th32ParentProcessID));
            if Process32NextW(snapshot.0, &mut entry).is_err() {
                break;
            }
        }
    }
    entries
}

fn query_image_path(pid: u32) -> Option<String> {
    unsafe {
        let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
        let handle = OwnedHandle(handle);
        let mut buffer = vec![0u16; 32_768];
        let mut length = buffer.len() as u32;
        QueryFullProcessImageNameW(
            handle.0,
            PROCESS_NAME_WIN32,
            PWSTR(buffer.as_mut_ptr()),
            &mut length,
        )
        .ok()?;
        buffer.truncate(length as usize);
        Some(String::from_utf16_lossy(&buffer))
    }
}

struct OwnedHandle(HANDLE);

impl Drop for OwnedHandle {
    fn drop(&mut self) {
        unsafe {
            let _ = CloseHandle(self.0);
        }
    }
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::process::{Command, Stdio};
    use std::time::{Duration, Instant};

    use super::*;
    use crate::constants::APP_EXE_NAME;
    use crate::core::test_util::TempDir;

    #[test]
    fn sleep_helper() {
        if std::env::var_os("CC_TEST_SLEEP_HELPER").is_some() {
            std::thread::sleep(Duration::from_secs(30));
        }
    }

    #[test]
    fn matches_spawned_process_by_full_image_path_and_terminates_it() {
        let temp = TempDir::new("process-match");
        let exe_copy = temp.path().join(APP_EXE_NAME);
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

        let deadline = Instant::now() + Duration::from_secs(10);
        let mut pids = Vec::new();
        while Instant::now() < deadline {
            pids = app_processes(temp.path(), APP_EXE_NAME);
            if pids.contains(&pid) {
                break;
            }
            if let Ok(Some(status)) = child.try_wait() {
                panic!("helper exited early: {status:?}");
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(pids.contains(&pid), "未匹配到子进程 {pid}: {pids:?}");
        assert!(!app_processes(temp.path(), "Other.exe").contains(&pid));

        kill_app_processes(temp.path(), APP_EXE_NAME);

        let deadline = Instant::now() + Duration::from_secs(5);
        let status = loop {
            match child.try_wait().unwrap() {
                Some(status) => break status,
                None if Instant::now() >= deadline => {
                    let _ = child.kill();
                    let _ = child.wait();
                    panic!("子进程未被终止");
                }
                None => std::thread::sleep(Duration::from_millis(50)),
            }
        };
        assert!(!status.success());
        assert!(!app_processes(temp.path(), APP_EXE_NAME).contains(&pid));
    }

    #[test]
    fn excludes_current_process_even_when_image_path_matches() {
        let exe = std::env::current_exe().unwrap();
        let dir = exe.parent().unwrap();
        let name = exe.file_name().unwrap().to_string_lossy().into_owned();
        let pids = app_processes(dir, &name);
        assert!(!pids.contains(&std::process::id()));
    }

    #[test]
    fn compare_path_ignores_case_and_trailing_separators() {
        assert_eq!(
            normalize_path_for_compare(Path::new(r"C:\App\Color Card.exe")),
            normalize_path_for_compare(Path::new("c:/app/color card.exe"))
        );
        assert_eq!(
            normalize_path_for_compare(Path::new(r"C:\App\")),
            normalize_path_for_compare(Path::new(r"c:\app"))
        );
    }

    #[test]
    fn excludes_parent_process_even_when_image_path_matches() {
        let current_pid = std::process::id();
        let entries = snapshot_processes();
        let parent_pid = entries
            .iter()
            .find(|(pid, _)| *pid == current_pid)
            .map(|(_, parent)| *parent)
            .expect("当前进程应在 ToolHelp 快照中");
        assert_ne!(parent_pid, 0);
        let parent_image = query_image_path(parent_pid).expect("应能读取父进程镜像路径");
        let parent_path = Path::new(&parent_image);
        let parent_dir = parent_path.parent().expect("父进程镜像应有父目录");
        let parent_name = parent_path
            .file_name()
            .expect("父进程镜像应有文件名")
            .to_string_lossy();
        let pids = app_processes(parent_dir, &parent_name);
        assert!(!pids.contains(&parent_pid));
    }
}
