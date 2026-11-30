"""色相群引擎：分层抽样、找峰归属、范围与守恒

全部输入由 NumPy 代码构造，不读取本地图片、不写硬编码路径。
公开入口直接消费 `sample_hue_group_pixels()` / `analyze_hue_groups()`；
可见条件、角距、无峰分解等边界用同文件私有纯函数精确构造（sRGB uint8
无法落出任意 C/L 边界值）。
"""

import colorsys
import math

import numpy as np
import pytest

from core import color_distribution as e


def _solid(rgb, size=32):
    return np.full((size, size, 3), rgb, dtype=np.uint8)


def _lab_from_hcl(h_deg, C, L):
    """由色相角/chroma/明度构造 OKLab 数组（仅用于私有纯函数边界用例）"""
    h = np.radians(np.asarray(h_deg, dtype=np.float64))
    c = np.asarray(C, dtype=np.float64)
    l = np.asarray(L, dtype=np.float64)
    return np.stack([l, c * np.cos(h), c * np.sin(h)], axis=1)


def _top_level_area(result):
    total = sum(group['area_pct'] for group in result['groups'])
    if result['other_colored']:
        total += result['other_colored']['area_pct']
    if result['neutral_and_dark']:
        total += result['neutral_and_dark']['area_pct']
    return total


def _top_level_chroma(result):
    values = [group['chroma_pct'] for group in result['groups']]
    if result['other_colored']:
        values.append(result['other_colored']['chroma_pct'])
    if result['neutral_and_dark']:
        values.append(result['neutral_and_dark']['chroma_pct'])
    return values


def _numbers(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _numbers(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _numbers(item)
    elif isinstance(value, (float, np.floating)):
        yield float(value)


def _assert_no_nan(result):
    assert not any(math.isnan(value) for value in _numbers(result))


# ==================== 分层抽样 ====================

@pytest.mark.parametrize('shape', [(1200, 1600), (1030, 1030), (1800, 12), (17, 33)])
def test_sample_weight_sum_equals_pixel_count(shape):
    """权重和恒等于原图像素数（长边预算两侧均精确守恒）"""
    h, w = shape
    rgb, weights = e.sample_hue_group_pixels(np.zeros((h, w, 3), dtype=np.uint8))
    assert weights.dtype == np.float64
    assert rgb.shape[0] == weights.shape[0]
    assert abs(float(weights.sum()) - h * w) < 1e-9


def test_small_image_samples_every_pixel():
    """长边不超过预算时每个原像素都是样本，权重为 1"""
    img = np.arange(17 * 33 * 3, dtype=np.uint8).reshape(17, 33, 3)
    rgb, weights = e.sample_hue_group_pixels(img)
    assert rgb.shape[0] == 17 * 33
    assert np.all(weights == 1.0)
    assert np.array_equal(rgb, img.reshape(-1, 3))


def test_layered_sampling_only_uses_existing_pixels():
    """棋盘格：样本只含原图已有 RGB，不做插值或平均色"""
    yy, xx = np.indices((1600, 900))
    mask = (yy + xx) % 2 == 0
    a = np.array((10, 20, 30), dtype=np.uint8)
    b = np.array((200, 210, 220), dtype=np.uint8)
    img = np.where(mask[..., None], a, b).astype(np.uint8)
    rgb, _ = e.sample_hue_group_pixels(img)
    colors = {tuple(int(v) for v in row) for row in rgb}
    assert colors == {(10, 20, 30), (200, 210, 220)}


def test_sampling_is_deterministic():
    """固定种子两次调用逐字段一致"""
    img = np.random.default_rng(4).integers(0, 256, (1300, 700, 3), dtype=np.uint8)
    rgb1, w1 = e.sample_hue_group_pixels(img)
    rgb2, w2 = e.sample_hue_group_pixels(img)
    assert np.array_equal(rgb1, rgb2)
    assert np.array_equal(w1, w2)


# ==================== 顶层分解真值 ====================

def test_pure_red_is_single_group():
    """纯红：一个独立群，方向 red，面积与 chroma 均为 100%"""
    result = e.analyze_hue_groups(_solid((255, 0, 0)))
    assert len(result['groups']) == 1
    group = result['groups'][0]
    assert set(group) == {
        'direction_hue', 'direction_name', 'area_pct', 'chroma_pct',
        'retention_reason', 'coverage_ranges', 'concentrated_range',
        'composition',
    }
    assert group['direction_name'] == 'red'
    assert group['area_pct'] == pytest.approx(100.0)
    assert group['chroma_pct'] == pytest.approx(100.0)
    assert group['retention_reason'] == 'both'
    assert len(group['coverage_ranges']) == 1
    assert result['other_colored'] is None
    assert result['neutral_and_dark'] is None


@pytest.mark.parametrize('rgb,neutral_id', [
    ((0, 0, 0), 'neutral_0'),
    ((128, 128, 128), 'neutral_2'),
    ((255, 255, 255), 'neutral_4'),
])
def test_gray_scale_is_neutral_without_chroma(rgb, neutral_id):
    """黑/灰/白：全部近中性，chroma 百分比为 None（无 NaN）"""
    result = e.analyze_hue_groups(_solid(rgb))
    assert result['groups'] == []
    assert result['other_colored'] is None
    neutral = result['neutral_and_dark']
    assert neutral['area_pct'] == pytest.approx(100.0)
    assert neutral['chroma_pct'] is None
    assert [item['neutral_L_id'] for item in neutral['composition']] == [neutral_id]
    assert neutral['composition'][0]['chroma_pct'] is None
    _assert_no_nan(result)


def test_gray_plus_small_red_retained_by_chroma():
    """99% 灰 + 1% 红：红群面积 1% 未达 2%，凭 chroma 100% 独立保留"""
    img = _solid((128, 128, 128), 100)
    img.reshape(-1, 3)[:100] = (255, 0, 0)
    result = e.analyze_hue_groups(img)
    assert len(result['groups']) == 1
    group = result['groups'][0]
    assert group['retention_reason'] == 'chroma'
    assert group['area_pct'] == pytest.approx(1.0, abs=1e-9)
    assert group['chroma_pct'] == pytest.approx(100.0, abs=1e-9)
    assert result['neutral_and_dark']['area_pct'] == pytest.approx(99.0)
    assert result['neutral_and_dark']['chroma_pct'] == pytest.approx(0.0)


def test_four_equally_spaced_hues_produce_four_groups():
    """四色等距：完整返回四个独立群，无三群上限"""
    img = np.zeros((64, 64, 3), dtype=np.uint8)
    for index, hue in enumerate((0.0, 90.0, 180.0, 270.0)):
        r, g, b = colorsys.hsv_to_rgb(hue / 360.0, 0.8, 0.9)
        img[index * 16:(index + 1) * 16] = tuple(round(v * 255) for v in (r, g, b))
    result = e.analyze_hue_groups(img)
    assert len(result['groups']) == 4
    for group in result['groups']:
        assert group['area_pct'] == pytest.approx(25.0, abs=1e-6)
        assert sum(item['area_pct'] for item in group['composition']) == \
            pytest.approx(100.0, abs=1e-9)
    assert _top_level_area(result) == pytest.approx(100.0, abs=1e-12)


def test_weak_candidate_goes_to_other_colored():
    """99.5% 蓝 + 0.5% 红：弱候选并入其他彩色，其他彩色不计入群数"""
    img = _solid((0, 0, 255), 100)
    img.reshape(-1, 3)[:50] = (255, 0, 0)
    result = e.analyze_hue_groups(img)
    assert len(result['groups']) == 1
    other = result['other_colored']
    assert other is not None
    assert other['area_pct'] == pytest.approx(0.5, abs=1e-9)
    assert other['segments']
    assert sum(item['area_pct'] for item in other['segments']) == \
        pytest.approx(other['area_pct'], abs=1e-9)
    assert sum(item['chroma_pct'] for item in other['segments']) == \
        pytest.approx(other['chroma_pct'], abs=1e-9)
    assert sum(item['area_pct'] for item in other['composition']) == \
        pytest.approx(100.0, abs=1e-9)


def test_cross_zero_coverage_keeps_wrap_flag():
    """跨 0° 红：相邻占用 bin 合成一段并保留跨零标记"""
    img = np.zeros((64, 64, 3), dtype=np.uint8)
    img[:32] = (255, 0, 1)
    img[32:] = (255, 1, 0)
    result = e.analyze_hue_groups(img)
    group = result['groups'][0]
    assert len(group['coverage_ranges']) == 1
    assert group['coverage_ranges'][0]['wraps'] is True
    assert group['concentrated_range']['wraps'] is True


def test_very_dark_pixel_is_neutral_content():
    """纯 (0,0,1)：L 低于下限，归近中性及极暗内容 100%"""
    result = e.analyze_hue_groups(_solid((0, 0, 1)))
    assert result['groups'] == []
    neutral = result['neutral_and_dark']
    assert neutral['area_pct'] == pytest.approx(100.0)
    assert neutral['composition'][0]['neutral_L_id'] == 'neutral_0'


def test_dark_high_chroma_is_neutral_but_has_chroma():
    """极暗高彩 (0,0,16)：按 L 归近中性及极暗内容，chroma 仍为 100%"""
    result = e.analyze_hue_groups(_solid((0, 0, 16)))
    neutral = result['neutral_and_dark']
    assert neutral['area_pct'] == pytest.approx(100.0)
    assert neutral['chroma_pct'] == pytest.approx(100.0, abs=1e-9)
    _assert_no_nan(result)


def test_same_hue_two_lightness_stays_one_group():
    """同色相两种明度：仍是一个群，群内固定格构成拆成多个类别"""
    img = np.zeros((64, 64, 3), dtype=np.uint8)
    img[:32] = (120, 20, 20)
    img[32:] = (255, 120, 120)
    result = e.analyze_hue_groups(img)
    assert len(result['groups']) == 1
    composition = result['groups'][0]['composition']
    assert len(composition) >= 2
    assert sum(item['area_pct'] for item in composition) == \
        pytest.approx(100.0, abs=1e-9)


def test_low_chroma_background_is_neutral():
    """80% 低彩背景 + 20% 高彩内容：背景归近中性，高彩单独成群"""
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    img[:80] = (110, 110, 120)
    img[80:] = (255, 0, 255)
    result = e.analyze_hue_groups(img)
    assert len(result['groups']) == 1
    assert result['groups'][0]['area_pct'] == pytest.approx(20.0, abs=1e-9)
    assert result['neutral_and_dark']['area_pct'] == pytest.approx(80.0, abs=1e-9)


def test_monochrome_with_noise_keeps_dominant_group():
    """单色 + 小幅噪声：主群仍占绝对多数，面积守恒"""
    rng = np.random.default_rng(3)
    base = np.full((64, 64, 3), (0, 96, 255), dtype=np.uint8)
    noise = rng.integers(0, 8, (64, 64, 3), dtype=np.uint8)
    result = e.analyze_hue_groups((base.astype(int) + noise).astype(np.uint8))
    assert result['groups']
    assert result['groups'][0]['area_pct'] > 80.0
    assert _top_level_area(result) == pytest.approx(100.0, abs=1e-12)


# ==================== 私有纯函数边界 ====================

def test_visibility_boundary_is_inclusive():
    """可见彩色条件：C=0.02、L=0.08 边界值属于可见彩色"""
    C = np.array([0.02, 0.019999999, 0.02, 0.03])
    L = np.array([0.08, 0.5, 0.079999999, 0.08])
    assert e._hue_group_visible(C, L).tolist() == [True, False, False, True]


def test_member_max_distance_is_inclusive():
    """距峰中心恰为 60° 保留，超过即转其他彩色"""
    h = np.array([59.999, 60.0, 299.999, 300.0, 300.001])
    assert e._hue_group_keep(h, 0.0).tolist() == [True, True, False, True, True]


def test_segment_direction_threshold_sides():
    """方向合成向量长度低于 0.1 输出 None，高于时输出有限浮点与色名"""
    opposite = np.array([0.0, 180.0])
    assert e._hue_group_segment_direction(opposite, np.ones(2)) == (None, None)
    direction, name = e._hue_group_segment_direction(
        np.array([10.0, 20.0]), np.ones(2))
    assert direction is not None and math.isfinite(direction)
    assert name == e.hue_name(direction)


def test_coverage_ranges_split_discontinuous_clusters():
    """不连续占用簇拆成多段，每段给出成员实际最小/最大角且无遗漏"""
    hsb = np.array([0.5, 2.0, 90.5, 92.0])
    ranges = e._hue_group_coverage_ranges(hsb, np.ones(4))
    assert ranges == [
        {'start': 0.5, 'end': 2.0, 'wraps': False},
        {'start': 90.5, 'end': 92.0, 'wraps': False},
    ]
    for hue in hsb:
        assert sum(r['start'] <= hue <= r['end'] for r in ranges) == 1


def test_valley_tie_break_prefers_midpoint_then_lower_bin():
    """谷底并列：先取距两峰角距中点最近者，再取较小环形下标"""
    smoothed = np.ones(e.HUE_BINS)
    assert e._hue_group_valley_bin(smoothed, 0, 10) == 5
    assert e._hue_group_valley_bin(smoothed, 0, 9) == 4


def test_uniform_hue_histogram_has_no_group_and_single_other_segment():
    """均匀彩色无峰：独立群为 0，其他彩色方向分散但样本可完整分段"""
    h = np.arange(0.0, 360.0, 0.1)
    n = h.size
    C = np.full(n, 0.1)
    L = np.full(n, 0.6)
    weights = np.ones(n)
    visible = e._hue_group_visible(C, L)
    total_area = float(weights.sum())
    total_chroma = float(np.sum(weights * C))
    density = e._hue_group_density(C, weights, e._hue_group_bin_index(h), visible)
    assert e._find_circular_peaks(density) == []
    groups, residual = e._hue_group_decompose(
        _lab_from_hcl(h, C, L), C, h, h, weights, visible,
        total_area, total_chroma, {})
    assert groups == []
    assert residual.size == n
    segments = e._hue_group_other_segments(
        h, h, C, weights, residual, total_area, total_chroma)
    assert len(segments) == 1
    assert segments[0]['direction_hue'] is None
    assert segments[0]['area_pct'] == pytest.approx(100.0)
    assert len(segments[0]['coverage_ranges']) == 1


def test_far_members_are_excluded_from_group():
    """远距成员（>60°）不并入主群，转入其他彩色"""
    h = np.concatenate([np.zeros(8000), np.arange(0.0, 360.0, 0.1)])
    n = h.size
    C = np.full(n, 0.1)
    L = np.full(n, 0.6)
    weights = np.ones(n)
    visible = e._hue_group_visible(C, L)
    total_area = float(weights.sum())
    total_chroma = float(np.sum(weights * C))
    density = e._hue_group_density(C, weights, e._hue_group_bin_index(h), visible)
    peaks = e._find_circular_peaks(density)
    assert peaks == [0]
    groups, residual = e._hue_group_decompose(
        _lab_from_hcl(h, C, L), C, h, h, weights, visible,
        total_area, total_chroma, {})
    assert len(groups) == 1
    center = peaks[0] * (360.0 / e.HUE_BINS) + (360.0 / e.HUE_BINS) / 2.0
    residual_distance = np.abs((h[residual] - center + 180.0) % 360.0 - 180.0)
    assert residual.size > 0
    assert residual_distance.min() > e.HUE_GROUP_MAX_DISTANCE
    kept = np.setdiff1d(np.arange(n), residual)
    kept_distance = np.abs((h[kept] - center + 180.0) % 360.0 - 180.0)
    assert kept_distance.max() <= e.HUE_GROUP_MAX_DISTANCE


# ==================== 守恒与稳定性 ====================

def test_top_level_area_and_chroma_conservation():
    """顶层面积合计 100%；chroma 分母大于零时合计 100%；群内构成面积合计 100%"""
    img = np.random.default_rng(11).integers(
        0, 256, (160, 220, 3), dtype=np.uint8)
    result = e.analyze_hue_groups(img)
    assert _top_level_area(result) == pytest.approx(100.0, abs=1e-12)
    chroma = _top_level_chroma(result)
    assert all(value is not None for value in chroma)
    assert sum(chroma) == pytest.approx(100.0, abs=1e-12)
    for group in result['groups']:
        assert sum(item['area_pct'] for item in group['composition']) == \
            pytest.approx(100.0, abs=1e-9)
    _assert_no_nan(result)


def test_same_input_is_fieldwise_stable():
    """固定输入两次结果逐字段一致"""
    img = np.random.default_rng(5).integers(
        0, 256, (90, 130, 3), dtype=np.uint8)
    assert e.analyze_hue_groups(img) == e.analyze_hue_groups(img)


def test_group_results_are_stable_across_seeds(monkeypatch):
    """5 个固定种子：群数稳定、群面积最大差 <=0.15pp、主要类别 <=1.0pp"""
    monkeypatch.setattr(e, 'HUE_GROUP_SAMPLE_LONG_EDGE', 512)
    img = np.zeros((1400, 1400, 3), dtype=np.uint8)
    img[:, :630] = (255, 0, 0)
    img[:, 630:1050] = (0, 255, 0)
    img[:, 1050:] = (0, 0, 255)
    results = []
    for seed in range(5):
        monkeypatch.setattr(e, 'HUE_GROUP_SAMPLE_SEED', seed)
        results.append(e.analyze_hue_groups(img))
    assert {len(result['groups']) for result in results} == {3}
    for column in zip(*(result['groups'] for result in results)):
        areas = [group['area_pct'] for group in column]
        assert max(areas) - min(areas) <= 0.15
    for index in range(3):
        tops = []
        for result in results:
            composition = result['groups'][index]['composition']
            tops.append(next(item['area_pct'] for item in composition
                             if item['kind'] == 'category'))
        assert max(tops) - min(tops) <= 1.0


# ==================== 主入口接入 ====================

def _high_frequency_image() -> np.ndarray:
    """2px 棋盘：1024 双线性缩图会混出原图没有的颜色"""
    yy, xx = np.indices((100, 1100))
    mask = ((yy // 2 + xx // 2) % 2 == 0)[..., None]
    return np.where(mask, np.array((255, 0, 0), dtype=np.uint8),
                    np.array((0, 0, 255), dtype=np.uint8))


def test_distribution_result_carries_hue_groups_from_original_pixels():
    """主入口的 hue_groups 由缩图前的原图抽样，旧 hue_peaks 字段已删除"""
    img = _high_frequency_image()
    result = e.analyze_color_distribution(img, 1)
    assert 'hue_peaks' not in result
    assert result['hue_groups'] == e.analyze_hue_groups(img)
