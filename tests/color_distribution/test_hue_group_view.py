"""色相群视图模型：面积取整与合计、空状态、详情内容与六语言

不构造对话框：`_hue_groups_view` 是静态方法，只依赖 hue_groups 字典与词条。
引擎真值用合成图构造；特殊分支（多段覆盖、零分母、高彩小面积类别）用手工
字典精确构造，避免依赖真实图片与数值 golden。
"""

import colorsys
import re

import numpy as np
import pytest

import ui.color_distribution_charts  # noqa: F401  先加载 ui 子模块，绕开 ui/dialogs 包初始化互引
from core import color_distribution as e
from core.color_naming import classify_color_name
from dialogs.color_distribution_dialog import ColorDistributionDialog
from utils import get_locale_manager, tr

LOCALES = ('EN_US', 'FR_FR', 'HY_FT', 'HY_JT', 'JA_JP', 'RU_RU')


@pytest.fixture(autouse=True)
def _load_locale():
    """加载简体中文词条，测试结束后恢复原语言，避免污染其他测试"""
    manager = get_locale_manager()
    previous = manager.get_current_language()
    manager.load_language('HY_JT')
    yield
    manager.load_language(previous)


# ==================== 合成图与手工视图字典 ====================

def _blocks(view: dict, kind: str) -> list[dict]:
    return [block for block in view['blocks'] if block['kind'] == kind]


def _area_of(text: str) -> int:
    """取文案中的整数面积；<1% 按 0 个单位计"""
    if '<1%' in text:
        return 0
    return int(re.search(r'(\d+)%', text).group(1))


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def _range(start: float, end: float, wraps: bool = False) -> dict:
    return {'start': start, 'end': end, 'wraps': wraps}


def _category(area: float, chroma: float | None = 10.0,
              reason: str | None = None,
              rgb: tuple[int, int, int] = (200, 30, 30)) -> dict:
    return {
        'kind': 'category', 'color_name': classify_color_name(rgb),
        'neutral_L_id': None, 'rgb': rgb, 'area_pct': area,
        'chroma_pct': chroma, 'retention_reason': reason, 'details': [],
    }


def _family(area: float = 100.0, chroma: float | None = 10.0,
            reason: str | None = 'area',
            rgb: tuple[int, int, int] = (200, 30, 30),
            details: list[dict] | None = None) -> dict:
    """主色系条目：明细默认为一个同色四字段类别"""
    categories = details if details is not None else [
        _category(area, chroma, None, rgb)]
    return {
        'kind': 'family', 'color_name': classify_color_name(rgb),
        'neutral_L_id': None, 'rgb': rgb, 'area_pct': area,
        'chroma_pct': chroma, 'retention_reason': reason,
        'details': categories,
    }


def _other_item(area: float, chroma: float | None,
                families: list[dict]) -> dict:
    """合并后的其他条目：明细为未保留色系"""
    return {
        'kind': 'other', 'color_name': None, 'neutral_L_id': None,
        'rgb': None, 'area_pct': area, 'chroma_pct': chroma,
        'retention_reason': None, 'details': families,
    }


def _uncertain(area: float, chroma: float | None = 10.0,
               candidates: list[str] | None = None,
               reasons: list[str] | None = None) -> dict:
    """名称不确定的顶层构成条目：不带代表色块与色相，明细为分组证据"""
    group = {
        'kind': 'uncertain_group', 'color_name': None, 'neutral_L_id': None,
        'rgb': (135, 79, 87), 'area_pct': area, 'chroma_pct': chroma,
        'retention_reason': None, 'details': [],
        'candidate_family_ids': (candidates
                                 if candidates is not None
                                 else ['brown', 'red', 'purple']),
        'uncertainty_reasons': (reasons if reasons is not None
                                else ['family_competition']),
    }
    return {
        'kind': 'uncertain', 'color_name': None, 'neutral_L_id': None,
        'rgb': None, 'area_pct': area, 'chroma_pct': chroma,
        'retention_reason': None, 'details': [group],
    }


def _neutral_category(group: int, area: float,
                      chroma: float | None) -> dict:
    return {
        'kind': 'category', 'color_name': None,
        'neutral_L_id': f'neutral_{group}', 'rgb': (40, 40, 40),
        'area_pct': area, 'chroma_pct': chroma, 'retention_reason': 'area',
        'details': [],
    }


def _group(area: float = 50.0, chroma: float | None = 50.0,
           reason: str = 'area', direction: float = 10.0,
           name: str = 'red', coverage: list[dict] | None = None,
           concentrated: dict | None = None,
           composition: list[dict] | None = None) -> dict:
    return {
        'direction_hue': direction, 'direction_name': name,
        'area_pct': area, 'chroma_pct': chroma, 'retention_reason': reason,
        'coverage_ranges': coverage if coverage is not None else [_range(2.0, 18.0)],
        'concentrated_range': concentrated if concentrated is not None
        else _range(4.0, 16.0),
        'composition': composition if composition is not None
        else [_family(100.0)],
    }


def _other(area: float = 20.0, chroma: float | None = 30.0,
           composition: list[dict] | None = None,
           segments: list[dict] | None = None) -> dict:
    return {
        'area_pct': area, 'chroma_pct': chroma,
        'composition': composition if composition is not None
        else [_family(100.0)],
        'segments': segments if segments is not None else [{
            'direction_hue': 200.0, 'direction_name': 'blue',
            'area_pct': area, 'chroma_pct': 30.0,
            'coverage_ranges': [_range(190.0, 210.0)],
        }],
    }


def _neutral(area: float = 30.0, chroma: float | None = 20.0,
             composition: list[dict] | None = None) -> dict:
    return {
        'area_pct': area, 'chroma_pct': chroma,
        'composition': composition if composition is not None
        else [_neutral_category(1, 100.0, 20.0)],
    }


def _hue_groups(groups: list[dict], other: dict | None = None,
                neutral: dict | None = None) -> dict:
    return {'groups': groups, 'other_colored': other,
            'neutral_and_dark': neutral}


def _rgb(hue: float, saturation: float = 0.8, value: float = 0.9
         ) -> tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb((hue % 360.0) / 360.0, saturation, value)
    return (round(r * 255), round(g * 255), round(b * 255))


def _five_hue_image() -> np.ndarray:
    """五色等距：五个独立群，面积各 20%，用于验证不截断"""
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    for index, hue in enumerate((0.0, 72.0, 144.0, 216.0, 288.0)):
        img[index * 20:(index + 1) * 20] = _rgb(hue)
    return img


# ==================== 面积取整与合计 ====================

def test_largest_remainder_keeps_hundred():
    """最大余数法：整数合计恰为 100，并列按输入顺序"""
    assert ColorDistributionDialog._largest_remainder([33.333, 33.333, 33.334], 0) \
        == [33.0, 33.0, 34.0]
    assert sum(ColorDistributionDialog._largest_remainder(
        [33.333, 33.333, 33.334], 0)) == 100.0
    assert ColorDistributionDialog._largest_remainder([50.0, 50.0], 0) == [50.0, 50.0]


def test_top_level_and_parent_area_sums():
    """顶层面积整数合计 100，每个父集合内构成面积整数合计 100"""
    view = ColorDistributionDialog._hue_groups_view(
        e.analyze_hue_groups(_five_hue_image()))
    assert len(_blocks(view, 'group')) == 5
    top = sum(_area_of(block['area_text']) for block in view['blocks'])
    assert top == 100
    for block in view['blocks']:
        for section in block['sections']:
            total = sum(_area_of(item['text']) for item in section['items'])
            assert total == 100, (block['kind'], section['title'], total)


def test_small_retained_group_shows_less_than_one():
    """0.4% 面积但 chroma 达标的群显示 <1% 与高彩小面积标记，不显示 0%"""
    img = np.full((100, 100, 3), (128, 128, 128), dtype=np.uint8)
    flat = img.reshape(-1, 3)
    flat[:3000] = (120, 60, 60)      # 30% 低彩暖色群
    flat[3000:3040] = (0, 0, 255)    # 0.4% 高彩蓝群，凭 chroma 独立保留
    view = ColorDistributionDialog._hue_groups_view(e.analyze_hue_groups(img))
    groups = _blocks(view, 'group')
    assert len(groups) == 2
    small = min(groups, key=lambda block: _area_of(block['area_text']))
    assert small['badge'] == tr('color_distribution.hue_group_chroma_only')
    assert '<1%' in small['area_text']
    assert '0.4%' in ' '.join(small['details'])
    assert sum(_area_of(block['area_text']) for block in view['blocks']) == 100


def test_chroma_only_family_badge_and_detail_value():
    """色系仅凭 chroma 保留时摘要带标记，详情保留实际 chroma 一位小数"""
    group = _group(area=100.0, composition=[
        _family(98.0, 1.0, 'area'),
        _family(1.0, 60.0, 'chroma', rgb=(0, 0, 255)),
    ])
    view = ColorDistributionDialog._hue_groups_view(_hue_groups([group]))
    items = view['blocks'][0]['sections'][0]['items']
    assert len(items) == 2
    assert items[0]['badge'] == ''
    assert items[1]['badge'] == tr('color_distribution.hue_group_chroma_only')
    assert '60.0%' in ' '.join(items[1]['details'])
    assert tr('color_distribution.hue_group_retention_chroma') in ' '.join(
        items[1]['details'])


def test_category_badge_is_not_inherited_from_family():
    """四字段类别不显示色系级高彩标记，保留依据只在色系层"""
    family = _family(10.0, 60.0, 'chroma', details=[
        _category(10.0, 60.0)])
    view = ColorDistributionDialog._hue_groups_view(
        _hue_groups([_group(area=100.0, composition=[family])]))
    item = view['blocks'][0]['sections'][0]['items'][0]
    child = item['children'][0]
    assert item['badge'] == tr('color_distribution.hue_group_chroma_only')
    assert child['badge'] == ''
    retention_label = tr('color_distribution.hue_group_detail_retention')
    assert all(retention_label not in line for line in child['details'])


def test_family_summary_uses_family_label_and_children_keep_full_name():
    """摘要只显示主色系；完整四字段名称仅出现在类别子项"""
    family = _family(100.0, 12.0, 'both', rgb=(200, 10, 20), details=[
        _category(100.0, 12.0, None, rgb=(150, 0, 10))])
    view = ColorDistributionDialog._hue_groups_view(
        _hue_groups([_group(area=100.0, composition=[family])]))
    item = view['blocks'][0]['sections'][0]['items'][0]
    assert tr('color_name.family_red') in item['text']
    full_child_name = ColorDistributionDialog._color_name_text(
        family['details'][0]['color_name'])
    assert full_child_name not in item['text']
    child = item['children'][0]
    assert full_child_name in child['text']
    assert child['children'] == []
    assert child['rgb'] is not None


def test_chroma_detail_keeps_one_decimal():
    """彩度贡献在详情保留一位小数，不参与面积取整"""
    group = _group(area=100.0, chroma=12.3456,
                   composition=[_family(100.0, 12.3456)])
    details = _blocks(ColorDistributionDialog._hue_groups_view(
        _hue_groups([group])), 'group')[0]['details']
    assert '12.3%' in ' '.join(details)


def test_pct_text_distinguishes_tiny_and_exact_zero():
    """一位小数显示：精确零报 0%，非零不足 0.05% 报 <0.1%"""
    assert ColorDistributionDialog._pct_text(0.0) == '0%'
    assert ColorDistributionDialog._pct_text(0.04) == tr(
        'color_distribution.hue_group_less_than_point_one')
    assert ColorDistributionDialog._pct_text(0.05) == '0.1%'
    assert ColorDistributionDialog._pct_text(12.345) == '12.3%'


def test_tiny_area_and_chroma_show_less_than_point_one():
    """非零但四舍五入为 0 的面积与彩度不显示 0.0%"""
    group = _group(area=100.0, chroma=0.03, composition=[
        _family(99.96, 99.97, 'both'),
        _family(0.04, 0.03, 'chroma', rgb=(0, 0, 255)),
    ])
    block = _blocks(ColorDistributionDialog._hue_groups_view(
        _hue_groups([group])), 'group')[0]
    less = tr('color_distribution.hue_group_less_than_point_one')
    chroma_line = tr(
        'color_distribution.hue_group_detail_line',
        label=tr('color_distribution.hue_group_detail_chroma'), value=less)
    assert chroma_line in block['details']
    item = block['sections'][0]['items'][-1]
    area_line = tr(
        'color_distribution.hue_group_detail_line',
        label=tr('color_distribution.hue_group_detail_area'), value=less)
    assert area_line in item['details']


def test_exact_zero_chroma_shows_plain_zero():
    """精确为零的彩度显示 0%，不显示 0.0%"""
    group = _group(area=100.0, chroma=0.0)
    details = _blocks(ColorDistributionDialog._hue_groups_view(
        _hue_groups([group])), 'group')[0]['details']
    zero_line = tr(
        'color_distribution.hue_group_detail_line',
        label=tr('color_distribution.hue_group_detail_chroma'), value='0%')
    assert zero_line in details
    bad_line = tr(
        'color_distribution.hue_group_detail_line',
        label=tr('color_distribution.hue_group_detail_chroma'), value='0.0%')
    assert bad_line not in details


# ==================== 空状态与零分母 ====================

def test_zero_groups_reports_no_direction_and_other_block():
    """零峰结果：0 个主要色相群，其他彩色另列且不计入群数"""
    view = ColorDistributionDialog._hue_groups_view(
        _hue_groups([], other=_other(area=100.0, chroma=100.0)))
    header = view['header']
    assert header['count_text'] == tr(
        'color_distribution.hue_group_count_zero_direction')
    assert _blocks(view, 'group') == []
    other = _blocks(view, 'other')
    assert len(other) == 1
    assert tr('color_distribution.hue_group_other_title') == other[0]['title']
    segment_section = [section for section in other[0]['sections']
                       if section['title'] == tr(
                           'color_distribution.hue_group_segments_title')]
    assert segment_section, '其他彩色必须有方向段小节'
    assert segment_section[0]['items']
    segment_details = ' '.join(segment_section[0]['items'][0]['details'])
    assert tr('color_distribution.hue_group_detail_area') in segment_details
    assert tr('color_distribution.hue_group_detail_chroma') in segment_details


def test_all_neutral_shows_dash_without_nan():
    """全灰图：群数为 0，零分母显示 — 与无彩度贡献说明，无 NaN/None"""
    view = ColorDistributionDialog._hue_groups_view(
        e.analyze_hue_groups(np.full((32, 32, 3), 128, dtype=np.uint8)))
    assert view['header']['count_text'] == tr(
        'color_distribution.hue_group_count_zero_neutral')
    assert _blocks(view, 'group') == []
    neutral_blocks = _blocks(view, 'neutral')
    assert len(neutral_blocks) == 1
    section = neutral_blocks[0]['sections'][0]
    assert section['title'] == tr(
        'color_distribution.hue_group_neutral_composition_title')
    assert section['note'] == tr(
        'color_distribution.hue_group_neutral_composition_note')
    texts = list(_strings(view))
    joined = '\n'.join(texts)
    assert '—' in joined
    assert tr('color_distribution.hue_group_chroma_none_first') in joined
    assert 'nan' not in joined.lower()
    assert 'None' not in joined


def test_other_parent_has_no_direction_or_swatch():
    """其他彩色父级不显示统一方向、范围或父级色块"""
    view = ColorDistributionDialog._hue_groups_view(
        _hue_groups([_group(area=60.0)], other=_other(area=40.0)))
    other = _blocks(view, 'other')[0]
    assert other['badge'] == ''
    assert other['hue'] is None
    assert 'rgb' not in other
    assert other['area_text'] == '40%'
    assert other['note'] == tr('color_distribution.hue_group_other_note')


def test_uncertain_item_shows_status_without_swatch():
    """不确定条目出状态词、不带代表色块；分组明细给候选集合与分歧原因"""
    group = _group(area=100.0, composition=[
        _family(60.0, 40.0, 'both'),
        _uncertain(40.0, 10.0, ['brown', 'red', 'purple'],
                   ['family_competition', 'low_chroma_boundary']),
    ])
    view = ColorDistributionDialog._hue_groups_view(_hue_groups([group]))
    items = view['blocks'][0]['sections'][0]['items']
    item = items[-1]
    assert item['name'] == tr('color_distribution.color_name_uncertain')
    assert item['rgb'] is None
    assert item['badge'] == ''
    assert item['text'] == tr('color_distribution.hue_group_item_line',
                              name=item['name'], area='40%')
    assert sum(_area_of(row['text']) for row in items) == 100
    child = item['children'][0]
    assert child['rgb'] is not None
    assert child['name'] == '、'.join(
        tr(f'color_name.family_{family}')
        for family in ('brown', 'red', 'purple'))
    details = ' '.join(child['details'])
    assert tr('color_distribution.hue_group_detail_candidates') in details
    assert tr('color_distribution.hue_group_detail_uncertainty') in details
    assert tr('color_distribution.uncertain_reason_family_competition') \
        in details
    assert tr('color_distribution.uncertain_reason_low_chroma_boundary') \
        in details


def test_family_hint_and_other_preview_ignore_uncertain():
    """色系摘要与其它预览只读命名色系，不把不确定条目算作已命名色系"""
    group = _group(composition=[
        _family(98.0, 50.0, 'both'),
        _family(1.0, 6.0, 'chroma', rgb=(0, 0, 255)),
        _uncertain(1.0, 6.0),
    ])
    block = _blocks(ColorDistributionDialog._hue_groups_view(
        _hue_groups([group])), 'group')[0]
    assert block['family_hint'] == tr(
        'color_distribution.hue_group_family_hint_single',
        name=_family_label((0, 0, 255)))

    preview = ColorDistributionDialog._other_preview(
        [_family(1.0, 1.0, None, rgb=(0, 0, 255)), _uncertain(1.0)])
    assert preview == tr('color_distribution.hue_group_other_preview_single',
                         name=_family_label((0, 0, 255)), count=1)


# ==================== 摘要与详情分工 ====================

def test_group_row_keeps_range_and_coverage_in_details_only():
    """行只显示标题与面积；集中范围与完整多段范围只在详情"""
    coverage = [_range(350.0, 15.0, wraps=True), _range(100.0, 120.0)]
    group = _group(area=100.0, coverage=coverage,
                   concentrated=_range(355.0, 10.0, wraps=True))
    view = ColorDistributionDialog._hue_groups_view(_hue_groups([group]))
    block = _blocks(view, 'group')[0]
    assert block['area_text'] == '100%'
    assert '350°' not in block['title'] and '350°' not in block['area_text']
    full_range = ColorDistributionDialog._ranges_text(coverage)
    assert any(full_range in line for line in block['details'])
    assert any('355°~10°' in line for line in block['details'])


def test_block_details_cover_retention_chroma_and_method():
    """群详情含面积、完整覆盖、集中范围、彩度、保留依据与口径"""
    view = ColorDistributionDialog._hue_groups_view(
        _hue_groups([_group(area=100.0, chroma=12.5, reason='both')]))
    details = ' '.join(_blocks(view, 'group')[0]['details'])
    for key in ('hue_group_detail_area', 'hue_group_detail_coverage',
                'hue_group_detail_concentrated', 'hue_group_detail_chroma',
                'hue_group_detail_retention', 'hue_group_detail_method'):
        assert tr(f'color_distribution.{key}') in details
    assert tr('color_distribution.hue_group_retention_both') in details
    assert '12.5%' in details


def test_detail_area_keeps_one_decimal():
    """详情面积保留一位小数，摘要仍为同层整数"""
    group = _group(area=42.42, composition=[
        _family(42.42), _family(57.58, rgb=(0, 0, 255))])
    view = ColorDistributionDialog._hue_groups_view(_hue_groups([group]))
    block = _blocks(view, 'group')[0]
    assert block['area_text'] == '100%'
    group_details = ' '.join(block['details'])
    assert tr('color_distribution.hue_group_detail_area') in group_details
    assert '42.4%' in group_details
    item_details = ' '.join(block['sections'][0]['items'][0]['details'])
    assert '42.4%' in item_details


def test_group_and_other_details_include_naming_notes():
    """群详情说明主方向与灰名口径，其他彩色详情不含父群主方向说明"""
    view = ColorDistributionDialog._hue_groups_view(
        _hue_groups([_group(area=60.0)], other=_other(area=40.0)))
    group_details = ' '.join(_blocks(view, 'group')[0]['details'])
    other_details = ' '.join(_blocks(view, 'other')[0]['details'])
    assert tr('color_distribution.hue_group_detail_naming_note') \
        in group_details
    assert tr('color_distribution.hue_group_other_detail_naming_note') \
        in other_details
    assert tr('color_distribution.hue_group_detail_naming_note') \
        not in other_details


def test_unretained_families_expand_to_nested_categories():
    """其他可展开未保留色系，色系再展开四字段类别，面积一位小数"""
    first = _family(0.6, 2.0, None, rgb=(0, 0, 255), details=[
        _category(0.4, 1.0, None, rgb=(0, 0, 255)),
        _category(0.2, 1.0, None, rgb=(0, 60, 200)),
    ])
    second = _family(0.4, 1.0, None, rgb=(0, 200, 0))
    other_item = _other_item(1.0, 3.0, [first, second])
    group = _group(area=100.0,
                   composition=[_family(99.0), other_item])
    view = ColorDistributionDialog._hue_groups_view(_hue_groups([group]))
    merged_row = view['blocks'][0]['sections'][0]['items'][-1]
    assert merged_row['text'].startswith(
        tr('color_distribution.hue_group_composition_other'))
    assert len(merged_row['children']) == 2
    family_row = merged_row['children'][0]
    assert family_row['text'].endswith('0.6%')
    assert family_row['rgb'] is not None
    assert family_row['badge'] == ''
    assert len(family_row['children']) == 2
    category_row = family_row['children'][0]
    assert category_row['text'].endswith('0.4%')
    assert category_row['children'] == []


def test_estimate_and_gray_name_notes_are_visible():
    """区域摘要带估算标记与口径说明，构成标题解释模型灰名与统计分类的区别"""
    view = ColorDistributionDialog._hue_groups_view(
        _hue_groups([_group(area=100.0)]))
    header = view['header']
    assert header['estimate_tag'] == tr(
        'color_distribution.hue_group_estimate_tag')
    assert header['estimate_note'] == tr(
        'color_distribution.hue_group_estimate_note')
    section = view['blocks'][0]['sections'][0]
    assert section['title'] == tr(
        'color_distribution.hue_group_composition_title')
    assert section['note'] == tr(
        'color_distribution.hue_group_composition_note')
    assert '灰' in section['note']


def _other_families(families: list[dict]) -> dict:
    return _other_item(sum(item['area_pct'] for item in families),
                       sum((item['chroma_pct'] or 0.0) for item in families),
                       families)


def _family_label(rgb: tuple[int, int, int]) -> str:
    family_id = classify_color_name(rgb)['family_id']
    return tr(f'color_name.family_{family_id}')


def test_other_item_names_follow_parent_context():
    """其他条目名称按父块上下文：群内、顶层其他彩色、近中性各不相同"""
    merged = [_family(0.5, 2.0, None, rgb=(0, 0, 255))]
    group = _group(area=100.0, composition=[
        _family(99.5), _other_families(merged)])
    group_item = ColorDistributionDialog._hue_groups_view(
        _hue_groups([group]))['blocks'][0]['sections'][0]['items'][-1]
    assert group_item['name'] == tr(
        'color_distribution.hue_group_composition_other')

    other = _other(composition=[_family(99.5), _other_families(merged)])
    other_item = ColorDistributionDialog._hue_groups_view(
        _hue_groups([], other=other))['blocks'][0]['sections'][0]['items'][-1]
    assert other_item['name'] == tr(
        'color_distribution.hue_group_other_composition_remaining')

    neutral = _neutral(composition=[
        _neutral_category(2, 90.0, 20.0),
        _other_item(10.0, None, [_neutral_category(0, 10.0, None)])])
    neutral_item = ColorDistributionDialog._hue_groups_view(
        _hue_groups([], neutral=neutral))['blocks'][0]['sections'][0]['items'][-1]
    assert neutral_item['name'] == tr(
        'color_distribution.hue_group_neutral_composition_remaining')


def test_other_preview_single_and_pair_templates():
    """其他预览：单个色系用单模板；两个色系标出最大面积与次项最高 chroma"""
    single = [_family(2.0, 5.0, None, rgb=(0, 0, 255))]
    group = _group(composition=[_family(98.0), _other_families(single)])
    preview = ColorDistributionDialog._hue_groups_view(
        _hue_groups([group]))['blocks'][0]['sections'][0]['items'][-1]['preview']
    assert preview == tr(
        'color_distribution.hue_group_other_preview_single',
        name=_family_label((0, 0, 255)), count=1)

    first = _family(6.0, 2.0, None, rgb=(200, 30, 30))
    second = _family(3.0, 8.0, None, rgb=(0, 0, 255))
    group = _group(composition=[
        _family(91.0), _other_families([first, second])])
    preview = ColorDistributionDialog._hue_groups_view(
        _hue_groups([group]))['blocks'][0]['sections'][0]['items'][-1]['preview']
    assert preview == tr(
        'color_distribution.hue_group_other_preview_pair',
        first_name=_family_label((200, 30, 30)),
        second_name=_family_label((0, 0, 255)), count=2)


def test_other_preview_second_item_uses_area_then_rgb_ties():
    """次项并列 chroma 时按面积取大者，再按代表 RGB 稳定决胜"""
    first = _family(7.0, 2.0, None, rgb=(200, 30, 30))
    smaller = _family(1.0, 8.0, None, rgb=(0, 0, 255))
    larger = _family(2.0, 8.0, None, rgb=(0, 200, 0))
    group = _group(composition=[
        _family(90.0), _other_families([first, smaller, larger])])
    preview = ColorDistributionDialog._hue_groups_view(
        _hue_groups([group]))['blocks'][0]['sections'][0]['items'][-1]['preview']
    expected = tr(
        'color_distribution.hue_group_other_preview_pair',
        first_name=_family_label((200, 30, 30)),
        second_name=_family_label((0, 200, 0)), count=3)
    assert preview == expected

    green = _family(2.0, 8.0, None, rgb=(0, 200, 0))
    blue = _family(2.0, 8.0, None, rgb=(0, 0, 255))
    group = _group(composition=[
        _family(89.0), _other_families([first, green, blue])])
    preview = ColorDistributionDialog._hue_groups_view(
        _hue_groups([group]))['blocks'][0]['sections'][0]['items'][-1]['preview']
    assert preview == tr(
        'color_distribution.hue_group_other_preview_pair',
        first_name=_family_label((200, 30, 30)),
        second_name=_family_label((0, 0, 255)), count=3)


def test_other_preview_without_chroma_shows_single_template():
    """全部 chroma 为 None 时只显示首个色系与总数"""
    families = [_family(2.0, None, None, rgb=(0, 0, 255)),
                _family(1.0, None, None, rgb=(0, 200, 0))]
    group = _group(composition=[_family(97.0), _other_families(families)])
    preview = ColorDistributionDialog._hue_groups_view(
        _hue_groups([group]))['blocks'][0]['sections'][0]['items'][-1]['preview']
    assert preview == tr(
        'color_distribution.hue_group_other_preview_single',
        name=_family_label((0, 0, 255)), count=2)


def test_neutral_other_has_no_preview():
    """近中性其他不设置色系预览"""
    neutral = _neutral(composition=[
        _neutral_category(2, 90.0, 20.0),
        _other_item(10.0, None, [_neutral_category(0, 10.0, None)])])
    item = ColorDistributionDialog._hue_groups_view(
        _hue_groups([], neutral=neutral))['blocks'][0]['sections'][0]['items'][-1]
    assert item['preview'] == ''


def test_family_hint_single_and_multiple():
    """群行提示只描述仅凭 chroma 保留的色系，给出最高者与总数"""
    single = _group(composition=[
        _family(99.0, 50.0, 'both'),
        _family(1.0, 6.0, 'chroma', rgb=(0, 0, 255))])
    hint = ColorDistributionDialog._hue_groups_view(
        _hue_groups([single]))['blocks'][0]
    assert hint['family_hint'] == tr(
        'color_distribution.hue_group_family_hint_single',
        name=_family_label((0, 0, 255)))
    assert hint['family_hint_name'] == _family_label((0, 0, 255))

    multiple = _group(composition=[
        _family(98.0, 50.0, 'both'),
        _family(1.0, 6.0, 'chroma', rgb=(0, 0, 255)),
        _family(1.0, 9.0, 'chroma', rgb=(0, 200, 0))])
    hint = ColorDistributionDialog._hue_groups_view(
        _hue_groups([multiple]))['blocks'][0]['family_hint']
    assert hint == tr('color_distribution.hue_group_family_hint_multiple',
                      name=_family_label((0, 200, 0)), count=2)


def test_family_hint_uses_average_chroma_then_area_and_rgb():
    """相对彩度提示先按平均彩度取最高，再按面积、代表 RGB 稳定决胜"""
    lower_share = _group(composition=[
        _family(98.0, 50.0, 'both'),
        _family(1.5, 6.0, 'chroma', rgb=(0, 200, 0)),
        _family(0.5, 6.0, 'chroma', rgb=(0, 0, 255)),
    ])
    hint = ColorDistributionDialog._hue_groups_view(
        _hue_groups([lower_share]))['blocks'][0]['family_hint']
    assert hint == tr('color_distribution.hue_group_family_hint_multiple',
                      name=_family_label((0, 0, 255)), count=2)

    area_tie = _group(composition=[
        _family(98.5, 50.0, 'both'),
        _family(1.0, 6.0, 'chroma', rgb=(0, 200, 0)),
        _family(0.5, 3.0, 'chroma', rgb=(0, 0, 255)),
    ])
    hint = ColorDistributionDialog._hue_groups_view(
        _hue_groups([area_tie]))['blocks'][0]['family_hint']
    assert hint == tr('color_distribution.hue_group_family_hint_multiple',
                      name=_family_label((0, 200, 0)), count=2)

    tie = _group(composition=[
        _family(98.0, 50.0, 'both'),
        _family(1.0, 6.0, 'chroma', rgb=(200, 30, 30)),
        _family(1.0, 6.0, 'chroma', rgb=(0, 0, 255)),
    ])
    hint = ColorDistributionDialog._hue_groups_view(
        _hue_groups([tie]))['blocks'][0]['family_hint']
    assert hint == tr('color_distribution.hue_group_family_hint_multiple',
                      name=_family_label((0, 0, 255)), count=2)


def test_family_hint_absent_for_other_neutral_and_non_chroma_groups():
    """没有高彩色系、其他彩色行与近中性行都不生成提示"""
    no_chroma = _group(composition=[_family(100.0, 50.0, 'both')])
    view = ColorDistributionDialog._hue_groups_view(
        _hue_groups([no_chroma], other=_other(),
                    neutral=_neutral()))
    assert view['blocks'][0]['family_hint'] == ''
    assert _blocks(view, 'other')[0]['family_hint'] == ''
    assert _blocks(view, 'neutral')[0]['family_hint'] == ''


# ==================== 六语言 ====================

def _full_view() -> dict:
    """涵盖色系提示、其他预览、方向段、不确定分组与近中性零分母的完整视图"""
    outside = _range(200.0, 210.0)
    segments = [{'direction_hue': None, 'direction_name': None,
                 'area_pct': 30.0, 'chroma_pct': None,
                 'coverage_ranges': [outside]}]
    group_composition = [
        _family(79.0, 50.0, 'both'),
        _family(11.0, 60.0, 'chroma', rgb=(0, 0, 255)),
        _uncertain(10.0, 5.0, ['brown', 'red', 'purple'],
                   ['family_competition', 'low_chroma_boundary']),
    ]
    other_composition = [
        _family(70.0, 10.0, 'area', rgb=(0, 0, 255)),
        _other_families([
            _family(20.0, 5.0, None, rgb=(0, 200, 0)),
            _family(10.0, 8.0, None, rgb=(0, 60, 200)),
        ]),
    ]
    neutral_composition = [
        _neutral_category(2, 90.0, 20.0),
        _other_item(10.0, None, [_neutral_category(0, 10.0, None)]),
    ]
    return _hue_groups(
        [_group(area=50.0, reason='both',
                composition=group_composition)],
        other=_other(area=20.0, chroma=None,
                     composition=other_composition, segments=segments),
        neutral=_neutral(area=30.0, chroma=None,
                         composition=neutral_composition))


def test_share_bar_covers_top_level_areas_with_direction_hue():
    """占比条按顶层面积给段：群带主方向色相，其他与灰暗不带方向"""
    view = ColorDistributionDialog._hue_groups_view(_full_view())
    segments = view['share_bar']
    assert [seg['kind'] for seg in segments] == ['group', 'other', 'neutral']
    assert abs(sum(seg['area_pct'] for seg in segments) - 100.0) < 1e-9
    assert segments[0]['hue'] == 10.0
    assert segments[1]['hue'] is None
    assert segments[2]['hue'] is None


@pytest.mark.parametrize('lang', LOCALES)
def test_view_renders_in_all_locales(lang):
    """六语言离屏（无对话框）渲染：无裸 key、无未替换占位符、无 NaN"""
    manager = get_locale_manager()
    previous = manager.get_current_language()
    manager.load_language(lang)
    try:
        view = ColorDistributionDialog._hue_groups_view(_full_view())
        joined = '\n'.join(_strings({'header': view['header'],
                                     'blocks': view['blocks']}))
        assert 'color_distribution.' not in joined
        assert 'color_wheel.' not in joined
        assert '{' not in joined
        assert 'nan' not in joined.lower()
        assert view['header']['count_text']
        assert view['share_bar']
        bar_text = ' '.join(str(seg['area_pct']) for seg in view['share_bar'])
        assert '{' not in bar_text
    finally:
        manager.load_language(previous)


# ==================== 色名文案模板（原峰视图用例保留部分） ====================

def _color(family: str, tone: str = 'none', modifier: str | None = None,
           status: str = 'named',
           candidates: dict | None = None,
           reasons: list[str] | None = None) -> dict:
    """结构化色名（schema 2，只给视图实际读取的字段）"""
    uncertain = status == 'uncertain'
    return {
        'schema_version': 2,
        'status': status,
        'family_id': None if uncertain else family,
        'tone_id': tone if status == 'named' else None,
        'hue_modifier_id': modifier if status == 'named' else None,
        'candidate_family_weights': (candidates
                                     if candidates is not None
                                     else {family: 1.0}),
        'uncertainty_reasons': (reasons
                                if reasons is not None else []),
        'evidence': {},
        'technical_hue_id': None,
    }


def _name(family: str, tone: str = 'none', modifier: str | None = None,
          **kwargs) -> str:
    """视图层期望的色名文案（与对话框同模板，但参数字面量独立给出）"""
    return ColorDistributionDialog._color_name_text(
        _color(family, tone, modifier, **kwargs))


def test_gray_tone_name_from_model_keeps_lightness():
    """真实模型锚点：暗蓝灰/浅蓝灰保留明暗修饰，不退化为单一“冷灰”"""
    dark = classify_color_name((31, 59, 77))
    light = classify_color_name((183, 201, 226))
    assert dark['family_id'] == 'gray' and dark['tone_id'] == 'dark'
    assert light['family_id'] == 'gray' and light['tone_id'] == 'light'
    assert ColorDistributionDialog._color_name_text(dark) == '暗冷灰'
    assert ColorDistributionDialog._color_name_text(light) == '浅冷灰'


def test_color_name_text_covers_tone_modifier_and_gray():
    """单名称模板：明暗/细色相修饰与灰族冷暖路径均按词条拼装"""
    assert _name('red', 'deep', 'orange') == '深橙红'
    assert _name('blue', 'vivid') == '鲜蓝'
    assert _name('green', 'muted') == '浊绿'
    assert _name('gray', modifier='blue') == '冷灰'
    assert _name('gray', 'dark', 'blue') == '暗冷灰'
    assert _name('gray', 'light', 'blue') == '浅冷灰'
    assert _name('gray', modifier='red') == '暖灰'
    assert _name('gray', 'dark', 'red') == '暗暖灰'
    assert _name('gray', 'light', 'red') == '浅暖灰'
    assert _name('gray', modifier='green') == '绿灰'
    assert _name('gray', 'dark', 'green') == '暗绿灰'


def test_color_name_text_covers_broad_and_uncertain():
    """宽泛只出基本色系（丢弃修饰字段）；不确定只出状态词，不拼候选"""
    assert _name('blue', 'deep', 'cyan', status='broad') == '蓝'
    assert _name('red', status='broad') == '红'
    assert ColorDistributionDialog._color_name_text(
        _color('red', status='uncertain',
               candidates={'brown': 0.5, 'red': 0.3},
               reasons=['family_competition'])) \
        == tr('color_distribution.color_name_uncertain')
    assert 'brown' not in ColorDistributionDialog._color_name_text(
        _color('red', status='uncertain', reasons=['family_competition']))


def test_uncertain_hint_lists_candidates_and_reasons():
    """不确定条目的悬停说明给候选色系与已翻译分歧原因；确定名称无说明"""
    hint = ColorDistributionDialog._uncertain_hint(
        _color('red', status='uncertain',
               candidates={'brown': 0.5, 'red': 0.3, 'purple': 0.2},
               reasons=['family_competition', 'low_chroma_boundary']))
    assert hint == tr('color_distribution.dominant_uncertain_hint',
                      families='、'.join(
                          tr(f'color_name.family_{family}')
                          for family in ('brown', 'red', 'purple')),
                      reasons='、'.join(
                          tr(f'color_distribution.uncertain_reason_{reason}')
                          for reason in ('family_competition',
                                         'low_chroma_boundary')))
    assert '{' not in hint
    assert ColorDistributionDialog._uncertain_hint(_color('red')) == ''


def test_uncertain_hint_truncates_candidates_and_reports_total():
    """候选超过三个：只列前三位并附加候选总数，原候选表不改写"""
    color_name = _color('red', status='uncertain',
                        candidates={'brown': 0.30, 'red': 0.25, 'purple': 0.20,
                                    'blue': 0.15, 'gray': 0.10},
                        reasons=['family_competition'])
    expected_families = (
        '、'.join(tr(f'color_name.family_{family}')
                  for family in ('brown', 'red', 'purple'))
        + tr('color_distribution.dominant_uncertain_more', count=5))
    assert ColorDistributionDialog._uncertain_hint(color_name) == \
        tr('color_distribution.dominant_uncertain_hint',
           families=expected_families,
           reasons=tr(
               'color_distribution.uncertain_reason_family_competition'))
    hint = ColorDistributionDialog._uncertain_hint(color_name)
    assert tr('color_name.family_blue') not in hint
    assert tr('color_name.family_gray') not in hint
    assert list(color_name['candidate_family_weights']) == [
        'brown', 'red', 'purple', 'blue', 'gray']


@pytest.mark.parametrize('lang', LOCALES)
def test_color_name_templates_render_in_all_locales(lang):
    """六语言离屏渲染：三态色名与灰族模板均无裸 key、无未替换占位符"""
    manager = get_locale_manager()
    previous = manager.get_current_language()
    manager.load_language(lang)
    try:
        names = [_color('red', 'deep', 'orange'), _color('gray', modifier='blue'),
                 _color('gray', 'dark', 'blue'), _color('gray', 'light', 'red'),
                 _color('blue', status='broad'), _color('white'),
                 _color('red', status='uncertain',
                        candidates={'brown': 0.6, 'red': 0.4},
                        reasons=['family_competition'])]
        for color_name in names:
            text = ColorDistributionDialog._color_name_text(color_name)
            assert text and '{' not in text and 'color_name.' not in text
            hint = ColorDistributionDialog._uncertain_hint(color_name)
            assert '{' not in hint and 'color_distribution.' not in hint
    finally:
        manager.load_language(previous)


@pytest.mark.parametrize('lang', LOCALES)
def test_uncertain_hint_truncation_renders_in_all_locales(lang):
    """六语言截断渲染：无裸 key、无未替换占位符，且说明里带候选总数"""
    manager = get_locale_manager()
    previous = manager.get_current_language()
    manager.load_language(lang)
    try:
        color_name = _color('red', status='uncertain',
                            candidates={'brown': 0.30, 'red': 0.25,
                                        'purple': 0.20, 'blue': 0.15,
                                        'gray': 0.10},
                            reasons=['family_competition'])
        hint = ColorDistributionDialog._uncertain_hint(color_name)
        assert hint and '{' not in hint and 'color_distribution.' not in hint
        assert tr('color_distribution.dominant_uncertain_more',
                  count=5) in hint
    finally:
        manager.load_language(previous)
