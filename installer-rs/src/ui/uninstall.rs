//! 卸载器界面：确认页、进度页、空态与卸载流程。

use std::ffi::c_void;
use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, Receiver};

use windows::core::PCWSTR;
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
use windows::Win32::Graphics::Dwm::{
    DwmSetWindowAttribute, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND,
};
use windows::Win32::Graphics::Gdi::{
    BeginPaint, ClientToScreen, EndPaint, InvalidateRect, UpdateWindow, PAINTSTRUCT,
};
use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::{
    GetDpiForSystem, GetDpiForWindow, SetProcessDpiAwarenessContext,
    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetKeyState, ReleaseCapture, SetCapture, VK_ESCAPE, VK_RETURN, VK_SHIFT, VK_SPACE, VK_TAB,
};
use windows::Win32::UI::Shell::SetCurrentProcessExplicitAppUserModelID;
use windows::Win32::UI::WindowsAndMessaging::*;

use crate::constants::{
    APP_EXE_NAME, AUMID_UNINSTALL, ERROR_LOG_FILE_NAME, WINDOW_CLASS_UNINSTALL,
    WINDOW_TITLE_UNINSTALL,
};
use crate::core::flow;
use crate::core::install_fs;
use crate::core::process::app_processes;
use crate::core::registry::RegistryTarget;
use crate::core::shell;
use crate::core::uninstall;
use crate::elevation;
use crate::progress::{self, ProgressPoller};
use crate::ui::d2d::{Gfx, Rect};
use crate::ui::dialog::{self, DialogSpec};
use crate::ui::install::{load_window_icon, to_wide};
use crate::ui::text::{Align, Text};
use crate::ui::theme;
use crate::ui::widgets::{Id, Page, Painter, UiSnap, TITLEBAR_H, wrap_text};

const WIN_W: f32 = 440.0;
const WIN_H_NOT_FOUND: f32 = 230.0;
const WIN_H_PROGRESS: f32 = 120.0;
const ID_TIMER_POLL: usize = 3;
const ID_TIMER_CLOSE: usize = 4;
const WM_UI_EVENT: u32 = 0x8000 + 1;
const SUCCESS_CLOSE_DELAY_MS: u32 = 1000;
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const FAIL_TEXT_TOP: f32 = 40.0;
const FAIL_TEXT_FONT: f32 = 12.0;
const FAIL_TEXT_WIDTH: f32 = 400.0;
const FAIL_TEXT_LINE_H: f32 = 18.0;
const FAIL_BUTTON_W: f32 = 80.0;
const FAIL_BUTTON_H: f32 = 32.0;
const FAIL_BOTTOM_MARGIN: f32 = 10.0;
const FAIL_GAP: f32 = 10.0;
const WARNING_TEXT_TOP: f32 = 110.0;
const CONFIRM_BODY_TOP: f32 = 80.0;
const CONFIRM_BODY_FONT: f32 = 13.0;
const CONFIRM_BODY_LINE_H: f32 = 18.0;
const CONFIRM_BODY_WIDTH: f32 = 400.0;
const CONFIRM_CHECKBOX_GAP: f32 = 18.0;
const CONFIRM_CHECKBOX_SIZE: f32 = 20.0;
const CONFIRM_ACTION_GAP: f32 = 28.0;
const CONFIRM_BUTTON_H: f32 = 32.0;
const CONFIRM_BOTTOM: f32 = 22.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum UiPage {
    Confirm,
    Progress,
    NotFound,
}

enum UiEvent {
    WorkerDone(Result<u32, String>),
}

struct App {
    hwnd: HWND,
    gfx: Gfx,
    text: Text,
    dark: bool,
    page: UiPage,
    hover: Option<Id>,
    pressed: Option<Id>,
    focus: Option<Id>,
    checks: [bool; 3],
    progress: f32,
    hits: Vec<(Id, Rect)>,
    scale: f32,
    title: String,
    status: String,
    failed: bool,
    working: bool,
    warnings: Vec<String>,
    has_user_config: bool,
    has_valid_manifest: bool,
    uninstall_file_count: usize,
    uninstall_total_bytes: u64,
    confirm_height: f32,
    drag: Option<(i32, i32, i32, i32)>,
    install_dir: Option<PathBuf>,
    rx: Option<Receiver<UiEvent>>,
    poller: Option<ProgressPoller>,
    progress_file: Option<PathBuf>,
    progress_height: f32,
}

pub fn run_uninstall_entry(args: &[String]) -> i32 {
    let parsed = match uninstall::parse_uninstall_ui_args(args) {
        Ok(parsed) => parsed,
        Err(error) => {
            progress::append_error_log(&format!("卸载程序参数解析失败: {error}"));
            return 1;
        }
    };
    if let Some(dir) = parsed.install_dir {
        run_uninstall_ui(Some(dir));
        return 0;
    }
    let current_exe = match std::env::current_exe() {
        Ok(path) => path,
        Err(error) => {
            progress::append_error_log(&format!("获取卸载程序路径失败: {error}"));
            return 1;
        }
    };
    let registry = RegistryTarget::production();
    let install_dir = match current_exe.parent() {
        Some(self_dir)
            if uninstall::should_relaunch_from_install_dir(
                self_dir,
                registry.get_install_path().as_deref(),
            ) =>
        {
            match uninstall::prepare_temp_copy_and_relaunch(
                &current_exe,
                self_dir,
                &std::env::temp_dir(),
            ) {
                Ok(_) => return 0,
                Err(error) => {
                    let com_initialized = unsafe {
                        let _ = SetProcessDpiAwarenessContext(
                            DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
                        );
                        CoInitializeEx(None, COINIT_APARTMENTTHREADED).is_ok()
                    };
                    dialog::alert(None, &DialogSpec::new(WINDOW_TITLE_UNINSTALL, &error));
                    if com_initialized {
                        unsafe { CoUninitialize() };
                    }
                    Some(self_dir.to_path_buf())
                }
            }
        }
        Some(self_dir) => uninstall::detect_install_dir(self_dir, &registry),
        None => None,
    };
    run_uninstall_ui(install_dir);
    0
}

fn run_uninstall_ui(install_dir: Option<PathBuf>) {
    unsafe {
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let aumid = to_wide(AUMID_UNINSTALL);
        let _ = SetCurrentProcessExplicitAppUserModelID(PCWSTR(aumid.as_ptr()));

        let Ok(module) = GetModuleHandleW(None) else {
            return;
        };
        let hinstance = HINSTANCE(module.0);
        let class_name = to_wide(WINDOW_CLASS_UNINSTALL);
        let wc = WNDCLASSW {
            style: CS_HREDRAW | CS_VREDRAW,
            lpfnWndProc: Some(wndproc),
            hInstance: hinstance,
            lpszClassName: PCWSTR(class_name.as_ptr()),
            hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
            ..Default::default()
        };
        if RegisterClassW(&wc) == 0 {
            return;
        }

        let mut text = Text::new().expect("DirectWrite factory");
        let has_user_config = shell::user_config_dir()
            .map(|path| path.exists())
            .unwrap_or(false);
        let (has_valid_manifest, uninstall_file_count, uninstall_total_bytes) =
            match &install_dir {
                Some(dir) => {
                    let plan = uninstall::plan_uninstall(dir);
                    (
                        uninstall::has_valid_manifest(dir),
                        plan.files.len(),
                        plan.total_bytes,
                    )
                }
                None => (true, 0, 0),
            };
        let confirm_height = confirm_page_height(
            &mut text,
            has_valid_manifest,
            has_user_config,
            uninstall_file_count,
            uninstall_total_bytes,
        );

        let dpi = GetDpiForSystem().max(96) as f32;
        let scale = dpi / 96.0;
        let width = (WIN_W * scale).round() as i32;
        let initial_height = if install_dir.is_some() {
            confirm_height
        } else {
            WIN_H_NOT_FOUND
        };
        let height = (initial_height * scale).round() as i32;
        let screen_w = GetSystemMetrics(SM_CXSCREEN);
        let screen_h = GetSystemMetrics(SM_CYSCREEN);
        let x = (screen_w - width) / 2;
        let y = (screen_h - height) / 2;

        let title = to_wide(WINDOW_TITLE_UNINSTALL);
        let hwnd = match CreateWindowExW(
            WS_EX_APPWINDOW,
            PCWSTR(class_name.as_ptr()),
            PCWSTR(title.as_ptr()),
            WS_POPUP | WS_CLIPCHILDREN,
            x,
            y,
            width,
            height,
            None,
            None,
            Some(hinstance),
            None,
        ) {
            Ok(h) => h,
            Err(_) => return,
        };

        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            &DWMWCP_ROUND as *const _ as *const c_void,
            std::mem::size_of::<i32>() as u32,
        );
        load_window_icon(hwnd, hinstance);
        crate::ui::prepare_window_show(hwnd);

        let mut app = Box::new(App::new(
            hwnd,
            install_dir,
            text,
            has_user_config,
            confirm_height,
        ));
        app.has_valid_manifest = has_valid_manifest;
        app.uninstall_file_count = uninstall_file_count;
        app.uninstall_total_bytes = uninstall_total_bytes;
        app.page = if app.install_dir.is_some() {
            UiPage::Confirm
        } else {
            UiPage::NotFound
        };
        if !app.paint() {
            let _ = DestroyWindow(hwnd);
            return;
        }
        let raw = Box::into_raw(app);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, raw as isize);

        let _ = ShowWindow(hwnd, SW_SHOW);
        let _ = UpdateWindow(hwnd);
        crate::ui::reveal_window(hwnd);

        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).0 > 0 {
            let _ = TranslateMessage(&msg);
            let _ = DispatchMessageW(&msg);
        }
    }
}

impl App {
    fn new(
        hwnd: HWND,
        install_dir: Option<PathBuf>,
        text: Text,
        has_user_config: bool,
        confirm_height: f32,
    ) -> Self {
        let dpi = unsafe { GetDpiForWindow(hwnd) }.max(96) as f32;
        Self {
            hwnd,
            gfx: Gfx::new().expect("Direct2D factory"),
            text,
            dark: theme::system_theme_is_dark(),
            page: UiPage::NotFound,
            hover: None,
            pressed: None,
            focus: None,
            checks: [false; 3],
            progress: 0.0,
            hits: Vec::new(),
            scale: dpi / 96.0,
            title: WINDOW_TITLE_UNINSTALL.to_string(),
            status: "准备卸载...".to_string(),
            failed: false,
            working: false,
            warnings: Vec::new(),
            has_user_config,
            has_valid_manifest: true,
            uninstall_file_count: 0,
            uninstall_total_bytes: 0,
            confirm_height,
            drag: None,
            install_dir,
            rx: None,
            poller: None,
            progress_file: None,
            progress_height: WIN_H_PROGRESS,
        }
    }

    fn logical_height(&self) -> f32 {
        match self.page {
            UiPage::Progress => self.progress_height,
            UiPage::Confirm => self.confirm_height,
            UiPage::NotFound => WIN_H_NOT_FOUND,
        }
    }

    fn snapshot(&self) -> UiSnap {
        UiSnap {
            page: Page::Welcome,
            dark: self.dark,
            hover: self.hover,
            pressed: self.pressed,
            focus: self.focus,
            checks: self.checks,
            input: Vec::new(),
            caret: 0,
            sel: None,
            composing: Vec::new(),
            progress: self.progress,
            caret_on: false,
            status: self.status.clone(),
            space_text: String::new(),
            path_preview: String::new(),
            path_note: String::new(),
            path_error: false,
            failed: self.failed,
            title: self.title.clone(),
            updating: false,
            installed_version: None,
            close_disabled: self.working,
            warnings: self.warnings.clone(),
            uninstall_file_count: self.uninstall_file_count,
            uninstall_total_bytes: self.uninstall_total_bytes,
        }
    }

    fn paint(&mut self) -> bool {
        let logical_h = self.logical_height();
        if self.gfx.target.is_none() {
            let dpi = unsafe { GetDpiForWindow(self.hwnd) }.max(96) as f32;
            self.scale = dpi / 96.0;
            let width = (WIN_W * self.scale).round() as u32;
            let height = (logical_h * self.scale).round() as u32;
            if self
                .gfx
                .create_hwnd_target(self.hwnd, dpi, width, height)
                .is_err()
            {
                return false;
            }
        }
        self.gfx.begin();
        let snap = self.snapshot();
        let has_user_config = self.has_user_config;
        let has_valid_manifest = self.has_valid_manifest;
        let page = self.page;
        let mut p = Painter::new(&mut self.gfx, &mut self.text, snap);
        p.win_w = WIN_W;
        p.win_h = logical_h;
        p.draw_chrome();
        match page {
            UiPage::Confirm => draw_confirm(&mut p, has_valid_manifest, has_user_config),
            UiPage::Progress => draw_progress(&mut p),
            UiPage::NotFound => draw_not_found(&mut p),
        }
        self.hits = p.hits;
        self.gfx.end()
    }

    fn logical(&self, lparam: LPARAM) -> (f32, f32) {
        let x = (lparam.0 & 0xffff) as i16 as f32;
        let y = ((lparam.0 >> 16) & 0xffff) as i16 as f32;
        (x / self.scale, y / self.scale)
    }

    fn hit(&self, x: f32, y: f32) -> Option<Id> {
        self.hits
            .iter()
            .rev()
            .find(|(_, r)| r.contains(x, y))
            .map(|(id, _)| *id)
    }

    fn invalidate(&self) {
        unsafe {
            let _ = InvalidateRect(Some(self.hwnd), None, false);
        }
    }

    fn request_uninstall(&mut self) {
        let Some(install_dir) = self.install_dir.clone() else {
            return;
        };
        if let Err(error) = install_fs::ensure_no_reparse(&install_dir) {
            dialog::alert(Some(self.hwnd), &DialogSpec::new(WINDOW_TITLE_UNINSTALL, &error));
            return;
        }
        if !app_processes(&install_dir, APP_EXE_NAME).is_empty() {
            let confirmed = dialog::confirm(
                Some(self.hwnd),
                &DialogSpec::new(
                    WINDOW_TITLE_UNINSTALL,
                    "卸载前需要关闭正在运行的取色卡，程序将被强制关闭，未保存的内容可能会丢失，是否继续？",
                ),
            );
            if !confirmed {
                return;
            }
        }
        let needs_elevation = shell::requires_admin(&install_dir) && !shell::is_elevated();
        if needs_elevation {
            let confirmed = dialog::confirm(
                Some(self.hwnd),
                &DialogSpec::with_heading(
                    "需要管理员权限",
                    "需要管理员权限",
                    "卸载该程序需要管理员权限。\n点击「确定」后，Windows 将请求您的确认。",
                ),
            );
            if !confirmed {
                return;
            }
        }
        let delete_config = self.checks[0];
        self.begin_progress();
        self.start_worker(install_dir, delete_config, needs_elevation);
    }

    fn begin_progress(&mut self) {
        self.page = UiPage::Progress;
        self.progress_height = WIN_H_PROGRESS;
        self.progress = 0.0;
        self.status = "准备卸载...".to_string();
        self.failed = false;
        self.warnings.clear();
        self.working = true;
        self.hover = None;
        self.pressed = None;
        self.set_focus(None);
        let width = (WIN_W * self.scale).round() as i32;
        let height = (WIN_H_PROGRESS * self.scale).round() as i32;
        self.gfx.reset();
        unsafe {
            let _ = SetWindowPos(
                self.hwnd,
                None,
                0,
                0,
                width,
                height,
                SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE,
            );
        }
        self.invalidate();
    }

    fn start_worker(&mut self, install_dir: PathBuf, delete_config: bool, elevated: bool) {
        let progress_file = progress::progress_file_path(std::process::id());
        progress::cleanup_progress(&progress_file);
        let arg_list = match uninstall::uninstall_worker_args_vector(
            &install_dir,
            delete_config,
            &progress_file,
        ) {
            Ok(args) => args,
            Err(error) => {
                self.fail_uninstall(&error);
                return;
            }
        };
        let current_exe = match std::env::current_exe() {
            Ok(path) => path,
            Err(error) => {
                self.fail_uninstall(&format!("获取当前程序路径失败: {error}"));
                return;
            }
        };
        let (tx, rx) = mpsc::channel();
        self.rx = Some(rx);
        self.poller = Some(ProgressPoller::new(progress_file.clone()));
        self.progress_file = Some(progress_file);
        unsafe {
            let _ = SetTimer(Some(self.hwnd), ID_TIMER_POLL, 200, None);
        }
        let hwnd_raw = self.hwnd.0 as isize;
        std::thread::spawn(move || {
            let result = if elevated {
                let args = arg_list.join(" ");
                let com_initialized =
                    unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED).is_ok() };
                let result = elevation::shell_execute_runas_wait(&current_exe, &args);
                if com_initialized {
                    unsafe { CoUninitialize() };
                }
                result
            } else {
                spawn_worker(&current_exe, &arg_list)
            };
            let _ = tx.send(UiEvent::WorkerDone(result));
            unsafe {
                let _ = PostMessageW(
                    Some(HWND(hwnd_raw as *mut c_void)),
                    WM_UI_EVENT,
                    WPARAM(0),
                    LPARAM(0),
                );
            }
        });
    }

    fn drain_events(&mut self) {
        let mut events = Vec::new();
        if let Some(rx) = &self.rx {
            while let Ok(event) = rx.try_recv() {
                events.push(event);
            }
        }
        for event in events {
            if self.rx.is_none() {
                break;
            }
            match event {
                UiEvent::WorkerDone(result) => self.handle_worker_done(result),
            }
        }
    }

    fn poll_progress_file(&mut self) {
        let update = self.poller.as_mut().and_then(|poller| poller.poll());
        if let Some(update) = update {
            self.progress = update.percent.min(100) as f32;
            self.status = update.message;
            self.invalidate();
        }
    }

    fn handle_worker_done(&mut self, result: Result<u32, String>) {
        let update = self.poller.as_mut().and_then(|poller| poller.poll());
        if let Some(update) = update {
            self.progress = update.percent.min(100) as f32;
            self.status = update.message;
        }
        let last = self.poller.as_ref().and_then(|poller| poller.last().cloned());
        match result {
            Err(error) if error == elevation::UAC_CANCELLED_ERROR => self.cancel_elevated(),
            Err(error) => self.fail_uninstall(&error),
            Ok(code) => {
                if code == 0 && last.as_ref().is_none_or(|progress| progress.error.is_none()) {
                    let warnings = last
                        .as_ref()
                        .map(|progress| progress.warnings.clone())
                        .unwrap_or_default();
                    self.complete_uninstall(warnings);
                } else {
                    let reason = last
                        .as_ref()
                        .and_then(|progress| progress.error.clone())
                        .unwrap_or_else(|| {
                            format!(
                                "卸载进程异常退出（退出码 {code}），日志见 %TEMP%\\{ERROR_LOG_FILE_NAME}"
                            )
                        });
                    self.fail_uninstall(&reason);
                }
            }
        }
    }

    fn finish_task_resources(&mut self) {
        unsafe {
            let _ = KillTimer(Some(self.hwnd), ID_TIMER_POLL);
        }
        if let Some(path) = self.progress_file.take() {
            progress::cleanup_progress(&path);
        }
        self.poller = None;
        self.rx = None;
        self.working = false;
    }

    fn set_progress_height(&mut self, height: f32) {
        if height == self.progress_height {
            return;
        }
        self.progress_height = height;
        if self.page == UiPage::Progress {
            self.gfx.reset();
            let width = (WIN_W * self.scale).round() as i32;
            let height = (self.progress_height * self.scale).round() as i32;
            unsafe {
                let _ = SetWindowPos(
                    self.hwnd,
                    None,
                    0,
                    0,
                    width,
                    height,
                    SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE,
                );
            }
        }
    }

    fn complete_uninstall(&mut self, warnings: Vec<String>) {
        self.finish_task_resources();
        self.progress = 100.0;
        self.status = "卸载完成！".to_string();
        self.failed = false;
        self.warnings = warnings;
        self.set_focus(None);
        if self.warnings.is_empty() {
            self.invalidate();
            unsafe {
                let _ = SetTimer(Some(self.hwnd), ID_TIMER_CLOSE, SUCCESS_CLOSE_DELAY_MS, None);
            }
            return;
        }
        let text = self.warnings.join("\n");
        let lines = wrap_text(&mut self.text, &text, FAIL_TEXT_FONT, FAIL_TEXT_WIDTH)
            .len()
            .max(1);
        let required = WARNING_TEXT_TOP
            + lines as f32 * FAIL_TEXT_LINE_H
            + FAIL_GAP
            + FAIL_BUTTON_H
            + FAIL_BOTTOM_MARGIN;
        self.set_progress_height(required.max(WIN_H_PROGRESS));
        self.invalidate();
    }

    fn fail_uninstall(&mut self, reason: &str) {
        self.finish_task_resources();
        self.failed = true;
        self.warnings.clear();
        self.status = format!("卸载失败：{reason}");
        self.set_focus(None);
        let lines = wrap_text(&mut self.text, &self.status, FAIL_TEXT_FONT, FAIL_TEXT_WIDTH)
            .len()
            .max(1);
        let required = FAIL_TEXT_TOP
            + lines as f32 * FAIL_TEXT_LINE_H
            + FAIL_GAP
            + FAIL_BUTTON_H
            + FAIL_BOTTOM_MARGIN;
        self.set_progress_height(required.max(WIN_H_PROGRESS));
        self.invalidate();
    }

    fn cancel_elevated(&mut self) {
        self.finish_task_resources();
        self.progress = 0.0;
        self.failed = false;
        self.warnings.clear();
        self.status = "准备卸载...".to_string();
        self.page = UiPage::Confirm;
        self.has_user_config = shell::user_config_dir()
            .map(|path| path.exists())
            .unwrap_or(false);
        let has_user_config = self.has_user_config;
        self.confirm_height = confirm_page_height(
            &mut self.text,
            self.has_valid_manifest,
            has_user_config,
            self.uninstall_file_count,
            self.uninstall_total_bytes,
        );
        self.progress_height = self.confirm_height;
        self.set_focus(None);
        self.gfx.reset();
        let width = (WIN_W * self.scale).round() as i32;
        let height = (self.confirm_height * self.scale).round() as i32;
        unsafe {
            let _ = SetWindowPos(
                self.hwnd,
                None,
                0,
                0,
                width,
                height,
                SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE,
            );
        }
        self.hover = None;
        self.pressed = None;
        self.invalidate();
        // 弹窗消息循环会过滤父窗口消息，先同步绘制一帧，避免背景停在未绘制区域显透明。
        self.paint();
        dialog::alert(
            Some(self.hwnd),
            &DialogSpec::new(WINDOW_TITLE_UNINSTALL, "已取消管理员权限请求，未进行卸载"),
        );
    }

    fn close_window(&self) {
        unsafe {
            let _ = DestroyWindow(self.hwnd);
        }
    }

    fn activate(&mut self, id: Id) {
        match id {
            Id::Uninstall | Id::FailRetry => self.request_uninstall(),
            Id::DeleteConfig => self.checks[0] = !self.checks[0],
            Id::Cancel | Id::FailClose | Id::Close if !self.working => self.close_window(),
            _ => {}
        }
    }

    fn focus_order(&self) -> Vec<Id> {
        match self.page {
            UiPage::Confirm => {
                if self.has_user_config {
                    vec![Id::DeleteConfig, Id::Uninstall, Id::Cancel]
                } else {
                    vec![Id::Uninstall, Id::Cancel]
                }
            }
            UiPage::Progress => {
                if self.working {
                    Vec::new()
                } else if self.failed {
                    vec![Id::FailRetry, Id::FailClose]
                } else if !self.warnings.is_empty() {
                    vec![Id::FailClose]
                } else {
                    Vec::new()
                }
            }
            UiPage::NotFound => vec![Id::FailClose],
        }
    }

    fn set_focus(&mut self, focus: Option<Id>) {
        self.focus = focus;
        self.invalidate();
    }

    fn cycle_focus(&mut self, backward: bool) {
        let order = self.focus_order();
        if order.is_empty() {
            return;
        }
        let current = self
            .focus
            .and_then(|focus| order.iter().position(|id| *id == focus));
        let next = match current {
            Some(index) if backward => (index + order.len() - 1) % order.len(),
            Some(index) => (index + 1) % order.len(),
            None if backward => order.len() - 1,
            None => 0,
        };
        self.set_focus(Some(order[next]));
    }

    fn default_action(&self) -> Option<Id> {
        match self.page {
            UiPage::Confirm => Some(Id::Uninstall),
            UiPage::Progress if self.working => None,
            UiPage::Progress if self.failed => Some(Id::FailRetry),
            UiPage::Progress if !self.warnings.is_empty() => Some(Id::FailClose),
            UiPage::Progress => None,
            UiPage::NotFound => Some(Id::FailClose),
        }
    }

    fn on_nav_key(&mut self, key: u16) {
        let shift = (unsafe { GetKeyState(VK_SHIFT.0 as i32) } as u16 & 0x8000) != 0;
        if key == VK_TAB.0 {
            self.cycle_focus(shift);
            return;
        }
        if key == VK_RETURN.0 {
            let target = self
                .focus
                .filter(|id| id.is_button())
                .or_else(|| self.default_action());
            if let Some(id) = target {
                self.activate(id);
                self.invalidate();
            }
            return;
        }
        if key == VK_ESCAPE.0 {
            match self.page {
                UiPage::Progress if self.working => {}
                UiPage::Confirm | UiPage::Progress | UiPage::NotFound if !self.working => {
                    self.activate(Id::Cancel);
                    self.invalidate();
                }
                _ => {}
            }
            return;
        }
        if key == VK_SPACE.0 {
            let target = self
                .focus
                .filter(|id| id.is_checkbox() || id.is_button());
            if let Some(id) = target {
                self.activate(id);
                self.invalidate();
            }
        }
    }

    fn handle(&mut self, msg: u32, wparam: WPARAM, lparam: LPARAM) -> Option<LRESULT> {
        match msg {
            WM_PAINT => unsafe {
                let mut ps = PAINTSTRUCT::default();
                let _ = BeginPaint(self.hwnd, &mut ps);
                self.paint();
                let _ = EndPaint(self.hwnd, &ps);
                Some(LRESULT(0))
            },
            WM_ERASEBKGND => Some(LRESULT(1)),
            WM_UI_EVENT => {
                self.drain_events();
                Some(LRESULT(0))
            }
            WM_MOUSEMOVE => {
                let (x, y) = self.logical(lparam);
                if let Some((sx, sy, wx, wy)) = self.drag {
                    let mut pt = POINT {
                        x: (lparam.0 & 0xffff) as i16 as i32,
                        y: ((lparam.0 >> 16) & 0xffff) as i16 as i32,
                    };
                    unsafe {
                        let _ = ClientToScreen(self.hwnd, &mut pt);
                        let _ = SetWindowPos(
                            self.hwnd,
                            None,
                            wx + pt.x - sx,
                            wy + pt.y - sy,
                            0,
                            0,
                            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
                        );
                    }
                } else {
                    let hover = self.hit(x, y);
                    if hover != self.hover {
                        self.hover = hover;
                        self.invalidate();
                    }
                }
                Some(LRESULT(0))
            }
            WM_LBUTTONDOWN => {
                let (x, y) = self.logical(lparam);
                let hit = self.hit(x, y);
                self.pressed = hit;
                self.set_focus(None);
                let on_close = hit == Some(Id::Close)
                    || (self.working && x >= WIN_W - 46.0 && y <= TITLEBAR_H + 1.0);
                if y <= TITLEBAR_H + 1.0 && !on_close {
                    let mut pt = POINT {
                        x: (lparam.0 & 0xffff) as i16 as i32,
                        y: ((lparam.0 >> 16) & 0xffff) as i16 as i32,
                    };
                    let mut wr = RECT::default();
                    unsafe {
                        let _ = ClientToScreen(self.hwnd, &mut pt);
                        let _ = GetWindowRect(self.hwnd, &mut wr);
                        SetCapture(self.hwnd);
                    }
                    self.drag = Some((pt.x, pt.y, wr.left, wr.top));
                }
                self.invalidate();
                Some(LRESULT(0))
            }
            WM_LBUTTONUP => {
                let (x, y) = self.logical(lparam);
                let hit = self.hit(x, y);
                let pressed = self.pressed;
                self.pressed = None;
                self.drag = None;
                unsafe {
                    let _ = ReleaseCapture();
                }
                if let (Some(p), Some(h)) = (pressed, hit) {
                    if p == h {
                        self.activate(p);
                    }
                }
                self.invalidate();
                Some(LRESULT(0))
            }
            WM_CAPTURECHANGED => {
                self.drag = None;
                self.pressed = None;
                self.invalidate();
                Some(LRESULT(0))
            }
            WM_KEYDOWN => {
                // 忽略按键自动重复，避免按住 Enter/Space 连续触发页面动作。
                if (lparam.0 & (1 << 30)) == 0 {
                    self.on_nav_key(wparam.0 as u16);
                }
                Some(LRESULT(0))
            }
            WM_TIMER => {
                if wparam.0 == ID_TIMER_POLL {
                    self.poll_progress_file();
                } else if wparam.0 == ID_TIMER_CLOSE {
                    unsafe {
                        let _ = KillTimer(Some(self.hwnd), ID_TIMER_CLOSE);
                    }
                    self.close_window();
                }
                Some(LRESULT(0))
            }
            WM_DPICHANGED => {
                self.gfx.reset();
                let new_scale = ((wparam.0 >> 16) & 0xffff) as f32 / 96.0;
                self.scale = new_scale;
                let suggested = lparam.0 as *const RECT;
                unsafe {
                    let r = *suggested;
                    let _ = SetWindowPos(
                        self.hwnd,
                        None,
                        r.left,
                        r.top,
                        r.right - r.left,
                        r.bottom - r.top,
                        SWP_NOZORDER | SWP_NOACTIVATE,
                    );
                }
                self.invalidate();
                Some(LRESULT(0))
            }
            WM_CLOSE => {
                if !self.working {
                    self.close_window();
                }
                Some(LRESULT(0))
            }
            WM_DESTROY => {
                self.finish_task_resources();
                unsafe { PostQuitMessage(0) };
                Some(LRESULT(0))
            }
            _ => None,
        }
    }
}

fn spawn_worker(exe: &Path, args: &[String]) -> Result<u32, String> {
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};
    let status = Command::new(exe)
        .args(args)
        .current_dir(std::env::temp_dir())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW)
        .status()
        .map_err(|error| format!("启动卸载进程失败: {error}"))?;
    Ok(status.code().unwrap_or(1) as u32)
}

fn confirm_body(
    has_valid_manifest: bool,
    has_user_config: bool,
    file_count: usize,
    total_bytes: u64,
) -> String {
    let size = flow::format_mb(Some(total_bytes));
    let mut body = if has_valid_manifest {
        format!(
            "将删除取色卡程序文件（{file_count} 个文件，约 {size}）、快捷方式和注册表项。安装目录中的其他文件会保留。"
        )
    } else {
        format!(
            "未找到安装清单，只删除已知的取色卡程序文件（{file_count} 个文件，约 {size}）、快捷方式和注册表项。安装目录中的其他文件会保留。"
        )
    };
    if has_user_config {
        body.push_str("用户配置和数据文件默认保留，勾选后将一并删除。");
    }
    body
}

fn confirm_button_y(body_lines: usize, has_user_config: bool) -> f32 {
    let body_bottom = CONFIRM_BODY_TOP + body_lines.max(1) as f32 * CONFIRM_BODY_LINE_H;
    let content_bottom = if has_user_config {
        body_bottom + CONFIRM_CHECKBOX_GAP + CONFIRM_CHECKBOX_SIZE
    } else {
        body_bottom
    };
    content_bottom + CONFIRM_ACTION_GAP
}

fn confirm_page_height(
    text: &mut Text,
    has_valid_manifest: bool,
    has_user_config: bool,
    file_count: usize,
    total_bytes: u64,
) -> f32 {
    let body = confirm_body(has_valid_manifest, has_user_config, file_count, total_bytes);
    let lines = wrap_text(text, &body, CONFIRM_BODY_FONT, CONFIRM_BODY_WIDTH)
        .len()
        .max(1);
    confirm_button_y(lines, has_user_config) + CONFIRM_BUTTON_H + CONFIRM_BOTTOM
}

fn draw_confirm(p: &mut Painter, has_valid_manifest: bool, has_user_config: bool) {
    let pal = p.pal;
    p.text("确定要卸载 取色卡 吗？", 220.0, 42.0, 16.0, true, pal.fg, Align::Center);
    let file_count = p.snap.uninstall_file_count;
    let total_bytes = p.snap.uninstall_total_bytes;
    let body = confirm_body(has_valid_manifest, has_user_config, file_count, total_bytes);
    let lines = wrap_text(p.t, &body, CONFIRM_BODY_FONT, CONFIRM_BODY_WIDTH);
    for (index, line) in lines.iter().enumerate() {
        p.text(
            line,
            220.0,
            CONFIRM_BODY_TOP + index as f32 * CONFIRM_BODY_LINE_H,
            CONFIRM_BODY_FONT,
            false,
            pal.fg,
            Align::Center,
        );
    }
    if has_user_config {
        let label = "删除用户配置和数据文件";
        let (tw, _) = p.t.measure(label, 14.0, false);
        let w = CONFIRM_CHECKBOX_SIZE + 8.0 + tw + 2.0;
        let x = (WIN_W - w) / 2.0;
        let checkbox_y = CONFIRM_BODY_TOP
            + lines.len() as f32 * CONFIRM_BODY_LINE_H
            + CONFIRM_CHECKBOX_GAP;
        p.check(Id::DeleteConfig, x, checkbox_y, label, p.snap.checks[0]);
    }
    let button_y = confirm_button_y(lines.len(), has_user_config);
    p.button(
        Id::Uninstall,
        Rect::new(134.0, button_y, 80.0, CONFIRM_BUTTON_H),
        "卸载",
        true,
        false,
    );
    p.button(
        Id::Cancel,
        Rect::new(226.0, button_y, 80.0, CONFIRM_BUTTON_H),
        "取消",
        false,
        false,
    );
}

fn draw_not_found(p: &mut Painter) {
    let pal = p.pal;
    p.text(
        "未找到取色卡的安装信息",
        220.0,
        88.0,
        14.0,
        false,
        pal.fg,
        Align::Center,
    );
    p.text(
        "程序可能已卸载，可关闭此窗口",
        220.0,
        116.0,
        12.0,
        false,
        pal.sub,
        Align::Center,
    );
    p.button(Id::FailClose, Rect::new(180.0, 160.0, 80.0, 32.0), "关闭", true, false);
}

fn draw_progress(p: &mut Painter) {
    let pal = p.pal;
    if p.snap.failed {
        let status = p.snap.status.clone();
        p.text_wrapped_center(
            &status,
            220.0,
            FAIL_TEXT_TOP,
            FAIL_TEXT_WIDTH,
            FAIL_TEXT_FONT,
            pal.fg,
            FAIL_TEXT_LINE_H,
        );
        let button_y = p.win_h - FAIL_BOTTOM_MARGIN - FAIL_BUTTON_H;
        p.button(
            Id::FailRetry,
            Rect::new(134.0, button_y, FAIL_BUTTON_W, FAIL_BUTTON_H),
            "重试",
            true,
            false,
        );
        p.button(
            Id::FailClose,
            Rect::new(226.0, button_y, FAIL_BUTTON_W, FAIL_BUTTON_H),
            "关闭",
            false,
            false,
        );
        return;
    }
    p.progress(Rect::new(20.0, 48.0, 400.0, 6.0), p.snap.progress);
    p.text(
        &format!("{}%", p.snap.progress as i32),
        220.0,
        60.0,
        14.0,
        false,
        pal.fg,
        Align::Center,
    );
    let status = p.snap.status.clone();
    p.text(&status, 220.0, 86.0, 12.0, false, pal.fg, Align::Center);
    if !p.snap.warnings.is_empty() {
        let warning = p.snap.warnings.join("\n");
        p.text_wrapped_center(
            &warning,
            220.0,
            WARNING_TEXT_TOP,
            FAIL_TEXT_WIDTH,
            FAIL_TEXT_FONT,
            pal.fg,
            FAIL_TEXT_LINE_H,
        );
        let button_y = p.win_h - FAIL_BOTTOM_MARGIN - FAIL_BUTTON_H;
        p.button(
            Id::FailClose,
            Rect::new(180.0, button_y, FAIL_BUTTON_W, FAIL_BUTTON_H),
            "关闭",
            true,
            false,
        );
    }
}

unsafe extern "system" fn wndproc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    let ptr = GetWindowLongPtrW(hwnd, GWLP_USERDATA) as *mut App;
    if !ptr.is_null() {
        let app = &mut *ptr;
        if let Some(result) = app.handle(msg, wparam, lparam) {
            return result;
        }
    }
    DefWindowProcW(hwnd, msg, wparam, lparam)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn confirm_body_quantifies_plan_and_adapts_to_manifest_and_config() {
        let size = flow::format_mb(Some(2 * 1024 * 1024));
        assert_eq!(
            confirm_body(true, true, 3, 2 * 1024 * 1024),
            format!(
                "将删除取色卡程序文件（3 个文件，约 {size}）、快捷方式和注册表项。安装目录中的其他文件会保留。用户配置和数据文件默认保留，勾选后将一并删除。"
            )
        );
        assert_eq!(
            confirm_body(true, false, 3, 2 * 1024 * 1024),
            format!(
                "将删除取色卡程序文件（3 个文件，约 {size}）、快捷方式和注册表项。安装目录中的其他文件会保留。"
            )
        );
        assert_eq!(
            confirm_body(false, true, 0, 0),
            "未找到安装清单，只删除已知的取色卡程序文件（0 个文件，约 0.0 MB）、快捷方式和注册表项。安装目录中的其他文件会保留。用户配置和数据文件默认保留，勾选后将一并删除。"
        );
        assert_eq!(
            confirm_body(false, false, 0, 0),
            "未找到安装清单，只删除已知的取色卡程序文件（0 个文件，约 0.0 MB）、快捷方式和注册表项。安装目录中的其他文件会保留。"
        );
    }

    #[test]
    fn confirm_layout_adapts_to_user_config_presence() {
        assert_eq!(confirm_button_y(4, true), 218.0);
        assert_eq!(
            confirm_button_y(4, true) + CONFIRM_BUTTON_H + CONFIRM_BOTTOM,
            272.0
        );
        assert_eq!(confirm_button_y(3, false), 162.0);
        assert_eq!(
            confirm_button_y(3, false) + CONFIRM_BUTTON_H + CONFIRM_BOTTOM,
            216.0
        );
    }
}
