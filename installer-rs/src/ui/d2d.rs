//! Direct2D 绘制基建：工厂、目标、画刷与几何原语。

use std::collections::HashMap;

use windows::core::{Interface, Result};
use windows::Win32::Foundation::{HWND, D2DERR_RECREATE_TARGET};
use windows::Win32::Graphics::Direct2D::Common::{
    D2D_RECT_F, D2D_SIZE_F, D2D_SIZE_U, D2D1_ALPHA_MODE_IGNORE, D2D1_COLOR_F,
    D2D1_FIGURE_BEGIN_FILLED, D2D1_FIGURE_END_OPEN, D2D1_PIXEL_FORMAT, ID2D1SimplifiedGeometrySink,
};
use windows::Win32::Graphics::Direct2D::{
    D2D1CreateFactory, ID2D1Bitmap, ID2D1Factory, ID2D1GeometrySink, ID2D1HwndRenderTarget,
    ID2D1PathGeometry, ID2D1RenderTarget, ID2D1SolidColorBrush, ID2D1StrokeStyle,
    D2D1_ANTIALIAS_MODE_PER_PRIMITIVE, D2D1_ARC_SEGMENT, D2D1_ARC_SIZE_SMALL,
    D2D1_BITMAP_INTERPOLATION_MODE_LINEAR, D2D1_CAP_STYLE_FLAT, D2D1_DASH_STYLE_SOLID,
    D2D1_FACTORY_TYPE_SINGLE_THREADED, D2D1_FEATURE_LEVEL_DEFAULT,
    D2D1_HWND_RENDER_TARGET_PROPERTIES, D2D1_LINE_JOIN_MITER, D2D1_LINE_JOIN_ROUND,
    D2D1_PRESENT_OPTIONS_NONE, D2D1_RENDER_TARGET_PROPERTIES, D2D1_RENDER_TARGET_TYPE_DEFAULT,
    D2D1_RENDER_TARGET_USAGE_NONE, D2D1_ROUNDED_RECT, D2D1_STROKE_STYLE_PROPERTIES,
    D2D1_SWEEP_DIRECTION_COUNTER_CLOCKWISE, D2D1_TEXT_ANTIALIAS_MODE_CLEARTYPE,
};
use windows::Win32::Graphics::Dxgi::Common::DXGI_FORMAT_B8G8R8A8_UNORM;
use windows::Win32::Graphics::Imaging::{
    IWICImagingFactory, CLSID_WICImagingFactory, GUID_WICPixelFormat32bppPBGRA,
    WICBitmapDitherTypeNone, WICBitmapPaletteTypeCustom, WICDecodeMetadataCacheOnLoad,
};
use windows::Win32::System::Com::{CoCreateInstance, CLSCTX_INPROC_SERVER};
use windows_numerics::Vector2;

use crate::ui::theme::Rgba;

pub const LOGO_ICO: &[u8] = include_bytes!("../../../logo/Color Card_logo.ico");

#[derive(Clone, Copy, Debug, Default)]
pub struct Rect {
    pub x: f32,
    pub y: f32,
    pub w: f32,
    pub h: f32,
}

impl Rect {
    pub const fn new(x: f32, y: f32, w: f32, h: f32) -> Self {
        Self { x, y, w, h }
    }

    pub fn right(&self) -> f32 {
        self.x + self.w
    }

    pub fn bottom(&self) -> f32 {
        self.y + self.h
    }

    pub fn contains(&self, px: f32, py: f32) -> bool {
        px >= self.x && px <= self.right() && py >= self.y && py <= self.bottom()
    }

    fn to_d2d(&self) -> D2D_RECT_F {
        D2D_RECT_F {
            left: self.x,
            top: self.y,
            right: self.right(),
            bottom: self.bottom(),
        }
    }
}

pub struct Gfx {
    pub factory: ID2D1Factory,
    pub target: Option<ID2D1RenderTarget>,
    hwnd_target: Option<ID2D1HwndRenderTarget>,
    brushes: HashMap<u32, ID2D1SolidColorBrush>,
    stroke_round_join: Option<ID2D1StrokeStyle>,
    stroke_miter_join: Option<ID2D1StrokeStyle>,
    icons: HashMap<&'static str, ID2D1Bitmap>,
    wic: Option<IWICImagingFactory>,
}

fn color(c: Rgba) -> D2D1_COLOR_F {
    D2D1_COLOR_F {
        r: c.0 as f32 / 255.0,
        g: c.1 as f32 / 255.0,
        b: c.2 as f32 / 255.0,
        a: c.3 as f32 / 255.0,
    }
}

fn key(c: Rgba) -> u32 {
    ((c.0 as u32) << 24) | ((c.1 as u32) << 16) | ((c.2 as u32) << 8) | c.3 as u32
}

fn target_props(dpi: f32) -> D2D1_RENDER_TARGET_PROPERTIES {
    D2D1_RENDER_TARGET_PROPERTIES {
        r#type: D2D1_RENDER_TARGET_TYPE_DEFAULT,
        pixelFormat: D2D1_PIXEL_FORMAT {
            format: DXGI_FORMAT_B8G8R8A8_UNORM,
            alphaMode: D2D1_ALPHA_MODE_IGNORE,
        },
        dpiX: dpi,
        dpiY: dpi,
        usage: D2D1_RENDER_TARGET_USAGE_NONE,
        minLevel: D2D1_FEATURE_LEVEL_DEFAULT,
    }
}

impl Gfx {
    pub fn new() -> Result<Self> {
        let factory: ID2D1Factory =
            unsafe { D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, None)? };
        Ok(Self {
            factory,
            target: None,
            hwnd_target: None,
            brushes: HashMap::new(),
            stroke_round_join: None,
            stroke_miter_join: None,
            icons: HashMap::new(),
            wic: None,
        })
    }

    pub fn create_hwnd_target(
        &mut self,
        hwnd: HWND,
        dpi: f32,
        width: u32,
        height: u32,
    ) -> Result<()> {
        self.reset();
        let props = target_props(dpi);
        let hwnd_props = D2D1_HWND_RENDER_TARGET_PROPERTIES {
            hwnd,
            pixelSize: D2D_SIZE_U { width, height },
            presentOptions: D2D1_PRESENT_OPTIONS_NONE,
        };
        let hwnd_target = unsafe { self.factory.CreateHwndRenderTarget(&props, &hwnd_props)? };
        let target: ID2D1RenderTarget = hwnd_target.cast()?;
        Self::configure(&target)?;
        self.target = Some(target);
        self.hwnd_target = Some(hwnd_target);
        Ok(())
    }

    fn configure(target: &ID2D1RenderTarget) -> Result<()> {
        unsafe {
            target.SetAntialiasMode(D2D1_ANTIALIAS_MODE_PER_PRIMITIVE);
            target.SetTextAntialiasMode(D2D1_TEXT_ANTIALIAS_MODE_CLEARTYPE);
        }
        Ok(())
    }

    pub fn reset(&mut self) {
        self.brushes.clear();
        self.icons.clear();
        self.target = None;
        self.hwnd_target = None;
    }

    pub fn begin(&self) {
        if let Some(t) = &self.target {
            unsafe { t.BeginDraw() };
        }
    }

    /// 返回 false 表示本次绘制失败或目标需要重建。
    pub fn end(&mut self) -> bool {
        let Some(t) = &self.target else { return false };
        if let Err(e) = unsafe { t.EndDraw(None, None) } {
            if e.code() == D2DERR_RECREATE_TARGET {
                self.reset();
            }
            return false;
        }
        true
    }

    fn stroke_style(&mut self) -> Result<ID2D1StrokeStyle> {
        if let Some(s) = &self.stroke_round_join {
            return Ok(s.clone());
        }
        let props = D2D1_STROKE_STYLE_PROPERTIES {
            startCap: D2D1_CAP_STYLE_FLAT,
            endCap: D2D1_CAP_STYLE_FLAT,
            dashCap: D2D1_CAP_STYLE_FLAT,
            lineJoin: D2D1_LINE_JOIN_ROUND,
            miterLimit: 10.0,
            dashStyle: D2D1_DASH_STYLE_SOLID,
            dashOffset: 0.0,
        };
        let s = unsafe { self.factory.CreateStrokeStyle(&props, None)? };
        self.stroke_round_join = Some(s.clone());
        Ok(s)
    }

    fn miter_style(&mut self) -> Result<ID2D1StrokeStyle> {
        if let Some(s) = &self.stroke_miter_join {
            return Ok(s.clone());
        }
        let props = D2D1_STROKE_STYLE_PROPERTIES {
            startCap: D2D1_CAP_STYLE_FLAT,
            endCap: D2D1_CAP_STYLE_FLAT,
            dashCap: D2D1_CAP_STYLE_FLAT,
            lineJoin: D2D1_LINE_JOIN_MITER,
            miterLimit: 10.0,
            dashStyle: D2D1_DASH_STYLE_SOLID,
            dashOffset: 0.0,
        };
        let s = unsafe { self.factory.CreateStrokeStyle(&props, None)? };
        self.stroke_miter_join = Some(s.clone());
        Ok(s)
    }

    fn wic_factory(&mut self) -> Result<IWICImagingFactory> {
        if let Some(f) = &self.wic {
            return Ok(f.clone());
        }
        let f: IWICImagingFactory =
            unsafe { CoCreateInstance(&CLSID_WICImagingFactory, None, CLSCTX_INPROC_SERVER)? };
        self.wic = Some(f.clone());
        Ok(f)
    }

    fn load_icon_bytes(&mut self, bytes: &[u8]) -> Result<ID2D1Bitmap> {
        let factory = self.wic_factory()?;
        let stream = unsafe { factory.CreateStream()? };
        unsafe { stream.InitializeFromMemory(bytes)? };
        let decoder = unsafe {
            factory.CreateDecoderFromStream(
                &stream,
                std::ptr::null(),
                WICDecodeMetadataCacheOnLoad,
            )?
        };
        let count = unsafe { decoder.GetFrameCount()? };
        let mut best = None;
        let mut best_area = 0u32;
        for i in 0..count {
            let frame = unsafe { decoder.GetFrame(i)? };
            let mut w = 0u32;
            let mut h = 0u32;
            unsafe { frame.GetSize(&mut w, &mut h)? };
            if w * h > best_area {
                best_area = w * h;
                best = Some(frame);
            }
        }
        let frame = best.ok_or_else(|| {
            windows::core::Error::from(windows::core::HRESULT(0x8000_4005u32 as i32))
        })?;
        let converter = unsafe { factory.CreateFormatConverter()? };
        unsafe {
            converter.Initialize(
                &frame,
                &GUID_WICPixelFormat32bppPBGRA,
                WICBitmapDitherTypeNone,
                None,
                0.0,
                WICBitmapPaletteTypeCustom,
            )?;
        }
        let target = self.target.as_ref().ok_or_else(|| {
            windows::core::Error::from(windows::core::HRESULT(0x8000_4005u32 as i32))
        })?;
        unsafe { target.CreateBitmapFromWicBitmap(&converter, None) }
    }

    /// 用内存中的 ico/png 数据解码绘制；同一目标内按 key 缓存。
    pub fn draw_logo(&mut self, r: Rect) {
        self.draw_icon_bytes("logo", LOGO_ICO, r);
    }

    pub fn draw_icon_bytes(&mut self, key: &'static str, bytes: &[u8], r: Rect) {
        if !self.icons.contains_key(key) {
            match self.load_icon_bytes(bytes) {
                Ok(bitmap) => {
                    self.icons.insert(key, bitmap);
                }
                Err(_) => return,
            }
        }
        let bitmap = self.icons.get(key).unwrap().clone();
        if let Some(t) = &self.target {
            unsafe {
                t.DrawBitmap(
                    &bitmap,
                    Some(&r.to_d2d()),
                    1.0,
                    D2D1_BITMAP_INTERPOLATION_MODE_LINEAR,
                    None,
                );
            }
        }
    }

    pub fn solid_brush(&mut self, c: Rgba) -> Result<ID2D1SolidColorBrush> {
        let k = key(c);
        if let Some(b) = self.brushes.get(&k) {
            return Ok(b.clone());
        }
        let target = self.target.as_ref().unwrap();
        let b = unsafe { target.CreateSolidColorBrush(&color(c), None)? };
        self.brushes.insert(k, b.clone());
        Ok(b)
    }

    pub fn fill_rect(&mut self, r: Rect, c: Rgba) {
        let b = match self.solid_brush(c) {
            Ok(b) => b,
            Err(_) => return,
        };
        if let Some(t) = &self.target {
            unsafe { t.FillRectangle(&r.to_d2d(), &b) };
        }
    }

    pub fn fill_round(&mut self, r: Rect, radius: f32, c: Rgba) {
        let b = match self.solid_brush(c) {
            Ok(b) => b,
            Err(_) => return,
        };
        let rr = D2D1_ROUNDED_RECT {
            rect: r.to_d2d(),
            radiusX: radius,
            radiusY: radius,
        };
        if let Some(t) = &self.target {
            unsafe { t.FillRoundedRectangle(&rr, &b) };
        }
    }

    pub fn stroke_round(&mut self, r: Rect, radius: f32, c: Rgba, width: f32) {
        self.stroke_round_impl(r, radius, c, width, false);
    }

    /// QSS 边框按 CSS 盒模型画在控件内侧；D2D 描边默认居中，需内缩半个笔宽。
    pub fn stroke_round_inside(&mut self, r: Rect, radius: f32, c: Rgba, width: f32) {
        self.stroke_round_impl(r, radius, c, width, true);
    }

    fn stroke_round_impl(&mut self, r: Rect, radius: f32, c: Rgba, width: f32, inside: bool) {
        let b = match self.solid_brush(c) {
            Ok(b) => b,
            Err(_) => return,
        };
        let rr_rect = if inside {
            let inset = width / 2.0;
            Rect::new(
                r.x + inset,
                r.y + inset,
                (r.w - width).max(0.0),
                (r.h - width).max(0.0),
            )
        } else {
            r
        };
        let rr = D2D1_ROUNDED_RECT {
            rect: rr_rect.to_d2d(),
            radiusX: radius,
            radiusY: radius,
        };
        if let Some(t) = &self.target {
            unsafe { t.DrawRoundedRectangle(&rr, &b, width, None) };
        }
    }

    fn open_sink(&self) -> Option<(ID2D1PathGeometry, ID2D1GeometrySink, ID2D1SimplifiedGeometrySink)> {
        let geometry: ID2D1PathGeometry = unsafe { self.factory.CreatePathGeometry() }.ok()?;
        let sink: ID2D1GeometrySink = unsafe { geometry.Open() }.ok()?;
        let base: ID2D1SimplifiedGeometrySink = sink.cast().ok()?;
        Some((geometry, sink, base))
    }

    /// 底边重点色：两段 1/4 圆弧 + 底边直线，45° 分色，对应 Qt QSS 底边随圆角上翘。
    /// QSS 边框在控件内侧，路径整体内缩半个笔宽。
    pub fn bottom_edge(&mut self, r: Rect, radius: f32, c: Rgba, width: f32) {
        let b = match self.solid_brush(c) {
            Ok(b) => b,
            Err(_) => return,
        };
        let inset = width / 2.0;
        let r = Rect::new(
            r.x + inset,
            r.y + inset,
            (r.w - width).max(0.0),
            (r.h - width).max(0.0),
        );
        let Some((geometry, sink, base)) = self.open_sink() else {
            return;
        };
        // QSS 的 border-bottom 从圆角的 45° 分色点开始，不是水平切点；
        // 从切点起画会让灰线沿整段圆角爬上左右两边。
        let k = radius * std::f32::consts::FRAC_1_SQRT_2;
        unsafe {
            base.BeginFigure(
                Vector2 {
                    X: r.x + radius - k,
                    Y: r.bottom() - radius + k,
                },
                D2D1_FIGURE_BEGIN_FILLED,
            );
            sink.AddArc(&D2D1_ARC_SEGMENT {
                point: Vector2 {
                    X: r.x + radius,
                    Y: r.bottom(),
                },
                size: D2D_SIZE_F {
                    width: radius,
                    height: radius,
                },
                rotationAngle: 0.0,
                sweepDirection: D2D1_SWEEP_DIRECTION_COUNTER_CLOCKWISE,
                arcSize: D2D1_ARC_SIZE_SMALL,
            });
            sink.AddLine(Vector2 {
                X: r.right() - radius,
                Y: r.bottom(),
            });
            sink.AddArc(&D2D1_ARC_SEGMENT {
                point: Vector2 {
                    X: r.right() - radius + k,
                    Y: r.bottom() - radius + k,
                },
                size: D2D_SIZE_F {
                    width: radius,
                    height: radius,
                },
                rotationAngle: 0.0,
                sweepDirection: D2D1_SWEEP_DIRECTION_COUNTER_CLOCKWISE,
                arcSize: D2D1_ARC_SIZE_SMALL,
            });
            base.EndFigure(D2D1_FIGURE_END_OPEN);
            let _ = base.Close();
            if let Some(t) = &self.target {
                t.DrawGeometry(&geometry, &b, width, None);
            }
        }
    }

    /// 焦点带：底部 10px 圆角胶囊，裁掉顶部 8px，只留 2px 可见带。
    pub fn band(&mut self, r: Rect, radius: f32, band_h: f32, cut: f32, c: Rgba) {
        let b = match self.solid_brush(c) {
            Ok(b) => b,
            Err(_) => return,
        };
        let clip = D2D_RECT_F {
            left: r.x,
            top: r.bottom() - band_h + cut,
            right: r.right(),
            bottom: r.bottom(),
        };
        let rr = D2D1_ROUNDED_RECT {
            rect: D2D_RECT_F {
                left: r.x,
                top: r.bottom() - band_h,
                right: r.right(),
                bottom: r.bottom(),
            },
            radiusX: radius,
            radiusY: radius,
        };
        if let Some(t) = &self.target {
            unsafe {
                let _ = t.PushAxisAlignedClip(&clip, D2D1_ANTIALIAS_MODE_PER_PRIMITIVE);
                t.FillRoundedRectangle(&rr, &b);
                t.PopAxisAlignedClip();
            }
        }
    }

    pub fn pill(&mut self, r: Rect, c: Rgba) {
        let radius = (r.w.min(r.h) / 2.0).max(0.0);
        self.fill_round(r, radius, c);
    }

    fn stroke_polyline(&mut self, pts: &[(f32, f32)], c: Rgba, width: f32, miter: bool) {
        if pts.len() < 2 {
            return;
        }
        let b = match self.solid_brush(c) {
            Ok(b) => b,
            Err(_) => return,
        };
        let style = if miter {
            self.miter_style().ok()
        } else {
            self.stroke_style().ok()
        };
        let Some((geometry, _sink, base)) = self.open_sink() else {
            return;
        };
        unsafe {
            base.BeginFigure(
                Vector2 {
                    X: pts[0].0,
                    Y: pts[0].1,
                },
                D2D1_FIGURE_BEGIN_FILLED,
            );
            let rest: Vec<Vector2> = pts[1..]
                .iter()
                .map(|(x, y)| Vector2 { X: *x, Y: *y })
                .collect();
            base.AddLines(&rest);
            base.EndFigure(D2D1_FIGURE_END_OPEN);
            let _ = base.Close();
            if let Some(t) = &self.target {
                t.DrawGeometry(&geometry, &b, width, style.as_ref());
            }
        }
    }

    pub fn check_mark(&mut self, r: Rect, c: Rgba) {
        // 与 Qt 原版 CheckBox 的勾选指示器一致：20px 盒内的归一化坐标
        let s = r.w;
        self.stroke_polyline(
            &[
                (r.x + s * 0.228, r.y + s * 0.497),
                (r.x + s * 0.390, r.y + s * 0.651),
                (r.x + s * 0.776, r.y + s * 0.303),
            ],
            c,
            1.0,
            true,
        );
    }

    pub fn line(&mut self, x1: f32, y1: f32, x2: f32, y2: f32, c: Rgba, width: f32) {
        self.stroke_polyline(&[(x1, y1), (x2, y2)], c, width, false);
    }

    pub fn polyline(&mut self, pts: &[(f32, f32)], c: Rgba, width: f32) {
        self.stroke_polyline(pts, c, width, false);
    }

    pub fn push_clip(&mut self, r: Rect) {
        if let Some(t) = &self.target {
            unsafe {
                let _ = t.PushAxisAlignedClip(&r.to_d2d(), D2D1_ANTIALIAS_MODE_PER_PRIMITIVE);
            }
        }
    }

    pub fn pop_clip(&mut self) {
        if let Some(t) = &self.target {
            unsafe { t.PopAxisAlignedClip() };
        }
    }
}
