"""色彩分布分析图表控件

四个控件：色轮密度图、色相群列表、分区调色条、主色卡条。
控件只负责渲染，所有成品文案由对话框翻译后经视图模型注入，控件内不调 tr；
颜色统一取自 utils.theme_colors，随主题自适应，不硬编码。
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass
from typing import Any, ClassVar

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from core.color import rgb_to_hex
from core.color_distribution import WHEEL_CHROMA_BINS, WHEEL_CHROMA_MAX, WHEEL_HUE_BINS
from utils.theme_colors import (
    get_accent_color,
    get_histogram_grid_color,
    get_secondary_text_color,
    get_tone_chart_text_color,
)


def _hsb_qcolor(hue: float, s: float, v: float) -> QColor:
    """HSB 色相角（度）+ 饱和度/明度构造 QColor，与主项目色环一致"""
    return QColor.fromHsvF((hue % 360.0) / 360.0, max(0.0, min(1.0, s)),
                           max(0.0, min(1.0, v)))


def _gray_qcolor(v: float) -> QColor:
    """中性灰 QColor（明度 0~1）"""
    return QColor.fromHsvF(0.0, 0.0, max(0.0, min(1.0, v)))


def _hue_rgb(hue: float) -> tuple[int, int, int]:
    """主方向色相的中性标记色（方向标记，不是构成代表色）"""
    color = _hsb_qcolor(hue, 0.62, 0.9)
    return color.red(), color.green(), color.blue()


_SHARE_GRAY_LEVEL = {'other': 0.58, 'neutral': 0.36}


def _share_marker_rgb(block: dict) -> tuple[int, int, int]:
    """行首标记：群用主方向色相，其他与灰暗用与占比条一致的灰度"""
    if block.get('hue') is not None:
        return _hue_rgb(block['hue'])
    color = _gray_qcolor(_SHARE_GRAY_LEVEL[block['kind']])
    return color.red(), color.green(), color.blue()


def _style_arrow_button(button: QToolButton) -> None:
    """展开箭头按钮：透明背景、次要文字色，聚焦时显示强调色边框"""
    button.setStyleSheet(
        'QToolButton { border: none; background: transparent; '
        f'color: {get_secondary_text_color().name()}; font-size: 9pt; '
        'padding: 0; } '
        f'QToolButton:focus {{ border: 1px solid '
        f'{get_accent_color().name()}; border-radius: 3px; }}')


def _click_in_details(details: QWidget, event: QMouseEvent) -> bool:
    """点击是否落在展开详情内：详情点击不触发整行／条目折叠"""
    return (details.isVisible()
            and details.geometry().contains(event.position().toPoint()))


class _ChartBase(QWidget):
    """图表控件基类：主题色取自 theme_colors，随主题重绘"""

    _data: Any = None  # 各图表自持的数据（列表/字典/数组），形状随子类不同

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(220, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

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

    # 四方位标注：上下预留完整行高，左右宽度随可用空间收缩并省略，
    # 保证窄宽度下不画出控件、不压到相邻面板。
    _LABEL_GAP = 6
    _LABEL_W, _LABEL_H = 160, 20
    _LABEL_SIDE_MIN = 32
    _LABEL_EDGE = 4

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
        painter.setClipRect(self.rect())

        center, radius, boxes = self._wheel_layout(
            self.width(), self.height(), self._axis_labels)
        if radius <= 0.0:
            return

        if self._data is not None:
            self._paint_density(painter, center, radius)
        self._paint_grid(painter, center, radius)
        if not boxes:
            return
        painter.setPen(QPen(self._text_color()))
        font = QFont()
        font.setPointSize(8)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        for rect, align, text in boxes:
            if rect.width() < 12:
                continue
            elided = metrics.elidedText(
                text, Qt.TextElideMode.ElideRight, int(rect.width()))
            painter.drawText(rect, align, elided)

    @classmethod
    def _wheel_layout(cls, width: float, height: float, labels: list[str]
                      ) -> tuple[QPointF, float, list[tuple[QRectF, Qt.AlignmentFlag, str]]]:
        """半径与四方位标注矩形：上下留行高、左右按剩余宽度收缩，均不出控件"""
        gap, label_h = cls._LABEL_GAP, cls._LABEL_H
        vertical = (height - 2.0 * (gap + label_h)) / 2.0
        horizontal = (width - 2.0 * (gap + cls._LABEL_SIDE_MIN)) / 2.0
        radius = min(vertical, horizontal)
        center = QPointF(width / 2.0, height / 2.0)
        if radius <= 0.0 or not labels:
            return center, max(radius, 0.0), []
        side_w = min(float(cls._LABEL_W),
                     max(center.x() - radius - gap, 0.0))
        top_w = min(float(cls._LABEL_W),
                    max(width - 2.0 * cls._LABEL_EDGE, 0.0))
        boxes: list[tuple[QRectF, Qt.AlignmentFlag, str]] = []
        for label, deg in zip(labels, (0, 90, 180, 270)):
            text = f'{label} {deg}°'
            if deg == 0:
                rect = QRectF(center.x() - top_w / 2.0,
                              center.y() - radius - gap - label_h,
                              top_w, label_h)
                align = (Qt.AlignmentFlag.AlignHCenter
                         | Qt.AlignmentFlag.AlignBottom)
            elif deg == 90:
                rect = QRectF(center.x() + radius + gap,
                              center.y() - label_h / 2.0, side_w, label_h)
                align = (Qt.AlignmentFlag.AlignLeft
                         | Qt.AlignmentFlag.AlignVCenter)
            elif deg == 180:
                rect = QRectF(center.x() - top_w / 2.0,
                              center.y() + radius + gap, top_w, label_h)
                align = (Qt.AlignmentFlag.AlignHCenter
                         | Qt.AlignmentFlag.AlignTop)
            else:
                rect = QRectF(center.x() - radius - gap - side_w,
                              center.y() - label_h / 2.0, side_w, label_h)
                align = (Qt.AlignmentFlag.AlignRight
                         | Qt.AlignmentFlag.AlignVCenter)
            boxes.append((rect, align, text))
        return center, radius, boxes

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

        # 四方位标注在 paintEvent 中按 _wheel_layout 的矩形绘制。


class _HueGroupText(QLabel):
    """色相群列表文字：主文案、次要说明与强调标记共用，颜色随主题"""

    def __init__(self, text: str = '', role: str = 'primary', *,
                 bold: bool = False, point_size: int = 8, wrap: bool = False,
                 parent: QWidget | None = None):
        super().__init__(text, parent)
        self._role = role
        self._bold = bold
        self._point_size = point_size
        self.setWordWrap(wrap)

    def apply_theme(self) -> None:
        """按当前主题重设颜色与字重"""
        if self._role == 'accent':
            color = get_accent_color()
        elif self._role == 'secondary':
            color = get_secondary_text_color()
        else:
            color = get_tone_chart_text_color()
        weight = 'bold' if self._bold else 'normal'
        self.setStyleSheet(
            f'color: {color.name()}; font-size: {self._point_size}pt; '
            f'font-weight: {weight}; background: transparent;')


class _HueGroupSwatch(QLabel):
    """颜色标记：条目代表色或群主方向色相，边框随主题"""

    _SIZE = 10

    def __init__(self, rgb: tuple[int, int, int],
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._rgb = rgb
        self.setFixedSize(self._SIZE, self._SIZE)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def apply_theme(self) -> None:
        """重设标记底色与边框色"""
        r, g, b = self._rgb
        self.setStyleSheet(
            f'background-color: rgb({r}, {g}, {b}); '
            f'border: 1px solid {get_histogram_grid_color().name()}; '
            f'border-radius: {self._SIZE // 2}px;')


class _HueGroupAnnotation(QWidget):
    """群行副注记：强调色竖线、可选色系名高亮，与标题同左边界"""

    _INDENT = 0
    _BAR_WIDTH = 2

    def __init__(self, text: str, name: str = '', role: str = 'secondary',
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._name = name
        if name and name in text:
            self._prefix, _, self._suffix = text.partition(name)
        else:
            self._name = ''
            self._prefix, self._suffix = text, ''
        layout = QHBoxLayout(self)
        layout.setContentsMargins(self._INDENT, 0, 0, 0)
        layout.setSpacing(6)
        self._bar = QFrame()
        self._bar.setFixedWidth(self._BAR_WIDTH)
        self._bar.setSizePolicy(QSizePolicy.Policy.Fixed,
                                QSizePolicy.Policy.Expanding)
        self._bar.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self._bar)
        self._text = _HueGroupText('', role, point_size=8, wrap=True)
        self._text.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self._text, 1)
        self.apply_theme()

    def apply_theme(self) -> None:
        """强调色竖线、高亮色系名与次要色文本随主题刷新"""
        accent = get_accent_color().name()
        self._bar.setStyleSheet(
            f'background: {accent}; '
            f'border-radius: {self._BAR_WIDTH // 2}px;')
        if self._name:
            highlighted = (f'<span style="color:{accent};">'
                           f'{html.escape(self._name)}</span>')
            self._text.setTextFormat(Qt.TextFormat.RichText)
            self._text.setText(
                html.escape(self._prefix) + highlighted
                + html.escape(self._suffix))
        else:
            self._text.setTextFormat(Qt.TextFormat.PlainText)
            self._text.setText(self._prefix)
        self._text.apply_theme()


class _HueGroupItemRow(QWidget):
    """构成／方向段条目行：色块＋文案＋标记＋可选预览；可独立展开"""

    _ARROW_COLLAPSED = '▸'
    _ARROW_EXPANDED = '▾'

    def __init__(self, item: dict, indent: int = 12,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._texts: list[_HueGroupText] = []
        self._swatches: list[_HueGroupSwatch] = []
        self._children: list[_HueGroupItemRow] = []
        self._detail_source = item
        self._details_built = False
        self._expanded = False
        self._expandable = bool(item.get('details') or item.get('children'))
        self._arrow: QToolButton | None = None
        self._preview: _HueGroupText | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(indent, 0, 0, 0)
        layout.setSpacing(1)

        row = QHBoxLayout()
        row.setSpacing(6)
        if item.get('rgb') is not None:
            swatch = _HueGroupSwatch(item['rgb'])
            self._swatches.append(swatch)
            row.addWidget(swatch)
        text = _HueGroupText(item['text'], 'primary', point_size=9,
                             wrap=True)
        self._texts.append(text)
        row.addWidget(text, 1)
        if self._expandable:
            self._build_arrow(item, row)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            for label in (*self._texts, *self._swatches):
                label.setAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addLayout(row)

        if item.get('badge'):
            badge = _HueGroupText(item['badge'], 'accent', point_size=9,
                                  wrap=True)
            self._texts.append(badge)
            layout.addWidget(badge)

        preview = item.get('preview') or ''
        if preview:
            self._preview = _HueGroupText(preview, 'secondary', point_size=8,
                                          wrap=True)
            self._texts.append(self._preview)
            layout.addWidget(self._preview)

        self._details = QWidget()
        self._details_layout = QVBoxLayout(self._details)
        self._details_layout.setContentsMargins(indent + 18, 0, 0, 0)
        self._details_layout.setSpacing(1)
        self._details.setVisible(False)
        layout.addWidget(self._details)

    def _build_arrow(self, item: dict, row: QHBoxLayout) -> None:
        """条目行尾展开按钮：与顶层行同类的可聚焦工具按钮"""
        self._arrow = QToolButton()
        self._arrow.setText(self._ARROW_COLLAPSED)
        self._arrow.setAutoRaise(True)
        self._arrow.setCursor(Qt.CursorShape.PointingHandCursor)
        self._arrow.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._arrow.setFixedSize(20, 20)
        self._arrow.setAccessibleName(
            item.get('expand_accessible') or item.get('name') or item['text'])
        self._arrow.clicked.connect(self.toggle)
        row.addWidget(self._arrow)

    def _build_details(self) -> None:
        """首次展开时建立详情与子条目行（隐藏态不占用构造与排版）"""
        for line in self._detail_source.get('details', ()):
            label = _HueGroupText(line, 'secondary', wrap=True)
            label.apply_theme()
            self._texts.append(label)
            self._details_layout.addWidget(label)
        for child in self._detail_source.get('children', ()):
            child_row = _HueGroupItemRow(child, 0)
            child_row.apply_theme()
            self._children.append(child_row)
            self._details_layout.addWidget(child_row)

    def toggle(self) -> None:
        """切换条目详情（无详情与子项的条目不可展开）"""
        if not self._expandable:
            return
        self._expanded = not self._expanded
        if self._expanded and not self._details_built:
            self._build_details()
            self._details_built = True
        self._details.setVisible(self._expanded)
        if self._arrow is not None:
            self._arrow.setText(self._ARROW_EXPANDED if self._expanded
                                else self._ARROW_COLLAPSED)
            key = ('collapse_accessible' if self._expanded
                   else 'expand_accessible')
            self._arrow.setAccessibleName(
                self._detail_source.get(key)
                or self._detail_source.get('name')
                or self._detail_source['text'])

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if _click_in_details(self._details, event):
            event.accept()
            return
        if (self._preview is not None
                and self._preview.geometry().contains(
                    event.position().toPoint())):
            event.accept()
            return
        self.toggle()

    def apply_theme(self) -> None:
        """刷新本行文字与色块颜色"""
        for text in self._texts:
            text.apply_theme()
        for swatch in self._swatches:
            swatch.apply_theme()
        if self._arrow is not None:
            _style_arrow_button(self._arrow)
        for child in self._children:
            child.apply_theme()


class _HueGroupShareBar(QWidget):
    """顶层占比条：色相群按主方向色相着色，其他彩色与灰暗用灰度"""

    _HEIGHT = 12
    _GAP = 2

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._segments: list[dict] = []
        self.setFixedHeight(self._HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setVisible(False)

    def set_segments(self, segments: list[dict]) -> None:
        """注入占比段（kind／area_pct／hue），无面积时隐藏"""
        self._segments = [seg for seg in segments if seg['area_pct'] > 0.0]
        self.setVisible(bool(self._segments))
        self.update()

    def paintEvent(self, event) -> None:
        total = sum(seg['area_pct'] for seg in self._segments)
        if total <= 0.0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        x = 0.0
        width = float(self.width())
        for index, seg in enumerate(self._segments):
            seg_width = width * seg['area_pct'] / total
            gap = self._GAP if index < len(self._segments) - 1 else 0
            rect = QRectF(x, 0.0, max(seg_width - gap, 1.0),
                          float(self._HEIGHT))
            painter.setBrush(self._segment_brush(seg))
            painter.drawRoundedRect(rect, 3.0, 3.0)
            x += seg_width

    @staticmethod
    def _segment_brush(seg: dict) -> QColor:
        if seg.get('hue') is not None:
            return _hsb_qcolor(seg['hue'], 0.62, 0.9)
        return _gray_qcolor(_SHARE_GRAY_LEVEL[seg['kind']])


class _HueGroupRow(QWidget):
    """顶层行：方向标记、标题、面积与标记；整行点击展开详情与构成"""

    _ARROW_COLLAPSED = '▸'
    _ARROW_EXPANDED = '▾'

    def __init__(self, block: dict, on_expand,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._block = block
        self._on_expand = on_expand
        self._texts: list[_HueGroupText] = []
        self._swatches: list[_HueGroupSwatch] = []
        self._items: list[_HueGroupItemRow] = []
        self._expanded = False
        self._details_built = False
        self._hint: _HueGroupAnnotation | None = None
        self._badge_note: _HueGroupAnnotation | None = None
        self._annotations: QWidget | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 1, 0, 1)
        layout.setSpacing(1)
        head = QHBoxLayout()
        head.setSpacing(6)
        title = _HueGroupText(block['title'], 'primary', bold=True,
                              point_size=9, wrap=True)
        self._texts.append(title)
        head.addWidget(title, 1)
        swatch = _HueGroupSwatch(_share_marker_rgb(block))
        self._swatches.append(swatch)
        head.addWidget(swatch, 0, Qt.AlignmentFlag.AlignTop)
        area = _HueGroupText(block['area_text'], 'primary', point_size=9)
        self._texts.append(area)
        head.addWidget(area, 0, Qt.AlignmentFlag.AlignTop)
        self._arrow = QToolButton()
        self._arrow.setText(self._ARROW_COLLAPSED)
        self._arrow.setAutoRaise(True)
        self._arrow.setCursor(Qt.CursorShape.PointingHandCursor)
        self._arrow.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._arrow.setFixedSize(20, 20)
        self._arrow.setAccessibleName(
            block.get('expand_accessible') or block['title'])
        self._arrow.clicked.connect(self.toggle)
        head.addWidget(self._arrow, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(head)

        if block.get('note'):
            note = _HueGroupText(block['note'], 'secondary', point_size=8,
                                 wrap=True)
            self._texts.append(note)
            layout.addWidget(note)

        badge_text = block.get('badge') or ''
        hint = block.get('family_hint') or ''
        if badge_text or hint:
            self._annotations = QWidget()
            annotation_layout = QVBoxLayout(self._annotations)
            annotation_layout.setContentsMargins(0, 0, 0, 0)
            annotation_layout.setSpacing(1)
            if badge_text:
                self._badge_note = _HueGroupAnnotation(
                    badge_text, role='accent')
                annotation_layout.addWidget(self._badge_note)
            if hint:
                self._hint = _HueGroupAnnotation(
                    hint, block.get('family_hint_name') or '')
                annotation_layout.addWidget(self._hint)
            layout.addWidget(self._annotations)

        self._details = QWidget()
        self._details_layout = QVBoxLayout(self._details)
        self._details_layout.setContentsMargins(18, 0, 0, 2)
        self._details_layout.setSpacing(1)
        self._details.setVisible(False)
        layout.addWidget(self._details)

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        for label in (*self._texts, *self._swatches):
            label.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def _build_details(self) -> None:
        """首次展开时建立详情行与构成／方向段小节"""
        for line in self._block['details']:
            label = _HueGroupText(line, 'secondary', wrap=True)
            label.apply_theme()
            self._texts.append(label)
            self._details_layout.addWidget(label)
        for section in self._block['sections']:
            title = _HueGroupText(section['title'], 'secondary', bold=True,
                                  point_size=8, wrap=True)
            title.apply_theme()
            self._texts.append(title)
            self._details_layout.addWidget(title)
            if section.get('note'):
                note = _HueGroupText(section['note'], 'secondary',
                                     point_size=8, wrap=True)
                note.apply_theme()
                self._texts.append(note)
                self._details_layout.addWidget(note)
            for item in section['items']:
                item_row = _HueGroupItemRow(item)
                item_row.apply_theme()
                self._items.append(item_row)
                self._details_layout.addWidget(item_row)

    def toggle(self) -> None:
        """展开／收起本行；展开时通知列表收起其他行"""
        if not self._expanded:
            self._on_expand(self)
        self.set_expanded(not self._expanded)

    def set_expanded(self, expanded: bool) -> None:
        """设置展开状态（其他行收起时只改状态，不重建控件）"""
        if expanded == self._expanded:
            return
        self._expanded = expanded
        if expanded and not self._details_built:
            self._build_details()
            self._details_built = True
        self._details.setVisible(expanded)
        if self._annotations is not None:
            self._annotations.setVisible(not expanded)
        self._arrow.setText(self._ARROW_EXPANDED if expanded
                            else self._ARROW_COLLAPSED)
        key = 'collapse_accessible' if expanded else 'expand_accessible'
        self._arrow.setAccessibleName(
            self._block.get(key) or self._block['title'])

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if _click_in_details(self._details, event):
            event.accept()
            return
        self.toggle()

    def apply_theme(self) -> None:
        """刷新本行文字、色块、箭头与已建立的条目"""
        for text in self._texts:
            text.apply_theme()
        for swatch in self._swatches:
            swatch.apply_theme()
        for item in self._items:
            item.apply_theme()
        if self._badge_note is not None:
            self._badge_note.apply_theme()
        if self._hint is not None:
            self._hint.apply_theme()
        _style_arrow_button(self._arrow)


class HueGroupsWidget(_ChartBase):
    """色相群列表：占比总览＋单开行详情，超高滚动

    视图模型（对话框注入，文案已翻译；底层条目全量注入不截断）：
        {'header': {'title', 'estimate_tag', 'estimate_note', 'count_text'},
         'share_bar': [{'kind', 'area_pct', 'hue'}],
         'blocks': [{'kind', 'title', 'note', 'badge', 'hue', 'area_pct',
                     'area_text', 'details',
                     'sections': [{'title', 'note', 'items': [...]}]}]}
    构成条目按 kind 区分：family／category 是已命名色系与其色名类别，
    other 是未达保留门槛的色系汇总，uncertain 是名称不确定的面积（不带
    代表色块与色相槽位，rgb 恒为 None），uncertain_group 是它的分组明细
    （保留代表色块，候选色系与分歧原因在详情）。行与条目均为整行点击展开；
    同一时间只展开一个顶层行。
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(200, 160)
        self._rows: list[_HueGroupRow] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self._build_header(layout)
        self._bar = _HueGroupShareBar()
        layout.addWidget(self._bar)
        self._build_scroll(layout)
        self.update_theme()

    def _build_header(self, layout: QVBoxLayout) -> None:
        """区域标题、估算标记、群数与口径说明（两行）"""
        header = QWidget()
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(6)
        self._title_text = _HueGroupText('', 'primary', bold=True, point_size=9)
        self._tag_text = _HueGroupText('', 'secondary', point_size=8)
        self._count_text = _HueGroupText('', 'primary', point_size=9)
        top.addWidget(self._title_text)
        top.addWidget(self._tag_text)
        top.addWidget(self._count_text)
        top.addStretch(1)
        header_layout.addLayout(top)
        self._note_text = _HueGroupText('', 'secondary', point_size=8,
                                        wrap=True)
        header_layout.addWidget(self._note_text)
        layout.addWidget(header)

    def _build_scroll(self, layout: QVBoxLayout) -> None:
        """行列表滚动区（内容超高时滚动，不截断半行）"""
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(
            'QScrollArea { background: transparent; border: none; }')
        self._content = QWidget()
        self._content.setStyleSheet('background: transparent;')
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(2)
        self._content_layout.addStretch(1)
        self._scroll.setWidget(self._content)
        layout.addWidget(self._scroll, 1)

    def update_data(self, groups_view: dict) -> None:
        """注入色相群视图模型（新图片重置展开状态）"""
        self._clear_rows()
        header = groups_view['header']
        self._title_text.setText(header['title'])
        self._tag_text.setText(header['estimate_tag'])
        self._count_text.setText(header['count_text'])
        self._note_text.setText(header['estimate_note'])
        self._bar.set_segments(groups_view['share_bar'])
        self._content.setUpdatesEnabled(False)
        for block_view in groups_view['blocks']:
            row = _HueGroupRow(block_view, self._on_row_expand)
            self._rows.append(row)
            self._content_layout.insertWidget(len(self._rows) - 1, row)
        self._content.setUpdatesEnabled(True)

    def update_theme(self) -> None:
        """主题变化时刷新全部文字、色块与占比条"""
        for text in (self._title_text, self._tag_text,
                     self._count_text, self._note_text):
            text.apply_theme()
        for row in self._rows:
            row.apply_theme()
        self._bar.update()

    def _clear_rows(self) -> None:
        """移除旧行，避免换图后残留上一张的展开状态"""
        for row in self._rows:
            self._content_layout.removeWidget(row)
            row.deleteLater()
        self._rows.clear()

    def _on_row_expand(self, expanded_row: _HueGroupRow) -> None:
        """单开手风琴：展开一行时收起其他行"""
        for row in self._rows:
            if row is not expanded_row:
                row.set_expanded(False)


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


@dataclass(frozen=True)
class _DominantRow:
    """主色单行的文字区与比例条几何；同一份布局供绘制与悬停复用"""

    rect: QRect        # 整行命中区
    index_rect: QRect  # 行号区（右对齐）
    name_rect: QRect   # 色名区（左对齐，放不下时右省略）
    pct_rect: QRect    # 占比区（右对齐）
    hue_rect: QRect    # 色相角区（右对齐）
    track_rect: QRect  # 比例条底槽（满宽参考）
    bar_rect: QRect    # 比例条填充
    name_text: str     # 实际绘制的色名（可能带省略号）
    name_elided: bool  # 色名是否被省略


class DominantColorsBarWidget(_ChartBase):
    """主色卡色条：每行上方为文字行（行号／色名／占比／色相角），下方为细比例条

    文字按「内容 + 元信息」分两级：色名与占比用正文色，行号与色相角用次要色；
    比例条从色名起始处对齐到右边距，底槽标出满宽参考，条长与底槽之比即占比。
    悬停整行弹出该行说明，左键点比例条复制该行 HEX。

    视图模型（对话框注入）：
    [{'rgb': (r, g, b), 'pct': float, 'display_name': str, 'hue_text': str,
      'hue_hint': str, 'uncertain_hint': str, 'full_name_hint': str}, ...]
    """

    copy_requested = Signal(str)  # 信号：该行 HEX（#RRGGBB）

    _MARGIN = 12             # 控件四边内边距
    _COLUMN_GAP = 8          # 相邻文字列的最小间距
    _TEXT_POINT_SIZE = 9     # 文字行字号（四列共用）
    _BAR_GAP_MAX = 6         # 文字行与比例条之间的最大间隙
    _BAR_THICKNESS_MIN = 3   # 比例条最小厚度：更薄会看不见
    _BAR_THICKNESS_MAX = 8   # 比例条最大厚度：更厚会喧宾夺主
    _BAR_OUTLINE_MIN = 5     # 低于此厚度只填充不描边，避免描边吃掉整条
    _BAR_TRACK_ALPHA = 64    # 底槽透明度：既要显示满宽参考，又不与彩色条争视线

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(220, 145)
        # 不按键移动也要收到 mouseMoveEvent，才能随比例条切换手型光标
        self.setMouseTracking(True)
        # 未注入数据时为空列表：绘制、命中测试与悬停都按「无行」处理
        self._data: list[dict] = []

    def update_data(self, palette_view: list[dict]) -> None:
        self._data = palette_view
        self.update()

    @staticmethod
    def _text_font() -> QFont:
        """文字行字体：四列与度量共用一份，避免绘制与量宽取到不同字号"""
        font = QFont()
        font.setPointSize(DominantColorsBarWidget._TEXT_POINT_SIZE)
        return font

    def _text_metrics(self) -> QFontMetrics:
        """文字行字体度量"""
        return QFontMetrics(self._text_font())

    @staticmethod
    def _index_text(index: int) -> str:
        """第 index 行的行号文案（1 起）"""
        return str(index + 1)

    @staticmethod
    def _pct_text(pct: float) -> str:
        """占比文案：一位小数百分比，与其他卡片数值同精度"""
        return f'{pct:.1f}%'

    def _column_widths(self, metrics: QFontMetrics) -> tuple[int, int, int]:
        """行号／占比／色相角三列的统一列宽

        三列都是定长文本，取各自最宽一行的实测宽度，逐行量宽会让同列在行间
        对不齐；色名不在其中，它占用剩余宽度。
        """
        index_w = max(metrics.horizontalAdvance(self._index_text(i))
                      for i in range(len(self._data)))
        pct_w = max(metrics.horizontalAdvance(self._pct_text(item['pct']))
                    for item in self._data)
        hue_w = max(metrics.horizontalAdvance(item['hue_text']) for item in self._data)
        return index_w, pct_w, hue_w

    def _row_layout(self, index: int) -> _DominantRow:
        """第 index 行的文字区与比例条几何

        行高平均分配可用高度；文字行与比例条作为一组在行内垂直居中，间隙先
        按可用高度收缩，条厚在上下限之间随行高变化。行号独占左侧窄栏，色名与
        比例条同一起始 x 对齐；色名占剩余宽度，放不下时右省略，省略标记随布局
        返回。底槽铺满内容列宽，作为占比的满宽参考。

        Args:
            index: 行序号（0 起）

        Returns:
            _DominantRow: 该行各矩形、实际绘制的色名与省略标记
        """
        metrics = self._text_metrics()
        item = self._data[index]
        area = self.rect().adjusted(
            self._MARGIN, self._MARGIN, -self._MARGIN, -self._MARGIN)
        row_h = area.height() / len(self._data)
        row_start = round(area.top() + index * row_h)
        row_end = round(area.top() + (index + 1) * row_h)
        row_height = row_end - row_start

        index_w, pct_w, hue_w = self._column_widths(metrics)
        content_x = area.left() + index_w + self._COLUMN_GAP
        content_w = area.right() - content_x + 1
        name_w = max(0, content_w - pct_w - hue_w - 2 * self._COLUMN_GAP)
        name_text = metrics.elidedText(
            item['display_name'], Qt.TextElideMode.ElideRight, name_w)
        max_pct = max(entry['pct'] for entry in self._data)

        text_h = metrics.height()
        thickness = int(max(self._BAR_THICKNESS_MIN,
                            min(self._BAR_THICKNESS_MAX,
                                row_h - text_h - self._BAR_GAP_MAX)))
        # 间隙按整行像素高度收缩：条与文字整组不越过本行，避免压到下一行
        gap = max(0, min(self._BAR_GAP_MAX, row_height - text_h - thickness))
        group_h = text_h + gap + thickness
        text_top = row_start + max(0, (row_height - group_h) // 2)

        index_rect = QRect(area.left(), text_top, index_w, text_h)
        name_rect = QRect(content_x, text_top, name_w, text_h)
        pct_rect = QRect(content_x + name_w + self._COLUMN_GAP, text_top,
                         pct_w, text_h)
        hue_rect = QRect(pct_rect.right() + 1 + self._COLUMN_GAP, text_top,
                         hue_w, text_h)
        bar_top = text_top + text_h + gap
        track_rect = QRect(content_x, bar_top, content_w, thickness)
        bar_rect = QRect(content_x, bar_top,
                         round(item['pct'] / max_pct * content_w), thickness)
        return _DominantRow(
            rect=QRect(area.left(), row_start, area.width(), row_height),
            index_rect=index_rect, name_rect=name_rect,
            pct_rect=pct_rect, hue_rect=hue_rect,
            track_rect=track_rect, bar_rect=bar_rect,
            name_text=name_text, name_elided=name_text != item['display_name'])

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if not self._data:
            return

        painter.setFont(self._text_font())
        text_color = self._text_color()
        secondary_color = get_secondary_text_color()
        grid_color = self._grid_color()
        track_color = QColor(grid_color)
        track_color.setAlpha(self._BAR_TRACK_ALPHA)
        text_flags = Qt.AlignmentFlag.AlignVCenter

        for i, item in enumerate(self._data):
            row = self._row_layout(i)
            painter.setPen(QPen(secondary_color))
            painter.drawText(row.index_rect,
                             Qt.AlignmentFlag.AlignRight | text_flags,
                             self._index_text(i))
            painter.setPen(QPen(text_color))
            painter.drawText(row.name_rect,
                             Qt.AlignmentFlag.AlignLeft | text_flags,
                             row.name_text)
            painter.drawText(row.pct_rect,
                             Qt.AlignmentFlag.AlignRight | text_flags,
                             self._pct_text(item['pct']))
            painter.setPen(QPen(secondary_color))
            painter.drawText(row.hue_rect,
                             Qt.AlignmentFlag.AlignRight | text_flags,
                             item['hue_text'])

            r, g, b = item['rgb']
            painter.fillRect(row.track_rect, track_color)
            painter.fillRect(row.bar_rect, QColor(r, g, b))
            if row.bar_rect.height() >= self._BAR_OUTLINE_MIN:
                painter.setPen(QPen(grid_color))
                painter.drawRect(row.bar_rect)

    def _row_at(self, pos: QPoint) -> int | None:
        """命中该位置的主色行序号

        行带只铺内容区，控件四边内边距不属于任何一行。

        Args:
            pos: 控件坐标系内的点

        Returns:
            int | None: 行序号（0 起），未命中为 None
        """
        for i in range(len(self._data)):
            if self._row_layout(i).rect.contains(pos):
                return i
        return None

    def _bar_at(self, pos: QPoint) -> int | None:
        """命中该位置比例条所在的行序号

        只有彩色条本身算命中：底槽是满宽参考，文字区与行号都不响应。

        Args:
            pos: 控件坐标系内的点

        Returns:
            int | None: 行序号（0 起），未命中为 None
        """
        for i in range(len(self._data)):
            if self._row_layout(i).bar_rect.contains(pos):
                return i
        return None

    @staticmethod
    def _tooltip_text(item: dict, name_elided: bool) -> str:
        """整行悬停提示：省略的色名附全名，不确定名称与角度不可信时各附说明

        三项都由对话框翻译后注入；空项不占一行。

        Args:
            item: 该行视图条目（读取 full_name_hint／uncertain_hint／hue_hint）
            name_elided: 色名是否被省略

        Returns:
            str: 换行拼接后的提示；三项皆空时为空串（不弹气泡）
        """
        parts = [item['full_name_hint']] if name_elided else []
        parts.append(item['uncertain_hint'])
        parts.append(item['hue_hint'])
        return '\n'.join(part for part in parts if part)

    def event(self, event) -> bool:
        """整行悬停：提示内容由视图注入，控件只拼接，不调 tr

        提示为空（色名未省略且角度可信）时不弹气泡，并收起上一行残留的提示。

        Args:
            event: Qt 事件

        Returns:
            bool: 是否已处理该事件
        """
        if event.type() == QEvent.Type.ToolTip:
            text = ''
            index = self._row_at(event.pos())
            if index is not None:
                row = self._row_layout(index)
                text = self._tooltip_text(self._data[index], row.name_elided)
            if text:
                QToolTip.showText(event.globalPos(), text, self)
                return True
            QToolTip.hideText()
        return super().event(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """左键点比例条：请求复制该行 HEX；其他位置不响应

        Args:
            event: 鼠标按下事件
        """
        if event.button() == Qt.MouseButton.LeftButton:
            index = self._bar_at(event.position().toPoint())
            if index is not None:
                self.copy_requested.emit(rgb_to_hex(*self._data[index]['rgb']))
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """悬停在比例条上给手型光标，移出即恢复默认

        Args:
            event: 鼠标移动事件
        """
        if self._bar_at(event.position().toPoint()) is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        """移出控件：恢复默认光标并收起悬停气泡

        光标可能停在比例条上的手型状态；气泡若靠平台自动消失，部分平台上会
        停在原行位置，移出即显式收起。

        Args:
            event: 离开事件
        """
        self.unsetCursor()
        QToolTip.hideText()
        super().leaveEvent(event)
