"""色轮四方位标注：窄宽度下收缩、不出控件、不压到相邻面板"""

import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QRectF

from ui.color_distribution_charts import HueWheelWidget

LABELS = ['红', '黄', '青', '紫']
SIZES = ((260, 190), (268, 220), (310, 270), (310, 310), (500, 400), (800, 500))


@pytest.mark.parametrize('width,height', SIZES)
def test_axis_boxes_stay_inside_widget(width, height):
    """四个标注矩形都落在控件内，侧向标签不越过左右边界"""
    _center, radius, boxes = HueWheelWidget._wheel_layout(
        width, height, LABELS)
    assert radius > 0
    bounds = QRectF(0, 0, width, height).adjusted(-0.01, -0.01, 0.01, 0.01)
    assert len(boxes) == 4
    for rect, _align, _text in boxes:
        assert bounds.contains(rect), (width, height, rect)
    top, right, bottom, left = (box[0] for box in boxes)
    assert top.bottom() <= _center.y() - radius
    assert bottom.top() >= _center.y() + radius
    assert right.left() >= _center.x() + radius
    assert left.right() <= _center.x() - radius


def test_narrow_width_keeps_minimum_side_label_space():
    """窄宽度下左右标签仍有最小可读宽度，超出部分由绘制侧省略"""
    _center, radius, boxes = HueWheelWidget._wheel_layout(260, 190, LABELS)
    assert radius > 0
    right = boxes[1][0]
    left = boxes[3][0]
    assert right.width() >= HueWheelWidget._LABEL_SIDE_MIN - 0.01
    assert left.width() >= HueWheelWidget._LABEL_SIDE_MIN - 0.01


def test_too_small_widget_returns_no_labels():
    """控件小于标注预留空间时不绘制色轮与标注"""
    _center, radius, boxes = HueWheelWidget._wheel_layout(80, 40, LABELS)
    assert radius <= 0
    assert boxes == []