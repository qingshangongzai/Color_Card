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
use windows::Win32::UI::Shell::SetCurrentProcessExplicitAppUserModelID;
use windows::Win32::UI::WindowsAndMessaging::*;

use crate::constants::{
    APP_EXE_NAME, AUMID_UNINSTALL, ERROR_LOG_FILE_NAME, WINDOW_CLASS_UNINSTALL,
    WINDOW_TITLE_UNINSTALL,
};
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
const WIN_H_CONFIRM: f32 = 230.0;
const WIN_H_PROGRESS: f32 = 120.0;
const ID_TIMER_POLL: usize = 3;
const ID_TIMER_CLOSE: usize = 4;
const WM_UI_EVENT: u32 = 0x8000 + 1;
const SUCCESS_CLOSE_DELAY_MS: u32 = 1000;
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const FAIL_TEXT_TOP: f32 = 40.0;
const FAIL_TEXT_FONT: f32 = 11.0;
const FAIL_TEXT_WIDTH: f32 = 400.0;
const FAIL_TEXT_LINE_H: f32 = 15.0;
const FAIL_BUTTON_H: f32 = 28.0;
const FAIL_BOTTOM_MARGIN: f32 = 8.0;
const FAIL_GAP: f32 = 6.0;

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
    checks: [bool; 3],
    progress: f32,
    hits: Vec<(Id, Rect)>,
    scale: f32,
    title: String,
    status: String,
    failed: bool,
    working: bool,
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
    let install_dir = match current_exe.parent() {
        Some(self_dir) if self_dir.join(APP_EXE_NAME).exists() => {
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
                    dialog::alert(
                        None,
                        &DialogSpec::new(WINDOW_TITLE_UNINSTALL, &error),
                    );
                    if com_initialized {
                        unsafe { CoUninitialize() };
                    }
                    Some(self_dir.to_path_buf())
                }
            }
        }
        Some(self_dir) => {
            uninstall::detect_install_dir(self_dir, &RegistryTarget::production())
        }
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

        let dpi = GetDpiForSystem().max(96) as f32;
        let scale = dpi / 96.0;
        let width = (WIN_W * scale).round() as i32;
        let height = (WIN_H_CONFIRM * scale).round() as i32;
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

        let mut app = Box::new(App::new(hwnd, install_dir));
        app.page = if app.install_dir.is_some() {
            UiPage::Confirm
        } else {
            UiPage::NotFound
        };
        let raw = Box::into_raw(app);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, raw as isize);

        let _ = ShowWindow(hwnd, SW_SHOW);
        let _ = UpdateWindow(hwnd);

        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).0 > 0 {
            let _ = TranslateMessage(&msg);
            let _ = DispatchMessageW(&msg);
        }
    }
}

impl App {
    fn new(hwnd: HWND, install_dir: Option<PathBuf>) -> Self {
        let dpi = unsafe { GetDpiForWindow(hwnd) }.max(96) as f32;
        Self {
            hwnd,
            gfx: Gfx::new().expect("Direct2D factory"),
            text: Text::new().expect("DirectWrite factory"),
            dark: theme::system_theme_is_dark(),
            page: UiPage::NotFound,
            hover: None,
            pressed: None,
            checks: [false; 3],
            progress: 0.0,
            hits: Vec::new(),
            scale: dpi / 96.0,
            title: WINDOW_TITLE_UNINSTALL.to_string(),
            status: "准备卸载...".to_string(),
            failed: false,
            working: false,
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
            UiPage::Confirm | UiPage::NotFound => WIN_H_CONFIRM,
        }
    }

    fn snapshot(&self) -> UiSnap {
        UiSnap {
            page: Page::Welcome,
            dark: self.dark,
            hover: self.hover,
            pressed: self.pressed,
            focus: None,
            checks: self.checks,
            input: Vec::new(),
            caret: 0,
            sel: None,
            composing: Vec::new(),
            progress: self.progress,
            caret_on: false,
            status: self.status.clone(),
            space_text: String::new(),
            failed: self.failed,
            title: self.title.clone(),
            updating: false,
            installed_version: None,
        }
    }

    fn paint(&mut self) {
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
                return;
            }
        }
        self.gfx.begin();
        let snap = self.snapshot();
        let mut p = Painter::new(&mut self.gfx, &mut self.text, snap);
        p.win_w = WIN_W;
        p.win_h = logical_h;
        p.draw_chrome();
        match self.page {
            UiPage::Confirm => draw_confirm(&mut p),
            UiPage::Progress => draw_progress(&mut p),
            UiPage::NotFound => draw_not_found(&mut p),
        }
        self.hits = p.hits;
        self.gfx.end();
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
        if !app_processes(&install_dir, APP_EXE_NAME).is_empty() {
            let confirmed = dialog::confirm(
                Some(self.hwnd),
                &DialogSpec::new(
                    WINDOW_TITLE_UNINSTALL,
                    "卸载前需要关闭正在运行的取色卡，是否继续？",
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
        self.working = true;
        self.hover = None;
        self.pressed = None;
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
            Err(error) => self.fail_uninstall(&error),
            Ok(code) => {
                if code == 0 && last.as_ref().is_none_or(|progress| progress.error.is_none()) {
                    self.complete_uninstall();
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

    fn complete_uninstall(&mut self) {
        self.finish_task_resources();
        self.progress = 100.0;
        self.status = "卸载完成！".to_string();
        self.failed = false;
        self.invalidate();
        unsafe {
            let _ = SetTimer(Some(self.hwnd), ID_TIMER_CLOSE, SUCCESS_CLOSE_DELAY_MS, None);
        }
    }

    fn fail_uninstall(&mut self, reason: &str) {
        self.finish_task_resources();
        self.failed = true;
        self.status = format!("卸载失败: {reason}");
        let lines = wrap_text(&mut self.text, &self.status, FAIL_TEXT_FONT, FAIL_TEXT_WIDTH)
            .len()
            .max(1);
        let required = FAIL_TEXT_TOP
            + lines as f32 * FAIL_TEXT_LINE_H
            + FAIL_GAP
            + FAIL_BUTTON_H
            + FAIL_BOTTOM_MARGIN;
        let height = required.max(WIN_H_PROGRESS);
        if height != self.progress_height {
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
        self.invalidate();
    }

    fn close_window(&self) {
        unsafe {
            let _ = DestroyWindow(self.hwnd);
        }
    }

    fn activate(&mut self, id: Id) {
        match id {
            Id::Uninstall => self.request_uninstall(),
            Id::DeleteConfig => self.checks[0] = !self.checks[0],
            Id::Cancel | Id::FailClose | Id::Close if !self.working => self.close_window(),
            _ => {}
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
                if y <= TITLEBAR_H + 1.0 && hit != Some(Id::Close) {
                    let mut pt = POINT {
                        x: (lparam.0 & 0xffff) as i16 as i32,
                        y: ((lparam.0 >> 16) & 0xffff) as i16 as i32,
                    };
                    let mut wr = RECT::default();
                    unsafe {
                        let _ = ClientToScreen(self.hwnd, &mut pt);
                        let _ = GetWindowRect(self.hwnd, &mut wr);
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
                if let (Some(p), Some(h)) = (pressed, hit) {
                    if p == h {
                        self.activate(p);
                    }
                }
                self.invalidate();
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

fn draw_confirm(p: &mut Painter) {
    let pal = p.pal;
    p.text("确定要卸载 取色卡 吗？", 220.0, 42.0, 16.0, true, pal.fg, Align::Center);
    p.text(
        "卸载将删除程序文件和注册表项。",
        220.0,
        82.0,
        13.0,
        false,
        pal.fg,
        Align::Center,
    );
    let label = "删除用户配置和数据文件";
    let (tw, _) = p.t.measure(label, 14.0, false);
    let w = 20.0 + 8.0 + tw + 2.0;
    let x = (WIN_W - w) / 2.0;
    p.check(Id::DeleteConfig, x, 138.0, label, p.snap.checks[0]);
    p.button(Id::Uninstall, Rect::new(134.0, 178.0, 80.0, 32.0), "卸载", true, false);
    p.button(Id::Cancel, Rect::new(226.0, 178.0, 80.0, 32.0), "取消", false, false);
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
            Id::FailClose,
            Rect::new(180.0, button_y, 80.0, FAIL_BUTTON_H),
            "关闭",
            true,
            false,
        );
    } else {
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
