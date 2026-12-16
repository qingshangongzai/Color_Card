//! DirectWrite 文字：格式缓存、度量与绘制。

use std::collections::HashMap;

use windows::core::{Result, PCWSTR};
use windows::Win32::Graphics::DirectWrite::{
    DWriteCreateFactory, IDWriteFactory, IDWriteTextFormat, IDWriteTextLayout,
    DWRITE_FACTORY_TYPE_SHARED, DWRITE_FONT_STRETCH_NORMAL, DWRITE_FONT_STYLE_NORMAL,
    DWRITE_FONT_WEIGHT_BOLD, DWRITE_FONT_WEIGHT_NORMAL, DWRITE_TEXT_METRICS,
    DWRITE_WORD_WRAPPING_NO_WRAP,
};
use windows_numerics::Vector2;

use crate::ui::d2d::Gfx;
use crate::ui::theme::Rgba;

pub const DEFAULT_FAMILY: &str = "Segoe UI";

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Align {
    Left,
    Center,
}

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

fn metrics(layout: &IDWriteTextLayout) -> (f32, f32) {
    let mut m = DWRITE_TEXT_METRICS::default();
    let _ = unsafe { layout.GetMetrics(&mut m) };
    (m.width, m.height)
}

pub struct Text {
    factory: IDWriteFactory,
    formats: HashMap<(String, u32, bool), IDWriteTextFormat>,
}

impl Text {
    pub fn new() -> Result<Self> {
        let factory: IDWriteFactory = unsafe { DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED)? };
        Ok(Self {
            factory,
            formats: HashMap::new(),
        })
    }

    fn format(&mut self, family: &str, size: f32, bold: bool) -> Result<IDWriteTextFormat> {
        let k = (family.to_string(), (size * 100.0) as u32, bold);
        if let Some(f) = self.formats.get(&k) {
            return Ok(f.clone());
        }
        let family_w = wide(family);
        let locale = wide("zh-cn");
        let f = unsafe {
            self.factory.CreateTextFormat(
                PCWSTR(family_w.as_ptr()),
                None,
                if bold {
                    DWRITE_FONT_WEIGHT_BOLD
                } else {
                    DWRITE_FONT_WEIGHT_NORMAL
                },
                DWRITE_FONT_STYLE_NORMAL,
                DWRITE_FONT_STRETCH_NORMAL,
                size,
                PCWSTR(locale.as_ptr()),
            )?
        };
        unsafe {
            let _ = f.SetWordWrapping(DWRITE_WORD_WRAPPING_NO_WRAP);
        }
        self.formats.insert(k, f.clone());
        Ok(f)
    }

    fn layout(
        &mut self,
        family: &str,
        s: &str,
        size: f32,
        bold: bool,
    ) -> Result<IDWriteTextLayout> {
        let format = self.format(family, size, bold)?;
        let units: Vec<u16> = s.encode_utf16().collect();
        unsafe { self.factory.CreateTextLayout(&units, &format, 10000.0, 1000.0) }
    }

    pub fn measure(&mut self, s: &str, size: f32, bold: bool) -> (f32, f32) {
        if s.is_empty() {
            if let Ok(layout) = self.layout(DEFAULT_FAMILY, " ", size, bold) {
                let (_, h) = metrics(&layout);
                return (0.0, h);
            }
            return (0.0, size);
        }
        match self.layout(DEFAULT_FAMILY, s, size, bold) {
            Ok(layout) => metrics(&layout),
            Err(_) => (0.0, size),
        }
    }

    /// x/y 是文本左上角；Align::Center 时 x 视为中心线。
    pub fn draw(
        &mut self,
        g: &mut Gfx,
        s: &str,
        x: f32,
        y: f32,
        size: f32,
        bold: bool,
        color: Rgba,
        align: Align,
    ) {
        self.draw_in(g, DEFAULT_FAMILY, s, x, y, size, bold, color, align);
    }

    pub fn draw_in(
        &mut self,
        g: &mut Gfx,
        family: &str,
        s: &str,
        x: f32,
        y: f32,
        size: f32,
        bold: bool,
        color: Rgba,
        align: Align,
    ) {
        if s.is_empty() {
            return;
        }
        let layout = match self.layout(family, s, size, bold) {
            Ok(l) => l,
            Err(_) => return,
        };
        let mut x = x;
        if align == Align::Center {
            let (w, _) = metrics(&layout);
            x -= w / 2.0;
        }
        let brush = match g.solid_brush(color) {
            Ok(b) => b,
            Err(_) => return,
        };
        if let Some(t) = &g.target {
            unsafe {
                let _ = t.DrawTextLayout(
                    Vector2 { X: x, Y: y },
                    &layout,
                    &brush,
                    windows::Win32::Graphics::Direct2D::D2D1_DRAW_TEXT_OPTIONS_NONE,
                );
            }
        }
    }

    /// 在给定高度内垂直居中时的文本左上角 y。
    pub fn vcenter(&mut self, s: &str, size: f32, bold: bool, top: f32, height: f32) -> f32 {
        let (_, h) = self.measure(s, size, bold);
        top + (height - h) / 2.0
    }
}
