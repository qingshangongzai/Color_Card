"""色相群列表控件：窄高度只显示完整块、展开可达、resize 保状态与主题刷新

离屏 Qt：不启动主程序、不访问开发者桌面；控件不 show()，用布局几何与
隐藏标志断言，避免在开发机弹出真实窗口。
"""

import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import colorsys

import numpy as np
import pytest

import ui.color_distribution_charts  # noqa: F401  先加载 ui 子模块，绕开 ui/dialogs 包初始化互引
from core import color_distribution as e
from dialogs.color_distribution_dialog import ColorDistributionDialog
from ui.color_distribution_charts import HueGroupsWidget
from utils import get_locale_manager


@pytest.fixture(autouse=True)
def _load_locale():
    """加载简体中文词条，测试结束后恢复原语言，避免污染其他测试"""
    manager = get_locale_manager()
    previous = manager.get_current_language()
    manager.load_language('HY_JT')
    yield
    manager.load_language(previous)


def _rgb(hue: float) -> tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb(hue / 360.0, 0.8, 0.9)
    return (round(r * 255), round(g * 255), round(b * 255))


def _many_groups_view() -> dict:
    """五个独立群的视图模型（用于验证按高度截断与展开）"""
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    for index, hue in enumerate((0.0, 72.0, 144.0, 216.0, 288.0)):
        img[index * 20:(index + 1) * 20] = _rgb(hue)
    return ColorDistributionDialog._hue_groups_view(e.analyze_hue_groups(img))


def _other_view() -> dict:
    """含其他彩色方向段的视图模型（弱候选合并为其他彩色）"""
    img = np.full((100, 100, 3), (0, 0, 255), dtype=np.uint8)
    img.reshape(-1, 3)[:50] = (255, 0, 0)
    return ColorDistributionDialog._hue_groups_view(e.analyze_hue_groups(img))


def _build_widget(qtbot, view: dict, width: int = 360,
                  height: int = 300) -> HueGroupsWidget:
    """按给定尺寸建立控件并完成首次布局（不 show，避免占用桌面）"""
    widget = HueGroupsWidget()
    qtbot.addWidget(widget)
    widget.resize(width, height)
    widget.layout().activate()
    widget.update_data(view)
    widget.layout().activate()
    return widget


def _visible_blocks(widget: HueGroupsWidget) -> list[int]:
    return [index for index, block in enumerate(widget._blocks)
            if not block.isHidden()]


def test_widget_keeps_minimum_size(qtbot):
    """与旧列表同接口：最小 200×160，可扩展尺寸策略"""
    widget = HueGroupsWidget()
    qtbot.addWidget(widget)
    assert widget.minimumWidth() == 200
    assert widget.minimumHeight() == 160


def test_narrow_height_shows_only_complete_blocks(qtbot):
    """窄高度只显示完整块，被隐藏的完整块数写入展开按钮"""
    view = _many_groups_view()
    widget = _build_widget(qtbot, view)
    total = len(view['blocks'])
    visible = _visible_blocks(widget)
    assert 0 < len(visible) < total
    assert not widget._toggle.isHidden()
    assert widget._toggle.text() == view['labels']['expand_remaining'].format(
        n=total - len(visible))
    for index, block in enumerate(widget._blocks):
        if index not in visible:
            assert block.isHidden()


def test_fit_reserves_expand_button_height(qtbot, monkeypatch):
    """出现展开按钮时预留按钮高度，最后可见块不被视口裁掉"""
    widget = HueGroupsWidget()
    qtbot.addWidget(widget)
    monkeypatch.setattr(widget, '_content_size', lambda: (360, 320))
    monkeypatch.setattr(widget, '_block_height', lambda block, width: 100)
    widget.update_data(_many_groups_view())
    assert not widget._toggle.isHidden()
    reserved = widget._toggle.sizeHint().height() + widget._OUTER_SPACING
    visible = [block for block in widget._blocks if not block.isHidden()]
    total = 100 * len(visible) + widget._GAP * (len(visible) - 1)
    assert total <= 320 - reserved


def test_expand_all_shows_every_block(qtbot):
    """点击展开其余项后，全部顶层块可见且滚动区承载完整内容"""
    view = _many_groups_view()
    widget = _build_widget(qtbot, view)
    widget._toggle.click()
    assert _visible_blocks(widget) == list(range(len(view['blocks'])))
    assert widget._toggle.isHidden()
    assert widget._scroll.verticalScrollBar().maximum() >= 0


def test_block_details_expand_and_survive_resize(qtbot):
    """详情与方向段行内展开，resize 不收回已展开结果"""
    view = _many_groups_view()
    widget = _build_widget(qtbot, view)
    block = widget._blocks[0]
    assert block._details.isHidden()
    block._toggle.click()
    assert not block._details.isHidden()
    assert all(not row._details.isHidden() for row in block._rows)
    widget.resize(500, 500)
    widget.layout().activate()
    assert not block._details.isHidden()
    block._toggle.click()
    assert block._details.isHidden()


def test_other_block_segments_reachable(qtbot):
    """其他彩色块展开后方向段行可见，父级不显示统一色块"""
    view = _other_view()
    widget = _build_widget(qtbot, view)
    kinds = [block['kind'] for block in view['blocks']]
    index = kinds.index('other')
    block = widget._blocks[index]
    assert block._collapsed_sections
    block._toggle.click()
    assert all(not section.isHidden() for section in block._collapsed_sections)
    assert block._rows


def test_new_view_resets_expansion_state(qtbot):
    """换图后重新注入视图：展开状态与显示全部标记重置"""
    view = _many_groups_view()
    widget = _build_widget(qtbot, view)
    widget._toggle.click()
    widget._blocks[0]._toggle.click()
    single = ColorDistributionDialog._hue_groups_view(
        e.analyze_hue_groups(np.full((32, 32, 3), 128, dtype=np.uint8)))
    widget.update_data(single)
    widget.layout().activate()
    assert widget._show_all is False
    assert widget._toggle.isHidden()
    assert _visible_blocks(widget) == [0]
    assert widget._blocks[0]._details.isHidden()


def test_theme_refresh_updates_rows(qtbot):
    """主题刷新不抛异常，且重设文字与按钮样式"""
    widget = _build_widget(qtbot, _many_groups_view())
    widget.update_theme()
    assert 'color:' in widget._title_text.styleSheet()
    assert 'color:' in widget._toggle.styleSheet()
    for block in widget._blocks:
        assert 'color:' in block._toggle.styleSheet()
