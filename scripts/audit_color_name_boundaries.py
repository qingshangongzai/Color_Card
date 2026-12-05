"""感知色名边界审计：分层采样、色块联系表、基线输出、回答导入与报告

离线工具，只使用标准库、NumPy 与 Pillow。按文件路径把 core/color_space.py
与 core/color_naming.py 装入合成包，不执行 core/__init__.py，避免把 PySide6
拉进审计流程。审计真源为 color_data/naming/boundary_audit.json，报告写入
color_data/naming/boundary_audit_report.json，临时素材放 output/color_name_audit/。

审计直接复用运行时命名实现，不维护预测逻辑副本；报告字段沿用既有结构，
报告字段的迁移另行处理。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import random
import sys
from collections import Counter
from datetime import datetime
from itertools import product
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
NAMING_DIR = ROOT / 'color_data' / 'naming'
AUDIT_PATH = NAMING_DIR / 'boundary_audit.json'
REPORT_PATH = NAMING_DIR / 'boundary_audit_report.json'
MODEL_PATH = NAMING_DIR / 'color_name_model.json'
XKCD_RGB_PATH = NAMING_DIR / 'xkcd_rgb.txt'
XKCD_COLOR_COUNT = 949
OUTPUT_ROOT = ROOT / 'output' / 'color_name_audit'
COLOR_SPACE_PATH = ROOT / 'core' / 'color_space.py'
COLOR_NAMING_PATH = ROOT / 'core' / 'color_naming.py'

AUDIT_VERSION = '2.0'
PROTOCOL_VERSION = '1.0'
PROMPT_VERSION = '1.0'
PROMPT_VERSION_CLOSED = '2.0'
DEFAULT_SEED = 0
ROUNDS_PER_TRACK = 3
TRACKS = ('visual', 'numeric')
SAMPLE_ID_LENGTH = 8
GAMUT_EPSILON = 1e-6
MAX_ATTEMPTS_PER_SAMPLE = 200

# 代理标注只有主色系标签；明暗与修饰本轮只做分析，不进入训练真值
CONSENSUS_STATUSES = ('high_consensus', 'disputed', 'insufficient')
SPLITS = ('train', 'dev', 'test')
SPLIT_RATIOS = {'train': 0.6, 'dev': 0.2, 'test': 0.2}
TOP_RAW_NAMES = 15

# 用于从原始自由回答提议词表的同义映射：只保留基本色系词的等价说法
BASE_SYNONYMS = {
    '黑': 'black',
    '白': 'white',
    '灰': 'gray',
    '红': 'red', '赤': 'red',
    '橙': 'orange', '橘': 'orange',
    '黄': 'yellow',
    '绿': 'green',
    '青': 'cyan',
    '蓝': 'blue',
    '紫': 'purple',
    '品红': 'magenta', '洋红': 'magenta',
    '粉': 'pink', '粉红': 'pink',
    '棕': 'brown', '褐': 'brown',
}

# 基本色名：13 个基本色系词及其等价短名；只有这些形式能提供训练标签
BASIC_COLOR_WORDS = frozenset(BASE_SYNONYMS)

# 习惯色名（非基本色名，语义虽单一但不作为训练标签）
HABITUAL_SYNONYMS = {
    '酒红': '非基本色名（酒），语义属 red 但不提供训练标签',
    '藏青': '非基本色名（藏），语义属 blue 但不提供训练标签',
    '墨绿': '非基本色名（墨），语义属 green 但不提供训练标签',
    '土黄': '非基本色名（土），语义属 yellow 但不提供训练标签',
    '米白': '非基本色名（米），语义属 white 但不提供训练标签',
    '青蓝': '非基本色名（青＋蓝复合），语义属 cyan 但不提供训练标签',
    '咖啡色': '非基本色名（物体指称），语义属 brown 但不提供训练标签',
    '咖啡': '非基本色名（物体指称），语义属 brown 但不提供训练标签',
    '卡其': '非基本色名（外来习惯名），跨 yellow／brown，不提供训练标签',
}

# 这些词本身落在两个基本色系之间，或中心语与观感相反，记 disputed
DISPUTED_SYNONYMS = {
    '玫红': 'red 与 magenta 边界', '玫瑰红': 'red 与 magenta 边界',
    '紫红': 'purple 与 magenta／red 边界',
    '蓝绿': 'cyan 与 green 边界', '青绿': 'cyan 与 green 边界',
    '黄绿': 'yellow 与 green 边界', '橄榄绿': 'yellow 与 green 边界',
    '橙红': 'orange 与 red 边界', '棕黄': 'brown 与 yellow 边界',
    '米黄': 'white 与 yellow 边界',
    '米色': 'white 与 yellow／brown 边界',
    '橄榄': 'green 与 yellow 边界',
    '粉白': 'white 与 pink 边界', '粉紫': 'pink 与 purple 边界',
    '蓝紫': 'blue 与 purple 边界',
}

EXCLUDED_SYNONYMS = {
    '彩色': '非具体色名', '不确定': '不确定表达', '无法判断': '不确定表达',
    '无色': '非具体色名', '透明': '非具体色名',
    '其他': '明确表示无法归入基本色系',
}

# 明暗或纯度修饰词：只在剥离后仍能落到基本色系时才剥离
TONE_WORDS = ('浅', '淡', '深', '暗', '亮', '明', '艳', '浓', '纯', '灰', '柔', '鲜')
MAX_TONE_STRIP_DEPTH = 2

# 词表口径：只有基本色名及其明暗组合能产出训练标签；习惯色名不是客观色名，不进词表
VOCABULARY_RULES = (
    ('词表 entries 只收基本色名：13 个基本色系词（黑、白、灰、红、橙、黄、绿、青、蓝、紫、'
     '品红、粉红、棕）及其等价短名（粉、褐、赤、橘、洋红），可带 1～2 层明暗修饰。'
     '冻结时由代码逐词校验，习惯色名无法混入。'),
    ('「灰」按纯度修饰处理而非第二个色相：灰紫归紫、灰蓝归蓝、灰棕归棕；'
     '「蓝紫」「紫红」「青绿」这类由两个色相并列构成的复合词没有中心语，记 disputed。'),
    ('习惯色名与物体指称词（卡其、玫瑰红、米白、酒红、橄榄绿、咖啡色、藏青、墨绿）不是'
     '色度学意义上的客观色名，一律不提供训练标签：语义能落到单系的记 excluded，'
     '跨系的记 disputed。'),
    ('disputed 只收词义本身跨两个基本色系、或中心语与观测色云相反的词；原始回答仍保留在'
     '标签分布里，供分歧分析。'),
    ('是否提供标签与颜色是否接近无关：excluded 与 disputed 都不因提高高共识率而放宽，'
     '也不为了凑支持数把习惯色名临时收进 entries。'),
    ('标注端闭集与词表 entries 同源：闭集提示词只用 13 个基本色名加「其他」，'
     '避免产出词表无法映射的词。'),
)

PATCH_SIZE = 128
PATCH_GAP = 32
PATCH_COLUMNS = 6
TILE_ROWS = 4
TILE_LABEL_PAD = 4
LABEL_HEIGHT = 28
SHEET_MARGIN = 32
SHEET_BACKGROUND = (128, 128, 128)
SHEET_TEXT = (32, 32, 32)
LABEL_FONT_SIZE = 20

# 五个登记边界样本；锚点编号只用于分组与报告，不代表目标名称
REGISTERED_SAMPLES = (
    ('mid_gray', (100, 100, 100)),
    ('near_black_blue', (0, 0, 1)),
    ('near_white_blue', (241, 243, 247)),
    ('muted_red_purple', (141, 81, 90)),
    ('warm_light_orange', (245, 229, 218)),
)

ANCHOR_OFFSETS = (-5, -2, -1, 0, 1, 2, 5)
ANCHOR_QUOTA = 8
NEIGHBOR_OFFSETS = (-1, 0, 1)

STRATA = (
    'five_anchor_neighborhood',
    'very_dark',
    'near_white',
    'low_chroma',
    'red_purple',
    'dark_red_brown',
    'full_gamut',
)

STRATUM_QUOTAS = {
    'five_anchor_neighborhood': ANCHOR_QUOTA * len(REGISTERED_SAMPLES),
    'very_dark': 25,
    'near_white': 25,
    'low_chroma': 25,
    'red_purple': 20,
    'dark_red_brown': 15,
    'full_gamut': 10,
}

# 采样窗口只用于提高边界覆盖率，不是感知命名阈值；h 单位为度，闭区间
WINDOWS: dict[str, dict[str, Any]] = {
    'very_dark': {'L': [0.0, 0.25], 'C': [0.0, 0.18], 'h': [[0.0, 360.0]]},
    'near_white': {'L': [0.75, 1.0], 'C': [0.0, 0.10], 'h': [[0.0, 360.0]]},
    'low_chroma': {'L': [0.05, 0.98], 'C': [0.0, 0.06], 'h': [[0.0, 360.0]]},
    'red_purple': {'L': [0.25, 0.75], 'C': [0.02, 0.16],
                   'h': [[330.0, 360.0], [0.0, 15.0]]},
    'dark_red_brown': {'L': [0.15, 0.55], 'C': [0.02, 0.18], 'h': [[15.0, 65.0]]},
}

ACHROMATIC_FAMILIES = ('black', 'white', 'gray')

VISUAL_PROMPT = (
    '任务：为联系表中每个色块给出一个你认为最贴切的基本颜色名称。\n'
    '规则：\n'
    '1. 只依据色块本身判断，不要参考任何色名表、模型输出或他人答案。\n'
    '2. 名称自由填写，不必限制在某个固定词表内。\n'
    '3. 可以补充明暗描述（如浅、深、暗、亮、淡）；没有把握就留空。\n'
    '4. 无法确定时把 uncertain 设为 true，raw_name 可以为空。\n'
    '5. 每个色块单独判断，不要合并或跨行参考。\n'
    '输出：JSONL，每行一个 JSON 对象，字段 sample_id、raw_name、tone_hint、uncertain。\n'
    'sample_id 必须与色块下方编号完全一致。\n'
)

NUMERIC_PROMPT = (
    '任务：下面每行是一个颜色的数值描述（sample_id、RGB、HEX、OKLCH），'
    '为每行给出一个你认为最贴切的基本颜色名称。\n'
    '规则：\n'
    '1. 只依据该行数值判断，不要查阅图片或其他来源。\n'
    '2. 名称自由填写，不必限制在某个固定词表内。\n'
    '3. 可以补充明暗描述（如浅、深、暗、亮、淡）；没有把握就留空。\n'
    '4. 无法确定时把 uncertain 设为 true，raw_name 可以为空。\n'
    '5. 每行独立判断，不要跨行参考。\n'
    '输出：JSONL，每行一个 JSON 对象，字段 sample_id、raw_name、tone_hint、uncertain。\n'
)

# 词表冻结后扩量用的中文基本色系词，与模型 families 一一对应
CLOSED_FAMILY_WORDS = {
    'black': '黑', 'white': '白', 'gray': '灰', 'red': '红', 'orange': '橙',
    'yellow': '黄', 'green': '绿', 'cyan': '青', 'blue': '蓝', 'purple': '紫',
    'magenta': '品红', 'pink': '粉红', 'brown': '棕',
}


def _closed_prompts() -> dict[str, str]:
    """固定词表提示词；只在试点词表冻结后使用，仍保留「其他」与「不确定」出口"""
    words = '、'.join(CLOSED_FAMILY_WORDS.values())
    common = (
        f'1. 只从这些名称里选一个：{words}。\n'
        '2. 只依据给出的信息判断，不要参考任何色名表、模型输出或他人答案。\n'
        '3. 可以补充明暗描述（如浅、深、暗、亮、淡）；没有把握就留空。\n'
        '4. 上面名称都不贴合时把 raw_name 填「其他」，并在 tone_hint 里写出你原本想用的名称。\n'
        '5. 无法确定时把 uncertain 设为 true，raw_name 可以为空。\n'
        '6. 每个颜色单独判断，不要合并或跨行参考。\n'
        '输出：JSONL，每行一个 JSON 对象，字段 sample_id、raw_name、tone_hint、uncertain。\n'
    )
    return {
        'visual': ('任务：为联系表中每个色块给出一个基本颜色名称。\n规则：\n'
                   + common + 'sample_id 必须与色块下方编号完全一致。\n'),
        'numeric': ('任务：下面每行是一个颜色的数值描述（sample_id、RGB、HEX、OKLCH），'
                    '为每行给出一个基本颜色名称。\n规则：\n' + common),
    }


def _prompt_texts(prompt_version: str) -> dict[str, str]:
    if prompt_version == PROMPT_VERSION:
        return {'visual': VISUAL_PROMPT, 'numeric': NUMERIC_PROMPT}
    _require(prompt_version == PROMPT_VERSION_CLOSED, f'未知提示词版本: {prompt_version}')
    return _closed_prompts()


def _load_module(module_name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ValueError(f'无法按路径加载模块: {path}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _install_core_package() -> None:
    """让 core/color_naming.py 的相对导入可用，同时不执行 core/__init__.py"""
    if _CORE_PACKAGE in sys.modules:
        return
    package = ModuleType(_CORE_PACKAGE)
    package.__path__ = [str(ROOT / 'core')]  # type: ignore[attr-defined]
    sys.modules[_CORE_PACKAGE] = package


_CORE_PACKAGE = '_audit_color_core'
_install_core_package()
color_space = _load_module(f'{_CORE_PACKAGE}.color_space', COLOR_SPACE_PATH)
naming = _load_module(f'{_CORE_PACKAGE}.color_naming', COLOR_NAMING_PATH)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f'审计失败: {message}')


def _round6(value: float) -> float:
    rounded = round(float(value), 6)
    return 0.0 if rounded == 0 else rounded


def _hex(rgb: tuple[int, int, int]) -> str:
    return '#{:02x}{:02x}{:02x}'.format(*rgb)


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _text_sha256(path: Path) -> str:
    """文本文件按 LF 归一化后计算 SHA256，避免 Windows 检出的 CRLF 改变模型指纹"""
    return hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()


def _sample_id(rgb: tuple[int, int, int]) -> str:
    """由 RGB 派生的不透明样本编号，避免编号泄露色块数值"""
    digest = hashlib.sha256(f'{rgb[0]},{rgb[1]},{rgb[2]}'.encode()).hexdigest()
    return f's{digest[:SAMPLE_ID_LENGTH]}'


def _load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding='utf-8'))
    _require(isinstance(data, dict), f'{path} 顶层不是对象')
    return data


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + '\n'
    path.write_text(text, encoding='utf-8', newline='\n')


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows]
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _in_window(L: float, C: float, h: float, window: dict[str, Any]) -> bool:
    if not window['L'][0] <= L <= window['L'][1]:
        return False
    if not window['C'][0] <= C <= window['C'][1]:
        return False
    return any(low <= h <= high for low, high in window['h'])


def _window_oklab(rng: random.Random, window: dict[str, Any]) -> np.ndarray:
    """在窗口内均匀取 OKLCH，返回对应 OKLab"""
    L = rng.uniform(*window['L'])
    C = rng.uniform(*window['C'])
    low, high = window['h'][rng.randrange(len(window['h']))]
    h = rng.uniform(low, high)
    radians = math.radians(h)
    return np.array([L, C * math.cos(radians), C * math.sin(radians)], dtype=np.float64)


def _oklab_to_rgb255(lab: np.ndarray) -> tuple[int, int, int] | None:
    """OKLab 转整数 RGB；被色域裁剪时返回 None，不把裁剪结果冒充原样本"""
    srgb = color_space.oklab_to_srgb_float(lab)
    rebuilt = color_space.srgb_to_oklab(srgb)
    if float(np.max(np.abs(rebuilt - lab))) > GAMUT_EPSILON:
        return None
    channels = [min(255, max(0, round(float(value) * 255.0))) for value in srgb]
    return channels[0], channels[1], channels[2]


def _sample_labels(L: float, C: float, h: float, stratum: str) -> list[str]:
    labels = [] if stratum in WINDOWS else [stratum]
    for name in STRATA:
        if name in WINDOWS and _in_window(L, C, h, WINDOWS[name]):
            labels.append(name)
    return labels


def _sample_record(rgb: tuple[int, int, int], stratum: str, anchor_id: str | None,
                   batch_id: str, seed: int) -> dict[str, Any]:
    lab = color_space.srgb255_to_oklab(rgb)
    L, C, h = (float(value) for value in color_space.oklab_to_lch(lab))
    sample_id = _sample_id(rgb)
    group_id = f'anchor:{anchor_id}' if anchor_id else f'sample:{sample_id}'
    return {
        'sample_id': sample_id,
        'rgb': [rgb[0], rgb[1], rgb[2]],
        'hex': _hex(rgb),
        'oklch': {'L': _round6(L), 'C': _round6(C), 'h': _round6(h)},
        'stratum': stratum,
        'strata': _sample_labels(L, C, h, stratum),
        'anchor_group_id': group_id if anchor_id else None,
        'group_id': group_id,
        'batch_id': batch_id,
        'seed': seed,
    }


def _rejection(stratum: str, reason: str, lab: np.ndarray | None,
               rgb: tuple[int, int, int] | None) -> dict[str, Any]:
    source: dict[str, float] | None = None
    if lab is not None:
        L, C, h = (float(value) for value in color_space.oklab_to_lch(lab))
        source = {'L': _round6(L), 'C': _round6(C), 'h': _round6(h)}
    return {
        'stratum': stratum,
        'reason': reason,
        'source_oklch': source,
        'rgb': list(rgb) if rgb is not None else None,
    }


def _anchor_candidates(rgb: tuple[int, int, int]) -> list[tuple[int, int, int]]:
    """锚点在 ±1／±2／±5 扰动下裁剪到 0~255 后的去重邻域（不含锚点自身）"""
    candidates: list[tuple[int, int, int]] = []
    seen: set[tuple[int, int, int]] = set()
    for offsets in product(ANCHOR_OFFSETS, repeat=3):
        candidate = (
            min(255, max(0, rgb[0] + offsets[0])),
            min(255, max(0, rgb[1] + offsets[1])),
            min(255, max(0, rgb[2] + offsets[2])),
        )
        if candidate == rgb or candidate in seen:
            continue
        seen.add(candidate)
        candidates.append(candidate)
    return sorted(candidates)


def _collect_anchors(seed: int, batch_id: str,
                     seen: dict[tuple[int, int, int], dict[str, Any]],
                     per_anchor: int = ANCHOR_QUOTA
                     ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rng = random.Random(f'{seed}:five_anchor_neighborhood')
    samples: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for anchor_id, rgb in REGISTERED_SAMPLES:
        candidates = _anchor_candidates(rgb)
        rng.shuffle(candidates)
        taken = 0
        for candidate in candidates:
            if taken >= per_anchor:
                break
            if candidate in seen:
                rejected.append(_rejection('five_anchor_neighborhood', 'duplicate_rgb',
                                           None, candidate))
                continue
            record = _sample_record(candidate, 'five_anchor_neighborhood', anchor_id,
                                    batch_id, seed)
            seen[candidate] = record
            samples.append(record)
            taken += 1
        _require(taken == per_anchor,
                 f'锚点 {anchor_id} 仅取到 {taken}/{per_anchor} 个扰动样本')
    return samples, rejected


def _collect_window(stratum: str, quota: int, seed: int, batch_id: str,
                    seen: dict[tuple[int, int, int], dict[str, Any]],
                    window: dict[str, Any] | None = None,
                    attempts_limit: int | None = None
                    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rng = random.Random(f'{seed}:{stratum}')
    target = window if window is not None else WINDOWS[stratum]
    limit = attempts_limit if attempts_limit is not None else quota * MAX_ATTEMPTS_PER_SAMPLE
    samples: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    attempts = 0
    while len(samples) < quota and attempts < limit:
        attempts += 1
        lab = _window_oklab(rng, target)
        rgb = _oklab_to_rgb255(lab)
        if rgb is None:
            rejected.append(_rejection(stratum, 'out_of_gamut', lab, None))
            continue
        if rgb in seen:
            rejected.append(_rejection(stratum, 'duplicate_rgb', lab, rgb))
            continue
        record = _sample_record(rgb, stratum, None, batch_id, seed)
        if stratum not in record['strata']:
            rejected.append(_rejection(stratum, 'outside_stratum', lab, rgb))
            continue
        seen[rgb] = record
        samples.append(record)
    return samples, rejected


def _collect_full_gamut(quota: int, seed: int, batch_id: str,
                        seen: dict[tuple[int, int, int], dict[str, Any]]
                        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rng = random.Random(f'{seed}:full_gamut')
    limit = quota * MAX_ATTEMPTS_PER_SAMPLE
    samples: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    attempts = 0
    while len(samples) < quota and attempts < limit:
        attempts += 1
        rgb = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        if rgb in seen:
            rejected.append(_rejection('full_gamut', 'duplicate_rgb', None, rgb))
            continue
        record = _sample_record(rgb, 'full_gamut', None, batch_id, seed)
        seen[rgb] = record
        samples.append(record)
    return samples, rejected


def _xkcd_rgbs() -> set[tuple[int, int, int]]:
    """xkcd 源表里的全部颜色；锚点撞上它们会让翻转率混入训练样本的影响"""
    colors: set[tuple[int, int, int]] = set()
    for line in XKCD_RGB_PATH.read_text(encoding='utf-8').splitlines():
        for token in line.split('\t'):
            if token.startswith('#') and len(token) == 7:
                colors.add((int(token[1:3], 16), int(token[3:5], 16), int(token[5:7], 16)))
    _require(len(colors) == XKCD_COLOR_COUNT,
             f'xkcd 源表应有 {XKCD_COLOR_COUNT} 个颜色，实际 {len(colors)}')
    return colors


def _collect_stability_anchors(seed: int, batch_id: str,
                               forbidden: set[tuple[int, int, int]]
                               ) -> list[dict[str, Any]]:
    """每个窗口分层各抽一个稳定性锚点，只测翻转，不占样本配额"""
    anchors: list[dict[str, Any]] = []
    taken = set(forbidden)
    for stratum in STRATA[1:]:
        rng = random.Random(f'{seed}:stability_anchor:{stratum}')
        anchor: dict[str, Any] | None = None
        for attempt in range(1, MAX_ATTEMPTS_PER_SAMPLE + 1):
            candidate: tuple[int, int, int] | None
            if stratum == 'full_gamut':
                candidate = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
            else:
                candidate = _oklab_to_rgb255(_window_oklab(rng, WINDOWS[stratum]))
            if candidate is None or candidate in taken:
                continue
            rgb = candidate
            lab = color_space.srgb255_to_oklab(rgb)
            L, C, h = (float(value) for value in color_space.oklab_to_lch(lab))
            if stratum not in _sample_labels(L, C, h, stratum):
                continue
            anchor = {
                'anchor_id': f'stability:{stratum}',
                'stratum': stratum,
                'rgb': [rgb[0], rgb[1], rgb[2]],
                'hex': _hex(rgb),
                'oklch': {'L': _round6(L), 'C': _round6(C), 'h': _round6(h)},
                'attempts': attempt,
            }
            taken.add(rgb)
            break
        if anchor is None:
            raise ValueError(f'审计失败: 批次 {batch_id} 的稳定性锚点 {stratum} '
                             f'在 {MAX_ATTEMPTS_PER_SAMPLE} 次内未抽到')
        anchors.append(anchor)
    return anchors


def _collect_samples(seed: int, batch_id: str, quotas: dict[str, int] | None = None
                     ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    targets = dict(quotas or STRATUM_QUOTAS)
    _require(set(targets) == set(STRATUM_QUOTAS), '配额表的分层集合与采样分层不一致')
    anchor_total = targets['five_anchor_neighborhood']
    per_anchor, remainder = divmod(anchor_total, len(REGISTERED_SAMPLES))
    _require(remainder == 0,
             f'五锚点配额 {anchor_total} 必须能被锚点数 {len(REGISTERED_SAMPLES)} 整除')
    seen: dict[tuple[int, int, int], dict[str, Any]] = {}
    samples, rejected = _collect_anchors(seed, batch_id, seen, per_anchor)
    for stratum in STRATA[1:]:
        quota = targets[stratum]
        if stratum == 'full_gamut':
            items, rejects = _collect_full_gamut(quota, seed, batch_id, seen)
        else:
            items, rejects = _collect_window(stratum, quota, seed, batch_id, seen)
        _require(len(items) == quota, f'{stratum} 生成 {len(items)} 条，未达配额 {quota}')
        samples.extend(items)
        rejected.extend(rejects)
    _require(len(samples) == sum(targets.values()),
             f'样本总数应为 {sum(targets.values())}，实际 {len(samples)}')
    _require(len({sample['sample_id'] for sample in samples}) == len(samples),
             '样本编号存在冲突')
    return samples, rejected


def _sheet_size(count: int) -> tuple[int, int]:
    rows = math.ceil(count / PATCH_COLUMNS)
    width = (2 * SHEET_MARGIN + PATCH_COLUMNS * PATCH_SIZE
             + (PATCH_COLUMNS - 1) * PATCH_GAP)
    height = (2 * SHEET_MARGIN + rows * (PATCH_SIZE + LABEL_HEIGHT)
              + (rows - 1) * PATCH_GAP)
    return width, height


def _cell_origin(index: int) -> tuple[int, int]:
    column = index % PATCH_COLUMNS
    row = index // PATCH_COLUMNS
    x = SHEET_MARGIN + column * (PATCH_SIZE + PATCH_GAP)
    y = SHEET_MARGIN + row * (PATCH_SIZE + LABEL_HEIGHT + PATCH_GAP)
    return x, y


def _draw_contact_sheet(order: list[dict[str, Any]], path: Path) -> list[dict[str, Any]]:
    """按给定顺序绘制色块联系表，编号在色块外，返回每格位置"""
    width, height = _sheet_size(len(order))
    image = Image.new('RGB', (width, height), SHEET_BACKGROUND)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=LABEL_FONT_SIZE)
    cells: list[dict[str, Any]] = []
    for index, sample in enumerate(order):
        x, y = _cell_origin(index)
        draw.rectangle((x, y, x + PATCH_SIZE - 1, y + PATCH_SIZE - 1),
                       fill=tuple(sample['rgb']))
        draw.text((x, y + PATCH_SIZE + 4), sample['sample_id'], fill=SHEET_TEXT, font=font)
        cells.append({
            'sample_id': sample['sample_id'],
            'rgb': sample['rgb'],
            'center': (x + PATCH_SIZE // 2, y + PATCH_SIZE // 2),
        })
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format='PNG')
    return cells


def _read_back_contact_sheet(path: Path,
                            cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    mismatches: list[dict[str, Any]] = []
    with Image.open(path) as image:
        matrix = np.asarray(image.convert('RGB'))
    for cell in cells:
        center = cell['center']
        actual = tuple(int(value) for value in matrix[center[1], center[0]])
        if actual != tuple(cell['rgb']):
            mismatches.append({
                'sample_id': cell['sample_id'],
                'expected': list(cell['rgb']),
                'actual': list(actual),
            })
    return mismatches


def _round_order(samples: list[dict[str, Any]], seed: int, track: str,
                 round_index: int) -> list[dict[str, Any]]:
    rng = random.Random(f'{seed}:{track}:round{round_index}')
    order = list(samples)
    rng.shuffle(order)
    return order


def _write_visual_tiles(sheet_path: Path, order: list[dict[str, Any]],
                        batch_dir: Path, round_index: int) -> list[dict[str, Any]]:
    """把联系表按行切成原生分辨率小图；整表缩放到可读尺寸前编号会糊，标注端只看切片

    切片由已回读校验的联系表直接裁剪，像素与整表一致，不重新绘制色块。
    """
    width, _ = _sheet_size(1)
    stride = PATCH_SIZE + LABEL_HEIGHT + PATCH_GAP
    rows = math.ceil(len(order) / PATCH_COLUMNS)
    tiles: list[dict[str, Any]] = []
    with Image.open(sheet_path) as opened:
        sheet = opened.convert('RGB')
        for tile_index, first_row in enumerate(range(0, rows, TILE_ROWS), start=1):
            last_row = min(first_row + TILE_ROWS, rows) - 1
            top = SHEET_MARGIN + first_row * stride
            bottom = SHEET_MARGIN + last_row * stride + PATCH_SIZE + LABEL_HEIGHT + TILE_LABEL_PAD
            tile_path = (batch_dir
                         / f'contact_sheet_visual_round{round_index}_tile{tile_index}.png')
            sheet.crop((0, top, width, bottom)).save(tile_path, format='PNG')
            indices = [index for index in range(len(order))
                       if first_row <= index // PATCH_COLUMNS <= last_row]
            cells = []
            for index in indices:
                x, y = _cell_origin(index)
                cells.append({
                    'sample_id': order[index]['sample_id'],
                    'rgb': order[index]['rgb'],
                    'center': (x + PATCH_SIZE // 2, y - top + PATCH_SIZE // 2),
                })
            mismatches = _read_back_contact_sheet(tile_path, cells)
            tiles.append({
                'index': tile_index,
                'path': _relative(tile_path),
                'sha256': _file_sha256(tile_path),
                'size': [width, bottom - top],
                'first_row': first_row,
                'last_row': last_row,
                'sample_ids': [cell['sample_id'] for cell in cells],
                'mismatches': mismatches,
                'ok': not mismatches,
            })
    return tiles


def _write_visual_round(batch_dir: Path, order: list[dict[str, Any]],
                        round_index: int) -> tuple[dict[str, Any], dict[str, Any]]:
    sheet_path = batch_dir / f'contact_sheet_visual_round{round_index}.png'
    cells = _draw_contact_sheet(order, sheet_path)
    mismatches = _read_back_contact_sheet(sheet_path, cells)
    sheet = {
        'path': _relative(sheet_path),
        'sha256': _file_sha256(sheet_path),
        'order': [cell['sample_id'] for cell in cells],
        'patches': len(cells),
        'mismatches': mismatches,
        'ok': not mismatches,
        'tiles': _write_visual_tiles(sheet_path, order, batch_dir, round_index),
    }
    rows = [
        {
            'task_id': f'visual-r{round_index}-{cell["sample_id"]}',
            'track': 'visual',
            'round': round_index,
            'sample_id': cell['sample_id'],
            'contact_sheet': sheet['path'],
            'cell_index': index,
        }
        for index, cell in enumerate(cells)
    ]
    task_path = batch_dir / f'tasks_visual_round{round_index}.jsonl'
    _write_jsonl(task_path, rows)
    task = {'path': _relative(task_path), 'sha256': _file_sha256(task_path),
            'count': len(rows)}
    return sheet, task


def _write_numeric_round(batch_dir: Path, order: list[dict[str, Any]],
                         round_index: int) -> dict[str, Any]:
    rows = [
        {
            'task_id': f'numeric-r{round_index}-{sample["sample_id"]}',
            'track': 'numeric',
            'round': round_index,
            'sample_id': sample['sample_id'],
            'rgb': sample['rgb'],
            'hex': sample['hex'],
            'oklch': sample['oklch'],
        }
        for sample in order
    ]
    task_path = batch_dir / f'tasks_numeric_round{round_index}.jsonl'
    _write_jsonl(task_path, rows)
    return {'path': _relative(task_path), 'sha256': _file_sha256(task_path),
            'count': len(rows)}


def _write_prompts(batch_dir: Path, prompt_version: str) -> dict[str, dict[str, str]]:
    prompts: dict[str, dict[str, str]] = {}
    for track, text in _prompt_texts(prompt_version).items():
        path = batch_dir / f'prompt_{track}.txt'
        path.write_text(text, encoding='utf-8', newline='\n')
        prompts[track] = {'path': _relative(path), 'sha256': _file_sha256(path)}
    return prompts


def _write_materials(batch_id: str, seed: int, samples: list[dict[str, Any]],
                     output_root: Path, prompt_version: str = PROMPT_VERSION
                     ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    batch_dir = Path(output_root) / batch_id
    batch_dir.mkdir(parents=True, exist_ok=True)
    prompts = _write_prompts(batch_dir, prompt_version)
    sheets: dict[str, Any] = {'visual': {}}
    tasks: dict[str, Any] = {'visual': {}, 'numeric': {}}
    for round_index in range(1, ROUNDS_PER_TRACK + 1):
        visual_order = _round_order(samples, seed, 'visual', round_index)
        sheet, task = _write_visual_round(batch_dir, visual_order, round_index)
        sheets['visual'][str(round_index)] = sheet
        tasks['visual'][str(round_index)] = task
        numeric_order = _round_order(samples, seed, 'numeric', round_index)
        tasks['numeric'][str(round_index)] = _write_numeric_round(
            batch_dir, numeric_order, round_index)
    return sheets, tasks, prompts


def _full_name_id(output: dict[str, Any]) -> str:
    if output['family_id'] is None:
        return 'uncertain'
    return (f'{output["family_id"]}/{output["tone_id"]}/'
            f'{output["hue_modifier_id"] or "-"}')


class _BaselineModel:
    """运行时命名模型的离线只读包装，供审计报告记录当前输出与近邻证据

    报告字段沿用既有结构：确定输出不写 secondary_family_id，
    confidence 取主色系首位权重份额；两者都不是新契约的字段。
    """

    def __init__(self, path: Path) -> None:
        payload = _load_json(path)
        _require(payload.get('model_type') == 'oklab_knn',
                 f'模型格式不支持: {payload.get("model_type")!r}')
        _require(payload.get('schema_version') == 2,
                 f'模型 schema 不支持: {payload.get("schema_version")!r}')
        self.version = str(payload['version'])
        self.k = int(payload['k'])
        self.eps = float(payload['knn_eps'])
        self.schema_version = int(payload['schema_version'])
        self.structure = str(payload['structure'])
        self.thresholds = payload['status_thresholds']
        self.low_chroma = payload['low_chroma']
        self.train_samples = len(payload['samples'])
        self._model = naming.KnnColorModel(payload, self.version)

    def classify(self, rgb: tuple[int, int, int]) -> dict[str, Any]:
        """运行时判定结果映射到审计报告沿用的六字段

        新契约没有次色系字段：色系竞争一律进入 uncertain，因此确定输出不写
        secondary_family_id；候选全量在 evidence.candidate_family_weights。
        """
        output = self._model.classify(rgb)
        return {
            'family_id': output['family_id'],
            'secondary_family_id': None,
            'tone_id': output['tone_id'],
            'hue_modifier_id': output['hue_modifier_id'],
            'confidence': _round6(output['evidence']['family_top_weight']),
            'technical_hue_id': output['technical_hue_id'],
        }

    def evidence(self, rgb: tuple[int, int, int]) -> dict[str, Any]:
        """当前近邻窗口的投票份额、主次差、有效样本数与距离"""
        output = self._model.classify(rgb)
        evidence = dict(output['evidence'])
        evidence['k'] = self.k
        evidence['status'] = output['status']
        evidence['candidate_family_weights'] = {
            str(family): _round6(weight)
            for family, weight in output['candidate_family_weights'].items()
        }
        evidence['uncertainty_reasons'] = list(output['uncertainty_reasons'])
        return evidence


def _registered_baseline(model: _BaselineModel, anchor_id: str,
                         rgb: tuple[int, int, int]) -> dict[str, Any]:
    return {
        'anchor_id': anchor_id,
        'rgb': list(rgb),
        'hex': _hex(rgb),
        'output': model.classify(rgb),
    }


def _build_payload(batch_id: str, seed: int, created_at: str,
                   quotas: dict[str, int] | None = None,
                   prompt_version: str = PROMPT_VERSION) -> dict[str, Any]:
    """生成批次内容（样本、拒绝记录与五样本基线），不写素材文件"""
    targets = dict(quotas or STRATUM_QUOTAS)
    model = _BaselineModel(MODEL_PATH)
    samples, rejected = _collect_samples(seed, batch_id, targets)
    forbidden = {tuple(sample['rgb']) for sample in samples} | _xkcd_rgbs()
    stability_anchors = _collect_stability_anchors(seed, batch_id, forbidden)
    registered = [_registered_baseline(model, anchor_id, rgb)
                  for anchor_id, rgb in REGISTERED_SAMPLES]
    return {
        'version': AUDIT_VERSION,
        'batch': {
            'batch_id': batch_id,
            'seed': seed,
            'created_at': created_at,
            'protocol_version': PROTOCOL_VERSION,
            'prompt_version': prompt_version,
            'rounds_per_track': ROUNDS_PER_TRACK,
            'target_count': sum(targets.values()),
            'quotas': targets,
            'windows': WINDOWS,
            'anchor_offsets': list(ANCHOR_OFFSETS),
            'anchors': [{'anchor_id': anchor_id, 'rgb': list(rgb),
                         'group_id': f'anchor:{anchor_id}'}
                        for anchor_id, rgb in REGISTERED_SAMPLES],
        },
        'model': {
            'path': _relative(MODEL_PATH),
            'version': model.version,
            'sha256': _text_sha256(MODEL_PATH),
            'k': model.k,
        },
        'samples': samples,
        'stability_anchors': stability_anchors,
        'rejected': rejected,
        'sheets': {'visual': {}},
        'tasks': {'visual': {}, 'numeric': {}},
        'prompts': {},
        'registered_baseline': registered,
        'answers': [],
        'runs': [],
        'history': [{
            'action': 'generate',
            'at': created_at,
            'batch_id': batch_id,
            'samples': len(samples),
            'rejected': len(rejected),
        }],
    }


def _write_batch_materials(payload: dict[str, Any],
                           output_root: Path = OUTPUT_ROOT) -> None:
    """把联系表、任务 JSONL 与提示词写入批次素材目录"""
    batch = payload['batch']
    sheets, tasks, prompts = _write_materials(
        batch['batch_id'], int(batch['seed']), payload['samples'], output_root,
        str(batch['prompt_version']))
    payload['sheets'] = sheets
    payload['tasks'] = tasks
    payload['prompts'] = prompts


def build_batch(batch_id: str, seed: int, created_at: str,
                output_root: Path = OUTPUT_ROOT,
                quotas: dict[str, int] | None = None,
                prompt_version: str = PROMPT_VERSION) -> dict[str, Any]:
    """生成完整审计批次：样本、拒绝记录、联系表、任务、提示词与五样本基线"""
    payload = _build_payload(batch_id, seed, created_at, quotas, prompt_version)
    _write_batch_materials(payload, output_root)
    return payload


def _parse_answer(line: str, sample_ids: set[str], seen_ids: set[str]
                  ) -> tuple[dict[str, Any] | None, str | None]:
    text = line.strip()
    if not text:
        return None, 'empty_line'
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None, 'invalid_json'
    if not isinstance(payload, dict):
        return None, 'not_object'
    sample_id = payload.get('sample_id')
    if not isinstance(sample_id, str) or not sample_id:
        return None, 'missing_sample_id'
    if sample_id not in sample_ids:
        return None, 'unknown_sample_id'
    if sample_id in seen_ids:
        return None, 'duplicate_answer'
    uncertain = payload.get('uncertain')
    if not isinstance(uncertain, bool):
        return None, 'invalid_uncertain'
    raw_name = payload.get('raw_name')
    if not isinstance(raw_name, str):
        return None, 'invalid_raw_name'
    name = raw_name.strip()
    if not uncertain and not name:
        return None, 'missing_raw_name'
    tone_hint = payload.get('tone_hint')
    if tone_hint is not None and not isinstance(tone_hint, str):
        return None, 'invalid_tone_hint'
    return {
        'sample_id': sample_id,
        'raw_name': name,
        'tone_hint': (tone_hint or '').strip() or None,
        'uncertain': uncertain,
    }, None


def _parse_round_answers(lines: list[str], sample_ids: set[str], run_id: str,
                         track: str, round_index: int
                         ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """解析一轮 JSONL 行，返回有效与无效记录；无效原因与原始行保留"""
    seen_ids: set[str] = set()
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for line_no, line in enumerate(lines, start=1):
        answer, reason = _parse_answer(line, sample_ids, seen_ids)
        record: dict[str, Any] = {
            'run_id': run_id,
            'track': track,
            'round': round_index,
            'line_no': line_no,
        }
        if answer is not None:
            record['status'] = 'ok'
            record.update(answer)
            seen_ids.add(str(answer['sample_id']))
            accepted.append(record)
        else:
            record['status'] = 'invalid'
            record['invalid_reason'] = reason
            record['raw_line'] = line.strip()[:200]
            rejected.append(record)
    return accepted, rejected


def _replace_slots(audit: dict[str, Any], track: str, round_index: int,
                   sample_ids: set[str]) -> None:
    """只替换本轮指定样本的回答，保留同轮其他样本与已经失效的运行记录"""
    removed_runs = {answer['run_id'] for answer in audit['answers']
                    if answer['track'] == track
                    and int(answer['round']) == round_index
                    and answer.get('status') == 'ok'
                    and answer['sample_id'] in sample_ids}
    audit['answers'] = [answer for answer in audit['answers']
                        if not (answer['track'] == track
                                and int(answer['round']) == round_index
                                and answer.get('status') == 'ok'
                                and answer['sample_id'] in sample_ids)]
    live_runs = {answer['run_id'] for answer in audit['answers']}
    audit['runs'] = [run for run in audit['runs']
                     if run['run_id'] not in removed_runs or run['run_id'] in live_runs]


def import_responses(audit: dict[str, Any], *, track: str, round_index: int,
                     source_path: Path, model_id: str, prompt_version: str,
                     run_params: dict[str, Any], imported_at: str,
                     replace: bool = False) -> dict[str, Any]:
    """导入单轨单轮的一部分回答；同一轮可由多次运行覆盖不同样本"""
    _require(track in TRACKS, f'未知轨道: {track}')
    _require(1 <= round_index <= ROUNDS_PER_TRACK, f'轮次越界: {round_index}')
    _require(source_path.is_file(), f'回答文件不存在: {source_path}')
    sample_ids = {sample['sample_id'] for sample in audit['samples']}
    source_sha = _file_sha256(source_path)
    run_id = f'{track}-r{round_index}-{source_sha[:12]}'
    lines = source_path.read_text(encoding='utf-8').splitlines()
    accepted, rejected = _parse_round_answers(
        lines, sample_ids, run_id, track, round_index)
    _require(bool(accepted), f'{track} 第 {round_index} 轮没有有效回答')
    occupied = {(answer['track'], int(answer['round']), answer['sample_id'])
                for answer in audit['answers'] if answer.get('status') == 'ok'}
    incoming = {str(answer['sample_id']) for answer in accepted}
    duplicates = sorted(sample_id for sample_id in incoming
                        if (track, round_index, sample_id) in occupied)
    if duplicates and not replace:
        raise ValueError(f'{track} 第 {round_index} 轮已有 {len(duplicates)} 个同样本回答；'
                         '覆盖请加 --replace')
    if duplicates:
        _replace_slots(audit, track, round_index, set(duplicates))
    if replace:
        audit['answers'] = [answer for answer in audit['answers']
                            if answer['run_id'] != run_id]
        audit['runs'] = [record for record in audit['runs']
                         if record['run_id'] != run_id]
    run = {
        'run_id': run_id,
        'track': track,
        'round': round_index,
        'model_id': model_id,
        'prompt_version': prompt_version,
        'run_params': run_params,
        'source_file': _relative(source_path),
        'source_sha256': source_sha,
        'imported_at': imported_at,
        'line_count': len(lines),
        'valid': len(accepted),
        'invalid': len(rejected),
    }
    audit['answers'].extend(accepted)
    audit['answers'].extend(rejected)
    audit['runs'].append(run)
    return run


def import_review(audit: dict[str, Any], *, review_id: str, set_path: Path,
                  answers_dir: Path, summary_path: Path, model_id: str,
                  run_params: dict[str, Any], imported_at: str) -> dict[str, Any]:
    """把一次独立复核的原始回答存档到 audit['reviews']，不触碰共识与标签"""
    reviews = audit.setdefault('reviews', [])
    _require(all(entry.get('review_id') != review_id for entry in reviews),
             f'复核批次已导入: {review_id}')
    review_set = _load_json(set_path)
    raw_samples = review_set.get('samples')
    _require(isinstance(raw_samples, list) and bool(raw_samples), '复核集没有样本')
    samples = cast(list[dict[str, Any]], raw_samples)
    review_ids = [str(sample['sample_id']) for sample in samples]
    _require(len(set(review_ids)) == len(review_ids), '复核集样本编号重复')
    container_ids = {sample['sample_id'] for batch in audit['batches'].values()
                     for sample in batch['samples']}
    unknown = sorted(set(review_ids) - container_ids)
    _require(not unknown,
             f'复核集有 {len(unknown)} 个样本不在任何批次: {unknown[:10]}')
    expected = set(review_ids)
    answers: list[dict[str, Any]] = []
    runs: list[dict[str, Any]] = []
    for track in TRACKS:
        for round_index in range(1, ROUNDS_PER_TRACK + 1):
            source_path = answers_dir / f'answers_{track}_round{round_index}.jsonl'
            _require(source_path.is_file(), f'回答文件不存在: {source_path}')
            source_sha = _file_sha256(source_path)
            run_id = f'review:{review_id}:{track}-r{round_index}'
            lines = source_path.read_text(encoding='utf-8').splitlines()
            accepted, rejected = _parse_round_answers(
                lines, expected, run_id, track, round_index)
            answered = {str(record['sample_id']) for record in accepted}
            _require(answered == expected,
                     f'{track} 第 {round_index} 轮未覆盖复核集全部样本：'
                     f'缺 {len(expected - answered)} 条，多 {len(answered - expected)} 条')
            for record in accepted + rejected:
                record['review_id'] = review_id
            answers.extend(accepted)
            answers.extend(rejected)
            runs.append({
                'track': track,
                'round': round_index,
                'source_file': _relative(source_path),
                'source_sha256': source_sha,
                'valid': len(accepted),
                'invalid': len(rejected),
                'model_id': model_id,
                'run_params': run_params,
            })
    entry = {
        'review_id': review_id,
        'imported_at': imported_at,
        'purpose': review_set.get('purpose'),
        'model_version': review_set.get('model_version'),
        'sample_ids': sorted(review_ids),
        'answers': answers,
        'runs': runs,
        'outcome': _load_json(summary_path),
        'usage': '仅作评估存档；不参与共识；不提供训练标签',
    }
    reviews.append(entry)
    _record_history(audit, 'import_review', imported_at, review_id=review_id,
                    answers=len(answers), runs=len(runs))
    return entry


def _answer_stats(audit: dict[str, Any], samples: list[dict[str, Any]]
                  ) -> dict[str, Any]:
    per_round = len(samples)
    expected = per_round * len(TRACKS) * ROUNDS_PER_TRACK
    answers = audit.get('answers', [])
    valid = [answer for answer in answers if answer.get('status') == 'ok']
    covered = {(answer['track'], answer['round'], answer['sample_id'])
               for answer in valid}
    by_track: dict[str, Any] = {}
    for track in TRACKS:
        by_track[track] = {}
        for round_index in range(1, ROUNDS_PER_TRACK + 1):
            round_ids = {answer['sample_id'] for answer in valid
                         if answer['track'] == track and answer['round'] == round_index}
            invalid_lines = sum(1 for answer in answers
                                if answer.get('status') != 'ok'
                                and answer['track'] == track
                                and answer['round'] == round_index)
            missing = per_round - len(round_ids)
            by_track[track][str(round_index)] = {
                'expected_answers': per_round,
                'answered': len(round_ids),
                'missing_answers': missing,
                'invalid_lines': invalid_lines,
                'unanswered_rate': _round6(missing / per_round),
            }
    missing_total = expected - len(covered)
    return {
        'expected_answers': expected,
        'answered': len(covered),
        'missing_answers': missing_total,
        'invalid_lines': len(answers) - len(valid),
        'invalid_rate': _round6(missing_total / expected),
        'by_track': by_track,
        'runs': audit.get('runs', []),
        'definition': ('无效率 = 未获得有效回答的槽位 / 全部应回答槽位；'
                       '缺失与无效回答都计入分子，分母不按有效样本重算。'),
    }


def _rate(numerator: int, denominator: int) -> float | None:
    return _round6(numerator / denominator) if denominator else None


def _empty_audit() -> dict[str, Any]:
    """审计容器：批次、词表、共识与划分各自占位，便于分批追加"""
    return {
        'version': AUDIT_VERSION,
        'active_batch_id': None,
        'pilot_batch_id': None,
        'batches': {},
        'vocabulary': None,
        'acceptance': None,
        'consensus': None,
        'split': None,
        'dataset': None,
        'reviews': [],
        'history': [],
    }


def _load_audit(path: Path) -> dict[str, Any]:
    """读取审计真源；单批次旧文件就地迁移成容器结构，内容不做改写"""
    payload = _load_json(path)
    if 'batches' in payload:
        payload.setdefault('reviews', [])
        return payload
    batch_id = str(payload['batch']['batch_id'])
    audit = _empty_audit()
    audit['active_batch_id'] = batch_id
    audit['pilot_batch_id'] = batch_id
    audit['batches'] = {batch_id: payload}
    return audit


def _active_batch(audit: dict[str, Any]) -> dict[str, Any]:
    batch_id = audit.get('active_batch_id')
    _require(isinstance(batch_id, str) and batch_id in audit['batches'],
             '审计数据没有有效批次；请先运行 generate')
    return audit['batches'][batch_id]


def _record_history(audit: dict[str, Any], action: str, at: str,
                    **fields: Any) -> None:
    entry: dict[str, Any] = {'action': action, 'at': at}
    entry.update(fields)
    audit['history'].append(entry)


def _model_families() -> list[str]:
    return [str(name) for name in _load_json(MODEL_PATH)['families']]


def _strip_tone(text: str) -> str:
    """剥离 1～2 层明暗修饰，返回剩下的核心词"""
    current = text
    for _ in range(MAX_TONE_STRIP_DEPTH):
        reduced = None
        for word in TONE_WORDS:
            if len(current) > len(word) and current.startswith(word):
                reduced = current[len(word):]
                break
            if len(current) > len(word) and current.endswith(word):
                reduced = current[:-len(word)]
                break
        if reduced is None:
            break
        current = reduced
    return current


def is_basic_color_form(word: str) -> bool:
    """基本色名 = 明暗修饰 + 一个基本色系词；习惯色名与物体指称词都不算"""
    text = word.replace(' ', '').replace('\u3000', '')
    if len(text) > 1 and text.endswith('色'):
        text = text[:-1]
    return _strip_tone(text) in BASIC_COLOR_WORDS


def _excluded_reason(word: str) -> str:
    return HABITUAL_SYNONYMS.get(word) or EXCLUDED_SYNONYMS[word]


def propose_family(raw_name: str) -> tuple[str, str | None, str | None]:
    """把原始自由回答提议成（状态, 色系, 命中的词）；只有基本色名能拿到色系"""
    text = raw_name.replace(' ', '').replace('\u3000', '')
    core = text[:-1] if len(text) > 1 and text.endswith('色') else text
    for candidate in (text, core):
        if candidate in HABITUAL_SYNONYMS:
            return 'excluded', None, candidate
        if candidate in DISPUTED_SYNONYMS:
            return 'disputed', None, candidate
        if candidate in EXCLUDED_SYNONYMS:
            return 'excluded', None, candidate
    stripped = _strip_tone(core)
    if stripped in DISPUTED_SYNONYMS:
        return 'disputed', None, stripped
    if stripped in HABITUAL_SYNONYMS:
        return 'excluded', None, stripped
    if is_basic_color_form(text):
        return 'family', BASE_SYNONYMS[stripped], stripped
    return 'unmapped', None, None


def propose_vocabulary(batch: dict[str, Any], version: str = '1.0') -> dict[str, Any]:
    """由原始自由回答生成词表草稿：同义归并、排除项与待开发者裁决项"""
    counts = Counter(str(answer['raw_name']).strip() for answer in batch['answers']
                     if answer.get('status') == 'ok' and not answer['uncertain']
                     and str(answer['raw_name']).strip())
    entries: dict[str, str] = {}
    excluded: dict[str, str] = {}
    disputed: dict[str, str] = {}
    unmapped: dict[str, int] = {}
    for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        status, family, matched = propose_family(name)
        if status == 'family' and family is not None:
            entries[name] = family
        elif status == 'excluded':
            excluded[name] = _excluded_reason(str(matched))
        elif status == 'disputed':
            disputed[name] = DISPUTED_SYNONYMS[str(matched)]
        else:
            unmapped[name] = count
    return {
        'version': version,
        'confirmed_by': 'pending',
        'entries': entries,
        'excluded': excluded,
        'disputed': disputed,
        'unmapped': unmapped,
    }


def _vocabulary_fingerprint(vocabulary: dict[str, Any]) -> str:
    canonical = {key: vocabulary[key] for key in ('version', 'entries', 'excluded', 'disputed')}
    text = json.dumps(canonical, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def build_vocabulary(table: dict[str, Any], families: list[str],
                     confirmed_at: str) -> dict[str, Any]:
    """校验并冻结词表；entries 只允许映射到模型已有色系，三类条目互斥"""
    entries = {str(key).strip(): str(value) for key, value in table['entries'].items()}
    excluded = {str(key).strip(): str(value) for key, value in table.get('excluded', {}).items()}
    disputed = {str(key).strip(): str(value) for key, value in table.get('disputed', {}).items()}
    rationale = {str(key).strip(): str(value)
                 for key, value in table.get('rationale', {}).items()}
    _require(bool(entries or excluded or disputed), '词表为空')
    _require(all(key for key in entries), '词表 entries 存在空键')
    unknown = sorted(set(entries.values()) - set(families))
    _require(not unknown, f'词表出现模型没有的色系: {unknown}')
    non_basic = sorted(word for word in entries if not is_basic_color_form(word))
    _require(not non_basic, f'entries 出现非基本色名: {non_basic}')
    overlap = sorted(text for text in entries if text in excluded or text in disputed)
    overlap += sorted(text for text in excluded if text in disputed)
    _require(not overlap, f'词表条目重复分类: {overlap}')
    misclassified = sorted({word for word in list(excluded) + list(disputed)
                            if is_basic_color_form(word)})
    _require(not misclassified,
             f'excluded／disputed 不能收基本色名，否则该色系拿不到训练标签: {misclassified}')
    stray_rationale = sorted(set(rationale) - set(entries) - set(disputed) - set(excluded))
    _require(not stray_rationale, f'裁决理由指向未收录的词: {stray_rationale}')
    vocabulary = {
        'version': str(table.get('version', '1.0')),
        'confirmed_by': str(table.get('confirmed_by', 'developer')),
        'confirmed_at': confirmed_at,
        'families': list(families),
        'entries': entries,
        'excluded': excluded,
        'disputed': disputed,
        'rationale': rationale,
        'rules': list(VOCABULARY_RULES),
    }
    vocabulary['fingerprint'] = _vocabulary_fingerprint(vocabulary)
    return vocabulary


def _oklch_range(values: list[dict[str, float]], key: str) -> list[float]:
    """取该词观测样本的（最小, 下中位, 最大）值，用来看明度与彩度跨度"""
    ordered = sorted(value[key] for value in values)
    return [_round6(ordered[0]), _round6(ordered[(len(ordered) - 1) // 2]),
            _round6(ordered[-1])]


def _hue_summary(values: list[dict[str, float]]) -> dict[str, float]:
    """色相是环形量：用单位向量求中心角，再取最大角偏差，避免 0° 两侧被读成整圈"""
    angles = [math.radians(value['h']) for value in values]
    center = math.degrees(math.atan2(sum(math.sin(angle) for angle in angles),
                                     sum(math.cos(angle) for angle in angles))) % 360.0
    deviations = [abs((value['h'] - center + 180.0) % 360.0 - 180.0) for value in values]
    return {'mean': _round6(center), 'max_deviation': _round6(max(deviations))}


def vocabulary_evidence(batch: dict[str, Any],
                        vocabulary: dict[str, Any]) -> dict[str, Any]:
    """逐词记录观测色云与旧模型色系分布；只作裁决依据，不参与标签生成"""
    model = _BaselineModel(MODEL_PATH)
    samples = {sample['sample_id']: sample for sample in batch['samples']}
    usage: dict[str, set[str]] = {}
    for answer in batch['answers']:
        if answer.get('status') != 'ok' or answer['uncertain']:
            continue
        usage.setdefault(str(answer['raw_name']), set()).add(answer['sample_id'])
    evidence: dict[str, Any] = {}
    for word in sorted(set(vocabulary['entries']) | set(vocabulary['disputed'])
                       | set(vocabulary['excluded'])):
        sample_ids = sorted(usage.get(word, set()))
        entry: dict[str, Any] = {'samples': len(sample_ids), 'sample_ids': sample_ids}
        if sample_ids:
            values = [samples[sample_id]['oklch'] for sample_id in sample_ids]
            entry['oklch'] = {key: _oklch_range(values, key) for key in ('L', 'C')}
            entry['hue'] = _hue_summary(values)
            votes = Counter(model.classify(tuple(samples[sample_id]['rgb']))['family_id']
                            for sample_id in sample_ids)
            entry['model_families'] = dict(sorted(votes.items()))
        evidence[word] = entry
    return evidence


def freeze_vocabulary(audit: dict[str, Any], table: dict[str, Any],
                      confirmed_at: str) -> dict[str, Any]:
    """冻结词表并把未覆盖的原始回答暴露出来，不允许静默丢弃"""
    batch = _active_batch(audit)
    vocabulary = build_vocabulary(table, _model_families(), confirmed_at)
    observed = {str(answer['raw_name']).strip() for answer in batch['answers']
                if answer.get('status') == 'ok' and not answer['uncertain']
                and str(answer['raw_name']).strip()}
    covered = set(vocabulary['entries']) | set(vocabulary['excluded']) \
        | set(vocabulary['disputed'])
    missing = sorted(observed - covered)
    _require(not missing, f'词表未覆盖 {len(missing)} 个原始回答: {missing[:10]}')
    vocabulary['evidence'] = vocabulary_evidence(batch, vocabulary)
    audit['vocabulary'] = vocabulary
    return vocabulary


def _slot_map(batch: dict[str, Any]) -> dict[tuple[str, int, str], dict[str, Any]]:
    """（轨道, 轮次, 样本）→ 有效回答；无效行与缺失回答都不在这里"""
    return {(answer['track'], int(answer['round']), str(answer['sample_id'])): answer
            for answer in batch['answers'] if answer.get('status') == 'ok'}


def _normalize_answer(answer: dict[str, Any],
                      vocabulary: dict[str, Any]) -> dict[str, Any]:
    """按冻结词表归一化一条有效回答"""
    if answer['uncertain']:
        return {'normalization': 'uncertain', 'family_id': None}
    text = str(answer['raw_name']).strip()
    if text in vocabulary['entries']:
        return {'normalization': 'family', 'family_id': vocabulary['entries'][text]}
    for status in ('excluded', 'disputed'):
        if text in vocabulary[status]:
            return {'normalization': status, 'family_id': None}
    return {'normalization': 'unmapped', 'family_id': None}


def _slot_record(answer: dict[str, Any] | None, vocabulary: dict[str, Any],
                 track: str, round_index: int) -> dict[str, Any]:
    if answer is None:
        return {'track': track, 'round': round_index, 'status': 'missing',
                'raw_name': None, 'tone_hint': None, 'uncertain': None,
                'normalization': 'missing', 'family_id': None}
    normalized = _normalize_answer(answer, vocabulary)
    return {'track': track, 'round': round_index, 'status': 'ok',
            'raw_name': answer['raw_name'], 'tone_hint': answer['tone_hint'],
            'uncertain': bool(answer['uncertain']),
            'normalization': normalized['normalization'],
            'family_id': normalized['family_id']}


def _track_consensus(answers: list[dict[str, Any]], track: str) -> dict[str, Any]:
    """单轨三次回答的稳定与多数结果；多数只取严格多数，平票记 None"""
    entries = [answer for answer in answers if answer['track'] == track]
    families = [answer['family_id'] for answer in entries
                if answer['normalization'] == 'family']
    counts = Counter(families)
    majority = None
    if counts:
        ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        if len(ranked) == 1 or ranked[0][1] > ranked[1][1]:
            majority = ranked[0][0]
    stable = len(families) == len(entries) and len(set(families)) == 1
    return {'families': families, 'majority': majority, 'stable': stable}


def _consensus_status(answers: list[dict[str, Any]]) -> tuple[str, str | None, list[str]]:
    """六次有效且同一色系才是 high_consensus；缺答与词表未覆盖记 insufficient"""
    if any(answer['status'] != 'ok' for answer in answers):
        return 'insufficient', None, ['missing_answers']
    kinds = {answer['normalization'] for answer in answers}
    if 'unmapped' in kinds:
        return 'insufficient', None, ['unmapped_label']
    families = [answer['family_id'] for answer in answers
                if answer['normalization'] == 'family']
    if len(families) == len(answers) and len(set(families)) == 1:
        return 'high_consensus', families[0], []
    reasons: list[str] = []
    if len(set(families)) > 1:
        reasons.append('family_competition')
    if 'uncertain' in kinds:
        reasons.append('uncertain_answer')
    if 'excluded' in kinds:
        reasons.append('excluded_label')
    if 'disputed' in kinds:
        reasons.append('disputed_vocabulary')
    return 'disputed', None, reasons


def _sample_consensus(sample: dict[str, Any], slots: dict[tuple[str, int, str], Any],
                      vocabulary: dict[str, Any]) -> dict[str, Any]:
    answers = [_slot_record(slots.get((track, round_index, sample['sample_id'])),
                            vocabulary, track, round_index)
               for track in TRACKS for round_index in range(1, ROUNDS_PER_TRACK + 1)]
    status, family_id, reasons = _consensus_status(answers)
    tracks = {track: _track_consensus(answers, track) for track in TRACKS}
    majorities = [tracks[track]['majority'] for track in TRACKS]
    agreement = None if None in majorities else majorities[0] == majorities[1]
    labels = Counter('family:' + str(answer['family_id'])
                     if answer['normalization'] == 'family' else answer['normalization']
                     for answer in answers)
    return {
        'sample_id': sample['sample_id'],
        'rgb': list(sample['rgb']),
        'hex': sample['hex'],
        'stratum': sample['stratum'],
        'group_id': sample['group_id'],
        'status': status,
        'family_id': family_id,
        'reasons': reasons,
        'cross_track_agreement': agreement,
        'tracks': tracks,
        'label_distribution': dict(sorted(labels.items())),
        'answers': answers,
    }


def _consensus_bucket(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(records)
    status_counts = Counter(record['status'] for record in records)
    slots = sum(len(record['answers']) for record in records)
    answered = sum(1 for record in records for answer in record['answers']
                   if answer['status'] == 'ok')
    comparable = [record['cross_track_agreement'] for record in records
                  if record['cross_track_agreement'] is not None]
    agreed = sum(1 for value in comparable if value)
    stability = {track: sum(1 for record in records if record['tracks'][track]['stable'])
                 for track in TRACKS}
    families = Counter(record['family_id'] for record in records
                       if record['status'] == 'high_consensus')
    return {
        'samples': total,
        'status_counts': {name: status_counts.get(name, 0) for name in CONSENSUS_STATUSES},
        'high_consensus_rate': _rate(status_counts.get('high_consensus', 0), total),
        'answer_coverage': {'slots': slots, 'answered': answered,
                            'missing_rate': _rate(slots - answered, slots)},
        'cross_track_agreement': {'comparable': len(comparable), 'agreed': agreed,
                                  'rate': _rate(agreed, len(comparable))},
        'round_stability': {track: {'stable': stability[track],
                                    'rate': _rate(stability[track], total)}
                            for track in TRACKS},
        'high_consensus_families': dict(sorted(families.items())),
    }


def _top_raw_names(records: list[dict[str, Any]],
                   limit: int = TOP_RAW_NAMES) -> list[dict[str, Any]]:
    counts = Counter(str(answer['raw_name']).strip() for record in records
                     for answer in record['answers']
                     if answer['status'] == 'ok' and str(answer['raw_name']).strip())
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
    return [{'raw_name': name, 'count': count} for name, count in ranked]


def evaluate_consensus(batch: dict[str, Any], vocabulary: dict[str, Any],
                       evaluated_at: str) -> dict[str, Any]:
    """按冻结词表归一化六次回答，逐样本判定共识并汇总分层与锚点组统计"""
    slots = _slot_map(batch)
    records = [_sample_consensus(sample, slots, vocabulary) for sample in batch['samples']]
    anchor_groups = sorted({record['group_id'] for record in records
                            if record['group_id'].startswith('anchor:')})
    return {
        'evaluated_at': evaluated_at,
        'batch_id': batch['batch']['batch_id'],
        'vocabulary_fingerprint': vocabulary['fingerprint'],
        'rules': [
            '六次有效回答全部归一化为同一冻结色系且无人选择不确定，才是 high_consensus；',
            '六次有效但色系不一致、含不确定回答或命中排除／待裁决词，记 disputed；',
            '存在缺失、无效行或词表未覆盖的原始回答，记 insufficient；',
            '只有 high_consensus 提供主色系训练标签；明暗描述本轮只做分析。',
        ],
        'totals': _consensus_bucket(records),
        'by_stratum': {stratum: _consensus_bucket(
            [record for record in records if record['stratum'] == stratum])
            for stratum in STRATA},
        'by_anchor_group': {group: _consensus_bucket(
            [record for record in records if record['group_id'] == group])
            for group in anchor_groups},
        'top_raw_names': {
            'overall': _top_raw_names(records),
            'by_stratum': {stratum: _top_raw_names(
                [record for record in records if record['stratum'] == stratum])
                for stratum in STRATA},
            'by_anchor_group': {group: _top_raw_names(
                [record for record in records if record['group_id'] == group])
                for group in anchor_groups},
        },
        'records': records,
    }


def _group_members(batch: dict[str, Any],
                   consensus: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """按 group_id 聚合样本；锚点扰动的整组只能落在同一集合"""
    records = {record['sample_id']: record for record in consensus['records']}
    groups: dict[str, dict[str, Any]] = {}
    for sample in batch['samples']:
        group = groups.setdefault(sample['group_id'], {
            'group_id': sample['group_id'],
            'stratum': sample['stratum'],
            'samples': [],
            'high_consensus': 0,
        })
        group['samples'].append(sample['sample_id'])
        if records[sample['sample_id']]['status'] == 'high_consensus':
            group['high_consensus'] += 1
    return groups


def _allocate_groups(groups: dict[str, dict[str, Any]], pilot_ids: set[str],
                     seed: int) -> dict[str, str]:
    """按分层把分组分配到 train／dev／test；含试点样本的组不进 test"""
    by_stratum: dict[str, list[dict[str, Any]]] = {}
    for group in groups.values():
        by_stratum.setdefault(group['stratum'], []).append(group)
    assignment: dict[str, str] = {}
    for stratum in STRATA:
        members = sorted(by_stratum.get(stratum, []), key=lambda item: item['group_id'])
        random.Random(f'{seed}:split:{stratum}').shuffle(members)
        total = sum(len(group['samples']) for group in members)
        target = {name: total * ratio for name, ratio in SPLIT_RATIOS.items()}
        filled = dict.fromkeys(SPLITS, 0)
        for group in members:
            allowed = ('train', 'dev') if set(group['samples']) & pilot_ids else SPLITS
            name = max(allowed, key=lambda item: (target[item] - filled[item],
                                                  -SPLITS.index(item)))
            assignment[group['group_id']] = name
            filled[name] += len(group['samples'])
    return assignment


def _split_summary(samples: dict[str, dict[str, Any]], consensus: dict[str, Any],
                   members: dict[str, list[str]]) -> dict[str, dict[str, Any]]:
    records = {record['sample_id']: record for record in consensus['records']}
    summary: dict[str, dict[str, Any]] = {}
    for name in SPLITS:
        ids = sorted(members[name])
        strata = Counter(samples[sample_id]['stratum'] for sample_id in ids)
        high_consensus = Counter(samples[sample_id]['stratum'] for sample_id in ids
                                 if records[sample_id]['status'] == 'high_consensus')
        summary[name] = {
            'samples': len(ids),
            'share': _rate(len(ids), len(samples)),
            'groups': len({samples[sample_id]['group_id'] for sample_id in ids}),
            'high_consensus': sum(1 for sample_id in ids
                                  if records[sample_id]['status'] == 'high_consensus'),
            'by_stratum': {stratum: strata.get(stratum, 0) for stratum in STRATA},
            'high_consensus_by_stratum': {stratum: high_consensus.get(stratum, 0)
                                          for stratum in STRATA},
            'sample_ids': ids,
        }
    return summary


def _test_manifest(samples: dict[str, dict[str, Any]], consensus: dict[str, Any],
                   test_ids: list[str]) -> dict[str, Any]:
    """冻结测试集的可核对清单：每行样本、RGB、共识状态与色系"""
    records = {record['sample_id']: record for record in consensus['records']}
    rows = []
    for sample_id in sorted(test_ids):
        rgb = samples[sample_id]['rgb']
        record = records[sample_id]
        rows.append(f'{sample_id},{rgb[0]},{rgb[1]},{rgb[2]},'
                    f'{record["status"]},{record["family_id"] or "-"}')
    digest = hashlib.sha256(('\n'.join(rows) + '\n').encode()).hexdigest()
    return {'count': len(rows), 'sha256': digest, 'rows': rows}


def _isolation_checks(samples: dict[str, dict[str, Any]],
                      split_summary: dict[str, dict[str, Any]],
                      pilot_ids: set[str]) -> dict[str, Any]:
    owners: dict[str, set[str]] = {}
    group_owners: dict[str, set[str]] = {}
    for name in SPLITS:
        for sample_id in split_summary[name]['sample_ids']:
            owners.setdefault(sample_id, set()).add(name)
            group_owners.setdefault(samples[sample_id]['group_id'], set()).add(name)
    rgb_owners: dict[tuple[int, ...], set[str]] = {}
    for sample_id, names in owners.items():
        rgb_owners.setdefault(tuple(samples[sample_id]['rgb']), set()).update(names)
    crossed_samples = sorted(sample_id for sample_id, names in owners.items() if len(names) > 1)
    crossed_groups = sorted(group for group, names in group_owners.items() if len(names) > 1)
    crossed_rgb = sorted(rgb for rgb, names in rgb_owners.items() if len(names) > 1)
    pilot_in_test = sorted(set(split_summary['test']['sample_ids']) & pilot_ids)
    return {
        'cross_split_samples': crossed_samples,
        'cross_split_groups': crossed_groups,
        'cross_split_rgb': [list(rgb) for rgb in crossed_rgb],
        'pilot_samples_in_test': pilot_in_test,
        'isolated': not crossed_samples and not crossed_groups
        and not crossed_rgb and not pilot_in_test,
    }


def _train_labels(samples: dict[str, dict[str, Any]], consensus: dict[str, Any],
                  train_ids: list[str]) -> dict[str, Any]:
    """只导出高共识样本的主色系标签；其余状态没有训练入口"""
    records = {record['sample_id']: record for record in consensus['records']}
    labels = [{'sample_id': sample_id, 'rgb': samples[sample_id]['rgb'],
               'family_id': records[sample_id]['family_id']}
              for sample_id in sorted(train_ids)
              if records[sample_id]['status'] == 'high_consensus']
    status_counts = Counter(records[sample_id]['status'] for sample_id in train_ids)
    return {
        'labels': labels,
        'status_counts': {name: status_counts.get(name, 0) for name in CONSENSUS_STATUSES},
        'excluded_from_training': sorted(
            sample_id for sample_id in train_ids
            if records[sample_id]['status'] != 'high_consensus'),
    }


def build_split(audit: dict[str, Any], consensus: dict[str, Any], seed: int,
                created_at: str) -> dict[str, Any]:
    """按锚点组划分 train／dev／test，并生成可冻结的测试清单"""
    batch = _active_batch(audit)
    dataset = audit.get('dataset')
    pilot_ids = set(dataset.get('pilot_sample_ids') or []) if isinstance(dataset, dict) else set()
    _require(bool(pilot_ids),
             '缺少试点样本清单：dataset 为空时无法保证试点样本不进 test；'
             '请先运行 generate 刷新 dataset')
    groups = _group_members(batch, consensus)
    assignment = _allocate_groups(groups, pilot_ids, seed)
    members: dict[str, list[str]] = {name: [] for name in SPLITS}
    for group_id, name in assignment.items():
        members[name].extend(groups[group_id]['samples'])
    samples = {sample['sample_id']: sample for sample in batch['samples']}
    summary = _split_summary(samples, consensus, members)
    manifest = _test_manifest(samples, consensus, members['test'])
    return {
        'created_at': created_at,
        'batch_id': batch['batch']['batch_id'],
        'seed': seed,
        'ratios': dict(SPLIT_RATIOS),
        'group_rule': '五锚点扰动、其余样本与跨来源重复各用同一 group_id；同一组只进一个集合',
        'splits': summary,
        'train_labels': _train_labels(samples, consensus, members['train']),
        'test': {'frozen': False, 'frozen_at': None, 'count': manifest['count'],
                 'sha256': manifest['sha256'], 'rows': manifest['rows']},
        'checks': _isolation_checks(samples, summary, pilot_ids),
    }


def _require_current_consensus(audit: dict[str, Any]
                               ) -> tuple[dict[str, Any], dict[str, Any]]:
    """确认共识与冻结词表都属于活动批次，返回（批次, 共识）"""
    batch = _active_batch(audit)
    consensus = cast(dict[str, Any], audit.get('consensus'))
    _require(bool(consensus), '缺少共识结果；请先运行 consensus')
    _require(consensus.get('batch_id') == batch['batch']['batch_id'],
             '共识结果不属于当前批次；请重新运行 consensus')
    vocabulary = cast(dict[str, Any], audit.get('vocabulary'))
    _require(bool(vocabulary), '缺少冻结词表；请先运行 freeze-vocabulary')
    _require(consensus.get('vocabulary_fingerprint') == vocabulary.get('fingerprint'),
             '共识结果使用的词表与已冻结词表不同；请重新运行 consensus')
    return batch, consensus


def apply_split(audit: dict[str, Any], seed: int, created_at: str,
                freeze: bool) -> dict[str, Any]:
    """写入划分结果；冻结后只允许重建出完全相同的测试清单"""
    _, consensus = _require_current_consensus(audit)
    split = build_split(audit, consensus, seed, created_at)
    previous = audit.get('split') or {}
    frozen = bool(previous.get('test', {}).get('frozen'))
    if frozen:
        _require(previous['test']['sha256'] == split['test']['sha256'],
                 '测试集已冻结且划分结果变化；请另建未参与开发的测试批次')
        split['test']['frozen'] = True
        split['test']['frozen_at'] = previous['test'].get('frozen_at')
    if freeze:
        _require(not frozen, '测试集已冻结；冻结只执行一次')
        _require(split['checks']['isolated'], '划分未通过隔离检查，拒绝冻结')
        _require(split['test']['count'] > 0,
                 '测试集为空，拒绝冻结；请先扩量出非试点样本')
        split['test']['frozen'] = True
        split['test']['frozen_at'] = created_at
    audit['split'] = split
    return split


def _split_members(split: dict[str, Any]) -> dict[str, list[str]]:
    return {name: list(split['splits'][name]['sample_ids']) for name in SPLITS}


def rebuild_split_from_previous(audit: dict[str, Any], source_batch_id: str,
                                seed: int, created_at: str,
                                freeze: bool) -> dict[str, Any]:
    """把旧 test 整体降级为 dev，新批次新增行进 test；新 test 只含新增行"""
    previous = cast(dict[str, Any], audit.get('split'))
    _require(bool(previous),
             '缺少既有划分；请先完成旧批次的 60/20/20 划分并冻结 test')
    _require(previous.get('mode') != 'rebuild',
             '该划分已按重建模式生成，不能重复降级')
    _require(previous.get('batch_id') == source_batch_id,
             f'现有划分不属于 {source_batch_id}；不能按该批次重建')
    _require(bool(previous.get('test', {}).get('frozen')),
             '旧划分的 test 尚未冻结，不能降级')
    source = audit['batches'].get(source_batch_id)
    _require(source is not None, f'来源批次不存在: {source_batch_id}')
    batch, consensus = _require_current_consensus(audit)
    samples = {sample['sample_id']: sample for sample in batch['samples']}
    source_ids = {sample['sample_id'] for sample in source['samples']}
    missing = sorted(source_ids - set(samples))
    _require(not missing,
             f'旧批次有 {len(missing)} 个样本不在活动批次: {missing[:10]}')
    pilot_ids = set((audit.get('dataset') or {}).get('pilot_sample_ids') or [])
    _require(bool(pilot_ids),
             '缺少试点样本清单：dataset 为空时无法保证试点样本不进 test；'
             '请先运行 generate 刷新 dataset')
    old_members = {name: set(previous['splits'][name]['sample_ids']) for name in SPLITS}
    members: dict[str, list[str]] = {name: [] for name in SPLITS}
    for sample_id in samples:
        if sample_id in old_members['train']:
            members['train'].append(sample_id)
        elif sample_id in old_members['dev'] or sample_id in old_members['test']:
            members['dev'].append(sample_id)
        else:
            members['test'].append(sample_id)
    for name in SPLITS:
        members[name].sort()
    summary = _split_summary(samples, consensus, members)
    manifest = _test_manifest(samples, consensus, members['test'])
    records = {record['sample_id']: record for record in consensus['records']}
    downgraded = sorted(old_members['test'])
    split: dict[str, Any] = {
        'created_at': created_at,
        'batch_id': batch['batch']['batch_id'],
        'seed': seed,
        'mode': 'rebuild',
        'ratios': {},
        'group_rule': ('旧批次 train／dev 原地保留，旧 test 整体降级为 dev；'
                       '新批次新增行全部进 test；同一组只进一个集合'),
        'splits': summary,
        'train_labels': _train_labels(samples, consensus, members['train']),
        'test': {'frozen': False, 'frozen_at': None, 'count': manifest['count'],
                 'sha256': manifest['sha256'], 'rows': manifest['rows']},
        'checks': _isolation_checks(samples, summary, pilot_ids),
        'rebuilt_from': {
            'batch_id': source_batch_id,
            'test_sha256': previous['test']['sha256'],
            'test_count': previous['test']['count'],
            'test_frozen_at': previous['test'].get('frozen_at'),
        },
        'downgraded': {
            'sample_ids': downgraded,
            'high_consensus': [sample_id for sample_id in downgraded
                               if records[sample_id]['status'] == 'high_consensus'],
            'promoted_to_train': None,
        },
    }
    if freeze:
        _require(split['checks']['isolated'], '划分未通过隔离检查，拒绝冻结')
        _require(split['test']['count'] > 0,
                 '测试集为空，拒绝冻结；请先扩量出新增样本')
        split['test']['frozen'] = True
        split['test']['frozen_at'] = created_at
    audit['split'] = split
    _record_history(audit, 'split_rebuild', created_at,
                    batch_id=split['batch_id'], rebuilt_from=source_batch_id,
                    old_test_sha256=split['rebuilt_from']['test_sha256'],
                    test_sha256=split['test']['sha256'],
                    test_count=split['test']['count'], freeze=freeze)
    return split


def promote_downgraded(audit: dict[str, Any], created_at: str) -> dict[str, Any]:
    """把降级行里的高共识样本从 dev 移入 train；test 清单与冻结值必须不变"""
    split = cast(dict[str, Any], audit.get('split'))
    _require(bool(split), '缺少划分结果；请先运行 split')
    downgraded = cast(dict[str, Any], split.get('downgraded'))
    _require(bool(downgraded),
             '当前划分没有降级记录；请先用 split --carry-from 重建划分')
    _require(bool(split.get('test', {}).get('frozen')),
             '新 test 尚未冻结，不能晋升降级行')
    _require(downgraded.get('promoted_to_train') is None,
             '降级行已经晋升过，不能重复操作')
    batch, consensus = _require_current_consensus(audit)
    samples = {sample['sample_id']: sample for sample in batch['samples']}
    members = _split_members(split)
    promoted = sorted(set(downgraded['high_consensus']))
    dev_ids = set(members['dev'])
    misplaced = sorted(set(promoted) - dev_ids)
    _require(not misplaced,
             f'{len(misplaced)} 条降级高共识行不在 dev: {misplaced[:10]}')
    members['train'] = sorted(set(members['train']) | set(promoted))
    members['dev'] = sorted(dev_ids - set(promoted))
    summary = _split_summary(samples, consensus, members)
    manifest = _test_manifest(samples, consensus, members['test'])
    _require(manifest['sha256'] == split['test']['sha256'],
             '晋升改变了 test 清单；拒绝写回')
    pilot_ids = set((audit.get('dataset') or {}).get('pilot_sample_ids') or [])
    split['splits'] = summary
    split['train_labels'] = _train_labels(samples, consensus, members['train'])
    split['test'] = {**split['test'], 'count': manifest['count'],
                     'sha256': manifest['sha256'], 'rows': manifest['rows']}
    split['checks'] = _isolation_checks(samples, summary, pilot_ids)
    downgraded['promoted_to_train'] = promoted
    _record_history(audit, 'split_promote', created_at, promoted=len(promoted),
                    test_sha256=split['test']['sha256'])
    return split


def freeze_acceptance(audit: dict[str, Any], table: dict[str, Any],
                      confirmed_at: str, replace: bool = False) -> dict[str, Any]:
    """冻结最低分层支持数、阈值候选网格与验收数值；只允许开发者给定的取值"""
    previous = audit.get('acceptance')
    _require(not previous or replace,
             '验收数值已冻结；变更口径须显式替换，并在交付说明中写明')
    sections = ('min_support', 'threshold_grid', 'acceptance')
    _require(set(table) >= set(sections), f'验收文件缺少字段: {sorted(set(sections) - set(table))}')
    payload = {section: table[section] for section in sections}
    for section, values in payload.items():
        _require(isinstance(values, dict) and bool(values), f'{section} 必须是非空对象')
    record: dict[str, Any] = {
        'confirmed_by': str(table.get('confirmed_by', 'developer')),
        'confirmed_at': confirmed_at,
        **payload,
    }
    if previous:
        record['replaced_fingerprint'] = previous.get('fingerprint')
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    record['fingerprint'] = hashlib.sha256(text.encode()).hexdigest()
    audit['acceptance'] = record
    return record


def _refresh_dataset(audit: dict[str, Any]) -> dict[str, Any]:
    """汇总批次角色、试点样本与样本指纹，供划分与报告引用"""
    pilot_batch_id = audit.get('pilot_batch_id')
    _require(isinstance(pilot_batch_id, str) and pilot_batch_id in audit['batches'],
             '审计数据缺少试点批次编号')
    pilot_ids = [sample['sample_id']
                 for sample in audit['batches'][pilot_batch_id]['samples']]
    batch = _active_batch(audit)
    rows = [f'{sample["sample_id"]},{sample["rgb"][0]},{sample["rgb"][1]},'
            f'{sample["rgb"][2]}'
            for sample in sorted(batch['samples'], key=lambda item: item['sample_id'])]
    known_pilot = set(pilot_ids)
    dataset = {
        'pilot_batch_id': pilot_batch_id,
        'active_batch_id': audit['active_batch_id'],
        'batches': [{'batch_id': batch_id, 'samples': len(payload['samples']),
                     'created_at': payload['batch']['created_at'],
                     'role': 'pilot' if batch_id == pilot_batch_id else 'expansion'}
                    for batch_id, payload in audit['batches'].items()],
        'pilot_sample_ids': pilot_ids,
        'pilot_sample_count': len(pilot_ids),
        'expansion_sample_count': sum(1 for sample in batch['samples']
                                      if sample['sample_id'] not in known_pilot),
        'sample_count': len(batch['samples']),
        'sample_sha256': hashlib.sha256(('\n'.join(rows) + '\n').encode()).hexdigest(),
    }
    audit['dataset'] = dataset
    return dataset


def _parse_quotas(text: str) -> dict[str, int]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f'--quotas-json 不是合法 JSON: {error}') from error
    if not isinstance(payload, dict):
        raise TypeError('--quotas-json 必须是 JSON 对象')
    unknown = sorted(set(payload) - set(STRATUM_QUOTAS))
    _require(not unknown, f'配额出现未知分层: {unknown}')
    quotas: dict[str, int] = {}
    for stratum in STRATA:
        value = payload.get(stratum, STRATUM_QUOTAS[stratum])
        _require(isinstance(value, int) and not isinstance(value, bool) and value > 0,
                 f'配额必须是正整数: {stratum}={value!r}')
        quotas[stratum] = value
    return quotas


def carry_over_answers(audit: dict[str, Any], target: dict[str, Any],
                       source_batch_id: str, at: str) -> int:
    """把上一批次的同 RGB 样本回答并入新批次，避免重复标注同一颜色"""
    _require(source_batch_id in audit['batches'], f'来源批次不存在: {source_batch_id}')
    _require(source_batch_id != target['batch']['batch_id'],
             '继承来源不能是本批次自己')
    source = audit['batches'][source_batch_id]
    target_ids = {sample['sample_id'] for sample in target['samples']}
    answers = [dict(answer) for answer in source['answers']
               if answer['sample_id'] in target_ids]
    runs = [dict(run, carried_from_batch=source_batch_id) for run in source['runs']]
    target['answers'].extend(answers)
    target['runs'].extend(runs)
    target['history'].append({'action': 'carry_answers', 'at': at,
                              'source_batch_id': source_batch_id,
                              'answers': len(answers), 'runs': len(runs)})
    return len(answers)


def _strata_support(samples: list[dict[str, Any]],
                    quotas: dict[str, int]) -> dict[str, Any]:
    support: dict[str, Any] = {}
    for stratum in STRATA:
        primary = [sample for sample in samples if sample['stratum'] == stratum]
        members = [sample for sample in samples if stratum in sample['strata']]
        support[stratum] = {
            'quota': quotas[stratum],
            'generated': len(primary),
            'members': len(members),
        }
    return support


def _rejected_summary(rejected: list[dict[str, Any]]) -> dict[str, Any]:
    by_reason = Counter(item['reason'] for item in rejected)
    by_stratum = Counter(item['stratum'] for item in rejected)
    return {
        'total': len(rejected),
        'by_reason': dict(sorted(by_reason.items())),
        'by_stratum': dict(sorted(by_stratum.items())),
        'records': rejected,
    }


def _proxy_record(model: _BaselineModel, sample: dict[str, Any]) -> dict[str, Any]:
    rgb = (int(sample['rgb'][0]), int(sample['rgb'][1]), int(sample['rgb'][2]))
    return {
        'sample_id': sample['sample_id'],
        'rgb': list(rgb),
        'hex': sample['hex'],
        'stratum': sample['stratum'],
        'strata': sample['strata'],
        'group_id': sample['group_id'],
        'output': model.classify(rgb),
        'evidence': model.evidence(rgb),
    }


def _registered_report(model: _BaselineModel, entry: dict[str, Any]
                       ) -> dict[str, Any]:
    rgb = (int(entry['rgb'][0]), int(entry['rgb'][1]), int(entry['rgb'][2]))
    return {
        'anchor_id': entry['anchor_id'],
        'rgb': list(rgb),
        'hex': entry['hex'],
        'output': model.classify(rgb),
        'evidence': model.evidence(rgb),
    }


def _achromatic_axis(model: _BaselineModel) -> list[dict[str, Any]]:
    samples: list[dict[str, Any]] = []
    for value in range(256):
        output = model.classify((value, value, value))
        samples.append({
            'v': value,
            'hex': _hex((value, value, value)),
            'family_id': output['family_id'],
            'secondary_family_id': output['secondary_family_id'],
            'tone_id': output['tone_id'],
            'hue_modifier_id': output['hue_modifier_id'],
            'confidence': output['confidence'],
            'technical_hue_id': output['technical_hue_id'],
        })
    return samples


def _flip_neighbors(model: _BaselineModel, rgb: tuple[int, int, int],
                    center: dict[str, Any]) -> list[dict[str, Any]]:
    """锚点 ±1 邻域（裁剪到 0~255 后去重）的输出记录"""
    center_name = _full_name_id(center)
    neighbors: list[dict[str, Any]] = []
    seen: set[tuple[int, int, int]] = set()
    for offsets in product(NEIGHBOR_OFFSETS, repeat=3):
        neighbor = (
            min(255, max(0, rgb[0] + offsets[0])),
            min(255, max(0, rgb[1] + offsets[1])),
            min(255, max(0, rgb[2] + offsets[2])),
        )
        if neighbor in seen:
            continue
        seen.add(neighbor)
        output = model.classify(neighbor)
        neighbors.append({
            'rgb': list(neighbor),
            'hex': _hex(neighbor),
            'family_id': output['family_id'],
            'tone_id': output['tone_id'],
            'hue_modifier_id': output['hue_modifier_id'],
            'full_name_id': _full_name_id(output),
            'family_matches_center': output['family_id'] == center['family_id'],
            'full_name_matches_center': _full_name_id(output) == center_name,
        })
    return neighbors


def _flip_anchor(model: _BaselineModel, anchor_id: str,
                 rgb: tuple[int, int, int], source: str) -> dict[str, Any]:
    center = model.classify(rgb)
    neighbors = _flip_neighbors(model, rgb, center)
    comparisons = [item for item in neighbors if tuple(item['rgb']) != rgb]
    family_flips = sum(1 for item in comparisons if not item['family_matches_center'])
    name_flips = sum(1 for item in comparisons if not item['full_name_matches_center'])
    count = len(comparisons)
    return {
        'anchor_id': anchor_id,
        'source': source,
        'rgb': list(rgb),
        'hex': _hex(rgb),
        'center': center,
        'center_full_name_id': _full_name_id(center),
        'neighbor_count': len(neighbors),
        'comparison_count': count,
        'family_flips': family_flips,
        'full_name_flips': name_flips,
        'family_flip_share': _round6(family_flips / count) if count else None,
        'full_name_flip_share': _round6(name_flips / count) if count else None,
        'neighbors': neighbors,
    }


def _flip_summary(anchors: list[dict[str, Any]]) -> dict[str, Any]:
    total = sum(item['comparison_count'] for item in anchors)
    family_total = sum(item['family_flips'] for item in anchors)
    name_total = sum(item['full_name_flips'] for item in anchors)
    return {
        'comparison_count': total,
        'family_flips': family_total,
        'full_name_flips': name_total,
        'family_flip_share': _round6(family_total / total) if total else None,
        'full_name_flip_share': _round6(name_total / total) if total else None,
    }


def _flip_audit(
        model: _BaselineModel,
        batch_anchors: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
) -> dict[str, Any]:
    anchors = [_flip_anchor(model, f'anchor:{anchor_id}', rgb, 'registered')
               for anchor_id, rgb in REGISTERED_SAMPLES]
    for entry in batch_anchors:
        rgb = (int(entry['rgb'][0]), int(entry['rgb'][1]), int(entry['rgb'][2]))
        anchors.append(_flip_anchor(model, str(entry['anchor_id']), rgb, 'batch'))
    return {
        'definition': ('以锚点自身输出为基准，统计 ±1 邻域内 family 或完整名称不同的比例；'
                       '分母不含锚点自身。该比例只表示稳定性，不折算为准确率。'),
        'anchors': anchors,
        'summary': _flip_summary(anchors),
        'summary_by_source': {
            source: _flip_summary([anchor for anchor in anchors
                                   if anchor['source'] == source])
            for source in ('registered', 'batch')
        },
    }


def _baseline_summary(proxy: list[dict[str, Any]]) -> dict[str, Any]:
    family_counts = Counter(item['output']['family_id'] or 'uncertain'
                            for item in proxy)
    tone_counts = Counter(item['output']['tone_id'] or 'none' for item in proxy)
    modifier_counts = Counter(item['output']['hue_modifier_id'] or 'none'
                              for item in proxy)
    secondary_counts = Counter(item['output']['secondary_family_id'] or 'none'
                               for item in proxy)
    by_stratum = {
        stratum: dict(sorted(Counter(
            item['output']['family_id'] or 'uncertain' for item in proxy
            if item['stratum'] == stratum).items()))
        for stratum in STRATA
    }
    achromatic_inputs = [item for item in proxy
                         if item['rgb'][0] == item['rgb'][1] == item['rgb'][2]]
    return {
        'family_counts': dict(sorted(family_counts.items())),
        'tone_counts': dict(sorted(tone_counts.items())),
        'hue_modifier_counts': dict(sorted(modifier_counts.items())),
        'secondary_family_counts': dict(sorted(secondary_counts.items())),
        'family_counts_by_stratum': by_stratum,
        'achromatic_input_count': len(achromatic_inputs),
        'achromatic_input_chromatic_family_count': sum(
            1 for item in achromatic_inputs
            if item['output']['family_id'] is not None
            and item['output']['family_id'] not in ACHROMATIC_FAMILIES),
    }


def _model_report(model: _BaselineModel, audit: dict[str, Any],
                  registered: list[dict[str, Any]]) -> dict[str, Any]:
    recorded = audit.get('model', {})
    current_sha = _text_sha256(MODEL_PATH)
    recorded_outputs = {entry['anchor_id']: entry['output']
                        for entry in audit.get('registered_baseline', [])}
    mismatches = [entry['anchor_id'] for entry in registered
                  if recorded_outputs.get(entry['anchor_id']) != entry['output']]
    return {
        'path': _relative(MODEL_PATH),
        'version': model.version,
        'sha256': current_sha,
        'schema_version': model.schema_version,
        'structure': model.structure,
        'k': model.k,
        'knn_eps': model.eps,
        'status_thresholds': model.thresholds,
        'low_chroma': model.low_chroma,
        'train_samples': model.train_samples,
        'generation_version': recorded.get('version'),
        'generation_sha256': recorded.get('sha256'),
        'matches_generation': recorded.get('sha256') == current_sha,
        'registered_mismatches': mismatches,
    }


def _report_notes() -> list[str]:
    return [
        ('本报告记录当前模型在审计样本上的输出、近邻证据与稳定性；'
         '代理准确率不在本报告中计算，代理标签的共识状态与使用范围见审计数据。'),
        ('近邻证据 nearest_distance、window_distance、effective_samples 只描述'
         '当前 k 个近邻的分布，不解释为感知差异单位。'),
        ('严格无彩轴统计按 (v,v,v) 逐个取值；报告的 family_id 必须只含'
         'black／white／gray 或为空，出现其他色系即表示模型违反无彩硬约束。'),
        ('报告字段 secondary_family_id 与 confidence 沿用旧结构：确定输出不写'
         '次色系，confidence 取主色系首位权重份额，两者都不是新契约字段。'),
        ('联系表回读只能证明发送前 PNG 的色块像素正确，不能证明外部服务未缩放、'
         '压缩或重编码。'),
        ('output/color_name_audit/ 为临时素材目录，不进入版本库；'
         '审计真源是 boundary_audit.json。'),
    ]


def build_report(audit: dict[str, Any], model: _BaselineModel,
                 generated_at: str) -> dict[str, Any]:
    """由审计真源生成基线、无彩轴与翻转稳定性报告"""
    samples = audit['samples']
    proxy = [_proxy_record(model, sample) for sample in samples]
    registered = [_registered_report(model, entry)
                  for entry in audit.get('registered_baseline', [])]
    axis = _achromatic_axis(model)
    quotas = audit['batch']['quotas']
    return {
        'version': AUDIT_VERSION,
        'generated_at': generated_at,
        'batch': audit['batch'],
        'model': _model_report(model, audit, registered),
        'contact_sheets': audit.get('sheets', {}),
        'strata_support': _strata_support(samples, quotas),
        'rejected': _rejected_summary(audit.get('rejected', [])),
        'registered_samples': registered,
        'proxy_samples': proxy,
        'baseline_summary': _baseline_summary(proxy),
        'achromatic_axis': {
            'count': len(axis),
            'non_achromatic_family_count': sum(
                1 for item in axis
                if item['family_id'] is not None
                and item['family_id'] not in ACHROMATIC_FAMILIES),
            'samples': axis,
        },
        'flip_audit': _flip_audit(model, audit.get('stability_anchors', [])),
        'responses': _answer_stats(audit, samples),
        'notes': _report_notes(),
    }


def _protocol_section(batch: dict[str, Any]) -> dict[str, Any]:
    """记录协议、提示词与每次运行的标注来源，便于追溯回答是怎么产生的"""
    runs = [{'track': run['track'],
             'round': run['round'],
             'model_id': run['model_id'],
             'prompt_version': run['prompt_version'],
             'run_params': run['run_params'],
             'source_file': run['source_file'],
             'source_sha256': run['source_sha256'],
             'valid': run['valid'],
             'invalid': run['invalid'],
             'carried_from_batch': run.get('carried_from_batch')}
            for run in batch['runs']]
    return {
        'protocol_version': batch['batch']['protocol_version'],
        'prompt_version': batch['batch']['prompt_version'],
        'tracks': list(TRACKS),
        'rounds_per_track': ROUNDS_PER_TRACK,
        'prompts': batch['prompts'],
        'runs': runs,
    }


def _vocabulary_section(vocabulary: dict[str, Any] | None) -> dict[str, Any] | None:
    if vocabulary is None:
        return None
    families = Counter(vocabulary['entries'].values())
    return {
        'version': vocabulary['version'],
        'confirmed_by': vocabulary['confirmed_by'],
        'confirmed_at': vocabulary['confirmed_at'],
        'fingerprint': vocabulary['fingerprint'],
        'families': vocabulary['families'],
        'entry_count': len(vocabulary['entries']),
        'disputed_count': len(vocabulary['disputed']),
        'by_family': dict(sorted(families.items())),
        'entries': vocabulary['entries'],
        'excluded': vocabulary['excluded'],
        'disputed': vocabulary['disputed'],
        'rationale': vocabulary.get('rationale', {}),
        'rules': vocabulary.get('rules', []),
        'evidence': vocabulary.get('evidence', {}),
    }


def _split_section(split: dict[str, Any] | None) -> dict[str, Any] | None:
    if split is None:
        return None
    splits = {name: {key: value for key, value in split['splits'][name].items()
                     if key != 'sample_ids'}
              for name in SPLITS}
    return {
        'batch_id': split['batch_id'],
        'created_at': split['created_at'],
        'seed': split['seed'],
        'ratios': split['ratios'],
        'group_rule': split['group_rule'],
        'splits': splits,
        'train_label_count': len(split['train_labels']['labels']),
        'train_excluded_count': len(split['train_labels']['excluded_from_training']),
        'test': {key: value for key, value in split['test'].items() if key != 'rows'},
        'checks': split['checks'],
    }


def _full_report_notes() -> list[str]:
    return [
        ('代理回答来自单模型六次独立上下文；高共识只证明该模型在本协议下自一致，'
         '不证明真人一致或普遍正确。'),
        ('跨轮次稳定率的分母是全部样本（缺答、无效行与词表未覆盖都计入不稳定）；'
         '跨轨一致率只在两轨都取到严格多数的样本上计算，可比样本数随统计一并给出。'),
        '只有 high_consensus 生成主色系训练标签；disputed 与 insufficient 只保留标签分布。',
        '测试集冻结后划分必须逐字节可复现；样本、标签或哈希任何变化都要求另建测试批次。',
    ]


def build_full_report(audit: dict[str, Any], model: _BaselineModel,
                      generated_at: str) -> dict[str, Any]:
    """在基线报告之上补协议、词表、共识统计与划分摘要"""
    batch = _active_batch(audit)
    report = build_report(batch, model, generated_at)
    consensus = audit.get('consensus')
    report['schema_version'] = AUDIT_VERSION
    report['protocol'] = _protocol_section(batch)
    report['dataset'] = audit.get('dataset')
    report['vocabulary'] = _vocabulary_section(audit.get('vocabulary'))
    report['acceptance'] = audit.get('acceptance')
    report['consensus'] = ({key: value for key, value in consensus.items()
                            if key != 'records'} if consensus else None)
    report['split'] = _split_section(audit.get('split'))
    report['notes'] = _report_notes() + _full_report_notes()
    return report


def _parse_run_params(text: str) -> dict[str, Any]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f'--run-params 不是合法 JSON: {error}') from error
    if not isinstance(payload, dict):
        raise TypeError('--run-params 必须是 JSON 对象')
    return payload


def _keep_previous_answers(payload: dict[str, Any],
                           previous: dict[str, Any]) -> None:
    """同批次重建时样本集合必须一致，回答与历史按样本编号保留"""
    previous_ids = {sample['sample_id'] for sample in previous['samples']}
    current_ids = {sample['sample_id'] for sample in payload['samples']}
    _require(previous_ids == current_ids, '同种子重建的样本清单不一致')
    payload['answers'] = [answer for answer in previous.get('answers', [])
                          if answer['sample_id'] in current_ids]
    payload['runs'] = list(previous.get('runs', []))
    payload['history'] = list(previous.get('history', [])) + payload['history']


def _print_batch_summary(payload: dict[str, Any]) -> None:
    rejected = Counter(item['reason'] for item in payload['rejected'])
    print(f'批次 {payload["batch"]["batch_id"]}: 样本 {len(payload["samples"])} 条，'
          f'稳定性锚点 {len(payload["stability_anchors"])} 个，'
          f'拒绝记录 {len(payload["rejected"])} 条（{dict(rejected)}）')
    for round_key, sheet in payload['sheets']['visual'].items():
        tiles_ok = all(tile['ok'] for tile in sheet['tiles'])
        print(f'联系表 visual 第 {round_key} 轮: {sheet["patches"]} 块，'
              f'切片 {len(sheet["tiles"])} 张回读'
              f' {"通过" if tiles_ok else "失败"}，sha256={sheet["sha256"][:12]}')
    for entry in payload['registered_baseline']:
        output = entry['output']
        print(f'五样本 {entry["anchor_id"]}: {output["family_id"]}/{output["tone_id"]}'
              f' conf={output["confidence"]}')


def _cmd_generate(args: argparse.Namespace) -> None:
    batch_id = args.batch_id or f'pilot-seed{args.seed}'
    created_at = args.created_at or _now()
    audit_path = Path(args.audit_path)
    audit = _load_audit(audit_path) if audit_path.exists() else _empty_audit()
    quotas = _parse_quotas(args.quotas_json) if args.quotas_json else dict(STRATUM_QUOTAS)
    previous = audit['batches'].get(batch_id)
    if previous is not None:
        _require(previous['batch']['seed'] == args.seed,
                 '同一批次不能更换种子；请新建批次')
        _require(previous['batch']['quotas'] == quotas,
                 '同一批次不能改变配额；扩量请用新的 --batch-id')
        _require(previous['batch']['prompt_version'] == args.prompt_version,
                 '同一批次不能更换提示词版本；扩量请用新的 --batch-id')
    payload = _build_payload(batch_id, args.seed, created_at, quotas, args.prompt_version)
    if previous is not None:
        _keep_previous_answers(payload, previous)
    audit['batches'][batch_id] = payload
    audit['active_batch_id'] = batch_id
    audit['pilot_batch_id'] = audit['pilot_batch_id'] or batch_id
    _write_batch_materials(payload)
    if args.carry_answers_from:
        carried = carry_over_answers(audit, payload, args.carry_answers_from, created_at)
        print(f'从 {args.carry_answers_from} 继承 {carried} 条回答')
    _refresh_dataset(audit)
    _record_history(audit, 'generate', created_at, batch_id=batch_id,
                    samples=len(payload['samples']), quotas=quotas)
    _write_json(audit_path, audit)
    _print_batch_summary(payload)
    print(f'审计数据已写入 {audit_path}')


def _cmd_import(args: argparse.Namespace) -> None:
    audit_path = Path(args.audit_path)
    _require(audit_path.is_file(), f'审计数据不存在: {audit_path}；请先运行 generate')
    audit = _load_audit(audit_path)
    batch = audit['batches'].get(args.batch_id) if args.batch_id else _active_batch(audit)
    _require(batch is not None, f'批次不存在: {args.batch_id}')
    _require(args.prompt_version == str(batch['batch']['prompt_version']),
             f'批次提示词版本为 {batch["batch"]["prompt_version"]}，'
             f'与 --prompt-version {args.prompt_version} 不一致')
    run = import_responses(
        batch,
        track=args.track,
        round_index=args.round_index,
        source_path=Path(args.file),
        model_id=args.model_id,
        prompt_version=args.prompt_version,
        run_params=_parse_run_params(args.run_params),
        imported_at=_now(),
        replace=args.replace,
    )
    _record_history(audit, 'import', run['imported_at'],
                    batch_id=batch['batch']['batch_id'], track=args.track,
                    round=args.round_index, valid=run['valid'], invalid=run['invalid'],
                    source_sha256=run['source_sha256'])
    _write_json(audit_path, audit)
    print(f'已导入 {args.track} 第 {args.round_index} 轮: '
          f'{run["line_count"]} 行，有效 {run["valid"]}，无效 {run["invalid"]}')


def _cmd_import_review(args: argparse.Namespace) -> None:
    audit_path = Path(args.audit_path)
    _require(audit_path.is_file(), f'审计数据不存在: {audit_path}；请先运行 generate')
    audit = _load_audit(audit_path)
    entry = import_review(
        audit,
        review_id=args.review_id,
        set_path=Path(args.set_path),
        answers_dir=Path(args.answers_dir),
        summary_path=Path(args.summary_path),
        model_id=args.model_id,
        run_params=_parse_run_params(args.run_params),
        imported_at=_now(),
    )
    _write_json(audit_path, audit)
    print(f'复核 {entry["review_id"]} 已存档: 样本 {len(entry["sample_ids"])}，'
          f'回答记录 {len(entry["answers"])}，文件 {len(entry["runs"])}')


def _cmd_propose_vocabulary(args: argparse.Namespace) -> None:
    audit_path = Path(args.audit_path)
    _require(audit_path.is_file(), f'审计数据不存在: {audit_path}；请先运行 generate')
    audit = _load_audit(audit_path)
    table = propose_vocabulary(_active_batch(audit), args.vocabulary_version)
    _write_json(Path(args.out), table)
    print(f'词表草稿: entries {len(table["entries"])}，excluded {len(table["excluded"])}，'
          f'disputed {len(table["disputed"])}，unmapped {len(table["unmapped"])}')
    if table['unmapped']:
        print('未归类原始回答: ' + json.dumps(table['unmapped'], ensure_ascii=False))
    print(f'草稿已写入 {args.out}；确认后运行 freeze-vocabulary')


def _cmd_freeze_vocabulary(args: argparse.Namespace) -> None:
    audit_path = Path(args.audit_path)
    _require(audit_path.is_file(), f'审计数据不存在: {audit_path}；请先运行 generate')
    audit = _load_audit(audit_path)
    table = _load_json(Path(args.file))
    vocabulary = freeze_vocabulary(audit, table, _now())
    _refresh_dataset(audit)
    _record_history(audit, 'freeze_vocabulary', vocabulary['confirmed_at'],
                    version=vocabulary['version'],
                    fingerprint=vocabulary['fingerprint'],
                    entries=len(vocabulary['entries']))
    _write_json(audit_path, audit)
    print(f'词表已冻结: version {vocabulary["version"]}，'
          f'entries {len(vocabulary["entries"])}，指纹 {vocabulary["fingerprint"][:12]}')


def _cmd_freeze_acceptance(args: argparse.Namespace) -> None:
    audit_path = Path(args.audit_path)
    _require(audit_path.is_file(), f'审计数据不存在: {audit_path}；请先运行 generate')
    audit = _load_audit(audit_path)
    record = freeze_acceptance(audit, _load_json(Path(args.file)), _now(),
                               replace=args.replace)
    _record_history(audit, 'freeze_acceptance', record['confirmed_at'],
                    fingerprint=record['fingerprint'],
                    replaced_fingerprint=record.get('replaced_fingerprint'))
    _write_json(audit_path, audit)
    print(f'验收数值已冻结: 指纹 {record["fingerprint"][:12]}')


def _cmd_consensus(args: argparse.Namespace) -> None:
    audit_path = Path(args.audit_path)
    _require(audit_path.is_file(), f'审计数据不存在: {audit_path}；请先运行 generate')
    audit = _load_audit(audit_path)
    vocabulary = cast(dict[str, Any], audit.get('vocabulary'))
    _require(bool(vocabulary), '缺少冻结词表；请先运行 freeze-vocabulary')
    audit['consensus'] = evaluate_consensus(_active_batch(audit), vocabulary, _now())
    totals = audit['consensus']['totals']
    _record_history(audit, 'consensus', audit['consensus']['evaluated_at'],
                    batch_id=audit['consensus']['batch_id'],
                    high_consensus=totals['status_counts']['high_consensus'])
    _write_json(audit_path, audit)
    print(f'共识: 样本 {totals["samples"]}，high_consensus '
          f'{totals["status_counts"]["high_consensus"]}（{totals["high_consensus_rate"]}），'
          f'disputed {totals["status_counts"]["disputed"]}，'
          f'insufficient {totals["status_counts"]["insufficient"]}')
    print(f'跨轨一致 {totals["cross_track_agreement"]["rate"]}，'
          f'跨轮稳定 visual {totals["round_stability"]["visual"]["rate"]}'
          f'／numeric {totals["round_stability"]["numeric"]["rate"]}')


def _cmd_split(args: argparse.Namespace) -> None:
    audit_path = Path(args.audit_path)
    _require(audit_path.is_file(), f'审计数据不存在: {audit_path}；请先运行 generate')
    audit = _load_audit(audit_path)
    _refresh_dataset(audit)
    _require(not (args.carry_from and args.promote_downgraded),
             '--carry-from 与 --promote-downgraded 不能同时使用')
    _require(not args.carry_from or args.freeze,
             '--carry-from 需要同时使用 --freeze：重建后的新 test 必须冻结')
    if args.carry_from:
        split = rebuild_split_from_previous(
            audit, args.carry_from, args.seed, _now(), args.freeze)
        print(f'降级来源 {split["rebuilt_from"]["batch_id"]}: '
              f'旧 test {split["rebuilt_from"]["test_count"]} 行，'
              f'sha256={split["rebuilt_from"]["test_sha256"][:12]}')
        print(f'降级行 {len(split["downgraded"]["sample_ids"])} 行，'
              f'其中高共识 {len(split["downgraded"]["high_consensus"])} 行')
    elif args.promote_downgraded:
        split = promote_downgraded(audit, _now())
        print(f'并入 train: {len(split["downgraded"]["promoted_to_train"])} 行')
    else:
        split = apply_split(audit, args.seed, _now(), args.freeze)
        _record_history(audit, 'split', split['created_at'], freeze=args.freeze,
                        test_sha256=split['test']['sha256'],
                        test_count=split['test']['count'])
    _write_json(audit_path, audit)
    for name in SPLITS:
        entry = split['splits'][name]
        print(f'{name}: 样本 {entry["samples"]}，分组 {entry["groups"]}，'
              f'高共识 {entry["high_consensus"]}')
    print(f'test 清单 {split["test"]["count"]} 条，'
          f'sha256={split["test"]["sha256"][:12]}，'
          f'{"已冻结" if split["test"]["frozen"] else "未冻结"}')
    print(f'隔离检查: {"通过" if split["checks"]["isolated"] else "未通过"}')


def _cmd_report(args: argparse.Namespace) -> None:
    audit_path = Path(args.audit_path)
    _require(audit_path.is_file(), f'审计数据不存在: {audit_path}；请先运行 generate')
    audit = _load_audit(audit_path)
    model = _BaselineModel(MODEL_PATH)
    report = build_full_report(audit, model, _now())
    _write_json(Path(args.report_path), report)
    responses = report['responses']
    axis = report['achromatic_axis']
    flips = report['flip_audit']['summary']
    print(f'基线报告: 模型 {report["model"]["version"]}，'
          f'样本 {len(report["proxy_samples"])} 条，'
          f'无彩轴 {axis["count"]} 条（非无彩色系 {axis["non_achromatic_family_count"]}）')
    print(f'翻转审计: 比较 {flips["comparison_count"]} 对，'
          f'family 翻转 {flips["family_flips"]}，完整名称翻转 {flips["full_name_flips"]}')
    print(f'回答: 应回答 {responses["expected_answers"]}，'
          f'已答 {responses["answered"]}，无效率 {responses["invalid_rate"]}')
    print(f'报告已写入 {args.report_path}')


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='感知色名边界审计：采样、标注导入、共识判定、数据划分与报告')
    sub = parser.add_subparsers(dest='command', required=True)

    generate = sub.add_parser('generate', help='生成审计批次与色块联系表')
    generate.add_argument('--seed', type=int, default=DEFAULT_SEED)
    generate.add_argument('--batch-id', default=None)
    generate.add_argument('--created-at', default=None)
    generate.add_argument('--quotas-json', default=None,
                          help='分层配额 JSON；改变配额须配新的 --batch-id')
    generate.add_argument('--prompt-version', default=PROMPT_VERSION,
                          choices=(PROMPT_VERSION, PROMPT_VERSION_CLOSED))
    generate.add_argument('--carry-answers-from', default=None,
                          help='把该批次中同 RGB 样本的回答并入新批次')
    generate.add_argument('--audit-path', type=Path, default=AUDIT_PATH)
    generate.set_defaults(handler=_cmd_generate)

    import_cmd = sub.add_parser('import-responses', help='导入单轨单轮 JSONL 回答')
    import_cmd.add_argument('--track', choices=TRACKS, required=True)
    import_cmd.add_argument('--round', type=int, required=True, dest='round_index')
    import_cmd.add_argument('--file', type=Path, required=True)
    import_cmd.add_argument('--model-id', required=True)
    import_cmd.add_argument('--batch-id', default=None)
    import_cmd.add_argument('--prompt-version', default=PROMPT_VERSION)
    import_cmd.add_argument('--run-params', default='{}')
    import_cmd.add_argument('--replace', action='store_true')
    import_cmd.add_argument('--audit-path', type=Path, default=AUDIT_PATH)
    import_cmd.set_defaults(handler=_cmd_import)

    review_cmd = sub.add_parser(
        'import-review', help='存档独立复核的原始回答，不参与共识与训练')
    review_cmd.add_argument('--review-id', required=True)
    review_cmd.add_argument('--set', dest='set_path', type=Path, required=True)
    review_cmd.add_argument('--answers-dir', type=Path, required=True)
    review_cmd.add_argument('--summary', dest='summary_path', type=Path, required=True)
    review_cmd.add_argument('--model-id', required=True)
    review_cmd.add_argument('--run-params', default='{}')
    review_cmd.add_argument('--audit-path', type=Path, default=AUDIT_PATH)
    review_cmd.set_defaults(handler=_cmd_import_review)

    propose = sub.add_parser('propose-vocabulary',
                             help='由原始自由回答生成词表草稿供开发者确认')
    propose.add_argument('--out', type=Path, required=True)
    propose.add_argument('--vocabulary-version', default='1.0')
    propose.add_argument('--audit-path', type=Path, default=AUDIT_PATH)
    propose.set_defaults(handler=_cmd_propose_vocabulary)

    freeze = sub.add_parser('freeze-vocabulary', help='确认并冻结基本色系词表')
    freeze.add_argument('--file', type=Path, required=True)
    freeze.add_argument('--audit-path', type=Path, default=AUDIT_PATH)
    freeze.set_defaults(handler=_cmd_freeze_vocabulary)

    freeze_acceptance_cmd = sub.add_parser(
        'freeze-acceptance', help='冻结最低分层支持数、阈值候选网格与验收数值')
    freeze_acceptance_cmd.add_argument('--file', type=Path, required=True)
    freeze_acceptance_cmd.add_argument('--replace', action='store_true',
                                       help='显式替换已冻结的验收数值')
    freeze_acceptance_cmd.add_argument('--audit-path', type=Path, default=AUDIT_PATH)
    freeze_acceptance_cmd.set_defaults(handler=_cmd_freeze_acceptance)

    consensus = sub.add_parser('consensus', help='按冻结词表判定六轮共识')
    consensus.add_argument('--audit-path', type=Path, default=AUDIT_PATH)
    consensus.set_defaults(handler=_cmd_consensus)

    split = sub.add_parser('split', help='按锚点组划分 train／dev／test')
    split.add_argument('--seed', type=int, default=DEFAULT_SEED)
    split.add_argument('--freeze', action='store_true', help='冻结测试清单')
    split.add_argument('--carry-from', default=None,
                       help='按该旧批次的划分重建：旧 test 降级为 dev，新增行进 test；'
                            '须同时使用 --freeze')
    split.add_argument('--promote-downgraded', action='store_true',
                       help='把降级行里的高共识样本从 dev 移入 train')
    split.add_argument('--audit-path', type=Path, default=AUDIT_PATH)
    split.set_defaults(handler=_cmd_split)

    report = sub.add_parser('report', help='生成基线、共识与划分报告')
    report.add_argument('--audit-path', type=Path, default=AUDIT_PATH)
    report.add_argument('--report-path', type=Path, default=REPORT_PATH)
    report.set_defaults(handler=_cmd_report)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    args.handler(args)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())