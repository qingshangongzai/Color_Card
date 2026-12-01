"""固定格命名估算：主色系聚合、保留门槛、代表色同源与守恒

全部输入由 NumPy 代码构造；直接消费新引擎的构成辅助函数与
`analyze_hue_groups()`。模式参照 test_hue_composition.py 的合成信号用例。
"""

import math

import numpy as np
import pytest

from core import color_distribution as e

RED_CELLS = ((255, 0, 0), (200, 10, 20), (150, 0, 10), (120, 20, 20))
BLUE = (0, 0, 255)
GRAY = (128, 128, 128)


def _solid(rgb, size=32):
    return np.full((size, size, 3), rgb, dtype=np.uint8)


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


def _center(rgb):
    """单个样本量化后的固定格心 RGB"""
    lab = _to_lab([rgb])
    _, centers, _, _ = e._hue_group_grid_cells(
        lab, np.zeros(1), np.ones(1), np.ones(1, dtype=bool))
    return tuple(int(v) for v in centers[0])


def _composition(spec, background_area=0.0, background_chroma=0.0,
                 background=BLUE):
    """按（RGB, 面积, chroma）构造固定格输入并返回构成与格明细

    面积与 chroma 均为父集合绝对值；每个样本独占一个固定格。
    """
    points = [rgb for rgb, _, _ in spec]
    weights = [area for _, area, _ in spec]
    chromas = [chroma / area for _, area, chroma in spec]
    if background_area > 0.0:
        points.append(background)
        weights.append(background_area)
        chromas.append(background_chroma / background_area)
    lab = _to_lab(points)
    C = np.asarray(chromas, dtype=np.float64)
    w = np.asarray(weights, dtype=np.float64)
    sel = np.ones(len(points), dtype=bool)
    composition = e._hue_group_grid_composition(lab, C, w, sel, {})
    _, cell_rgb, cell_area, cell_chroma = e._hue_group_grid_cells(
        lab, C, w, sel)
    return composition, cell_rgb, cell_area, cell_chroma


def _family(composition, family_id):
    return next(item for item in composition
                if item['kind'] == 'family'
                and item['color_name']['family_id'] == family_id)


def _tree_families(composition):
    """顶层色系与“其他”明细中的未保留色系"""
    for item in composition:
        if item['kind'] == 'family':
            yield item
        elif item['kind'] == 'other':
            for child in item['details']:
                if child['kind'] == 'family':
                    yield child


def _red_indices(cell_rgb):
    return [index for index, rgb in enumerate(cell_rgb)
            if e.classify_color_name(tuple(int(v) for v in rgb))['family_id']
            == 'red']


def _expected_representative(rule, cell_rgb, cell_area, cell_chroma):
    """按契约在红系格中选出代表格：面积或 chroma 主序，格索引稳定决胜"""
    indices = _red_indices(cell_rgb)
    if rule == 'chroma':
        best = max(indices, key=lambda i: (cell_chroma[i], cell_area[i], -i))
    else:
        best = max(indices, key=lambda i: (cell_area[i], cell_chroma[i], -i))
    return tuple(int(v) for v in cell_rgb[best])


def _sort_key(item):
    """契约排序：面积降序、chroma 降序（None 排后）、代表 RGB 稳定决胜"""
    chroma = item['chroma_pct']
    return (-item['area_pct'], chroma is None, -(chroma or 0.0),
            str(item['rgb']))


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


def test_same_family_categories_retain_as_family():
    """同一主色系多个四字段类别单独低于门槛，色系合计达到面积门槛时保留"""
    spec = [(RED_CELLS[0], 0.8, 0.004), (RED_CELLS[1], 0.8, 0.004),
            (RED_CELLS[3], 0.8, 0.004)]
    composition, _, _, _ = _composition(
        spec, background_area=97.6, background_chroma=48.8)
    red = _family(composition, 'red')
    assert red['retention_reason'] == 'area'
    assert red['area_pct'] == pytest.approx(2.4, abs=1e-9)
    assert len(red['details']) == 3
    for detail in red['details']:
        assert detail['area_pct'] < 2.0
        assert e._hue_group_retention(
            detail['area_pct'], detail['chroma_pct']) is None


def test_chroma_only_family_retention():
    """面积低于 2% 但色系 chroma 贡献达到 3%：仅凭 chroma 保留"""
    spec = [(rgb, 1.0, chroma) for rgb, chroma in
            zip(RED_CELLS, (0.2, 0.1, 0.3, 0.4))]
    composition, _, _, _ = _composition(
        spec, background_area=396.0, background_chroma=0.396)
    red = _family(composition, 'red')
    assert red['retention_reason'] == 'chroma'
    assert red['area_pct'] == pytest.approx(1.0, abs=1e-9)
    assert red['chroma_pct'] > e.HUE_GROUP_MIN_CHROMA_PCT


def test_same_family_categories_retain_by_combined_chroma():
    """类别 chroma 单独不足 3%，色系合计达到 3% 时凭 chroma 保留"""
    spec = [(RED_CELLS[0], 0.5, 2.0), (RED_CELLS[2], 0.5, 2.0)]
    composition, _, _, _ = _composition(
        spec, background_area=99.0, background_chroma=96.0)
    red = _family(composition, 'red')
    assert red['retention_reason'] == 'chroma'
    assert red['area_pct'] == pytest.approx(1.0, abs=1e-9)
    assert red['chroma_pct'] == pytest.approx(4.0, abs=1e-9)
    assert len(red['details']) == 2
    for detail in red['details']:
        assert e._hue_group_retention(
            detail['area_pct'], detail['chroma_pct']) is None


# ==================== 代表色与名称同源 ====================

def test_grid_composition_name_and_rgb_share_source():
    """色系与四字段类别代表色均由同一最终 RGB 产生名称与色块"""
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
        assert item['kind'] == 'family'
        assert set(item) == {'kind', 'color_name', 'neutral_L_id', 'rgb',
                             'area_pct', 'chroma_pct', 'retention_reason',
                             'details'}
        assert item['neutral_L_id'] is None
        assert isinstance(item['rgb'], tuple) and len(item['rgb']) == 3
        assert all(isinstance(v, int) and 0 <= v <= 255 for v in item['rgb'])
        _name_matches(item)
        assert item['details']
        for detail in item['details']:
            assert detail['kind'] == 'category'
            assert detail['retention_reason'] is None
            assert detail['details'] == []
            _name_matches(detail)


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
    composition = result['groups'][0]['composition']
    representatives = {item['rgb'] for item in _tree_families(composition)}
    representatives |= {detail['rgb'] for item in _tree_families(composition)
                        for detail in item['details']}
    assert representatives <= set(calls)


def test_cell_center_clipping_is_used_for_name():
    """越界格心经裁剪量化后命名：代表 RGB 不沿用原始像素"""
    result = e.analyze_hue_groups(_solid((90, 0, 184)))
    item = result['groups'][0]['composition'][0]
    assert item['kind'] == 'family'
    assert item['rgb'] != (90, 0, 184)
    _name_matches(item)


@pytest.mark.parametrize('spec,background_area,background_chroma,reason', [
    ([(RED_CELLS[0], 4.0, 0.1), (RED_CELLS[1], 3.0, 0.2),
      (RED_CELLS[2], 2.0, 0.3), (RED_CELLS[3], 1.0, 0.4)], 90.0, 0.0, 'both'),
    ([(RED_CELLS[0], 1.0, 0.1), (RED_CELLS[1], 1.0, 0.2),
      (RED_CELLS[2], 1.0, 0.3), (RED_CELLS[3], 1.0, 0.4)], 96.0, 0.0, 'both'),
    ([(RED_CELLS[0], 4.0, 0.02), (RED_CELLS[1], 3.0, 0.02),
      (RED_CELLS[2], 2.0, 0.02), (RED_CELLS[3], 1.0, 0.02)], 90.0, 45.0,
     'area'),
    ([(RED_CELLS[0], 1.0, 0.4), (RED_CELLS[1], 1.0, 0.4),
      (RED_CELLS[2], 1.0, 0.4), (RED_CELLS[3], 2.0, 0.4)], 495.0, 0.495,
     'chroma'),
    ([(RED_CELLS[0], 1.0, 0.4), (RED_CELLS[1], 1.0, 0.4),
      (RED_CELLS[2], 1.0, 0.4), (RED_CELLS[3], 1.0, 0.4)], 496.0, 0.496,
     'chroma'),
])
def test_family_representative_by_retention_reason(spec, background_area,
                                                   background_chroma, reason):
    """area/both 取面积最大格，chroma 取 chroma 贡献最高格，并列按契约决胜"""
    composition, cell_rgb, cell_area, cell_chroma = _composition(
        spec, background_area=background_area,
        background_chroma=background_chroma)
    red = _family(composition, 'red')
    assert red['retention_reason'] == reason
    rule = 'chroma' if reason == 'chroma' else 'area'
    expected = _expected_representative(rule, cell_rgb, cell_area, cell_chroma)
    assert red['rgb'] == expected
    assert e.classify_color_name(red['rgb'])['family_id'] == 'red'
    assert red['color_name'] == e.classify_color_name(red['rgb'])
    assert red['details']


def test_unretained_family_uses_area_representative():
    """未保留色系整体进入“其他”，代表格取面积最大格"""
    spec = [(rgb, 1.0, 0.001) for rgb in RED_CELLS]
    composition, cell_rgb, cell_area, cell_chroma = _composition(
        spec, background_area=396.0, background_chroma=100.0)
    other = composition[-1]
    assert other['kind'] == 'other'
    assert other['rgb'] is None and other['color_name'] is None
    assert other['retention_reason'] is None
    families = [item for item in other['details'] if item['kind'] == 'family']
    assert len(families) == 1
    red = families[0]
    assert red['retention_reason'] is None
    expected = _expected_representative(
        'area', cell_rgb, cell_area, cell_chroma)
    assert red['rgb'] == expected
    assert red['color_name'] == e.classify_color_name(red['rgb'])


# ==================== 结构、排序与守恒 ====================

def test_family_and_other_conservation():
    """顶层面积与有效 chroma 合计 100%；色系与四字段明细分别守恒"""
    spec = [(RED_CELLS[0], 4.0, 0.1), (RED_CELLS[1], 3.0, 0.2),
            (RED_CELLS[2], 0.5, 0.01), (RED_CELLS[3], 0.5, 0.01)]
    composition, _, _, _ = _composition(
        spec, background_area=92.0, background_chroma=20.0)
    assert sum(item['area_pct'] for item in composition) == \
        pytest.approx(100.0, abs=1e-9)
    assert sum(item['chroma_pct'] for item in composition) == \
        pytest.approx(100.0, abs=1e-9)
    for item in composition:
        if item['kind'] == 'other':
            assert sum(child['area_pct'] for child in item['details']) == \
                pytest.approx(item['area_pct'], abs=1e-9)
            for child in item['details']:
                assert sum(d['area_pct'] for d in child['details']) == \
                    pytest.approx(child['area_pct'], abs=1e-9)
            continue
        assert sum(detail['area_pct'] for detail in item['details']) == \
            pytest.approx(item['area_pct'], abs=1e-9)
        assert sum(detail['chroma_pct'] for detail in item['details']) == \
            pytest.approx(item['chroma_pct'], abs=1e-9)


def test_family_order_ties_use_representative_rgb():
    """面积与 chroma 并列时按代表 RGB 完整排序"""
    composition, _, _, _ = _composition(
        [(RED_CELLS[0], 50.0, 50.0)],
        background_area=50.0, background_chroma=50.0)
    families = [item for item in composition if item['kind'] == 'family']
    assert len(families) == 2
    assert families == sorted(families, key=_sort_key)


def test_category_order_ties_use_representative_rgb():
    """色系内四字段类别使用同一排序规则，并列时按代表 RGB 决胜"""
    spec = [(rgb, 1.0, 0.25) for rgb in RED_CELLS]
    composition, _, _, _ = _composition(
        spec, background_area=96.0, background_chroma=0.0)
    red = _family(composition, 'red')
    details = red['details']
    assert len(details) == 4
    assert details == sorted(details, key=_sort_key)
    assert all(detail['retention_reason'] is None for detail in details)


def test_secondary_family_is_not_double_counted():
    """带次要色系的类别只归主色系，不在次要色系下重复计数"""
    primary = _center((0, 136, 153))
    name = e.classify_color_name(primary)
    assert name['secondary_family_id'] is not None
    composition, _, _, _ = _composition(
        [((0, 136, 153), 60.0, 30.0)],
        background_area=40.0, background_chroma=0.0, background=GRAY)
    families = list(_tree_families(composition))
    family_ids = [item['color_name']['family_id'] for item in families]
    assert family_ids.count(name['family_id']) == 1
    assert name['secondary_family_id'] not in family_ids
    detail_ids = [detail['color_name']['secondary_family_id']
                  for item in families for detail in item['details']]
    assert detail_ids.count(name['secondary_family_id']) == 1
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
        for detail in item['details']:
            assert detail['chroma_pct'] is None


def test_zero_chroma_other_and_nested_details_are_none():
    """零 chroma 父集合中未保留色系进入其他，其他与嵌套明细 chroma 均为 None"""
    rgbs = np.array([(255, 255, 255), (0, 0, 0)], dtype=np.uint8)
    lab = _to_lab(rgbs)
    lab[:, 1] = 0.0
    lab[:, 2] = 0.0
    weights = np.array([1.0, 99.0])
    composition = e._hue_group_grid_composition(
        lab, np.zeros(2), weights, np.ones(2, dtype=bool), {})
    other = composition[-1]
    assert other['kind'] == 'other'
    assert other['chroma_pct'] is None
    assert other['details']
    for family in other['details']:
        assert family['chroma_pct'] is None
        assert all(detail['chroma_pct'] is None
                   for detail in family['details'])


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
                for item in _tree_families(result['groups'][0]['composition'])}
    assert 'gray' in families


def test_dark_high_chroma_neutral_group_keeps_chroma_percentage():
    """极暗高彩归近中性及极暗内容后仍可报告组内 chroma 百分比"""
    result = e.analyze_hue_groups(_solid((0, 0, 16)))
    item = result['neutral_and_dark']['composition'][0]
    assert item['chroma_pct'] == pytest.approx(100.0, abs=1e-9)
    assert item['retention_reason'] == 'both'