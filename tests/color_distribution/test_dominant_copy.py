"""主色行点击复制：只有比例条命中，HEX 由对话框写剪贴板并弹 InfoBar

离屏 Qt：不启动主程序；对话框用例只构造空数据窗口，用记录器替换 InfoBar 捕获参数。
"""

import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import re

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication

import ui.color_distribution_charts  # noqa: F401  先加载 ui 子模块，绕开 ui/dialogs 包初始化互引
from core.color import rgb_to_hex
from dialogs import color_distribution_dialog as module
from dialogs.color_distribution_dialog import ColorDistributionDialog
from ui.color_distribution_charts import DominantColorsBarWidget
from utils import get_locale_manager, tr

_HEIGHT = 145
_PCTS = (100.0, 62.5, 30.0, 12.5, 6.25, 3.0)
_RGBS = ((133, 180, 197), (225, 231, 233), (10, 20, 30),
         (200, 40, 90), (40, 200, 90), (90, 40, 200))
_HEX_PATTERN = re.compile(r'#[0-9A-F]{6}')


@pytest.fixture(autouse=True)
def _load_locale():
    """加载简体中文词条，测试结束后恢复原语言，避免污染其他测试"""
    manager = get_locale_manager()
    previous = manager.get_current_language()
    manager.load_language('HY_JT')
    yield
    manager.load_language(previous)


class _InfoBarRecorder:
    """替代 InfoBar 的记录器：保留每次调用的关键字参数"""

    def __init__(self):
        self.calls: list[dict] = []

    def success(self, **kwargs):
        """模拟 InfoBar.success：只记录关键字参数"""
        self.calls.append(kwargs)


def _view(count: int = 3) -> list[dict]:
    """合成视图：只给控件点击与绘制实际读取的字段"""
    return [{'rgb': _RGBS[i], 'pct': _PCTS[i], 'display_name': '短名',
             'hue_text': '196°', 'hue_hint': '', 'full_name_hint': ''}
            for i in range(count)]


def _widget(qtbot, count: int = 3,
            width: int = 320) -> DominantColorsBarWidget:
    widget = DominantColorsBarWidget()
    qtbot.addWidget(widget)
    widget.resize(width, _HEIGHT)
    widget.update_data(_view(count))
    return widget


@pytest.mark.parametrize('count', (3, 6))
def test_click_bar_emits_hex(qtbot, count):
    """3/6 行下点各行的比例条：发该行 HEX，大写 #RRGGBB"""
    widget = _widget(qtbot, count)
    copied: list[str] = []
    widget.copy_requested.connect(copied.append)

    for i, item in enumerate(widget._data):
        row = widget._row_layout(i)
        qtbot.mouseClick(widget, Qt.MouseButton.LeftButton, pos=row.bar_rect.center())
        assert copied[-1] == rgb_to_hex(*item['rgb'])
        assert _HEX_PATTERN.fullmatch(copied[-1])

    assert len(copied) == count


@pytest.mark.parametrize('place', ('index', 'name', 'pct', 'hue', 'track', 'margin'))
def test_click_outside_bar_does_not_copy(qtbot, place):
    """行号、四列文字、底槽空白处与控件边距都不复制"""
    widget = _widget(qtbot, 3)
    copied: list[str] = []
    widget.copy_requested.connect(copied.append)
    row = widget._row_layout(1)
    pos = {
        'index': row.index_rect.center(),
        'name': row.name_rect.center(),
        'pct': row.pct_rect.center(),
        'hue': row.hue_rect.center(),
        'track': QPoint(row.track_rect.right() - 1, row.track_rect.center().y()),
        'margin': QPoint(DominantColorsBarWidget._MARGIN - 1,
                         DominantColorsBarWidget._MARGIN - 1),
    }[place]
    qtbot.mouseClick(widget, Qt.MouseButton.LeftButton, pos=pos)
    assert copied == []


def test_dialog_slot_copies_and_shows_infobar(qtbot, monkeypatch):
    """对话框槽：写剪贴板，InfoBar 挂内容容器、复用复制成功词条、2s 消失"""
    recorder = _InfoBarRecorder()
    monkeypatch.setattr(module, 'InfoBar', recorder)
    dialog = ColorDistributionDialog(None)
    qtbot.addWidget(dialog)

    dialog._palette_chart.copy_requested.emit('#112233')

    assert QApplication.clipboard().text() == '#112233'
    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    assert call['title'] == tr('messages.copy_success.title')
    assert call['content'] == tr('messages.copy_success.content', value='#112233')
    assert call['parent'] is dialog._content_widget
    assert call['duration'] == module._COPY_INFO_DURATION_MS