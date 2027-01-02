//! 安装向导：窗口、消息循环、四页交互与真实安装流程。

use std::ffi::c_void;
use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, Receiver, TryRecvError};

use windows::core::PCWSTR;
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
use windows::Win32::Graphics::Dwm::{
    DwmSetWindowAttribute, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND,
};
use windows::Win32::Graphics::Gdi::{
    BeginPaint, ClientToScreen, EndPaint, InvalidateRect, ScreenToClient, UpdateWindow, PAINTSTRUCT,
};
use windows::Win32::System::Com::{
    CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize, CLSCTX_INPROC_SERVER,
    COINIT_APARTMENTTHREADED,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::{
    GetDpiForSystem, GetDpiForWindow, SetProcessDpiAwarenessContext,
    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
use windows::Win32::UI::Input::Ime::{
    ImmGetCompositionStringW, ImmGetContext, ImmReleaseContext, ImmSetCompositionWindow,
    COMPOSITIONFORM, CFS_POINT, GCS_COMPSTR, GCS_RESULTSTR, HIMC, IME_COMPOSITION_STRING,
};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetKeyState, ReleaseCapture, SetCapture, SetFocus, VK_BACK, VK_CONTROL, VK_DELETE, VK_END,
    VK_ESCAPE, VK_HOME, VK_LEFT, VK_RETURN, VK_RIGHT, VK_SHIFT, VK_SPACE, VK_TAB,
};
use windows::Win32::UI::Shell::{
    FileOpenDialog, IFileOpenDialog, IShellItem, SHCreateItemFromParsingName,
    SetCurrentProcessExplicitAppUserModelID, FOS_FORCEFILESYSTEM, FOS_PICKFOLDERS,
    SIGDN_FILESYSPATH,
};
use windows::Win32::UI::WindowsAndMessaging::*;

use crate::constants::{
    APP_EXE_NAME, APP_NAME, AUMID_INSTALLER, ERROR_LOG_FILE_NAME, WINDOW_CLASS_INSTALLER,
    WINDOW_TITLE_INSTALLER,
};
use crate::core::flow::{self, InstallContext, InstallOptions};
use crate::core::install_fs;
use crate::core::install_path;
use crate::core::payload;
use crate::core::process::app_processes;
use crate::core::registry::RegistryTarget;
use crate::core::shell;
use crate::core::shortcut;
use crate::elevation;
use crate::progress::{self, Progress, ProgressPoller};
use crate::ui::d2d::{Gfx, Rect};
use crate::ui::dialog::{self, DialogSpec};
use crate::ui::input::Input;
use crate::ui::text::Text;
use crate::ui::theme;
use crate::ui::widgets::{Id, Page, Painter, UiSnap, TITLEBAR_H, WIN_H, WIN_W};

const ID_TIMER_CARET: usize = 2;
const ID_TIMER_POLL: usize = 3;
const WM_UI_EVENT: u32 = 0x8000 + 1;
const FIELD_RECT: Rect = Rect::new(100.0, 108.0, 298.0, 33.0);

enum UiEvent {
    Progress(Progress),
    Done(Result<(), String>),
    ElevatedDone(Result<u32, String>),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum StartupMode {
    Update(PathBuf),
    Install(PathBuf),
}

impl StartupMode {
    pub fn start_page(&self) -> Page {
        match self {
            StartupMode::Update(_) => Page::Update,
            StartupMode::Install(_) => Page::Path,
        }
    }

    fn into_path(self) -> PathBuf {
        match self {
            StartupMode::Update(path) | StartupMode::Install(path) => path,
        }
    }
}

pub fn resolve_startup_mode(registry_install_path: Option<PathBuf>) -> StartupMode {
    match registry_install_path.filter(|path| !path.as_os_str().is_empty()) {
        Some(path) if install_fs::is_install_marker(&path) => StartupMode::Update(path),
        Some(path) => StartupMode::Install(path),
        None => StartupMode::Install(default_install_path(None)),
    }
}

pub fn detect_existing_install() -> StartupMode {
    resolve_startup_mode(RegistryTarget::production().get_install_path())
}

pub fn update_shortcut_flags(desktop_dir: &Path, programs_dir: &Path) -> (bool, bool) {
    (
        shortcut::desktop_shortcut_exists(desktop_dir),
        shortcut::start_menu_shortcut_exists(programs_dir),
    )
}

pub struct App {
    pub hwnd: HWND,
    pub gfx: Gfx,
    pub text: Text,
    pub dark: bool,
    pub page: Page,
    start_page: Page,
    updating: bool,
    installed_version: Option<String>,
    pub hover: Option<Id>,
    pub pressed: Option<Id>,
    pub focus: Option<Id>,
    pub checks: [bool; 3],
    pub input: Input,
    pub progress: f32,
    pub hits: Vec<(Id, Rect)>,
    pub scale: f32,
    pub caret_on: bool,
    drag: Option<(i32, i32, i32, i32)>,
    selecting: bool,
    payload: &'static [u8],
    file_sizes: Option<Vec<u64>>,
    title: String,
    status: String,
    space_text: String,
    path_preview: PathPreview,
    failed: bool,
    installing: bool,
    rx: Option<Receiver<UiEvent>>,
    poller: Option<ProgressPoller>,
    progress_file: Option<PathBuf>,
    install_dir: Option<PathBuf>,
}

pub fn run_installer(payload: &'static [u8]) {
    unsafe {
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let aumid = to_wide(AUMID_INSTALLER);
        let _ = SetCurrentProcessExplicitAppUserModelID(PCWSTR(aumid.as_ptr()));

        let module = GetModuleHandleW(None).unwrap();
        let hinstance = HINSTANCE(module.0);
        let class_name = to_wide(WINDOW_CLASS_INSTALLER);
        let wc = WNDCLASSW {
            style: CS_HREDRAW | CS_VREDRAW | CS_DBLCLKS,
            lpfnWndProc: Some(wndproc),
            hInstance: hinstance,
            lpszClassName: PCWSTR(class_name.as_ptr()),
            hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
            ..Default::default()
        };
        if RegisterClassW(&wc) == 0 {
            return;
        }

        let dpi = GetDpiForSystem().max(96) as f32;
        let scale = dpi / 96.0;
        let width = (WIN_W * scale).round() as i32;
        let height = (WIN_H * scale).round() as i32;
        let screen_w = GetSystemMetrics(SM_CXSCREEN);
        let screen_h = GetSystemMetrics(SM_CYSCREEN);
        let x = (screen_w - width) / 2;
        let y = (screen_h - height) / 2;

        let title = to_wide(WINDOW_TITLE_INSTALLER);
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

        let mut app = Box::new(App::new(hwnd, payload));
        app.refresh_space_text();
        if !app.paint() {
            let _ = DestroyWindow(hwnd);
            return;
        }
        let raw = Box::into_raw(app);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, raw as isize);

        let _ = ShowWindow(hwnd, SW_SHOW);
        let _ = UpdateWindow(hwnd);
        crate::ui::reveal_window(hwnd);
        let _ = SetTimer(Some(hwnd), ID_TIMER_CARET, 500, None);

        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).0 > 0 {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
}

pub(crate) fn load_window_icon(hwnd: HWND, hinstance: HINSTANCE) {
    unsafe {
        if let Ok(icon) = LoadIconW(Some(hinstance), PCWSTR(1 as *const u16)) {
            SendMessageW(hwnd, WM_SETICON, Some(WPARAM(1)), Some(LPARAM(icon.0 as isize)));
            SendMessageW(hwnd, WM_SETICON, Some(WPARAM(0)), Some(LPARAM(icon.0 as isize)));
        }
    }
}

pub fn default_install_path(registry_install_path: Option<PathBuf>) -> PathBuf {
    if let Some(path) = registry_install_path {
        if !path.as_os_str().is_empty() {
            return path;
        }
    }
    let program_files = std::env::var_os("ProgramFiles")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(r"C:\Program Files"));
    program_files.join(APP_NAME)
}

pub fn normalize_and_validate_path(raw: &str) -> Result<PathBuf, String> {
    let normalized = shell::normalize_install_dir(raw)?;
    shell::validate_install_dir_reason(&normalized)?;
    Ok(normalized)
}

pub fn format_space_info(required: Option<u64>, available: Option<u64>) -> String {
    flow::SpaceReport {
        required,
        available,
    }
    .text()
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PathPreview {
    pub line: String,
    pub note: String,
    pub error: bool,
}

pub fn path_preview(raw_path: &str) -> PathPreview {
    match install_path::resolve_install_path(raw_path) {
        Ok(plan) => PathPreview {
            line: format!("将安装到：{}", plan.path().display()),
            note: install_path::describe_plan(&plan),
            error: false,
        },
        Err(error) => PathPreview {
            line: error,
            note: String::new(),
            error: true,
        },
    }
}

pub fn space_info_for_path(raw_path: &str, file_sizes: Option<&[u64]>) -> String {
    let trimmed = raw_path.trim();
    if trimmed.is_empty() {
        return format_space_info(None, None);
    }
    let report = flow::space_report(Path::new(trimmed), file_sizes);
    format_space_info(report.required, report.available)
}

impl App {
    fn new(hwnd: HWND, payload: &'static [u8]) -> Self {
        let dpi = unsafe { GetDpiForWindow(hwnd) }.max(96) as f32;
        let scale = dpi / 96.0;
        let gfx = Gfx::new().expect("Direct2D factory");
        let text = Text::new().expect("DirectWrite factory");
        let mode = detect_existing_install();
        let start_page = mode.start_page();
        let updating = start_page == Page::Update;
        let installed_version = if updating {
            RegistryTarget::production().get_installed_version()
        } else {
            None
        };
        let initial_path = mode.into_path();
        let mut input = Input::default();
        input.text = initial_path.to_string_lossy().encode_utf16().collect();
        input.caret = input.text.len();
        let file_sizes = payload::payload_file_sizes(payload);
        Self {
            hwnd,
            gfx,
            text,
            dark: theme::system_theme_is_dark(),
            page: Page::Welcome,
            start_page,
            updating,
            installed_version,
            hover: None,
            pressed: None,
            focus: None,
            checks: [true, true, true],
            input,
            progress: 0.0,
            hits: Vec::new(),
            scale,
            caret_on: true,
            drag: None,
            selecting: false,
            payload,
            file_sizes,
            title: WINDOW_TITLE_INSTALLER.to_string(),
            status: if updating {
                "准备更新...".to_string()
            } else {
                "准备安装...".to_string()
            },
            space_text: String::new(),
            path_preview: PathPreview {
                line: String::new(),
                note: String::new(),
                error: false,
            },
            failed: false,
            installing: false,
            rx: None,
            poller: None,
            progress_file: None,
            install_dir: None,
        }
    }

    fn snapshot(&self) -> UiSnap {
        UiSnap {
            page: self.page,
            dark: self.dark,
            hover: self.hover,
            pressed: self.pressed,
            focus: self.focus,
            checks: self.checks,
            input: self.input.text.clone(),
            caret: self.input.caret,
            sel: self.input.selected(),
            composing: self.input.composing.clone(),
            progress: self.progress,
            caret_on: self.caret_on,
            status: self.status.clone(),
            space_text: self.space_text.clone(),
            path_preview: self.path_preview.line.clone(),
            path_note: self.path_preview.note.clone(),
            path_error: self.path_preview.error,
            failed: self.failed,
            title: self.title.clone(),
            updating: self.updating,
            installed_version: self.installed_version.clone(),
            close_disabled: self.blocks_close(),
            warnings: Vec::new(),
            uninstall_file_count: 0,
            uninstall_total_bytes: 0,
        }
    }

    fn paint(&mut self) -> bool {
        if self.gfx.target.is_none() {
            let dpi = unsafe { GetDpiForWindow(self.hwnd) }.max(96) as f32;
            self.scale = dpi / 96.0;
            let width = (WIN_W * self.scale).round() as u32;
            let height = (WIN_H * self.scale).round() as u32;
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
        let mut p = Painter::new(&mut self.gfx, &mut self.text, snap);
        p.draw();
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

    fn blocks_close(&self) -> bool {
        self.page == Page::Progress && self.installing
    }

    fn refresh_space_text(&mut self) {
        let text = String::from_utf16_lossy(&self.input.text);
        self.space_text = space_info_for_path(&text, self.file_sizes.as_deref());
        self.path_preview = path_preview(&text);
    }

    fn set_input_text(&mut self, text: &str) {
        self.input.text = text.encode_utf16().collect();
        self.input.caret = self.input.text.len();
        self.input.anchor = None;
        self.input.composing.clear();
        self.refresh_space_text();
        self.invalidate();
    }

    fn request_install(&mut self, desktop: bool, start_menu: bool) {
        let raw = String::from_utf16_lossy(&self.input.text);
        let plan = match install_path::resolve_install_path(&raw) {
            Ok(plan) => plan,
            Err(error) => {
                dialog::alert(
                    Some(self.hwnd),
                    &DialogSpec::new(WINDOW_TITLE_INSTALLER, &error),
                );
                return;
            }
        };
        let install_dir = plan.path().to_path_buf();
        if let Err(error) =
            flow::ensure_space_available(&install_dir, self.file_sizes.as_deref())
        {
            dialog::alert(
                Some(self.hwnd),
                &DialogSpec::new(WINDOW_TITLE_INSTALLER, &error),
            );
            return;
        }

        if !app_processes(&install_dir, APP_EXE_NAME).is_empty() {
            let prompt = if self.updating {
                "更新前需要关闭正在运行的取色卡，程序将被强制关闭，未保存的内容可能会丢失，是否继续？"
            } else {
                "安装前需要关闭正在运行的取色卡，程序将被强制关闭，未保存的内容可能会丢失，是否继续？"
            };
            let confirmed = dialog::confirm(
                Some(self.hwnd),
                &DialogSpec::new(WINDOW_TITLE_INSTALLER, prompt),
            );
            if !confirmed {
                return;
            }
        }

        let needs_elevation = shell::requires_admin(&install_dir) && !shell::is_elevated();
        if needs_elevation {
            let prompt = if self.updating {
                "更新到该位置需要管理员权限。\n点击「确定」后，Windows 将请求您的确认。"
            } else {
                "安装到该位置需要管理员权限。\n点击「确定」后，Windows 将请求您的确认。"
            };
            let confirmed = dialog::confirm(
                Some(self.hwnd),
                &DialogSpec::with_heading("需要管理员权限", "需要管理员权限", prompt),
            );
            if !confirmed {
                return;
            }
        }

        self.install_dir = Some(install_dir.clone());
        self.begin_progress();
        if needs_elevation {
            self.start_elevated_install(install_dir, desktop, start_menu);
        } else {
            self.start_local_install(install_dir, desktop, start_menu);
        }
    }

    fn begin_progress(&mut self) {
        self.page = Page::Progress;
        self.progress = 0.0;
        self.status = if self.updating {
            "准备更新...".to_string()
        } else {
            "准备安装...".to_string()
        };
        self.failed = false;
        self.installing = true;
        self.set_focus(None);
        self.hover = None;
        self.pressed = None;
        self.invalidate();
    }

    fn start_local_install(&mut self, install_path: PathBuf, desktop: bool, start_menu: bool) {
        let (tx, rx) = mpsc::channel();
        self.rx = Some(rx);
        self.poller = None;
        self.progress_file = None;
        let hwnd_raw = self.hwnd.0 as isize;
        let payload = self.payload;
        std::thread::spawn(move || {
            let post = || unsafe {
                let _ = PostMessageW(
                    Some(HWND(hwnd_raw as *mut c_void)),
                    WM_UI_EVENT,
                    WPARAM(0),
                    LPARAM(0),
                );
            };
            let result = (|| -> Result<(), String> {
                let context = InstallContext::production(payload)?;
                let options = InstallOptions {
                    install_path,
                    desktop_shortcut: desktop,
                    start_menu_shortcut: start_menu,
                };
                let sink = |update: Progress| {
                    let _ = tx.send(UiEvent::Progress(update));
                    post();
                };
                flow::run_install(&options, &context, &sink)
            })();
            let _ = tx.send(UiEvent::Done(result));
            post();
        });
    }

    fn start_elevated_install(&mut self, install_path: PathBuf, desktop: bool, start_menu: bool) {
        let progress_file = progress::progress_file_path(std::process::id());
        progress::cleanup_progress(&progress_file);
        let args = match flow::build_elevated_install_args(
            &install_path,
            desktop,
            start_menu,
            &progress_file,
        ) {
            Ok(args) => args,
            Err(error) => {
                self.fail_install(&error);
                return;
            }
        };
        let current_exe = match std::env::current_exe() {
            Ok(path) => path,
            Err(error) => {
                self.fail_install(&format!("获取当前程序路径失败: {error}"));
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
            let com_initialized =
                unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED).is_ok() };
            let result = elevation::shell_execute_runas_wait(&current_exe, &args);
            if com_initialized {
                unsafe { CoUninitialize() };
            }
            let _ = tx.send(UiEvent::ElevatedDone(result));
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
            loop {
                match rx.try_recv() {
                    Ok(event) => events.push(event),
                    Err(TryRecvError::Empty) | Err(TryRecvError::Disconnected) => break,
                }
            }
        }
        for event in events {
            if self.rx.is_none() {
                break;
            }
            match event {
                UiEvent::Progress(update) => {
                    self.progress = update.percent.min(100) as f32;
                    self.status = update.message;
                    self.invalidate();
                }
                UiEvent::Done(result) => match result {
                    Ok(()) => self.complete_install(),
                    Err(error) => self.fail_install(&error),
                },
                UiEvent::ElevatedDone(result) => self.handle_elevated_done(result),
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

    fn handle_elevated_done(&mut self, result: Result<u32, String>) {
        let update = self.poller.as_mut().and_then(|poller| poller.poll());
        if let Some(update) = update {
            self.progress = update.percent.min(100) as f32;
            self.status = update.message;
        }
        let last = self.poller.as_ref().and_then(|poller| poller.last().cloned());
        match result {
            Err(error) if error == elevation::UAC_CANCELLED_ERROR => self.cancel_elevated(),
            Err(error) => self.fail_install(&error),
            Ok(code) => {
                if code == 0 && last.as_ref().map_or(true, |progress| progress.error.is_none()) {
                    self.complete_install();
                } else {
                    let reason = last
                        .as_ref()
                        .and_then(|progress| progress.error.clone())
                        .unwrap_or_else(|| {
                            let action = if self.updating { "更新" } else { "安装" };
                            format!(
                                "{action}进程异常退出（退出码 {code}），日志见 %TEMP%\\{ERROR_LOG_FILE_NAME}"
                            )
                        });
                    self.fail_install(&reason);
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
        self.installing = false;
    }

    fn complete_install(&mut self) {
        self.finish_task_resources();
        self.progress = 100.0;
        self.status = if self.updating {
            "更新完成！".to_string()
        } else {
            "安装完成！".to_string()
        };
        self.failed = false;
        self.page = Page::Finish;
        self.set_focus(None);
        self.invalidate();
    }

    fn fail_install(&mut self, reason: &str) {
        self.finish_task_resources();
        self.progress = 0.0;
        self.failed = true;
        self.status = reason.to_string();
        self.set_focus(None);
        self.invalidate();
    }

    fn cancel_elevated(&mut self) {
        self.finish_task_resources();
        self.progress = 0.0;
        self.failed = false;
        self.page = if self.updating {
            Page::Update
        } else {
            Page::Path
        };
        self.status = if self.updating {
            "准备更新...".to_string()
        } else {
            "准备安装...".to_string()
        };
        self.set_focus(None);
        self.invalidate();
        // 弹窗消息循环会过滤父窗口消息，先同步绘制一帧，避免背景停留在旧页面。
        self.paint();
        let message = if self.updating {
            "已取消管理员权限请求，未进行更新"
        } else {
            "已取消管理员权限请求，未进行安装"
        };
        dialog::alert(
            Some(self.hwnd),
            &DialogSpec::new(WINDOW_TITLE_INSTALLER, message),
        );
    }

    fn return_from_failure(&mut self) {
        self.failed = false;
        self.progress = 0.0;
        self.page = if self.updating {
            Page::Update
        } else {
            Page::Path
        };
        self.status = if self.updating {
            "准备更新...".to_string()
        } else {
            "准备安装...".to_string()
        };
        if self.page == Page::Path {
            self.refresh_space_text();
        }
        self.set_focus(None);
        self.invalidate();
    }

    fn finish(&mut self) {
        if self.checks[2] {
            if let Some(dir) = self.install_dir.clone() {
                let exe = dir.join(APP_EXE_NAME);
                if exe.exists() {
                    launch_app(&exe, &dir);
                }
            }
        }
        unsafe {
            let _ = DestroyWindow(self.hwnd);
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
                if self.selecting && self.focus == Some(Id::Field) {
                    let idx = self.caret_index_at(x);
                    self.input.set_caret(idx, true);
                    self.invalidate();
                } else if let Some((sx, sy, wx, wy)) = self.drag {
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
                self.caret_on = true;
                if hit == Some(Id::Field) && self.page == Page::Path {
                    self.set_focus(Some(Id::Field));
                    let shift = (unsafe { GetKeyState(VK_SHIFT.0 as i32) } as u16 & 0x8000) != 0;
                    let idx = self.caret_index_at(x);
                    self.input.set_caret(idx, shift);
                    self.selecting = true;
                } else {
                    self.set_focus(None);
                }
                let on_titlebar_buttons =
                    hit == Some(Id::Close) || (x >= WIN_W - 46.0 && y <= TITLEBAR_H + 1.0);
                if y <= TITLEBAR_H + 1.0 && !on_titlebar_buttons {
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
                self.selecting = false;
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
                self.selecting = false;
                self.invalidate();
                Some(LRESULT(0))
            }
            WM_LBUTTONDBLCLK => {
                let (x, y) = self.logical(lparam);
                if self.page == Page::Path && self.hit(x, y) == Some(Id::Field) {
                    self.focus = Some(Id::Field);
                    let idx = self.caret_index_at(x);
                    let (a, b) = self.input.word_range_at(idx);
                    self.input.select_range(a, b);
                    self.caret_on = true;
                    self.selecting = true;
                    self.invalidate();
                }
                Some(LRESULT(0))
            }
            // 输入框不提供右键菜单：编辑只走键盘与剪贴板快捷键。
            // 不处理 WM_RBUTTONUP / WM_COMMAND，编辑只走键盘与剪贴板快捷键。
            WM_SETCURSOR => {
                // WM_SETCURSOR 的 lparam 是命中测试码，不是客户区坐标，需另取光标位置
                let mut pt = POINT::default();
                let inside = unsafe {
                    GetCursorPos(&mut pt).is_ok()
                        && ScreenToClient(self.hwnd, &mut pt).as_bool()
                };
                if inside {
                    let (x, y) = (pt.x as f32 / self.scale, pt.y as f32 / self.scale);
                    if self.page == Page::Path && self.hit(x, y) == Some(Id::Field) {
                        unsafe {
                            if let Ok(cursor) = LoadCursorW(None, IDC_IBEAM) {
                                let _ = SetCursor(Some(cursor));
                            }
                        }
                        return Some(LRESULT(1));
                    }
                }
                None
            }
            WM_KILLFOCUS => {
                if self.focus == Some(Id::Field) {
                    self.focus = None;
                    if let Some(himc) = self.input.himc.take() {
                        unsafe {
                            let _ = ImmReleaseContext(self.hwnd, himc);
                        }
                    }
                    self.input.composing.clear();
                    self.invalidate();
                }
                None
            }
            WM_SETFOCUS => None,
            WM_TIMER => {
                if wparam.0 == ID_TIMER_POLL {
                    self.poll_progress_file();
                } else if wparam.0 == ID_TIMER_CARET {
                    self.caret_on = !self.caret_on;
                    if self.focus == Some(Id::Field) {
                        self.invalidate();
                    }
                }
                Some(LRESULT(0))
            }
            WM_KEYDOWN => {
                let key = wparam.0 as u16;
                if self.focus == Some(Id::Field) && self.on_key(wparam) {
                    self.refresh_space_text();
                    self.invalidate();
                    return Some(LRESULT(0));
                }
                // 忽略按键自动重复，避免按住 Enter/Space 连续触发页面动作。
                let repeat = (lparam.0 & (1 << 30)) != 0;
                if !repeat {
                    self.on_nav_key(key);
                }
                Some(LRESULT(0))
            }
            WM_CHAR => {
                if self.focus == Some(Id::Field) && self.input.composing.is_empty() {
                    let ch = wparam.0 as u16;
                    if ch >= 0x20 && ch != 0x7f {
                        self.input.insert(&[ch]);
                        self.caret_on = true;
                        self.refresh_space_text();
                        self.invalidate();
                    }
                }
                Some(LRESULT(0))
            }
            WM_IME_STARTCOMPOSITION => {
                if self.focus == Some(Id::Field) {
                    unsafe {
                        self.input.himc = Some(ImmGetContext(self.hwnd));
                    }
                }
                Some(LRESULT(0))
            }
            WM_IME_COMPOSITION => {
                if self.focus == Some(Id::Field) {
                    unsafe {
                        let himc = ImmGetContext(self.hwnd);
                        let flags = lparam.0 as u32;
                        if flags & GCS_RESULTSTR.0 != 0 {
                            if let Some(s) = comp_string(himc, GCS_RESULTSTR) {
                                self.input.insert(&s);
                            }
                        }
                        if flags & GCS_COMPSTR.0 != 0 {
                            self.input.composing =
                                comp_string(himc, GCS_COMPSTR).unwrap_or_default();
                        }
                        position_composition(self.hwnd, himc, self);
                        let _ = ImmReleaseContext(self.hwnd, himc);
                    }
                    self.caret_on = true;
                    self.refresh_space_text();
                    self.invalidate();
                }
                Some(LRESULT(0))
            }
            WM_IME_ENDCOMPOSITION => {
                self.input.composing.clear();
                if let Some(himc) = self.input.himc.take() {
                    unsafe {
                        let _ = ImmReleaseContext(self.hwnd, himc);
                    }
                }
                self.invalidate();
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
                if self.blocks_close() {
                    return Some(LRESULT(0));
                }
                unsafe {
                    let _ = DestroyWindow(self.hwnd);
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

    fn activate(&mut self, id: Id) {
        match id {
            Id::StartInstall => {
                self.page = self.start_page;
                self.set_focus(None);
                if self.page == Page::Path {
                    self.refresh_space_text();
                }
            }
            Id::Quit | Id::Close => {
                if !self.blocks_close() {
                    unsafe {
                        let _ = DestroyWindow(self.hwnd);
                    }
                }
            }
            Id::Finish => self.finish(),
            Id::FailBack => self.return_from_failure(),
            Id::FailClose => unsafe {
                let _ = DestroyWindow(self.hwnd);
            },
            Id::Back => {
                self.page = Page::Welcome;
                self.set_focus(None);
            }
            Id::Install => self.request_install(self.checks[0], self.checks[1]),
            Id::UpdateNow => {
                let flags = match (shell::desktop_dir(), shell::start_menu_programs_dir()) {
                    (Ok(desktop), Ok(programs)) => update_shortcut_flags(&desktop, &programs),
                    _ => (false, false),
                };
                self.request_install(flags.0, flags.1);
            }
            Id::Browse => {
                let current = String::from_utf16_lossy(&self.input.text);
                if let Some(path) = browse_folder(self.hwnd, &current) {
                    self.set_input_text(&path.to_string_lossy());
                }
            }
            Id::DesktopCheck => self.checks[0] = !self.checks[0],
            Id::StartMenuCheck => self.checks[1] = !self.checks[1],
            Id::RunCheck => self.checks[2] = !self.checks[2],
            Id::Field
            | Id::FailRetry
            | Id::Uninstall
            | Id::Cancel
            | Id::DeleteConfig
            | Id::DialogOk
            | Id::DialogCancel => {}
        }
    }

    fn focus_order(&self) -> Vec<Id> {
        match self.page {
            Page::Welcome => vec![Id::StartInstall, Id::Quit],
            Page::Update => vec![Id::Back, Id::UpdateNow],
            Page::Path => vec![
                Id::Field,
                Id::Browse,
                Id::DesktopCheck,
                Id::StartMenuCheck,
                Id::Back,
                Id::Install,
            ],
            Page::Progress => {
                if self.failed {
                    vec![Id::FailBack, Id::FailClose]
                } else {
                    Vec::new()
                }
            }
            Page::Finish => vec![Id::RunCheck, Id::Finish],
        }
    }

    fn set_focus(&mut self, focus: Option<Id>) {
        if self.focus == Some(Id::Field) && focus != Some(Id::Field) {
            if let Some(himc) = self.input.himc.take() {
                unsafe {
                    let _ = ImmReleaseContext(self.hwnd, himc);
                }
            }
            self.input.composing.clear();
        }
        self.focus = focus;
        if focus == Some(Id::Field) {
            self.caret_on = true;
            unsafe {
                let _ = SetFocus(Some(self.hwnd));
            }
        }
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
            Page::Welcome => Some(Id::StartInstall),
            Page::Update => Some(Id::UpdateNow),
            Page::Path => Some(Id::Install),
            Page::Progress if self.failed => Some(Id::FailBack),
            Page::Progress => None,
            Page::Finish => Some(Id::Finish),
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
                Page::Welcome => {}
                Page::Update | Page::Path => {
                    self.activate(Id::Back);
                    self.invalidate();
                }
                Page::Progress if !self.failed => {}
                Page::Progress | Page::Finish => {
                    self.activate(Id::Close);
                    self.invalidate();
                }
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

    fn on_key(&mut self, wparam: WPARAM) -> bool {
        let shift = (unsafe { GetKeyState(VK_SHIFT.0 as i32) } as u16 & 0x8000) != 0;
        let ctrl = (unsafe { GetKeyState(VK_CONTROL.0 as i32) } as u16 & 0x8000) != 0;
        let key = wparam.0 as u16;
        self.caret_on = true;
        if key == VK_BACK.0 {
            self.input.backspace();
        } else if key == VK_DELETE.0 {
            self.input.delete();
        } else if key == VK_LEFT.0 {
            if ctrl {
                self.input.move_word(false, shift);
            } else {
                self.input.move_caret(false, shift);
            }
        } else if key == VK_RIGHT.0 {
            if ctrl {
                self.input.move_word(true, shift);
            } else {
                self.input.move_caret(true, shift);
            }
        } else if key == VK_HOME.0 {
            self.input.home(shift);
        } else if key == VK_END.0 {
            self.input.end(shift);
        } else if ctrl && key == 0x41 {
            self.input.select_all();
        } else if ctrl && key == 0x43 {
            if let Some(units) = self.input.selected_units().map(|s| s.to_vec()) {
                crate::ui::clipboard::set_text(&units);
            }
        } else if ctrl && key == 0x58 {
            if let Some(units) = self.input.selected_units().map(|s| s.to_vec()) {
                crate::ui::clipboard::set_text(&units);
                self.input.delete_selection();
            }
        } else if ctrl && key == 0x56 {
            if let Some(units) = crate::ui::clipboard::get_text() {
                self.input.insert(&units);
            }
        } else {
            return false;
        }
        true
    }

    /// 把点击的 x 映射到最近的字符边界，考虑水平滚动偏移。
    fn caret_index_at(&mut self, x: f32) -> usize {
        let inner_x = FIELD_RECT.x + crate::ui::widgets::FIELD_PAD_X;
        let inner_w = (FIELD_RECT.w - crate::ui::widgets::FIELD_PAD_X * 2.0).max(1.0);
        let scroll = crate::ui::widgets::text_scroll(
            &mut self.text,
            &self.input.text,
            self.input.caret,
            &self.input.composing,
            14.0,
            inner_w,
        );
        let target = x - inner_x + scroll;
        let mut best = 0usize;
        let mut best_d = f32::MAX;
        for i in 0..=self.input.text.len() {
            if i > 0 && (0xDC00..=0xDFFF).contains(&self.input.text[i - 1]) {
                continue;
            }
            let prefix = String::from_utf16_lossy(&self.input.text[..i]);
            let (w, _) = self.text.measure(&prefix, 14.0, false);
            let d = (w - target).abs();
            if d < best_d {
                best_d = d;
                best = i;
            }
        }
        best
    }
}

pub fn browse_initial_dir(raw_path: &str) -> Option<PathBuf> {
    let trimmed = raw_path.trim();
    if !trimmed.is_empty() {
        let mut probe = PathBuf::from(trimmed);
        loop {
            if probe.is_dir() {
                return Some(std::path::absolute(&probe).unwrap_or(probe));
            }
            match probe.parent() {
                Some(parent) if !parent.as_os_str().is_empty() => probe = parent.to_path_buf(),
                _ => break,
            }
        }
    }
    let program_files = std::env::var_os("ProgramFiles")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(r"C:\Program Files"));
    program_files.is_dir().then_some(program_files)
}

fn browse_folder(hwnd: HWND, current_path: &str) -> Option<PathBuf> {
    unsafe {
        let dialog: IFileOpenDialog =
            CoCreateInstance(&FileOpenDialog, None, CLSCTX_INPROC_SERVER).ok()?;
        let options = dialog.GetOptions().ok()?;
        dialog
            .SetOptions(options | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM)
            .ok()?;
        let title = to_wide("选择安装目录");
        let _ = dialog.SetTitle(PCWSTR(title.as_ptr()));
        if let Some(dir) = browse_initial_dir(current_path) {
            let wide = to_wide(&dir.to_string_lossy());
            if let Ok(item) = SHCreateItemFromParsingName::<_, Option<&windows::Win32::System::Com::IBindCtx>, IShellItem>(
                PCWSTR(wide.as_ptr()),
                None,
            ) {
                let _ = dialog.SetFolder(&item);
            }
        }
        dialog.Show(Some(hwnd)).ok()?;
        let item = dialog.GetResult().ok()?;
        let name = item.GetDisplayName(SIGDN_FILESYSPATH).ok()?;
        let text = name.to_string().ok();
        CoTaskMemFree(Some(name.0 as *const c_void));
        text.map(PathBuf::from)
    }
}

fn launch_app(exe: &Path, dir: &Path) {
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};
    const DETACHED_PROCESS: u32 = 0x0000_0008;
    let _ = Command::new(exe)
        .current_dir(dir)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .creation_flags(DETACHED_PROCESS)
        .spawn();
}

pub(crate) fn to_wide(value: &str) -> Vec<u16> {
    value.encode_utf16().chain(std::iter::once(0)).collect()
}

unsafe fn comp_string(himc: HIMC, flag: IME_COMPOSITION_STRING) -> Option<Vec<u16>> {
    let bytes = ImmGetCompositionStringW(himc, flag, None, 0);
    if bytes <= 0 {
        return Some(Vec::new());
    }
    let mut buf = vec![0u8; bytes as usize];
    let n = ImmGetCompositionStringW(
        himc,
        flag,
        Some(buf.as_mut_ptr() as *mut c_void),
        bytes as u32,
    );
    if n <= 0 {
        return None;
    }
    let units = std::slice::from_raw_parts(buf.as_ptr() as *const u16, (n as usize) / 2);
    Some(units.to_vec())
}

unsafe fn position_composition(hwnd: HWND, himc: HIMC, app: &mut App) {
    let caret = app.input.caret.min(app.input.text.len());
    let prefix = String::from_utf16_lossy(&app.input.text[..caret]);
    let (w, _) = app.text.measure(&prefix, 14.0, false);
    let x = ((FIELD_RECT.x + 11.0 + w) * app.scale) as i32;
    let y = ((FIELD_RECT.y + 24.0) * app.scale) as i32;
    let form = COMPOSITIONFORM {
        dwStyle: CFS_POINT,
        ptCurrentPos: POINT { x, y },
        rcArea: RECT::default(),
    };
    let _ = ImmSetCompositionWindow(himc, &form);
    let _ = hwnd;
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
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
    use crate::core::test_util::TempDir;

    #[test]
    fn default_path_prefers_registry_then_program_files() {
        let old = PathBuf::from(r"D:\旧安装位置\取色卡");
        assert_eq!(default_install_path(Some(old.clone())), old);
        let fallback = default_install_path(None);
        assert!(fallback.is_absolute());
        assert_eq!(fallback.file_name().unwrap().to_string_lossy(), APP_NAME);
    }

    #[test]
    fn space_info_formats_required_and_available() {
        let one_mb = 1024 * 1024;
        assert_eq!(
            format_space_info(Some(one_mb), Some(128 * one_mb)),
            "所需空间：1.0 MB    可用空间：128.0 MB"
        );
        assert_eq!(
            format_space_info(None, Some(one_mb)),
            "所需空间：-- MB    可用空间：1.0 MB"
        );
        let temp = TempDir::new("space-info");
        let text = space_info_for_path(&temp.path().to_string_lossy(), None);
        assert!(text.starts_with("所需空间：-- MB    可用空间："));
        assert!(text.ends_with(" MB"));
        let with_sizes = space_info_for_path(&temp.path().to_string_lossy(), Some(&[1024]));
        assert!(!with_sizes.starts_with("所需空间：-- MB"), "{with_sizes}");
        assert!(with_sizes.ends_with(" MB"));
        assert_eq!(space_info_for_path("  ", Some(&[1024])), "所需空间：-- MB    可用空间：-- MB");
    }

    #[test]
    fn path_preview_shows_final_path_and_note_or_error() {
        let temp = TempDir::new("path-preview");
        let empty = temp.path().join("empty");
        std::fs::create_dir_all(&empty).unwrap();

        for target in [temp.path().join("missing"), empty] {
            let preview = path_preview(&target.to_string_lossy());
            assert!(!preview.error);
            assert_eq!(preview.line, format!("将安装到：{}", target.display()));
            assert_eq!(
                preview.note,
                "卸载时只删除取色卡自己的文件，该目录中的其他文件会保留"
            );
        }

        let non_empty = temp.path().join("non-empty");
        std::fs::create_dir_all(&non_empty).unwrap();
        std::fs::write(non_empty.join("user.txt"), b"keep").unwrap();
        let subdir_preview = path_preview(&non_empty.to_string_lossy());
        assert!(!subdir_preview.error);
        assert_eq!(
            subdir_preview.line,
            format!("将安装到：{}", non_empty.join(APP_NAME).display())
        );
        assert_eq!(
            subdir_preview.note,
            format!("该目录包含其他文件，将在其下新建「{APP_NAME}」文件夹")
        );

        let installed = temp.path().join("installed");
        std::fs::create_dir_all(&installed).unwrap();
        std::fs::write(installed.join(APP_EXE_NAME), b"exe").unwrap();
        std::fs::write(installed.join("user.txt"), b"keep").unwrap();
        let update_preview = path_preview(&installed.to_string_lossy());
        assert!(!update_preview.error);
        assert_eq!(
            update_preview.line,
            format!("将安装到：{}", installed.display())
        );
        assert_eq!(
            update_preview.note,
            "将更新该目录中的取色卡，只替换取色卡自己的文件"
        );

        for invalid in ["  ", ".", "C:\\"] {
            let error_preview = path_preview(invalid);
            assert!(error_preview.error, "{invalid}");
            assert!(error_preview.note.is_empty(), "{invalid}");
            assert!(!error_preview.line.contains("将安装到："), "{invalid}");
        }
    }

    #[test]
    fn browse_initial_dir_prefers_existing_dir_then_parent_then_program_files() {
        let temp = TempDir::new("browse-initial");
        let existing = temp.path().join("existing");
        std::fs::create_dir_all(existing.join("nested")).unwrap();
        let raw = existing.join("nested").to_string_lossy().into_owned();
        assert_eq!(browse_initial_dir(&raw), Some(std::path::absolute(existing.join("nested")).unwrap()));

        let missing = temp.path().join("missing").join("deep");
        assert_eq!(
            browse_initial_dir(&missing.to_string_lossy()),
            Some(std::path::absolute(temp.path()).unwrap())
        );

        let fallback = browse_initial_dir("");
        let program_files = std::env::var_os("ProgramFiles").map(PathBuf::from);
        match program_files {
            Some(path) if path.is_dir() => assert_eq!(fallback, Some(path)),
            _ => assert_eq!(fallback, None),
        }
    }

    #[test]
    fn startup_mode_routes_existing_install_to_update_page() {
        let temp = TempDir::new("startup-update");
        let old_path = temp.path().join("取色卡");
        std::fs::create_dir_all(&old_path).unwrap();
        std::fs::write(old_path.join(APP_EXE_NAME), b"exe").unwrap();

        let mode = resolve_startup_mode(Some(old_path.clone()));
        assert_eq!(mode, StartupMode::Update(old_path.clone()));
        assert_eq!(mode.start_page(), Page::Update);
        assert_eq!(mode.into_path(), old_path);

        let uninstall_only = temp.path().join("仅卸载器");
        std::fs::create_dir_all(&uninstall_only).unwrap();
        std::fs::write(uninstall_only.join("uninstall.exe"), b"uninstaller").unwrap();
        assert_eq!(
            resolve_startup_mode(Some(uninstall_only.clone())),
            StartupMode::Update(uninstall_only)
        );
    }

    #[test]
    fn startup_mode_requires_install_marker_for_update() {
        let temp = TempDir::new("startup-no-marker");
        let old_path = temp.path().join("非应用目录");
        std::fs::create_dir_all(&old_path).unwrap();
        std::fs::write(old_path.join("user.txt"), b"keep").unwrap();

        let mode = resolve_startup_mode(Some(old_path.clone()));
        assert_eq!(mode, StartupMode::Install(old_path.clone()));
        assert_eq!(mode.start_page(), Page::Path);
        assert_eq!(mode.into_path(), old_path);
    }

    #[test]
    fn update_shortcut_flags_follow_existing_shortcuts() {
        let temp = TempDir::new("update-shortcuts");
        let desktop = temp.path().join("Desktop");
        let programs = temp.path().join("Programs");
        assert_eq!(update_shortcut_flags(&desktop, &programs), (false, false));

        std::fs::create_dir_all(&desktop).unwrap();
        std::fs::write(desktop.join("取色卡.lnk"), b"lnk").unwrap();
        assert_eq!(update_shortcut_flags(&desktop, &programs), (true, false));

        let group = programs.join("取色卡");
        std::fs::create_dir_all(&group).unwrap();
        std::fs::write(group.join("卸载.lnk"), b"lnk").unwrap();
        assert_eq!(update_shortcut_flags(&desktop, &programs), (true, false));

        std::fs::write(group.join("取色卡.lnk"), b"lnk").unwrap();
        assert_eq!(update_shortcut_flags(&desktop, &programs), (true, true));
    }

    #[test]
    fn startup_mode_prefills_stale_registry_path_for_install_page() {
        let temp = TempDir::new("startup-stale");
        let old_path = temp.path().join("已删除的安装目录");

        let mode = resolve_startup_mode(Some(old_path.clone()));
        assert_eq!(mode, StartupMode::Install(old_path.clone()));
        assert_eq!(mode.start_page(), Page::Path);
        assert_eq!(mode.into_path(), old_path);
    }

    #[test]
    fn startup_mode_defaults_to_program_files_when_registry_missing_or_empty() {
        let expected = default_install_path(None);
        for value in [None, Some(PathBuf::new())] {
            let mode = resolve_startup_mode(value);
            assert_eq!(mode, StartupMode::Install(expected.clone()));
            assert_eq!(mode.start_page(), Page::Path);
            assert_eq!(mode.into_path(), expected);
        }
    }

    #[test]
    fn path_validation_rejects_empty_and_system_dirs_with_reasons() {
        assert_eq!(
            normalize_and_validate_path("  "),
            Err("安装路径不能为空".to_string())
        );
        assert_eq!(
            normalize_and_validate_path(r"C:\Windows\app"),
            Err("不能安装到 Windows 或 System32 目录".to_string())
        );
        assert_eq!(
            normalize_and_validate_path(r"C:\"),
            Err("不能直接安装到磁盘根目录".to_string())
        );
        assert_eq!(
            normalize_and_validate_path(r#"C:\bad"path"#),
            Err("安装路径不能包含引号".to_string())
        );
        assert_eq!(
            normalize_and_validate_path(r"C:\foo\..\bar"),
            Err("安装路径不能包含 .、.. 或尾部点/空格的部件".to_string())
        );

        let temp = TempDir::new("path-validate");
        let target = temp.path().join("取色卡");
        assert_eq!(
            normalize_and_validate_path(&target.to_string_lossy()),
            Ok(target)
        );
    }
}
