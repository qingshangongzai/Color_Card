"""色名构成单测（分区调色条路径）

不依赖图片：直接构造标量/OKLab 数组验证 max_results 截断参数、
rep_weight 代表值口径与真实代表色往返。色相群内部的固定格构成见
test_hue_group_composition.py。
"""

import numpy as np

from core import color_distribution as e
from core import color_naming as naming
from tests.color_distribution.conftest import ok_hue

# ==================== max_results 截断参数 ====================

def _five_seg_C_h(n_per=1000):
    """构造 5 段各 n_per 像素的合成数组（每段权重 20%，均过门槛）"""
    hues = (0.0, 30.0, 60.0, 120.0, 240.0)   # red/orange_red/yellow/green/blue
    h = np.concatenate([np.full(n_per, hu) for hu in hues])
    C = np.full(len(h), 0.10)
    return C, h


def test_composition_max_results_default_is_comp_max():
    """默认截断 = COMP_MAX（分区调用点零回归），返回按权重降序"""
    C, h = _five_seg_C_h()
    comp = e.analyze_hue_composition(C, h)
    assert len(comp) == e.COMP_MAX
    pcts = [c['weight_pct'] for c in comp]
    assert pcts == sorted(pcts, reverse=True)


def test_composition_max_results_none_expands_all():
    """max_results=None 不截断：5 段全展开"""
    C, h = _five_seg_C_h()
    comp = e.analyze_hue_composition(C, h, max_results=None)
    assert len(comp) == 5
    assert {c['name'] for c in comp} == {'red', 'orange_red', 'yellow', 'green', 'blue'}


def test_composition_max_results_explicit():
    """显式数字按数字截断"""
    C, h = _five_seg_C_h()
    assert len(e.analyze_hue_composition(C, h, max_results=2)) == 2


# ==================== rep_weight 段代表 L/C 口径 ====================

def test_rep_weight_chroma_flips_name():
    """红裙机理合成复现：red 段内高彩暗红少数 + 近白高光多数

    面积权重下代表色被低彩像素稀释成灰族；
    chroma 权重与归属口径同源，且代表值只在可见彩度成员（C >= 0.02）
    上计算——近白高光（色相数值落段但无色彩感知）不参与代表值，
    代表色忠实落到暗红（红裙实测：82% 成员为 C≈0.006 近白高光）。
    """
    n_hi, n_lo = 300, 2700
    C = np.concatenate([np.full(n_hi, 0.09), np.full(n_lo, 0.01)])
    L = np.concatenate([np.full(n_hi, 0.34), np.full(n_lo, 0.60)])
    h = np.full(n_hi + n_lo, 5.0)            # 全落红段
    h_ok = np.full(n_hi + n_lo, ok_hue((91, 37, 28)))

    comp_area = e.analyze_hue_composition(C, h, None, L, h_ok)
    comp_chroma = e.analyze_hue_composition(C, h, None, L, h_ok, rep_weight='chroma')
    assert comp_area[0]['name'] == 'red'
    assert comp_area[0]['color_name']['family_id'] == 'gray'      # 面积口径：稀释 → 灰族
    assert comp_chroma[0]['name'] == 'red'
    assert comp_chroma[0]['color_name']['family_id'] == 'red'     # chroma 口径：仅可见成员
    for item in (comp_area[0], comp_chroma[0]):
        assert item['color_name'] == naming.classify_color_name(item['rgb'])


def test_rep_weight_uniform_value_consistent():
    """单一 C 值直方图下两口径代表值退化一致（权重仅差常数比例）"""
    n = 3000
    C = np.full(n, 0.082)
    h = np.full(n, 6.9)
    L = np.full(n, 0.34)
    h_ok = np.full(n, ok_hue((91, 37, 28)))
    comp_area = e.analyze_hue_composition(C, h, None, L, h_ok)
    comp_chroma = e.analyze_hue_composition(C, h, None, L, h_ok, rep_weight='chroma')
    assert comp_area[0]['color_name'] == comp_chroma[0]['color_name']
    assert comp_area[0]['rgb'] == comp_chroma[0]['rgb']


# ==================== 分区构成的真实代表色 ====================
def test_zone_composition_carries_rgb():
    """分区调用点（默认 'area' 口径）同样输出真实代表色 rgb

    红裙暗部"深红"条锚点：段代表值原样还原为 rgb（修正前该条按分区
    平均彩度渲染为棕灰 (115,96,94)，与条目名不一致）。
    """
    rgb0 = (91, 37, 28)
    L, C, h_ok = e.oklab_to_lch(e.srgb_to_oklab(np.array([rgb0], dtype=np.uint8)))
    n = 3000
    comp = e.analyze_hue_composition(
        np.full(n, float(C[0])), np.full(n, 6.9), None,
        np.full(n, float(L[0])), np.full(n, float(h_ok[0])))
    assert comp[0]['name'] == 'red'
    assert comp[0]['rgb'] is not None, 'rgb 不得为 None（UI 绘制中断回归）'
    assert all(abs(a - b) <= 2 for a, b in zip(rgb0, comp[0]['rgb'])), comp[0]['rgb']
    assert comp[0]['color_name'] == naming.classify_color_name(comp[0]['rgb'])


def test_composition_rgb_roundtrip():
    """段真实代表色往返：任意 sRGB 经 OKLab→LCH→_rep_rgb 应回到原色（±2）"""
    for rgb0 in ((255, 0, 0), (30, 144, 255), (200, 160, 134), (91, 37, 28)):
        arr = np.array([rgb0], dtype=np.uint8)
        L, C, h = e.oklab_to_lch(e.srgb_to_oklab(arr))
        rgb1 = e._rep_rgb(float(L[0]), float(C[0]), float(h[0]))
        assert all(abs(a - b) <= 2 for a, b in zip(rgb0, rgb1)), f'{rgb0} -> {rgb1}'


# ==================== 分区构成门槛 ====================

def _two_segment_input(n_second: int) -> tuple[np.ndarray, np.ndarray]:
    """两段可见彩度像素，第二段占 n_second/1000"""
    n_first = 1000 - n_second
    C = np.full(1000, 0.1)
    h = np.concatenate([np.full(n_first, 5.0), np.full(n_second, 35.0)])
    return C, h


def test_composition_drops_segment_below_area_and_weight_threshold():
    """第二段 0.9% 低于 COMP_MIN_PCT 与可见面积门槛被丢弃，1.1% 保留

    分区调色条仍使用该门槛，删除旧峰视图时须保留这一行为覆盖。
    """
    C, h = _two_segment_input(9)
    assert len(e.analyze_hue_composition(C, h, max_results=None)) == 1
    C, h = _two_segment_input(11)
    assert len(e.analyze_hue_composition(C, h, max_results=None)) == 2
