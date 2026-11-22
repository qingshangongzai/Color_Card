"""分区量化指标测试：可见彩面积与硬分区占比

visible_pct 在分区软隶属度内按可见 chroma 阈值加权，不受构成阈值与截断影响；
luminance_pct 由完整图采样得出，与明度分析同一步长下数值一致。
"""

import numpy as np
import pytest

from core import color_distribution as e
from core.color import (
    calculate_luminance_from_array,
    get_luminance_sample_step,
    luminance_zone_pcts,
)
from core.color_space import (
    oklab_to_lch,
    oklab_to_srgb_float,
    srgb_hsb_hue,
    srgb_to_oklab,
)
from core.tone_analysis import ToneAnalysisService


def _dark_zone(L_values: list[float], C_values: list[float]) -> dict:
    """只构造暗部的分区结果（色相取同一值，只关心规模字段）"""
    L = np.asarray(L_values, dtype=np.float64)
    C = np.asarray(C_values, dtype=np.float64)
    hue = np.full(L.size, 30.0)
    return e.analyze_zones(L, C, hue, hue)['dark']


def _partial_dark_membership() -> float:
    """L=0.34 处暗部软隶属度（过渡带内的非 0 非 1 权重）"""
    weights = e._smoothstep(
        np.array([0.34]),
        e.ZONE_DARK_MAX - e.ZONE_TRANSITION,
        e.ZONE_DARK_MAX + e.ZONE_TRANSITION,
    )
    return 1.0 - float(weights[0])


def _gradient_image(height: int = 96, width: int = 96) -> np.ndarray:
    """确定性中性灰阶图：明度覆盖 0~255，三区都有像素"""
    values = np.linspace(0, 255, height * width).reshape(height, width)
    return np.stack([values, values, values], axis=-1).round().astype(np.uint8)


# ==================== visible_pct ====================

def test_visible_pct_uses_soft_membership_denominator():
    """分母是分区内软隶属度之和，不是像素数：低隶属度像素权重更小"""
    partial = _partial_dark_membership()
    dark = _dark_zone([0.20, 0.20, 0.34], [0.10, 0.10, 0.0])

    expected = 2.0 / (2.0 + partial) * 100.0
    assert dark['visible_pct'] == pytest.approx(expected, abs=1e-12)
    # 硬像素口径（2/3）是错误答案，两者必须不同
    assert dark['visible_pct'] != pytest.approx(2 / 3 * 100.0, abs=1e-6)


def test_visible_pct_chroma_boundary_is_inclusive():
    """C 恰好等于 COMP_VISIBLE_CHROMA 的像素计入可见彩，低于则不计"""
    assert e.COMP_VISIBLE_CHROMA == 0.02
    dark = _dark_zone([0.20, 0.20], [0.02, 0.019])
    assert dark['visible_pct'] == pytest.approx(50.0, abs=1e-12)


def test_visible_pct_none_without_soft_members():
    """分区无软内容时 visible_pct 为 None，有软内容但无可见彩时为 0.0"""
    n = 100
    L = np.full(n, 0.20)
    C = np.zeros(n)
    zones = e.analyze_zones(L, C, np.full(n, 30.0), np.full(n, 30.0))
    assert zones['dark']['visible_pct'] == 0.0
    assert zones['bright']['visible_pct'] is None

    bright_image_zones = e.analyze_zones(np.full(n, 1.0), np.full(n, 0.1),
                                         np.full(n, 30.0), np.full(n, 30.0))
    assert bright_image_zones['dark']['pixel_pct'] == 0.0
    assert bright_image_zones['dark']['visible_pct'] is None
    assert bright_image_zones['bright']['visible_pct'] == pytest.approx(100.0, abs=1e-12)


def test_visible_pct_independent_of_composition_limits():
    """构成被截断到 COMP_MAX 段时，可见彩仍按全部原始软权重统计"""
    n = 4800
    hsb = np.repeat(np.arange(12) * 30.0 + 15.0, 400)
    zones = e.analyze_zones(np.full(n, 0.20), np.full(n, 0.10), hsb, hsb)
    dark = zones['dark']

    assert dark['visible_pct'] == pytest.approx(100.0, abs=1e-12)
    assert len(dark['composition']) == e.COMP_MAX
    # 12 段只剩 4 段，累加面积口径得不到 100%：可见彩不能由构成条目推导
    assert sum(c['area_pct'] for c in dark['composition']) < 100.0


def test_visible_pct_present_in_scarce_zone():
    """稀缺分区（pixel_pct < ZONE_MIN_PCT）仍统计可见彩：实证图的暗部即此场景"""
    n = 200
    L = np.full(n, 0.9)
    L[0] = 0.1
    hue = np.full(n, 30.0)
    C = np.zeros(n)
    C[0] = 0.1

    zone = e.analyze_zones(L, C, hue, hue)['dark']
    assert zone['pixel_pct'] < e.ZONE_MIN_PCT
    assert zone['label_key'] == 'zone_scarce'
    assert zone['visible_pct'] == pytest.approx(100.0, abs=1e-12)

    # 同样是稀缺分区，没有可见彩时是 0.0 而不是 None
    neutral = e.analyze_zones(L, np.zeros(n), hue, hue)['dark']
    assert neutral['label_key'] == 'zone_scarce'
    assert neutral['visible_pct'] == 0.0


def test_analyze_zones_products_carry_luminance_placeholder():
    """直接调用 analyze_zones 的每个分区都带 luminance_pct=None 占位"""
    zones = e.analyze_zones(np.full(10, 0.2), np.full(10, 0.1),
                            np.full(10, 30.0), np.full(10, 30.0))
    for key in ('dark', 'mid', 'bright'):
        assert 'luminance_pct' in zones[key]
        assert zones[key]['luminance_pct'] is None


# ==================== luminance_pct ====================

def test_luminance_pct_matches_tone_analysis():
    """同图同步长下，色彩侧三项硬占比与明度分析按 1e-12 一致"""
    img = _gradient_image()
    step = 3
    result = e.analyze_color_distribution(img, step)
    tone = ToneAnalysisService().analyze_from_array(img, step)
    expected = {'dark': tone.shadows, 'mid': tone.midtones,
                'bright': tone.highlights}
    direct = luminance_zone_pcts(calculate_luminance_from_array(img[::step, ::step]))

    for key, value in expected.items():
        assert result['zones'][key]['luminance_pct'] == pytest.approx(value, abs=1e-12)
        assert result['zones'][key]['luminance_pct'] == pytest.approx(
            direct[key], abs=1e-12)


def test_default_sample_step_uses_fast_rule():
    """sample_step 缺省按 fast 自适应解析（96×96 → 2），而非全分辨率"""
    img = _gradient_image()
    default = e.analyze_color_distribution(img)
    fast_step = get_luminance_sample_step(96, 96, 'fast')
    explicit = e.analyze_color_distribution(img, fast_step)
    for key in ('dark', 'mid', 'bright'):
        assert default['zones'][key]['luminance_pct'] == explicit['zones'][key]['luminance_pct']


def test_zone_fields_unchanged_apart_from_new_metrics():
    """硬占比之外的分区字段仍是 1024 域原值，三区硬占比合计 100"""
    img = _gradient_image()
    result = e.analyze_color_distribution(img, 1)

    lab = srgb_to_oklab(img.reshape(-1, 3))
    L, C, h = oklab_to_lch(lab)
    hsb = srgb_hsb_hue(oklab_to_srgb_float(lab))
    reference = e.analyze_zones(L, C, h, hsb)

    total = 0.0
    for key in ('dark', 'mid', 'bright'):
        zone = result['zones'][key]
        ref = reference[key]
        assert set(zone) == set(ref)
        assert zone['pixel_pct'] == ref['pixel_pct']
        assert zone['visible_pct'] == ref['visible_pct']
        assert zone['composition'] == ref['composition']
        assert zone['label_key'] == ref['label_key']
        assert zone['luminance_pct'] is not None
        total += zone['luminance_pct']
    assert total == pytest.approx(100.0, abs=1e-12)


def test_cache_keeps_results_per_sampling_mode():
    """同一图片的 fast / fine 结果各自缓存，跨模式与未知模式不命中"""
    img = _gradient_image(64, 64)
    fast_step = get_luminance_sample_step(64, 64, 'fast')
    fine_step = get_luminance_sample_step(64, 64, 'fine')
    assert (fast_step, fine_step) == (2, 1)

    fast_result = e.analyze_color_distribution(img, fast_step)
    fine_result = e.analyze_color_distribution(img, fine_step)

    cache = e.ColorDistributionCache(max_size=4)
    cache.set('img', fast_result, 'fast')
    cache.set('img', fine_result, 'fine')

    assert cache.get('img', 'fast') is fast_result
    assert cache.get('img', 'fine') is fine_result
    assert cache.get('img', 'other') is None
    assert cache.get('other', 'fast') is None
