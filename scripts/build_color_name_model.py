"""离线构建感知色名 kNN 模型与 dev 验收报告

只使用标准库与 NumPy。按文件路径加载 `core/color_space.py` 与
`core/color_naming.py`（装入合成包，不执行 `core/__init__.py`），
避免把 PySide6 拉进离线构建；候选模型直接复用运行时的判定实现，
不另写一份预测逻辑。

训练样本由原 xkcd train 与代理高共识 train 标签合并后按组去重；代理标签
只提供主色系，不带 tone／修饰。k、结构与阈值均为冻结输入，构建不做选型；
代理 dev 只用于主色系错误率与状态覆盖率的验收与登记。代理 test 与原
xkcd test 在本构建中不读取、不评估。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
NAMING_DIR = ROOT / 'color_data' / 'naming'
DATA_PATH = NAMING_DIR / 'xkcd_rgb.txt'
MAPPING_PATH = NAMING_DIR / 'name_mapping.json'
AUDIT_PATH = NAMING_DIR / 'boundary_audit.json'
MODEL_PATH = NAMING_DIR / 'color_name_model.json'
REPORT_PATH = NAMING_DIR / 'model_report.json'

SCHEMA_VERSION = 2
DATA_ROWS = 949
SOURCE_URL = 'https://xkcd.com/color/rgb.txt'
LICENSE = 'CC0 1.0'
LICENSE_URL = 'https://creativecommons.org/publicdomain/zero/1.0/'
# k、结构与阈值网格已冻结，构建不做选型；分组 CV 与 dev 指标只作登记
K_CANDIDATES = (8,)
KNN_EPS = 1e-3
CV_FOLDS = 5
CV_SEED = 0
SPLIT_SEED = 0
TEST_RATIO = 0.2
BOOTSTRAP_ITERATIONS = 1000
BOOTSTRAP_SEED = 0
SMALL_FAMILY_SUPPORT = 5
MIN_COMPARABLE_SUPPORT = 5
ACHROMATIC_FAMILIES = ('black', 'white', 'gray')
STRUCTURES = ('M1',)
PREFERRED_STRUCTURE = 'M1'
# 常见色 UX sanity 检查；只报告模型实际输出，不作准确率、真值或选型依据
COMMON_COLORS = (
    ('red', (255, 0, 0)),
    ('green', (0, 255, 0)),
    ('blue', (0, 0, 255)),
    ('black', (0, 0, 0)),
    ('white', (255, 255, 255)),
    ('gray', (128, 128, 128)),
)

FAMILIES = (
    'black', 'white', 'gray', 'red', 'orange', 'yellow', 'green',
    'cyan', 'blue', 'purple', 'magenta', 'pink', 'brown',
)
TONES = ('none', 'vivid', 'deep', 'light', 'dark', 'pale', 'muted')
HUE_MODIFIERS = ('red', 'orange', 'yellow', 'green', 'cyan', 'blue', 'purple')

_CORE_PACKAGE = '_offline_color_core'


def _load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError(f'无法按路径加载模块: {path}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _install_core_package() -> None:
    """让 core/color_naming.py 的相对导入可用，同时不执行 core/__init__.py"""
    if _CORE_PACKAGE in sys.modules:
        return
    package = ModuleType(_CORE_PACKAGE)
    package.__path__ = [str(ROOT / 'core')]  # type: ignore[attr-defined]
    sys.modules[_CORE_PACKAGE] = package


_install_core_package()
color_space = _load_module(f'{_CORE_PACKAGE}.color_space', ROOT / 'core' / 'color_space.py')
naming = _load_module(f'{_CORE_PACKAGE}.color_naming', ROOT / 'core' / 'color_naming.py')


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f'构建失败: {message}')


def _sha256(path: Path) -> str:
    """按 LF 归一化后计算 SHA256，避免 Windows 检出把 CRLF 写进数据指纹"""
    return hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()


def _round6(value: float) -> float:
    rounded = round(float(value), 6)
    return 0.0 if rounded == 0 else rounded


def _hex_rgb(value: str) -> tuple[int, int, int]:
    text = value.lstrip('#')
    return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))


def _hex(rgb: tuple[int, int, int]) -> str:
    return f'#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}'


def _rgb_tuple(values: list[int]) -> tuple[int, int, int]:
    return (int(values[0]), int(values[1]), int(values[2]))


def load_rows() -> list[tuple[str, tuple[int, int, int]]]:
    """读取官方 xkcd 色表，行尾解析 HEX，断言 949 条数据"""
    lines = DATA_PATH.read_text(encoding='utf-8').splitlines()
    _require(len(lines) == DATA_ROWS + 1,
             f'xkcd 文件应为 1 行许可头 + {DATA_ROWS} 条数据，实际 {len(lines)} 行')
    _require(lines[0].startswith('# License:'), 'xkcd 文件缺少许可头')
    rows: list[tuple[str, tuple[int, int, int]]] = []
    for line in lines[1:]:
        match = re.search(r'#([0-9a-fA-F]{6})\s*$', line)
        _require(match is not None, f'数据行无法解析: {line!r}')
        assert match is not None
        name = line[:match.start()].strip()
        _require(bool(name), f'数据行缺少名称: {line!r}')
        rows.append((name, _hex_rgb(match.group(1))))
    _require(len(rows) == DATA_ROWS, f'数据行数应为 {DATA_ROWS}，实际 {len(rows)}')
    _require(len({name for name, _ in rows}) == DATA_ROWS, '源名称存在重复')
    return rows


def load_mapping() -> tuple[dict[str, dict[str, Any]], dict[str, str],
                            dict[str, list[str]], dict[str, list[str]]]:
    """读取并校验归一化映射与允许组合"""
    data = json.loads(MAPPING_PATH.read_text(encoding='utf-8'))
    _require(data.get('version') == '1.0', 'name_mapping.json 版本应为 1.0')
    names = data.get('names')
    excluded = data.get('excluded')
    allowed_tones = data.get('allowed_tones')
    allowed_modifiers = data.get('allowed_hue_modifiers')
    _require(isinstance(names, dict) and isinstance(excluded, dict), '映射缺少 names/excluded')
    _require(isinstance(allowed_tones, dict), '映射缺少 allowed_tones')
    _require(isinstance(allowed_modifiers, dict), '映射缺少 allowed_hue_modifiers')
    _require(set(allowed_tones) == set(FAMILIES), 'allowed_tones 色系集合不完整')
    _require(set(allowed_modifiers) == set(FAMILIES), 'allowed_hue_modifiers 色系集合不完整')
    for family in FAMILIES:
        _require('none' in allowed_tones[family], f'{family} 必须允许 tone_id=none')
        _require(all(tone in TONES for tone in allowed_tones[family]),
                 f'{family} 含非法 tone_id')
        _require(all(modifier in HUE_MODIFIERS for modifier in allowed_modifiers[family]),
                 f'{family} 含非法 hue_modifier_id')
    for name, entry in names.items():
        _validate_entry(name, entry, allowed_tones, allowed_modifiers)
    for name, reason in excluded.items():
        _require(isinstance(reason, str) and bool(reason.strip()), f'{name} 缺少排除原因')
    return names, excluded, allowed_tones, allowed_modifiers


def _validate_entry(name: str, entry: object,
                    allowed_tones: dict[str, list[str]],
                    allowed_modifiers: dict[str, list[str]]) -> None:
    _require(isinstance(entry, dict), f'{name} 映射项不是对象')
    assert isinstance(entry, dict)
    family = entry.get('family_id')
    tone = entry.get('tone_id')
    modifier = entry.get('hue_modifier_id')
    _require(isinstance(family, str) and family in FAMILIES,
             f'{name} family_id 非法: {family!r}')
    _require(isinstance(tone, str) and tone in TONES, f'{name} tone_id 非法: {tone!r}')
    _require(modifier is None or (isinstance(modifier, str) and modifier in HUE_MODIFIERS),
             f'{name} hue_modifier_id 非法: {modifier!r}')
    assert isinstance(family, str) and isinstance(tone, str)
    _require(tone in allowed_tones[family], f'{name} 组合越界: {family}/{tone}')
    _require(modifier is None or modifier in allowed_modifiers[family],
             f'{name} 组合越界: {family}/{modifier}')
    _require(modifier != family, f'{name} 色系与修饰重复: {family}')
    hex_value = entry.get('hex')
    _require(isinstance(hex_value, str) and re.fullmatch(r'#[0-9a-f]{6}', hex_value) is not None,
             f'{name} hex 字段非法')


def validate_coverage(rows: list[tuple[str, tuple[int, int, int]]],
                      names: dict[str, dict[str, Any]],
                      excluded: dict[str, str]) -> None:
    data_names = {name for name, _ in rows}
    included = set(names)
    excluded_names = set(excluded)
    covered = included | excluded_names
    missing = sorted(data_names - covered)
    extra = sorted(covered - data_names)
    _require(included.isdisjoint(excluded_names), '同一名称同时出现在映射与排除列表')
    _require(not missing and not extra,
             f'映射覆盖不一致: 缺少 {missing[:5]}，多余 {extra[:5]}')
    for name, rgb in rows:
        entry = names.get(name)
        if entry is not None:
            _require(entry['hex'] == _hex(rgb), f'{name} 的映射 HEX 与源数据不一致')


def build_xkcd_samples(rows: list[tuple[str, tuple[int, int, int]]],
                       names: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    samples = []
    for name, rgb in rows:
        entry = names.get(name)
        if entry is None:
            continue
        lab = color_space.srgb255_to_oklab(rgb)
        samples.append({
            'name': name,
            'hex': _hex(rgb),
            'rgb': list(rgb),
            'oklab': [_round6(float(value)) for value in lab],
            'family_id': entry['family_id'],
            'tone_id': entry['tone_id'],
            'hue_modifier_id': entry['hue_modifier_id'],
            'has_modifier_labels': True,
            'source': 'xkcd',
            'group_id': f'xkcd:{name}',
        })
    samples.sort(key=lambda sample: sample['name'])
    _check_duplicate_hex(samples)
    return samples


def _check_duplicate_hex(samples: list[dict[str, Any]]) -> None:
    labels: dict[tuple[int, int, int], set[tuple[Any, Any, Any]]] = defaultdict(set)
    for sample in samples:
        key = _rgb_tuple(sample['rgb'])
        labels[key].add((sample['family_id'], sample['tone_id'], sample['hue_modifier_id']))
    conflicts = {key: value for key, value in labels.items() if len(value) > 1}
    _require(not conflicts, f'相同 HEX 存在不同标签: {list(conflicts.items())[:3]}')


def stratified_split(samples: list[dict[str, Any]]
                     ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按色系分层、固定种子 0 划分 xkcd 80% 训练 / 20% 测试"""
    rng = random.Random(SPLIT_SEED)
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for sample in samples:
        groups[str(sample['family_id'])].append(sample)
    train: list[dict[str, Any]] = []
    test: list[dict[str, Any]] = []
    for family in sorted(groups):
        items = sorted(groups[family], key=lambda sample: str(sample['name']))
        rng.shuffle(items)
        n_test = 0 if len(items) < 2 else max(1, round(len(items) * TEST_RATIO))
        n_test = min(n_test, len(items) - 1)
        test.extend(items[:n_test])
        train.extend(items[n_test:])
    train.sort(key=lambda sample: str(sample['name']))
    test.sort(key=lambda sample: str(sample['name']))
    return train, test


def load_audit() -> dict[str, Any]:
    _require(AUDIT_PATH.is_file(), f'审计数据不存在: {AUDIT_PATH}')
    payload = json.loads(AUDIT_PATH.read_text(encoding='utf-8'))
    _require(payload.get('version') == '2.0', '审计数据版本应为 2.0')
    split = payload.get('split')
    _require(isinstance(split, dict), '审计数据缺少 split')
    _require(split['checks']['isolated'] is True, '审计数据未通过分组隔离检查')
    _require(isinstance(payload.get('consensus'), dict), '审计数据缺少 consensus')
    _require(isinstance(payload.get('vocabulary'), dict), '审计数据缺少 vocabulary')
    _require(isinstance(payload.get('acceptance'), dict), '审计数据缺少 acceptance')
    return payload


def _audit_index(audit: dict[str, Any]) -> tuple[dict[str, dict], dict[str, dict]]:
    samples: dict[str, dict] = {}
    for batch in audit['batches'].values():
        for sample in batch['samples']:
            samples[str(sample['sample_id'])] = sample
    records = {str(record['sample_id']): record
               for record in audit['consensus']['records']}
    return samples, records


def build_proxy_train(audit: dict[str, Any],
                      xkcd_by_rgb: dict[tuple[int, int, int], dict]
                      ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """代理 train 高共识标签；跨来源同 RGB 先继承 xkcd 原划分"""
    split = audit['split']
    records = _audit_index(audit)[1]
    labels = split['train_labels']['labels']
    train_ids = set(split['splits']['train']['sample_ids'])
    proxy: list[dict[str, Any]] = []
    inherited_train: list[str] = []
    inherited_test: list[str] = []
    conflicts: list[dict[str, Any]] = []
    for label in labels:
        sample_id = str(label['sample_id'])
        _require(sample_id in train_ids, f'{sample_id} 不在 train 划分中')
        record = records[sample_id]
        rgb = _rgb_tuple(label['rgb'])
        duplicate = xkcd_by_rgb.get(rgb)
        if duplicate is not None:
            entry = {'sample_id': sample_id, 'rgb': list(rgb),
                     'proxy_family': label['family_id'],
                     'xkcd_name': duplicate['name'],
                     'xkcd_family': duplicate['family_id']}
            if duplicate['family_id'] != label['family_id']:
                conflicts.append({**entry, 'reason': 'source_conflict'})
            elif duplicate['xkcd_split'] == 'train':
                inherited_train.append(sample_id)
            else:
                inherited_test.append(sample_id)
            continue
        proxy.append({
            'name': sample_id,
            'hex': _hex(rgb),
            'rgb': list(rgb),
            'oklab': [_round6(float(value))
                      for value in color_space.srgb255_to_oklab(rgb)],
            'family_id': label['family_id'],
            'tone_id': None,
            'hue_modifier_id': None,
            'has_modifier_labels': False,
            'source': 'proxy',
            'group_id': str(record['group_id']),
        })
    excluded = split['train_labels']['excluded_from_training']
    report = {
        'train_labels': len(labels),
        'excluded_from_training': len(excluded),
        'proxy_train_samples': len(proxy),
        'duplicate_inherited_train': inherited_train,
        'duplicate_inherited_test': inherited_test,
        'source_conflicts': conflicts,
    }
    return proxy, report


def build_dev_samples(audit: dict[str, Any],
                      xkcd_by_rgb: dict[tuple[int, int, int], dict]
                      ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """代理 dev 样本；高共识才带 family 真值，跨来源重复不参与 dev 评估"""
    split = audit['split']
    samples, records = _audit_index(audit)
    rows: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    for sample_id in split['splits']['dev']['sample_ids']:
        sample = samples.get(str(sample_id))
        _require(sample is not None, f'dev 样本不存在: {sample_id}')
        assert sample is not None
        record = records[str(sample_id)]
        rgb = _rgb_tuple(sample['rgb'])
        duplicate = xkcd_by_rgb.get(rgb)
        if duplicate is not None:
            duplicates.append({'sample_id': sample_id, 'rgb': list(rgb),
                               'xkcd_name': duplicate['name'],
                               'xkcd_split': duplicate['xkcd_split']})
            continue
        rows.append({
            'sample_id': sample_id,
            'rgb': list(rgb),
            'oklab': [_round6(float(value))
                      for value in color_space.srgb255_to_oklab(rgb)],
            'stratum': str(record['stratum']),
            'group_id': str(record['group_id']),
            'family_id': (record['family_id']
                          if record['status'] == 'high_consensus' else None),
            'tone_id': None,
            'hue_modifier_id': None,
            'has_modifier_labels': False,
            'source': 'proxy',
        })
    return rows, duplicates


def _merge_train(xkcd_train: list[dict[str, Any]],
                 proxy_train: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged = list(xkcd_train)
    seen = {_rgb_tuple(sample['rgb']) for sample in merged}
    for sample in proxy_train:
        key = _rgb_tuple(sample['rgb'])
        _require(key not in seen, f'代理样本与 xkcd 或彼此 RGB 重复: {sample["name"]}')
        seen.add(key)
        merged.append(sample)
    merged.sort(key=lambda sample: str(sample['name']))
    return merged


def _dedupe_groups(samples: list[dict[str, Any]]
                   ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """同组只留离组 OKLab 质心最近的一条；xkcd 样本组都是单条"""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for sample in samples:
        groups[str(sample['group_id'])].append(sample)
    kept: list[dict[str, Any]] = []
    detail: list[dict[str, Any]] = []
    removed = 0
    for group_id in sorted(groups):
        members = groups[group_id]
        if len(members) == 1:
            kept.append(members[0])
            continue
        points = np.asarray([member['oklab'] for member in members], dtype=np.float64)
        centroid = points.mean(axis=0)
        distances = np.linalg.norm(points - centroid, axis=1)
        keep = members[int(np.argmin(distances))]
        kept.append(keep)
        dropped = sorted(str(member['name']) for member in members if member is not keep)
        removed += len(dropped)
        detail.append({'group_id': group_id, 'kept': str(keep['name']),
                       'removed': dropped})
    kept.sort(key=lambda sample: str(sample['name']))
    return kept, {'groups': detail, 'removed_samples': removed}


def _thresholds(family_margin: float, tone_margin: float) -> dict[str, float]:
    return {
        'family_margin': float(family_margin),
        'tone_margin': float(tone_margin),
        'modifier_margin': float(tone_margin),
    }


def _configs(grid: dict[str, list[float]]) -> list[dict[str, Any]]:
    configs = []
    for family_margin in grid['family_margin']:
        for chroma_max in grid['low_chroma_c_max']:
            for tone_margin in grid['tone_margin']:
                configs.append({
                    'family_margin': float(family_margin),
                    'low_chroma_c_max': float(chroma_max),
                    'tone_margin': float(tone_margin),
                })
    return configs


def _payload(structure: str, k: int, config: dict[str, Any],
             samples: list[dict[str, Any]], allowed_tones: dict[str, list[str]],
             allowed_modifiers: dict[str, list[str]]) -> dict[str, Any]:
    return {
        'version': 'candidate',
        'schema_version': SCHEMA_VERSION,
        'model_type': 'oklab_knn',
        'structure': structure,
        'k': k,
        'knn_eps': KNN_EPS,
        'status_thresholds': _thresholds(config['family_margin'],
                                         config['tone_margin']),
        'low_chroma': {'chroma_max': config['low_chroma_c_max']},
        'allowed_tones': allowed_tones,
        'allowed_hue_modifiers': allowed_modifiers,
        'samples': samples,
    }


def _classify_rows(train: list[dict[str, Any]], queries: list[dict[str, Any]],
                   structure: str, k: int, config: dict[str, Any],
                   allowed_tones: dict[str, list[str]],
                   allowed_modifiers: dict[str, list[str]]) -> list[dict[str, Any]]:
    model = naming.KnnColorModel(
        _payload(structure, k, config, train, allowed_tones, allowed_modifiers),
        'candidate')
    return [{'sample': sample, 'output': model.classify(tuple(sample['rgb']))}
            for sample in queries]


def _dev_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    determinate = [row for row in rows if row['output']['status'] != 'uncertain']
    labelled = [row for row in rows if row['sample']['family_id'] is not None]
    determinate_labelled = [row for row in determinate
                            if row['sample']['family_id'] is not None]
    wrong = sum(1 for row in determinate_labelled
                if row['output']['family_id'] != row['sample']['family_id'])
    count = len(determinate_labelled)
    return {
        'samples': len(rows),
        'labelled': len(labelled),
        'determinate': len(determinate),
        'determinate_labelled': count,
        'determinate_coverage': _round6(len(determinate) / len(rows)) if rows else 0.0,
        'uncertain_coverage': _round6(1.0 - len(determinate) / len(rows)) if rows else 0.0,
        'family_error': _round6(wrong / count) if count else None,
        'family_correct': count - wrong,
        'status_counts': dict(sorted(Counter(row['output']['status']
                                             for row in rows).items())),
    }


def _acceptance_pass(metrics: dict[str, Any], acceptance: dict[str, Any]) -> bool:
    error = metrics['family_error']
    return (metrics['determinate_coverage'] >= acceptance['proxy_test_determined_coverage_min']
            and error is not None
            and error <= acceptance['proxy_test_determined_error_max']
            and metrics['uncertain_coverage'] <= acceptance['proxy_test_uncertain_coverage_max'])


def _select_thresholds(train: list[dict[str, Any]], dev: list[dict[str, Any]],
                       structure: str, k: int,
                       grid: dict[str, list[float]], acceptance: dict[str, Any],
                       allowed_tones: dict[str, list[str]],
                       allowed_modifiers: dict[str, list[str]]
                       ) -> tuple[dict[str, Any], dict[str, Any], int]:
    tested = 0
    best: tuple[tuple, dict[str, Any], dict[str, Any]] | None = None
    for config in _configs(grid):
        rows = _classify_rows(train, dev, structure, k, config,
                              allowed_tones, allowed_modifiers)
        metrics = _dev_metrics(rows)
        tested += 1
        passed = _acceptance_pass(metrics, acceptance)
        error = metrics['family_error'] if metrics['family_error'] is not None else 1.0
        rank = (1 if passed else 0, -error, metrics['determinate_coverage'])
        if best is None or rank > best[0]:
            best = (rank, config, metrics)
    assert best is not None
    return best[1], best[2], tested


def _chosen_config(entry: dict[str, Any]) -> dict[str, Any]:
    return {key: entry[key] for key in ('family_margin', 'low_chroma_c_max',
                                        'tone_margin')}


def _grouped_folds(samples: list[dict[str, Any]], folds: int = CV_FOLDS,
                   seed: int = CV_SEED) -> list[list[int]]:
    """按 group_id 分组后分折，同一组只进一折"""
    groups: dict[str, list[int]] = defaultdict(list)
    for position, sample in enumerate(samples):
        groups[str(sample['group_id'])].append(position)
    keys = sorted(groups)
    random.Random(seed).shuffle(keys)
    parts: list[list[int]] = [[] for _ in range(folds)]
    for offset, key in enumerate(keys):
        parts[offset % folds].extend(groups[key])
    return parts


def _top_family(output: dict[str, Any]) -> str | None:
    """不看状态阈值时的色系预测：uncertain 取候选权重第一名"""
    if output['family_id'] is not None:
        return str(output['family_id'])
    weights = output['candidate_family_weights']
    return str(next(iter(weights))) if weights else None


def _macro_f1(rows: list[dict[str, Any]], evaluated: list[str], *,
              status_free: bool = False) -> float:
    tp: Counter = Counter()
    fp: Counter = Counter()
    fn: Counter = Counter()
    for row in rows:
        truth = row['sample']['family_id']
        predicted = (_top_family(row['output']) if status_free
                     else row['output']['family_id'])
        if truth is None:
            continue
        if truth == predicted:
            tp[truth] += 1
        else:
            fp[predicted] += 1
            fn[truth] += 1
    scores = []
    for family in evaluated:
        precision = tp[family] / (tp[family] + fp[family]) if tp[family] + fp[family] else 0.0
        recall = tp[family] / (tp[family] + fn[family]) if tp[family] + fn[family] else 0.0
        scores.append(2 * precision * recall / (precision + recall)
                      if precision + recall else 0.0)
    return _round6(sum(scores) / len(scores)) if scores else 0.0


def _complete_name_row(row: dict[str, Any]) -> bool:
    output = row['output']
    sample = row['sample']
    return (output['status'] == 'named'
            and output['family_id'] == sample['family_id']
            and output['tone_id'] == sample['tone_id']
            and output['hue_modifier_id'] == sample['hue_modifier_id'])


def _cv_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    labelled = [row for row in rows if row['sample']['family_id'] is not None]
    support = Counter(row['sample']['family_id'] for row in labelled)
    evaluated = [family for family in FAMILIES
                 if support[family] >= SMALL_FAMILY_SUPPORT]
    correct = sum(1 for row in labelled
                  if row['output']['family_id'] == row['sample']['family_id'])
    top_correct = sum(1 for row in labelled
                      if _top_family(row['output']) == row['sample']['family_id'])
    xkcd_rows = [row for row in rows if row['sample']['source'] == 'xkcd']
    named = [row for row in xkcd_rows if row['output']['status'] == 'named']
    complete = sum(1 for row in xkcd_rows if _complete_name_row(row))
    named_complete = sum(1 for row in named if _complete_name_row(row))
    return {
        'rows': len(rows),
        'labelled': len(labelled),
        'evaluated_families': evaluated,
        'family_macro_f1': _macro_f1(labelled, evaluated),
        'family_micro_f1': _round6(correct / len(labelled)) if labelled else 0.0,
        'family_top_macro_f1': _macro_f1(labelled, evaluated, status_free=True),
        'family_top_micro_f1': (_round6(top_correct / len(labelled))
                                if labelled else 0.0),
        'family_error': _dev_metrics(rows)['family_error'],
        'xkcd_rows': len(xkcd_rows),
        'xkcd_named': len(named),
        'xkcd_named_coverage': (_round6(len(named) / len(xkcd_rows))
                                if xkcd_rows else 0.0),
        'xkcd_complete_name_correct': complete,
        'xkcd_complete_name_accuracy': (_round6(complete / len(xkcd_rows))
                                        if xkcd_rows else 0.0),
        'xkcd_named_complete_accuracy': (_round6(named_complete / len(named))
                                         if named else None),
    }


def _cross_validate(samples: list[dict[str, Any]], structure: str, k: int,
                    config: dict[str, Any], allowed_tones: dict[str, list[str]],
                    allowed_modifiers: dict[str, list[str]]) -> dict[str, Any]:
    parts = _grouped_folds(samples)
    rows: list[dict[str, Any]] = []
    for held_out in parts:
        held_set = set(held_out)
        train = [sample for position, sample in enumerate(samples)
                 if position not in held_set]
        model = naming.KnnColorModel(
            _payload(structure, k, config, train, allowed_tones, allowed_modifiers),
            'candidate')
        for position in held_out:
            sample = samples[position]
            rows.append({'sample': sample,
                         'output': model.classify(tuple(sample['rgb']))})
    metrics = _cv_metrics(rows)
    metrics['folds'] = CV_FOLDS
    metrics['seed'] = CV_SEED
    return metrics


def _by_stratum(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[row['sample']['stratum']].append(row)
    return {stratum: _dev_metrics(items) for stratum, items in sorted(groups.items())}


def _dev_rows(train: list[dict[str, Any]], dev: list[dict[str, Any]],
              config: dict[str, Any], structure: str, k: int,
              allowed_tones: dict[str, list[str]],
              allowed_modifiers: dict[str, list[str]]) -> list[dict[str, Any]]:
    return _classify_rows(train, dev, structure, k, config,
                          allowed_tones, allowed_modifiers)


def _stratified_regressions(dev_rows: list[dict[str, Any]],
                            baseline_rows: list[dict[str, Any]]) -> dict[str, Any]:
    new_by = _by_stratum(dev_rows)
    old_by = _by_stratum(baseline_rows)
    detail: dict[str, Any] = {}
    regressions = []
    comparable = []
    for stratum, metrics in new_by.items():
        old = old_by.get(stratum)
        old_error = old['family_error'] if old else None
        count = metrics['labelled']
        entry = {
            'labelled': count,
            'new_error': metrics['family_error'],
            'baseline_error': old_error,
            'comparable': count >= MIN_COMPARABLE_SUPPORT and metrics['family_error'] is not None
                          and old_error is not None,
        }
        if entry['comparable']:
            comparable.append(stratum)
            if metrics['family_error'] > old_error:
                regressions.append(stratum)
                entry['regression'] = True
        detail[stratum] = entry
    return {'by_stratum': detail, 'comparable_strata': comparable,
            'regressions': regressions}


def _bootstrap(dev: list[dict[str, Any]], dev_rows: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[str, list[int]] = defaultdict(list)
    for position, row in enumerate(dev_rows):
        groups[str(dev[position]['group_id'])].append(position)
    keys = sorted(groups)
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    coverage: list[float] = []
    error: list[float] = []
    uncertain: list[float] = []
    for _ in range(BOOTSTRAP_ITERATIONS):
        picks = rng.integers(0, len(keys), size=len(keys))
        rows = [dev_rows[position]
                for pick in picks for position in groups[keys[int(pick)]]]
        metrics = _dev_metrics(rows)
        coverage.append(metrics['determinate_coverage'])
        uncertain.append(metrics['uncertain_coverage'])
        if metrics['family_error'] is not None:
            error.append(metrics['family_error'])
    return {
        'iterations': BOOTSTRAP_ITERATIONS,
        'seed': BOOTSTRAP_SEED,
        'unit': 'anchor_group',
        'groups': len(keys),
        'determinate_coverage': _interval(coverage),
        'family_error': _interval(error),
        'uncertain_coverage': _interval(uncertain),
    }


def _interval(values: list[float]) -> dict[str, Any]:
    if not values:
        return {'count': 0, 'lower': None, 'upper': None}
    lower, upper = np.percentile(np.asarray(values), [2.5, 97.5])
    return {'count': len(values), 'lower': _round6(float(lower)),
            'upper': _round6(float(upper))}


def _model_version(source: dict[str, Any], structure: str, k: int,
                   config: dict[str, Any]) -> str:
    text = json.dumps({
        'schema_version': SCHEMA_VERSION,
        'rule_set_version': int(naming.RULE_SET_VERSION),
        'structure': structure,
        'k': k,
        'knn_eps': KNN_EPS,
        'status_thresholds': _thresholds(config['family_margin'],
                                         config['tone_margin']),
        'low_chroma': {'chroma_max': config['low_chroma_c_max']},
        'data_sha256': source['data_sha256'],
        'mapping_sha256': source['mapping_sha256'],
        'audit_sha256': source['audit_sha256'],
        'vocabulary_fingerprint': source['vocabulary_fingerprint'],
        'acceptance_fingerprint': source['acceptance_fingerprint'],
    }, sort_keys=True, separators=(',', ':'))
    return f'2.0-{hashlib.sha256(text.encode()).hexdigest()[:12]}'


def _source_payload(included_rows: int, excluded: dict[str, str],
                    audit: dict[str, Any], proxy_report: dict[str, Any],
                    dev_count: int) -> dict[str, Any]:
    split = audit['split']
    return {
        'url': SOURCE_URL,
        'license': LICENSE,
        'license_url': LICENSE_URL,
        'data_rows': DATA_ROWS,
        'included_rows': included_rows,
        'excluded_rows': len(excluded),
        'data_sha256': _sha256(DATA_PATH),
        'mapping_sha256': _sha256(MAPPING_PATH),
        'audit_path': 'color_data/naming/boundary_audit.json',
        'audit_sha256': _sha256(AUDIT_PATH),
        'audit_version': str(audit['version']),
        'vocabulary_version': str(audit['vocabulary']['version']),
        'vocabulary_fingerprint': str(audit['vocabulary']['fingerprint']),
        'acceptance_fingerprint': str(audit['acceptance']['fingerprint']),
        'proxy': {
            **proxy_report,
            'dev_samples': dev_count,
            'test_samples': len(split['splits']['test']['sample_ids']),
            'test_evaluated': False,
        },
    }


def _model_payload(structure: str, k: int, config: dict[str, Any],
                   train: list[dict[str, Any]],
                   allowed_tones: dict[str, list[str]],
                   allowed_modifiers: dict[str, list[str]],
                   source: dict[str, Any], version: str) -> dict[str, Any]:
    return {
        'version': version,
        'schema_version': SCHEMA_VERSION,
        'rule_set_version': int(naming.RULE_SET_VERSION),
        'model_type': 'oklab_knn',
        'structure': structure,
        'k': k,
        'knn_eps': KNN_EPS,
        'status_thresholds': _thresholds(config['family_margin'],
                                         config['tone_margin']),
        'low_chroma': {'chroma_max': config['low_chroma_c_max']},
        'families': list(FAMILIES),
        'tones': list(TONES),
        'hue_modifiers': list(HUE_MODIFIERS),
        'allowed_tones': allowed_tones,
        'allowed_hue_modifiers': allowed_modifiers,
        'achromatic_families': list(ACHROMATIC_FAMILIES),
        'samples': train,
        'split': {
            'seed': SPLIT_SEED,
            'test_ratio': TEST_RATIO,
            'train_samples': len(train),
            'xkcd_train_samples': sum(1 for sample in train
                                      if sample['source'] == 'xkcd'),
            'proxy_train_samples': sum(1 for sample in train
                                       if sample['source'] == 'proxy'),
            'dev_samples': source['proxy']['dev_samples'],
            'proxy_test_samples': source['proxy']['test_samples'],
        },
        'source': source,
    }


def _ux_sanity(model_payload: dict[str, Any]) -> dict[str, Any]:
    """常见色 sanity 检查：只暴露最终模型的交互表现，不参与选型或验收"""
    model = naming.KnnColorModel(model_payload, model_payload['version'])
    samples = []
    for name, rgb in COMMON_COLORS:
        output = model.classify(rgb)
        samples.append({
            'name': name,
            'rgb': list(rgb),
            'hex': _hex(rgb),
            'status': output['status'],
            'family_id': output['family_id'],
            'tone_id': output['tone_id'],
            'hue_modifier_id': output['hue_modifier_id'],
            'uncertainty_reasons': output['uncertainty_reasons'],
        })
    return {
        'definition': ('纯红／绿／蓝、黑／白／中灰的最终模型输出；用来看常见色是否被'
                       '误判为不确定，不构成准确率、真值或选型依据。'),
        'samples': samples,
    }


def _report_payload(model_payload: dict[str, Any], dev_rows: list[dict[str, Any]],
                    selected: dict[str, Any], matrix: list[dict[str, Any]],
                    regressions: dict[str, Any], bootstrap: dict[str, Any],
                    acceptance: dict[str, Any], generated_at: str) -> dict[str, Any]:
    metrics = _dev_metrics(dev_rows)
    return {
        'version': '2.0',
        'schema_version': SCHEMA_VERSION,
        'generated_at': generated_at,
        'model': {
            'version': model_payload['version'],
            'structure': model_payload['structure'],
            'k': model_payload['k'],
            'status_thresholds': model_payload['status_thresholds'],
            'low_chroma': model_payload['low_chroma'],
            'train_samples': len(model_payload['samples']),
            'xkcd_train_samples': model_payload['split']['xkcd_train_samples'],
            'proxy_train_samples': model_payload['split']['proxy_train_samples'],
        },
        'source': model_payload['source'],
        'selection': {
            'order': ['k、结构与阈值均为冻结输入，构建不做选择',
                      '分组 CV 只登记，不参与选型',
                      'dev 只用于验收与指标登记'],
            'k_comparison': _k_comparison(matrix),
            'candidates': matrix,
            'thresholds_evaluated': sum(entry['thresholds_evaluated']
                                        for entry in matrix),
            'selected': {'structure': model_payload['structure'],
                         'k': model_payload['k'],
                         'config': _chosen_config(selected['config']),
                         'metrics': metrics},
        },
        'dev': {
            **metrics,
            'by_stratum': _by_stratum(dev_rows),
            'min_support': acceptance['min_support']['dev_high_consensus_per_stratum'],
            'bootstrap': bootstrap,
        },
        'stratified_regressions': regressions,
        'acceptance': {
            'scope': 'dev_proxy',
            'values': acceptance['acceptance'],
            'pass': _acceptance_pass(metrics, acceptance['acceptance']),
        },
        'xkcd_test': {'status': 'reserved', 'evaluated': False,
                      'reason': '冻结测试集只在最终验收时评估一次'},
        'proxy_test': {'status': 'reserved', 'evaluated': False,
                       'reason': '冻结测试集只在最终验收时评估一次'},
        'ux_sanity': _ux_sanity(model_payload),
        'notes': _report_notes(),
    }


def _report_notes() -> list[str]:
    return [
        ('代理标签只提供主色系，tone 与修饰只来自原 xkcd 训练样本；'
         '代理 dev 只用于主色系错误率与状态覆盖率的验收与登记。'),
        ('dev 的分层支持数不足时只报告 bootstrap 区间与缺口，不宣称通过；'
         '区间按锚点组重采样 1000 次、seed 0、95%。'),
        ('代理 test 与原 xkcd test 在本报告中未评估；两个结果块只预留结构。'),
        ('xkcd 是英文众包屏幕色名，代理标签是单模型协议产物，两者都不构成'
         '中文真人感知标定。'),
        ('完整名称准确率只在 xkcd 分组交叉验证中计算；代理样本没有 tone 与修饰真值。'),
        ('低彩路由只改变低彩输入的候选证据判定与 uncertain 原因，'
         '不改变近邻窗口，也不复用审计采样窗口的数值。'),
        ('k、结构与阈值已冻结，构建不做选择；分组 CV 与 dev 指标只作登记，'
         'dev 同时用作验收。'),
        ('ux_sanity 只列常见色的最终输出，用来看是否被误判为不确定；'
         '它不是准确率、不是真值，也不参与选型。'),
    ]


def _matrix_entry(structure: str, k: int, config: dict[str, Any],
                  metrics: dict[str, Any], tested: int) -> dict[str, Any]:
    return {'structure': structure, 'k': k, 'config': _chosen_config(config),
            'thresholds_evaluated': tested, 'dev': metrics}


def _k_scores(entries: list[dict[str, Any]]) -> dict[int, float]:
    """k 的对照指标：只看 M1 的 family-top 宏 F1，不受状态阈值影响"""
    scores: dict[int, float] = {}
    for entry in entries:
        if entry['structure'] != PREFERRED_STRUCTURE:
            continue
        scores[int(entry['k'])] = entry['cv']['family_top_macro_f1']
    return dict(sorted(scores.items()))


def _choose_candidate(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """k 与结构已冻结；候选只剩一个组合，按登记顺序返回

    分组 CV 与 dev 指标只写入报告，不改变候选选择。
    """
    scores = _k_scores(candidates)
    chosen_k = min(scores, key=lambda k: (-scores[k], k))
    same_k = [entry for entry in candidates if entry['k'] == chosen_k]

    def rank(entry: dict[str, Any]) -> tuple:
        error = entry['dev']['family_error']
        return (0 if not entry['regressions'] else 1,
                error if error is not None else 1.0,
                -entry['dev']['determinate_coverage'],
                0 if entry['structure'] == PREFERRED_STRUCTURE else 1)
    return min(same_k, key=rank)


def _k_comparison(matrix: list[dict[str, Any]]) -> dict[str, float]:
    """每个 k 的 family-top CV 宏 F1，供报告直接核对 k 选择"""
    return {str(k): score for k, score in _k_scores(matrix).items()}


def _select_candidates(train: list[dict[str, Any]], dev: list[dict[str, Any]],
                       baseline_rows: list[dict[str, Any]], audit: dict[str, Any],
                       allowed_tones: dict[str, list[str]],
                       allowed_modifiers: dict[str, list[str]]
                       ) -> tuple[dict[str, Any], dict[tuple[str, int], dict[str, Any]],
                                  list[dict[str, Any]]]:
    """对冻结的单点结构与 k 组合评估 dev 指标，并按登记顺序生成候选矩阵"""
    grid = audit['acceptance']['threshold_grid']
    acceptance = audit['acceptance']['acceptance']
    matrix: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    configs: dict[tuple[str, int], dict[str, Any]] = {}
    for structure in STRUCTURES:
        for k in K_CANDIDATES:
            config, metrics, tested = _select_thresholds(
                train, dev, structure, k, grid, acceptance, allowed_tones,
                allowed_modifiers)
            entry = _matrix_entry(structure, k, config, metrics, tested)
            dev_rows = _dev_rows(train, dev, config, structure, k,
                                 allowed_tones, allowed_modifiers)
            entry['cv'] = _cross_validate(train, structure, k, config,
                                          allowed_tones, allowed_modifiers)
            entry['stratified_regressions'] = _stratified_regressions(
                dev_rows, baseline_rows)
            entry['regressions'] = entry['stratified_regressions']['regressions']
            matrix.append(entry)
            candidates.append(entry)
            configs[(structure, k)] = config
    return _choose_candidate(candidates), configs, matrix


def build() -> None:
    rows = load_rows()
    names, excluded, allowed_tones, allowed_modifiers = load_mapping()
    validate_coverage(rows, names, excluded)
    xkcd_all = build_xkcd_samples(rows, names)
    xkcd_train, xkcd_test = stratified_split(xkcd_all)
    xkcd_by_rgb = {_rgb_tuple(sample['rgb']): sample for sample in xkcd_all}
    for sample in xkcd_all:
        sample['xkcd_split'] = ('test' if sample in xkcd_test else 'train')
    audit = load_audit()
    proxy_train, proxy_report = build_proxy_train(audit, xkcd_by_rgb)
    dev, dev_duplicates = build_dev_samples(audit, xkcd_by_rgb)
    for sample in xkcd_all:
        sample.pop('xkcd_split', None)
    train = _merge_train(xkcd_train, proxy_train)
    train, dedup = _dedupe_groups(train)
    proxy_report['dedup'] = dedup
    proxy_report['proxy_train_samples'] = sum(1 for sample in train
                                              if sample['source'] == 'proxy')
    _require(len(xkcd_train) == 751, f'xkcd train 应为 751 条，实际 {len(xkcd_train)}')
    check_achromatic(train, allowed_tones, allowed_modifiers)

    baseline_rows = _baseline_rows(xkcd_train, dev)
    chosen, configs, matrix = _select_candidates(
        train, dev, baseline_rows, audit, allowed_tones, allowed_modifiers)
    selected_config = configs[(chosen['structure'], chosen['k'])]
    dev_rows = _dev_rows(train, dev, selected_config, chosen['structure'],
                         chosen['k'], allowed_tones, allowed_modifiers)
    regressions = _stratified_regressions(dev_rows, baseline_rows)
    bootstrap = _bootstrap(dev, dev_rows)
    source = _source_payload(len(names), excluded, audit, proxy_report, len(dev))
    source['proxy']['dev_duplicates'] = dev_duplicates
    version = _model_version(source, chosen['structure'], chosen['k'], selected_config)
    model_payload = _model_payload(chosen['structure'], chosen['k'], selected_config,
                                   train, allowed_tones, allowed_modifiers,
                                   source, version)
    report = _report_payload(model_payload, dev_rows, chosen, matrix,
                             regressions, bootstrap, audit['acceptance'], _now())
    write_json(MODEL_PATH, model_payload)
    write_json(REPORT_PATH, report)
    print(f'模型已写入 {MODEL_PATH.name}: version={version}, '
          f'structure={chosen["structure"]}, k={chosen["k"]}, train={len(train)}')
    print(f'dev: 确定覆盖 {report["dev"]["determinate_coverage"]}, '
          f'错误率 {report["dev"]["family_error"]}, '
          f'不确定覆盖 {report["dev"]["uncertain_coverage"]}, '
          f'验收 {"通过" if report["acceptance"]["pass"] else "未通过"}')


def check_achromatic(train: list[dict[str, Any]], allowed_tones: dict[str, list[str]],
                     allowed_modifiers: dict[str, list[str]]) -> None:
    """严格无彩色硬约束：全部 256 个 (v,v,v) 只能返回 black／white／gray 候选"""
    baseline = {'family_margin': 0.0, 'low_chroma_c_max': 0.0,
                'tone_margin': 0.0}
    model = naming.KnnColorModel(
        _payload(PREFERRED_STRUCTURE, K_CANDIDATES[0], baseline, train,
                 allowed_tones, allowed_modifiers), 'constraint')
    for value in range(256):
        output = model.classify((value, value, value))
        candidates = set(output['candidate_family_weights'])
        _require(candidates <= set(ACHROMATIC_FAMILIES),
                 f'无彩轴 {value} 返回有彩候选: {sorted(candidates)}')
        _require(output['technical_hue_id'] is None,
                 f'无彩轴 {value} 返回技术色相: {output["technical_hue_id"]}')
        _require(output['status'] != 'uncertain' or output['family_id'] is None,
                 f'无彩轴 {value} 的 uncertain 泄露 family_id')


def _baseline_rows(xkcd_train: list[dict[str, Any]],
                   dev: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """旧模型基线：只用 xkcd train、全样本 k=8 逆距离投票，不加无彩约束与三态

    这里只复现旧模型的 family 输出，因为分层退化比较只用 family 真值；
    旧模型的 tone／修饰不是本比较的指标。
    """
    labels = np.asarray([sample['oklab'] for sample in xkcd_train], dtype=np.float64)
    families = [str(sample['family_id']) for sample in xkcd_train]
    rows: list[dict[str, Any]] = []
    for sample in dev:
        lab = color_space.srgb255_to_oklab(tuple(sample['rgb']))
        distances = np.linalg.norm(labels - lab, axis=1)
        nearest = np.argsort(distances, kind='stable')[:K_CANDIDATES[0]]
        weights = 1.0 / (distances[nearest] + KNN_EPS)
        totals: dict[str, float] = defaultdict(float)
        for index, weight in zip(nearest, weights):
            totals[families[int(index)]] += float(weight)
        family = min(totals, key=lambda name: (-totals[name], name))
        rows.append({'sample': sample,
                     'output': {'family_id': family, 'status': 'named'}})
    return rows


def _now() -> str:
    from datetime import datetime
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _clean(value: object) -> object:
    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, (np.floating, float)):
        return _round6(float(value))
    return value


def write_json(path: Path, payload: dict) -> None:
    text = json.dumps(_clean(payload), ensure_ascii=False, sort_keys=True, indent=2) + '\n'
    with path.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(text)


if __name__ == '__main__':
    build()