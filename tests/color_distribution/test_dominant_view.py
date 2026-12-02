"""主色条视图模型测试：色相角三档、环形跨度、门禁边界与悬停说明注入

不构造完整对话框：_palette_view / _hue_display 是静态方法，只依赖主色数据与已翻译文案。
色相角期望值由色块 RGB 独立复算得出（HSB 轴），不从代码内部反推。
"""

import pytest

import ui.color_distribution_charts  # noqa: F401  先加载 ui 子模块，绕开 ui/dialogs 包初始化互引
from core.color_space import hsb_hue_span
from dialogs.color_distribution_dialog import ColorDistributionDialog
from utils import get_locale_manager, tr


@pytest.fixture(autouse=True)
def _load_locale():
    """加载简体中文词条，测试结束后恢复原语言，避免污染其他测试"""
    manager = get_locale_manager()
    previous = manager.get_current_language()
    manager.load_language('HY_JT')
    yield
    manager.load_language(previous)


def _color() -> dict:
    """主色条目用的结构化色名（只给色名模板实际读取的四个字段）"""
    return {
        'family_id': 'gray', 'secondary_family_id': None, 'tone_id': 'none',
        'hue_modifier_id': None,
    }


def _palette(rgb: tuple[int, int, int]) -> list[dict]:
    """单条主色卡数据（占比 100%，本用例只关心色块与色相角）"""
    return [{'rgb': rgb, 'weight_pct': 100.0, 'color_name': _color()}]


def _view(rgb: tuple[int, int, int]) -> dict:
    return ColorDistributionDialog._palette_view(_palette(rgb))[0]


def _hue_text(rgb: tuple[int, int, int]) -> str:
    return _view(rgb)['hue_text']


@pytest.mark.parametrize('rgb, expected_text', [
    ((133, 180, 197), '196°'),
    ((80, 146, 175), '198°'),
    ((225, 231, 233), '≈195°'),
])
def test_hue_display_reads_swatch_rgb(rgb, expected_text):
    """色相角取该条色块自身的 RGB，邻域跨度小则精确、稍大加 ≈ 前缀并说明"""
    text, hint = ColorDistributionDialog._hue_display(rgb)
    assert text == expected_text
    assert _hue_text(rgb) == expected_text
    if expected_text.startswith('≈'):
        assert hint == tr('color_distribution.hue_approx_hint')
    else:
        assert hint == ''


@pytest.mark.parametrize('rgb', [(0, 0, 0), (128, 128, 128), (255, 255, 255)])
def test_neutral_swatch_has_no_hue(rgb):
    """三通道相等的中性色没有色相，显示占位符并说明原因"""
    text, hint = ColorDistributionDialog._hue_display(rgb)
    assert text == tr('color_distribution.hue_none')
    assert text != '0°'
    assert hint == tr('color_distribution.hue_neutral_hint')
    assert hint != tr('color_distribution.hue_unstable_hint')


def test_unstable_swatch_shows_placeholder_with_unstable_hint():
    """非中性但邻域跨度 >30° 也显示占位符，说明是色相不稳定而非纯中性"""
    text, hint = ColorDistributionDialog._hue_display((200, 203, 205))
    assert text == tr('color_distribution.hue_none')
    assert hint == tr('color_distribution.hue_unstable_hint')
    assert hint != tr('color_distribution.hue_neutral_hint')


def test_hue_display_wraps_360_to_0():
    """色相 359.8° 取整到 360° 时回绕显示 0°，不出现 360°"""
    assert _hue_text((255, 0, 1)) == '0°'


def test_circular_span_does_not_cross_whole_circle():
    """邻域色相分列 0° 两侧时，跨度取环形覆盖弧长而不是极差"""
    assert hsb_hue_span((255, 1, 2)) < 5.0
    text, hint = ColorDistributionDialog._hue_display((255, 1, 2))
    assert not text.startswith('≈')
    assert hint == ''


def test_span_thresholds_include_boundary(monkeypatch):
    """5°/30° 门槛含等号：等于阈值仍留在上一档，超过才降档"""
    cases = [
        (5.0, '210°', ''),
        (5.01, '≈210°', 'color_distribution.hue_approx_hint'),
        (30.0, '≈210°', 'color_distribution.hue_approx_hint'),
        (30.01, '—', 'color_distribution.hue_unstable_hint'),
    ]
    for span, expected_text, hint_key in cases:
        monkeypatch.setattr('dialogs.color_distribution_dialog.hsb_hue_span', lambda rgb, s=span: s)
        text, hint = ColorDistributionDialog._hue_display((10, 20, 30))
        assert (text, hint) == (expected_text, tr(hint_key) if hint_key else ''), span


def test_palette_view_carries_hue_hints():
    """视图注入色相角与两条悬停说明，不再带行号标签与可信度状态"""
    approx = _view((225, 231, 233))
    assert set(approx) == {'rgb', 'pct', 'display_name', 'hue_text',
                           'hue_hint', 'full_name_hint'}
    assert approx['hue_hint'] == tr('color_distribution.hue_approx_hint')
    assert approx['full_name_hint'] == tr('color_distribution.full_name_hint',
                                          name=approx['display_name'])

    exact = _view((133, 180, 197))
    assert exact['hue_hint'] == ''