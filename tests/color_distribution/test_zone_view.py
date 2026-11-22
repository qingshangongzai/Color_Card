"""分区条两行标注视图模型测试：取整、空值与六语言字段

只验证视图模型字段，不构造对话框（静态方法 + 语言包）。
"""

import pytest

import ui.color_distribution_charts  # noqa: F401  先加载 ui 子模块，绕开 ui/dialogs 包初始化互引
from dialogs.color_distribution_dialog import ColorDistributionDialog
from utils import get_locale_manager

LANGUAGES = ('HY_JT', 'HY_FT', 'EN_US', 'JA_JP', 'FR_FR', 'RU_RU')


@pytest.fixture(autouse=True)
def _load_locale():
    """加载简体中文词条，测试结束后恢复原语言，避免污染其他测试"""
    manager = get_locale_manager()
    previous = manager.get_current_language()
    manager.load_language('HY_JT')
    yield
    manager.load_language(previous)


def _zone(luminance_pct: float | None, visible_pct: float | None = None) -> dict:
    """最小分区字典（视图模型只读取规模字段、状态与构成）"""
    return {
        'hue': None, 'hue_name': None, 'R': 0.0, 'chroma': 0.05,
        'pixel_pct': 33.0, 'visible_pct': visible_pct,
        'luminance_pct': luminance_pct,
        'label_key': 'zone_scattered', 'label_args': {'zone': 'dark'},
        'mix': False, 'composition': [],
    }


def _zones(dark: float | None, mid: float | None, bright: float | None,
           visible: tuple[float | None, float | None, float | None] = (None, None, None)
           ) -> dict:
    return {
        'dark': _zone(dark, visible[0]),
        'mid': _zone(mid, visible[1]),
        'bright': _zone(bright, visible[2]),
    }


def _shares(dark: float | None, mid: float | None, bright: float | None
            ) -> dict[str, str] | None:
    return ColorDistributionDialog._rounded_zone_shares(_zones(dark, mid, bright))


def _values(shares: dict[str, str]) -> list[float]:
    return [float(value.rstrip('%')) for value in shares.values()]


# ==================== 三区合计取整 ====================

def test_zone_shares_acceptance_vectors():
    """两张实证图的原始占比取整结果，取整后合计 100.0"""
    first = _shares(0.0932, 0.796, 99.111)
    assert first == {'dark': '0.1%', 'mid': '0.8%', 'bright': '99.1%'}
    assert sum(_values(first)) == pytest.approx(100.0, abs=1e-9)
    second = _shares(0.1758, 1.0299, 98.794)
    assert second == {'dark': '0.2%', 'mid': '1.0%', 'bright': '98.8%'}
    assert sum(_values(second)) == pytest.approx(100.0, abs=1e-9)


def test_zone_shares_tie_prefers_dark_then_mid():
    """小数部分相同：缺额按暗→中→亮分配"""
    shares = _shares(33.35, 33.35, 33.3)
    assert shares == {'dark': '33.4%', 'mid': '33.3%', 'bright': '33.3%'}
    assert sum(_values(shares)) == pytest.approx(100.0, abs=1e-9)


def test_zone_shares_all_zero_stays_zero():
    """全零输入不分配余数，否则会被补成三个 0.1%"""
    assert _shares(0.0, 0.0, 0.0) == {
        'dark': '0.0%', 'mid': '0.0%', 'bright': '0.0%'}


def test_zone_shares_none_when_any_value_missing():
    """任一项为 None 或键缺失时返回 None，不做部分补数"""
    assert _shares(None, 42.5, 57.5) is None

    zones = _zones(0.0, 42.5, 57.5)
    del zones['bright']['luminance_pct']
    assert ColorDistributionDialog._rounded_zone_shares(zones) is None


def test_zone_shares_sum_to_hundred():
    """三分量小数部分均非零时，取整后合计仍为 100.0"""
    shares = _shares(33.333, 33.333, 33.334)
    assert shares is not None
    assert sum(_values(shares)) == pytest.approx(100.0, abs=1e-9)


# ==================== 两行视图 ====================

def test_zone_view_two_lines():
    """第一行分区名+硬占比，第二行可见彩标签+可见彩面积"""
    views = ColorDistributionDialog._zones_view(
        _zones(0.0932, 0.796, 99.111, visible=(30.66, 67.93, 0.0)))

    assert [v['share_label'] for v in views] == ['暗部', '中间调', '亮部']
    assert [v['share_value'] for v in views] == ['0.1%', '0.8%', '99.1%']
    assert [v['visible_label'] for v in views] == ['可见彩', '可见彩', '可见彩']
    assert [v['visible_value'] for v in views] == ['30.7%', '67.9%', '0.0%']


def test_zone_view_empty_values():
    """原始占比为 0 显示空值词条；visible_pct 的 None 与 0.0 语义不同"""
    views = ColorDistributionDialog._zones_view(
        _zones(0.0, 42.5, 57.5, visible=(None, 0.0, 100.0)))

    assert [v['share_value'] for v in views] == ['—', '42.5%', '57.5%']
    assert [v['visible_value'] for v in views] == ['—', '0.0%', '100.0%']


def test_zone_view_tiny_nonzero_shows_zero_point_zero():
    """非零极小值取整成 0.0 时显示 0.0%，不能显示空值"""
    views = ColorDistributionDialog._zones_view(
        _zones(0.04, 42.5, 57.46, visible=(1e-4, 0.0, 0.0)))

    assert views[0]['share_value'] == '0.0%'
    assert views[0]['visible_value'] == '0.0%'
    assert sum(_values({v['key']: v['share_value'] for v in views})) == pytest.approx(
        100.0, abs=1e-9)


def test_zone_view_all_missing_luminance():
    """三项硬占比全缺时三区统一显示空值，不抛 KeyError"""
    views = ColorDistributionDialog._zones_view(_zones(None, None, None))
    assert [v['share_value'] for v in views] == ['—', '—', '—']


@pytest.mark.parametrize('language', LANGUAGES)
def test_zone_view_fields_translated(language):
    """六语言下两行标签与数值无裸 key、无未替换占位符"""
    manager = get_locale_manager()
    manager.load_language(language)

    views = ColorDistributionDialog._zones_view(
        _zones(0.1758, 1.0299, 98.794, visible=(30.66, 67.93, 0.0)))
    for view in views:
        for field in ('share_label', 'visible_label', 'share_value', 'visible_value'):
            text = view[field]
            assert not text.startswith('color_distribution.')
            assert '{' not in text
    assert views[0]['share_value'] == '0.2%'
    assert views[0]['visible_value'] == '30.7%'
