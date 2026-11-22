"""色彩分布分析图表控件

四个纯绘制控件：色轮密度图、色相峰列表、分区调色条、主色卡条。
控件只负责渲染，所有成品文案由对话框翻译后经视图模型注入，控件内不调 tr；
颜色统一取自 utils.theme_colors，随主题自适应，不硬编码。
"""

from __future__ import annotations

import math
from typing import ClassVar

import numpy as np
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from core.color_distribution import WHEEL_CHROMA_BINS, WHEEL_CHROMA_MAX, WHEEL_HUE_BINS
from utils.theme_colors import get_histogram_grid_color, get_tone_chart_text_color


def _hsb_qcolor(hue: float, s: float, v: float) -> QColor:
    """HSB 色相角（度）+ 饱和度/明度构造 QColor，与主项目色环一致"""
    return QColor.fromHsvF((hue % 360.0) / 360.0, max(0.0, min(1.0, s)),
                           max(0.0, min(1.0, v)))


def _gray_qcolor(v: float) -> QColor:
    """中性灰 QColor（明度 0~1）"""
    return QColor.fromHsvF(0.0, 0.0, max(0.0, min(1.0, v)))


class _ChartBase(QWidget):
    """图表控件基类：主题色取自 theme_colors，随主题重绘"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(220, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._data = None

    def update_theme(self) -> None:
        """主题变化时重绘（绘制时读取实时主题色）"""
        self.update()

    @staticmethod
    def _text_color() -> QColor:
        return get_tone_chart_text_color()

    @staticmethod
    def _grid_color() -> QColor:
        return get_histogram_grid_color()


class HueWheelWidget(_ChartBase):
    """色轮密度图：方位与主项目 HSB 色环一致（0°红在上，顺时针）

    角度 = HSB 色相，半径 = OKLCH chroma，透明度 = 像素量（对数归一）。
    四方位色名标注由对话框翻译后注入。
    """

    # 自绘边距：色轮到控件边缘的最小距离。
    # 约束：_MARGIN >= _LABEL_GAP + _LABEL_H，否则上下方位标注会画出控件边界。
    _MARGIN = 26
    _LABEL_GAP = 18
    _LABEL_W, _LABEL_H = 160, 20

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(260, 190)
        self._axis_labels: list[str] = []

    def update_data(self, wheel_hist: np.ndarray, axis_labels: list[str]) -> None:
        """设置色轮直方图与四方位标注（0°/90°/180°/270°）"""
        self._data = wheel_hist
        self._axis_labels = axis_labels
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        size = min(self.width(), self.height()) - 2 * self._MARGIN
        if size <= 0:
            return
        radius = size / 2.0
        center = QPointF(self.width() / 2.0, self.height() / 2.0)

        if self._data is not None:
            self._paint_density(painter, center, radius)
        self._paint_grid(painter, center, radius)

    @staticmethod
    def _qt_angle(hue: float) -> float:
        """HSB 色相角 → Qt 弧度角（0°红在正上方，顺时针增大）"""
        return 90.0 - hue

    def _paint_density(self, painter: QPainter, center: QPointF, radius: float) -> None:
        hist = self._data
        max_count = float(hist.max())
        if max_count <= 0:
            return
        log_max = math.log1p(max_count)
        span = 360.0 / WHEEL_HUE_BINS
        painter.setPen(Qt.PenStyle.NoPen)

        for i in range(WHEEL_HUE_BINS):
            hue = (i + 0.5) * span
            for j in range(WHEEL_CHROMA_BINS):
                count = hist[i, j]
                if count <= 0:
                    continue
                alpha = int(30 + 225 * math.log1p(count) / log_max)
                sat = (j + 0.5) / WHEEL_CHROMA_BINS
                color = _hsb_qcolor(hue, 0.15 + 0.85 * sat, 0.95)
                color.setAlpha(alpha)

                r0 = radius * j / WHEEL_CHROMA_BINS
                r1 = radius * (j + 1) / WHEEL_CHROMA_BINS
                a0 = self._qt_angle(i * span)

                outer = QRectF(center.x() - r1, center.y() - r1, 2 * r1, 2 * r1)
                path = QPainterPath()
                path.arcMoveTo(outer, a0)
                path.arcTo(outer, a0, -span)
                if r0 > 0:
                    inner = QRectF(center.x() - r0, center.y() - r0, 2 * r0, 2 * r0)
                    path.arcTo(inner, a0 - span, span)
                else:
                    path.lineTo(center)
                path.closeSubpath()
                painter.fillPath(path, color)

    def _paint_grid(self, painter: QPainter, center: QPointF, radius: float) -> None:
        painter.setPen(QPen(self._grid_color(), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # chroma 刻度环与外圈
        for c in (0.1, 0.2, 0.3):
            r = radius * c / WHEEL_CHROMA_MAX
            painter.drawEllipse(center, r, r)
        painter.drawEllipse(center, radius, radius)

        # 色相辐条（每 30°，与 12 色名分段一致）
        for deg in range(0, 360, 30):
            qt = math.radians(self._qt_angle(deg))
            painter.drawLine(
                center,
                QPointF(center.x() + radius * math.cos(qt),
                        center.y() - radius * math.sin(qt)),
            )

        # 主方位标注（0°/90°/180°/270°，色名文案由对话框注入）。
        # 按方位锚定对齐：文字自色轮半径外向远离方向延伸（间距与矩形尺寸
        # 见类常量 _LABEL_*，配合 _MARGIN 边距），保证文字落在半径外且不出控件。
        if not self._axis_labels:
            return
        painter.setPen(QPen(self._text_color()))
        font = QFont()
        font.setPointSize(8)
        painter.setFont(font)
        label_gap = self._LABEL_GAP
        label_w, label_h = self._LABEL_W, self._LABEL_H
        for label, deg in zip(self._axis_labels, (0, 90, 180, 270)):
            qt = math.radians(self._qt_angle(deg))
            x = center.x() + (radius + label_gap) * math.cos(qt)
            y = center.y() - (radius + label_gap) * math.sin(qt)
            if deg == 0:
                rect = QRectF(x - label_w / 2, y, label_w, label_h)
                align = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
            elif deg == 90:
                rect = QRectF(x, y - label_h / 2, label_w, label_h)
                align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            elif deg == 180:
                rect = QRectF(x - label_w / 2, y - label_h, label_w, label_h)
                align = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom
            else:
                rect = QRectF(x - label_w, y - label_h / 2, label_w, label_h)
                align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            painter.drawText(rect, align, f"{label} {deg}°")


class HuePeaksWidget(_ChartBase):
    """色相峰列表：每峰标题行 + 峰内 12 段构成条目（列表式，条目不截断）

    视图模型（对话框注入，文案已翻译）：
        {'peaks': [{'title_text', 'show_swatch', 'swatch_rgb',
                    'items': [{'rgb', 'text'}]}, ...],
         'empty_text': str}
    show_swatch 仅在峰内只有一个有效构成项时为 True，swatch_rgb 取该
    构成项的真实代表色；多构成峰不显示单色块，标题不借用子项名称。
    items.rgb 为条目真实代表色（与文字里的感知色名同源）。
    """

    _HEAD_H = 21      # 峰标题行高
    _ROW_H = 17       # 构成条目行高
    _GAP = 6          # 峰块间距
    _SWATCH_W = 24    # 条目色块宽
    _HEAD_SWATCH = 10  # 峰标题色块边长
    _TEXT_GAP = 6     # 色块与文字的间距
    _INDENT = _HEAD_SWATCH + _TEXT_GAP   # 文字缩进：让过标题色块右缘

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(200, 160)

    def update_data(self, peaks_view: dict) -> None:
        self._data = peaks_view
        self.update()

    def _content_height(self, peaks: list[dict]) -> int:
        """全部峰块的净高度（内容不足时垂直居中用）"""
        h = sum(self._HEAD_H + len(peak['items']) * self._ROW_H
                for peak in peaks)
        return h + self._GAP * (len(peaks) - 1)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if not self._data:
            return

        margin = 12
        rect = self.rect().adjusted(margin, margin, -margin, -margin)
        font = QFont()

        peaks = self._data['peaks']
        if not peaks:
            painter.setPen(QPen(self._text_color()))
            font.setPointSize(9)
            painter.setFont(font)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter,
                             self._data['empty_text'])
            return

        y = rect.top()
        content_h = self._content_height(peaks)
        if content_h < rect.height():
            y += (rect.height() - content_h) // 2
        # 空间不足时整块跳过（标题与条目成对绘制，避免标题画到控件外）
        for peak in peaks:
            if y + self._HEAD_H > rect.bottom():
                break
            self._paint_peak_header(painter, font, rect, peak, y)
            y += self._HEAD_H
            for item in peak['items']:
                if y + self._ROW_H > rect.bottom():
                    break
                self._paint_peak_item(painter, font, rect, item, y)
                y += self._ROW_H
            y += self._GAP

    def _paint_peak_header(self, painter: QPainter, font: QFont,
                           rect: QRect, peak: dict, y: int) -> None:
        """峰标题行：单一构成时绘制该构成项纯色块 + 标题（次峰并入标题）"""
        if peak['show_swatch']:
            swatch_y = y + (self._HEAD_H - self._HEAD_SWATCH) // 2
            painter.setPen(QPen(self._grid_color(), 1))
            painter.setBrush(QBrush(QColor.fromRgb(*peak['swatch_rgb'])))
            painter.drawRect(QRect(rect.left(), swatch_y,
                                   self._HEAD_SWATCH, self._HEAD_SWATCH))
        painter.setPen(QPen(self._text_color()))
        font.setPointSize(9)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(
            QRect(rect.left() + self._INDENT, y,
                  rect.width() - self._INDENT, self._HEAD_H),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            peak['title_text'])

    def _paint_peak_item(self, painter: QPainter, font: QFont,
                         rect: QRect, item: dict, y: int) -> None:
        """构成条目行：真实代表色纯色块 + 色名/角度区间/占比"""
        bar = QRect(rect.left() + self._INDENT, y + 3,
                    self._SWATCH_W, self._ROW_H - 6)
        painter.setPen(QPen(self._grid_color(), 1))
        painter.setBrush(QBrush(QColor.fromRgb(*item['rgb'])))
        painter.drawRect(bar)
        painter.setPen(QPen(self._text_color()))
        font.setPointSize(9)
        font.setBold(False)
        painter.setFont(font)
        painter.drawText(
            QRect(bar.right() + self._TEXT_GAP, y,
                  rect.right() - bar.right() - self._TEXT_GAP, self._ROW_H),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            item['text'])


class ZoneToningBarWidget(_ChartBase):
    """分区调色条：分区色块 + 块下两行客观数据

    视图模型（对话框注入，文案已翻译）：
        [{'key','share_label','share_value','visible_label','visible_value',
          'is_empty','status_text',
          'composition':[{'weight_pct','rgb',
                          'line1'（色相区间）,'line2'（占比）,
                          'start_text'（起始角，单行放不下完整区间时用）}]}, ...]
    第一行为分区名与分区占全图硬占比，第二行为可见彩与区内可见彩面积；
    两行各自决定显示数值还是空值词条，不受块是否空心影响。
    条目色块直出段真实代表色 rgb（与感知色名同源），不再按色相区间渐变。
    段内只画区间与占比这两个可测量量，不承载感知名：段代表色是合成平均色，
    且段身份来自 30° 技术分箱，与分区级单一主导色的命名不是同一粒度。
    """

    _ZONE_V: ClassVar[dict[str, float]] = {'dark': 0.45, 'mid': 0.68, 'bright': 0.9}
    _TEXT_INSET: ClassVar[int] = 2    # 段内文字左右内缩（像素），太贴边影响可读
    _ANNOTATION_H: ClassVar[int] = 36        # 块下两行标注区总高
    _ANNOTATION_LINE_H: ClassVar[int] = 18   # 单行标注行高
    _ANNOTATION_GAP_X: ClassVar[int] = 2     # 标注区左右留白，相邻文本区间隔 4px

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(220, 145)

    def update_data(self, zones_view: list[dict]) -> None:
        self._data = zones_view
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if not self._data:
            return

        zones = self._data
        margin = 16
        chart_rect = self.rect().adjusted(margin, margin, -margin, -margin)
        spacing = chart_rect.width() / len(zones)
        block_w = spacing * 0.86
        block_h = chart_rect.height() - self._ANNOTATION_H
        text_w = int(spacing - 2 * self._ANNOTATION_GAP_X)

        font = QFont()
        for i, zone in enumerate(zones):
            x = chart_rect.left() + i * spacing + (spacing - block_w) / 2
            block_rect = QRect(int(x), chart_rect.top(), int(block_w), block_h)
            self._paint_zone_block(painter, font, block_rect, zone)
            text_x = int(chart_rect.left() + i * spacing + self._ANNOTATION_GAP_X)
            self._paint_annotations(painter, font, block_rect, zone, text_x, text_w)

    def _paint_annotations(self, painter: QPainter, font: QFont, block_rect: QRect,
                           zone: dict, text_x: int, text_w: int) -> None:
        """色块下两行标注：分区名+硬占比、可见彩+可见彩面积

        段内标注会把字号与粗细改成 9pt（单行加粗、两行第二行常规），
        这里必须重新设为 8pt 常规再写标注；标注可越过色块在格间距内居中，
        数值永不省略。

        Args:
            painter: 当前绘制器
            font: 复用字体对象，本方法会改写为标注样式
            block_rect: 对应色块矩形（标注自其下沿起）
            zone: 分区视图模型（读两对标签与数值）
            text_x: 标注文本区左边界
            text_w: 标注文本区宽度（像素）
        """
        font.setPointSize(8)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QPen(self._text_color()))
        metrics = QFontMetrics(font)
        lines = ((zone['share_label'], zone['share_value']),
                 (zone['visible_label'], zone['visible_value']))
        for line, (label, value) in enumerate(lines):
            text = self._fit_label_value(label, value, text_w, metrics)
            rect = QRect(text_x,
                         block_rect.bottom() + 1 + line * self._ANNOTATION_LINE_H,
                         text_w, self._ANNOTATION_LINE_H)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_zone_block(self, painter: QPainter, font: QFont,
                          block_rect: QRect, zone: dict) -> None:
        """单个分区色块：按色名构成占比纵向分段，无构成时显示分区状态"""
        comp = zone['composition']
        key = zone['key']
        painter.setPen(QPen(self._grid_color(), 1))

        if not comp:
            status = zone['status_text']
            if zone['is_empty']:
                # 无像素：空心块，与有内容的中性灰块区分开
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(block_rect, 6, 6)
                painter.setPen(QPen(self._text_color()))
                font.setPointSize(9)
                font.setBold(True)
                painter.setFont(font)
                painter.drawText(block_rect, Qt.AlignmentFlag.AlignCenter, status)
                return
            color = _gray_qcolor(self._ZONE_V[key])
            painter.setBrush(color)
            painter.drawRoundedRect(block_rect, 6, 6)
            self._draw_segment_text(painter, font, block_rect, color, status, '')
            return

        total_pct = sum(c['weight_pct'] for c in comp)
        heights = self._segment_heights(comp, total_pct, block_rect.height())
        y = block_rect.top()
        for idx, (item, seg_h) in enumerate(zip(comp, heights)):
            if idx == len(comp) - 1:
                seg_h = block_rect.bottom() - y + 1
            seg_rect = QRect(block_rect.left(), int(y), block_rect.width(), int(seg_h))
            color = QColor.fromRgb(*item['rgb'])
            painter.setBrush(color)
            painter.drawRect(seg_rect)
            self._draw_segment_text(painter, font, seg_rect, color,
                                    item['line1'], item['line2'], item['start_text'])
            y += seg_h

    @staticmethod
    def _segment_heights(comp: list[dict], total_pct: float, block_h: int) -> list[int]:
        """比例分配段高，小段保底 22px 保证占比小的颜色可见、文字可读"""
        heights = [block_h * c['weight_pct'] / total_pct for c in comp]
        min_h = min(22.0, block_h / max(1, len(comp)))
        small = [i for i, x in enumerate(heights) if x < min_h]
        big = [i for i in range(len(heights)) if i not in small]
        if small and big:
            remaining = block_h - min_h * len(small)
            big_total = sum(heights[i] for i in big)
            for i in big:
                heights[i] = remaining * heights[i] / big_total
            for i in small:
                heights[i] = min_h
        return [round(x) for x in heights]

    def _draw_segment_text(self, painter: QPainter, font: QFont, rect: QRect,
                           bg_color: QColor, line1: str, line2: str,
                           start_text: str = '') -> None:
        """段内两行标注；段高不足 36px 时合并单行，单行仍超宽则逐级降级"""
        if rect.height() < 16:
            return
        # 按背景明度选黑/白，保证可读（对比逻辑非主题色）
        text_color = QColor(255, 255, 255) if bg_color.lightness() < 128 else QColor(0, 0, 0)
        painter.setPen(QPen(text_color))
        font.setPointSize(9)
        font.setBold(True)
        painter.setFont(font)
        inset = self._TEXT_INSET
        if line2 and rect.height() >= 36:
            half = rect.height() // 2
            painter.drawText(rect.adjusted(inset, 0, -inset, -half),
                             Qt.AlignmentFlag.AlignCenter, line1)
            font.setBold(False)
            painter.setFont(font)
            painter.drawText(rect.adjusted(inset, half, -inset, 0),
                             Qt.AlignmentFlag.AlignCenter, line2)
        else:
            text_rect = rect.adjusted(inset, 0, -inset, 0)
            text = f'{line1} {line2}'.strip()
            if line2:
                text = self._fit_text(font, text_rect.width(), text,
                                      f'{start_text} {line2}'.strip(), line2)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.setPen(QPen(self._grid_color(), 1))

    @staticmethod
    def _fit_text(font: QFont, available: int, *candidates: str) -> str:
        """取第一个绘制宽度不超过 available 的候选文案

        候选由长到短排列，最后一个无条件返回：它是最短表述，再窄也只剩它。

        Args:
            font: 绘制字体（调用方已设好字号与粗细）
            available: 可绘制宽度（像素）
            candidates: 候选文案，由长到短排列
        """
        metrics = QFontMetrics(font)
        for text in candidates[:-1]:
            if metrics.horizontalAdvance(text) <= available:
                return text
        return candidates[-1]

    @staticmethod
    def _fit_label_value(label: str, value: str, width: int,
                         metrics: QFontMetrics) -> str:
        """拼一行「标签 数值」，整行超宽时只省略标签前缀

        数值承载规模信息，不得省略；宽度连数值都放不下时退化为只画数值。

        Args:
            label: 已翻译的标签前缀
            value: 已格式化的数值文本（含百分号或空值词条）
            width: 文本区宽度（像素）
            metrics: 绘制字体的度量

        Returns:
            str: 可直接绘制的一行文本
        """
        text = f'{label} {value}'
        if metrics.horizontalAdvance(text) <= width:
            return text
        available = max(0, width - metrics.horizontalAdvance(f' {value}'))
        if available == 0:
            return value
        elided = metrics.elidedText(label, Qt.TextElideMode.ElideRight, available)
        return f'{elided} {value}'


class DominantColorsBarWidget(_ChartBase):
    """主色卡色条（含色相角与感知色名标注）

    视图模型（对话框注入）：
    [{'rgb':(r,g,b),'pct','display_name','hue_text','index_label'}, ...]
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(220, 145)

    def update_data(self, palette_view: list[dict]) -> None:
        self._data = palette_view
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if not self._data:
            return

        margin_l = 44
        chart_rect = self.rect().adjusted(margin_l, 12, -12, -12)
        bar_height = chart_rect.height() / len(self._data)
        max_pct = max(item['pct'] for item in self._data)

        font = QFont()
        for i, item in enumerate(self._data):
            r, g, b = item['rgb']
            bar_width = (item['pct'] / max_pct) * chart_rect.width() * 0.62 if max_pct > 0 else 0

            bar_rect = QRect(
                chart_rect.left(),
                int(chart_rect.top() + i * bar_height + 4),
                int(bar_width),
                int(bar_height - 8)
            )
            painter.fillRect(bar_rect, QColor(r, g, b))
            painter.setPen(QPen(self._grid_color()))
            painter.drawRect(bar_rect)

            painter.setPen(QPen(self._text_color()))
            font.setPointSize(9)
            painter.setFont(font)
            painter.drawText(
                QRect(chart_rect.left() - 40, int(chart_rect.top() + i * bar_height),
                      36, int(bar_height)),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                item['index_label']
            )
            painter.drawText(
                QRect(int(bar_rect.right() + 6), bar_rect.top(),
                      chart_rect.right() - bar_rect.right() - 6, bar_rect.height()),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                f"{item['display_name']}  {item['pct']:.1f}%  {item['hue_text']}"
            )
