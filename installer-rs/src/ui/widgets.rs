//! 控件绘制与命中矩形收集。

use crate::ui::d2d::{Gfx, Rect};
use crate::ui::text::{Align, Text};
use crate::ui::theme::{palette, Palette, Rgba};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Page {
    Welcome,
    Update,
    Path,
    Progress,
    Finish,
}

pub const WIN_W: f32 = 520.0;
pub const WIN_H: f32 = 380.0;
/// 输入框文字左右内边距：真实窗口测量为 13.5 逻辑像素，光标定位与滚动共用。
pub const FIELD_PAD_X: f32 = 13.5;

pub const TITLEBAR_H: f32 = 32.0;
/// 页面坐标即窗口绝对坐标：ground truth 的测量值已含 40px 顶部与 30px 页边距。
pub const CONTENT_X: f32 = 0.0;
pub const CONTENT_Y: f32 = 0.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Id {
    StartInstall,
    Quit,
    Back,
    Install,
    UpdateNow,
    Finish,
    Browse,
    DesktopCheck,
    StartMenuCheck,
    RunCheck,
    Close,
    Field,
    FailBack,
    FailRetry,
    FailClose,
    Uninstall,
    Cancel,
    DeleteConfig,
    DialogOk,
    DialogCancel,
}

impl Id {
    pub fn is_button(self) -> bool {
        matches!(
            self,
            Id::StartInstall
                | Id::Quit
                | Id::Back
                | Id::Install
                | Id::UpdateNow
                | Id::Finish
                | Id::Browse
                | Id::Close
                | Id::FailBack
                | Id::FailRetry
                | Id::FailClose
                | Id::Uninstall
                | Id::Cancel
                | Id::DialogOk
                | Id::DialogCancel
        )
    }

    pub fn is_checkbox(self) -> bool {
        matches!(
            self,
            Id::DesktopCheck | Id::StartMenuCheck | Id::RunCheck | Id::DeleteConfig
        )
    }
}

#[derive(Clone)]
pub struct UiSnap {
    pub page: Page,
    pub dark: bool,
    pub hover: Option<Id>,
    pub pressed: Option<Id>,
    pub focus: Option<Id>,
    pub checks: [bool; 3],
    pub input: Vec<u16>,
    pub caret: usize,
    pub sel: Option<(usize, usize)>,
    pub composing: Vec<u16>,
    pub progress: f32,
    pub caret_on: bool,
    pub status: String,
    pub space_text: String,
    pub path_preview: String,
    pub path_note: String,
    pub path_error: bool,
    pub failed: bool,
    pub title: String,
    pub updating: bool,
    pub installed_version: Option<String>,
    pub close_disabled: bool,
    pub warnings: Vec<String>,
    pub uninstall_file_count: usize,
    pub uninstall_total_bytes: u64,
}

pub struct Painter<'a> {
    pub g: &'a mut Gfx,
    pub t: &'a mut Text,
    pub snap: UiSnap,
    pub pal: &'static Palette,
    pub hits: Vec<(Id, Rect)>,
    pub win_w: f32,
    pub win_h: f32,
}

impl<'a> Painter<'a> {
    pub fn new(g: &'a mut Gfx, t: &'a mut Text, snap: UiSnap) -> Self {
        let pal = palette(snap.dark);
        Self {
            g,
            t,
            snap,
            pal,
            hits: Vec::new(),
            win_w: WIN_W,
            win_h: WIN_H,
        }
    }

    pub fn draw(&mut self) {
        self.draw_chrome();
        crate::ui::page::draw(self);
    }

    pub fn draw_chrome(&mut self) {
        let pal = self.pal;
        self.g
            .fill_rect(Rect::new(0.0, 0.0, self.win_w, self.win_h), pal.bg);
        self.titlebar();
    }

    fn titlebar(&mut self) {
        let pal = self.pal;
        self.g.draw_logo(Rect::new(10.0, 6.0, 20.0, 20.0));
        let title = self.snap.title.clone();
        let y = self.t.vcenter(&title, 13.0, false, 0.0, TITLEBAR_H);
        self.t.draw(
            self.g,
            &title,
            38.0,
            y,
            13.0,
            false,
            pal.fg,
            Align::Left,
        );

        let close = Rect::new(self.win_w - 46.0, 0.0, 46.0, TITLEBAR_H);
        let close_disabled = self.snap.close_disabled;
        if !close_disabled {
            self.register(Id::Close, close);
        }
        let hovered = !close_disabled && self.snap.hover == Some(Id::Close);
        if hovered {
            self.g.fill_rect(close, pal.close_hover);
        }
        let fg = if hovered {
            pal.close_fg
        } else if close_disabled {
            pal.sub
        } else {
            pal.fg
        };
        let cx = close.x + close.w / 2.0;
        let cy = close.y + close.h / 2.0;
        self.g.line(cx - 4.5, cy - 4.5, cx + 4.5, cy + 4.5, fg, 1.0);
        self.g.line(cx - 4.5, cy + 4.5, cx + 4.5, cy - 4.5, fg, 1.0);
    }

    pub fn register(&mut self, id: Id, r: Rect) {
        self.hits.push((id, r));
    }

    pub fn text(
        &mut self,
        s: &str,
        x: f32,
        y: f32,
        size: f32,
        bold: bool,
        color: Rgba,
        align: Align,
    ) {
        self.t.draw(self.g, s, x, y, size, bold, color, align);
    }

    pub fn text_vcenter(
        &mut self,
        s: &str,
        x: f32,
        top: f32,
        height: f32,
        size: f32,
        bold: bool,
        color: Rgba,
        align: Align,
    ) {
        let y = self.t.vcenter(s, size, bold, top, height);
        self.text(s, x, y, size, bold, color, align);
    }

    pub fn text_wrapped_center(
        &mut self,
        s: &str,
        center_x: f32,
        mut y: f32,
        max_width: f32,
        size: f32,
        color: Rgba,
        line_height: f32,
    ) {
        let lines = wrap_text(self.t, s, size, max_width);
        for line in lines {
            self.text(&line, center_x, y, size, false, color, Align::Center);
            y += line_height;
        }
    }

    pub fn button(&mut self, id: Id, r: Rect, label: &str, primary: bool, disabled: bool) {
        self.register(id, r);
        let hovered = self.snap.hover == Some(id) && !disabled;
        let pressed = self.snap.pressed == Some(id) && hovered;
        let (fill, border, edge, fg) = button_colors(
            self.pal,
            self.snap.dark,
            primary,
            disabled,
            pressed,
            hovered,
        );
        self.g.fill_round(r, 5.0, fill);
        if let Some(b) = border {
            self.g.stroke_round_inside(r, 5.0, b, 1.0);
        }
        if let Some(e) = edge {
            self.g.bottom_edge(r, 5.0, e, 1.0);
        }
        self.text_vcenter(
            label,
            r.x + r.w / 2.0,
            r.y,
            r.h,
            14.0,
            false,
            fg,
            Align::Center,
        );
        if self.snap.focus == Some(id) && !disabled {
            self.focus_ring(r, 5.0);
        }
    }

    fn focus_ring(&mut self, r: Rect, radius: f32) {
        let pal = self.pal;
        let ring = Rect::new(r.x - 2.0, r.y - 2.0, r.w + 4.0, r.h + 4.0);
        self.g.stroke_round(ring, radius + 2.0, pal.accent, 1.5);
    }

    pub fn field(&mut self, id: Id, r: Rect) {
        self.register(id, r);
        let focused = self.snap.focus == Some(id);
        let hovered = self.snap.hover == Some(id);
        let pal = self.pal;

        let (fill, edge) = if focused {
            (pal.field_bg_focus, None)
        } else if hovered {
            (pal.btn_hover, Some(pal.field_bottom))
        } else {
            (pal.field_bg, Some(pal.field_bottom))
        };
        self.g.fill_round(r, 5.0, fill);
        self.g.stroke_round_inside(r, 5.0, pal.field_border, 1.0);
        if let Some(e) = edge {
            self.g.bottom_edge(r, 5.0, e, 1.0);
        }

        let size = 14.0;
        let inner_x = r.x + FIELD_PAD_X;
        let inner_w = (r.w - FIELD_PAD_X * 2.0).max(1.0);
        let text = String::from_utf16_lossy(&self.snap.input);
        let comp = String::from_utf16_lossy(&self.snap.composing);
        // 行高取 DWrite 实测值，选区与光标按行高铺满，与 Qt 的 QFontMetrics.height() 对齐
        let (_, line_h) = self.t.measure("Hg", size, false);
        let line_y = r.y + (r.h - line_h) / 2.0;
        let scroll = text_scroll(
            self.t,
            &self.snap.input,
            self.snap.caret,
            &self.snap.composing,
            size,
            inner_w,
        );

        self.g
            .push_clip(Rect::new(inner_x, r.y + 1.0, inner_w, r.h - 2.0));
        if text.is_empty() && comp.is_empty() {
            // QPalette::PlaceholderText 取 control_fg 50% 透明度
            let placeholder = Rgba(
                pal.control_fg.0,
                pal.control_fg.1,
                pal.control_fg.2,
                128,
            );
            let y = self.t.vcenter("选择安装目录", size, false, r.y, r.h);
            self.t.draw(
                self.g,
                "选择安装目录",
                inner_x,
                y,
                size,
                false,
                placeholder,
                Align::Left,
            );
        } else if comp.is_empty() {
            let ty = self.t.vcenter(&text, size, false, r.y, r.h);
            if let Some((a, b)) = self.snap.sel {
                let a = a.min(self.snap.input.len());
                let b = b.min(self.snap.input.len());
                let before = String::from_utf16_lossy(&self.snap.input[..a]);
                let mid = String::from_utf16_lossy(&self.snap.input[a..b]);
                let after = String::from_utf16_lossy(&self.snap.input[b..]);
                let (bw, _) = self.t.measure(&before, size, false);
                let (mw, _) = self.t.measure(&mid, size, false);
                let sel_bg = if self.snap.dark { pal.accent } else { pal.accent_l1 };
                self.g.fill_rect(
                    Rect::new(inner_x - scroll + bw, line_y, mw.max(1.0), line_h),
                    sel_bg,
                );
                self.t.draw(self.g, &before, inner_x - scroll, ty, size, false, pal.control_fg, Align::Left);
                self.t.draw(
                    self.g,
                    &mid,
                    inner_x - scroll + bw,
                    ty,
                    size,
                    false,
                    pal.on_accent,
                    Align::Left,
                );
                self.t.draw(
                    self.g,
                    &after,
                    inner_x - scroll + bw + mw,
                    ty,
                    size,
                    false,
                    pal.control_fg,
                    Align::Left,
                );
            } else {
                self.t.draw(self.g, &text, inner_x - scroll, ty, size, false, pal.control_fg, Align::Left);
            }
        } else {
            let caret = self.snap.caret.min(self.snap.input.len());
            let mut display = String::from_utf16_lossy(&self.snap.input[..caret]);
            display.push_str(&comp);
            display.push_str(&String::from_utf16_lossy(&self.snap.input[caret..]));
            let ty = self.t.vcenter(&display, size, false, r.y, r.h);
            self.t.draw(
                self.g,
                &display,
                inner_x - scroll,
                ty,
                size,
                false,
                pal.control_fg,
                Align::Left,
            );
            let pre = String::from_utf16_lossy(&self.snap.input[..caret]);
            let (pw, _) = self.t.measure(&pre, size, false);
            let (cw, _) = self.t.measure(&comp, size, false);
            self.g.fill_rect(
                Rect::new(inner_x - scroll + pw, line_y + line_h - 2.0, cw, 1.0),
                pal.control_fg,
            );
        }
        if focused && self.snap.caret_on && comp.is_empty() {
            let caret = self.snap.caret.min(self.snap.input.len());
            let pre = String::from_utf16_lossy(&self.snap.input[..caret]);
            let (pw, _) = self.t.measure(&pre, size, false);
            self.g.fill_rect(
                Rect::new(inner_x - scroll + pw, line_y, 1.0, line_h),
                pal.control_fg,
            );
        }
        self.g.pop_clip();
        // 原版在 super().paintEvent() 之后才叠高亮带，带子盖住文字与选区的底部
        if focused {
            self.g.band(r, 5.0, 10.0, 8.0, pal.accent);
        }
    }

    /// 只读路径框：外观与输入框一致，不注册命中区、不显示焦点与光标。
    pub fn field_read_only(&mut self, r: Rect) {
        let pal = self.pal;
        self.g.fill_round(r, 5.0, pal.field_bg);
        self.g.stroke_round_inside(r, 5.0, pal.field_border, 1.0);
        self.g.bottom_edge(r, 5.0, pal.field_bottom, 1.0);

        let size = 14.0;
        let inner_x = r.x + FIELD_PAD_X;
        let inner_w = (r.w - FIELD_PAD_X * 2.0).max(1.0);
        let text = String::from_utf16_lossy(&self.snap.input);
        let ty = self.t.vcenter(&text, size, false, r.y, r.h);
        self.g
            .push_clip(Rect::new(inner_x, r.y + 1.0, inner_w, r.h - 2.0));
        self.t.draw(
            self.g,
            &text,
            inner_x,
            ty,
            size,
            false,
            pal.control_fg,
            Align::Left,
        );
        self.g.pop_clip();
    }

    pub fn check(&mut self, id: Id, x: f32, y: f32, label: &str, checked: bool) {
        let size = 20.0;
        let (tw, _) = self.t.measure(label, 14.0, false);
        let w = size + 8.0 + tw + 2.0;
        let r = Rect::new(x, y, w, size);
        self.register(id, r);
        let hovered = self.snap.hover == Some(id);
        let pal = self.pal;
        let box_r = Rect::new(x, y, size, size);
        if checked {
            let fill = if hovered { pal.accent_l1 } else { pal.accent };
            self.g.fill_round(box_r, 4.5, fill);
            self.g.check_mark(box_r, pal.on_accent);
        } else {
            let fill = if hovered { pal.btn_hover } else { pal.check_bg };
            self.g.fill_round(box_r, 4.5, fill);
            self.g.stroke_round(box_r, 4.5, pal.check_border, 1.0);
        }
        self.text_vcenter(
            label,
            x + size + 8.0,
            y,
            size,
            14.0,
            false,
            pal.control_fg,
            Align::Left,
        );
        if self.snap.focus == Some(id) {
            self.focus_ring(box_r, 4.5);
        }
    }

    pub fn progress(&mut self, r: Rect, value: f32) {
        let pal = self.pal;
        self.g.fill_rect(
            Rect::new(r.x, r.y + r.h / 2.0, r.w, 1.0),
            pal.track,
        );
        let cw = (r.w * value / 100.0).round();
        if cw >= 2.0 {
            self.g
                .pill(Rect::new(r.x, r.y, cw, r.h), pal.accent);
        }
    }
}

/// 光标越过右边界时把文本整体左移，保持光标可见（水平滚动）。
pub fn text_scroll(    t: &mut Text,
    units: &[u16],
    caret: usize,
    composing: &[u16],
    font: f32,
    inner_w: f32,
) -> f32 {
    let caret = caret.min(units.len());
    let mut prefix = String::from_utf16_lossy(&units[..caret]);
    if !composing.is_empty() {
        prefix.push_str(&String::from_utf16_lossy(composing));
    }
    let (cw, _) = t.measure(&prefix, font, false);
    // 留 1px 余量让末尾光标仍在裁剪区内，滚动量与原版相差不超过 1 物理像素
    (cw - (inner_w - 1.0)).max(0.0)
}

pub fn wrap_text(t: &mut Text, s: &str, size: f32, max_width: f32) -> Vec<String> {
    let mut lines = Vec::new();
    for paragraph in s.split('\n') {
        if paragraph.is_empty() {
            lines.push(String::new());
            continue;
        }
        let mut current = String::new();
        for ch in paragraph.chars() {
            let mut candidate = current.clone();
            candidate.push(ch);
            let (width, _) = t.measure(&candidate, size, false);
            if width > max_width && !current.is_empty() {
                lines.push(current);
                current = ch.to_string();
            } else {
                current = candidate;
            }
        }
        if !current.is_empty() {
            lines.push(current);
        }
    }
    lines
}

/// 单行文本超出宽度时保留开头并追加省略号。
pub fn truncate_with_ellipsis(t: &mut Text, s: &str, size: f32, max_width: f32) -> String {
    let (width, _) = t.measure(s, size, false);
    if width <= max_width {
        return s.to_string();
    }
    let mut kept = String::new();
    for ch in s.chars() {
        let mut candidate = kept.clone();
        candidate.push(ch);
        candidate.push('…');
        let (width, _) = t.measure(&candidate, size, false);
        if width > max_width {
            break;
        }
        kept.push(ch);
    }
    kept.push('…');
    kept
}

fn button_colors(
    pal: &Palette,
    dark: bool,
    primary: bool,
    disabled: bool,
    pressed: bool,
    hovered: bool,
) -> (Rgba, Option<Rgba>, Option<Rgba>, Rgba) {
    if primary {
        if disabled {
            let c = if dark { crate::ui::theme::hex(0x343434) } else { crate::ui::theme::hex(0xcdcdcd) };
            return (c, Some(c), None, pal.on_accent);
        }
        if pressed {
            let c = if dark {
                crate::ui::theme::hex(0x2587d1)
            } else {
                pal.accent_l3
            };
            return (c, Some(c), None, pal.on_accent);
        }
        if hovered {
            if dark {
                return (pal.accent_d1, Some(pal.accent_l1), Some(pal.accent_l2), pal.on_accent);
            }
            return (pal.accent_l1, Some(pal.accent_l2), Some(pal.accent_d1), pal.on_accent);
        }
        return (
            pal.accent,
            Some(pal.accent_l1),
            Some(pal.accent_d1),
            pal.on_accent,
        );
    }
    if disabled {
        return (pal.btn_pressed, Some(pal.btn_border), None, pal.sub);
    }
    let fill = if pressed {
        pal.btn_pressed
    } else if hovered {
        pal.btn_hover
    } else {
        pal.btn_bg
    };
    (fill, Some(pal.btn_border), Some(pal.btn_edge), pal.control_fg)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn id_roles_distinguish_buttons_checkboxes_and_field() {
        assert!(Id::Browse.is_button());
        assert!(!Id::Browse.is_checkbox());
        assert!(Id::Cancel.is_button());
        assert!(Id::DeleteConfig.is_checkbox());
        assert!(!Id::DeleteConfig.is_button());
        assert!(!Id::Field.is_button());
        assert!(!Id::Field.is_checkbox());
    }

    #[test]
    fn truncate_with_ellipsis_keeps_short_text_and_clips_long_path() {
        let mut text = Text::new().unwrap();
        let short = "将安装到：D:\\Apps\\取色卡";
        assert_eq!(truncate_with_ellipsis(&mut text, short, 12.0, 460.0), short);

        let long = format!("将安装到：C:\\{}", "很长的目录名\\".repeat(20));
        let clipped = truncate_with_ellipsis(&mut text, &long, 12.0, 460.0);
        assert!(clipped.ends_with('…'), "{clipped}");
        assert!(long.starts_with(clipped.trim_end_matches('…')));
        let (width, _) = text.measure(&clipped, 12.0, false);
        assert!(width <= 460.0, "width={width}");
    }
}
