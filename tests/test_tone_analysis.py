"""明度分析服务测试：三分区边界、自适应采样与缓存隔离

三分区边界 85/170 统一由 core.color.ZONE_WIDTH 派生。数组路径与直方图路径
必须给出相同的占比和其他统计量；中位数是已知的路径差异，不纳入相等断言。
"""

import numpy as np
import pytest

from core import color_distribution as e
from core.color import (
    ZONE_WIDTH,
    calculate_luminance_from_array,
    get_luminance_sample_step,
    get_luminance_zone_bounds,
    luminance_zone_pcts,
)
from core.histogram_service import HistogramService
from core.tone_analysis import ToneAnalysisCache, ToneAnalysisService


def _tone_image() -> np.ndarray:
    """确定性中性灰阶梯图：明度覆盖 0-254，每个灰阶占 4 行 × 8 列"""
    blocks = [
        np.full((4, 8, 3), value, dtype=np.uint8)
        for value in range(0, 256, 2)
    ]
    return np.concatenate(blocks, axis=0)


def _histogram_stats(gray: np.ndarray) -> dict:
    """按 HistogramService 的算法从直方图得出统计量"""
    histogram, _ = np.histogram(gray, bins=256, range=(0, 256))
    service = HistogramService(use_cache=False)
    return service._calculate_histogram_stats(histogram.tolist())


def test_luminance_zone_bounds_derived_from_zone_width():
    """边界由 ZONE_WIDTH 派生为 (85, 86, 170, 171)，不出现 84/169"""
    assert get_luminance_zone_bounds() == (85, 86, 170, 171)
    assert round(3 * ZONE_WIDTH) == 85
    assert round(6 * ZONE_WIDTH) == 170


@pytest.mark.parametrize('width, height, expected', [
    (100, 100, 2),
    (1000, 1000, 2),      # 1.0MP 恰在阈值上，不升档
    (1001, 1000, 3),
    (2000, 2000, 3),      # 4.0MP
    (2001, 2000, 4),
    (4000, 2000, 4),      # 8.0MP
    (4001, 2000, 5),
    (5000, 4000, 5),      # 20.0MP
    (5001, 4000, 6),
    (4000, 6000, 6),      # 24MP 实证图尺寸
])
def test_luminance_sample_step_fast(width, height, expected):
    """fast 按完整图像素数取 2/3/4/5/6，阈值 >1M/>4M/>8M/>20M"""
    assert get_luminance_sample_step(width, height, 'fast') == expected


def test_luminance_sample_step_fine_always_one():
    """fine 不看尺寸，一律 1"""
    assert get_luminance_sample_step(100, 100, 'fine') == 1
    assert get_luminance_sample_step(4000, 6000, 'fine') == 1


def test_luminance_sample_step_non_fine_uses_fast_rule():
    """非 fine 的模式名一律走 fast 规则"""
    assert get_luminance_sample_step(4000, 6000, 'unknown') == 6


def test_boundary_grayscale_splits_evenly():
    """闭区间边界值 [0, 85, 86, 170, 171, 255] 三区各 33.333%"""
    gray = np.array([0, 85, 86, 170, 171, 255], dtype=np.uint8)
    pcts = luminance_zone_pcts(gray)
    expected = 2 / 6 * 100
    assert pcts['dark'] == pytest.approx(expected, abs=1e-12)
    assert pcts['mid'] == pytest.approx(expected, abs=1e-12)
    assert pcts['bright'] == pytest.approx(expected, abs=1e-12)

    stats = _histogram_stats(gray)
    histogram, _ = np.histogram(gray, bins=256, range=(0, 256))
    hist_result = ToneAnalysisService().analyze_from_histogram(
        histogram=histogram,
        mean=stats['mean'],
        median=stats['median'],
        std=stats['std'],
        min_val=stats['min_val'],
        max_val=stats['max_val'],
    )
    assert hist_result.shadows == pytest.approx(pcts['dark'], abs=1e-12)
    assert hist_result.midtones == pytest.approx(pcts['mid'], abs=1e-12)
    assert hist_result.highlights == pytest.approx(pcts['bright'], abs=1e-12)


def test_luminance_zone_pcts_empty_array_returns_zeros():
    """空数组返回三个 0.0，不抛除零错误"""
    assert luminance_zone_pcts(np.array([], dtype=np.uint8)) == {
        'dark': 0.0, 'mid': 0.0, 'bright': 0.0,
    }


def test_array_and_histogram_paths_agree():
    """同一灰度：占比、均值、标准差、置信度按 1e-12 一致，极值/波峰/基调/调性相等"""
    img = _tone_image()
    service = ToneAnalysisService()
    array_result = service.analyze_from_array(img, 1)

    gray = calculate_luminance_from_array(img)
    assert gray.size > 0
    stats = _histogram_stats(gray)
    histogram, _ = np.histogram(gray, bins=256, range=(0, 256))
    hist_result = service.analyze_from_histogram(
        histogram=histogram,
        mean=stats['mean'],
        median=stats['median'],
        std=stats['std'],
        min_val=stats['min_val'],
        max_val=stats['max_val'],
    )

    assert hist_result.shadows == pytest.approx(array_result.shadows, abs=1e-12)
    assert hist_result.midtones == pytest.approx(array_result.midtones, abs=1e-12)
    assert hist_result.highlights == pytest.approx(array_result.highlights, abs=1e-12)
    assert hist_result.mean == pytest.approx(array_result.mean, abs=1e-12)
    assert hist_result.std == pytest.approx(array_result.std, abs=1e-12)
    assert hist_result.tone_key_confidence == pytest.approx(
        array_result.tone_key_confidence, abs=1e-12)
    assert hist_result.tone_range_confidence == pytest.approx(
        array_result.tone_range_confidence, abs=1e-12)
    assert hist_result.min_val == array_result.min_val
    assert hist_result.max_val == array_result.max_val
    assert hist_result.peak_position == array_result.peak_position
    assert hist_result.tone_key == array_result.tone_key
    assert hist_result.tone_range == array_result.tone_range

    total = array_result.shadows + array_result.midtones + array_result.highlights
    assert total == pytest.approx(100.0, abs=1e-12)
    # 中位数是已知路径差异：数组路径用 np.median，直方图路径取累计计数首个过半
    # bin，本向量分别为 127 与 126，不纳入一致断言。


def test_explicit_sample_step_is_honoured():
    """显式步长 1/6 均按传入值采样，占比逐值等于该步长的手算结果"""
    img = _tone_image()
    service = ToneAnalysisService()

    for step in (1, 6):
        result = service.analyze_from_array(img, step)
        gray = calculate_luminance_from_array(img[::step, ::step])
        pcts = luminance_zone_pcts(gray)
        assert result.shadows == pcts['dark']
        assert result.midtones == pcts['mid']
        assert result.highlights == pcts['bright']
        assert result.mean == float(np.mean(gray))

    # 两种步长的样本不同，占比不应相等（证明步长确实生效）
    step1 = service.analyze_from_array(img, 1)
    step6 = service.analyze_from_array(img, 6)
    assert (step1.shadows, step1.midtones) != (step6.shadows, step6.midtones)


def test_tone_cache_isolated_by_sampling_mode():
    """同一图片 fine 与 fast 互不命中，同模式可命中"""
    service = ToneAnalysisService()
    img = _tone_image()
    fine_result = service.analyze_from_array(img, 1)
    fast_result = service.analyze_from_array(img, 6)

    cache = ToneAnalysisCache(max_size=4)
    cache.set('img', fine_result, 'fine')
    cache.set('img', fast_result, 'fast')

    assert cache.get('img', 'fine') is fine_result
    assert cache.get('img', 'fast') is fast_result
    assert cache.get('img', 'unknown') is None
    assert cache.get('other', 'fine') is None


def test_color_cache_isolated_by_sampling_mode_and_model_version(monkeypatch):
    """色彩分布缓存按采样模式隔离，命名模型版本隔离仍有效"""
    monkeypatch.setattr(e, 'get_naming_model_version', lambda: 'v1')
    cache = e.ColorDistributionCache(max_size=4)
    cache.set('img', {'mode': 'fine'}, 'fine')
    cache.set('img', {'mode': 'fast'}, 'fast')

    assert cache.get('img', 'fine') == {'mode': 'fine'}
    assert cache.get('img', 'fast') == {'mode': 'fast'}

    monkeypatch.setattr(e, 'get_naming_model_version', lambda: 'v2')
    assert cache.get('img', 'fine') is None
    assert cache.get('img', 'fast') is None
