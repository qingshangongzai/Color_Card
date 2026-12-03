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


def _color(status: str = 'named', family: str = 'gray',
           candidates: dict | None = None,
           reasons: list[str] | None = None) -> dict:
    """主色条目用的结构化色名（schema 2，只给视图实际读取的字段）"""
    uncertain = status == 'uncertain'
    return {
        'schema_version': 2, 'status': status,
        'family_id': None if uncertain else family,
        'tone_id': 'none' if status == 'named' else None,
        'hue_modifier_id': None,
        'candidate_family_weights': (candidates
                                     if candidates is not None
                                     else {family: 1.0}),
        'uncertainty_reasons': (reasons if reasons is not None else []),
        'evidence': {}, 'technical_hue_id': None,
    }


def _palette(rgb: tuple[int, int, int], color: dict | None = None) -> list[dict]:
    """单条主色卡数据（占比 100%，本用例只关心色块、色相角与名称）"""
    return [{'rgb': rgb, 'weight_pct': 100.0,
             'color_name': color if color is not None else _color()}]


def _view(rgb: tuple[int, int, int], color: dict | None = None) -> dict:
    return ColorDistributionDialog._palette_view(_palette(rgb, color))[0]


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
    """视图注入色相角、两条悬停说明与空的不确定说明"""
    approx = _view((225, 231, 233))
    assert set(approx) == {'rgb', 'pct', 'display_name', 'hue_text',
                           'hue_hint', 'uncertain_hint', 'full_name_hint'}
    assert approx['hue_hint'] == tr('color_distribution.hue_approx_hint')
    assert approx['uncertain_hint'] == ''
    assert approx['full_name_hint'] == tr('color_distribution.full_name_hint',
                                          name=approx['display_name'])

    exact = _view((133, 180, 197))
    assert exact['hue_hint'] == ''


def test_palette_uncertain_row_keeps_swatch_and_explains():
    """不确定条目保留色块与占比，名称出状态词，悬停给候选与分歧原因"""
    color = _color('uncertain', candidates={'brown': 0.5, 'red': 0.3,
                                            'purple': 0.2},
                   reasons=['family_competition'])
    view = _view((141, 81, 90), color)
    assert view['rgb'] == (141, 81, 90)
    assert view['pct'] == 100.0
    assert view['display_name'] == tr('color_distribution.color_name_uncertain')
    assert view['hue_text'] == '351°'
    assert tr('color_distribution.color_name_uncertain') \
        in view['full_name_hint']
    assert tr('color_distribution.uncertain_reason_family_competition') \
        in view['uncertain_hint']
    for family in ('brown', 'red', 'purple'):
        assert tr(f'color_name.family_{family}') in view['uncertain_hint']