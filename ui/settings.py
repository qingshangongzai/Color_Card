# 标准库导入
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QVBoxLayout, QWidget
)
from qfluentwidgets import (
    ComboBox,
    FluentIcon,
    PushSettingCard,
    ScrollArea,
    ScrollBarHandleDisplayMode,
    SettingCard,
    SettingCardGroup,
    SubtitleLabel,
    SwitchButton,
    qconfig,
)
# 项目模块导入
from core import get_config_manager
from core.config import CLOSE_ACTION_ASK, CLOSE_ACTION_QUIT, CLOSE_ACTION_TRAY
from core.logger import get_logger, log_user_action
from utils import tr, get_supported_languages, set_language, get_locale_manager
from utils.theme_colors import get_title_color
from dialogs import AboutDialog
from core.update_service import UpdateService
from version import version_manager

logger = get_logger("settings")


AVAILABLE_COLOR_MODES = ['HSB', 'LAB', 'HSL', 'CMYK', 'RGB']


class SettingsInterface(QWidget):
    """设置界面"""

    language_changed = Signal(str)
    hex_display_changed = Signal(bool)
    color_modes_changed = Signal(list)
    color_sample_count_changed = Signal(int)
    luminance_sample_count_changed = Signal(int)
    histogram_scaling_mode_changed = Signal(str)
    luminance_histogram_style_changed = Signal(str)
    color_wheel_mode_changed = Signal(str)
    histogram_mode_changed = Signal(str)
    saturation_threshold_changed = Signal(int)
    brightness_threshold_changed = Signal(int)
    color_wheel_labels_visible_changed = Signal(bool)
    gradient_color_space_changed = Signal(str)
    gradient_mode_changed = Signal(str)
    luminance_default_grayscale_changed = Signal(bool)
    histogram_sampling_mode_changed = Signal(str)
    color_picker_mode_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('settings')
        self._config_manager = get_config_manager()
        self._hex_visible = self._config_manager.get('settings.hex_visible', True)
        self._color_modes = self._config_manager.get('settings.color_modes', ['HSB', 'LAB'])
        self._color_sample_count = self._config_manager.get('settings.color_sample_count', 5)
        self._luminance_sample_count = self._config_manager.get('settings.luminance_sample_count', 5)
        self._histogram_scaling_mode = self._config_manager.get('settings.histogram_scaling_mode', 'linear')
        self._luminance_histogram_style = self._config_manager.get('settings.luminance_histogram_style', 'line')
        self._color_wheel_mode = self._config_manager.get('settings.color_wheel_mode', 'RGB')
        self._histogram_mode = self._config_manager.get('settings.histogram_mode', 'hue')
        self._saturation_threshold = self._config_manager.get('settings.saturation_threshold', 70)
        self._brightness_threshold = self._config_manager.get('settings.brightness_threshold', 70)
        self._color_wheel_labels_visible = self._config_manager.get('settings.color_wheel_labels_visible', True)
        self._gradient_color_space = self._config_manager.get('settings.gradient_color_space', 'lab')
        self._gradient_mode = self._config_manager.get('settings.gradient_mode', 'gradient')
        self._gradient_color_space_rgb_suspended = self._config_manager.get(
            'settings.gradient_color_space_rgb_suspended', False
        )
        self._luminance_default_grayscale = self._config_manager.get('settings.luminance_default_grayscale', False)
        self._histogram_sampling_mode = self._config_manager.get('settings.histogram_sampling_mode', 'fast')
        self._dominant_color_algorithm = self._config_manager.get('settings.dominant_color_algorithm', 'mmcq')
        self._color_picker_mode = self._config_manager.get('settings.color_picker_mode', 'original')
        self._auto_check_update = self._config_manager.get('settings.auto_check_update', True)
        self._close_action = self._config_manager.get('settings.close_action', CLOSE_ACTION_ASK)
        self._language = self._config_manager.get('settings.language', 'HY_JT')
        self._update_service = UpdateService()
        self._normalize_gradient_color_space_suspension()
        self.setup_ui()
        self._update_styles()
        self._update_color_space_availability(self._gradient_mode)
        qconfig.themeChangedFinished.connect(self._update_styles)
        get_locale_manager().language_changed.connect(self._on_language_changed)

    def setup_ui(self):
        """设置界面布局"""
        self.scroll_area = ScrollArea(self)
        self.scroll_area.scrollDelagate.vScrollBar.setHandleDisplayMode(ScrollBarHandleDisplayMode.ON_HOVER)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setStyleSheet("""
            ScrollArea {
                background-color: transparent;
                border: none;
            }
            ScrollArea > QWidget > QWidget {
                background-color: transparent;
            }
        """)

        self.content_widget = QWidget()
        self.content_widget.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(self.content_widget)
        layout.setContentsMargins(36, 36, 36, 36)
        layout.setSpacing(20)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.title_label = SubtitleLabel(tr('settings.title'))
        layout.addWidget(self.title_label)

        # 通用设置分组（页面语言 + 关闭窗口时的动作）
        self.general_group = SettingCardGroup(tr('settings.general'), self.content_widget)

        self.language_card = self._create_language_card()
        self.general_group.addSettingCard(self.language_card)

        self.close_action_card = self._create_close_action_card()
        self.general_group.addSettingCard(self.close_action_card)

        layout.addWidget(self.general_group)

        self.card_display_group = SettingCardGroup(tr('settings.card_display'), self.content_widget)

        self.hex_display_card = self._create_switch_card(
            FluentIcon.TAG,
            tr('settings.hex_display'),
            tr('settings.hex_display_desc'),
            self._hex_visible
        )
        self.hex_display_card.switch_button.checkedChanged.connect(
            self._on_hex_display_changed
        )
        self.card_display_group.addSettingCard(self.hex_display_card)

        self.color_mode_card = self._create_color_mode_card()
        self.card_display_group.addSettingCard(self.color_mode_card)

        self.color_picker_mode_card = self._create_color_picker_mode_card()
        self.card_display_group.addSettingCard(self.color_picker_mode_card)

        layout.addWidget(self.card_display_group)

        self.sampling_group = SettingCardGroup(tr('settings.sampling'), self.content_widget)

        self.color_sample_count_card = self._create_spin_box_card(
            FluentIcon.PALETTE,
            tr('settings.color_sample_count'),
            tr('settings.color_sample_count_desc'),
            self._color_sample_count,
            2,
            8,
            self._on_color_sample_count_changed
        )
        self.sampling_group.addSettingCard(self.color_sample_count_card)

        self.luminance_sample_count_card = self._create_spin_box_card(
            FluentIcon.BRIGHTNESS,
            tr('settings.luminance_sample_count'),
            tr('settings.luminance_sample_count_desc'),
            self._luminance_sample_count,
            2,
            8,
            self._on_luminance_sample_count_changed
        )
        self.sampling_group.addSettingCard(self.luminance_sample_count_card)

        self.dominant_algorithm_card = self._create_dominant_algorithm_card()
        self.sampling_group.addSettingCard(self.dominant_algorithm_card)

        layout.addWidget(self.sampling_group)

        self.histogram_group = SettingCardGroup(tr('settings.histogram'), self.content_widget)

        self.histogram_scaling_card = self._create_histogram_scaling_card()
        self.histogram_group.addSettingCard(self.histogram_scaling_card)

        self.luminance_histogram_style_card = self._create_luminance_histogram_style_card()
        self.histogram_group.addSettingCard(self.luminance_histogram_style_card)

        self.histogram_mode_card = self._create_histogram_mode_card()
        self.histogram_group.addSettingCard(self.histogram_mode_card)

        self.histogram_sampling_card = self._create_histogram_sampling_card()
        self.histogram_group.addSettingCard(self.histogram_sampling_card)

        layout.addWidget(self.histogram_group)

        self.highlight_group = SettingCardGroup(tr('settings.highlight'), self.content_widget)

        self.saturation_threshold_card = self._create_threshold_card(
            FluentIcon.VIEW,
            tr('settings.saturation_threshold'),
            tr('settings.saturation_threshold_desc'),
            self._saturation_threshold,
            self._on_saturation_threshold_changed
        )
        self.highlight_group.addSettingCard(self.saturation_threshold_card)

        self.brightness_threshold_card = self._create_threshold_card(
            FluentIcon.BRIGHTNESS,
            tr('settings.brightness_threshold'),
            tr('settings.brightness_threshold_desc'),
            self._brightness_threshold,
            self._on_brightness_threshold_changed
        )
        self.highlight_group.addSettingCard(self.brightness_threshold_card)

        layout.addWidget(self.highlight_group)

        self.color_wheel_group = SettingCardGroup(tr('settings.color_wheel'), self.content_widget)

        self.color_wheel_labels_card = self._create_switch_card(
            FluentIcon.PALETTE,
            tr('settings.color_wheel_labels'),
            tr('settings.color_wheel_labels_desc'),
            self._color_wheel_labels_visible
        )
        self.color_wheel_labels_card.switch_button.checkedChanged.connect(
            self._on_color_wheel_labels_visible_changed
        )
        self.color_wheel_group.addSettingCard(self.color_wheel_labels_card)

        layout.addWidget(self.color_wheel_group)

        self.color_scheme_group = SettingCardGroup(tr('settings.color_scheme'), self.content_widget)

        self.color_wheel_mode_card = self._create_color_wheel_mode_card()
        self.color_scheme_group.addSettingCard(self.color_wheel_mode_card)

        layout.addWidget(self.color_scheme_group)

        self.gradient_group = SettingCardGroup(tr('settings.gradient'), self.content_widget)

        self.gradient_mode_card = self._create_gradient_mode_card()
        self.gradient_group.addSettingCard(self.gradient_mode_card)

        self.gradient_color_space_card = self._create_gradient_color_space_card()
        self.gradient_group.addSettingCard(self.gradient_color_space_card)

        layout.addWidget(self.gradient_group)

        self.luminance_group = SettingCardGroup(tr('settings.luminance'), self.content_widget)

        self.luminance_default_grayscale_card = self._create_switch_card(
            FluentIcon.CONSTRACT,
            tr('settings.luminance_default_grayscale'),
            tr('settings.luminance_default_grayscale_desc'),
            self._luminance_default_grayscale
        )
        self.luminance_default_grayscale_card.switch_button.checkedChanged.connect(
            self._on_luminance_default_grayscale_changed
        )
        self.luminance_group.addSettingCard(self.luminance_default_grayscale_card)

        layout.addWidget(self.luminance_group)

        self.help_group = SettingCardGroup(tr('settings.help'), self.content_widget)

        self.auto_check_update_card = self._create_switch_card(
            FluentIcon.SYNC,
            tr('settings.auto_check_update'),
            tr('settings.auto_check_update_desc'),
            self._auto_check_update
        )
        self.auto_check_update_card.switch_button.checkedChanged.connect(
            self._on_auto_check_update_changed
        )
        self.help_group.addSettingCard(self.auto_check_update_card)

        self.update_card = PushSettingCard(
            tr('settings.check_update'),
            FluentIcon.DOWNLOAD,
            tr('settings.version_update'),
            tr('settings.version_update_desc'),
            self.help_group
        )
        self.update_card.clicked.connect(self.on_check_update)
        self.update_card.button.setFixedWidth(130)
        self.help_group.addSettingCard(self.update_card)

        self.about_card = PushSettingCard(
            tr('settings.about'),
            FluentIcon.INFO,
            tr('settings.about_title'),
            tr('settings.about_desc'),
            self.help_group
        )
        self.about_card.clicked.connect(self.on_show_about)
        self.about_card.button.setFixedWidth(130)
        self.help_group.addSettingCard(self.about_card)

        layout.addWidget(self.help_group)

        layout.addStretch()

        self.scroll_area.setWidget(self.content_widget)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.addWidget(self.scroll_area)

    def _create_language_card(self):
        """创建语言选择卡片"""
        card = PushSettingCard(
            "",
            FluentIcon.LANGUAGE,
            tr('settings.language_title'),
            tr('settings.language_desc'),
            self.content_widget
        )
        card.button.setVisible(False)

        combo_box = ComboBox(self.content_widget)
        
        combo_box.addItem(tr('settings.language_auto'))
        combo_box.setItemData(0, 'auto')
        
        supported_languages = get_supported_languages()
        for code, name in supported_languages.items():
            if code == 'auto':
                continue
            combo_box.addItem(name)
            combo_box.setItemData(combo_box.count() - 1, code)
        
        for i in range(combo_box.count()):
            if combo_box.itemData(i) == self._language:
                combo_box.setCurrentIndex(i)
                break
        
        combo_box.setFixedWidth(120)
        combo_box.currentIndexChanged.connect(self._on_language_combo_changed)

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.combo_box = combo_box

        return card

    def _on_language_combo_changed(self, index):
        """语言选择下拉框切换回调"""
        combo_box = self.language_card.combo_box
        language_code = combo_box.itemData(index)
        self._language = language_code
        self._config_manager.set('settings.language', language_code)
        self._config_manager.save()
        
        log_user_action("change_language", {"language_code": language_code})
        
        set_language(language_code)
        
        self.language_changed.emit(language_code)

    def _create_close_action_card(self):
        """创建关闭窗口动作选择卡片"""
        card = SettingCard(
            FluentIcon.CLOSE,
            tr('settings.close_action_title'),
            tr('settings.close_action_desc'),
            self.content_widget
        )

        combo_box = ComboBox(self.content_widget)
        for action, text in [
            (CLOSE_ACTION_ASK, tr('settings.close_action_ask')),
            (CLOSE_ACTION_TRAY, tr('settings.close_action_tray')),
            (CLOSE_ACTION_QUIT, tr('settings.close_action_quit')),
        ]:
            combo_box.addItem(text)
            combo_box.setItemData(combo_box.count() - 1, action)

        self._select_close_action(combo_box, self._close_action)

        combo_box.setFixedWidth(140)
        combo_box.currentIndexChanged.connect(self._on_close_action_changed)

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.combo_box = combo_box

        return card

    @staticmethod
    def _select_close_action(combo_box, value: str):
        """按配置值选中关闭动作下拉项"""
        for i in range(combo_box.count()):
            if combo_box.itemData(i) == value:
                combo_box.setCurrentIndex(i)
                break

    def _on_close_action_changed(self, index):
        """关闭窗口动作改变"""
        value = self.close_action_card.combo_box.itemData(index)
        self._close_action = value
        self._config_manager.set('settings.close_action', value)
        self._config_manager.save()
        log_user_action("change_close_action", {"action": value})

    def refresh_close_action_card(self) -> None:
        """按当前配置刷新关闭动作下拉（询问框勾“记住”后调用）"""
        value = self._config_manager.get('settings.close_action', CLOSE_ACTION_ASK)
        combo_box = self.close_action_card.combo_box
        combo_box.blockSignals(True)
        self._select_close_action(combo_box, value)
        combo_box.blockSignals(False)
        self._close_action = value

    def _on_language_changed(self, language_code):
        """语言切换回调（来自LocaleManager）"""
        self._update_texts()

    def _update_texts(self):
        """更新所有界面文本"""
        # 更新标题
        self.title_label.setText(tr('settings.title'))

        # 更新分组标题
        self.card_display_group.titleLabel.setText(tr('settings.card_display'))
        self.sampling_group.titleLabel.setText(tr('settings.sampling'))
        self.histogram_group.titleLabel.setText(tr('settings.histogram'))
        self.highlight_group.titleLabel.setText(tr('settings.highlight'))
        self.color_wheel_group.titleLabel.setText(tr('settings.color_wheel'))
        self.color_scheme_group.titleLabel.setText(tr('settings.color_scheme'))
        self.help_group.titleLabel.setText(tr('settings.help'))

        # 更新语言卡片
        self.language_card.titleLabel.setText(tr('settings.language_title'))
        self.language_card.contentLabel.setText(tr('settings.language_desc'))
        # 更新"跟随系统"选项文本
        self.language_card.combo_box.setItemText(0, tr('settings.language_auto'))

        # 更新通用设置卡片
        self.general_group.titleLabel.setText(tr('settings.general'))
        self.close_action_card.titleLabel.setText(tr('settings.close_action_title'))
        self.close_action_card.contentLabel.setText(tr('settings.close_action_desc'))
        self.close_action_card.combo_box.setItemText(0, tr('settings.close_action_ask'))
        self.close_action_card.combo_box.setItemText(1, tr('settings.close_action_tray'))
        self.close_action_card.combo_box.setItemText(2, tr('settings.close_action_quit'))

        # 更新16进制显示卡片
        self.hex_display_card.titleLabel.setText(tr('settings.hex_display'))
        self.hex_display_card.contentLabel.setText(tr('settings.hex_display_desc'))
        self.hex_display_card.switch_button.setOnText(tr('settings.switch_on'))
        self.hex_display_card.switch_button.setOffText(tr('settings.switch_off'))

        # 更新色彩模式卡片
        self.color_mode_card.titleLabel.setText(tr('settings.color_mode'))
        self.color_mode_card.contentLabel.setText(tr('settings.color_mode_desc'))

        # 更新取色模式卡片
        self.color_picker_mode_card.titleLabel.setText(tr('settings.color_picker_mode'))
        self.color_picker_mode_card.contentLabel.setText(tr('settings.color_picker_mode_desc'))
        self.color_picker_mode_card.combo_box.setItemText(0, tr('settings.color_picker_mode_original'))
        self.color_picker_mode_card.combo_box.setItemText(1, tr('settings.color_picker_mode_display'))

        # 更新采样卡片
        self.color_sample_count_card.titleLabel.setText(tr('settings.color_sample_count'))
        self.color_sample_count_card.contentLabel.setText(tr('settings.color_sample_count_desc'))
        self.luminance_sample_count_card.titleLabel.setText(tr('settings.luminance_sample_count'))
        self.luminance_sample_count_card.contentLabel.setText(tr('settings.luminance_sample_count_desc'))
        self.dominant_algorithm_card.titleLabel.setText(tr('settings.dominant_algorithm'))
        self.dominant_algorithm_card.contentLabel.setText(tr('settings.dominant_algorithm_desc'))
        self.dominant_algorithm_card.combo_box.setItemText(0, tr('settings.algorithm_mmcq'))
        self.dominant_algorithm_card.combo_box.setItemText(1, tr('settings.algorithm_kmeans'))

        # 更新直方图卡片
        self.histogram_scaling_card.titleLabel.setText(tr('settings.histogram_scaling'))
        self.histogram_scaling_card.contentLabel.setText(tr('settings.histogram_scaling_desc'))
        self.histogram_scaling_card.combo_box.setItemText(0, tr('settings.linear_scaling'))
        self.histogram_scaling_card.combo_box.setItemText(1, tr('settings.adaptive_scaling'))

        self.luminance_histogram_style_card.titleLabel.setText(tr('settings.luminance_histogram_style'))
        self.luminance_histogram_style_card.contentLabel.setText(tr('settings.luminance_histogram_style_desc'))
        self.luminance_histogram_style_card.combo_box.setItemText(0, tr('settings.luminance_histogram_line'))
        self.luminance_histogram_style_card.combo_box.setItemText(1, tr('settings.luminance_histogram_bar'))

        self.histogram_mode_card.titleLabel.setText(tr('settings.histogram_mode'))
        self.histogram_mode_card.contentLabel.setText(tr('settings.histogram_mode_desc'))
        self.histogram_mode_card.combo_box.setItemText(0, tr('settings.rgb_channel'))
        self.histogram_mode_card.combo_box.setItemText(1, tr('settings.hue_distribution'))

        self.histogram_sampling_card.titleLabel.setText(tr('settings.histogram_sampling'))
        self.histogram_sampling_card.contentLabel.setText(tr('settings.histogram_sampling_desc'))
        self.histogram_sampling_card.combo_box.setItemText(0, tr('settings.histogram_sampling_fast'))
        self.histogram_sampling_card.combo_box.setItemText(1, tr('settings.histogram_sampling_fine'))

        # 更新高亮卡片
        self.saturation_threshold_card.titleLabel.setText(tr('settings.saturation_threshold'))
        self.saturation_threshold_card.contentLabel.setText(tr('settings.saturation_threshold_desc'))
        self.brightness_threshold_card.titleLabel.setText(tr('settings.brightness_threshold'))
        self.brightness_threshold_card.contentLabel.setText(tr('settings.brightness_threshold_desc'))

        # 更新色环卡片
        self.color_wheel_labels_card.titleLabel.setText(tr('settings.color_wheel_labels'))
        self.color_wheel_labels_card.contentLabel.setText(tr('settings.color_wheel_labels_desc'))
        self.color_wheel_labels_card.switch_button.setOnText(tr('settings.switch_on'))
        self.color_wheel_labels_card.switch_button.setOffText(tr('settings.switch_off'))

        # 更新配色方案卡片
        self.color_wheel_mode_card.titleLabel.setText(tr('settings.color_scheme_mode'))
        self.color_wheel_mode_card.contentLabel.setText(tr('settings.color_scheme_mode_desc'))
        self.color_wheel_mode_card.combo_box.setItemText(0, tr('settings.rgb_optical'))
        self.color_wheel_mode_card.combo_box.setItemText(1, tr('settings.ryb_artistic'))

        # 更新渐变生成卡片
        self.gradient_group.titleLabel.setText(tr('settings.gradient'))
        self.gradient_mode_card.titleLabel.setText(tr('settings.gradient_mode'))
        self.gradient_mode_card.contentLabel.setText(tr('settings.gradient_mode_desc'))
        self.gradient_mode_card.combo_box.setItemText(0, tr('settings.gradient_mode_gradient'))
        self.gradient_mode_card.combo_box.setItemText(1, tr('settings.gradient_mode_three_color'))
        self.gradient_mode_card.combo_box.setItemText(2, tr('settings.gradient_mode_shade'))
        self.gradient_color_space_card.titleLabel.setText(tr('settings.gradient_color_space'))
        self.gradient_color_space_card.contentLabel.setText(tr('settings.gradient_color_space_desc'))
        # 重建颜色空间下拉框（单色模式下无RGB选项）
        self._update_color_space_availability(self._gradient_mode)

        # 更新自动检查更新卡片
        self.auto_check_update_card.titleLabel.setText(tr('settings.auto_check_update'))
        self.auto_check_update_card.contentLabel.setText(tr('settings.auto_check_update_desc'))
        self.auto_check_update_card.switch_button.setOnText(tr('settings.switch_on'))
        self.auto_check_update_card.switch_button.setOffText(tr('settings.switch_off'))

        # 更新帮助卡片
        self.update_card.titleLabel.setText(tr('settings.version_update'))
        self.update_card.contentLabel.setText(tr('settings.version_update_desc'))
        self.update_card.button.setText(tr('settings.check_update'))

        self.about_card.titleLabel.setText(tr('settings.about_title'))
        self.about_card.contentLabel.setText(tr('settings.about_desc'))
        self.about_card.button.setText(tr('settings.about'))

    def _create_switch_card(self, icon, title, content, initial_checked):
        """创建自定义开关卡片"""
        card = PushSettingCard("", icon, title, content, self.content_widget)
        card.button.setVisible(False)

        switch = SwitchButton(self.content_widget)
        switch.setChecked(initial_checked)
        switch.setOnText(tr('settings.switch_on'))
        switch.setOffText(tr('settings.switch_off'))

        card.hBoxLayout.addWidget(switch, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.switch_button = switch

        return card

    def _create_spin_box_card(self, icon, title, content, initial_value, min_value, max_value, callback):
        """创建自定义下拉列表卡片"""
        card = PushSettingCard("", icon, title, content, self.content_widget)
        card.button.setVisible(False)

        combo_box = ComboBox(self.content_widget)
        for i in range(min_value, max_value + 1):
            combo_box.addItem(str(i))
        combo_box.setCurrentText(str(initial_value))
        combo_box.setFixedWidth(80)
        combo_box.currentTextChanged.connect(lambda text: callback(int(text)))

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.combo_box = combo_box

        return card

    def _create_threshold_card(self, icon, title, content, initial_value, callback):
        """创建阈值选择卡片（粗略档位：60%, 70%, 80%）"""
        card = PushSettingCard("", icon, title, content, self.content_widget)
        card.button.setVisible(False)

        combo_box = ComboBox(self.content_widget)
        combo_box.addItem("60%")
        combo_box.addItem("70%")
        combo_box.addItem("80%")
        if initial_value == 60:
            combo_box.setCurrentIndex(0)
        elif initial_value == 80:
            combo_box.setCurrentIndex(2)
        else:
            combo_box.setCurrentIndex(1)
        combo_box.setFixedWidth(80)
        combo_box.currentTextChanged.connect(lambda text: callback(int(text.replace('%', ''))))

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.combo_box = combo_box

        return card

    def _create_color_picker_mode_card(self):
        """创建取色模式选择卡片"""
        card = PushSettingCard(
            "",
            FluentIcon.SETTING,
            tr('settings.color_picker_mode'),
            tr('settings.color_picker_mode_desc'),
            self.content_widget
        )
        card.button.setVisible(False)

        combo_box = ComboBox(self.content_widget)
        combo_box.addItem(tr('settings.color_picker_mode_original'))
        combo_box.setItemData(0, 'original')
        combo_box.addItem(tr('settings.color_picker_mode_display'))
        combo_box.setItemData(1, 'display')

        for i in range(combo_box.count()):
            if combo_box.itemData(i) == self._color_picker_mode:
                combo_box.setCurrentIndex(i)
                break

        combo_box.setFixedWidth(120)
        combo_box.currentIndexChanged.connect(self._on_color_picker_mode_changed)

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.combo_box = combo_box

        return card

    def _on_color_picker_mode_changed(self, index):
        """取色模式改变"""
        combo_box = self.color_picker_mode_card.combo_box
        mode = combo_box.itemData(index)
        self._color_picker_mode = mode
        self._config_manager.set('settings.color_picker_mode', mode)
        self._config_manager.save()
        self.color_picker_mode_changed.emit(mode)
        log_user_action("change_color_picker_mode", {"mode": mode})

    def _create_color_mode_card(self):
        """创建色彩模式选择卡片"""
        card = PushSettingCard(
            "",
            FluentIcon.TILES,
            tr('settings.color_mode'),
            tr('settings.color_mode_desc'),
            self.content_widget
        )
        card.button.setVisible(False)

        combo_container = QWidget(self.content_widget)
        combo_layout = QHBoxLayout(combo_container)
        combo_layout.setContentsMargins(0, 0, 0, 0)
        combo_layout.setSpacing(10)

        self.mode_combo_1 = ComboBox(combo_container)
        self.mode_combo_1.addItems(AVAILABLE_COLOR_MODES)
        self.mode_combo_1.setCurrentText(self._color_modes[0])
        self.mode_combo_1.setFixedWidth(80)
        self.mode_combo_1.currentTextChanged.connect(self._on_color_mode_changed)

        separator = QLabel("+", combo_container)
        separator.setStyleSheet("color: gray;")

        self.mode_combo_2 = ComboBox(combo_container)
        self.mode_combo_2.addItems(AVAILABLE_COLOR_MODES)
        self.mode_combo_2.setCurrentText(self._color_modes[1])
        self.mode_combo_2.setFixedWidth(80)
        self.mode_combo_2.currentTextChanged.connect(self._on_color_mode_changed)

        combo_layout.addWidget(self.mode_combo_1)
        combo_layout.addWidget(separator)
        combo_layout.addWidget(self.mode_combo_2)

        card.hBoxLayout.addWidget(combo_container, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        return card

    def _on_hex_display_changed(self, checked):
        """16进制显示开关状态改变"""
        self._hex_visible = checked
        self._config_manager.set('settings.hex_visible', checked)
        self._config_manager.save()
        log_user_action("toggle_hex_display", {"visible": checked})
        self.hex_display_changed.emit(checked)

    def _on_color_mode_changed(self):
        """色彩模式选择改变"""
        mode1 = self.mode_combo_1.currentText()
        mode2 = self.mode_combo_2.currentText()

        if mode1 == mode2:
            for mode in AVAILABLE_COLOR_MODES:
                if mode != mode1:
                    self.mode_combo_2.setCurrentText(mode)
                    mode2 = mode
                    break

        self._color_modes = [mode1, mode2]
        self._config_manager.set('settings.color_modes', self._color_modes)
        self._config_manager.save()
        log_user_action("change_color_modes", {"mode1": mode1, "mode2": mode2})
        self.color_modes_changed.emit(self._color_modes)

    def _on_color_sample_count_changed(self, value):
        """色彩分析采样点数改变"""
        self._color_sample_count = value
        self._config_manager.set('settings.color_sample_count', value)
        self._config_manager.save()
        log_user_action("change_color_sample_count", {"count": value})
        self.color_sample_count_changed.emit(value)

    def _on_luminance_sample_count_changed(self, value):
        """明度分析采样点数改变"""
        self._luminance_sample_count = value
        self._config_manager.set('settings.luminance_sample_count', value)
        self._config_manager.save()
        log_user_action("change_luminance_sample_count", {"count": value})
        self.luminance_sample_count_changed.emit(value)

    def _create_histogram_scaling_card(self):
        """创建直方图缩放模式选择卡片"""
        card = PushSettingCard(
            "",
            FluentIcon.ZOOM,
            tr('settings.histogram_scaling'),
            tr('settings.histogram_scaling_desc'),
            self.content_widget
        )
        card.button.setVisible(False)

        combo_box = ComboBox(self.content_widget)
        combo_box.addItem(tr('settings.linear_scaling'))
        combo_box.setItemData(0, "linear")
        combo_box.addItem(tr('settings.adaptive_scaling'))
        combo_box.setItemData(1, "adaptive")

        for i in range(combo_box.count()):
            if combo_box.itemData(i) == self._histogram_scaling_mode:
                combo_box.setCurrentIndex(i)
                break

        combo_box.setFixedWidth(120)
        combo_box.currentIndexChanged.connect(self._on_histogram_scaling_mode_changed)

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.combo_box = combo_box

        return card

    def _on_histogram_scaling_mode_changed(self, index):
        """直方图缩放模式改变"""
        combo_box = self.histogram_scaling_card.combo_box
        mode = combo_box.itemData(index)
        self._histogram_scaling_mode = mode
        self._config_manager.set('settings.histogram_scaling_mode', mode)
        self._config_manager.save()
        log_user_action("change_histogram_scaling_mode", {"mode": mode})
        self.histogram_scaling_mode_changed.emit(mode)

    def _create_luminance_histogram_style_card(self):
        """创建明度直方图样式选择卡片"""
        card = PushSettingCard(
            "",
            FluentIcon.LAYOUT,
            tr('settings.luminance_histogram_style'),
            tr('settings.luminance_histogram_style_desc'),
            self.content_widget
        )
        card.button.setVisible(False)

        combo_box = ComboBox(self.content_widget)
        combo_box.addItem(tr('settings.luminance_histogram_line'))
        combo_box.setItemData(0, "line")
        combo_box.addItem(tr('settings.luminance_histogram_bar'))
        combo_box.setItemData(1, "bar")

        for i in range(combo_box.count()):
            if combo_box.itemData(i) == self._luminance_histogram_style:
                combo_box.setCurrentIndex(i)
                break

        combo_box.setFixedWidth(120)
        combo_box.currentIndexChanged.connect(self._on_luminance_histogram_style_changed)

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.combo_box = combo_box

        return card

    def _on_luminance_histogram_style_changed(self, index):
        """明度直方图样式改变"""
        combo_box = self.luminance_histogram_style_card.combo_box
        style = combo_box.itemData(index)
        self._luminance_histogram_style = style
        self._config_manager.set('settings.luminance_histogram_style', style)
        self._config_manager.save()
        log_user_action("change_luminance_histogram_style", {"style": style})
        self.luminance_histogram_style_changed.emit(style)

    def _create_histogram_mode_card(self):
        """创建直方图模式选择卡片"""
        card = PushSettingCard(
            "",
            FluentIcon.VIEW,
            tr('settings.histogram_mode'),
            tr('settings.histogram_mode_desc'),
            self.content_widget
        )
        card.button.setVisible(False)

        combo_box = ComboBox(self.content_widget)
        combo_box.addItem(tr('settings.rgb_channel'))
        combo_box.setItemData(0, "rgb")
        combo_box.addItem(tr('settings.hue_distribution'))
        combo_box.setItemData(1, "hue")

        for i in range(combo_box.count()):
            if combo_box.itemData(i) == self._histogram_mode:
                combo_box.setCurrentIndex(i)
                break

        combo_box.setFixedWidth(120)
        combo_box.currentIndexChanged.connect(self._on_histogram_mode_changed)

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.combo_box = combo_box

        return card

    def _on_histogram_mode_changed(self, index):
        """直方图模式改变"""
        combo_box = self.histogram_mode_card.combo_box
        mode = combo_box.itemData(index)
        self._histogram_mode = mode
        self._config_manager.set('settings.histogram_mode', mode)
        self._config_manager.save()
        log_user_action("change_histogram_mode", {"mode": mode})
        self.histogram_mode_changed.emit(mode)

    def _create_histogram_sampling_card(self):
        """创建直方图采样模式选择卡片"""
        card = PushSettingCard(
            "",
            FluentIcon.BACKGROUND_FILL,
            tr('settings.histogram_sampling'),
            tr('settings.histogram_sampling_desc'),
            self.content_widget
        )
        card.button.setVisible(False)

        combo_box = ComboBox(self.content_widget)
        combo_box.addItem(tr('settings.histogram_sampling_fast'))
        combo_box.setItemData(0, "fast")
        combo_box.addItem(tr('settings.histogram_sampling_fine'))
        combo_box.setItemData(1, "fine")

        for i in range(combo_box.count()):
            if combo_box.itemData(i) == self._histogram_sampling_mode:
                combo_box.setCurrentIndex(i)
                break

        combo_box.setFixedWidth(120)
        combo_box.currentIndexChanged.connect(self._on_histogram_sampling_changed)

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.combo_box = combo_box

        return card

    def _on_histogram_sampling_changed(self, index):
        """直方图采样模式改变"""
        combo_box = self.histogram_sampling_card.combo_box
        mode = combo_box.itemData(index)
        self._histogram_sampling_mode = mode
        self._config_manager.set('settings.histogram_sampling_mode', mode)
        self._config_manager.save()
        log_user_action("change_histogram_sampling_mode", {"mode": mode})
        self.histogram_sampling_mode_changed.emit(mode)

    def _create_color_wheel_mode_card(self):
        """创建配色方案模式选择卡片"""
        card = PushSettingCard(
            "",
            FluentIcon.PALETTE,
            tr('settings.color_scheme_mode'),
            tr('settings.color_scheme_mode_desc'),
            self.content_widget
        )
        card.button.setVisible(False)

        combo_box = ComboBox(self.content_widget)
        combo_box.addItem(tr('settings.rgb_optical'))
        combo_box.setItemData(0, "RGB")
        combo_box.addItem(tr('settings.ryb_artistic'))
        combo_box.setItemData(1, "RYB")

        for i in range(combo_box.count()):
            if combo_box.itemData(i) == self._color_wheel_mode:
                combo_box.setCurrentIndex(i)
                break

        combo_box.setFixedWidth(120)
        combo_box.currentIndexChanged.connect(self._on_color_wheel_mode_changed)

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.combo_box = combo_box

        return card

    def _on_color_wheel_mode_changed(self, index):
        """色轮模式改变"""
        combo_box = self.color_wheel_mode_card.combo_box
        mode = combo_box.itemData(index)
        self._color_wheel_mode = mode
        self._config_manager.set('settings.color_wheel_mode', mode)
        self._config_manager.save()
        log_user_action("change_color_wheel_mode", {"mode": mode})
        self.color_wheel_mode_changed.emit(mode)

    def _create_gradient_mode_card(self):
        """创建渐变模式选择卡片"""
        card = PushSettingCard(
            "",
            FluentIcon.BRUSH,
            tr('settings.gradient_mode'),
            tr('settings.gradient_mode_desc'),
            self.content_widget
        )
        card.button.setVisible(False)

        combo_box = ComboBox(self.content_widget)
        combo_box.addItem(tr('settings.gradient_mode_gradient'))
        combo_box.setItemData(0, "gradient")
        combo_box.addItem(tr('settings.gradient_mode_three_color'))
        combo_box.setItemData(1, "three_color")
        combo_box.addItem(tr('settings.gradient_mode_shade'))
        combo_box.setItemData(2, "shade")

        for i in range(combo_box.count()):
            if combo_box.itemData(i) == self._gradient_mode:
                combo_box.setCurrentIndex(i)
                break

        combo_box.setFixedWidth(120)
        combo_box.currentIndexChanged.connect(self._on_gradient_mode_changed)

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.combo_box = combo_box

        return card

    def _on_gradient_mode_changed(self, index):
        """渐变模式改变"""
        combo_box = self.gradient_mode_card.combo_box
        mode = combo_box.itemData(index)
        self._gradient_mode = mode
        self._config_manager.set('settings.gradient_mode', mode)
        self._config_manager.save()
        log_user_action("change_gradient_mode", {"mode": mode})

        # 单色明度梯度模式下禁用RGB选项
        self._update_color_space_availability(mode)

        self.gradient_mode_changed.emit(mode)

    def _normalize_gradient_color_space_suspension(self):
        """开机归一化 RGB 暂挂标志

        模式已不是单色，或单色下当前色彩空间已被手动改成 HSL/LAB 时，
        暂挂标志无效：清标志并保存，不改变当前色彩空间。
        """
        if not self._gradient_color_space_rgb_suspended:
            return
        is_shade = self._gradient_mode == 'shade'
        manually_chosen = self._gradient_color_space in ('hsl', 'lab')
        if is_shade and not manually_chosen:
            return
        self._gradient_color_space_rgb_suspended = False
        self._config_manager.set('settings.gradient_color_space_rgb_suspended', False)
        self._config_manager.save()

    def _update_color_space_availability(self, gradient_mode: str):
        """根据渐变模式更新颜色空间选项，并维护 RGB 暂挂状态

        单色明度梯度模式下，RGB 插值不适用（无法固定色相和饱和度）。
        从 RGB 切入单色时暂挂 RGB 并自动改用 HSB；离开单色且仍处于暂挂时恢复 RGB。
        自动调整由随后的 gradient_mode_changed 驱动面板读取最终色彩空间，
        因此这里不单独发 gradient_color_space_changed。

        Args:
            gradient_mode: 渐变模式 ('gradient'、'three_color' 或 'shade')
        """
        combo_box = self.gradient_color_space_card.combo_box
        is_shade = gradient_mode == 'shade'
        color_space_changed = False

        if is_shade and self._gradient_color_space == 'rgb':
            self._gradient_color_space = 'hsb'
            self._gradient_color_space_rgb_suspended = True
            color_space_changed = True
        elif not is_shade and self._gradient_color_space_rgb_suspended:
            self._gradient_color_space = 'rgb'
            self._gradient_color_space_rgb_suspended = False
            color_space_changed = True

        if color_space_changed:
            self._config_manager.set('settings.gradient_color_space', self._gradient_color_space)
            self._config_manager.set(
                'settings.gradient_color_space_rgb_suspended',
                self._gradient_color_space_rgb_suspended
            )
            self._config_manager.save()

        # 重建下拉框选项
        current_data = self._gradient_color_space
        combo_box.blockSignals(True)
        combo_box.clear()

        if not is_shade:
            combo_box.addItem(tr('settings.gradient_rgb'))
            combo_box.setItemData(combo_box.count() - 1, "rgb")

        combo_box.addItem(tr('settings.gradient_hsb'))
        combo_box.setItemData(combo_box.count() - 1, "hsb")

        combo_box.addItem(tr('settings.gradient_hsl'))
        combo_box.setItemData(combo_box.count() - 1, "hsl")

        combo_box.addItem(tr('settings.gradient_lab'))
        combo_box.setItemData(combo_box.count() - 1, "lab")

        # 恢复选中项
        for i in range(combo_box.count()):
            if combo_box.itemData(i) == current_data:
                combo_box.setCurrentIndex(i)
                break

        combo_box.blockSignals(False)

    def _create_gradient_color_space_card(self):
        """创建渐变颜色空间选择卡片"""
        card = PushSettingCard(
            "",
            FluentIcon.BRUSH,
            tr('settings.gradient_color_space'),
            tr('settings.gradient_color_space_desc'),
            self.content_widget
        )
        card.button.setVisible(False)

        combo_box = ComboBox(self.content_widget)
        # 初始选项由 _update_color_space_availability 统一管理
        card.combo_box = combo_box
        combo_box.setFixedWidth(120)
        combo_box.currentIndexChanged.connect(self._on_gradient_color_space_changed)

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        return card

    def _on_gradient_color_space_changed(self, index):
        """渐变颜色空间改变（用户手动选择，清除 RGB 暂挂）"""
        combo_box = self.gradient_color_space_card.combo_box
        mode = combo_box.itemData(index)
        self._gradient_color_space = mode
        self._gradient_color_space_rgb_suspended = False
        self._config_manager.set('settings.gradient_color_space', mode)
        self._config_manager.set('settings.gradient_color_space_rgb_suspended', False)
        self._config_manager.save()
        log_user_action("change_gradient_color_space", {"color_space": mode})
        self.gradient_color_space_changed.emit(mode)

    def set_gradient_mode(self, mode):
        """设置渐变模式

        Args:
            mode: 'gradient'、'three_color' 或 'shade'
        """
        self._gradient_mode = mode
        if hasattr(self.gradient_mode_card, 'combo_box'):
            combo_box = self.gradient_mode_card.combo_box
            for i in range(combo_box.count()):
                if combo_box.itemData(i) == mode:
                    combo_box.setCurrentIndex(i)
                    break

    def set_hex_visible(self, visible):
        """设置16进制显示开关状态"""
        self._hex_visible = visible
        if hasattr(self.hex_display_card, 'switch_button'):
            self.hex_display_card.switch_button.setChecked(visible)

    def set_color_modes(self, modes):
        """设置色彩模式选择"""
        if len(modes) >= 2:
            self._color_modes = [modes[0], modes[1]]
            self.mode_combo_1.setCurrentText(modes[0])
            self.mode_combo_2.setCurrentText(modes[1])

    def set_color_wheel_mode(self, mode):
        """设置色轮模式

        Args:
            mode: 'RGB' 或 'RYB'
        """
        self._color_wheel_mode = mode
        if hasattr(self.color_wheel_mode_card, 'combo_box'):
            combo_box = self.color_wheel_mode_card.combo_box
            for i in range(combo_box.count()):
                if combo_box.itemData(i) == mode:
                    combo_box.setCurrentIndex(i)
                    break

    def _on_auto_check_update_changed(self, checked):
        """自动检查更新开关状态改变"""
        self._auto_check_update = checked
        self._config_manager.set('settings.auto_check_update', checked)
        self._config_manager.save()
        log_user_action("toggle_auto_check_update", {"enabled": checked})

    def on_check_update(self):
        """检查更新按钮点击"""
        log_user_action("check_update")
        current_version = version_manager.get_version()
        self._update_service.check_update(self, current_version)

    def on_show_about(self):
        """显示关于对话框"""
        log_user_action("show_about_dialog")
        dialog = AboutDialog(self)
        dialog.exec()

    def _on_saturation_threshold_changed(self, value):
        """饱和度阈值改变"""
        self._saturation_threshold = value
        self._config_manager.set('settings.saturation_threshold', value)
        self._config_manager.save()
        log_user_action("change_saturation_threshold", {"threshold": value})
        self.saturation_threshold_changed.emit(value)

    def _on_brightness_threshold_changed(self, value):
        """明度阈值改变"""
        self._brightness_threshold = value
        self._config_manager.set('settings.brightness_threshold', value)
        self._config_manager.save()
        log_user_action("change_brightness_threshold", {"threshold": value})
        self.brightness_threshold_changed.emit(value)

    def _on_color_wheel_labels_visible_changed(self, checked):
        """色环标签显示开关状态改变"""
        self._color_wheel_labels_visible = checked
        self._config_manager.set('settings.color_wheel_labels_visible', checked)
        self._config_manager.save()
        log_user_action("toggle_color_wheel_labels", {"visible": checked})
        self.color_wheel_labels_visible_changed.emit(checked)

    def _on_luminance_default_grayscale_changed(self, checked):
        """明度分析默认黑白模式改变"""
        self._luminance_default_grayscale = checked
        self._config_manager.set('settings.luminance_default_grayscale', checked)
        self._config_manager.save()
        log_user_action("change_luminance_default_grayscale", {"enabled": checked})
        self.luminance_default_grayscale_changed.emit(checked)

    def _create_dominant_algorithm_card(self):
        """创建主色调提取算法选择卡片"""
        card = PushSettingCard(
            "",
            FluentIcon.BACKGROUND_FILL,
            tr('settings.dominant_algorithm'),
            tr('settings.dominant_algorithm_desc'),
            self.content_widget
        )
        card.button.setVisible(False)

        combo_box = ComboBox(self.content_widget)
        combo_box.addItem(tr('settings.algorithm_mmcq'))
        combo_box.setItemData(0, "mmcq")
        combo_box.addItem(tr('settings.algorithm_kmeans'))
        combo_box.setItemData(1, "kmeans")

        for i in range(combo_box.count()):
            if combo_box.itemData(i) == self._dominant_color_algorithm:
                combo_box.setCurrentIndex(i)
                break

        combo_box.setFixedWidth(120)
        combo_box.currentIndexChanged.connect(self._on_dominant_algorithm_changed)

        card.hBoxLayout.addWidget(combo_box, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(16)

        card.combo_box = combo_box

        return card

    def _on_dominant_algorithm_changed(self, index):
        """提取算法切换"""
        combo_box = self.dominant_algorithm_card.combo_box
        algorithm = combo_box.itemData(index)
        self._dominant_color_algorithm = algorithm
        self._config_manager.set('settings.dominant_color_algorithm', algorithm)
        self._config_manager.save()
        log_user_action("change_dominant_color_algorithm", {"algorithm": algorithm})

    def _update_styles(self):
        """更新样式以适配主题"""
        title_color = get_title_color()
        self.title_label.setStyleSheet(f"color: {title_color.name()};")
        # 不再调用 setStyleSheet，让 qfluentwidgets 处理主题切换
