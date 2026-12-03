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
from PySide6.QtWidgets import QLabel, QToolButton

import ui.color_distribution_charts  # noqa: F401  先加载 ui 子模块，绕开 ui/dialogs 包初始化互引
from core import color_distribution as e
from core.color_naming import classify_color_name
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


def _uncertain_view() -> dict:
    """名称不确定的视图模型：整图落在候选色系竞争的固定格心"""
    img = np.full((32, 32, 3), (141, 81, 90), dtype=np.uint8)
    return ColorDistributionDialog._hue_groups_view(e.analyze_hue_groups(img))


def _category(area: float, chroma: float,
              rgb: tuple[int, int, int] = (200, 30, 30)) -> dict:
    return {
        'kind': 'category', 'color_name': classify_color_name(rgb),
        'neutral_L_id': None, 'rgb': rgb, 'area_pct': area,
        'chroma_pct': chroma, 'retention_reason': None, 'details': [],
    }


def _family(area: float, chroma: float, reason: str | None,
            rgb: tuple[int, int, int] = (200, 30, 30)) -> dict:
    return {
        'kind': 'family', 'color_name': classify_color_name(rgb),
        'neutral_L_id': None, 'rgb': rgb, 'area_pct': area,
        'chroma_pct': chroma, 'retention_reason': reason,
        'details': [_category(area, chroma, rgb)],
    }


def _other_item(area: float, chroma: float,
                families: list[dict]) -> dict:
    return {
        'kind': 'other', 'color_name': None, 'neutral_L_id': None,
        'rgb': None, 'area_pct': area, 'chroma_pct': chroma,
        'retention_reason': None, 'details': families,
    }


def _rich_view() -> dict:
    """含高彩提示、其他预览与可递归展开色系的视图"""
    composition = [
        _family(88.0, 50.0, 'both'),
        _family(2.0, 8.0, 'chroma', rgb=(0, 0, 255)),
        _other_item(10.0, 5.0, [
            _family(7.0, 3.0, None, rgb=(0, 200, 0)),
            _family(3.0, 2.0, None, rgb=(0, 60, 200)),
        ]),
    ]
    group = {
        'direction_hue': 10.0, 'direction_name': 'red',
        'area_pct': 100.0, 'chroma_pct': 60.0,
        'retention_reason': 'chroma',
        'coverage_ranges': [_range()], 'concentrated_range': _range(),
        'composition': composition,
    }
    return ColorDistributionDialog._hue_groups_view({
        'groups': [group], 'other_colored': None,
        'neutral_and_dark': None})


def _range() -> dict:
    return {'start': 2.0, 'end': 18.0, 'wraps': False}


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


def test_family_hint_visible_while_row_collapsed(qtbot):
    """群级 badge 与群内提示共用副注记块，展开后整块隐藏"""
    view = _rich_view()
    widget = _build_widget(qtbot, view, height=300)
    widget.show()
    qtbot.wait(10)
    row = widget._rows[0]
    hint = view['blocks'][0]['family_hint']
    assert row._badge_note is not None
    assert row._badge_note._text.text() == view['blocks'][0]['badge']
    assert row._hint is not None
    assert not row._annotations.isHidden()
    assert row._hint._bar.geometry().x() == 0
    assert row._hint._prefix + row._hint._name + row._hint._suffix == hint
    assert row._hint._text.textFormat() == Qt.TextFormat.RichText
    assert row._details.isHidden()
    QTest.mouseClick(row._hint._text, Qt.MouseButton.LeftButton)
    qtbot.wait(10)
    assert not row._details.isHidden()
    assert row._annotations.isHidden()
    row.toggle()
    assert not row._annotations.isHidden()


def test_other_note_aligns_with_title_text(qtbot):
    """标题、说明与副注记均从面板左边界开始"""
    view = _other_view()
    widget = _build_widget(qtbot, view)
    widget.show()
    qtbot.wait(10)
    assert widget._rows[0]._texts[0].geometry().x() == 0
    index = [block['kind'] for block in view['blocks']].index('other')
    row = widget._rows[index]
    note = next(text for text in row._texts
                if text.text() == view['blocks'][index]['note'])
    assert note.geometry().x() == 0
    row.toggle()
    assert not note.isHidden()


def test_family_hint_without_group_badge(qtbot):
    """无群级 badge 时，仅 family_hint 仍使用副注记块并在展开后隐藏"""
    view = _rich_view()
    view['blocks'][0]['badge'] = ''
    widget = _build_widget(qtbot, view)
    row = widget._rows[0]
    assert row._badge_note is None
    assert row._hint is not None
    assert not row._annotations.isHidden()
    row.toggle()
    assert row._annotations.isHidden()


def test_group_badge_annotation_without_hint(qtbot):
    """仅群级高彩 badge 时也使用副注记块，展开后隐藏"""
    group = {
        'direction_hue': 10.0, 'direction_name': 'red',
        'area_pct': 100.0, 'chroma_pct': 60.0,
        'retention_reason': 'chroma',
        'coverage_ranges': [_range()], 'concentrated_range': _range(),
        'composition': [_family(100.0, 50.0, 'both')],
    }
    view = ColorDistributionDialog._hue_groups_view({
        'groups': [group], 'other_colored': None,
        'neutral_and_dark': None})
    widget = _build_widget(qtbot, view)
    row = widget._rows[0]
    assert row._badge_note is not None
    assert row._hint is None
    assert not row._annotations.isHidden()
    row.toggle()
    assert row._annotations.isHidden()


def test_item_arrow_is_focusable_tool_button(qtbot):
    """条目箭头为可聚焦工具按钮，并随展开状态更新无障碍名称"""
    view = _rich_view()
    widget = _build_widget(qtbot, view)
    row = widget._rows[0]
    row.toggle()
    item_view = view['blocks'][0]['sections'][0]['items'][0]
    item = row._items[0]
    assert isinstance(item._arrow, QToolButton)
    assert item._arrow.focusPolicy() != Qt.FocusPolicy.NoFocus
    assert item._arrow.accessibleName() == item_view['expand_accessible']
    item._arrow.click()
    assert not item._details.isHidden()
    assert item._arrow.accessibleName() == item_view['collapse_accessible']


def test_top_arrow_accessible_name_follows_state(qtbot):
    """顶层行箭头无障碍名称随展开状态切换"""
    view = _rich_view()
    widget = _build_widget(qtbot, view)
    block = view['blocks'][0]
    row = widget._rows[0]
    assert row._arrow.accessibleName() == block['expand_accessible']
    row.toggle()
    assert row._arrow.accessibleName() == block['collapse_accessible']


def test_nested_rows_are_built_lazily(qtbot):
    """顶层行与条目行均在首次展开时才建立详情与子行"""
    widget = _build_widget(qtbot, _rich_view())
    row = widget._rows[0]
    assert not row._details_built
    assert row._items == []
    row.toggle()
    item = row._items[0]
    assert not item._details_built
    assert item._children == []
    item.toggle()
    assert item._details_built
    assert item._children


def test_item_expansion_does_not_close_siblings(qtbot):
    """同一小节内条目独立展开，不关闭兄弟或父级顶层行"""
    widget = _build_widget(qtbot, _rich_view(), height=400)
    widget.show()
    qtbot.wait(10)
    row = widget._rows[0]
    row.toggle()
    first, second = row._items[0], row._items[1]
    first.toggle()
    second.toggle()
    assert not first._details.isHidden()
    assert not second._details.isHidden()
    assert not row._details.isHidden()


def test_other_preview_click_does_not_collapse_item(qtbot):
    """其他条目预览可见，点击预览不触发条目展开或收起"""
    widget = _build_widget(qtbot, _rich_view())
    widget.show()
    qtbot.wait(10)
    row = widget._rows[0]
    row.toggle()
    item = row._items[-1]
    assert item._preview is not None
    QTest.mouseClick(item._preview, Qt.MouseButton.LeftButton)
    qtbot.wait(10)
    assert item._details.isHidden()
    assert not item._expanded


def test_collapsing_other_row_keeps_item_expansion(qtbot):
    """展开另一顶层行时上一行收起，重新展开保留其条目展开状态"""
    widget = _build_widget(qtbot, _many_groups_view(), width=420, height=400)
    widget.show()
    qtbot.wait(10)
    first, second = widget._rows[0], widget._rows[1]
    first.toggle()
    item = first._items[0]
    item.toggle()
    assert not item._details.isHidden()
    second.toggle()
    assert first._details.isHidden()
    first.toggle()
    assert not first._details.isHidden()
    assert not item._details.isHidden()
    assert item._children


def test_uncertain_item_has_no_swatch_but_groups_do(qtbot):
    """不确定条目行不带代表色块，也不占色相槽位；分组明细行带代表色块"""
    view = _uncertain_view()
    assert all(block['kind'] != 'uncertain' for block in view['blocks'])
    widget = _build_widget(qtbot, view)
    row = widget._rows[0]
    assert row._swatches
    row.toggle()
    item = row._items[0]
    assert item._swatches == []
    assert item._expandable
    item.toggle()
    assert item._children
    assert all(child._swatches for child in item._children)


def test_nested_expansion_scrolls_into_view(qtbot):
    """嵌套展开后内容超出视口，滚动条可到达新增详情"""
    widget = _build_widget(qtbot, _many_groups_view(), height=160)
    widget.show()
    qtbot.wait(10)
    row = widget._rows[-1]
    row.toggle()
    qtbot.wait(10)
    item = row._items[0]
    item.toggle()
    qtbot.wait(10)
    widget.layout().activate()
    bar = widget._scroll.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum())
    qtbot.wait(10)
    bottom = item.mapTo(widget._scroll.viewport(),
                        item.rect().bottomLeft())
    assert 0 <= bottom.y() <= widget._scroll.viewport().height()