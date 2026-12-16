//! 四页布局：坐标为 1.5x 缩放 Qt 原版真实窗口的实测值。
//! 150% DPI 下的字体度量与实测值存在 4-10px 差异，页面对齐以真实窗口测量值为准。

use crate::ui::d2d::Rect;
use crate::ui::text::Align;
use crate::ui::widgets::{Id, Page, Painter, CONTENT_X, CONTENT_Y};

fn r(x: f32, y: f32, w: f32, h: f32) -> Rect {
    Rect::new(CONTENT_X + x, CONTENT_Y + y, w, h)
}

fn tx(x: f32) -> f32 {
    CONTENT_X + x
}

fn ty(y: f32) -> f32 {
    CONTENT_Y + y
}

pub fn draw(p: &mut Painter) {
    match p.snap.page {
        Page::Welcome => welcome(p),
        Page::Path => path(p),
        Page::Progress => progress(p),
        Page::Finish => finish(p),
    }
}

fn welcome(p: &mut Painter) {
    let pal = p.pal;
    // 原版 QIcon 取 96px 帧，居中；可见图形自带透明边
    p.g.draw_logo(r(212.0, 70.0, 96.0, 96.0));
    p.text("欢迎安装 取色卡", tx(260.0), ty(184.5), 24.0, true, pal.fg, Align::Center);
    let version = format!("Color Card v{}", env!("CC_DISPLAY_VERSION"));
    p.text(&version, tx(260.0), ty(235.5), 14.0, false, pal.fg, Align::Center);
    p.text(
        "一站式配色工具和图片色彩分析工具",
        tx(260.0),
        ty(275.0),
        12.0,
        false,
        pal.sub,
        Align::Center,
    );

    p.button(Id::StartInstall, r(155.0, 317.5, 100.0, 32.0), "开始安装", true, false);
    p.button(Id::Quit, r(267.0, 317.5, 100.0, 32.0), "退出", false, false);
}

fn path(p: &mut Painter) {
    p.text("选择安装位置", tx(29.0), ty(70.5), 18.0, true, p.pal.fg, Align::Left);
    p.text_vcenter("安装路径：", tx(30.0), ty(108.0), 33.0, 12.0, false, p.pal.fg, Align::Left);
    p.field(Id::Field, r(100.0, 108.0, 298.0, 33.0));
    p.button(Id::Browse, r(410.0, 108.0, 80.0, 33.0), "浏览...", false, false);
    let space_text = p.snap.space_text.clone();
    p.text(
        &space_text,
        tx(30.0),
        ty(155.0),
        12.0,
        false,
        p.pal.sub,
        Align::Left,
    );
    p.text(
        "安装时会清空该目录中的原有文件",
        tx(30.0),
        ty(187.0),
        12.0,
        false,
        p.pal.sub,
        Align::Left,
    );
    p.check(Id::DesktopCheck, tx(30.0), ty(236.5), "创建桌面快捷方式", p.snap.checks[0]);
    p.check(Id::StartMenuCheck, tx(30.0), ty(268.5), "创建开始菜单快捷方式", p.snap.checks[1]);
    p.button(Id::Back, r(155.0, 324.0, 100.0, 32.0), "上一步", false, false);
    p.button(Id::Install, r(265.0, 324.0, 100.0, 32.0), "安装", true, false);
}

fn progress(p: &mut Painter) {
    let pal = p.pal;
    let v = p.snap.progress;
    p.text("正在安装...", tx(260.0), ty(138.0), 18.0, true, pal.fg, Align::Center);
    p.progress(r(30.0, 181.0, 460.0, 6.0), v);
    p.text(
        &format!("{}%", v as i32),
        tx(260.0),
        ty(206.5),
        14.0,
        false,
        pal.fg,
        Align::Center,
    );
    let status = p.snap.status.clone();
    if p.snap.failed {
        p.text_wrapped_center(&status, tx(260.0), ty(238.0), 460.0, 12.0, pal.fg, 18.0);
        p.button(Id::FailClose, r(210.0, 314.0, 100.0, 32.0), "关闭", true, false);
    } else {
        p.text(&status, tx(260.0), ty(245.0), 12.0, false, pal.fg, Align::Center);
    }
}

fn finish(p: &mut Painter) {
    let pal = p.pal;
    // 原版是 36pt 的 “✓” 字形（#4CAF50）；用折线复刻同一墨迹范围
    // 真实窗口墨迹框：x 243.3..275.3、y 84..118.7（逻辑像素）
    p.g.polyline(
        &[(245.5, 108.5), (252.0, 116.7), (274.0, 85.5)],
        pal.green,
        5.0,
    );
    p.text("安装完成！", tx(260.0), ty(151.0), 20.0, true, pal.fg, Align::Center);
    p.text(
        "取色卡已成功安装到您的计算机",
        tx(260.0),
        ty(197.5),
        12.0,
        false,
        pal.sub,
        Align::Center,
    );
    p.check(Id::RunCheck, tx(195.0), ty(252.5), "立即运行 取色卡", p.snap.checks[2]);
    p.button(Id::Finish, r(210.0, 314.0, 100.0, 32.0), "完成", true, false);
}
