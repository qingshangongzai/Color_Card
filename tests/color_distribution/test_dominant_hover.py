"""主色行悬停提示：整行命中、提示拼接与无可说内容时不弹

离屏 Qt：不启动主程序；提示文案由视图注入，用例只验证拼接规则与命中范围。
"""

import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QHelpEvent

from ui import color_distribution_charts as module
from ui.color_distribution_charts import DominantColorsBarWidget
from utils import get_locale_manager, tr

_HEIGHT = 145
_PCTS = (100.0, 62.5, 30.0, 12.5, 6.25, 3.0)
_LONG_NAME = '超长色名' * 10
_SHORT_NAME = '短名'


@pytest.fixture(autouse=True)
def _load_locale():
    """加载简体中文词条，测试结束后恢复原语言，避免污染其他测试"""
    manager = get_locale_manager()
    previous = manager.get_current_language()
    manager.load_language('HY_JT')
    yield
    manager.load_language(previous)


class _ToolTipRecorder:
    """替代 QToolTip 的记录器：记录弹过的文案与收起次数"""

    def __init__(self):
        self.shown: list[str] = []
        self.hidden = 0

    def showText(self, pos, text, widget=None, *args, **kwargs):
        """模拟 QToolTip.showText：只记录文案"""
        self.shown.append(text)

    def hideText(self):
        """模拟 QToolTip.hideText：累计收起次数"""
        self.hidden += 1


def _view(count: int = 3, hue_hint: str = '', full_name_hint: str = '',
          name: str = _SHORT_NAME,
          uncertain_hint: str = '') -> list[dict]:
    """合成视图：只给控件悬停实际读取的字段"""
    return [{'rgb': (133, 180, 197), 'pct': pct, 'display_name': name,
             'hue_text': '196°', 'hue_hint': hue_hint,
             'uncertain_hint': uncertain_hint,
             'full_name_hint': full_name_hint}
            for pct in _PCTS[:count]]


def _widget(qtbot, view: list[dict] | None = None,
            width: int = 320) -> DominantColorsBarWidget:
    widget = DominantColorsBarWidget()
    qtbot.addWidget(widget)
    widget.resize(width, _HEIGHT)
    widget.update_data(view if view is not None else _view())
    return widget


def _tooltip_event(widget: DominantColorsBarWidget, pos: QPoint) -> QHelpEvent:
    """构造悬停事件：pos 取控件坐标，全局坐标随之映射"""
    return QHelpEvent(QEvent.Type.ToolTip, pos, widget.mapToGlobal(pos))


@pytest.mark.parametrize('count', (3, 6))
def test_row_hit_covers_every_row(qtbot, count):
    """整行命中：行带中心都归到对应行，文字区与比例条同属一行"""
    widget = _widget(qtbot, _view(count))
    for i in range(count):
        row = widget._row_layout(i)
        assert widget._row_at(row.rect.center()) == i
        assert widget._row_at(row.name_rect.center()) == i
        assert widget._row_at(row.bar_rect.center()) == i


@pytest.mark.parametrize('count', (3, 6))
def test_row_hit_ignores_margins_and_outside(qtbot, count):
    """控件内边距与控件外不属于任何一行"""
    widget = _widget(qtbot, _view(count))
    margin = DominantColorsBarWidget._MARGIN
    assert widget._row_at(QPoint(margin - 1, margin - 1)) is None
    assert widget._row_at(QPoint(widget.width() - 1, _HEIGHT // 2)) is None
    assert widget._row_at(QPoint(-1, _HEIGHT // 2)) is None


def test_empty_data_has_no_hit(qtbot):
    """未注入数据时命中测试返回 None，不因构造态无数据抛异常"""
    widget = DominantColorsBarWidget()
    qtbot.addWidget(widget)
    widget.resize(320, _HEIGHT)
    pos = QPoint(100, 60)
    assert widget._row_at(pos) is None
    assert widget._bar_at(pos) is None


def test_tooltip_text_concatenates_available_hints():
    """提示拼接：色名省略、不确定说明与角度说明各自出/不出，全空得空串"""
    name_hint = tr('color_distribution.full_name_hint', name='完整色名')
    approx = tr('color_distribution.hue_approx_hint')
    neutral = tr('color_distribution.hue_neutral_hint')
    unstable = tr('color_distribution.hue_unstable_hint')
    uncertain = tr('color_distribution.dominant_uncertain_hint',
                   families='棕、红', reasons='色系竞争')
    cases = [
        ('', '', name_hint, False, ''),
        ('', '', name_hint, True, name_hint),
        (approx, '', name_hint, False, approx),
        (approx, '', name_hint, True, f'{name_hint}\n{approx}'),
        (neutral, '', '', False, neutral),
        (unstable, '', name_hint, True, f'{name_hint}\n{unstable}'),
        (approx, uncertain, name_hint, False, f'{uncertain}\n{approx}'),
        ('', uncertain, '', False, uncertain),
    ]
    for hue_hint, uncertain_hint, full_name_hint, elided, expected in cases:
        item = {'hue_hint': hue_hint, 'uncertain_hint': uncertain_hint,
                'full_name_hint': full_name_hint}
        assert DominantColorsBarWidget._tooltip_text(item, elided) == expected
    assert sum(1 for case in cases if case[4]) == 7


def test_neutral_and_unstable_hints_are_distinct():
    """中性说明与不稳定说明各自出现，不互相替代"""
    neutral = DominantColorsBarWidget._tooltip_text(
        {'hue_hint': tr('color_distribution.hue_neutral_hint'),
         'uncertain_hint': '', 'full_name_hint': ''}, False)
    unstable = DominantColorsBarWidget._tooltip_text(
        {'hue_hint': tr('color_distribution.hue_unstable_hint'),
         'uncertain_hint': '', 'full_name_hint': ''}, False)
    assert neutral == tr('color_distribution.hue_neutral_hint')
    assert unstable == tr('color_distribution.hue_unstable_hint')
    assert neutral != unstable


def test_tooltip_event_shows_name_and_hue_hint(qtbot, monkeypatch):
    """色名被省略且角度近似时，一次提示同时给全名与角度说明"""
    recorder = _ToolTipRecorder()
    monkeypatch.setattr(module, 'QToolTip', recorder)
    name_hint = tr('color_distribution.full_name_hint', name=_LONG_NAME)
    hue_hint = tr('color_distribution.hue_approx_hint')
    widget = _widget(qtbot, _view(3, hue_hint=hue_hint,
                                  full_name_hint=name_hint, name=_LONG_NAME))
    row = widget._row_layout(1)
    assert row.name_elided

    assert widget.event(_tooltip_event(widget, row.rect.center())) is True
    assert recorder.shown == [f'{name_hint}\n{hue_hint}']


def test_tooltip_event_hidden_when_nothing_to_explain(qtbot, monkeypatch):
    """色名未省略且角度可信：不弹气泡，并收起上一行残留提示"""
    recorder = _ToolTipRecorder()
    monkeypatch.setattr(module, 'QToolTip', recorder)
    widget = _widget(qtbot, _view(3))
    row = widget._row_layout(0)
    assert not row.name_elided

    widget.event(_tooltip_event(widget, row.rect.center()))
    assert recorder.shown == []
    assert recorder.hidden == 1


def test_leave_event_hides_tooltip_and_restores_cursor(qtbot, monkeypatch):
    """移出控件：收起气泡并恢复默认光标，不把上一行提示留在屏幕上"""
    recorder = _ToolTipRecorder()
    monkeypatch.setattr(module, 'QToolTip', recorder)
    widget = _widget(qtbot, _view(3, hue_hint=tr('color_distribution.hue_approx_hint')))
    widget.setCursor(Qt.CursorShape.PointingHandCursor)

    widget.leaveEvent(QEvent(QEvent.Type.Leave))

    assert recorder.hidden == 1
    assert widget.cursor().shape() != Qt.CursorShape.PointingHandCursor