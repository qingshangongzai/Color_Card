"""色相群列表控件：占比条、单开手风琴、条目详情与主题刷新

离屏 Qt：不启动主程序；离屏 QPA 下 show() 不会出现在开发者桌面，用于
事件传播与几何断言。
"""

import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import colorsys

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

import ui.color_distribution_charts  # noqa: F401  先加载 ui 子模块，绕开 ui/dialogs 包初始化互引
from core import color_distribution as e
from dialogs.color_distribution_dialog import ColorDistributionDialog
from ui.color_distribution_charts import HueGroupsWidget
from utils import get_locale_manager, tr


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
    """五个独立群的视图模型（用于验证全部行可达与滚动）"""
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    for index, hue in enumerate((0.0, 72.0, 144.0, 216.0, 288.0)):
        img[index * 20:(index + 1) * 20] = _rgb(hue)
    return ColorDistributionDialog._hue_groups_view(e.analyze_hue_groups(img))


def _other_view() -> dict:
    """含其他彩色方向段的视图模型（弱候选合并为其他彩色）"""
    img = np.full((100, 100, 3), (0, 0, 255), dtype=np.uint8)
    img.reshape(-1, 3)[:50] = (255, 0, 0)
    return ColorDistributionDialog._hue_groups_view(e.analyze_hue_groups(img))


def _neutral_view() -> dict:
    """全灰图的视图模型（只有近中性及极暗内容行）"""
    img = np.full((32, 32, 3), 128, dtype=np.uint8)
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


def test_widget_keeps_minimum_size(qtbot):
    """最小 200×160，可扩展尺寸策略"""
    widget = HueGroupsWidget()
    qtbot.addWidget(widget)
    assert widget.minimumWidth() == 200
    assert widget.minimumHeight() == 160


def test_all_rows_are_built_without_height_truncation(qtbot):
    """全部顶层行都进入滚动区，不按高度隐藏"""
    view = _many_groups_view()
    widget = _build_widget(qtbot, view, height=160)
    assert len(widget._rows) == len(view['blocks'])
    assert all(not row.isHidden() for row in widget._rows)
    assert widget._scroll.widgetResizable()
    assert widget._scroll.widget() is widget._content


def test_share_bar_matches_view_segments(qtbot):
    """占比条段数与视图一致，悬停前即显示"""
    view = _many_groups_view()
    widget = _build_widget(qtbot, view)
    assert len(widget._bar._segments) == len(view['share_bar'])
    assert not widget._bar.isHidden()


def test_row_toggle_is_single_open_accordion(qtbot):
    """整行展开详情，展开另一行时上一行自动收起"""
    widget = _build_widget(qtbot, _many_groups_view())
    first, second = widget._rows[0], widget._rows[1]
    assert first._details.isHidden()
    first.toggle()
    assert not first._details.isHidden()
    second.toggle()
    assert not second._details.isHidden()
    assert first._details.isHidden()


def test_item_details_toggle_inside_expanded_row(qtbot):
    """展开行后，构成条目可单独展开彩度与保留依据"""
    widget = _build_widget(qtbot, _many_groups_view())
    row = widget._rows[0]
    row.toggle()
    item = row._items[0]
    assert item._expandable
    assert item._details.isHidden()
    item.toggle()
    assert not item._details.isHidden()
    item.toggle()
    assert item._details.isHidden()


def test_other_row_reaches_segments_on_expand(qtbot):
    """其他彩色行展开后方向段小节与条目可见"""
    view = _other_view()
    widget = _build_widget(qtbot, view)
    index = [block['kind'] for block in view['blocks']].index('other')
    row = widget._rows[index]
    row.toggle()
    titles = [section['title'] for section in view['blocks'][index]['sections']]
    assert row._items
    assert tr('color_distribution.hue_group_segments_title') in titles


def test_new_view_resets_expansion_state(qtbot):
    """换图后重新注入视图：行展开状态重置"""
    widget = _build_widget(qtbot, _many_groups_view())
    widget._rows[0].toggle()
    single = ColorDistributionDialog._hue_groups_view(
        e.analyze_hue_groups(np.full((32, 32, 3), 128, dtype=np.uint8)))
    widget.update_data(single)
    widget.layout().activate()
    assert len(widget._rows) == len(single['blocks'])
    assert all(row._details.isHidden() for row in widget._rows)


def test_click_inside_details_does_not_collapse(qtbot):
    """点击展开详情内的文字不触发整行或条目折叠"""
    widget = _build_widget(qtbot, _many_groups_view(), height=500)
    widget.show()
    qtbot.wait(10)
    row = widget._rows[0]
    row.toggle()
    qtbot.wait(10)
    row_label = row._details.findChildren(QLabel)[0]
    QTest.mouseClick(row_label, Qt.MouseButton.LeftButton)
    qtbot.wait(10)
    assert not row._details.isHidden()
    item = row._items[0]
    item.toggle()
    qtbot.wait(10)
    item_label = item._details.findChildren(QLabel)[0]
    QTest.mouseClick(item_label, Qt.MouseButton.LeftButton)
    qtbot.wait(10)
    assert not item._details.isHidden()


def test_rows_have_markers_matching_share_bar(qtbot):
    """群、其他彩色与灰暗行都带标记，灰度段可与行对应"""
    for view in (_many_groups_view(), _other_view(), _neutral_view()):
        widget = _build_widget(qtbot, view)
        assert widget._rows
        assert all(row._swatches for row in widget._rows)


def test_row_arrow_is_keyboard_focusable(qtbot):
    """行尾箭头按钮可获得焦点，保留键盘展开入口"""
    widget = _build_widget(qtbot, _many_groups_view())
    arrow = widget._rows[0]._arrow
    assert arrow.focusPolicy() != Qt.FocusPolicy.NoFocus
    arrow.click()
    assert not widget._rows[0]._details.isHidden()


def test_theme_refresh_updates_rows(qtbot):
    """主题刷新不抛异常，且重设文字与箭头样式"""
    widget = _build_widget(qtbot, _many_groups_view())
    widget.update_theme()
    assert 'color:' in widget._title_text.styleSheet()
    for row in widget._rows:
        assert 'color:' in row._texts[0].styleSheet()
        assert 'color:' in row._arrow.styleSheet()