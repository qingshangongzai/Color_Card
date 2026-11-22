"""分区条标注适配测试：数值不省略，整行超宽时只省略标签前缀

不锁具体字体宽度：只按 QFontMetrics 现算的宽度构造边界，避免离屏字体替换造成误报。
"""

from PySide6.QtGui import QFont, QFontMetrics

from ui.color_distribution_charts import ZoneToningBarWidget

_LABEL = 'Visible color'
_VALUE = '30.7%'


def _metrics(qtbot) -> QFontMetrics:
    """8pt 标注字体度量（qtbot 保证 QApplication 已创建、字体库可用）"""
    font = QFont()
    font.setPointSize(8)
    return QFontMetrics(font)


def _line(label: str, value: str, width: int, metrics: QFontMetrics) -> str:
    return ZoneToningBarWidget._fit_label_value(label, value, width, metrics)


def test_fits_returns_label_and_value(qtbot):
    """宽度足够时原样返回完整的「标签 数值」"""
    metrics = _metrics(qtbot)
    assert _line(_LABEL, _VALUE, 1000, metrics) == f'{_LABEL} {_VALUE}'


def test_overflow_elides_label_only(qtbot):
    """整行超宽：标签前缀被省略，数值完整保留且整行不超宽"""
    metrics = _metrics(qtbot)
    width = metrics.horizontalAdvance(f' {_VALUE}') + metrics.horizontalAdvance('Visible')
    assert metrics.horizontalAdvance(f'{_LABEL} {_VALUE}') > width

    text = _line(_LABEL, _VALUE, width, metrics)
    assert text.endswith(f' {_VALUE}')
    assert _LABEL not in text
    assert metrics.horizontalAdvance(text) <= width


def test_no_room_for_label_returns_value_only(qtbot):
    """available=0：省略标签，只返回数值，不画「… 数值」"""
    metrics = _metrics(qtbot)
    width = metrics.horizontalAdvance(f' {_VALUE}')
    assert _line('可见彩', _VALUE, width, metrics) == _VALUE


def test_value_never_truncated(qtbot):
    """窄到数值本身放不下时也按原样返回数值，不截断百分数"""
    metrics = _metrics(qtbot)
    value = '100.0%'
    for width in (0, 1, 20, 60, metrics.horizontalAdvance(f' {value}') + 20):
        text = _line('可见彩', value, width, metrics)
        assert text == value or text.endswith(f' {value}')
