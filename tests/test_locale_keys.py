"""语言包 key 齐全性测试：6 个 TOML 的嵌套 key 路径与占位符必须完全一致

背景：历史上词条键名不一致曾导致 UI 显示裸键名，此前无任何校验、靠目检才
发现。本测试对全部表做嵌套 key 路径集合比对，并校验带参词条的 {占位符}
（如 area = "面积 {pct}%"）；value 文案不校验，只校验 key 与占位符。

与 tests/test_locale.py 的分工：后者校验翻译运行时行为（tr 调用链），
本文件只做语言包静态一致性校验，不导入 PySide6。
"""

import re
import tomllib
from pathlib import Path

LOCALES = ('EN_US', 'FR_FR', 'HY_FT', 'HY_JT', 'JA_JP', 'RU_RU')
ROOT = Path(__file__).resolve().parents[1]
_PLACEHOLDER = re.compile(r'\{(\w+)\}')


def _flat(data: dict, prefix: str = '') -> dict[str, object]:
    """展平嵌套 dict 为 {'表名.key': 叶子值}"""
    flat: dict[str, object] = {}
    for key, value in data.items():
        path = f'{prefix}.{key}' if prefix else key
        if isinstance(value, dict):
            flat |= _flat(value, path)
        else:
            flat[path] = value
    return flat


def _load(lang: str) -> dict[str, object]:
    with open(ROOT / 'locales' / f'{lang}.toml', 'rb') as f:
        return _flat(tomllib.load(f))


def test_locale_files_share_same_keys():
    base = _load(LOCALES[0])
    for lang in LOCALES[1:]:
        other = _load(lang)
        missing = base.keys() - other.keys()
        extra = other.keys() - base.keys()
        assert not missing, f'{lang} 缺失词条: {sorted(missing)}'
        assert not extra, f'{lang} 多余词条: {sorted(extra)}'


def test_locale_files_share_same_placeholders():
    """同名词条的 {占位符} 必须一致（缺失会显示裸 {pct}）"""
    base = _load(LOCALES[0])
    for lang in LOCALES[1:]:
        other = _load(lang)
        for key, value in base.items():
            if not isinstance(value, str):
                continue
            expected = set(_PLACEHOLDER.findall(value))
            got = set(_PLACEHOLDER.findall(str(other.get(key, ''))))
            assert expected == got, (
                f'{lang} 词条 {key} 占位符 {sorted(got)} != {sorted(expected)}')


# 与 core/color_naming._HUE_NAMES 同步；本文件不 import core，避免拉起 PySide6
_HUE_LONG_IDS = ('red', 'orange_red', 'yellow', 'yellow_green', 'green', 'cyan_green',
                 'cyan', 'cyan_blue', 'blue', 'purple', 'magenta', 'purple_red')


def test_color_wheel_has_long_hue_names():
    """12 个色名 id 在每份语言里都有全称条目（分离色调卡值行使用）"""
    for lang in LOCALES:
        flat = _load(lang)
        missing = [hue_id for hue_id in _HUE_LONG_IDS
                   if f'color_wheel.hue_long_{hue_id}' not in flat]
        assert not missing, f'{lang} 缺失全称色名词条: {missing}'


_HUE_GROUP_SUMMARY_KEYS = {
    'color_distribution.hue_group_family_hint_single': {'name'},
    'color_distribution.hue_group_family_hint_multiple': {'name', 'count'},
    'color_distribution.hue_group_other_composition_remaining': set(),
    'color_distribution.hue_group_neutral_composition_remaining': set(),
    'color_distribution.hue_group_other_preview_single': {'name', 'count'},
    'color_distribution.hue_group_other_preview_pair': {
        'first_name', 'second_name', 'count'},
    'color_distribution.hue_group_detail_naming_note': set(),
    'color_distribution.hue_group_other_detail_naming_note': set(),
    'color_distribution.hue_group_row_expand_accessible': {'name'},
    'color_distribution.hue_group_row_collapse_accessible': {'name'},
}


def test_hue_group_summary_keys_and_placeholders():
    """新增色系摘要词条的 key 与占位符在六份语言包中逐一存在"""
    for lang in LOCALES:
        flat = _load(lang)
        for key, expected in _HUE_GROUP_SUMMARY_KEYS.items():
            assert key in flat, f'{lang} 缺失词条: {key}'
            got = set(_PLACEHOLDER.findall(flat[key]))
            assert got == expected, f'{lang} 词条 {key} 占位符 {sorted(got)}'


_HUE_DISPLAY_KEYS = {
    'color_distribution.hue_approx_hint': set(),
    'color_distribution.hue_neutral_hint': set(),
    'color_distribution.hue_unstable_hint': set(),
    'color_distribution.full_name_hint': {'name'},
}


def test_hue_display_keys_and_placeholders():
    """色相角三档说明与完整色名提示的 key 与占位符在六份语言包中逐一存在"""
    for lang in LOCALES:
        flat = _load(lang)
        for key, expected in _HUE_DISPLAY_KEYS.items():
            assert key in flat, f'{lang} 缺失词条: {key}'
            got = set(_PLACEHOLDER.findall(flat[key]))
            assert got == expected, f'{lang} 词条 {key} 占位符 {sorted(got)}'


# 与 color_data/naming/color_name_model.json 的 families／allowed_tones 键同源；本文件不 import core
_COLOR_NAME_FAMILIES = (
    'black', 'white', 'gray', 'red', 'orange', 'yellow', 'green', 'cyan',
    'blue', 'purple', 'magenta', 'pink', 'brown',
)
_COLOR_NAME_TONES = ('vivid', 'deep', 'light', 'dark', 'pale', 'muted')
_COLOR_NAME_MODIFIERS = ('red', 'orange', 'yellow', 'green', 'cyan', 'blue',
                         'purple')
_COLOR_NAME_TEMPLATES = ('plain', 'tone', 'modifier', 'tone_modifier')
_GRAY_NAME_KEYS = ('gray_warm', 'gray_warm_light', 'gray_warm_dark',
                   'gray_cool', 'gray_cool_light', 'gray_cool_dark')


def test_color_name_section_is_closed_vocabulary():
    """`[color_name]` 只由 13 色系×6 明暗×7 修饰×4 模板＋6 暖冷灰构成

    名称只能在模板里由上述 ID 组合出来：出现第四类名称即失败，旧过渡模板
    也在禁止之列（三态改造后由「名称不确定」取代，不设替代品）。
    """
    expected = ({f'family_{name}' for name in _COLOR_NAME_FAMILIES}
                | {f'tone_{name}' for name in _COLOR_NAME_TONES}
                | {f'modifier_{name}' for name in _COLOR_NAME_MODIFIERS}
                | {f'template_{name}' for name in _COLOR_NAME_TEMPLATES}
                | set(_GRAY_NAME_KEYS))
    for lang in LOCALES:
        flat = _load(lang)
        keys = {key.split('.', 1)[1] for key in flat
                if key.startswith('color_name.')}
        assert keys == expected, f'{lang} 多出或缺少: {sorted(keys ^ expected)}'
        assert 'color_name.template_transition' not in flat


def test_single_char_family_names_do_not_cross_families():
    """汉语基本色系词互斥：不得出现跨两个色系的单字（「青」= 青草与青天）

    日语用「青」指蓝是本语言习惯，与汉语的歧义不是同一问题，只在汉语两份
    语言包里检查。
    """
    ambiguous = {'青'}
    for lang in ('HY_JT', 'HY_FT'):
        flat = _load(lang)
        hits = sorted(key for key, value in flat.items()
                      if key.startswith('color_name.family_')
                      and value in ambiguous)
        assert not hits, f'{lang} 单字色名跨色系: {hits}'
        assert flat['color_name.family_cyan'] == '青色'


def test_legacy_transition_template_has_no_consumer():
    """旧过渡模板已删除：语言包与运行时代码都不再出现该词条"""
    for lang in LOCALES:
        assert 'color_name.template_transition' not in _load(lang)
    for folder in ('core', 'dialogs', 'ui'):
        for path in (ROOT / folder).rglob('*.py'):
            assert 'template_transition' not in path.read_text(encoding='utf-8'), \
                path


_UNCERTAIN_KEYS = {
    'color_distribution.color_name_uncertain': set(),
    'color_distribution.uncertain_reason_family_competition': set(),
    'color_distribution.uncertain_reason_modifier_competition': set(),
    'color_distribution.uncertain_reason_sparse_neighbors': set(),
    'color_distribution.uncertain_reason_low_chroma_boundary': set(),
    'color_distribution.hue_group_detail_candidates': set(),
    'color_distribution.hue_group_detail_uncertainty': set(),
    'color_distribution.hue_group_list_separator': set(),
    'color_distribution.dominant_uncertain_hint': {'families', 'reasons'},
}


def test_uncertain_keys_and_placeholders():
    """三态、分歧原因、候选说明与不确定聚合词条在六份语言包中逐一存在"""
    for lang in LOCALES:
        flat = _load(lang)
        for key, expected in _UNCERTAIN_KEYS.items():
            assert key in flat, f'{lang} 缺失词条: {key}'
            got = set(_PLACEHOLDER.findall(flat[key]))
            assert got == expected, f'{lang} 词条 {key} 占位符 {sorted(got)}'

