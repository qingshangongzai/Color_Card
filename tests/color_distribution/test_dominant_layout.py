"""主色行布局几何：列宽分配、文字与比例条不重叠、色名省略

不锁字体宽度：列宽与判定边界都由 QFontMetrics 现算，离屏环境替换字体不会误报。
"""

import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest

from ui.color_distribution_charts import DominantColorsBarWidget

_HEIGHT = 145
_SIZES = ((220, 3), (220, 6), (320, 3), (320, 6), (560, 3), (560, 6))
_PCTS = (100.0, 62.5, 30.0, 12.5, 6.25, 3.0)
_LONG_NAME = '超长色名' * 10
_SHORT_NAME = '短名'


def _view(count: int, name: str = _SHORT_NAME) -> list[dict]:
    """合成视图：只给控件实际读取的字段"""
    return [{'rgb': (133, 180, 197), 'pct': pct, 'display_name': name,
             'hue_text': '196°', 'hue_state': 'exact',
             'hue_hint': '', 'full_name_hint': ''}
            for pct in _PCTS[:count]]


def _widget(qtbot, width: int, count: int,
            name: str = _SHORT_NAME) -> DominantColorsBarWidget:
    widget = DominantColorsBarWidget()
    qtbot.addWidget(widget)
    widget.resize(width, _HEIGHT)
    widget.update_data(_view(count, name))
    return widget


def _rows(widget: DominantColorsBarWidget) -> list:
    return [widget._row_layout(i) for i in range(len(widget._data))]


@pytest.mark.parametrize('width,count', _SIZES)
def test_rows_keep_text_columns_complete(qtbot, width, count):
    """各尺寸：行号／占比／角度完整显示，色名按剩余宽度绘制成完整字面"""
    widget = _widget(qtbot, width, count)
    metrics = widget._text_metrics()
    for i, (item, row) in enumerate(zip(widget._data, _rows(widget))):
        assert metrics.horizontalAdvance(widget._index_text(i)) <= row.index_rect.width()
        assert metrics.horizontalAdvance(widget._pct_text(item['pct'])) <= row.pct_rect.width()
        assert metrics.horizontalAdvance(item['hue_text']) <= row.hue_rect.width()
        assert metrics.horizontalAdvance(row.name_text) <= row.name_rect.width()


@pytest.mark.parametrize('width,count', _SIZES)
def test_rows_stay_inside_and_bar_does_not_overlap_text(qtbot, width, count):
    """各尺寸：所有矩形在控件内，比例条不与文字行重叠，条厚在上下限内"""
    widget = _widget(qtbot, width, count)
    bounds = widget.rect()
    rows = _rows(widget)
    for i, row in enumerate(rows):
        for rect in (row.rect, row.index_rect, row.name_rect, row.pct_rect,
                     row.hue_rect, row.track_rect, row.bar_rect):
            assert bounds.contains(rect), (width, count, i, rect)
        for text_rect in (row.index_rect, row.name_rect, row.pct_rect, row.hue_rect):
            assert row.bar_rect.intersected(text_rect).isEmpty(), (width, count, i)
        assert DominantColorsBarWidget._BAR_THICKNESS_MIN <= row.bar_rect.height()
        assert row.bar_rect.height() <= DominantColorsBarWidget._BAR_THICKNESS_MAX
        assert row.rect.top() <= row.name_rect.top()
        assert row.bar_rect.bottom() <= row.rect.bottom()


@pytest.mark.parametrize('width,count', _SIZES)
def test_bar_aligns_with_content_column(qtbot, width, count):
    """比例条与色名同起点，底槽对齐右边距：条长是内容列宽的占比，不再压过行号"""
    widget = _widget(qtbot, width, count)
    right = widget.width() - DominantColorsBarWidget._MARGIN
    for row in _rows(widget):
        assert row.bar_rect.left() == row.name_rect.left()
        assert row.track_rect.left() == row.name_rect.left()
        assert row.track_rect.right() == right - 1
        assert row.track_rect.contains(row.bar_rect)


@pytest.mark.parametrize('width,count', _SIZES)
def test_bar_width_follows_share_of_max(qtbot, width, count):
    """条长 = 占比 / 最大占比 × 内容列宽（取整误差 1px）"""
    widget = _widget(qtbot, width, count)
    content_w = widget.width() - 2 * DominantColorsBarWidget._MARGIN
    content_w -= (widget._column_widths(widget._text_metrics())[0]
                  + DominantColorsBarWidget._COLUMN_GAP)
    max_pct = max(item['pct'] for item in widget._data)
    for item, row in zip(widget._data, _rows(widget)):
        expected = round(item['pct'] / max_pct * content_w)
        assert abs(row.bar_rect.width() - expected) <= 1


@pytest.mark.parametrize('width', (220, 320, 560))
def test_long_name_is_elided(qtbot, width):
    """常见宽度下超长色名都按列宽右省略，省略标记随布局返回"""
    rows = _rows(_widget(qtbot, width, 3, _LONG_NAME))
    for row in rows:
        assert row.name_elided
        assert row.name_text.endswith('…')
        assert row.name_text != _LONG_NAME


@pytest.mark.parametrize('width', (220, 320, 560))
def test_short_name_is_not_elided(qtbot, width):
    """短色名在各宽度下原样绘制，不触发省略"""
    rows = _rows(_widget(qtbot, width, 3, _SHORT_NAME))
    for row in rows:
        assert not row.name_elided
        assert row.name_text == _SHORT_NAME


@pytest.mark.parametrize('count', (3, 6))
def test_paint_at_minimum_size(qtbot, count):
    """最小尺寸下绘制不抛异常：文字行与比例条同一套几何"""
    widget = _widget(qtbot, 220, count)
    image = widget.grab()
    assert (image.width(), image.height()) == (220, _HEIGHT)