"""固定格命名估算：保留门槛、代表色同源、零分母与分类边界

全部输入由 NumPy 代码构造；直接消费新引擎的构成辅助函数与
`analyze_hue_groups()`。模式参照 test_peak_composition.py 的合成信号用例。
"""

import colorsys
import math

import numpy as np
import pytest

from core import color_distribution as e


def _solid(rgb, size=32):
    return np.full((size, size, 3), rgb, dtype=np.uint8)


def _hsv(hue, saturation, value):
    """HSV 转 sRGB 0~255 三元组（测试配色构造用）"""
    r, g, b = colorsys.hsv_to_rgb(hue, saturation, value)
    return (round(r * 255), round(g * 255), round(b * 255))



def _to_lab(rgbs):
    return e.srgb_to_oklab(np.asarray(rgbs, dtype=np.uint8).astype(np.float64) / 255.0)


def _chroma(lab):
    return np.hypot(lab[:, 1], lab[:, 2])


def _name_matches(item):
    """条目名称必须由条目自身 RGB 计算，四字段类别键一致"""
    name = e.classify_color_name(item['rgb'])
    for key in ('family_id', 'secondary_family_id', 'tone_id',
                'hue_modifier_id'):
        assert item['color_name'][key] == name[key]


# ==================== 保留门槛 ====================

@pytest.mark.parametrize('area,chroma,expected', [
    (2.0, None, 'area'),
    (1.999, None, None),
    (2.0, 2.999, 'area'),
    (2.0, 3.0, 'both'),
    (1.0, 3.0, 'chroma'),
    (1.0, 2.999, None),
])
def test_retention_boundaries(area, chroma, expected):
    """面积 >=2% 或 chroma >=3%；chroma 为 None 时只按面积"""
    assert e._hue_group_retention(area, chroma) == expected


# ==================== 代表色与名称同源 ====================

def test_grid_composition_name_and_rgb_share_source():
    """每个类别代表色由同一最终 RGB 产生名称与色块"""
    rgbs = np.array([(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)],
                    dtype=np.uint8)
    lab = _to_lab(rgbs)
    weights = np.ones(len(rgbs))
    composition = e._hue_group_grid_composition(
        lab, _chroma(lab), weights, np.ones(len(rgbs), dtype=bool), {})
    assert len(composition) == 4
    assert sum(item['area_pct'] for item in composition) == \
        pytest.approx(100.0, abs=1e-9)
    assert sum(item['chroma_pct'] for item in composition) == \
        pytest.approx(100.0, abs=1e-9)
    for item in composition:
        assert item['kind'] == 'category'
        assert item['neutral_L_id'] is None
        assert isinstance(item['rgb'], tuple) and len(item['rgb']) == 3
        assert all(isinstance(v, int) and 0 <= v <= 255 for v in item['rgb'])
        _name_matches(item)


def test_naming_model_called_only_on_cell_centers(monkeypatch):
    """同一分析内只对固定格心命名，且同一格心只命名一次"""
    calls = []
    original = e.classify_color_name

    def _record(rgb):
        calls.append(rgb)
        return original(rgb)

    monkeypatch.setattr(e, 'classify_color_name', _record)
    result = e.analyze_hue_groups(_solid((30, 144, 255)))
    assert calls
    assert len(set(calls)) == len(calls)
    representative = {item['rgb'] for item in result['groups'][0]['composition']
                      if item['kind'] == 'category'}
    assert representative <= set(calls)


def test_cell_center_clipping_is_used_for_name():
    """越界格心经裁剪量化后命名：代表 RGB 不沿用原始像素"""
    result = e.analyze_hue_groups(_solid((90, 0, 184)))
    item = result['groups'][0]['composition'][0]
    assert item['rgb'] != (90, 0, 184)
    _name_matches(item)


def test_small_categories_merge_into_other():
    """未达门槛的类别合并为 `其他`，明细保留原始父内百分比"""
    rgbs = [(255, 0, 0)] * 98
    for index in range(30):
        r, g, b = _hsv(index / 30.0,
                       0.55 + 0.4 * ((index % 3) / 2),
                       0.35 + 0.6 * ((index % 5) / 4))
        rgbs.append((r, g, b))
    lab = _to_lab(rgbs)
    weights = np.ones(len(rgbs))
    composition = e._hue_group_grid_composition(
        lab, _chroma(lab), weights, np.ones(len(rgbs), dtype=bool), {})
    assert composition[-1]['kind'] == 'other'
    other = composition[-1]
    assert other['rgb'] is None
    assert other['color_name'] is None
    assert other['retention_reason'] is None
    assert other['details']
    assert all(item['kind'] == 'category'
               and item['retention_reason'] is None
               for item in other['details'])
    assert other['area_pct'] == pytest.approx(
        100.0 - sum(item['area_pct'] for item in composition[:-1]), abs=1e-9)
    assert sum(item['area_pct'] for item in composition) == \
        pytest.approx(100.0, abs=1e-9)


def test_zero_chroma_parent_returns_none_percentages():
    """零 chroma 父集合：所有相关百分比为 None，面积仍守恒"""
    rgbs = np.array([(0, 0, 0), (64, 64, 64), (128, 128, 128), (200, 200, 200)],
                    dtype=np.uint8)
    lab = _to_lab(rgbs)
    lab[:, 1] = 0.0
    lab[:, 2] = 0.0
    weights = np.ones(len(rgbs))
    composition = e._hue_group_grid_composition(
        lab, np.zeros(len(rgbs)), weights, np.ones(len(rgbs), dtype=bool), {})
    assert composition
    assert sum(item['area_pct'] for item in composition) == \
        pytest.approx(100.0, abs=1e-9)
    for item in composition:
        assert item['chroma_pct'] is None
        assert not math.isnan(item['area_pct'])


# ==================== 近中性及极暗内容 ====================

def test_neutral_composition_covers_five_lightness_groups():
    """连续灰度渐变：五个固定明度组，面积合计 100%，不带模型色名"""
    ramp = np.linspace(0, 255, 256, dtype=np.uint8)
    img = np.tile(ramp.reshape(1, 256, 1), (64, 1, 3))
    result = e.analyze_hue_groups(img)
    neutral = result['neutral_and_dark']
    ids = {item['neutral_L_id'] for item in neutral['composition']}
    assert ids == {f'neutral_{index}' for index in range(5)}
    assert neutral['chroma_pct'] is None
    assert sum(item['area_pct'] for item in neutral['composition']) == \
        pytest.approx(100.0, abs=1e-9)
    assert all(item['color_name'] is None for item in neutral['composition'])


def test_neutral_path_does_not_call_naming_model(monkeypatch):
    """近中性及极暗路径没有 classify_color_name() 调用"""
    def _boom(_rgb):
        raise AssertionError('近中性及极暗路径不得调用命名模型')

    monkeypatch.setattr(e, 'classify_color_name', _boom)
    for rgb in ((0, 0, 0), (128, 128, 128), (255, 255, 255), (0, 0, 16)):
        result = e.analyze_hue_groups(_solid(rgb))
        assert result['groups'] == []
        assert result['neutral_and_dark']['area_pct'] == pytest.approx(100.0)


def test_gray_named_cell_stays_in_colored_group():
    """模型把格心命名为 gray 时，样本仍留在原色相群，不迁入近中性统计"""
    result = e.analyze_hue_groups(_solid((0, 64, 64)))
    assert len(result['groups']) == 1
    assert result['neutral_and_dark'] is None
    families = {item['color_name']['family_id']
                for item in result['groups'][0]['composition']
                if item['kind'] == 'category'}
    assert 'gray' in families


def test_dark_high_chroma_neutral_group_keeps_chroma_percentage():
    """极暗高彩归近中性及极暗内容后仍可报告组内 chroma 百分比"""
    result = e.analyze_hue_groups(_solid((0, 0, 16)))
    item = result['neutral_and_dark']['composition'][0]
    assert item['chroma_pct'] == pytest.approx(100.0, abs=1e-9)
    assert item['retention_reason'] == 'both'
