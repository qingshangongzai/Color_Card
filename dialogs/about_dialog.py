# 标准库导入
from pathlib import Path

# 第三方库导入
from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QFontMetrics
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CaptionLabel, PushButton, getFont, qconfig

# 项目模块导入
from dialogs.base_frameless_dialog import BaseFramelessDialog
from utils import get_base_path, load_icon_universal, tr
from utils.theme_colors import (
    get_accent_color,
    get_quiet_button_bg_color,
    get_quiet_button_hover_bg_color,
    get_quiet_button_pressed_bg_color,
    get_secondary_text_color,
    get_text_color,
)
from version import version_manager

# 中日韩文字范围，用于开发信息标签的两端对齐
_CJK_RANGES = (
    (0x3040, 0x30FF),
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
)


def _is_cjk_char(char: str) -> bool:
    """判断字符是否属于中日韩文字"""
    code = ord(char)
    return any(start <= code <= end for start, end in _CJK_RANGES)


def _split_label_units(text: str) -> list[str]:
    """拆分标签：中文按字拆分，拉丁词整体保留"""
    units: list[str] = []
    latin = ''
    for char in text:
        if char == ' ':
            if latin:
                units.append(latin)
                latin = ''
        elif char.isascii() and char.isalnum():
            latin += char
        else:
            if latin:
                units.append(latin)
                latin = ''
            units.append(char)
    if latin:
        units.append(latin)
    return units


def _justify_label_text(text: str, target_width: int, metrics: QFontMetrics) -> str:
    """在字间补空格，使标签宽度接近目标宽度（两端对齐）"""
    units = _split_label_units(text)
    if len(units) < 2 or not any(_is_cjk_char(unit[0]) for unit in units):
        return text

    separators = []
    width = 0
    for index, unit in enumerate(units):
        width += metrics.horizontalAdvance(unit)
        if index < len(units) - 1:
            next_unit = units[index + 1]
            need_space = (
                (unit.isascii() and _is_cjk_char(next_unit[0]))
                or (_is_cjk_char(unit[0]) and next_unit.isascii())
            )
            separator = ' ' if need_space else ''
            separators.append(separator)
            width += metrics.horizontalAdvance(separator)

    extra = target_width - width
    space_width = metrics.horizontalAdvance(' ')
    if extra <= 0 or space_width <= 0:
        return ''.join(unit + sep for unit, sep in zip(units, separators)) + units[-1]

    count = round(extra / space_width)
    base, remainder = divmod(count, len(separators))
    parts = []
    for index, unit in enumerate(units):
        parts.append(unit)
        if index < len(separators):
            padding = base + (1 if index < remainder else 0)
            parts.append(separators[index] + ' ' * padding)
    return ''.join(parts)


class AboutDialog(BaseFramelessDialog):
    """关于对话框

    展示应用标识、版本、标语、开发信息、致谢、相关链接和版权声明。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr('dialogs.about.title'))
        self.setFixedWidth(640)

        # 设置窗口图标
        self.setWindowIcon(load_icon_universal())

        # 设置自定义标题栏
        self._setup_title_bar()

        # 设置界面
        self.setup_ui()

        # 初始化样式
        self._update_styles()

        # 按实际内容高度收缩窗口，额外留出一段操作区间距
        self.setFixedHeight(self.layout().sizeHint().height() + 24)

        # 监听主题变化
        self._theme_connection = qconfig.themeChangedFinished.connect(
            self._update_styles
        )

        # 样式准备好后允许显示
        self._enable_show()

    def setup_ui(self):
        """设置界面布局"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 40, 20, 20)
        layout.setSpacing(0)

        self._create_header(layout)
        self._create_dev_info(layout)
        self._create_thanks(layout)

        layout.addStretch(1)

        self._create_buttons(layout)
        layout.addSpacing(16)
        self._create_copyright(layout)

    def _create_header(self, layout):
        """创建应用标识、名称、版本与标语"""
        self.logo_label = QLabel()
        self.logo_label.setFixedSize(96, 96)
        self.logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        ratio = self.devicePixelRatio()
        icon = load_icon_universal()
        target_size = int(96 * ratio)
        pixmap = icon.pixmap(icon.actualSize(QSize(target_size, target_size)))
        if not pixmap.isNull():
            pixmap = pixmap.scaled(
                target_size, target_size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            )
            pixmap.setDevicePixelRatio(ratio)
            self.logo_label.setPixmap(pixmap)

        layout.addWidget(self.logo_label, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(6)

        self.name_label = QLabel(tr('app.name'))
        self.name_label.setFont(getFont(24, QFont.Weight.DemiBold))
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.name_label)
        layout.addSpacing(6)

        self.version_label = QLabel(version_manager.get_display_version())
        self.version_label.setFont(getFont(12))
        self.version_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.version_label)
        layout.addSpacing(6)

        self.tagline_label = QLabel(tr('dialogs.about.tagline'))
        self.tagline_label.setFont(getFont(15))
        self.tagline_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.tagline_label.setFixedWidth(600)
        self.tagline_label.setWordWrap(True)
        layout.addWidget(self.tagline_label, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(24)

    def _create_dev_info(self, layout):
        """创建开发信息列表"""
        self._dev_labels = []
        self._dev_values = []
        self._email = version_manager.get_app_info()['email']

        rows = (
            (tr('dialogs.about.developer'), '青山公仔'),
            (tr('dialogs.about.ai_assist'), 'Trae · Qoder · Kimi'),
            (tr('dialogs.about.logo_design'), 'Deepseek · 智谱轻言 · 青山公仔'),
        )

        container = QWidget()
        grid = QGridLayout(container)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)

        dev_font = getFont(13)
        for row, (label_text, value_text) in enumerate(rows):
            label = QLabel(label_text)
            label.setFont(dev_font)
            label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            value = QLabel(value_text)
            value.setFont(dev_font)
            value.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(label, row, 0)
            grid.addWidget(value, row, 1)
            self._dev_labels.append(label)
            self._dev_values.append(value)

        email_label = QLabel(tr('dialogs.about.contact'))
        email_label.setFont(dev_font)
        email_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.email_link = QLabel()
        self.email_link.setFont(dev_font)
        self.email_link.setTextFormat(Qt.TextFormat.RichText)
        self.email_link.setOpenExternalLinks(True)
        self.email_link.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.email_link.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(email_label, len(rows), 0)
        grid.addWidget(self.email_link, len(rows), 1)
        self._dev_labels.append(email_label)

        metrics = QFontMetrics(dev_font)
        target_width = max(
            metrics.horizontalAdvance(label.text()) for label in self._dev_labels
        )
        for label in self._dev_labels:
            label.setText(_justify_label_text(label.text(), target_width, metrics))

        container.setMaximumWidth(460)
        container.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)

        container_layout = QHBoxLayout()
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.addStretch(1)
        container_layout.addWidget(container)
        container_layout.addStretch(1)
        layout.addLayout(container_layout)
        layout.addSpacing(16)

    def _create_thanks(self, layout):
        """创建致谢文案"""
        self.thanks_label = QLabel(tr('dialogs.about.thanks'))
        self.thanks_label.setFont(getFont(12))
        self.thanks_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thanks_label.setFixedWidth(600)
        self.thanks_label.setWordWrap(True)
        layout.addWidget(self.thanks_label, 0, Qt.AlignmentFlag.AlignHCenter)

    def _create_buttons(self, layout):
        """创建按钮区域：资源链接与文档法务各一行"""
        self.website_button = self._create_button(
            tr('dialogs.about.website'),
            lambda: self._open_url("https://color-card.hxiaostudio.cn")
        )
        self.homepage_button = self._create_button(
            tr('dialogs.about.homepage'),
            lambda: self._open_url("https://space.bilibili.com/1232406878")
        )
        self.project_button = self._create_button(
            tr('dialogs.about.project'),
            lambda: self._open_url("https://gitee.com/HxiaoStudio/Color_Card")
        )
        self.tutorial_button = self._create_button(
            tr('dialogs.about.tutorial'),
            lambda: self._open_url("https://www.bilibili.com/video/BV1vpckzhEH8/")
        )
        self.license_button = self._create_button(
            tr('dialogs.about.license'),
            self._open_license_file
        )
        self.agreement_button = self._create_button(
            tr('dialogs.about.agreement'),
            self._open_agreement_file
        )

        self._buttons = (
            self.website_button,
            self.homepage_button,
            self.project_button,
            self.tutorial_button,
            self.license_button,
            self.agreement_button,
        )

        self._add_button_row(layout, (
            self.website_button,
            self.homepage_button,
            self.project_button,
        ))
        layout.addSpacing(12)
        self._add_button_row(layout, (
            self.tutorial_button,
            self.license_button,
            self.agreement_button,
        ))

    @staticmethod
    def _create_button(text, slot):
        """创建统一样式的链接按钮"""
        button = PushButton(text)
        button.setMinimumWidth(90)
        button.setFixedHeight(32)
        button.clicked.connect(slot)
        return button

    @staticmethod
    def _add_button_row(layout, buttons):
        """添加一行居中的按钮"""
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        row.addStretch(1)
        for button in buttons:
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)

    def _create_copyright(self, layout):
        """创建版权信息"""
        app_info = version_manager.get_app_info()

        self.copyright_label = CaptionLabel(
            f"{tr('dialogs.about.copyright')} {app_info['copyright']}"
        )
        self.copyright_label.setFont(getFont(12))
        self.copyright_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.copyright_label)

    def _update_styles(self):
        """更新样式以适配主题"""
        super()._update_styles()

        primary = get_text_color().name()
        secondary = get_secondary_text_color().name()
        accent = get_accent_color().name()

        self.name_label.setStyleSheet(f"color: {primary};")

        secondary_labels = (
            self.version_label,
            self.tagline_label,
            *self._dev_labels,
            self.thanks_label,
            self.copyright_label,
        )
        for label in secondary_labels:
            label.setStyleSheet(f"color: {secondary};")

        for value in self._dev_values:
            value.setStyleSheet(f"color: {primary};")

        self.email_link.setText(
            f'<a href="mailto:{self._email}" style="color: {accent}; '
            f'text-decoration: none;">{self._email}</a>'
        )

        button_style = self._button_stylesheet()
        for button in self._buttons:
            button.setStyleSheet(button_style)

    def _button_stylesheet(self) -> str:
        """关于页的去线留白胶囊按钮样式"""
        bg = get_quiet_button_bg_color()
        hover = get_quiet_button_hover_bg_color()
        pressed = get_quiet_button_pressed_bg_color()
        text = get_secondary_text_color()
        text_hover = get_text_color()
        accent = get_accent_color()
        return f"""
            PushButton {{
                background-color: rgba({bg.red()}, {bg.green()}, {bg.blue()}, {bg.alpha()});
                border: 1px solid transparent;
                border-radius: 16px;
                color: {text.name()};
                font-size: 13px;
                font-weight: 500;
                padding: 0 16px;
            }}
            PushButton:hover {{
                background-color: {hover.name()};
                color: {text_hover.name()};
            }}
            PushButton:pressed {{
                background-color: {pressed.name()};
            }}
            PushButton:focus {{
                border: 1px solid {accent.name()};
            }}
        """

    def _open_url(self, url):
        """打开URL链接

        Args:
            url: 要打开的URL地址
        """
        QDesktopServices.openUrl(QUrl(url))

    def _open_file_or_url(self, filename: str, fallback_url: str) -> None:
        """打开本地文件，不存在则打开URL

        Args:
            filename: 文件名（位于 file/ 目录下）
            fallback_url: 文件不存在时的备用URL
        """
        file_path = Path(get_base_path()) / "file" / filename

        if file_path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(file_path.absolute())))
        else:
            self._open_url(fallback_url)

    def _open_license_file(self) -> None:
        """打开开源许可文件"""
        self._open_file_or_url("LICENSE.html", "https://gitee.com/HxiaoStudio/Color_Card")

    def _open_agreement_file(self) -> None:
        """打开用户协议文件"""
        self._open_file_or_url("UserAgreement.html", "https://gitee.com/HxiaoStudio/Color_Card")

    def closeEvent(self, event):
        """关闭事件"""
        super().closeEvent(event)  # 基类处理信号断开

    def contextMenuEvent(self, event):
        """屏蔽原生右键菜单"""
        event.ignore()
