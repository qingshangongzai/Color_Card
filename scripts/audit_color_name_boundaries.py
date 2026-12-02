"""感知色名边界审计：分层采样、色块联系表、基线输出、回答导入与报告

离线工具，只使用标准库、NumPy 与 Pillow。通过 importlib 按文件路径加载
core/color_space.py，不执行 core/__init__.py，避免把 PySide6 拉进审计流程。
审计真源为 color_data/naming/boundary_audit.json，报告写入
color_data/naming/boundary_audit_report.json，临时素材放 output/color_name_audit/。

classify 与 evidence 是 core/color_naming.py 当前模型行为的离线只读副本，
只用于记录审计基线，不参与应用运行；运行时代码变更后须同步本文件。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import random
from collections import Counter
from datetime import datetime
from itertools import product
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
NAMING_DIR = ROOT / 'color_data' / 'naming'
AUDIT_PATH = NAMING_DIR / 'boundary_audit.json'
REPORT_PATH = NAMING_DIR / 'boundary_audit_report.json'
MODEL_PATH = NAMING_DIR / 'color_name_model.json'
OUTPUT_ROOT = ROOT / 'output' / 'color_name_audit'
COLOR_SPACE_PATH = ROOT / 'core' / 'color_space.py'

AUDIT_VERSION = '1.0'
PROTOCOL_VERSION = '1.0'
PROMPT_VERSION = '1.0'
DEFAULT_SEED = 0
ROUNDS_PER_TRACK = 3
TRACKS = ('visual', 'numeric')
SAMPLE_ID_LENGTH = 8
GAMUT_EPSILON = 1e-6
MAX_ATTEMPTS_PER_SAMPLE = 200

PATCH_SIZE = 128
PATCH_GAP = 32
PATCH_COLUMNS = 6
LABEL_HEIGHT = 28
SHEET_MARGIN = 32
SHEET_BACKGROUND = (128, 128, 128)
SHEET_TEXT = (32, 32, 32)
LABEL_FONT_SIZE = 20

# 与 core/color_naming.py 的 _HUE_NAMES 保持同序，审计只读副本
TECHNICAL_HUE_NAMES = (
    'red', 'orange_red', 'yellow', 'yellow_green', 'green', 'cyan_green',
    'cyan', 'cyan_blue', 'blue', 'purple', 'magenta', 'purple_red',
)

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

# 总数由分层配额派生，扩量时只改配额表与锚点配额
TARGET_COUNT = sum(STRATUM_QUOTAS.values())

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


def _load_module(module_name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ValueError(f'无法按路径加载模块: {path}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


color_space = _load_module('_boundary_audit_color_space', COLOR_SPACE_PATH)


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
                     seen: dict[tuple[int, int, int], dict[str, Any]]
                     ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rng = random.Random(f'{seed}:five_anchor_neighborhood')
    samples: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for anchor_id, rgb in REGISTERED_SAMPLES:
        candidates = _anchor_candidates(rgb)
        rng.shuffle(candidates)
        taken = 0
        for candidate in candidates:
            if taken >= ANCHOR_QUOTA:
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
        _require(taken == ANCHOR_QUOTA,
                 f'锚点 {anchor_id} 仅取到 {taken}/{ANCHOR_QUOTA} 个扰动样本')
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


def _collect_samples(seed: int, batch_id: str
                     ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    seen: dict[tuple[int, int, int], dict[str, Any]] = {}
    samples, rejected = _collect_anchors(seed, batch_id, seen)
    for stratum in STRATA[1:]:
        quota = STRATUM_QUOTAS[stratum]
        if stratum == 'full_gamut':
            items, rejects = _collect_full_gamut(quota, seed, batch_id, seen)
        else:
            items, rejects = _collect_window(stratum, quota, seed, batch_id, seen)
        _require(len(items) == quota, f'{stratum} 生成 {len(items)} 条，未达配额 {quota}')
        samples.extend(items)
        rejected.extend(rejects)
    _require(len(samples) == TARGET_COUNT,
             f'样本总数应为 {TARGET_COUNT}，实际 {len(samples)}')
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


def _write_prompts(batch_dir: Path) -> dict[str, dict[str, str]]:
    prompts: dict[str, dict[str, str]] = {}
    for track, text in (('visual', VISUAL_PROMPT), ('numeric', NUMERIC_PROMPT)):
        path = batch_dir / f'prompt_{track}.txt'
        path.write_text(text, encoding='utf-8', newline='\n')
        prompts[track] = {'path': _relative(path), 'sha256': _file_sha256(path)}
    return prompts


def _write_materials(batch_id: str, seed: int, samples: list[dict[str, Any]],
                     output_root: Path) -> tuple[dict[str, Any], dict[str, Any],
                                                 dict[str, Any]]:
    batch_dir = Path(output_root) / batch_id
    batch_dir.mkdir(parents=True, exist_ok=True)
    prompts = _write_prompts(batch_dir)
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


def _vote(labels: list, indices: np.ndarray,
          weights: np.ndarray) -> dict[Any, float]:
    totals: dict[Any, float] = {}
    for index, weight in zip(indices, weights):
        label = labels[int(index)]
        totals[label] = totals.get(label, 0.0) + float(weight)
    total = sum(totals.values())
    return {label: value / total for label, value in totals.items()}


def _top_label(probabilities: dict[Any, float]) -> Any:
    return min(probabilities.items(),
               key=lambda item: (-item[1], '' if item[0] is None else str(item[0])))[0]


def _full_name_id(output: dict[str, Any]) -> str:
    return (f'{output["family_id"]}/{output["tone_id"]}/'
            f'{output["hue_modifier_id"] or "-"}')


class _BaselineModel:
    """当前 kNN 模型的离线只读副本，只用于记录审计基线"""

    def __init__(self, path: Path) -> None:
        payload = _load_json(path)
        _require(payload.get('model_type') == 'oklab_knn',
                 f'模型格式不支持: {payload.get("model_type")!r}')
        self.version = str(payload['version'])
        self.k = int(payload['k'])
        self.eps = float(payload['knn_eps'])
        self.secondary_margin = float(payload['secondary_margin'])
        self.allowed_tones = payload['allowed_tones']
        self.allowed_modifiers = payload['allowed_hue_modifiers']
        samples = payload['samples']
        self.oklab = np.asarray([sample['oklab'] for sample in samples],
                                dtype=np.float64)
        self.families = [str(sample['family_id']) for sample in samples]
        self.tones = [str(sample['tone_id']) for sample in samples]
        self.modifiers = [sample['hue_modifier_id'] for sample in samples]

    def _neighbors(self, rgb: tuple[int, int, int]
                   ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        lab = color_space.srgb255_to_oklab(rgb)
        distances = np.linalg.norm(self.oklab - lab, axis=1)
        nearest = np.argsort(distances, kind='stable')[:self.k]
        weights = 1.0 / (distances[nearest] + self.eps)
        return nearest, weights, distances

    def classify(self, rgb: tuple[int, int, int]) -> dict[str, Any]:
        """与 core/color_naming.classify_color_name 相同的旧六字段输出"""
        nearest, weights, _ = self._neighbors(rgb)
        family_probs = _vote(self.families, nearest, weights)
        ranked = sorted(family_probs.items(), key=lambda item: (-item[1], item[0]))
        family_id, confidence = ranked[0]
        secondary_id = None
        if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < self.secondary_margin:
            secondary_id = ranked[1][0]
        tone_id = _top_label(_vote(self.tones, nearest, weights))
        modifier_id = _top_label(_vote(self.modifiers, nearest, weights))
        if (modifier_id == family_id
                or modifier_id not in self.allowed_modifiers.get(family_id, ())):
            modifier_id = None
        if tone_id not in self.allowed_tones.get(family_id, ('none',)):
            tone_id = 'none'
        hue = float(color_space.srgb_hsb_hue(np.asarray(rgb, dtype=np.float64) / 255.0))
        return {
            'family_id': family_id,
            'secondary_family_id': secondary_id,
            'tone_id': tone_id,
            'hue_modifier_id': modifier_id,
            'confidence': _round6(confidence),
            'technical_hue_id': TECHNICAL_HUE_NAMES[int(((hue + 15.0) % 360.0) // 30.0)],
        }

    def evidence(self, rgb: tuple[int, int, int]) -> dict[str, Any]:
        """当前近邻窗口的投票份额、主次差、有效样本数与距离"""
        nearest, weights, distances = self._neighbors(rgb)
        family_probs = _vote(self.families, nearest, weights)
        tone_probs = _vote(self.tones, nearest, weights)
        family_ranked = sorted(family_probs.items(), key=lambda item: (-item[1], item[0]))
        tone_ranked = sorted(tone_probs.items(), key=lambda item: (-item[1], item[0]))
        effective = float(weights.sum() ** 2 / np.square(weights).sum())
        window_distances = distances[nearest]
        return {
            'k': self.k,
            'nearest_distance': _round6(float(window_distances.min())),
            'window_distance': _round6(float(window_distances.max())),
            'effective_samples': _round6(effective),
            'family_top_weight': _round6(family_ranked[0][1]),
            'family_margin': (_round6(family_ranked[0][1] - family_ranked[1][1])
                              if len(family_ranked) > 1 else None),
            'tone_margin': (_round6(tone_ranked[0][1] - tone_ranked[1][1])
                            if len(tone_ranked) > 1 else None),
            'candidate_family_weights': {
                str(label): _round6(weight) for label, weight in family_ranked
            },
        }


def _registered_baseline(model: _BaselineModel, anchor_id: str,
                         rgb: tuple[int, int, int]) -> dict[str, Any]:
    return {
        'anchor_id': anchor_id,
        'rgb': list(rgb),
        'hex': _hex(rgb),
        'output': model.classify(rgb),
    }


def _build_payload(batch_id: str, seed: int, created_at: str) -> dict[str, Any]:
    """生成批次内容（样本、拒绝记录与五样本基线），不写素材文件"""
    model = _BaselineModel(MODEL_PATH)
    samples, rejected = _collect_samples(seed, batch_id)
    registered = [_registered_baseline(model, anchor_id, rgb)
                  for anchor_id, rgb in REGISTERED_SAMPLES]
    return {
        'version': AUDIT_VERSION,
        'batch': {
            'batch_id': batch_id,
            'seed': seed,
            'created_at': created_at,
            'protocol_version': PROTOCOL_VERSION,
            'prompt_version': PROMPT_VERSION,
            'rounds_per_track': ROUNDS_PER_TRACK,
            'target_count': TARGET_COUNT,
            'quotas': dict(STRATUM_QUOTAS),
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
        batch['batch_id'], int(batch['seed']), payload['samples'], output_root)
    payload['sheets'] = sheets
    payload['tasks'] = tasks
    payload['prompts'] = prompts


def build_batch(batch_id: str, seed: int, created_at: str,
                output_root: Path = OUTPUT_ROOT) -> dict[str, Any]:
    """生成完整审计批次：样本、拒绝记录、联系表、任务、提示词与五样本基线"""
    payload = _build_payload(batch_id, seed, created_at)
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


def import_responses(audit: dict[str, Any], *, track: str, round_index: int,
                     source_path: Path, model_id: str, prompt_version: str,
                     run_params: dict[str, Any], imported_at: str,
                     replace: bool = False) -> dict[str, Any]:
    """导入一轮单轨回答；原始自由回答与无效原因全部保留"""
    _require(track in TRACKS, f'未知轨道: {track}')
    _require(1 <= round_index <= ROUNDS_PER_TRACK, f'轮次越界: {round_index}')
    _require(source_path.is_file(), f'回答文件不存在: {source_path}')
    sample_ids = {sample['sample_id'] for sample in audit['samples']}
    existing = [run for run in audit['runs']
                if run['track'] == track and run['round'] == round_index]
    if existing and not replace:
        raise ValueError(f'{track} 第 {round_index} 轮已导入；覆盖请加 --replace')
    if existing:
        audit['answers'] = [answer for answer in audit['answers']
                            if not (answer['track'] == track
                                    and answer['round'] == round_index)]
        audit['runs'] = [run for run in audit['runs'] if run not in existing]

    source_sha = _file_sha256(source_path)
    run_id = f'{track}-r{round_index}-{source_sha[:12]}'
    lines = source_path.read_text(encoding='utf-8').splitlines()
    accepted, rejected = _parse_round_answers(
        lines, sample_ids, run_id, track, round_index)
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


def _strata_support(samples: list[dict[str, Any]]) -> dict[str, Any]:
    support: dict[str, Any] = {}
    for stratum in STRATA:
        primary = [sample for sample in samples if sample['stratum'] == stratum]
        members = [sample for sample in samples if stratum in sample['strata']]
        support[stratum] = {
            'quota': STRATUM_QUOTAS[stratum],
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


def _flip_audit(model: _BaselineModel) -> dict[str, Any]:
    anchors: list[dict[str, Any]] = []
    for anchor_id, rgb in REGISTERED_SAMPLES:
        center = model.classify(rgb)
        neighbors = _flip_neighbors(model, rgb, center)
        comparisons = [item for item in neighbors if tuple(item['rgb']) != rgb]
        family_flips = sum(1 for item in comparisons if not item['family_matches_center'])
        name_flips = sum(1 for item in comparisons if not item['full_name_matches_center'])
        count = len(comparisons)
        anchors.append({
            'anchor_id': f'anchor:{anchor_id}',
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
        })
    total = sum(item['comparison_count'] for item in anchors)
    family_total = sum(item['family_flips'] for item in anchors)
    name_total = sum(item['full_name_flips'] for item in anchors)
    return {
        'definition': ('以锚点自身输出为基准，统计 ±1 邻域内 family 或完整名称不同的比例；'
                       '分母不含锚点自身。该比例只表示稳定性，不折算为准确率。'),
        'anchors': anchors,
        'summary': {
            'comparison_count': total,
            'family_flips': family_total,
            'full_name_flips': name_total,
            'family_flip_share': _round6(family_total / total) if total else None,
            'full_name_flip_share': _round6(name_total / total) if total else None,
        },
    }


def _baseline_summary(proxy: list[dict[str, Any]]) -> dict[str, Any]:
    family_counts = Counter(item['output']['family_id'] for item in proxy)
    tone_counts = Counter(item['output']['tone_id'] for item in proxy)
    modifier_counts = Counter(item['output']['hue_modifier_id'] or 'none'
                              for item in proxy)
    secondary_counts = Counter(item['output']['secondary_family_id'] or 'none'
                               for item in proxy)
    by_stratum = {
        stratum: dict(sorted(Counter(
            item['output']['family_id'] for item in proxy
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
            if item['output']['family_id'] not in ACHROMATIC_FAMILIES),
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
        'k': model.k,
        'knn_eps': model.eps,
        'secondary_margin': model.secondary_margin,
        'train_samples': int(model.oklab.shape[0]),
        'generation_version': recorded.get('version'),
        'generation_sha256': recorded.get('sha256'),
        'matches_generation': recorded.get('sha256') == current_sha,
        'registered_mismatches': mismatches,
    }


def _report_notes() -> list[str]:
    return [
        ('本报告只记录当前模型在审计样本上的输出、近邻证据与稳定性；'
         '该批次没有任何人工或代理真值，因此不计算代理准确率。'),
        ('近邻证据 nearest_distance、window_distance、effective_samples 只描述'
         '当前 k 个近邻的分布，不解释为感知差异单位。'),
        ('严格无彩轴统计按 (v,v,v) 逐个取值；非 black／white／gray 的色系计数'
         '只作为当前行为证据，不作为验收结论。'),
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
    return {
        'version': AUDIT_VERSION,
        'generated_at': generated_at,
        'batch': audit['batch'],
        'model': _model_report(model, audit, registered),
        'contact_sheets': audit.get('sheets', {}),
        'strata_support': _strata_support(samples),
        'rejected': _rejected_summary(audit.get('rejected', [])),
        'registered_samples': registered,
        'proxy_samples': proxy,
        'baseline_summary': _baseline_summary(proxy),
        'achromatic_axis': {
            'count': len(axis),
            'non_achromatic_family_count': sum(
                1 for item in axis
                if item['family_id'] not in ACHROMATIC_FAMILIES),
            'samples': axis,
        },
        'flip_audit': _flip_audit(model),
        'responses': _answer_stats(audit, samples),
        'notes': _report_notes(),
    }


def _parse_run_params(text: str) -> dict[str, Any]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f'--run-params 不是合法 JSON: {error}') from error
    if not isinstance(payload, dict):
        raise TypeError('--run-params 必须是 JSON 对象')
    return payload


def _cmd_generate(args: argparse.Namespace) -> None:
    batch_id = args.batch_id or f'pilot-seed{args.seed}'
    created_at = args.created_at or _now()
    audit_path = Path(args.audit_path)
    previous = _load_json(audit_path) if audit_path.exists() else None
    if previous is not None:
        previous_batch = previous.get('batch', {})
        _require(previous_batch.get('batch_id') == batch_id,
                 f'已有批次 {previous_batch.get("batch_id")!r}；'
                 '改批次请显式传入新的 --batch-id')
        _require(previous_batch.get('seed') == args.seed,
                 '同一批次不能更换种子；请新建批次')
    payload = _build_payload(batch_id, args.seed, created_at)
    if previous is not None:
        previous_ids = [sample['sample_id'] for sample in previous['samples']]
        current_ids = [sample['sample_id'] for sample in payload['samples']]
        _require(previous_ids == current_ids, '同种子重建的样本清单不一致')
        payload['answers'] = previous.get('answers', [])
        payload['runs'] = previous.get('runs', [])
        payload['history'] = previous.get('history', []) + payload['history']
    _write_batch_materials(payload)
    _write_json(audit_path, payload)
    rejected = payload['rejected']
    print(f'批次 {batch_id}: 样本 {len(payload["samples"])} 条，'
          f'拒绝记录 {len(rejected)} 条（{dict(Counter(item["reason"] for item in rejected))}）')
    for round_key, sheet in payload['sheets']['visual'].items():
        print(f'联系表 visual 第 {round_key} 轮: {sheet["patches"]} 块，'
              f'回读 {"通过" if sheet["ok"] else "失败"}，sha256={sheet["sha256"][:12]}')
    for entry in payload['registered_baseline']:
        output = entry['output']
        print(f'五样本 {entry["anchor_id"]}: '
              f'{output["family_id"]}/{output["tone_id"]}'
              f' conf={output["confidence"]}')
    print(f'审计数据已写入 {audit_path}')


def _cmd_import(args: argparse.Namespace) -> None:
    audit_path = Path(args.audit_path)
    _require(audit_path.is_file(), f'审计数据不存在: {audit_path}；请先运行 generate')
    audit = _load_json(audit_path)
    run = import_responses(
        audit,
        track=args.track,
        round_index=args.round_index,
        source_path=Path(args.file),
        model_id=args.model_id,
        prompt_version=args.prompt_version,
        run_params=_parse_run_params(args.run_params),
        imported_at=_now(),
        replace=args.replace,
    )
    _write_json(audit_path, audit)
    print(f'已导入 {args.track} 第 {args.round_index} 轮: '
          f'{run["line_count"]} 行，有效 {run["valid"]}，无效 {run["invalid"]}')


def _cmd_report(args: argparse.Namespace) -> None:
    audit_path = Path(args.audit_path)
    _require(audit_path.is_file(), f'审计数据不存在: {audit_path}；请先运行 generate')
    audit = _load_json(audit_path)
    model = _BaselineModel(MODEL_PATH)
    report = build_report(audit, model, _now())
    _write_json(Path(args.report_path), report)
    responses = report['responses']
    axis = report['achromatic_axis']
    flips = report['flip_audit']['summary']
    print(f'基线报告: 模型 {report["model"]["version"]}，样本 {len(report["proxy_samples"])} 条，'
          f'无彩轴 {axis["count"]} 条（非无彩色系 {axis["non_achromatic_family_count"]}）')
    print(f'翻转审计: 比较 {flips["comparison_count"]} 对，'
          f'family 翻转 {flips["family_flips"]}，完整名称翻转 {flips["full_name_flips"]}')
    print(f'回答: 应回答 {responses["expected_answers"]}，'
          f'已答 {responses["answered"]}，无效率 {responses["invalid_rate"]}')
    print(f'报告已写入 {args.report_path}')


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='感知色名边界审计：采样、联系表、基线报告与回答导入')
    sub = parser.add_subparsers(dest='command', required=True)

    generate = sub.add_parser('generate', help='生成审计批次与色块联系表')
    generate.add_argument('--seed', type=int, default=DEFAULT_SEED)
    generate.add_argument('--batch-id', default=None)
    generate.add_argument('--created-at', default=None)
    generate.add_argument('--audit-path', type=Path, default=AUDIT_PATH)
    generate.set_defaults(handler=_cmd_generate)

    import_cmd = sub.add_parser('import-responses', help='导入单轨单轮 JSONL 回答')
    import_cmd.add_argument('--track', choices=TRACKS, required=True)
    import_cmd.add_argument('--round', type=int, required=True, dest='round_index')
    import_cmd.add_argument('--file', type=Path, required=True)
    import_cmd.add_argument('--model-id', required=True)
    import_cmd.add_argument('--prompt-version', default=PROMPT_VERSION)
    import_cmd.add_argument('--run-params', default='{}')
    import_cmd.add_argument('--replace', action='store_true')
    import_cmd.add_argument('--audit-path', type=Path, default=AUDIT_PATH)
    import_cmd.set_defaults(handler=_cmd_import)

    report = sub.add_parser('report', help='生成基线、无彩轴与翻转稳定性报告')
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