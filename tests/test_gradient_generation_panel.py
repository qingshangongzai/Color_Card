"""渐变生成面板状态、交互与布局测试

覆盖：配置默认值与非法值回落、按模式记忆数量、RGB 暂挂/恢复/手动选择优先、
模式菜单与设置页同步、一次生成与动作日志、启动归一化与连接后同步、重启恢复
与防抖保存、预览条与顶部容器高度稳定、HEX 输入、多语言布局、颜色行对齐、色点悬停与随机撤销。
"""

# 标准库导入
import json
import re
import tomllib
from pathlib import Path
from unittest.mock import MagicMock

# 第三方库导入
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtWidgets import QDialog
from qfluentwidgets import RoundMenu, qconfig

# 项目模块导入
import ui.cards as cards_module
import ui.gradient_generation as gradient_module
import ui.settings as settings_module
from core import get_color_info
from core.config import ConfigManager
from ui.cards import ColorCard
from ui.gradient_generation import (
    DEFAULT_END_COLOR,
    DEFAULT_MID_COLOR,
    DEFAULT_MID_POSITION,
    DEFAULT_MODE_STEPS,
    DEFAULT_START_COLOR,
    MODE_STEPS_RANGES,
    ColorDot,
    GradientCardPanel,
    GradientGenerationInterface,
    GradientHexLineEdit,
    GradientPreviewWidget,
    build_css_gradient,
    normalize_mid_position,
    normalize_mode_steps,
    parse_color_setting,
)
from ui.main_window import MainWindow
from ui.settings import SettingsInterface
from utils import calculate_grid_columns, get_locale_manager, tr
from utils.theme_colors import (
    get_accent_color,
    get_border_color,
    get_invalid_input_border_color,
)

MODE_TEXT_KEYS = (
    'settings.gradient_mode_shade',
    'settings.gradient_mode_gradient',
    'settings.gradient_mode_three_color',
)
SUPPORTED_LANGUAGES = ('HY_JT', 'HY_FT', 'EN_US', 'JA_JP', 'FR_FR', 'RU_RU')


# ==================== 夹具 ====================

@pytest.fixture
def config(tmp_path):
    """独立配置管理器，保存路径指向临时目录"""
    manager = ConfigManager()
    manager._config_path = tmp_path / "config.json"
    return manager


@pytest.fixture
def actions(monkeypatch):
    """记录用户动作日志，隔离设置页与面板两个模块"""
    records = []

    def record(name, data=None):
        records.append((name, data))

    monkeypatch.setattr(settings_module, 'log_user_action', record)
    monkeypatch.setattr(gradient_module, 'log_user_action', record)
    return records


@pytest.fixture
def make_panel(qtbot, monkeypatch, config):
    """构造渐变生成面板，共享临时配置管理器"""
    monkeypatch.setattr(gradient_module, 'get_config_manager', lambda: config)

    def make():
        panel = GradientGenerationInterface()
        qtbot.addWidget(panel)
        return panel

    return make


@pytest.fixture
def make_settings(qtbot, monkeypatch, config):
    """构建设置页，共享临时配置管理器"""
    monkeypatch.setattr(settings_module, 'get_config_manager', lambda: config)

    def make():
        settings = SettingsInterface()
        qtbot.addWidget(settings)
        return settings

    return make


@pytest.fixture
def make_harness(qtbot, monkeypatch, config, actions):
    """按主窗口接线方式连接设置页与渐变面板"""
    monkeypatch.setattr(gradient_module, 'get_config_manager', lambda: config)
    monkeypatch.setattr(settings_module, 'get_config_manager', lambda: config)

    def make():
        settings = SettingsInterface()
        panel = GradientGenerationInterface()
        qtbot.addWidget(settings)
        qtbot.addWidget(panel)
        panel.gradient_mode_requested.connect(settings.set_gradient_mode)
        settings.gradient_mode_changed.connect(panel.set_gradient_mode)
        settings.gradient_color_space_changed.connect(panel.set_color_space)
        return settings, panel

    return make


def _saved_settings(config) -> dict:
    data = json.loads(config._config_path.read_text(encoding='utf-8'))
    return data['settings']


def _menu_checked(panel) -> list[bool]:
    return [action.isChecked() for action in panel._create_mode_menu().actions()]


def _card_rows(panel) -> list[list]:
    """按行返回 GradientCardPanel 中的卡片列表"""
    rows = []
    for row_index in range(panel.cards_rows_layout.count()):
        row_layout = panel.cards_rows_layout.itemAt(row_index).layout()
        assert row_layout is not None
        rows.append([
            row_layout.itemAt(index).widget()
            for index in range(row_layout.count())
        ])
    return rows


def _focus_hex_input(qtbot, panel, input_widget):
    """显示面板并将焦点切到指定 HEX 输入框"""
    panel.show()
    panel.activateWindow()
    input_widget.setFocus()
    qtbot.waitUntil(input_widget.hasFocus, timeout=1000)
    qtbot.wait(10)


def _add_random_snapshot(panel, monkeypatch):
    """固定随机结果并保留一条待撤销快照"""
    monkeypatch.setattr(
        gradient_module,
        'generate_random_gradient',
        lambda steps, color_space: (
            '#111111', '#222222', [(17, 17, 17), (34, 34, 34)]
        ),
    )
    panel.random_button.click()
    assert panel._undo_stack


def _fill_history(panel, monkeypatch):
    """固定随机结果并同时留下可撤销与可重做的记录"""
    _add_random_snapshot(panel, monkeypatch)
    panel.random_button.click()
    panel.undo_button.click()
    assert panel._undo_stack and panel._redo_stack


# ==================== 纯函数与默认配置 ====================

class TestGradientStateParsing:
    """配置读取的校验与回落纯函数"""

    @pytest.mark.unit
    @pytest.mark.parametrize('raw,expected', [
        ('#ff5733', '#FF5733'),
        ('33FF57', '#33FF57'),
        ('#abc', '#AABBCC'),
        ('  #C8B943  ', '#C8B943'),
    ])
    def test_parse_color_setting_valid(self, raw, expected):
        assert parse_color_setting(raw, DEFAULT_START_COLOR) == expected

    @pytest.mark.unit
    @pytest.mark.parametrize('raw', [None, 123, '', '#12', 'ZZZZZZ', ['#FF0000']])
    def test_parse_color_setting_falls_back(self, raw):
        assert parse_color_setting(raw, DEFAULT_START_COLOR) == DEFAULT_START_COLOR

    @pytest.mark.unit
    @pytest.mark.parametrize('raw,expected', [
        (0.0, 0.0), (0.5, 0.5), (1.0, 1.0), (1.7, 1.0), (-0.2, 0.0), (1, 1.0),
        (None, DEFAULT_MID_POSITION), ('0.5', DEFAULT_MID_POSITION),
        (True, DEFAULT_MID_POSITION), (float('nan'), DEFAULT_MID_POSITION),
    ])
    def test_normalize_mid_position(self, raw, expected):
        assert normalize_mid_position(raw) == expected

    @pytest.mark.unit
    def test_normalize_mode_steps_defaults_and_clamps(self):
        assert normalize_mode_steps(None) == DEFAULT_MODE_STEPS
        assert normalize_mode_steps([1, 2, 3]) == DEFAULT_MODE_STEPS
        assert normalize_mode_steps({
            'gradient': 0, 'three_color': 99, 'shade': 'bad', 'extra': 4,
        }) == {'gradient': 1, 'three_color': 10, 'shade': 5}
        assert normalize_mode_steps({
            'gradient': True, 'three_color': 3.5,
        }) == {'gradient': 2, 'three_color': 2, 'shade': 5}

    @pytest.mark.unit
    def test_mode_steps_ranges(self):
        assert MODE_STEPS_RANGES == {
            'gradient': (1, 10), 'three_color': (1, 10), 'shade': (3, 12),
        }


@pytest.mark.unit
def test_config_defaults_registered(qapp):
    """配置默认值补齐且 gradient_mode 不变"""
    manager = ConfigManager()
    assert manager.get('settings.gradient_mode') == 'gradient'
    assert manager.get('settings.gradient_start_color') == DEFAULT_START_COLOR
    assert manager.get('settings.gradient_mid_color') == DEFAULT_MID_COLOR
    assert manager.get('settings.gradient_end_color') == DEFAULT_END_COLOR
    assert manager.get('settings.gradient_mid_position') == DEFAULT_MID_POSITION
    assert manager.get('settings.gradient_mode_steps') == DEFAULT_MODE_STEPS
    assert manager.get('settings.gradient_color_space') == 'lab'
    assert manager.get('settings.gradient_color_space_rgb_suspended') is False


# ==================== 面板状态加载 ====================

class TestPanelStateLoading:
    """面板从配置加载颜色、位置与各模式数量"""

    @pytest.mark.ui
    def test_first_run_defaults(self, make_panel):
        panel = make_panel()
        assert panel._start_color == DEFAULT_START_COLOR
        assert panel._mid_color == DEFAULT_MID_COLOR
        assert panel._end_color == DEFAULT_END_COLOR
        assert panel._mid_position == DEFAULT_MID_POSITION
        assert panel._mode_steps == DEFAULT_MODE_STEPS
        assert panel._steps == 2
        assert panel.steps_slider.minimum() == 1
        assert panel.steps_slider.maximum() == 10
        assert panel.steps_slider.value() == 2
        assert panel.gradient_preview.minimumHeight() == 150

    @pytest.mark.ui
    def test_invalid_config_falls_back_and_clamps(self, make_panel, config):
        config.set('settings.gradient_mode', 'three_color')
        config.set('settings.gradient_start_color', 'not-a-color')
        config.set('settings.gradient_mid_color', 123)
        config.set('settings.gradient_end_color', '#abc')
        config.set('settings.gradient_mid_position', 1.7)
        config.set('settings.gradient_mode_steps', {
            'gradient': 0, 'three_color': 99, 'shade': 'bad',
        })
        panel = make_panel()
        assert panel._start_color == DEFAULT_START_COLOR
        assert panel._mid_color == DEFAULT_MID_COLOR
        assert panel._end_color == '#AABBCC'
        assert panel._mid_position == 1.0
        assert panel._mode_steps == {'gradient': 1, 'three_color': 10, 'shade': 5}
        assert panel._gradient_mode == 'three_color'
        assert panel._steps == 10
        assert panel.steps_slider.minimum() == 1
        assert panel.steps_slider.maximum() == 10
        assert panel.steps_slider.value() == 10


# ==================== 面板模式行为 ====================

class TestPanelModeBehavior:
    """按模式记忆数量、切换生成次数与菜单"""

    @pytest.mark.ui
    def test_steps_memory_per_mode(self, make_panel, actions):
        panel = make_panel()
        panel.steps_slider.setValue(4)
        assert panel._mode_steps['gradient'] == 4

        actions.clear()
        panel.set_gradient_mode('shade')
        assert panel.steps_slider.minimum() == 3
        assert panel.steps_slider.maximum() == 12
        assert panel.steps_slider.value() == 5
        assert panel._steps == 5
        assert actions == []

        panel.steps_slider.setValue(12)
        assert panel._mode_steps['shade'] == 12
        actions.clear()
        panel.set_gradient_mode('gradient')
        assert panel.steps_slider.minimum() == 1
        assert panel.steps_slider.maximum() == 10
        assert panel.steps_slider.value() == 4
        assert panel._mode_steps['gradient'] == 4
        assert actions == []

        panel.set_gradient_mode('three_color')
        assert panel.steps_slider.value() == 2
        panel.steps_slider.setValue(9)
        panel.set_gradient_mode('gradient')
        assert panel.steps_slider.value() == 4
        panel.set_gradient_mode('three_color')
        assert panel.steps_slider.value() == 9

    @pytest.mark.ui
    def test_slider_handle_follows_restored_steps_on_mode_switch(self, make_panel, qtbot):
        panel = make_panel()
        panel.show()
        qtbot.wait(10)

        def assert_handle_at_value():
            slider = panel.steps_slider
            groove_length = slider.width() - slider.handle.width()
            expected = int(
                (slider.value() - slider.minimum())
                / (slider.maximum() - slider.minimum()) * groove_length
            )
            assert slider.handle.x() == expected

        assert_handle_at_value()
        panel.set_gradient_mode('shade')
        assert_handle_at_value()
        panel.set_gradient_mode('gradient')
        assert_handle_at_value()
        panel.steps_slider.setValue(5)
        panel.set_gradient_mode('three_color')
        assert_handle_at_value()
        panel.set_gradient_mode('gradient')
        assert panel.steps_slider.value() == 5
        assert_handle_at_value()
        panel.set_gradient_mode('shade')
        assert panel.steps_slider.value() == 5
        assert_handle_at_value()

    @pytest.mark.ui
    def test_mode_switch_generates_once_without_panel_logs(self, make_panel, actions):
        panel = make_panel()
        calls = []
        original = panel._generate_gradient

        def spy():
            calls.append(1)
            original()

        panel._generate_gradient = spy
        actions.clear()
        panel.set_gradient_mode('three_color')
        assert len(calls) == 1
        assert actions == []
        panel.set_color_space('hsl')
        assert len(calls) == 2
        assert actions == []
        assert panel._color_space == 'hsl'

    @pytest.mark.ui
    def test_set_same_color_space_skips_regeneration(self, make_panel):
        panel = make_panel()
        calls = []
        original = panel._generate_gradient

        def spy():
            calls.append(1)
            original()

        panel._generate_gradient = spy
        panel.set_color_space(panel._color_space)
        assert calls == []

    @pytest.mark.ui
    def test_mode_menu_items_and_current_marker(self, make_panel):
        panel = make_panel()
        menu_actions = panel._create_mode_menu().actions()
        assert [action.text() for action in menu_actions] == [
            tr(key) for key in MODE_TEXT_KEYS
        ]
        assert all(action.isCheckable() for action in menu_actions)
        assert [action.isChecked() for action in menu_actions] == [False, True, False]
        panel.set_gradient_mode('shade')
        assert _menu_checked(panel) == [True, False, False]

    @pytest.mark.ui
    def test_mode_menu_text_follows_language(self, make_panel):
        panel = make_panel()
        manager = get_locale_manager()
        original = manager.get_current_language()
        try:
            assert manager.set_language('EN_US') is True
            english = [action.text() for action in panel._create_mode_menu().actions()]
            assert english == [tr(key) for key in MODE_TEXT_KEYS]
            assert manager.set_language('RU_RU') is True
            russian = [action.text() for action in panel._create_mode_menu().actions()]
            assert russian == [tr(key) for key in MODE_TEXT_KEYS]
            assert russian != english
        finally:
            manager.set_language(original)


# ==================== 布局高度 ====================

class TestPanelLayout:
    """预览条与顶部容器高度稳定"""

    @pytest.mark.ui
    def test_preview_min_height_stays_150(self, qtbot):
        preview = GradientPreviewWidget()
        qtbot.addWidget(preview)
        preview.set_colors([(255, 0, 0), (0, 255, 0), (0, 0, 255)], mid_position=0.5)
        assert preview.minimumHeight() == 150
        preview.set_colors([(255, 0, 0), (0, 0, 255)])
        assert preview.minimumHeight() == 150

    @pytest.mark.ui
    def test_top_area_height_and_geometry_stable(self, make_panel, qtbot):
        panel = make_panel()
        panel.resize(900, 600)
        panel.show()
        qtbot.wait(30)
        assert panel.mode_button.isVisible()
        assert panel.mode_button.x() > panel.favorite_button.x()
        top_height = panel._top_widget.height()
        assert top_height >= 150
        assert panel.gradient_preview.height() == top_height
        assert panel.gradient_preview.minimumHeight() == 150
        button_y = panel.random_button.mapTo(panel, QPoint(0, 0)).y()
        card_y = panel.card_panel.mapTo(panel, QPoint(0, 0)).y()
        for mode in ('three_color', 'shade', 'gradient'):
            panel.set_gradient_mode(mode)
            qtbot.wait(20)
            assert panel._top_widget.height() == top_height
            assert panel.gradient_preview.height() == top_height
            assert panel.gradient_preview.minimumHeight() == 150
            assert panel.random_button.mapTo(panel, QPoint(0, 0)).y() == button_y
            assert panel.card_panel.mapTo(panel, QPoint(0, 0)).y() == card_y

    @pytest.mark.ui
    def test_top_area_stable_in_long_language(self, make_panel, qtbot):
        manager = get_locale_manager()
        original = manager.get_current_language()
        try:
            assert manager.set_language('RU_RU') is True
            panel = make_panel()
            panel.resize(900, 600)
            panel.show()
            qtbot.wait(30)
            top_height = panel._top_widget.height()
            button_y = panel.random_button.mapTo(panel, QPoint(0, 0)).y()
            panel.set_gradient_mode('three_color')
            qtbot.wait(20)
            assert panel._top_widget.height() == top_height
            assert panel.random_button.mapTo(panel, QPoint(0, 0)).y() == button_y
        finally:
            manager.set_language(original)


# ==================== 状态持久化 ====================

class TestPanelPersistence:
    """防抖保存、关闭落盘与跨重启恢复"""

    @pytest.mark.ui
    def test_debounced_save_and_flush(self, make_panel, config, qtbot):
        panel = make_panel()
        panel.steps_slider.setValue(5)
        assert panel._save_timer.isActive()
        assert panel._save_timer.interval() == 800
        assert not config._config_path.exists()

        def saved_steps():
            if not config._config_path.exists():
                return None
            return _saved_settings(config).get('gradient_mode_steps')

        qtbot.waitUntil(
            lambda: saved_steps() == {'gradient': 5, 'three_color': 2, 'shade': 5},
            timeout=2000,
        )
        assert not panel._save_timer.isActive()

        panel.steps_slider.setValue(7)
        assert panel._save_timer.isActive()
        panel.flush_save()
        assert not panel._save_timer.isActive()
        assert _saved_settings(config)['gradient_mode_steps']['gradient'] == 7

    @pytest.mark.ui
    def test_state_persists_across_restart(self, make_panel, config, qtbot, monkeypatch):
        panel = make_panel()
        panel.start_color_input.setText('#112233')
        panel._on_start_color_editing_finished()
        panel.mid_color_input.setText('#445566')
        panel._on_mid_color_editing_finished()
        panel.end_color_input.setText('#778899')
        panel._on_end_color_editing_finished()
        panel._on_preview_mid_position_changed(0.75)
        panel.steps_slider.setValue(6)
        panel.set_gradient_mode('three_color')
        panel.steps_slider.setValue(8)
        panel.set_gradient_mode('shade')
        panel.steps_slider.setValue(9)
        panel.flush_save()

        saved = _saved_settings(config)
        assert saved['gradient_start_color'] == '#112233'
        assert saved['gradient_mid_color'] == '#445566'
        assert saved['gradient_end_color'] == '#778899'
        assert saved['gradient_mid_position'] == 0.75
        assert saved['gradient_mode_steps'] == {
            'gradient': 6, 'three_color': 8, 'shade': 9,
        }

        restart_config = ConfigManager()
        restart_config._config_path = config._config_path
        restart_config.load()
        monkeypatch.setattr(gradient_module, 'get_config_manager', lambda: restart_config)
        restored = GradientGenerationInterface()
        qtbot.addWidget(restored)
        assert restored._start_color == '#112233'
        assert restored._mid_color == '#445566'
        assert restored._end_color == '#778899'
        assert restored._mid_position == 0.75
        assert restored._mode_steps == {'gradient': 6, 'three_color': 8, 'shade': 9}
        assert restored._gradient_mode == 'gradient'
        assert restored._steps == 6
        assert restored.steps_slider.value() == 6
        assert restored.start_color_input.text() == '#112233'


# ==================== 设置页 RGB 暂挂 ====================

class TestSettingsRgbSuspension:
    """模式切换时 RGB 的暂挂、恢复与手动选择优先"""

    @pytest.mark.ui
    def test_switching_to_shade_suspends_rgb_and_restores(self, make_settings, config, actions):
        config.set('settings.gradient_mode', 'gradient')
        config.set('settings.gradient_color_space', 'rgb')
        config.set('settings.gradient_color_space_rgb_suspended', False)
        settings = make_settings()
        space_signals = []
        mode_signals = []
        settings.gradient_color_space_changed.connect(space_signals.append)
        settings.gradient_mode_changed.connect(mode_signals.append)
        actions.clear()

        settings.set_gradient_mode('shade')
        assert settings._gradient_mode == 'shade'
        assert settings._gradient_color_space == 'hsb'
        assert settings._gradient_color_space_rgb_suspended is True
        assert config.get('settings.gradient_color_space') == 'hsb'
        assert config.get('settings.gradient_color_space_rgb_suspended') is True
        combo = settings.gradient_color_space_card.combo_box
        assert [combo.itemData(i) for i in range(combo.count())] == ['hsb', 'hsl', 'lab']
        assert combo.currentData() == 'hsb'
        assert space_signals == []
        assert mode_signals == ['shade']
        assert actions == [('change_gradient_mode', {'mode': 'shade'})]

        actions.clear()
        settings.set_gradient_mode('gradient')
        assert settings._gradient_color_space == 'rgb'
        assert settings._gradient_color_space_rgb_suspended is False
        assert combo.currentData() == 'rgb'
        assert 'rgb' in [combo.itemData(i) for i in range(combo.count())]
        assert space_signals == []
        assert mode_signals == ['shade', 'gradient']
        assert actions == [('change_gradient_mode', {'mode': 'gradient'})]

    @pytest.mark.ui
    def test_manual_color_space_selection_clears_suspension(self, make_settings, config, actions):
        config.set('settings.gradient_mode', 'gradient')
        config.set('settings.gradient_color_space', 'rgb')
        config.set('settings.gradient_color_space_rgb_suspended', False)
        settings = make_settings()
        space_signals = []
        settings.gradient_color_space_changed.connect(space_signals.append)
        settings.set_gradient_mode('shade')
        assert settings._gradient_color_space_rgb_suspended is True
        actions.clear()

        combo = settings.gradient_color_space_card.combo_box
        index = combo.findData('hsl')
        assert index >= 0
        combo.setCurrentIndex(index)
        assert settings._gradient_color_space == 'hsl'
        assert settings._gradient_color_space_rgb_suspended is False
        assert config.get('settings.gradient_color_space') == 'hsl'
        assert config.get('settings.gradient_color_space_rgb_suspended') is False
        assert space_signals == ['hsl']
        assert actions == [('change_gradient_color_space', {'color_space': 'hsl'})]

        settings.set_gradient_mode('gradient')
        assert settings._gradient_color_space == 'hsl'
        assert settings._gradient_color_space_rgb_suspended is False
        assert combo.currentData() == 'hsl'
        assert space_signals == ['hsl']

    @pytest.mark.ui
    @pytest.mark.parametrize(
        'mode,color_space,suspended,expected_space,expected_suspended',
        [
            ('gradient', 'hsb', True, 'hsb', False),
            ('gradient', 'rgb', True, 'rgb', False),
            ('three_color', 'rgb', True, 'rgb', False),
            ('shade', 'hsl', True, 'hsl', False),
            ('shade', 'lab', True, 'lab', False),
            ('shade', 'hsb', True, 'hsb', True),
            ('shade', 'rgb', True, 'hsb', True),
            ('gradient', 'rgb', False, 'rgb', False),
        ],
    )
    def test_startup_normalization(
        self, make_settings, config, mode, color_space, suspended,
        expected_space, expected_suspended,
    ):
        config.set('settings.gradient_mode', mode)
        config.set('settings.gradient_color_space', color_space)
        config.set('settings.gradient_color_space_rgb_suspended', suspended)
        settings = make_settings()
        assert settings._gradient_color_space == expected_space
        assert settings._gradient_color_space_rgb_suspended is expected_suspended
        assert config.get('settings.gradient_color_space') == expected_space
        assert config.get('settings.gradient_color_space_rgb_suspended') is expected_suspended
        combo = settings.gradient_color_space_card.combo_box
        assert combo.currentData() == expected_space

    @pytest.mark.ui
    def test_stale_suspension_does_not_restore_later(self, make_settings, config):
        config.set('settings.gradient_mode', 'gradient')
        config.set('settings.gradient_color_space', 'hsb')
        config.set('settings.gradient_color_space_rgb_suspended', True)
        settings = make_settings()
        assert settings._gradient_color_space == 'hsb'
        assert settings._gradient_color_space_rgb_suspended is False

        settings.set_gradient_mode('shade')
        assert settings._gradient_color_space == 'hsb'
        assert settings._gradient_color_space_rgb_suspended is False
        settings.set_gradient_mode('gradient')
        assert settings._gradient_color_space == 'hsb'
        assert settings._gradient_color_space_rgb_suspended is False

    @pytest.mark.ui
    def test_shade_suspended_hsb_restores_rgb_on_leaving_shade(self, make_settings, config):
        config.set('settings.gradient_mode', 'shade')
        config.set('settings.gradient_color_space', 'hsb')
        config.set('settings.gradient_color_space_rgb_suspended', True)
        settings = make_settings()
        space_signals = []
        settings.gradient_color_space_changed.connect(space_signals.append)
        assert settings._gradient_color_space == 'hsb'
        assert settings._gradient_color_space_rgb_suspended is True

        settings.set_gradient_mode('gradient')
        assert settings._gradient_color_space == 'rgb'
        assert settings._gradient_color_space_rgb_suspended is False
        assert space_signals == []
        assert settings.gradient_color_space_card.combo_box.currentData() == 'rgb'
        assert config.get('settings.gradient_color_space') == 'rgb'
        assert config.get('settings.gradient_color_space_rgb_suspended') is False


# ==================== 面板与设置页联动 ====================

class TestModeSyncHarness:
    """按主窗口接线方式验证面板菜单与设置页双向同步"""

    @pytest.mark.integration
    def test_panel_menu_through_settings_generates_once_and_logs_once(
        self, make_harness, config, actions,
    ):
        config.set('settings.gradient_mode', 'gradient')
        config.set('settings.gradient_color_space', 'rgb')
        config.set('settings.gradient_color_space_rgb_suspended', False)
        settings, panel = make_harness()
        calls = []
        original = panel._generate_gradient

        def spy():
            calls.append(1)
            original()

        panel._generate_gradient = spy
        actions.clear()

        menu_actions = panel._create_mode_menu().actions()
        assert [action.isChecked() for action in menu_actions] == [False, True, False]
        menu_actions[0].trigger()
        assert len(calls) == 1
        assert settings._gradient_mode == 'shade'
        assert panel._gradient_mode == 'shade'
        assert settings.gradient_mode_card.combo_box.currentData() == 'shade'
        assert settings._gradient_color_space == 'hsb'
        assert panel._color_space == 'hsb'
        assert settings._gradient_color_space_rgb_suspended is True
        assert actions == [('change_gradient_mode', {'mode': 'shade'})]
        assert _menu_checked(panel) == [True, False, False]

        menu_actions = panel._create_mode_menu().actions()
        menu_actions[1].trigger()
        assert len(calls) == 2
        assert panel._gradient_mode == 'gradient'
        assert settings.gradient_mode_card.combo_box.currentData() == 'gradient'
        assert settings._gradient_color_space == 'rgb'
        assert panel._color_space == 'rgb'
        assert settings._gradient_color_space_rgb_suspended is False
        assert actions == [
            ('change_gradient_mode', {'mode': 'shade'}),
            ('change_gradient_mode', {'mode': 'gradient'}),
        ]
        assert _menu_checked(panel) == [False, True, False]

    @pytest.mark.integration
    def test_settings_combo_syncs_panel_and_manual_color_space_wins(
        self, make_harness, config, actions,
    ):
        config.set('settings.gradient_mode', 'gradient')
        config.set('settings.gradient_color_space', 'rgb')
        config.set('settings.gradient_color_space_rgb_suspended', False)
        settings, panel = make_harness()
        actions.clear()

        mode_combo = settings.gradient_mode_card.combo_box
        mode_combo.setCurrentIndex(mode_combo.findData('shade'))
        assert panel._gradient_mode == 'shade'
        assert panel._color_space == 'hsb'
        assert settings._gradient_color_space_rgb_suspended is True

        space_combo = settings.gradient_color_space_card.combo_box
        space_combo.setCurrentIndex(space_combo.findData('hsl'))
        assert settings._gradient_color_space == 'hsl'
        assert panel._color_space == 'hsl'
        assert settings._gradient_color_space_rgb_suspended is False

        menu_actions = panel._create_mode_menu().actions()
        menu_actions[1].trigger()
        assert panel._gradient_mode == 'gradient'
        assert settings._gradient_color_space == 'hsl'
        assert panel._color_space == 'hsl'
        assert settings._gradient_color_space_rgb_suspended is False

        space_logs = [name for name, _ in actions if name == 'change_gradient_color_space']
        mode_logs = [name for name, _ in actions if name == 'change_gradient_mode']
        assert space_logs == ['change_gradient_color_space']
        assert mode_logs == ['change_gradient_mode', 'change_gradient_mode']

    @pytest.mark.ui
    def test_mode_order_is_shade_gradient_three_color(self, make_harness, config):
        """设置页下拉与面板菜单按单色、双色、三色展示，已有配置值仍能定位"""
        config.set('settings.gradient_mode', 'three_color')
        settings, panel = make_harness()
        combo = settings.gradient_mode_card.combo_box
        expected = (
            ('shade', 'settings.gradient_mode_shade'),
            ('gradient', 'settings.gradient_mode_gradient'),
            ('three_color', 'settings.gradient_mode_three_color'),
        )

        assert [combo.itemData(i) for i in range(combo.count())] == [
            mode for mode, _ in expected
        ]
        assert [combo.itemText(i) for i in range(combo.count())] == [
            tr(key) for _, key in expected
        ]
        assert combo.currentData() == 'three_color'
        assert panel._gradient_mode == 'three_color'
        assert _menu_checked(panel) == [False, False, True]

        manager = get_locale_manager()
        original = manager.get_current_language()
        try:
            assert manager.set_language('EN_US') is True
            assert [combo.itemText(i) for i in range(combo.count())] == [
                tr(key) for _, key in expected
            ]
            assert combo.currentData() == 'three_color'
        finally:
            manager.set_language(original)


class TestMainWindowWiring:
    """使用主窗口真实接线方法验证初始配置应用"""

    @pytest.mark.integration
    def test_connect_settings_signals_applies_normalized_gradient_color_space(
        self, qtbot, monkeypatch, config,
    ):
        """面板先于设置页创建时，接线末尾应按设置页归一化后的色彩空间同步面板"""
        config.set('settings.gradient_mode', 'shade')
        config.set('settings.gradient_color_space', 'rgb')
        config.set('settings.gradient_color_space_rgb_suspended', True)
        monkeypatch.setattr(gradient_module, 'get_config_manager', lambda: config)
        monkeypatch.setattr(settings_module, 'get_config_manager', lambda: config)

        panel = GradientGenerationInterface()
        settings = SettingsInterface()
        qtbot.addWidget(panel)
        qtbot.addWidget(settings)

        class FakeMainWindow:
            """只提供设置信号接线所需的最小属性"""

            def __init__(self):
                self._config_manager = config
                self._interfaces = {'gradientGeneration': panel}

            def _get_interface(self, interface_id):
                if interface_id not in self._interfaces:
                    self._interfaces[interface_id] = MagicMock()
                return self._interfaces[interface_id]

            def __getattr__(self, name):
                if name.startswith('_on_'):
                    return lambda *args, **kwargs: None
                raise AttributeError(name)

        MainWindow._connect_settings_signals(FakeMainWindow(), settings)

        assert settings._gradient_color_space == 'hsb'
        assert config.get('settings.gradient_color_space') == 'hsb'
        assert panel._color_space == 'hsb'
        assert panel._gradient_mode == 'shade'


# ==================== HEX 输入交互 ====================

class TestGradientHexInput:
    """HEX 输入：聚焦全选、即时预览、提交、取消与非法处理"""

    @pytest.mark.ui
    def test_programmatic_and_tab_focus_select_all(self, make_panel, qtbot):
        panel = make_panel()
        start_input = panel.start_color_input
        end_input = panel.end_color_input
        assert isinstance(start_input, GradientHexLineEdit)
        assert start_input.maxLength() == 7
        assert start_input.placeholderText() == '#RRGGBB'
        assert start_input.contextMenuPolicy() == Qt.ContextMenuPolicy.NoContextMenu

        _focus_hex_input(qtbot, panel, start_input)
        assert start_input.selectedText() == start_input.text()

        end_input.setFocus()
        qtbot.waitUntil(end_input.hasFocus, timeout=1000)
        qtbot.wait(10)
        assert end_input.selectedText() == end_input.text()

        _focus_hex_input(qtbot, panel, start_input)
        qtbot.keyClick(start_input, Qt.Key.Key_Tab)
        qtbot.waitUntil(end_input.hasFocus, timeout=1000)
        assert end_input.selectedText() == end_input.text()

    @pytest.mark.ui
    def test_mouse_first_click_selects_all_and_second_click_positions_cursor(
        self, make_panel, qtbot, actions,
    ):
        panel = make_panel()
        input_widget = panel.start_color_input
        panel.show()
        panel.activateWindow()
        input_widget.clearFocus()
        original = panel._start_color
        actions.clear()

        qtbot.mouseClick(
            input_widget, Qt.MouseButton.LeftButton,
            pos=QPoint(30, input_widget.height() // 2),
        )
        qtbot.waitUntil(input_widget.hasFocus, timeout=1000)
        assert input_widget.selectedText() == input_widget.text()

        qtbot.mouseClick(
            input_widget, Qt.MouseButton.LeftButton,
            pos=QPoint(30, input_widget.height() // 2),
        )
        assert input_widget.selectedText() == ''

        input_widget.setText('#222222')
        qtbot.keyClick(input_widget, Qt.Key.Key_Escape)
        assert panel._start_color == original
        assert input_widget.text() == original
        assert actions == []

    @pytest.mark.ui
    def test_mouse_click_selects_all_when_focus_arrives_before_press(
        self, make_panel, qtbot
    ):
        """窗口已激活时 Qt 先按鼠标给焦点再派发按下事件，首次点击仍须全选"""
        panel = make_panel()
        input_widget = panel.start_color_input
        panel.show()
        panel.activateWindow()
        qtbot.waitUntil(panel.isActiveWindow, timeout=1000)
        input_widget.clearFocus()
        input_widget.setFocus(Qt.FocusReason.MouseFocusReason)
        qtbot.waitUntil(input_widget.hasFocus, timeout=1000)

        qtbot.mouseClick(
            input_widget, Qt.MouseButton.LeftButton,
            pos=QPoint(30, input_widget.height() // 2),
        )
        assert input_widget.selectedText() == input_widget.text()

        qtbot.mouseClick(
            input_widget, Qt.MouseButton.LeftButton,
            pos=QPoint(30, input_widget.height() // 2),
        )
        assert input_widget.selectedText() == ''

    @pytest.mark.ui
    def test_paste_six_digit_applies_preview_without_log(
        self, make_panel, qtbot, qapp, actions,
    ):
        panel = make_panel()
        input_widget = panel.start_color_input
        _focus_hex_input(qtbot, panel, input_widget)
        actions.clear()
        qapp.clipboard().setText('#A1B2C3')

        qtbot.keyClick(input_widget, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        qtbot.wait(10)

        assert panel._start_color == '#A1B2C3'
        assert input_widget.text() == '#A1B2C3'
        assert panel.start_color_dot._color == '#A1B2C3'
        assert panel.gradient_preview._colors[0] == (161, 178, 195)
        assert panel.card_panel.get_colors()[0]['hex'] == '#A1B2C3'
        assert actions == []

    @pytest.mark.ui
    def test_six_digit_preview_normalizes_and_commit_logs_once(
        self, make_panel, qtbot, actions,
    ):
        panel = make_panel()
        input_widget = panel.start_color_input
        _focus_hex_input(qtbot, panel, input_widget)
        actions.clear()

        input_widget.setText('123456')

        assert input_widget.text() == '#123456'
        assert panel._start_color == '#123456'
        assert panel.start_color_dot._color == '#123456'
        assert panel.gradient_preview._colors[0] == (18, 52, 86)
        assert panel.card_panel.get_colors()[0]['hex'] == '#123456'
        assert panel._save_timer.isActive()
        assert actions == []

        qtbot.keyClick(input_widget, Qt.Key.Key_Return)
        assert not input_widget.hasFocus()
        assert actions == [('change_start_color', {'color': '#123456'})]

    @pytest.mark.ui
    def test_focus_out_commits(self, make_panel, qtbot, actions):
        panel = make_panel()
        start_input = panel.start_color_input
        _focus_hex_input(qtbot, panel, start_input)
        actions.clear()
        start_input.setText('#654321')
        panel.end_color_input.setFocus()
        qtbot.waitUntil(panel.end_color_input.hasFocus, timeout=1000)

        assert panel._start_color == '#654321'
        assert actions == [('change_start_color', {'color': '#654321'})]

    @pytest.mark.ui
    def test_three_digit_submit_expands_and_logs(self, make_panel, qtbot, actions):
        panel = make_panel()
        input_widget = panel.start_color_input
        _focus_hex_input(qtbot, panel, input_widget)
        actions.clear()
        input_widget.setText('#f00')
        assert panel._start_color == DEFAULT_START_COLOR

        qtbot.keyClick(input_widget, Qt.Key.Key_Return)

        assert panel._start_color == '#FF0000'
        assert input_widget.text() == '#FF0000'
        assert panel.start_color_dot._color == '#FF0000'
        assert actions == [('change_start_color', {'color': '#FF0000'})]

    @pytest.mark.ui
    def test_escape_restores_snapshot_without_log(
        self, make_panel, qtbot, actions,
    ):
        panel = make_panel()
        input_widget = panel.start_color_input
        _focus_hex_input(qtbot, panel, input_widget)
        original = panel._start_color
        actions.clear()
        input_widget.setText('#123456')
        assert panel._start_color == '#123456'

        qtbot.keyClick(input_widget, Qt.Key.Key_Escape)

        assert panel._start_color == original
        assert input_widget.text() == original
        assert panel.start_color_dot._color == original
        assert not input_widget.hasFocus()
        assert actions == []

    @pytest.mark.ui
    def test_invalid_restores_snapshot_flashes_and_warns(
        self, make_panel, qtbot, actions, monkeypatch,
    ):
        warnings = []
        monkeypatch.setattr(
            gradient_module, 'HEX_INVALID_FLASH_MS', 100
        )
        monkeypatch.setattr(
            gradient_module.InfoBar, 'warning',
            lambda **kwargs: warnings.append(kwargs),
        )
        panel = make_panel()
        input_widget = panel.start_color_input
        _focus_hex_input(qtbot, panel, input_widget)
        original = panel._start_color
        actions.clear()
        input_widget.setText('#123456')
        input_widget.setText('#12')
        assert panel._start_color == '#123456'

        qtbot.keyClick(input_widget, Qt.Key.Key_Return)

        assert panel._start_color == original
        assert input_widget.text() == original
        assert panel.start_color_dot._color == original
        assert actions == []
        assert input_widget in panel._invalid_hex_inputs
        assert get_invalid_input_border_color().name() in input_widget.styleSheet()
        assert warnings[-1]['title'] == tr('palette_tuning.hex_invalid_title')
        assert warnings[-1]['content'] == tr('palette_tuning.hex_invalid')

        qtbot.wait(150)
        assert input_widget not in panel._invalid_hex_inputs
        assert get_invalid_input_border_color().name() not in input_widget.styleSheet()

    @pytest.mark.ui
    def test_live_preview_clears_undo_stack(self, make_panel, qtbot, monkeypatch):
        panel = make_panel()
        _fill_history(panel, monkeypatch)
        assert panel.undo_button.isEnabled()
        assert panel.redo_button.isEnabled()
        _focus_hex_input(qtbot, panel, panel.start_color_input)

        panel.start_color_input.setText('#123456')

        assert panel._start_color == '#123456'
        assert panel._undo_stack == []
        assert panel._redo_stack == []
        assert not panel.undo_button.isEnabled()
        assert not panel.redo_button.isEnabled()


# ==================== 多语言布局与色点 ====================

class TestGradientPanelLayout:
    """标签不自裁切、颜色行对齐、控制区自适应、色点尺寸与悬停"""

    @pytest.mark.ui
    @pytest.mark.parametrize('language', SUPPORTED_LANGUAGES)
    def test_color_and_steps_labels_fully_visible(self, language, make_panel, qtbot):
        manager = get_locale_manager()
        original = manager.get_current_language()
        try:
            assert manager.set_language(language) is True
            panel = make_panel()
            panel.set_gradient_mode('three_color')
            panel.resize(1000, 650)
            panel.show()
            qtbot.wait(30)

            for label in (
                panel.start_color_label,
                panel.mid_color_label,
                panel.end_color_label,
                panel.steps_label,
            ):
                assert label.isVisible()
                assert label.minimumWidth() == 0
                assert label.width() >= label.sizeHint().width()
            assert panel._control_widget.minimumWidth() == 240
            assert panel._control_widget.maximumWidth() > 240
            assert panel._control_widget.width() >= 240
            control_right = panel._control_widget.mapTo(
                panel._top_widget,
                QPoint(panel._control_widget.width(), 0),
            ).x()
            preview_left = panel.gradient_preview.mapTo(
                panel._top_widget, QPoint(0, 0)
            ).x()
            assert preview_left > control_right
            assert panel.undo_button.isVisible()
            assert panel.redo_button.isVisible()
            assert (
                panel.undo_button.x()
                < panel.redo_button.x()
                < panel.random_button.x()
                < panel.mode_button.x()
            )
        finally:
            manager.set_language(original)

    @pytest.mark.ui
    @pytest.mark.parametrize('language', SUPPORTED_LANGUAGES)
    def test_color_rows_aligned_in_every_language(self, language, make_panel, qtbot):
        manager = get_locale_manager()
        original = manager.get_current_language()
        try:
            assert manager.set_language(language) is True
            panel = make_panel()
            panel.set_gradient_mode('three_color')
            panel.resize(1000, 650)
            panel.show()
            qtbot.wait(30)

            rows = (
                (panel.start_color_dot, panel.start_color_label, panel.start_color_input),
                (panel.mid_color_dot, panel.mid_color_label, panel.mid_color_input),
                (panel.end_color_dot, panel.end_color_label, panel.end_color_input),
            )
            for column in range(3):
                assert len({
                    row[column].mapTo(panel, QPoint(0, 0)).x() for row in rows
                }) == 1
            assert len({label.width() for _, label, _ in rows}) == 1
            for _, label, _ in rows:
                assert label.alignment() == (
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                )
            for row in rows:
                centers = [
                    widget.mapTo(panel, widget.rect().center()).y() for widget in row
                ]
                assert max(centers) - min(centers) <= 1
        finally:
            manager.set_language(original)

    @pytest.mark.ui
    def test_color_rows_visibility_and_alignment_across_modes(self, make_panel, qtbot):
        panel = make_panel()
        panel.resize(1000, 650)
        panel.show()
        qtbot.wait(30)

        rows = {
            'start': (panel.start_color_dot, panel.start_color_label, panel.start_color_input),
            'mid': (panel.mid_color_dot, panel.mid_color_label, panel.mid_color_input),
            'end': (panel.end_color_dot, panel.end_color_label, panel.end_color_input),
        }
        expected = {
            'three_color': ('start', 'mid', 'end'),
            'gradient': ('start', 'end'),
            'shade': ('start',),
        }
        for mode, visible_names in expected.items():
            panel.set_gradient_mode(mode)
            qtbot.wait(30)
            visible_rows = [
                rows[name] for name in ('start', 'mid', 'end') if name in visible_names
            ]
            for name, row in rows.items():
                for widget in row:
                    assert widget.isVisible() is (name in visible_names)
            for column in range(3):
                assert len({
                    row[column].mapTo(panel, QPoint(0, 0)).x() for row in visible_rows
                }) == 1

    @pytest.mark.ui
    def test_long_language_expands_control_and_narrows_preview(
        self, make_panel, qtbot,
    ):
        manager = get_locale_manager()
        original = manager.get_current_language()
        try:
            assert manager.set_language('HY_JT') is True
            panel = make_panel()
            panel.resize(1000, 650)
            panel.show()
            qtbot.wait(30)
            chinese_control_width = panel._control_widget.width()
            chinese_preview_width = panel.gradient_preview.width()

            assert manager.set_language('RU_RU') is True
            qtbot.wait(50)

            assert panel._control_widget.width() > chinese_control_width
            assert panel.gradient_preview.width() < chinese_preview_width
            control_right = panel._control_widget.mapTo(
                panel._top_widget,
                QPoint(panel._control_widget.width(), 0),
            ).x()
            preview_left = panel.gradient_preview.mapTo(
                panel._top_widget, QPoint(0, 0)
            ).x()
            assert preview_left > control_right
        finally:
            manager.set_language(original)

    @pytest.mark.ui
    def test_color_dot_size_hover_and_click(self, qtbot, qapp):
        dot = ColorDot('#FF0000')
        qtbot.addWidget(dot)
        dot.show()
        qtbot.wait(10)

        assert dot.width() == 28
        assert dot.height() == 28
        assert dot.toolTip() == ''
        assert dot.cursor().shape() == Qt.CursorShape.PointingHandCursor
        qapp.sendEvent(dot, QEvent(QEvent.Type.Leave))
        assert not dot._hovering
        normal_image = dot.grab().toImage()

        qapp.sendEvent(dot, QEvent(QEvent.Type.Enter))
        assert dot._hovering
        hover_image = dot.grab().toImage()
        assert hover_image != normal_image

        qapp.sendEvent(dot, QEvent(QEvent.Type.Leave))
        assert not dot._hovering

        with qtbot.waitSignal(dot.clicked, timeout=1000):
            qtbot.mouseClick(dot, Qt.MouseButton.LeftButton)


# ==================== 随机撤销 ====================

class TestGradientUndo:
    """随机撤销与重做、连续回退与前进、历史清空与按钮状态"""

    @pytest.mark.ui
    def test_random_undo_restores_each_step(self, make_panel, monkeypatch, actions):
        results = iter([
            ('#111111', '#222222', [(17, 17, 17), (34, 34, 34)]),
            ('#333333', '#444444', [(51, 51, 51), (68, 68, 68)]),
        ])
        monkeypatch.setattr(
            gradient_module, 'generate_random_gradient',
            lambda steps, color_space: next(results),
        )
        panel = make_panel()
        assert not panel.undo_button.isEnabled()
        assert not panel.redo_button.isEnabled()

        panel.random_button.click()
        assert panel._start_color == '#111111'
        assert panel._end_color == '#222222'
        assert panel.undo_button.isEnabled()
        assert len(panel._undo_stack) == 1

        panel.random_button.click()
        assert panel._start_color == '#333333'
        assert panel._end_color == '#444444'
        assert len(panel._undo_stack) == 2

        panel.undo_button.click()
        assert panel._start_color == '#111111'
        assert panel._end_color == '#222222'
        assert panel.start_color_input.text() == '#111111'
        assert panel.end_color_input.text() == '#222222'
        assert panel.start_color_dot._color == '#111111'
        assert panel.end_color_dot._color == '#222222'
        assert panel.gradient_preview._colors[0] == (17, 17, 17)
        assert panel.card_panel.get_colors()[0]['hex'] == '#111111'
        assert panel.undo_button.isEnabled()
        assert len(panel._undo_stack) == 1

        panel.undo_button.click()
        assert panel._start_color == DEFAULT_START_COLOR
        assert panel._end_color == DEFAULT_END_COLOR
        assert panel.start_color_input.text() == DEFAULT_START_COLOR
        assert panel.end_color_input.text() == DEFAULT_END_COLOR
        assert panel.undo_button.isEnabled() is False
        assert panel._undo_stack == []
        assert panel.redo_button.isEnabled()
        assert len(panel._redo_stack) == 2

        panel.redo_button.click()
        assert panel._start_color == '#111111'
        assert panel._end_color == '#222222'
        assert panel.start_color_input.text() == '#111111'
        assert panel.end_color_input.text() == '#222222'
        assert panel.start_color_dot._color == '#111111'
        assert panel.end_color_dot._color == '#222222'
        assert panel.gradient_preview._colors[0] == (17, 17, 17)
        assert panel.card_panel.get_colors()[0]['hex'] == '#111111'
        assert panel.undo_button.isEnabled()
        assert panel.redo_button.isEnabled()
        assert len(panel._redo_stack) == 1

        panel.redo_button.click()
        assert panel._start_color == '#333333'
        assert panel._end_color == '#444444'
        assert len(panel._undo_stack) == 2
        assert panel._redo_stack == []
        assert not panel.redo_button.isEnabled()
        assert [name for name, _ in actions] == [
            'random_gradient', 'random_gradient',
            'undo_gradient', 'undo_gradient',
            'redo_gradient', 'redo_gradient',
        ]

    @pytest.mark.ui
    def test_undo_restores_three_color_mid_and_position(
        self, make_panel, config, monkeypatch, actions,
    ):
        config.set('settings.gradient_mode', 'three_color')
        config.set('settings.gradient_mid_color', '#445566')
        config.set('settings.gradient_mid_position', 0.7)
        colors = [(17, 17, 17), (34, 34, 34), (51, 51, 51)]
        monkeypatch.setattr(
            gradient_module, 'generate_random_three_color_gradient',
            lambda steps, color_space: ('#111111', '#222222', '#333333', 0.3, colors),
        )
        panel = make_panel()
        panel.random_button.click()
        assert panel._mid_color == '#222222'
        assert panel._mid_position == 0.3

        panel.undo_button.click()

        assert panel._start_color == DEFAULT_START_COLOR
        assert panel._mid_color == '#445566'
        assert panel._end_color == DEFAULT_END_COLOR
        assert panel._mid_position == 0.7
        assert panel.start_color_input.text() == DEFAULT_START_COLOR
        assert panel.mid_color_input.text() == '#445566'
        assert panel.end_color_input.text() == DEFAULT_END_COLOR
        assert panel.mid_color_dot._color == '#445566'
        assert panel.gradient_preview._mid_position == 0.7
        assert actions[-1][0] == 'undo_gradient'

        panel.redo_button.click()

        assert panel._start_color == '#111111'
        assert panel._mid_color == '#222222'
        assert panel._end_color == '#333333'
        assert panel._mid_position == 0.3
        assert panel.mid_color_input.text() == '#222222'
        assert panel.mid_color_dot._color == '#222222'
        assert panel.gradient_preview._mid_position == 0.3
        assert actions[-1][0] == 'redo_gradient'

    @pytest.mark.ui
    def test_undo_after_focus_does_not_commit_random_text(
        self, make_panel, qtbot, monkeypatch, actions,
    ):
        panel = make_panel()
        _add_random_snapshot(panel, monkeypatch)
        _focus_hex_input(qtbot, panel, panel.start_color_input)
        actions.clear()

        panel.undo_button.click()

        assert panel._start_color == DEFAULT_START_COLOR
        assert panel.start_color_input.text() == DEFAULT_START_COLOR
        assert [name for name, _ in actions] == ['undo_gradient']
        assert panel._undo_stack == []
        assert len(panel._redo_stack) == 1
        assert not panel.undo_button.isEnabled()
        assert panel.redo_button.isEnabled()

    @pytest.mark.ui
    def test_redo_after_focus_does_not_commit_undone_text(
        self, make_panel, qtbot, monkeypatch, actions,
    ):
        panel = make_panel()
        _add_random_snapshot(panel, monkeypatch)
        panel.undo_button.click()
        _focus_hex_input(qtbot, panel, panel.start_color_input)
        actions.clear()

        panel.redo_button.click()

        assert panel._start_color == '#111111'
        assert panel.start_color_input.text() == '#111111'
        assert [name for name, _ in actions] == ['redo_gradient']
        assert len(panel._undo_stack) == 1
        assert panel._redo_stack == []
        assert not panel.redo_button.isEnabled()

    @pytest.mark.ui
    def test_new_random_clears_redo_stack(self, make_panel, monkeypatch):
        results = iter([
            ('#111111', '#222222', [(17, 17, 17), (34, 34, 34)]),
            ('#333333', '#444444', [(51, 51, 51), (68, 68, 68)]),
            ('#555555', '#666666', [(85, 85, 85), (102, 102, 102)]),
        ])
        monkeypatch.setattr(
            gradient_module, 'generate_random_gradient',
            lambda steps, color_space: next(results),
        )
        panel = make_panel()
        panel.random_button.click()
        panel.undo_button.click()
        assert panel.redo_button.isEnabled()

        panel.random_button.click()

        assert panel._redo_stack == []
        assert not panel.redo_button.isEnabled()
        assert panel.undo_button.isEnabled()
        assert panel._start_color == '#333333'

    @pytest.mark.ui
    def test_hex_submit_clears_undo_stack(
        self, make_panel, qtbot, monkeypatch,
    ):
        panel = make_panel()
        _fill_history(panel, monkeypatch)
        _focus_hex_input(qtbot, panel, panel.start_color_input)

        panel.start_color_input.setText('#123')
        qtbot.keyClick(panel.start_color_input, Qt.Key.Key_Return)

        assert panel._start_color == '#112233'
        assert panel._undo_stack == []
        assert panel._redo_stack == []
        assert not panel.undo_button.isEnabled()
        assert not panel.redo_button.isEnabled()

    @pytest.mark.ui
    def test_picker_clears_undo_stack(self, make_panel, qtbot, monkeypatch):
        import dialogs

        class FakeColorPickerDialog:
            def __init__(self, rgb, parent):
                pass

            def exec(self):
                return QDialog.DialogCode.Accepted

            def get_color_info(self):
                return {'hex': '#ABCDEF'}

        monkeypatch.setattr(dialogs, 'ColorPickerDialog', FakeColorPickerDialog)
        panel = make_panel()
        _fill_history(panel, monkeypatch)
        panel.show()
        qtbot.wait(10)

        qtbot.mouseClick(panel.start_color_dot, Qt.MouseButton.LeftButton)

        assert panel._start_color == '#ABCDEF'
        assert panel._undo_stack == []
        assert panel._redo_stack == []
        assert not panel.undo_button.isEnabled()
        assert not panel.redo_button.isEnabled()

    @pytest.mark.ui
    def test_steps_and_position_changes_clear_undo_stack(
        self, make_panel, monkeypatch,
    ):
        panel = make_panel()
        _fill_history(panel, monkeypatch)
        panel.steps_slider.setValue(4)
        assert panel._undo_stack == []
        assert panel._redo_stack == []
        assert not panel.undo_button.isEnabled()
        assert not panel.redo_button.isEnabled()

        _fill_history(panel, monkeypatch)
        panel._on_preview_mid_position_changed(0.75)
        assert panel._undo_stack == []
        assert panel._redo_stack == []
        assert not panel.undo_button.isEnabled()
        assert not panel.redo_button.isEnabled()

    @pytest.mark.ui
    def test_mode_and_color_space_changes_clear_undo_stack(
        self, make_panel, monkeypatch,
    ):
        panel = make_panel()
        _fill_history(panel, monkeypatch)
        panel.set_gradient_mode('three_color')
        assert panel._undo_stack == []
        assert panel._redo_stack == []
        assert not panel.undo_button.isEnabled()
        assert not panel.redo_button.isEnabled()

        _fill_history(panel, monkeypatch)
        panel.set_color_space('hsl')
        assert panel._undo_stack == []
        assert panel._redo_stack == []
        assert not panel.undo_button.isEnabled()
        assert not panel.redo_button.isEnabled()

    @pytest.mark.ui
    def test_undo_stack_not_persisted(self, make_panel, qtbot, monkeypatch):
        panel = make_panel()
        _fill_history(panel, monkeypatch)
        panel.flush_save()

        restored = make_panel()

        assert restored._undo_stack == []
        assert restored._redo_stack == []
        assert not restored.undo_button.isEnabled()
        assert not restored.redo_button.isEnabled()

    @pytest.mark.ui
    def test_history_button_texts_follow_language(self, make_panel):
        manager = get_locale_manager()
        original = manager.get_current_language()
        panel = make_panel()
        try:
            for language in SUPPORTED_LANGUAGES:
                assert manager.set_language(language) is True
                assert panel.undo_button.text() == tr('gradient_generation.undo')
                assert panel.redo_button.text() == tr('gradient_generation.redo')
        finally:
            manager.set_language(original)


# ==================== 色卡复用与视觉标记 ====================

class TestGradientCardPanelReuse:
    """色卡复用、增删差额、行式重排与居中/滚动"""

    @pytest.mark.ui
    def test_same_count_reuses_card_instances(self, qtbot):
        panel = GradientCardPanel()
        qtbot.addWidget(panel)
        panel.set_colors([(255, 0, 0), (0, 255, 0), (0, 0, 255)])
        cards = list(panel._cards)

        second = [(10, 20, 30), (40, 50, 60), (70, 80, 90)]
        panel.set_colors(second)

        assert len(panel._cards) == len(cards)
        assert all(current is old for current, old in zip(panel._cards, cards))
        assert [info['rgb'] for info in panel.get_colors()] == second

    @pytest.mark.ui
    def test_count_changes_add_and_remove_only_difference(self, qtbot):
        panel = GradientCardPanel()
        qtbot.addWidget(panel)
        panel.set_colors([(i, i, i) for i in range(1, 4)])
        original = list(panel._cards)

        panel.set_colors([(i, i, i) for i in range(1, 8)])
        assert len(panel._cards) == 7
        assert all(panel._cards[i] is original[i] for i in range(3))
        columns = calculate_grid_columns(7)
        rows = _card_rows(panel)
        assert [len(row) for row in rows] == [columns, 7 - columns]
        assert [card for row in rows for card in row] == panel._cards
        assert [info['rgb'] for info in panel.get_colors()] == [
            (i, i, i) for i in range(1, 8)
        ]

        remaining = list(panel._cards)
        panel.set_colors([(i, i, i) for i in range(1, 6)])
        assert len(panel._cards) == 5
        assert all(panel._cards[i] is remaining[i] for i in range(5))
        for removed in remaining[5:]:
            assert removed not in panel._cards
            assert not hasattr(removed, '_theme_connection')

    @pytest.mark.ui
    def test_rows_follow_column_count(self, qtbot):
        panel = GradientCardPanel()
        qtbot.addWidget(panel)
        panel.set_colors([(i, i, i) for i in range(12)])
        assert [len(row) for row in _card_rows(panel)] == [6, 6]

        panel.set_colors([(i, i, i) for i in range(5)])
        rows = _card_rows(panel)
        assert [len(row) for row in rows] == [5]
        assert rows[0] == panel._cards

    @pytest.mark.ui
    def test_last_row_cards_stretch_to_fill_width(self, qtbot):
        panel = GradientCardPanel()
        qtbot.addWidget(panel)
        panel.resize(900, 500)
        panel.show()
        panel.set_colors([(i, i, i) for i in range(8)])
        qtbot.wait(30)

        rows = _card_rows(panel)
        assert [len(row) for row in rows] == [5, 3]
        assert rows[1][0].width() > rows[0][0].width()
        first_total = sum(card.width() for card in rows[0]) + 4 * 10
        last_total = sum(card.width() for card in rows[1]) + 2 * 10
        assert abs(first_total - last_total) <= 2

    @pytest.mark.ui
    def test_new_cards_inherit_hex_and_mode_settings(self, qtbot):
        panel = GradientCardPanel()
        qtbot.addWidget(panel)
        panel.set_colors([(1, 2, 3), (4, 5, 6)])
        panel.set_hex_visible(False)
        panel.set_color_modes(['HSL', 'RGB'])

        panel.set_colors([(1, 2, 3), (4, 5, 6), (7, 8, 9), (10, 11, 12)])

        assert len(panel._cards) == 4
        for card in panel._cards:
            assert card.hex_container.isHidden()
            assert card._color_modes == ['HSL', 'RGB']
            assert card.mode_container_1._mode == 'HSL'
            assert card.mode_container_2._mode == 'RGB'

    @pytest.mark.ui
    def test_rows_centered_when_short_and_scrolls_when_overflow(self, qtbot):
        panel = GradientCardPanel()
        qtbot.addWidget(panel)
        panel.resize(700, 700)
        panel.show()
        panel.set_colors([(i, i, i) for i in range(3)])
        qtbot.wait(30)

        rows = _card_rows(panel)
        top_gap = rows[0][0].mapTo(panel.cards_container, QPoint(0, 0)).y()
        last_card = rows[-1][0]
        last_bottom = last_card.mapTo(
            panel.cards_container, QPoint(0, last_card.height())
        ).y()
        bottom_gap = panel.cards_container.height() - last_bottom
        assert top_gap > 0
        assert abs(top_gap - bottom_gap) <= 2

        panel.resize(700, 260)
        panel.set_colors([(i, i, i) for i in range(12)])
        qtbot.wait(30)
        assert panel.scroll_area.verticalScrollBar().maximum() > 0


class TestColorCardBaseMarkerAndCopy:
    """基准色描边样式与复制成功提示本地化"""

    @pytest.mark.ui
    def test_base_marker_style_persists_and_clears(self, qtbot):
        card = ColorCard(0)
        qtbot.addWidget(card)
        assert card._base_marker is False
        assert 'border:' not in card.color_block.styleSheet()

        card.set_color(get_color_info(255, 0, 0))
        assert 'border:' not in card.color_block.styleSheet()

        accent = get_accent_color().name()
        card.set_base_marker(True)
        assert f'border: 2px solid {accent}' in card.color_block.styleSheet()

        card.set_color(get_color_info(0, 255, 0))
        assert f'border: 2px solid {accent}' in card.color_block.styleSheet()

        qconfig.themeChangedFinished.emit()
        assert f'border: 2px solid {accent}' in card.color_block.styleSheet()

        card.clear()
        style = card.color_block.styleSheet()
        assert f'border: 2px solid {accent}' in style
        assert 'background-color' in style

        card.set_base_marker(False)
        assert 'border:' not in card.color_block.styleSheet()

    @pytest.mark.ui
    @pytest.mark.parametrize('language', SUPPORTED_LANGUAGES)
    def test_copy_success_follows_language(self, qtbot, monkeypatch, qapp, language):
        calls = {}

        def fake_success(**kwargs):
            calls.update(kwargs)

        monkeypatch.setattr(cards_module.InfoBar, 'success', fake_success)
        manager = get_locale_manager()
        original = manager.get_current_language()
        try:
            assert manager.set_language(language) is True
            card = ColorCard(0)
            qtbot.addWidget(card)
            card.set_color(get_color_info(255, 0, 0))

            card._copy_hex_to_clipboard()

            assert qapp.clipboard().text() == '#FF0000'
            assert calls['title'] == tr('messages.copy_success.title')
            assert calls['content'] == tr(
                'messages.copy_success.content', value='#FF0000'
            )
            assert calls['title'] != 'messages.copy_success.title'
            if language == 'EN_US':
                assert '已复制' not in calls['title']
                assert '已复制' not in calls['content']
        finally:
            manager.set_language(original)


class TestGradientShadeBaseMarker:
    """单色基准色标记随颜色/随机/主题变化，其他模式清除"""

    @staticmethod
    def _assert_single_marker(panel):
        cards = panel.card_panel._cards
        marked = [
            index for index, card in enumerate(cards) if card._base_marker
        ]
        assert len(marked) == 1
        marked_index = marked[0]
        assert cards[marked_index]._hex_value == panel._start_color.upper()
        accent = get_accent_color().name()
        for index, card in enumerate(cards):
            style = card.color_block.styleSheet()
            if index == marked_index:
                assert f'border: 2px solid {accent}' in style
            else:
                assert 'border:' not in style

    @pytest.mark.ui
    def test_shade_marker_tracks_base_and_other_modes_clear(self, make_panel):
        panel = make_panel()
        panel.set_gradient_mode('shade')
        self._assert_single_marker(panel)

        panel._apply_color('_start_color', '#00FF00')
        self._assert_single_marker(panel)

        for mode in ('gradient', 'three_color'):
            panel.set_gradient_mode(mode)
            assert not any(card._base_marker for card in panel.card_panel._cards)

        panel.set_gradient_mode('shade')
        self._assert_single_marker(panel)

    @pytest.mark.ui
    def test_random_shade_marks_new_base(self, make_panel, monkeypatch):
        base_hex = '#ABCDEF'
        base_rgb = tuple(int(base_hex[i:i + 2], 16) for i in (1, 3, 5))
        colors = [(1, 2, 3), (4, 5, 6), base_rgb, (7, 8, 9)]
        monkeypatch.setattr(
            gradient_module, 'generate_random_lightness_shade',
            lambda steps, color_space: (base_hex, colors),
        )
        panel = make_panel()
        panel.set_gradient_mode('shade')

        panel.random_button.click()

        marked = [
            index for index, card in enumerate(panel.card_panel._cards)
            if card._base_marker
        ]
        assert marked == [2]
        assert panel._current_colors == colors

    @pytest.mark.ui
    def test_marker_survives_reuse_and_theme_refresh(self, make_panel):
        panel = make_panel()
        panel.set_gradient_mode('shade')
        cards = list(panel.card_panel._cards)

        panel._apply_color('_start_color', '#123456')

        assert len(panel.card_panel._cards) == len(cards)
        assert all(
            current is old for current, old in zip(panel.card_panel._cards, cards)
        )
        self._assert_single_marker(panel)
        qconfig.themeChangedFinished.emit()
        self._assert_single_marker(panel)


class TestGradientPreviewStyle:
    """预览条圆角、边框、握把及悬停/拖拽状态"""

    @staticmethod
    def _show_preview(qtbot, colors, mid_position):
        preview = GradientPreviewWidget()
        qtbot.addWidget(preview)
        preview.resize(300, 160)
        preview.set_colors(colors, mid_position=mid_position)
        preview.show()
        qtbot.wait(20)
        return preview

    @staticmethod
    def _pixel(image, preview, x, y):
        """按设备像素比把逻辑坐标换算为图像物理像素"""
        scale = preview.devicePixelRatioF()
        return image.pixelColor(round(x * scale), round(y * scale))

    @staticmethod
    def _send_mouse(qapp, widget, event_type, pos, *,
                    button=Qt.MouseButton.NoButton,
                    buttons=Qt.MouseButton.NoButton):
        event = QMouseEvent(
            event_type,
            QPointF(pos),
            QPointF(widget.mapToGlobal(pos)),
            button,
            buttons,
            Qt.KeyboardModifier.NoModifier,
        )
        qapp.sendEvent(widget, event)

    @pytest.mark.ui
    def test_rounded_border_and_grip_rendering(self, qtbot, qapp):
        preview = self._show_preview(
            qtbot, [(255, 0, 0), (0, 255, 0), (0, 0, 255)], 0.5
        )
        qapp.sendEvent(preview, QEvent(QEvent.Type.Leave))
        image = preview.grab().toImage()

        assert self._pixel(image, preview, 150, 0) == get_border_color()
        assert self._pixel(image, preview, 0, 80) == get_border_color()
        corner = self._pixel(image, preview, 0, 0)
        inner = self._pixel(image, preview, 3, 3)
        assert corner != inner
        assert inner.red() > 200

        assert self._pixel(image, preview, 150, 10) == QColor(255, 255, 255)
        assert self._pixel(image, preview, 150, 2) != QColor(255, 255, 255)

    @pytest.mark.ui
    def test_hover_and_drag_feedback(self, qtbot, qapp):
        preview = self._show_preview(
            qtbot, [(255, 0, 0), (0, 255, 0), (0, 0, 255)], 0.5
        )
        qapp.sendEvent(preview, QEvent(QEvent.Type.Leave))
        normal = preview.grab().toImage()
        indicator_x = preview._get_indicator_x()

        self._send_mouse(
            qapp, preview, QEvent.Type.MouseMove, QPoint(indicator_x, 80)
        )
        assert preview._hovering
        assert preview.cursor().shape() == Qt.CursorShape.SizeHorCursor
        hover = preview.grab().toImage()
        assert hover != normal

        self._send_mouse(
            qapp, preview, QEvent.Type.MouseMove, QPoint(indicator_x + 40, 80)
        )
        assert not preview._hovering
        assert preview.cursor().shape() == Qt.CursorShape.ArrowCursor

        self._send_mouse(
            qapp, preview, QEvent.Type.MouseMove, QPoint(indicator_x, 80)
        )
        self._send_mouse(
            qapp, preview, QEvent.Type.MouseButtonPress, QPoint(indicator_x, 80),
            button=Qt.MouseButton.LeftButton, buttons=Qt.MouseButton.LeftButton,
        )
        assert preview._dragging
        drag = preview.grab().toImage()
        assert drag != hover
        assert self._pixel(drag, preview, indicator_x, 10) == get_accent_color()

        self._send_mouse(
            qapp, preview, QEvent.Type.MouseButtonRelease, QPoint(indicator_x, 80),
            button=Qt.MouseButton.LeftButton,
        )
        assert not preview._dragging
        assert preview._hovering
        qapp.sendEvent(preview, QEvent(QEvent.Type.Leave))
        assert not preview._hovering

    @pytest.mark.ui
    def test_hit_area_snapping_and_signal_unchanged(self, qtbot, qapp):
        preview = self._show_preview(
            qtbot,
            [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (0, 255, 255)],
            0.25,
        )
        indicator_x = preview._get_indicator_x()
        assert indicator_x == 75
        assert preview._is_on_indicator(QPoint(indicator_x + 15, 120))
        assert not preview._is_on_indicator(QPoint(indicator_x + 16, 120))

        self._send_mouse(
            qapp, preview, QEvent.Type.MouseButtonPress,
            QPoint(indicator_x + 16, 120),
            button=Qt.MouseButton.LeftButton, buttons=Qt.MouseButton.LeftButton,
        )
        assert not preview._dragging
        self._send_mouse(
            qapp, preview, QEvent.Type.MouseButtonRelease,
            QPoint(indicator_x + 16, 120),
            button=Qt.MouseButton.LeftButton,
        )

        received = []
        preview.mid_position_changed.connect(received.append)
        self._send_mouse(
            qapp, preview, QEvent.Type.MouseButtonPress, QPoint(indicator_x, 120),
            button=Qt.MouseButton.LeftButton, buttons=Qt.MouseButton.LeftButton,
        )
        assert preview._dragging
        self._send_mouse(
            qapp, preview, QEvent.Type.MouseMove, QPoint(indicator_x * 3, 120),
            buttons=Qt.MouseButton.LeftButton,
        )
        self._send_mouse(
            qapp, preview, QEvent.Type.MouseButtonRelease,
            QPoint(indicator_x * 3, 120),
            button=Qt.MouseButton.LeftButton,
        )
        assert received
        assert received[-1] == pytest.approx(0.75)
        assert preview._mid_position == pytest.approx(0.75)


class TestGradientCopyOutput:
    """整组复制：复制全部色值与复制 CSS 渐变"""

    @pytest.fixture
    def infobar_calls(self, monkeypatch):
        """记录复制成功提示的参数"""
        calls = []
        monkeypatch.setattr(
            gradient_module.InfoBar, 'success', lambda **kwargs: calls.append(kwargs)
        )
        return calls

    @pytest.fixture
    def clipboard(self, monkeypatch):
        """替换剪贴板写入目标，避免原生 Windows 剪贴板被其他进程临时占用导致偶发失败"""
        recorder = MagicMock()
        monkeypatch.setattr(
            gradient_module, 'QApplication', MagicMock(clipboard=lambda: recorder)
        )
        return recorder

    @staticmethod
    def _card_hex_values(panel) -> list[str]:
        return [info['hex'] for info in panel.card_panel.get_colors()]

    @pytest.mark.ui
    def test_copy_button_sits_right_of_mode_button(self, make_panel, qtbot, monkeypatch):
        panel = make_panel()
        panel.show()
        assert panel.copy_button.isVisible()
        assert panel.copy_button.x() > panel.mode_button.x()
        menu = panel._create_copy_menu()
        assert isinstance(menu, RoundMenu)
        assert [action.text() for action in menu.actions()] == [
            tr('gradient_generation.copy_all'),
            tr('gradient_generation.copy_css'),
        ]
        shown = []
        monkeypatch.setattr(
            RoundMenu, 'exec',
            lambda self, pos: shown.append([action.text() for action in self.actions()]),
        )
        qtbot.mouseClick(panel.copy_button, Qt.MouseButton.LeftButton)
        assert shown == [[
            tr('gradient_generation.copy_all'),
            tr('gradient_generation.copy_css'),
        ]]

    @pytest.mark.ui
    def test_copy_all_colors_matches_cards(self, make_panel, clipboard, infobar_calls):
        panel = make_panel()
        expected = self._card_hex_values(panel)
        assert len(expected) >= 2
        assert all(re.fullmatch(r'#[0-9A-F]{6}', value) for value in expected)

        panel._copy_all_colors()

        clipboard.setText.assert_called_once_with(' '.join(expected))
        assert infobar_calls[-1]['title'] == tr('messages.copy_success.title')
        assert infobar_calls[-1]['content'] == tr(
            'palette_management.palette_copied', count=len(expected)
        )

    @pytest.mark.ui
    @pytest.mark.parametrize('mode', ['gradient', 'three_color', 'shade'])
    def test_copy_css_gradient_covers_every_mode(
        self, make_panel, clipboard, infobar_calls, mode
    ):
        panel = make_panel()
        panel.set_gradient_mode(mode)
        expected = self._card_hex_values(panel)
        assert len(expected) >= 2

        panel._copy_css_gradient()

        clipboard.setText.assert_called_once()
        css = clipboard.setText.call_args.args[0]
        assert css == build_css_gradient(expected)
        stops = css[len('background: linear-gradient(90deg, '):-2].split(', ')
        assert len(stops) == len(expected)
        for index, (stop, hex_value) in enumerate(zip(stops, expected)):
            color, percent = stop.rsplit(' ', 1)
            assert re.fullmatch(r'#[0-9A-F]{6}', color)
            assert color == hex_value.upper()
            expected_percent = index / (len(expected) - 1) * 100
            # 百分比按两位小数输出，允许舍入误差
            assert float(percent.rstrip('%')) == pytest.approx(expected_percent, abs=0.01)
        assert infobar_calls[-1]['title'] == tr('messages.copy_success.title')
        assert infobar_calls[-1]['content'] == tr('gradient_generation.css_copied')

    @pytest.mark.unit
    @pytest.mark.parametrize('count,percentages', [
        (2, ['0%', '100%']),
        (3, ['0%', '50%', '100%']),
        (4, ['0%', '33.33%', '66.67%', '100%']),
        (6, ['0%', '20%', '40%', '60%', '80%', '100%']),
    ])
    def test_css_builder_trims_percent_decimals(self, count, percentages):
        colors = [f'#{(index * 11):02X}0000' for index in range(count)]
        css = build_css_gradient(colors)
        assert css.startswith('background: linear-gradient(90deg, ')
        assert css.endswith(');')
        stops = css[len('background: linear-gradient(90deg, '):-2].split(', ')
        assert [stop.rsplit(' ', 1)[1] for stop in stops] == percentages

    @pytest.mark.ui
    def test_copy_keeps_panel_state_and_skips_empty(
        self, make_panel, clipboard, infobar_calls
    ):
        panel = make_panel()
        before = self._card_hex_values(panel)
        panel._copy_all_colors()
        panel._copy_css_gradient()
        assert self._card_hex_values(panel) == before
        assert panel._gradient_mode == 'gradient'
        assert panel._undo_stack == []
        assert panel._redo_stack == []
        assert clipboard.setText.call_count == 2

        calls_after_copy = len(infobar_calls)
        clipboard.setText.reset_mock()
        panel.card_panel.set_colors([])
        panel._copy_all_colors()
        panel._copy_css_gradient()
        clipboard.setText.assert_not_called()
        assert len(infobar_calls) == calls_after_copy

    @pytest.mark.ui
    @pytest.mark.parametrize('language', SUPPORTED_LANGUAGES)
    def test_copy_menu_and_message_follow_language(
        self, make_panel, clipboard, infobar_calls, language
    ):
        manager = get_locale_manager()
        original = manager.get_current_language()
        try:
            assert manager.set_language(language) is True
            panel = make_panel()
            menu_labels = [
                action.text() for action in panel._create_copy_menu().actions()
            ]
            assert menu_labels == [
                tr('gradient_generation.copy_all'),
                tr('gradient_generation.copy_css'),
            ]
            assert menu_labels[0] != 'gradient_generation.copy_all'
            panel._copy_css_gradient()
            assert infobar_calls[-1]['content'] == tr('gradient_generation.css_copied')
            assert infobar_calls[-1]['content'] != 'gradient_generation.css_copied'
        finally:
            manager.set_language(original)


@pytest.mark.unit
def test_copy_text_present_in_all_locales():
    """六个语言包均登记整组输出的三条文案"""
    expected = {
        'HY_JT': ('复制全部色值', '复制 CSS 渐变', 'CSS 渐变已复制到剪贴板'),
        'HY_FT': ('複製全部色值', '複製 CSS 漸變', 'CSS 漸變已複製到剪貼簿'),
        'EN_US': (
            'Copy All HEX Values',
            'Copy CSS Gradient',
            'CSS gradient copied to clipboard',
        ),
        'JA_JP': (
            'すべての色値をコピー',
            'CSS グラデーションをコピー',
            'CSS グラデーションをクリップボードにコピーしました',
        ),
        'FR_FR': (
            'Copier toutes les valeurs HEX',
            'Copier le dégradé CSS',
            'Dégradé CSS copié dans le presse-papiers',
        ),
        'RU_RU': (
            'Копировать все значения HEX',
            'Копировать CSS-градиент',
            'CSS-градиент скопирован в буфер обмена',
        ),
    }
    locales_dir = Path(__file__).resolve().parents[1] / 'locales'
    for language, texts in expected.items():
        with (locales_dir / f'{language}.toml').open('rb') as file:
            data = tomllib.load(file)
        section = data['gradient_generation']
        assert (
            section['copy_all'], section['copy_css'], section['css_copied']
        ) == texts


@pytest.mark.unit
def test_undo_text_present_in_all_locales():
    """六个语言包均登记渐变撤销文案"""
    expected = {
        'HY_JT': '撤销',
        'HY_FT': '撤銷',
        'EN_US': 'Undo',
        'JA_JP': '元に戻す',
        'FR_FR': 'Annuler',
        'RU_RU': 'Отменить',
    }
    locales_dir = Path(__file__).resolve().parents[1] / 'locales'
    for language, text in expected.items():
        with (locales_dir / f'{language}.toml').open('rb') as file:
            data = tomllib.load(file)
        assert data['gradient_generation']['undo'] == text


@pytest.mark.unit
def test_redo_text_present_in_all_locales():
    """六个语言包均登记渐变重做文案"""
    expected = {
        'HY_JT': '重做',
        'HY_FT': '重做',
        'EN_US': 'Redo',
        'JA_JP': 'やり直す',
        'FR_FR': 'Rétablir',
        'RU_RU': 'Повторить',
    }
    locales_dir = Path(__file__).resolve().parents[1] / 'locales'
    for language, text in expected.items():
        with (locales_dir / f'{language}.toml').open('rb') as file:
            data = tomllib.load(file)
        assert data['gradient_generation']['redo'] == text
