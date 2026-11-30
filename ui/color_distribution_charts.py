"""色彩分布分析图表控件

四个控件：色轮密度图、色相群列表、分区调色条、主色卡条。
控件只负责渲染，所有成品文案由对话框翻译后经视图模型注入，控件内不调 tr；
颜色统一取自 utils.theme_colors，随主题自适应，不硬编码。
"""

from __future__ import annotations

import math
from typing import ClassVar

import numpy as np
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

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


def _style_link_button(button: QPushButton) -> None:
    """展开／收起按钮样式：无边框、主题强调色、左对齐"""
    button.setStyleSheet(
        f'QPushButton {{ border: none; background: transparent; '
        f'color: {get_accent_color().name()}; font-size: 8pt; '
        f'padding: 0; text-align: left; }}')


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
    """条目代表色块：取条目最终 RGB，边框随主题"""

    def __init__(self, rgb: tuple[int, int, int],
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._rgb = rgb
        self.setFixedSize(12, 12)

    def apply_theme(self) -> None:
        """重设色块底色与边框色"""
        r, g, b = self._rgb
        self.setStyleSheet(
            f'background-color: rgb({r}, {g}, {b}); '
            f'border: 1px solid {get_histogram_grid_color().name()};')


class _HueGroupItemRow(QWidget):
    """构成／方向段条目行：色块＋文案＋标记，详情与被合并类别随父块展开"""

    def __init__(self, item: dict, indent: int = 12,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._texts: list[_HueGroupText] = []
        self._swatches: list[_HueGroupSwatch] = []
        self._children: list[_HueGroupItemRow] = []
        self._detail_source = item
        self._details_built = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(indent, 0, 0, 0)
        layout.setSpacing(1)

        row = QHBoxLayout()
        row.setSpacing(6)
        if item.get('rgb') is not None:
            swatch = _HueGroupSwatch(item['rgb'])
            self._swatches.append(swatch)
            row.addWidget(swatch)
        text = _HueGroupText(item['text'], 'primary')
        self._texts.append(text)
        row.addWidget(text, 1)
        if item.get('badge'):
            badge = _HueGroupText(item['badge'], 'accent')
            self._texts.append(badge)
            row.addWidget(badge)
        layout.addLayout(row)

        self._details = QWidget()
        self._details_layout = QVBoxLayout(self._details)
        self._details_layout.setContentsMargins(indent + 18, 0, 0, 0)
        self._details_layout.setSpacing(1)
        self._details.setVisible(False)
        layout.addWidget(self._details)

    def _build_details(self) -> None:
        """首次展开时建立详情与被合并类别行（隐藏态不占用构造与排版）"""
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

    def set_details_visible(self, visible: bool) -> None:
        """显示／隐藏条目详情（含被合并类别），首次显示时按需建立"""
        if visible and not self._details_built:
            self._build_details()
            self._details_built = True
        self._details.setVisible(visible)

    def apply_theme(self) -> None:
        """刷新本行文字与色块颜色"""
        for text in self._texts:
            text.apply_theme()
        for swatch in self._swatches:
            swatch.apply_theme()
        for child in self._children:
            child.apply_theme()


class _HueGroupBlock(QWidget):
    """顶层色相群块：标题、摘要、构成与可展开详情／方向段"""

    def __init__(self, block: dict, labels: dict,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._labels = labels
        self._texts: list[_HueGroupText] = []
        self._rows: list[_HueGroupItemRow] = []
        self._collapsed_sections: list[QWidget] = []
        self._expanded = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(1)
        self._build_head(layout, block)
        self._build_sections(layout, block)
        self._build_details(layout, block)
        for widget in self._collapsed_sections:
            widget.setVisible(False)
            layout.addWidget(widget)
        self.apply_theme()

    def _label(self, text: str, role: str = 'primary', **kwargs
               ) -> _HueGroupText:
        """建立并登记文字控件（主题刷新时统一重设颜色）"""
        label = _HueGroupText(text, role, **kwargs)
        self._texts.append(label)
        return label

    def _build_head(self, layout: QVBoxLayout, block: dict) -> None:
        """标题行（可带高彩小面积标记）与摘要行"""
        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(self._label(block['title'], 'primary', bold=True,
                                   point_size=9))
        if block.get('badge'):
            head.addWidget(self._label(block['badge'], 'accent'))
        head.addStretch(1)
        layout.addLayout(head)
        layout.addWidget(self._label(block['summary'], 'primary', wrap=True))

    def _build_sections(self, layout: QVBoxLayout, block: dict) -> None:
        """常显小节入正文，折叠小节留待详情展开时追加显示"""
        for section in block.get('sections', ()):
            widget, rows = self._build_section(section)
            self._rows.extend(rows)
            if section['collapsed']:
                self._collapsed_sections.append(widget)
            else:
                layout.addWidget(widget)

    def _build_details(self, layout: QVBoxLayout, block: dict) -> None:
        """详情开关与详情行（方向段等折叠小节在构造函数末尾追加）"""
        self._toggle = QPushButton(self._labels['detail'])
        self._toggle.setFlat(True)
        self._toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle.clicked.connect(self._on_toggle)
        layout.addWidget(self._toggle, alignment=Qt.AlignmentFlag.AlignLeft)

        self._detail_source = block.get('details', ())
        self._details_built = False
        self._details = QWidget()
        self._details_layout = QVBoxLayout(self._details)
        self._details_layout.setContentsMargins(0, 0, 0, 0)
        self._details_layout.setSpacing(1)
        self._details.setVisible(False)
        layout.addWidget(self._details)

    def _build_detail_lines(self) -> None:
        """首次展开时建立详情行（隐藏态不占用构造与排版）"""
        for line in self._detail_source:
            label = self._label(line, 'secondary', wrap=True)
            label.apply_theme()
            self._details_layout.addWidget(label)

    def _build_section(self, section: dict
                       ) -> tuple[QWidget, list[_HueGroupItemRow]]:
        """构成／方向段小节：标题与说明常显，条目行随父块展开"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 1, 0, 0)
        layout.setSpacing(1)
        layout.addWidget(self._label(section['title'], 'secondary', bold=True))
        if section.get('note'):
            layout.addWidget(self._label(section['note'], 'secondary', wrap=True))
        rows: list[_HueGroupItemRow] = []
        for item in section['items']:
            row = _HueGroupItemRow(item)
            rows.append(row)
            layout.addWidget(row)
        return widget, rows

    def _on_toggle(self) -> None:
        """展开／收起本块详情、条目说明与方向段"""
        self._expanded = not self._expanded
        if self._expanded and not self._details_built:
            self._build_detail_lines()
            self._details_built = True
        self._toggle.setText(self._labels['collapse'] if self._expanded
                             else self._labels['detail'])
        self._details.setVisible(self._expanded)
        for row in self._rows:
            row.set_details_visible(self._expanded)
        for widget in self._collapsed_sections:
            widget.setVisible(self._expanded)

    def is_expanded(self) -> bool:
        """用户是否已展开本块（resize 重排时不得隐藏）"""
        return self._expanded

    def apply_theme(self) -> None:
        """刷新本块文字、条目与展开按钮颜色"""
        for text in self._texts:
            text.apply_theme()
        for row in self._rows:
            row.apply_theme()
        _style_link_button(self._toggle)


class HueGroupsWidget(_ChartBase):
    """色相群列表：摘要扫读＋固定格命名估算，详情行内展开，超长滚动

    视图模型（对话框注入，文案已翻译；底层条目全量注入不截断）：
        {'header': {'title', 'estimate_tag', 'estimate_note', 'count_text'},
         'blocks': [{'title', 'summary', 'badge', 'details',
                     'sections': [{'title', 'note', 'collapsed',
                                   'items': [{'text', 'rgb', 'badge',
                                              'details', 'children'}]}]}],
         'labels': {'detail', 'collapse', 'expand_remaining'}}
    labels.expand_remaining 为含 {n} 占位符的整句模板，由本控件按被隐藏的
    完整块数格式化；控件不做其他语序拼装。
    """

    _GAP = 4             # 顶层块间距（与内容布局 spacing 一致）
    _OUTER_SPACING = 4   # 头部／滚动区／展开按钮之间的间距
    _MIN_WIDTH = 200     # 高度测量回退宽度（控件尚未布局时）

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(200, 160)
        self._view: dict | None = None
        self._blocks: list[_HueGroupBlock] = []
        self._show_all = False
        self._last_fit: tuple[int, int] | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(self._OUTER_SPACING)
        self._build_header(layout)
        self._build_scroll(layout)
        self._build_toggle(layout)
        self.update_theme()

    def _build_header(self, layout: QVBoxLayout) -> None:
        """区域标题、估算标记、群数与口径说明"""
        header = QWidget()
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(6)
        self._title_text = _HueGroupText('', 'primary', bold=True, point_size=9)
        self._tag_text = _HueGroupText('', 'secondary')
        top.addWidget(self._title_text)
        top.addWidget(self._tag_text)
        top.addStretch(1)
        header_layout.addLayout(top)
        self._count_text = _HueGroupText('', 'primary', wrap=True)
        header_layout.addWidget(self._count_text)
        self._note_text = _HueGroupText('', 'secondary', wrap=True)
        header_layout.addWidget(self._note_text)
        layout.addWidget(header)

    def _build_scroll(self, layout: QVBoxLayout) -> None:
        """块列表滚动区（内容超高时滚动，不截断半行）"""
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
        self._content_layout.setSpacing(self._GAP)
        self._content_layout.addStretch(1)
        self._scroll.setWidget(self._content)
        layout.addWidget(self._scroll, 1)

    def _build_toggle(self, layout: QVBoxLayout) -> None:
        """「展开其余 N 项」按钮（有隐藏块时才显示）"""
        self._toggle = QPushButton('')
        self._toggle.setFlat(True)
        self._toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle.clicked.connect(self._show_everything)
        self._toggle.hide()
        layout.addWidget(self._toggle, alignment=Qt.AlignmentFlag.AlignLeft)

    def update_data(self, groups_view: dict) -> None:
        """注入色相群视图模型（新图片重置展开状态与显隐）"""
        self._data = groups_view
        self._view = groups_view
        self._show_all = False
        self._clear_blocks()
        header = groups_view['header']
        self._title_text.setText(header['title'])
        self._tag_text.setText(header['estimate_tag'])
        self._count_text.setText(header['count_text'])
        self._note_text.setText(header['estimate_note'])
        self._content.setUpdatesEnabled(False)
        for block_view in groups_view['blocks']:
            block = _HueGroupBlock(block_view, groups_view['labels'])
            self._blocks.append(block)
            self._content_layout.insertWidget(len(self._blocks) - 1, block)
        self._content.setUpdatesEnabled(True)
        self._last_fit = None
        self._apply_fit()

    def update_theme(self) -> None:
        """主题变化时刷新全部文字、色块与按钮颜色"""
        for text in (self._title_text, self._tag_text,
                     self._count_text, self._note_text):
            text.apply_theme()
        for block in self._blocks:
            block.apply_theme()
        _style_link_button(self._toggle)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_fit()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._apply_fit()

    def _clear_blocks(self) -> None:
        """移除旧块，避免换图后残留上一张的展开状态"""
        for block in self._blocks:
            self._content_layout.removeWidget(block)
            block.deleteLater()
        self._blocks.clear()
        self._toggle.hide()
        self._last_fit = None

    def _show_everything(self) -> None:
        """本图会话内显示全部顶层块（resize 不再收回）"""
        self._show_all = True
        self._apply_fit()

    def _apply_fit(self) -> None:
        """按可用高度只显示完整块；被隐藏的完整块计入展开按钮

        需要显示展开按钮时先预留其高度后重算，避免最后一个可见块被视口裁掉。
        块高在同一次排版内复用；尺寸与展开标记均未变化时跳过重复排版。
        """
        if not self._blocks:
            self._toggle.hide()
            return
        if self._show_all:
            for block in self._blocks:
                block.setVisible(True)
            self._toggle.hide()
            return
        width, available = self._content_size()
        fit_key = (width, available)
        if fit_key == self._last_fit:
            return
        heights = [self._block_height(block, width) for block in self._blocks]
        flags = self._fit_flags(heights, available)
        if not all(flags):
            reserved = self._toggle.sizeHint().height() + self._OUTER_SPACING
            flags = self._fit_flags(heights, available - reserved)
        for block, keep in zip(self._blocks, flags):
            block.setVisible(keep)
        hidden = flags.count(False)
        if not hidden:
            self._toggle.hide()
        else:
            self._toggle.setText(
                self._view['labels']['expand_remaining'].format(n=hidden))
            self._toggle.show()
        self._last_fit = fit_key

    def _fit_flags(self, heights: list[int], available: int) -> list[bool]:
        """逐个块判断能否完整放入可用高度；首块与已展开块强制保留"""
        flags: list[bool] = []
        used = 0
        for index, (block, height) in enumerate(zip(self._blocks, heights)):
            keep = (index == 0 or block.is_expanded()
                    or used + height <= available)
            flags.append(keep)
            if keep:
                used += height + self._GAP
        return flags

    def _content_size(self) -> tuple[int, int]:
        """滚动区内容尺寸：未显示时 viewport 几何未更新，按滚动区尺寸回退"""
        frame = 2 * self._scroll.frameWidth()
        viewport = self._scroll.viewport()
        width = self._scroll.width() - frame
        height = self._scroll.height() - frame
        if width > 0 and viewport.width() > 0:
            width = min(width, viewport.width())
        elif viewport.width() > 0:
            width = viewport.width()
        if height > 0 and viewport.height() > 0:
            height = min(height, viewport.height())
        elif viewport.height() > 0:
            height = viewport.height()
        return max(width, self._MIN_WIDTH), max(height, 0)

    @staticmethod
    def _block_height(block: _HueGroupBlock, width: int) -> int:
        """块在给定宽度下的完整高度（换行文案按实际宽度折算）"""
        height = block.heightForWidth(width)
        return height if height > 0 else block.sizeHint().height()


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
