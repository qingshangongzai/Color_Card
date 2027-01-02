//! 四页布局：坐标为 1.5x 缩放 Qt 原版真实窗口的实测值。
//! 150% DPI 下的字体度量与实测值存在 4-10px 差异，页面对齐以真实窗口测量值为准。

use crate::core::version;
use crate::ui::d2d::Rect;
use crate::ui::text::{Align, Text};
use crate::ui::widgets::{
    truncate_with_ellipsis, wrap_text, Id, Page, Painter, CONTENT_X, CONTENT_Y,
};

pub const FAILURE_MAX_LINES: usize = 7;
const FAILURE_FONT_SIZE: f32 = 12.0;
const FAILURE_LINE_HEIGHT: f32 = 18.0;
const PAGE_TEXT_MAX_WIDTH: f32 = 460.0;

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
        Page::Update => update(p),
        Page::Path => path(p),
        Page::Progress => progress(p),
        Page::Finish => finish(p),
    }
}

fn welcome(p: &mut Painter) {
    let pal = p.pal;
    // 原版 QIcon 取 96px 帧，居中；可见图形自带透明边
    p.g.draw_logo(r(212.0, 70.0, 96.0, 96.0));
    let title = if p.snap.updating {
        "欢迎使用 取色卡"
    } else {
        "欢迎安装 取色卡"
    };
    p.text(title, tx(260.0), ty(184.5), 24.0, true, pal.fg, Align::Center);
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

    let start_label = if p.snap.updating { "开始更新" } else { "开始安装" };
    p.button(Id::StartInstall, r(155.0, 317.5, 100.0, 32.0), start_label, true, false);
    p.button(Id::Quit, r(267.0, 317.5, 100.0, 32.0), "退出", false, false);
}

fn update(p: &mut Painter) {
    let pal = p.pal;
    let current = env!("CC_DISPLAY_VERSION");
    p.text("检测到已有安装", tx(29.0), ty(70.5), 18.0, true, pal.fg, Align::Left);
    p.text_vcenter("安装位置：", tx(30.0), ty(108.0), 33.0, 12.0, false, pal.fg, Align::Left);
    p.field_read_only(r(100.0, 108.0, 390.0, 33.0));
    let version_line = version_line(p.snap.installed_version.as_deref(), current);
    p.text(&version_line, tx(30.0), ty(155.0), 12.0, false, pal.sub, Align::Left);
    p.text("更新时将会：", tx(30.0), ty(186.0), 13.0, false, pal.fg, Align::Left);
    let hints = [
        "• 关闭正在运行的取色卡",
        "• 只替换取色卡自己的程序文件，该目录中的其他文件会保留",
        "• 保留已保存的配色与设置（保存在您的用户目录中）",
    ];
    for (index, hint) in hints.iter().enumerate() {
        p.text(
            hint,
            tx(30.0),
            ty(211.0 + index as f32 * 24.0),
            12.0,
            false,
            pal.fg,
            Align::Left,
        );
    }
    if let Some(notice) = version_notice(p.snap.installed_version.as_deref(), current) {
        p.text(&notice, tx(30.0), ty(286.0), 12.0, false, pal.warning, Align::Left);
    }
    p.button(Id::Back, r(155.0, 324.0, 100.0, 32.0), "上一步", false, false);
    p.button(Id::UpdateNow, r(265.0, 324.0, 100.0, 32.0), "立即更新", true, false);
}

pub fn version_line(installed: Option<&str>, current: &str) -> String {
    match installed {
        Some(old) if version::parse_version(old).is_some() => {
            format!("当前版本 v{old} → 新版本 v{current}")
        }
        Some(old) => format!("当前版本未知（{old}） → 新版本 v{current}"),
        None => format!("新版本 v{current}"),
    }
}

pub fn version_notice(installed: Option<&str>, current: &str) -> Option<String> {
    let installed = installed?;
    match version::compare_versions(installed, current) {
        Some(0) => Some(format!("当前已安装相同版本，继续更新将重新安装 v{current}")),
        Some(1) => Some(format!("当前版本高于安装包版本，继续更新将降级到 v{current}")),
        _ => None,
    }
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
    let preview = truncate_with_ellipsis(p.t, &p.snap.path_preview, 12.0, PAGE_TEXT_MAX_WIDTH);
    let preview_color = if p.snap.path_error {
        p.pal.warning
    } else {
        p.pal.fg
    };
    p.text(&preview, tx(30.0), ty(187.0), 12.0, false, preview_color, Align::Left);
    if !p.snap.path_note.is_empty() {
        let note = truncate_with_ellipsis(p.t, &p.snap.path_note, 12.0, PAGE_TEXT_MAX_WIDTH);
        p.text(&note, tx(30.0), ty(213.0), 12.0, false, p.pal.sub, Align::Left);
    }
    p.check(Id::DesktopCheck, tx(30.0), ty(248.5), "创建桌面快捷方式", p.snap.checks[0]);
    p.check(Id::StartMenuCheck, tx(30.0), ty(280.5), "创建开始菜单快捷方式", p.snap.checks[1]);
    p.button(Id::Back, r(155.0, 324.0, 100.0, 32.0), "上一步", false, false);
    p.button(Id::Install, r(265.0, 324.0, 100.0, 32.0), "安装", true, false);
}

fn progress(p: &mut Painter) {
    let pal = p.pal;
    if p.snap.failed {
        let title = if p.snap.updating { "更新失败" } else { "安装失败" };
        p.text(title, tx(260.0), ty(138.0), 18.0, true, pal.fg, Align::Center);
        let status = p.snap.status.clone();
        let lines = failure_status_lines(p.t, &status);
        let mut y = ty(188.0);
        for line in &lines {
            p.text(line, tx(260.0), y, FAILURE_FONT_SIZE, false, pal.fg, Align::Center);
            y += FAILURE_LINE_HEIGHT;
        }
        p.button(Id::FailBack, r(155.0, 314.0, 100.0, 32.0), "返回", true, false);
        p.button(Id::FailClose, r(265.0, 314.0, 100.0, 32.0), "关闭", false, false);
        return;
    }
    let v = p.snap.progress;
    let heading = if p.snap.updating { "正在更新..." } else { "正在安装..." };
    p.text(heading, tx(260.0), ty(138.0), 18.0, true, pal.fg, Align::Center);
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
    p.text(&status, tx(260.0), ty(245.0), 12.0, false, pal.fg, Align::Center);
}

pub fn failure_status_lines(t: &mut Text, status: &str) -> Vec<String> {
    let mut logical = status.lines();
    let Some(header) = logical.next() else {
        return Vec::new();
    };
    let header_lines = wrap_text(t, header, FAILURE_FONT_SIZE, PAGE_TEXT_MAX_WIDTH);
    if header_lines.len() >= FAILURE_MAX_LINES {
        let mut lines = header_lines;
        lines.truncate(FAILURE_MAX_LINES);
        return lines;
    }
    let items: Vec<&str> = logical.filter(|line| !line.trim().is_empty()).collect();
    if items.is_empty() {
        return header_lines;
    }
    let wrapped: Vec<Vec<String>> = items
        .iter()
        .map(|item| wrap_text(t, item, FAILURE_FONT_SIZE, PAGE_TEXT_MAX_WIDTH))
        .collect();
    let total_item_lines: usize = wrapped.iter().map(Vec::len).sum();
    if header_lines.len() + total_item_lines <= FAILURE_MAX_LINES {
        let mut lines = header_lines;
        for item_lines in wrapped {
            lines.extend(item_lines);
        }
        return lines;
    }
    let item_budget = FAILURE_MAX_LINES - header_lines.len() - 1;
    let mut lines = header_lines;
    let mut used = 0usize;
    let mut shown = 0usize;
    for item_lines in &wrapped {
        if used + item_lines.len() > item_budget {
            break;
        }
        lines.extend(item_lines.iter().cloned());
        used += item_lines.len();
        shown += 1;
    }
    lines.push(format!("等 {} 项", items.len() - shown));
    lines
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
    let title = if p.snap.updating { "更新完成！" } else { "安装完成！" };
    p.text(title, tx(260.0), ty(151.0), 20.0, true, pal.fg, Align::Center);
    let subtitle = if p.snap.updating {
        format!("取色卡已成功更新到 v{}", env!("CC_DISPLAY_VERSION"))
    } else {
        "取色卡已成功安装到您的计算机".to_string()
    };
    p.text(&subtitle, tx(260.0), ty(197.5), 12.0, false, pal.sub, Align::Center);
    p.check(Id::RunCheck, tx(195.0), ty(252.5), "立即运行 取色卡", p.snap.checks[2]);
    p.button(Id::Finish, r(210.0, 314.0, 100.0, 32.0), "完成", true, false);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn version_line_marks_unknown_installed_version() {
        assert_eq!(
            version_line(Some("1.2.3"), "1.3.0"),
            "当前版本 v1.2.3 → 新版本 v1.3.0"
        );
        assert_eq!(
            version_line(Some("dev"), "1.3.0"),
            "当前版本未知（dev） → 新版本 v1.3.0"
        );
        assert_eq!(version_line(None, "1.3.0"), "新版本 v1.3.0");
    }

    #[test]
    fn version_notice_only_covers_same_and_downgrade() {
        assert!(version_notice(Some("1.3.0"), "1.3.0")
            .unwrap()
            .contains("相同版本"));
        assert!(version_notice(Some("1.4.0"), "1.3.0")
            .unwrap()
            .contains("降级"));
        assert_eq!(version_notice(Some("1.2.0"), "1.3.0"), None);
        assert_eq!(version_notice(Some("dev"), "1.3.0"), None);
        assert_eq!(version_notice(None, "1.3.0"), None);
    }

    #[test]
    fn failure_status_keeps_short_text_within_limit() {
        let mut text = Text::new().unwrap();
        let status = "程序文件已恢复原状，注册表与快捷方式未改动，可重新运行安装程序重试。";
        let lines = failure_status_lines(&mut text, status);
        assert!(!lines.is_empty());
        assert!(lines.len() <= FAILURE_MAX_LINES);
        assert!(lines.join("").contains("程序文件已恢复原状"));
    }

    #[test]
    fn failure_status_truncates_long_conflict_list_with_remaining_count() {
        let mut text = Text::new().unwrap();
        let mut status = String::from("安装路径中存在与取色卡程序文件冲突的其他文件或目录，无法安装：");
        for index in 0..30 {
            status.push_str(&format!(
                "\nC:\\Program Files\\取色卡\\nested-{index:02}\\file-{index:02}.bin"
            ));
        }

        let lines = failure_status_lines(&mut text, &status);

        assert_eq!(lines.len(), FAILURE_MAX_LINES);
        let last = lines.last().unwrap();
        assert!(last.starts_with("等 ") && last.ends_with(" 项"), "{last}");
        let remaining: usize = last
            .trim_start_matches("等 ")
            .trim_end_matches(" 项")
            .parse()
            .unwrap();
        assert!(remaining > 0);
        let shown_items = lines[1..lines.len() - 1].len();
        assert_eq!(shown_items + remaining, 30);
        assert!(lines.join("").contains("无法安装"));
    }
}
