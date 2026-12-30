# 标准库导入
import math
import uuid
from datetime import datetime


# 第三方库导入
from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action, CheckableMenu, FluentIcon, InfoBar, InfoBarPosition, PushButton, Slider, ToolButton,
    qconfig, RoundMenu, ScrollArea, ScrollBarHandleDisplayMode
)

# 项目模块导入
from core import generate_gradient, generate_random_gradient, generate_lightness_shades, generate_random_lightness_shade, generate_three_color_gradient, generate_random_three_color_gradient, get_color_info
from core import get_config_manager
from core.logger import get_logger, log_user_action
from core.palette_tuning import parse_hex_input
from ui.cards import ColorCard
from ui.palette_tuning import HEX_INVALID_FLASH_MS, INFOBAR_DURATION_MS
from utils import tr, get_locale_manager, calculate_grid_columns
from utils.theme_colors import (
    get_accent_color,
    get_border_color,
    get_gradient_grip_border_color,
    get_gradient_grip_fill_color,
    get_invalid_input_border_color,
    get_text_color,
)

logger = get_logger("gradient_generation")

PREVIEW_MIN_HEIGHT = 150
SAVE_DEBOUNCE_MS = 800  # 配置防抖保存间隔，与 ui/palette_tuning.py 的 SAVE_DEBOUNCE_MS 保持一致
PREVIEW_CORNER_RADIUS = 6
PREVIEW_BORDER_WIDTH = 1
GRIP_WIDTH = 14
GRIP_HEIGHT = 22
GRIP_RADIUS = 7
GRIP_TOP_MARGIN = 4
GRIP_HOVER_WIDTH = 16
GRIP_HOVER_HEIGHT = 24
GRIP_BORDER_WIDTH = 1.5
GRIP_DRAG_BORDER_WIDTH = 2.0

# 面板状态默认值与校验范围
DEFAULT_START_COLOR = "#FF5733"
DEFAULT_MID_COLOR = "#C8B943"
DEFAULT_END_COLOR = "#33FF57"
DEFAULT_MID_POSITION = 0.5
DEFAULT_MODE_STEPS = {'gradient': 2, 'three_color': 2, 'shade': 5}
MODE_STEPS_RANGES = {'gradient': (1, 10), 'three_color': (1, 10), 'shade': (3, 12)}


def parse_color_setting(value: object, default: str) -> str:
    """解析配置中的颜色值，缺失或非法时回落默认颜色"""
    parsed = parse_hex_input(value) if isinstance(value, str) else None
    return parsed if parsed is not None else default


def normalize_mid_position(value: object) -> float:
    """解析配置中的中间色位置，夹在 0–1，缺失或非法时回落默认位置"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_MID_POSITION
    if not math.isfinite(value):
        return DEFAULT_MID_POSITION
    return min(1.0, max(0.0, float(value)))


def normalize_mode_steps(value: object) -> dict[str, int]:
    """解析配置中的各模式数量，按模式范围夹取，缺失或非法时回落默认值"""
    steps = dict(DEFAULT_MODE_STEPS)
    if not isinstance(value, dict):
        return steps
    for mode, (min_steps, max_steps) in MODE_STEPS_RANGES.items():
        raw = value.get(mode)
        if isinstance(raw, bool) or not isinstance(raw, int):
            continue
        steps[mode] = max(min_steps, min(max_steps, raw))
    return steps


def build_css_gradient(hex_colors: list[str]) -> str:
    """按等距色标生成 CSS 线性渐变声明

    Args:
        hex_colors: 大写 #RRGGBB 颜色列表，按渐变从左到右的顺序

    Returns:
        str: `background: linear-gradient(90deg, #FF0000 0%, #00FF00 100%);` 形式
    """
    last_index = max(len(hex_colors) - 1, 1)
    stops = []
    for index, color in enumerate(hex_colors):
        percent = f"{index / last_index * 100:.2f}".rstrip('0').rstrip('.')
        stops.append(f"{color} {percent}%")
    return f"background: linear-gradient(90deg, {', '.join(stops)});"


class ColorDot(QWidget):
    """颜色圆点，用于显示和点击选择颜色"""

    clicked = Signal()  # 点击信号

    def __init__(self, initial_color: str = "#FF0000", parent=None):
        super().__init__(parent)
        self._color = initial_color
        self._hovering = False
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_styles()
        qconfig.themeChangedFinished.connect(self._update_styles)

    def _update_styles(self):
        """更新样式以适配主题"""
        self.update()

    def paintEvent(self, event):
        """绘制颜色圆"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if self._hovering:
            painter.setPen(QPen(get_accent_color(), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(self.rect().adjusted(1, 1, -1, -1))

        fill_color = QColor(self._color)
        if self._hovering:
            fill_color = fill_color.lighter(115)
        painter.setPen(QPen(get_border_color(), 2))
        painter.setBrush(fill_color)
        painter.drawEllipse(self.rect().adjusted(3, 3, -3, -3))

    def enterEvent(self, event):
        """鼠标进入时显示悬停反馈"""
        self._hovering = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        """鼠标离开时移除悬停反馈"""
        self._hovering = False
        self.update()
        super().leaveEvent(event)

    def set_color(self, hex_color: str):
        """设置颜色

        Args:
            hex_color: HEX颜色值，如"#FF0000"
        """
        self._color = hex_color
        self.update()

    def mousePressEvent(self, event):
        """鼠标按下事件"""
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class GradientHexLineEdit(QLineEdit):
    """渐变HEX输入框：聚焦全选、鼠标首次点击全选、Esc 取消"""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.focus_handler = None
        self.escape_handler = None
        self._select_all_on_release = False
        self._mouse_focus_pending = False
        self.setMaxLength(7)
        self.setFixedHeight(28)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.setPlaceholderText("#RRGGBB")

    def focusInEvent(self, event):
        """聚焦时全选并记录进入前的颜色快照"""
        super().focusInEvent(event)
        # 窗口已激活时 Qt 会在派发按下事件前先按鼠标给焦点，
        # 此时按下的 hasFocus() 已为 True，需要记住这次焦点来自鼠标
        self._mouse_focus_pending = event.reason() == Qt.FocusReason.MouseFocusReason
        self.selectAll()
        if self.focus_handler is not None:
            self.focus_handler()

    def mousePressEvent(self, event):
        """鼠标首次点击取得焦点时保持全选，已聚焦时按正常位置定位光标"""
        first_click = not self.hasFocus() or self._mouse_focus_pending
        self._mouse_focus_pending = False
        self._select_all_on_release = event.button() == Qt.MouseButton.LeftButton and first_click
        super().mousePressEvent(event)
        if self._select_all_on_release:
            self.selectAll()

    def mouseReleaseEvent(self, event):
        """释放后再全选，避免 QLineEdit 在释放时按点击位置取消全选"""
        super().mouseReleaseEvent(event)
        select_all = self._select_all_on_release
        self._select_all_on_release = False
        if select_all and self.hasFocus():
            self.selectAll()

    def keyPressEvent(self, event):
        """Esc 取消编辑，回车提交（通过失焦触发 editingFinished）"""
        if event.key() == Qt.Key.Key_Escape:
            if self.escape_handler is not None:
                self.escape_handler()
            self.clearFocus()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.clearFocus()
            return
        super().keyPressEvent(event)


class GradientPreviewWidget(QWidget):
    """渐变预览控件，显示渐变色竖条，支持拖拽中间色位置"""

    mid_position_changed = Signal(float)  # 中间色位置改变信号

    def __init__(self, parent=None):
        super().__init__(parent)
        self._colors: list[tuple[int, int, int]] = []
        self._mid_position: float | None = None
        self._dragging = False
        self._hovering = False
        self.setMinimumHeight(PREVIEW_MIN_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setMouseTracking(True)
        qconfig.themeChangedFinished.connect(self.update)

    def set_colors(self, colors: list[tuple[int, int, int]], mid_position: float | None = None):
        """设置渐变色

        Args:
            colors: RGB颜色列表 [(r, g, b), ...]
            mid_position: 中间色位置 (0.0~1.0)，三色模式下使用
        """
        self._colors = colors
        self._mid_position = mid_position
        if mid_position is None:
            self._hovering = False
        self.setMinimumHeight(PREVIEW_MIN_HEIGHT)
        self.update()

    def paintEvent(self, event):
        """绘制渐变预览"""
        if not self._colors:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        width = self.width()
        height = self.height()
        color_count = len(self._colors)

        gradient = QLinearGradient(0, 0, width, 0)
        for i, (r, g, b) in enumerate(self._colors):
            gradient.setColorAt(i / (color_count - 1), QColor(r, g, b))

        background_path = QPainterPath()
        background_path.addRoundedRect(
            QRectF(0, 0, width, height), PREVIEW_CORNER_RADIUS, PREVIEW_CORNER_RADIUS
        )
        painter.save()
        painter.setClipPath(background_path)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.fillRect(0, 0, width, height, QBrush(gradient))
        painter.restore()

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(get_border_color(), PREVIEW_BORDER_WIDTH))
        painter.drawRoundedRect(
            QRectF(0.5, 0.5, width - 1, height - 1),
            PREVIEW_CORNER_RADIUS, PREVIEW_CORNER_RADIUS
        )

        if self._mid_position is not None:
            self._draw_mid_grip(painter)

    def _get_mid_block_index(self) -> int:
        """获取中间控制色在色卡序列中的索引

        从 mid_position 反推 block_index: mid_position = block_index / (color_count - 1)
        限制范围：第2个色块(索引1)到倒数第2个色块(索引color_count-2)
        """
        color_count = len(self._colors)
        assert self._mid_position is not None
        block_index = round(self._mid_position * (color_count - 1))
        return max(1, min(color_count - 2, block_index))

    def _get_indicator_x(self) -> int:
        """获取中间色指示器的X坐标，与色标位置一致"""
        block_index = self._get_mid_block_index()
        return round(self.width() * block_index / (len(self._colors) - 1))

    def _draw_mid_grip(self, painter: QPainter):
        """绘制中间色握把，悬停与拖拽使用不同尺寸和配色反馈"""
        if len(self._colors) < 2:
            return

        if self._dragging:
            width, height = GRIP_HOVER_WIDTH, GRIP_HOVER_HEIGHT
            fill_color = get_accent_color()
            border_color = get_gradient_grip_border_color(dragging=True)
            border_width = GRIP_DRAG_BORDER_WIDTH
        elif self._hovering:
            width, height = GRIP_HOVER_WIDTH, GRIP_HOVER_HEIGHT
            fill_color = get_gradient_grip_fill_color()
            border_color = get_accent_color()
            border_width = GRIP_BORDER_WIDTH
        else:
            width, height = GRIP_WIDTH, GRIP_HEIGHT
            fill_color = get_gradient_grip_fill_color()
            border_color = get_gradient_grip_border_color()
            border_width = GRIP_BORDER_WIDTH

        x = self._get_indicator_x()
        grip_rect = QRectF(x - width / 2, GRIP_TOP_MARGIN, width, height)
        painter.setPen(QPen(border_color, border_width))
        painter.setBrush(fill_color)
        painter.drawRoundedRect(grip_rect, GRIP_RADIUS, GRIP_RADIUS)

    def _get_block_index_from_x(self, x: int) -> int:
        """根据鼠标X坐标吸附到最近的色标索引（限制在起始和结束颜色之间）"""
        color_count = len(self._colors)
        block_index = round(x * (color_count - 1) / self.width())
        return max(1, min(color_count - 2, block_index))

    def _get_position_from_block_index(self, block_index: int) -> float:
        """根据色块索引计算中间色位置比例"""
        return block_index / (len(self._colors) - 1)

    def _is_on_indicator(self, pos) -> bool:
        """检查鼠标是否在指示器上"""
        if self._mid_position is None:
            return False

        color_count = len(self._colors)
        if color_count < 2:
            return False

        indicator_x = self._get_indicator_x()

        return abs(pos.x() - indicator_x) <= 15

    def mousePressEvent(self, event):
        """鼠标按下事件"""
        pos = event.position().toPoint()
        if event.button() == Qt.MouseButton.LeftButton and self._is_on_indicator(pos):
            self._dragging = True
            self._hovering = True
            self.setCursor(Qt.CursorShape.SizeHorCursor)
            self.update()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        """鼠标移动事件"""
        pos = event.position().toPoint()
        if self._dragging and self._mid_position is not None:
            block_index = self._get_block_index_from_x(pos.x())
            new_position = self._get_position_from_block_index(block_index)
            if abs(new_position - self._mid_position) > 0.001:
                self._mid_position = new_position
                self.mid_position_changed.emit(new_position)
                self.update()
        else:
            self._update_hover(pos)
            if self._mid_position is not None:
                cursor = (
                    Qt.CursorShape.SizeHorCursor if self._is_on_indicator(pos)
                    else Qt.CursorShape.ArrowCursor
                )
                self.setCursor(cursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        """鼠标释放事件"""
        pos = event.position().toPoint()
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self._update_hover(pos)
            cursor = (
                Qt.CursorShape.SizeHorCursor if self._hovering
                else Qt.CursorShape.ArrowCursor
            )
            self.setCursor(cursor)
            self.update()
        super().mouseReleaseEvent(event)

    def enterEvent(self, event):
        """鼠标进入预览条时按当前位置更新握把悬停状态"""
        self._update_hover(event.position().toPoint())
        super().enterEvent(event)

    def leaveEvent(self, event):
        """鼠标离开预览条时移除握把悬停状态"""
        if self._hovering:
            self._hovering = False
            self.update()
        super().leaveEvent(event)

    def _update_hover(self, pos):
        """按命中区域更新握把悬停状态并重绘"""
        hovering = self._is_on_indicator(pos)
        if hovering != self._hovering:
            self._hovering = hovering
            self.update()


class GradientCardPanel(QWidget):
    """渐变色卡面板"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cards: list[ColorCard] = []
        self._hex_visible = True
        self._color_modes = ['HSB', 'LAB']
        self.setup_ui()

    def setup_ui(self):
        """设置界面"""
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(10, 10, 10, 10)
        self.main_layout.setSpacing(10)

        # 创建滚动区域
        self.scroll_area = ScrollArea()
        self.scroll_area.scrollDelagate.vScrollBar.setHandleDisplayMode(ScrollBarHandleDisplayMode.ON_HOVER)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setStyleSheet("ScrollArea { border: none; background: transparent; }")

        # 设置滚动条角落为透明（防止出现灰色方块）
        corner_widget = QWidget()
        corner_widget.setStyleSheet("background: transparent;")
        self.scroll_area.setCornerWidget(corner_widget)

        # 创建卡片容器
        self.cards_container = QWidget()
        self.cards_container.setStyleSheet("background: transparent;")
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 0, 10, 0)
        self.cards_layout.setSpacing(0)

        # 上下拉伸空白包围卡片行，内容少时垂直居中，内容多时随滚动区滚动
        self.cards_layout.addStretch()
        self.cards_rows_layout = QVBoxLayout()
        self.cards_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_rows_layout.setSpacing(10)
        self.cards_layout.addLayout(self.cards_rows_layout)
        self.cards_layout.addStretch()

        self.scroll_area.setWidget(self.cards_container)
        self.main_layout.addWidget(self.scroll_area)

    def set_colors(self, colors: list[tuple[int, int, int]], base_index: int | None = None):
        """设置颜色列表并更新显示

        Args:
            colors: RGB颜色列表 [(r, g, b), ...]
            base_index: 基准色索引，仅单色模式传入
        """
        self._clear_row_layouts()
        self._sync_card_count(len(colors))
        if not colors:
            return

        # 使用 calculate_grid_columns 计算列数（与内置色彩/配色管理一致）
        color_count = len(colors)
        columns = calculate_grid_columns(color_count)

        current_row_layout = None
        for i, (card, rgb) in enumerate(zip(self._cards, colors)):
            if i % columns == 0:
                current_row_layout = QHBoxLayout()
                current_row_layout.setContentsMargins(0, 0, 0, 0)
                current_row_layout.setSpacing(10)
                self.cards_rows_layout.addLayout(current_row_layout)
            r, g, b = rgb
            card.set_color(get_color_info(r, g, b))
            card.set_base_marker(i == base_index)
            assert current_row_layout is not None
            current_row_layout.addWidget(card, stretch=1)

    def _sync_card_count(self, count: int):
        """按目标数量增删卡片，已有卡片保持实例不变"""
        while len(self._cards) < count:
            card = ColorCard(len(self._cards))
            card.set_hex_visible(self._hex_visible)
            card.set_color_modes(self._color_modes)
            self._cards.append(card)
        while len(self._cards) > count:
            card = self._cards.pop()
            card.close()
            card.deleteLater()

    def _clear_row_layouts(self):
        """只移除旧的行布局项，不删除复用的卡片"""
        while self.cards_rows_layout.count():
            item = self.cards_rows_layout.takeAt(0)
            row_layout = item.layout()
            if row_layout is not None:
                while row_layout.count():
                    row_layout.takeAt(0)

    def set_hex_visible(self, visible: bool):
        """设置16进制显示"""
        self._hex_visible = visible
        for card in self._cards:
            card.set_hex_visible(visible)

    def set_color_modes(self, modes: list[str]):
        """设置色彩模式"""
        if len(modes) < 2:
            return
        self._color_modes = [modes[0], modes[1]]
        for card in self._cards:
            card.set_color_modes(self._color_modes)

    def get_colors(self) -> list[dict]:
        """获取所有颜色的信息字典列表"""
        colors = []
        for card in self._cards:
            if hasattr(card, '_current_color_info') and card._current_color_info:
                colors.append(card._current_color_info)
        return colors


class GradientGenerationInterface(QWidget):
    """渐变生成界面"""

    favorite_requested = Signal(dict)  # 收藏请求信号
    gradient_mode_requested = Signal(str)  # 模式切换请求，由设置页作为唯一状态源处理

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('gradientGeneration')
        self._config_manager = get_config_manager()
        self._color_space = self._config_manager.get('settings.gradient_color_space', 'lab')
        self._gradient_mode = self._config_manager.get('settings.gradient_mode', 'gradient')
        self._start_color = parse_color_setting(
            self._config_manager.get('settings.gradient_start_color'), DEFAULT_START_COLOR
        )
        self._mid_color = parse_color_setting(
            self._config_manager.get('settings.gradient_mid_color'), DEFAULT_MID_COLOR
        )
        self._end_color = parse_color_setting(
            self._config_manager.get('settings.gradient_end_color'), DEFAULT_END_COLOR
        )
        self._mid_position = normalize_mid_position(
            self._config_manager.get('settings.gradient_mid_position')
        )
        self._mode_steps = normalize_mode_steps(
            self._config_manager.get('settings.gradient_mode_steps')
        )
        self._steps = self._mode_steps.get(self._gradient_mode, DEFAULT_MODE_STEPS['gradient'])
        self._undo_stack: list[tuple[str, str, str, float]] = []
        self._redo_stack: list[tuple[str, str, str, float]] = []
        self._hex_snapshots: dict[str, str] = {}
        self._invalid_hex_inputs: set[GradientHexLineEdit] = set()
        self._updating_hex_input = False

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DEBOUNCE_MS)
        self._save_timer.timeout.connect(self._save_state)

        self.setup_ui()
        self._update_styles()
        self._update_top_height()
        self._apply_gradient_mode_ui()
        qconfig.themeChangedFinished.connect(self._update_styles)
        get_locale_manager().language_changed.connect(self._on_language_changed)

        self._generate_gradient()

    def setup_ui(self):
        """设置界面布局"""
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(20, 20, 20, 20)
        main_layout.setSpacing(15)

        # 创建分割器
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setHandleWidth(0)
        # 隐藏 Mac 上可能显示的分割线
        splitter.setStyleSheet("""
            QSplitter { border: none; background: transparent; }
            QSplitter::handle:vertical { background: transparent; border: none; }
        """)

        # ========== 上半部分：控制区 + 渐变预览区 ==========
        top_widget = QWidget()
        self._top_widget = top_widget
        top_layout = QHBoxLayout(top_widget)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(15)

        # ---- 左侧：控制区 ----
        control_widget = QWidget()
        self._control_widget = control_widget
        control_widget.setMinimumWidth(240)
        control_layout = QVBoxLayout(control_widget)
        self._control_layout = control_layout
        control_layout.setContentsMargins(0, 0, 0, 0)
        control_layout.setSpacing(15)

        # 三个颜色行共享列网格，使圆点、标签与输入框跨行对齐
        color_grid = QGridLayout()
        color_grid.setContentsMargins(0, 0, 0, 0)
        color_grid.setHorizontalSpacing(8)
        color_grid.setVerticalSpacing(15)

        # 起始颜色选择
        self.start_color_dot = ColorDot(self._start_color)
        self.start_color_label = QLabel(tr('gradient_generation.start_color'))
        self.start_color_input = GradientHexLineEdit(self._start_color)
        self.start_color_input.setFixedWidth(105)
        self.start_color_input.focus_handler = lambda: self._on_hex_focus_in('_start_color')
        self.start_color_input.escape_handler = lambda: self._on_hex_escape('_start_color')
        self.start_color_input.textChanged.connect(
            lambda text: self._on_hex_text_changed('_start_color', text)
        )
        self.start_color_input.editingFinished.connect(self._on_start_color_editing_finished)
        self.start_color_dot.clicked.connect(self._open_start_color_picker)
        color_grid.addWidget(self.start_color_dot, 0, 0, Qt.AlignmentFlag.AlignVCenter)
        color_grid.addWidget(self.start_color_label, 0, 1, Qt.AlignmentFlag.AlignVCenter)
        color_grid.addWidget(self.start_color_input, 0, 2, Qt.AlignmentFlag.AlignVCenter)

        # 中间控制色选择（三色模式）
        self.mid_color_dot = ColorDot(self._mid_color)
        self.mid_color_label = QLabel(tr('gradient_generation.mid_color'))
        self.mid_color_input = GradientHexLineEdit(self._mid_color)
        self.mid_color_input.setFixedWidth(105)
        self.mid_color_input.focus_handler = lambda: self._on_hex_focus_in('_mid_color')
        self.mid_color_input.escape_handler = lambda: self._on_hex_escape('_mid_color')
        self.mid_color_input.textChanged.connect(
            lambda text: self._on_hex_text_changed('_mid_color', text)
        )
        self.mid_color_input.editingFinished.connect(self._on_mid_color_editing_finished)
        self.mid_color_dot.clicked.connect(self._open_mid_color_picker)
        color_grid.addWidget(self.mid_color_dot, 1, 0, Qt.AlignmentFlag.AlignVCenter)
        color_grid.addWidget(self.mid_color_label, 1, 1, Qt.AlignmentFlag.AlignVCenter)
        color_grid.addWidget(self.mid_color_input, 1, 2, Qt.AlignmentFlag.AlignVCenter)

        # 结束颜色选择
        self.end_color_dot = ColorDot(self._end_color)
        self.end_color_label = QLabel(tr('gradient_generation.end_color'))
        self.end_color_input = GradientHexLineEdit(self._end_color)
        self.end_color_input.setFixedWidth(105)
        self.end_color_input.focus_handler = lambda: self._on_hex_focus_in('_end_color')
        self.end_color_input.escape_handler = lambda: self._on_hex_escape('_end_color')
        self.end_color_input.textChanged.connect(
            lambda text: self._on_hex_text_changed('_end_color', text)
        )
        self.end_color_input.editingFinished.connect(self._on_end_color_editing_finished)
        self.end_color_dot.clicked.connect(self._open_end_color_picker)
        color_grid.addWidget(self.end_color_dot, 2, 0, Qt.AlignmentFlag.AlignVCenter)
        color_grid.addWidget(self.end_color_label, 2, 1, Qt.AlignmentFlag.AlignVCenter)
        color_grid.addWidget(self.end_color_input, 2, 2, Qt.AlignmentFlag.AlignVCenter)

        for label in (
            self.start_color_label, self.mid_color_label, self.end_color_label
        ):
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        color_rows_layout = QHBoxLayout()
        color_rows_layout.setContentsMargins(0, 0, 0, 0)
        color_rows_layout.setSpacing(0)
        color_rows_layout.addStretch()
        color_rows_layout.addLayout(color_grid)
        color_rows_layout.addStretch()
        control_layout.addLayout(color_rows_layout)

        self._hex_inputs = {
            '_start_color': self.start_color_input,
            '_mid_color': self.mid_color_input,
            '_end_color': self.end_color_input,
        }
        self._color_dots = {
            '_start_color': self.start_color_dot,
            '_mid_color': self.mid_color_dot,
            '_end_color': self.end_color_dot,
        }
        self._color_action_names = {
            '_start_color': 'change_start_color',
            '_mid_color': 'change_mid_color',
            '_end_color': 'change_end_color',
        }

        # 中间色数量控制
        steps_layout = QVBoxLayout()
        steps_header_layout = QHBoxLayout()
        steps_header_layout.setSpacing(8)
        self.steps_label = QLabel(tr('gradient_generation.steps'))
        self.steps_value_label = QLabel(str(self._steps))
        self.steps_value_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        steps_header_layout.addStretch()
        steps_header_layout.addWidget(self.steps_label)
        steps_header_layout.addWidget(self.steps_value_label)
        steps_header_layout.addStretch()
        steps_layout.addLayout(steps_header_layout)

        self.steps_slider = Slider(Qt.Orientation.Horizontal)
        self.steps_slider.setMinimum(1)
        self.steps_slider.setMaximum(10)
        self.steps_slider.setValue(self._steps)
        self.steps_slider.valueChanged.connect(self._on_steps_changed)
        steps_layout.addWidget(self.steps_slider)
        control_layout.addLayout(steps_layout)

        top_layout.addWidget(control_widget, alignment=Qt.AlignmentFlag.AlignBottom)

        # ---- 右侧：渐变预览区 ----
        preview_widget = QWidget()
        preview_layout = QVBoxLayout(preview_widget)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(0)

        self.gradient_preview = GradientPreviewWidget()
        self.gradient_preview.mid_position_changed.connect(self._on_preview_mid_position_changed)
        preview_layout.addWidget(self.gradient_preview)

        # 预览条不设对齐，随固定高度的顶部容器拉伸，避免容器多出的高度变成空白条
        top_layout.addWidget(preview_widget, stretch=1)

        splitter.addWidget(top_widget)

        # ========== 中间：操作按钮区 ==========
        button_widget = QWidget()
        button_layout = QHBoxLayout(button_widget)
        button_layout.setContentsMargins(0, 10, 0, 10)
        button_layout.setSpacing(15)
        button_layout.addStretch()

        self.undo_button = PushButton(FluentIcon.RETURN, tr('gradient_generation.undo'))
        self.undo_button.clicked.connect(self._on_undo_clicked)
        self.undo_button.setEnabled(False)
        button_layout.addWidget(self.undo_button)

        self.redo_button = PushButton(FluentIcon.RIGHT_ARROW, tr('gradient_generation.redo'))
        self.redo_button.clicked.connect(self._on_redo_clicked)
        self.redo_button.setEnabled(False)
        button_layout.addWidget(self.redo_button)

        self.random_button = PushButton(FluentIcon.SYNC, tr('gradient_generation.random'))
        self.random_button.clicked.connect(self._on_random_clicked)
        button_layout.addWidget(self.random_button)

        self.favorite_button = PushButton(FluentIcon.HEART, tr('gradient_generation.favorite'))
        self.favorite_button.clicked.connect(self._on_favorite_clicked)
        button_layout.addWidget(self.favorite_button)

        button_layout.addStretch()

        self.mode_button = ToolButton(FluentIcon.BRUSH)
        self.mode_button.clicked.connect(self._show_mode_menu)
        button_layout.addWidget(self.mode_button)

        self.copy_button = ToolButton(FluentIcon.COPY)
        self.copy_button.clicked.connect(self._show_copy_menu)
        button_layout.addWidget(self.copy_button)
        splitter.addWidget(button_widget)

        # ========== 下半部分：色卡排列区 ==========
        self.card_panel = GradientCardPanel()
        splitter.addWidget(self.card_panel)

        # 设置分割器比例
        splitter.setStretchFactor(0, 0)  # 上半部分（控制区+预览区）
        splitter.setStretchFactor(1, 0)  # 中间按钮
        splitter.setStretchFactor(2, 1)  # 下半部分色卡（获得更多空间）

        main_layout.addWidget(splitter)

    def _update_styles(self):
        """更新样式以适配主题"""
        text_color = get_text_color()
        secondary_text = get_text_color(secondary=True)

        self.start_color_label.setStyleSheet(f"color: {text_color.name()}; font-size: 13px;")
        self.mid_color_label.setStyleSheet(f"color: {text_color.name()}; font-size: 13px;")
        self.end_color_label.setStyleSheet(f"color: {text_color.name()}; font-size: 13px;")
        self.steps_label.setStyleSheet(f"color: {text_color.name()}; font-size: 13px;")
        self.steps_value_label.setStyleSheet(f"color: {secondary_text.name()}; font-size: 13px;")

        self._update_hex_input_style()

    def _update_hex_input_style(self):
        """更新16进制输入框样式，非法边框与聚焦边框复用主题色"""
        primary_color = get_text_color(secondary=False)
        for input_widget in self._hex_inputs.values():
            border_color = (
                get_invalid_input_border_color()
                if input_widget in self._invalid_hex_inputs
                else get_border_color()
            )
            input_widget.setStyleSheet(f"""
                QLineEdit {{
                    font-size: 12px;
                    font-weight: bold;
                    color: {primary_color.name()};
                    background-color: transparent;
                    border: 1px solid {border_color.name()};
                    border-radius: 4px;
                    padding: 4px 8px;
                }}
                QLineEdit:focus {{
                    border: 2px solid {get_accent_color().name()};
                }}
            """)

    def _update_top_height(self):
        """按三色控制区所需高度固定顶部容器，避免切换模式时下方内容跳动

        容器固定后，预览条在容器内拉伸填满，控制区保持底部对齐。
        """
        self._control_widget.ensurePolished()
        self._control_layout.activate()
        height = max(self._control_widget.sizeHint().height(), PREVIEW_MIN_HEIGHT)
        self._top_widget.setFixedHeight(height)

    def _create_mode_menu(self) -> CheckableMenu:
        """构建渐变模式菜单，当前模式带单选标记"""
        menu = CheckableMenu(parent=self)
        mode_keys = (
            ('shade', 'settings.gradient_mode_shade'),
            ('gradient', 'settings.gradient_mode_gradient'),
            ('three_color', 'settings.gradient_mode_three_color'),
        )
        for mode, text_key in mode_keys:
            action = Action(tr(text_key), menu)
            action.setCheckable(True)
            action.setChecked(mode == self._gradient_mode)
            action.triggered.connect(
                lambda checked=False, target=mode: self._request_gradient_mode(target)
            )
            menu.addAction(action)
        menu.closedSignal.connect(menu.deleteLater)
        return menu

    def _show_mode_menu(self):
        """弹出渐变模式菜单（面板只发出切换请求）"""
        menu = self._create_mode_menu()
        menu.exec(self.mode_button.mapToGlobal(QPoint(0, self.mode_button.height())))

    def _request_gradient_mode(self, mode: str):
        """发出模式切换请求，由设置页作为唯一状态源处理"""
        self.gradient_mode_requested.emit(mode)

    def _create_copy_menu(self) -> RoundMenu:
        """构建整组复制菜单，打开时按当前语言生成条目"""
        menu = RoundMenu(parent=self)
        menu.addAction(
            Action(tr('gradient_generation.copy_all'), triggered=self._copy_all_colors)
        )
        menu.addAction(
            Action(tr('gradient_generation.copy_css'), triggered=self._copy_css_gradient)
        )
        menu.closedSignal.connect(menu.deleteLater)
        return menu

    def _show_copy_menu(self):
        """弹出整组复制菜单"""
        menu = self._create_copy_menu()
        menu.exec(self.copy_button.mapToGlobal(QPoint(0, self.copy_button.height())))

    def _current_hex_values(self) -> list[str]:
        """按色卡顺序返回当前全部颜色的大写 HEX 值"""
        return [info['hex'] for info in self.card_panel.get_colors()]

    def _copy_all_colors(self):
        """复制当前全部色值为空格分隔的大写 HEX"""
        hex_values = self._current_hex_values()
        if not hex_values:
            return

        QApplication.clipboard().setText(' '.join(hex_values))
        InfoBar.success(
            title=tr('messages.copy_success.title'),
            content=tr('palette_management.palette_copied', count=len(hex_values)),
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=2000,
            parent=self.window()
        )

    def _copy_css_gradient(self):
        """复制当前全部生成色的 CSS 线性渐变"""
        hex_values = self._current_hex_values()
        if not hex_values:
            return

        QApplication.clipboard().setText(build_css_gradient(hex_values))
        InfoBar.success(
            title=tr('messages.copy_success.title'),
            content=tr('gradient_generation.css_copied'),
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=2000,
            parent=self.window()
        )

    def _on_language_changed(self, language_code):
        """语言切换回调"""
        if self._gradient_mode == 'shade':
            self.start_color_label.setText(tr('gradient_generation.base_color'))
            self.steps_label.setText(tr('gradient_generation.shade_count'))
        else:
            self.start_color_label.setText(tr('gradient_generation.start_color'))
            self.steps_label.setText(tr('gradient_generation.steps'))
        self.mid_color_label.setText(tr('gradient_generation.mid_color'))
        self.end_color_label.setText(tr('gradient_generation.end_color'))
        self.undo_button.setText(tr('gradient_generation.undo'))
        self.redo_button.setText(tr('gradient_generation.redo'))
        self.random_button.setText(tr('gradient_generation.random'))
        self.favorite_button.setText(tr('gradient_generation.favorite'))

    def _format_hex_input(self, text: str, input_widget: QLineEdit):
        """格式化HEX颜色输入（自动转大写、确保#前缀、限制长度）"""
        if not text:
            return

        upper_text = text.upper()
        valid_chars = '#0123456789ABCDEF'
        filtered_text = ''.join(c for c in upper_text if c in valid_chars)

        if not filtered_text.startswith('#'):
            filtered_text = '#' + filtered_text

        if len(filtered_text) > 7:
            filtered_text = filtered_text[:7]

        if text != filtered_text:
            cursor_pos = input_widget.cursorPosition()
            input_widget.setText(filtered_text)
            new_pos = min(len(filtered_text), cursor_pos + (1 if not text.startswith('#') else 0))
            input_widget.setCursorPosition(new_pos)

    def _on_hex_focus_in(self, color_attr: str):
        """记录输入框获得焦点时的颜色快照"""
        self._hex_snapshots[color_attr] = getattr(self, color_attr)

    def _on_hex_text_changed(self, color_attr: str, text: str):
        """格式化输入，完整 6 位 HEX 时即时预览（不写提交日志）"""
        if self._updating_hex_input:
            return
        input_widget = self._hex_inputs[color_attr]
        self._format_hex_input(text, input_widget)
        normalized = input_widget.text()
        if len(normalized) != 7:
            return
        parsed = parse_hex_input(normalized)
        if parsed is None or parsed == getattr(self, color_attr):
            return
        self._apply_color(color_attr, parsed, clear_undo=True, update_text=False)

    def _set_hex_text(self, color_attr: str, text: str):
        """程序化写入 HEX 文本，避免触发即时预览并刷新聚焦快照"""
        input_widget = self._hex_inputs[color_attr]
        self._updating_hex_input = True
        try:
            input_widget.setText(text)
        finally:
            self._updating_hex_input = False
        if input_widget.hasFocus():
            self._hex_snapshots[color_attr] = text

    def _apply_color(self, color_attr: str, hex_color: str, *,
                     clear_undo: bool = True, update_text: bool = True) -> bool:
        """应用颜色并刷新圆点、输入框、预览条与色卡

        Returns:
            bool: 颜色是否发生变化
        """
        if getattr(self, color_attr) == hex_color:
            return False
        setattr(self, color_attr, hex_color)
        self._color_dots[color_attr].set_color(hex_color)
        if update_text:
            self._set_hex_text(color_attr, hex_color)
        self._generate_gradient()
        if clear_undo:
            self._clear_history()
        self._mark_dirty()
        return True

    def _on_start_color_editing_finished(self):
        """起始颜色编辑完成处理"""
        self._commit_hex_color('_start_color')

    def _on_mid_color_editing_finished(self):
        """中间色编辑完成处理"""
        self._commit_hex_color('_mid_color')

    def _on_end_color_editing_finished(self):
        """结束颜色编辑完成处理"""
        self._commit_hex_color('_end_color')

    def _commit_hex_color(self, color_attr: str):
        """回车或失焦提交 HEX，3 位输入在此展开，非法时恢复快照并提示"""
        input_widget = self._hex_inputs[color_attr]
        snapshot = self._hex_snapshots.get(color_attr, getattr(self, color_attr))
        parsed = parse_hex_input(input_widget.text())
        if parsed is None:
            self._restore_hex_snapshot(color_attr)
            self._flash_invalid_hex_input(color_attr)
            return
        if parsed != getattr(self, color_attr):
            self._apply_color(color_attr, parsed, clear_undo=True, update_text=False)
        if parsed != snapshot:
            log_user_action(self._color_action_names[color_attr], {"color": parsed})
        self._set_hex_text(color_attr, parsed)

    def _restore_hex_snapshot(self, color_attr: str):
        """恢复到进入输入框前的颜色，并写回规范 HEX 文本"""
        snapshot = self._hex_snapshots.get(color_attr)
        if snapshot is not None and snapshot != getattr(self, color_attr):
            self._apply_color(color_attr, snapshot, clear_undo=False)
        self._set_hex_text(color_attr, getattr(self, color_attr))

    def _on_hex_escape(self, color_attr: str):
        """Esc 取消本次 HEX 编辑"""
        self._restore_hex_snapshot(color_attr)

    def _flash_invalid_hex_input(self, color_attr: str):
        """非法 HEX 红框闪烁并显示提示"""
        input_widget = self._hex_inputs[color_attr]
        self._invalid_hex_inputs.add(input_widget)
        self._update_hex_input_style()
        QTimer.singleShot(
            HEX_INVALID_FLASH_MS,
            lambda widget=input_widget: self._clear_invalid_hex_input(widget),
        )
        InfoBar.warning(
            title=tr('palette_tuning.hex_invalid_title'),
            content=tr('palette_tuning.hex_invalid'),
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=INFOBAR_DURATION_MS,
            parent=self.window(),
        )

    def _clear_invalid_hex_input(self, input_widget: GradientHexLineEdit):
        """非法 HEX 红框闪烁结束"""
        if input_widget in self._invalid_hex_inputs:
            self._invalid_hex_inputs.discard(input_widget)
            self._update_hex_input_style()

    def _commit_pending_hex_input(self):
        """执行随机或撤销前先提交焦点中的 HEX 输入"""
        focus_widget = self.window().focusWidget()
        if isinstance(focus_widget, GradientHexLineEdit) and self.isAncestorOf(focus_widget):
            focus_widget.clearFocus()

    def _open_color_picker_for(self, current_color: str, color_attr: str, action_name: str):
        """打开颜色选择器并处理选择结果"""
        from dialogs import ColorPickerDialog
        from PySide6.QtWidgets import QDialog

        r, g, b = self._hex_to_rgb(current_color)
        dialog = ColorPickerDialog((r, g, b), self.window())

        if dialog.exec() == QDialog.DialogCode.Accepted:
            color_info = dialog.get_color_info()
            if color_info:
                hex_color = color_info.get('hex', '')
                self._apply_color(color_attr, hex_color, clear_undo=True)
                log_user_action(action_name, {"color": hex_color, "source": "color_picker"})

    def _open_start_color_picker(self):
        """打开起始颜色选择器"""
        self._open_color_picker_for(self._start_color, '_start_color', 'change_start_color')

    def _open_mid_color_picker(self):
        """打开中间色选择器"""
        self._open_color_picker_for(self._mid_color, '_mid_color', 'change_mid_color')

    def _open_end_color_picker(self):
        """打开结束颜色选择器"""
        self._open_color_picker_for(self._end_color, '_end_color', 'change_end_color')

    def _hex_to_rgb(self, hex_color: str) -> tuple:
        """HEX颜色转换为RGB

        Args:
            hex_color: HEX颜色值，如"#FF5733"

        Returns:
            tuple: RGB元组 (r, g, b)
        """
        hex_color = hex_color.lstrip('#')
        return tuple(int(hex_color[i:i+2], 16) for i in (0, 2, 4))

    def _on_steps_changed(self, value: int):
        """中间色数量改变"""
        self._steps = value
        self._mode_steps[self._gradient_mode] = value
        self.steps_value_label.setText(str(value))
        log_user_action("change_steps", {"steps": value})
        self._generate_gradient()
        self._clear_history()
        self._mark_dirty()

    def _on_preview_mid_position_changed(self, position: float):
        """渐变预览条拖拽中间色位置改变"""
        self._mid_position = position
        log_user_action("change_mid_position", {"position": round(position * 100)})
        self._generate_gradient()
        self._clear_history()
        self._mark_dirty()

    def _generate_gradient(self):
        """生成渐变色"""
        try:
            base_index = None
            if self._gradient_mode == 'shade':
                colors = generate_lightness_shades(self._start_color, self._steps, self._color_space)
                self._current_colors = colors
                self.gradient_preview.set_colors(colors)
                base_index = self._find_base_color_index(colors, self._start_color)
            elif self._gradient_mode == 'three_color':
                colors = generate_three_color_gradient(
                    self._start_color,
                    self._mid_color,
                    self._end_color,
                    self._mid_position,
                    self._steps,
                    self._color_space
                )
                self._current_colors = colors
                self.gradient_preview.set_colors(colors, mid_position=self._mid_position)
            else:
                colors = generate_gradient(
                    self._start_color,
                    self._end_color,
                    self._steps,
                    self._color_space
                )
                self._current_colors = colors
                self.gradient_preview.set_colors(colors)
            self.card_panel.set_colors(colors, base_index=base_index)
            logger.debug(f"生成渐变成功: mode={self._gradient_mode}, start={self._start_color}, steps={self._steps}")
        except (ValueError, TypeError) as e:
            logger.error(f"生成渐变失败: mode={self._gradient_mode}, error={e}", exc_info=True)

    def _find_base_color_index(self, colors: list[tuple[int, int, int]], base_hex: str) -> int:
        """查找基准色 RGB 在生成色列表中的位置"""
        return colors.index(self._hex_to_rgb(base_hex))

    def _mark_dirty(self):
        """标记面板状态已变更，启动防抖保存"""
        self._save_timer.start()

    def _save_state(self):
        """将颜色、位置与各模式数量写入配置并落盘"""
        self._config_manager.set('settings.gradient_start_color', self._start_color)
        self._config_manager.set('settings.gradient_mid_color', self._mid_color)
        self._config_manager.set('settings.gradient_end_color', self._end_color)
        self._config_manager.set('settings.gradient_mid_position', self._mid_position)
        self._config_manager.set('settings.gradient_mode_steps', dict(self._mode_steps))
        self._config_manager.save()

    def flush_save(self):
        """立即落盘（窗口关闭时调用）"""
        self._save_timer.stop()
        self._save_state()

    def _snapshot_state(self) -> tuple[str, str, str, float]:
        """随机前保存起止色、中间色与中间色位置"""
        return self._start_color, self._mid_color, self._end_color, self._mid_position

    def _update_history_buttons(self):
        """按撤销与重做栈是否为空更新按钮可用状态"""
        self.undo_button.setEnabled(bool(self._undo_stack))
        self.redo_button.setEnabled(bool(self._redo_stack))

    def _clear_history(self):
        """清空随机撤销与重做历史并禁用对应按钮"""
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._update_history_buttons()

    def _on_random_clicked(self):
        """随机按钮点击"""
        self._commit_pending_hex_input()
        self._undo_stack.append(self._snapshot_state())
        self._redo_stack.clear()
        base_index = None
        if self._gradient_mode == 'shade':
            base_hex, colors = generate_random_lightness_shade(self._steps, self._color_space)
            self._start_color = base_hex
            self.start_color_dot.set_color(base_hex)
            self._set_hex_text('_start_color', base_hex)
            self._current_colors = colors
            self.gradient_preview.set_colors(colors)
            base_index = self._find_base_color_index(colors, base_hex)
            log_user_action("random_lightness_shade", {"base": base_hex, "count": self._steps})
        elif self._gradient_mode == 'three_color':
            start_hex, mid_hex, end_hex, mid_position, colors = (
                generate_random_three_color_gradient(
                    self._steps, self._color_space
                )
            )
            self._start_color = start_hex
            self._mid_color = mid_hex
            self._end_color = end_hex
            self._mid_position = mid_position
            self.start_color_dot.set_color(start_hex)
            self.mid_color_dot.set_color(mid_hex)
            self.end_color_dot.set_color(end_hex)
            self._set_hex_text('_start_color', start_hex)
            self._set_hex_text('_mid_color', mid_hex)
            self._set_hex_text('_end_color', end_hex)
            self._current_colors = colors
            self.gradient_preview.set_colors(colors, mid_position=mid_position)
            log_user_action("random_three_color_gradient", {
                "start": start_hex, "mid": mid_hex, "end": end_hex,
                "position": mid_position, "steps": self._steps
            })
        else:
            start_hex, end_hex, colors = generate_random_gradient(self._steps, self._color_space)
            self._start_color = start_hex
            self._end_color = end_hex
            self.start_color_dot.set_color(start_hex)
            self.end_color_dot.set_color(end_hex)
            self._set_hex_text('_start_color', start_hex)
            self._set_hex_text('_end_color', end_hex)
            self._current_colors = colors
            self.gradient_preview.set_colors(colors)
            log_user_action("random_gradient", {
                "start": start_hex, "end": end_hex, "steps": self._steps
            })

        self.card_panel.set_colors(colors, base_index=base_index)
        self._update_history_buttons()
        self._mark_dirty()

    def _restore_snapshot(self, snapshot: tuple[str, str, str, float]):
        """恢复随机前保存的起止色、中间色与中间色位置"""
        start_hex, mid_hex, end_hex, mid_position = snapshot
        self._start_color = start_hex
        self._mid_color = mid_hex
        self._end_color = end_hex
        self._mid_position = mid_position
        for color_attr, color in (
            ('_start_color', start_hex),
            ('_mid_color', mid_hex),
            ('_end_color', end_hex),
        ):
            self._color_dots[color_attr].set_color(color)
            self._set_hex_text(color_attr, color)
        self._generate_gradient()
        self._mark_dirty()
        self._update_history_buttons()

    def _on_undo_clicked(self):
        """撤销上一次随机，恢复起止色、中间色与中间色位置"""
        self._commit_pending_hex_input()
        if not self._undo_stack:
            self._update_history_buttons()
            return
        self._redo_stack.append(self._snapshot_state())
        snapshot = self._undo_stack.pop()
        self._restore_snapshot(snapshot)
        start_hex, mid_hex, end_hex, mid_position = snapshot
        log_user_action("undo_gradient", {
            "start": start_hex, "mid": mid_hex, "end": end_hex, "position": mid_position
        })

    def _on_redo_clicked(self):
        """重做上一次被撤销的随机，恢复其起止色、中间色与中间色位置"""
        self._commit_pending_hex_input()
        if not self._redo_stack:
            self._update_history_buttons()
            return
        self._undo_stack.append(self._snapshot_state())
        snapshot = self._redo_stack.pop()
        self._restore_snapshot(snapshot)
        start_hex, mid_hex, end_hex, mid_position = snapshot
        log_user_action("redo_gradient", {
            "start": start_hex, "mid": mid_hex, "end": end_hex, "position": mid_position
        })

    def _on_favorite_clicked(self):
        """收藏按钮点击"""
        colors = self.card_panel.get_colors()
        if not colors:
            InfoBar.warning(
                title=tr('messages.no_colors.title'),
                content=tr('messages.no_colors.content'),
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=2000,
                parent=self.window()
            )
            logger.warning("收藏失败: 没有可收藏的颜色")
            return

        # 复制颜色数据，避免引用问题（与P0修复一致）
        colors = [color.copy() for color in colors]

        # 获取当前收藏数量，生成默认名称（与其他面板一致）
        favorites_count = len(self._config_manager.get_favorites())
        default_name = f"配色 {favorites_count + 1}"

        # 创建收藏数据（参考 preset_color 的格式）
        favorite_data = {
            "id": str(uuid.uuid4()),
            "name": default_name,
            "colors": colors,
            "created_at": datetime.now().isoformat(),
            "source": "gradient_generation"
        }

        # 打开编辑对话框
        from dialogs import EditPaletteDialog
        dialog = EditPaletteDialog(
            default_name=default_name,
            palette_data=favorite_data,
            parent=self
        )

        if dialog.exec() == QDialog.DialogCode.Accepted:
            # 获取编辑后的数据
            edited_data = dialog.get_palette_data()
            if edited_data:
                # 发射信号让主窗口处理
                self.favorite_requested.emit(edited_data)
                log_user_action("favorite_gradient", {"name": edited_data.get("name"), "color_count": len(colors)})

                # 显示成功提示
                InfoBar.success(
                    title=tr('gradient_generation.favorite_success.title'),
                    content=tr('gradient_generation.favorite_success.content'),
                    orient=Qt.Orientation.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP,
                    duration=2000,
                    parent=self.window()
                )

    def set_color_space(self, color_space: str):
        """设置颜色空间（设置页的下游同步入口，动作日志由设置页记录）

        Args:
            color_space: 'rgb', 'hsb', 'hsl' 或 'lab'
        """
        if color_space == self._color_space:
            return
        self._color_space = color_space
        self._generate_gradient()
        self._clear_history()

    def set_gradient_mode(self, mode: str):
        """设置渐变模式（设置页的下游同步入口，动作日志由设置页记录）

        应用模式前读取设置页写入的最终色彩空间，使自动 RGB↔HSB 调整
        与模式切换合并为一次生成。

        Args:
            mode: 'gradient', 'three_color' 或 'shade'
        """
        self._color_space = self._config_manager.get('settings.gradient_color_space', 'lab')
        self._gradient_mode = mode
        self._apply_gradient_mode_ui()
        self._generate_gradient()
        self._clear_history()
        self._mark_dirty()

    def _apply_gradient_mode_ui(self):
        """根据当前渐变模式更新UI，滑块恢复该模式记忆的数量"""
        is_shade = self._gradient_mode == 'shade'
        is_three_color = self._gradient_mode == 'three_color'

        for widget in (
            self.end_color_dot, self.end_color_label, self.end_color_input
        ):
            widget.setVisible(not is_shade)
        for widget in (
            self.mid_color_dot, self.mid_color_label, self.mid_color_input
        ):
            widget.setVisible(is_three_color)

        if is_shade:
            self.start_color_label.setText(tr('gradient_generation.base_color'))
            self.steps_label.setText(tr('gradient_generation.shade_count'))
        else:
            self.start_color_label.setText(tr('gradient_generation.start_color'))
            self.steps_label.setText(tr('gradient_generation.steps'))

        min_steps, max_steps = MODE_STEPS_RANGES.get(self._gradient_mode, (1, 10))
        steps = self._mode_steps.get(self._gradient_mode, DEFAULT_MODE_STEPS['gradient'])

        # 修改范围与数值期间只断开会写回记忆数量的槽，保留 Slider 内部
        # valueChanged 到握把定位的连接，否则握把会停在上一个模式的位置
        self.steps_slider.valueChanged.disconnect(self._on_steps_changed)
        try:
            self.steps_slider.setMinimum(min_steps)
            self.steps_slider.setMaximum(max_steps)
            # 同值换范围时 setValue 不发 valueChanged，握把不会重定位；
            # 先落到范围内另一个值，再设回目标值
            nudge = min_steps if steps != min_steps else max_steps
            self.steps_slider.setValue(nudge)
            self.steps_slider.setValue(steps)
        finally:
            self.steps_slider.valueChanged.connect(self._on_steps_changed)
        self._steps = steps
        self.steps_value_label.setText(str(steps))

    def set_hex_visible(self, visible: bool):
        """设置16进制显示"""
        self.card_panel.set_hex_visible(visible)

    def set_color_modes(self, modes: list[str]):
        """设置色彩模式"""
        self.card_panel.set_color_modes(modes)
