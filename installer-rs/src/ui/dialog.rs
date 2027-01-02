//! 自定义无边框模态弹窗：替代原生消息框，供安装器与卸载器共用。

use std::ffi::c_void;
use std::sync::atomic::{AtomicBool, Ordering};

use windows::core::PCWSTR;
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
use windows::Win32::Graphics::Dwm::{
    DwmSetWindowAttribute, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND,
};
use windows::Win32::Graphics::Gdi::{
    BeginPaint, ClientToScreen, EndPaint, InvalidateRect, UpdateWindow, PAINTSTRUCT,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::{GetDpiForSystem, GetDpiForWindow};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    EnableWindow, ReleaseCapture, SetCapture, SetFocus, VK_ESCAPE, VK_RETURN,
};
use windows::Win32::UI::WindowsAndMessaging::*;

use crate::ui::d2d::{Gfx, Rect};
use crate::ui::text::{Align, Text};
use crate::ui::theme;
use crate::ui::widgets::{wrap_text, Id, Page, Painter, UiSnap, TITLEBAR_H};

const DIALOG_CLASS: &str = "ColorCardDialog";
const DIALOG_W: f32 = 400.0;
const TOP: f32 = 40.0;
const BODY_ONLY_TOP: f32 = 48.0;
const HEADING_BLOCK_H: f32 = 22.0;
const GAP: f32 = 15.0;
const BOTTOM: f32 = 20.0;
const BODY_FONT: f32 = 13.0;
const BODY_LINE_H: f32 = 18.0;
const BODY_MAX_W: f32 = 360.0;
const BTN_W: f32 = 80.0;
const BTN_H: f32 = 32.0;
const BTN_GAP: f32 = 12.0;
const CLASS_ALREADY_EXISTS: u32 = 1410;

static DIALOG_CLASS_REGISTERED: AtomicBool = AtomicBool::new(false);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DialogKind {
    Alert,
    Confirm,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DialogSpec<'a> {
    pub title: &'a str,
    pub heading: Option<&'a str>,
    pub body: &'a str,
}

impl<'a> DialogSpec<'a> {
    pub fn new(title: &'a str, body: &'a str) -> Self {
        Self {
            title,
            heading: None,
            body,
        }
    }

    pub fn with_heading(title: &'a str, heading: &'a str, body: &'a str) -> Self {
        Self {
            title,
            heading: Some(heading),
            body,
        }
    }
}

pub fn body_top(has_heading: bool) -> f32 {
    if has_heading {
        TOP + HEADING_BLOCK_H + GAP
    } else {
        BODY_ONLY_TOP
    }
}

pub fn dialog_height(has_heading: bool, body_lines: usize) -> f32 {
    let lines = body_lines.max(1) as f32;
    body_top(has_heading) + lines * BODY_LINE_H + GAP + BTN_H + BOTTOM
}

pub fn alert(parent: Option<HWND>, spec: &DialogSpec) {
    let _ = run_dialog(parent, spec, DialogKind::Alert);
}

pub fn confirm(parent: Option<HWND>, spec: &DialogSpec) -> bool {
    run_dialog(parent, spec, DialogKind::Confirm)
}

struct DialogApp {
    hwnd: HWND,
    gfx: Gfx,
    text: Text,
    dark: bool,
    title: String,
    heading: Option<String>,
    lines: Vec<String>,
    confirm: bool,
    logical_h: f32,
    hover: Option<Id>,
    pressed: Option<Id>,
    hits: Vec<(Id, Rect)>,
    scale: f32,
    drag: Option<(i32, i32, i32, i32)>,
    result: Option<bool>,
}

impl DialogApp {
    fn paint(&mut self) -> bool {
        if self.gfx.target.is_none() {
            let dpi = unsafe { GetDpiForWindow(self.hwnd) }.max(96) as f32;
            self.scale = dpi / 96.0;
            let width = (DIALOG_W * self.scale).round() as u32;
            let height = (self.logical_h * self.scale).round() as u32;
            if self
                .gfx
                .create_hwnd_target(self.hwnd, dpi, width, height)
                .is_err()
            {
                return false;
            }
        }
        let snap = UiSnap {
            page: Page::Welcome,
            dark: self.dark,
            hover: self.hover,
            pressed: self.pressed,
            focus: None,
            checks: [false; 3],
            input: Vec::new(),
            caret: 0,
            sel: None,
            composing: Vec::new(),
            progress: 0.0,
            caret_on: false,
            status: String::new(),
            space_text: String::new(),
            path_preview: String::new(),
            path_note: String::new(),
            path_error: false,
            failed: false,
            title: self.title.clone(),
            updating: false,
            installed_version: None,
            close_disabled: false,
            warnings: Vec::new(),
            uninstall_file_count: 0,
            uninstall_total_bytes: 0,
        };
        let heading = self.heading.clone();
        let lines = self.lines.clone();
        let logical_h = self.logical_h;
        self.gfx.begin();
        let mut p = Painter::new(&mut self.gfx, &mut self.text, snap);
        p.win_w = DIALOG_W;
        p.win_h = logical_h;
        p.draw_chrome();
        let pal = p.pal;
        if let Some(heading) = &heading {
            p.text(
                heading,
                DIALOG_W / 2.0,
                TOP,
                16.0,
                true,
                pal.fg,
                Align::Center,
            );
        }
        let top = body_top(heading.is_some());
        for (index, line) in lines.iter().enumerate() {
            p.text(
                line,
                DIALOG_W / 2.0,
                top + index as f32 * BODY_LINE_H,
                BODY_FONT,
                false,
                pal.fg,
                Align::Center,
            );
        }
        let button_y = logical_h - BOTTOM - BTN_H;
        if self.confirm {
            let total = BTN_W * 2.0 + BTN_GAP;
            let x = (DIALOG_W - total) / 2.0;
            p.button(
                Id::DialogOk,
                Rect::new(x, button_y, BTN_W, BTN_H),
                "确定",
                true,
                false,
            );
            p.button(
                Id::DialogCancel,
                Rect::new(x + BTN_W + BTN_GAP, button_y, BTN_W, BTN_H),
                "取消",
                false,
                false,
            );
        } else {
            p.button(
                Id::DialogOk,
                Rect::new((DIALOG_W - BTN_W) / 2.0, button_y, BTN_W, BTN_H),
                "确定",
                true,
                false,
            );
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

    fn finish(&mut self, value: bool) {
        if self.result.is_none() {
            self.result = Some(value);
            unsafe {
                let _ = DestroyWindow(self.hwnd);
            }
        }
    }

    fn activate(&mut self, id: Id) {
        match id {
            Id::DialogOk => self.finish(true),
            Id::DialogCancel | Id::Close => self.finish(false),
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
                let key = wparam.0 as u16;
                if key == VK_RETURN.0 {
                    self.finish(true);
                } else if key == VK_ESCAPE.0 {
                    self.finish(false);
                }
                Some(LRESULT(0))
            }
            WM_DPICHANGED => {
                self.gfx.reset();
                self.scale = ((wparam.0 >> 16) & 0xffff) as f32 / 96.0;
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
                self.finish(false);
                Some(LRESULT(0))
            }
            WM_DESTROY => {
                if self.result.is_none() {
                    self.result = Some(false);
                }
                Some(LRESULT(0))
            }
            _ => None,
        }
    }
}

unsafe extern "system" fn dialog_wndproc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    let ptr = GetWindowLongPtrW(hwnd, GWLP_USERDATA) as *mut DialogApp;
    if !ptr.is_null() {
        let app = &mut *ptr;
        if let Some(result) = app.handle(msg, wparam, lparam) {
            return result;
        }
    }
    DefWindowProcW(hwnd, msg, wparam, lparam)
}

fn register_dialog_class(hinstance: HINSTANCE) -> bool {
    if DIALOG_CLASS_REGISTERED.load(Ordering::SeqCst) {
        return true;
    }
    let class_name = to_wide(DIALOG_CLASS);
    let wc = WNDCLASSW {
        style: CS_HREDRAW | CS_VREDRAW,
        lpfnWndProc: Some(dialog_wndproc),
        hInstance: hinstance,
        lpszClassName: PCWSTR(class_name.as_ptr()),
        hCursor: unsafe { LoadCursorW(None, IDC_ARROW).unwrap_or_default() },
        ..Default::default()
    };
    let atom = unsafe { RegisterClassW(&wc) };
    if atom == 0 {
        let already = unsafe { windows::Win32::Foundation::GetLastError().0 == CLASS_ALREADY_EXISTS };
        if !already {
            return false;
        }
    }
    DIALOG_CLASS_REGISTERED.store(true, Ordering::SeqCst);
    true
}

fn restore_parent(parent: HWND) {
    unsafe {
        let _ = EnableWindow(parent, true);
        let _ = SetForegroundWindow(parent);
        let _ = SetFocus(Some(parent));
        let _ = InvalidateRect(Some(parent), None, false);
    }
}

fn run_dialog(parent: Option<HWND>, spec: &DialogSpec, kind: DialogKind) -> bool {
    let Ok(mut text) = Text::new() else {
        return false;
    };
    let body_lines = wrap_text(&mut text, spec.body, BODY_FONT, BODY_MAX_W);
    let logical_h = dialog_height(spec.heading.is_some(), body_lines.len());
    let Ok(gfx) = Gfx::new() else {
        return false;
    };
    unsafe {
        let Ok(module) = GetModuleHandleW(None) else {
            return false;
        };
        let hinstance = HINSTANCE(module.0);
        if !register_dialog_class(hinstance) {
            return false;
        }
        let dpi = match parent {
            Some(p) => GetDpiForWindow(p).max(96) as f32,
            None => GetDpiForSystem().max(96) as f32,
        };
        let scale = dpi / 96.0;
        let width = (DIALOG_W * scale).round() as i32;
        let height = (logical_h * scale).round() as i32;
        let (x, y) = match parent {
            Some(p) => {
                let mut wr = RECT::default();
                let _ = GetWindowRect(p, &mut wr);
                let pw = wr.right - wr.left;
                let ph = wr.bottom - wr.top;
                (wr.left + (pw - width) / 2, wr.top + (ph - height) / 2)
            }
            None => {
                let screen_w = GetSystemMetrics(SM_CXSCREEN);
                let screen_h = GetSystemMetrics(SM_CYSCREEN);
                ((screen_w - width) / 2, (screen_h - height) / 2)
            }
        };
        let class_name = to_wide(DIALOG_CLASS);
        let title = to_wide(spec.title);
        let ex_style = if parent.is_none() {
            WS_EX_TOOLWINDOW
        } else {
            WINDOW_EX_STYLE(0)
        };
        let hwnd = match CreateWindowExW(
            ex_style,
            PCWSTR(class_name.as_ptr()),
            PCWSTR(title.as_ptr()),
            WS_POPUP | WS_CLIPCHILDREN,
            x,
            y,
            width,
            height,
            parent,
            None,
            Some(hinstance),
            None,
        ) {
            Ok(h) => h,
            Err(_) => {
                if let Some(p) = parent {
                    restore_parent(p);
                }
                return false;
            }
        };
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            &DWMWCP_ROUND as *const _ as *const c_void,
            std::mem::size_of::<i32>() as u32,
        );
        crate::ui::install::load_window_icon(hwnd, hinstance);
        crate::ui::prepare_window_show(hwnd);

        let mut app = Box::new(DialogApp {
            hwnd,
            gfx,
            text,
            dark: theme::system_theme_is_dark(),
            title: spec.title.to_string(),
            heading: spec.heading.map(str::to_string),
            lines: body_lines,
            confirm: kind == DialogKind::Confirm,
            logical_h,
            hover: None,
            pressed: None,
            hits: Vec::new(),
            scale,
            drag: None,
            result: None,
        });
        if !app.paint() {
            let _ = DestroyWindow(hwnd);
            return false;
        }
        let raw = Box::into_raw(app);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, raw as isize);

        if let Some(p) = parent {
            let _ = EnableWindow(p, false);
        }
        let _ = ShowWindow(hwnd, SW_SHOW);
        let _ = UpdateWindow(hwnd);
        crate::ui::reveal_window(hwnd);
        let _ = SetForegroundWindow(hwnd);
        let _ = SetFocus(Some(hwnd));

        let result: bool;
        let mut quit_code: Option<i32> = None;
        loop {
            if let Some(value) = (*raw).result {
                result = value;
                break;
            }
            let mut msg = MSG::default();
            let ret = GetMessageW(&mut msg, None, 0, 0).0;
            if ret <= 0 {
                if ret == 0 {
                    quit_code = Some(msg.wParam.0 as i32);
                }
                let _ = DestroyWindow(hwnd);
                result = (*raw).result.unwrap_or(false);
                break;
            }
            if parent == Some(msg.hwnd) {
                continue;
            }
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
        drop(Box::from_raw(raw));
        if let Some(p) = parent {
            restore_parent(p);
        }
        if let Some(code) = quit_code {
            PostQuitMessage(code);
        }
        result
    }
}

fn to_wide(value: &str) -> Vec<u16> {
    value.encode_utf16().chain(std::iter::once(0)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn elevation_layout_matches_qt_dialog_size() {
        assert_eq!(dialog_height(true, 2), 180.0);
        assert_eq!(body_top(true), 77.0);
    }

    #[test]
    fn height_fits_content_and_grows_with_wrapped_lines() {
        assert_eq!(dialog_height(false, 1), 133.0);
        assert_eq!(dialog_height(false, 2), 151.0);
        let many = dialog_height(false, 6);
        assert_eq!(many, 223.0);
        let heading_many = dialog_height(true, 4);
        assert!(heading_many > dialog_height(true, 2));
    }
}
