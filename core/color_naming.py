"""感知色名模型与 HSB 十二段技术色名

技术色相名只描述色相轴，不替代感知色名；感知色名由最终 sRGB 三元组
经离线 OKLab kNN 模型计算，保证名称与显示的色块来自同一个数值输入。
模型数据位于 color_data/naming/color_name_model.json，延迟加载且加载后只读。

输出为 schema 2 三态契约：family 稳定且修饰稳定为 named，family 稳定但
修饰竞争为 broad，family 竞争或证据不足为 uncertain。严格无彩色先在
black／white／gray 训练候选内取近邻，再投票，不先取全模型的最近 k 个。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Sequence
from typing import TypeVar

import numpy as np

from .color_data import get_base_path
from .color_space import oklab_to_lch, srgb255_to_oklab, srgb_hsb_hue

# ==================== 色名映射（主项目 HSB 12 色环标准） ====================

# HSB 色相角每 30° 一段，色名 id 居中（0°=red、30°=orange_red ... 330°=purple_red），
# 与 locales 既有 color_wheel.hue_* 词条一一对应
_HUE_NAMES = ('red', 'orange_red', 'yellow', 'yellow_green', 'green', 'cyan_green',
              'cyan', 'cyan_blue', 'blue', 'purple', 'magenta', 'purple_red')

# 技术色名冷暖分组（近中性分区冷暖混合提示用，不参与感知命名）
PERCEPT_WARM_NAMES = ('red', 'orange_red', 'yellow', 'magenta', 'purple_red')   # 灰族暖侧 / 冷暖混合暖侧
PERCEPT_COOL_NAMES = ('cyan', 'cyan_blue', 'blue', 'purple')                    # 灰族冷侧 / 冷暖混合冷侧
PERCEPT_ZONE_MIX_MIN_PCT = 20.0  # 近中性分区冷暖双向提示：暖侧与冷侧 chroma 权重占比均超此

MODEL_RELATIVE_PATH = ('color_data', 'naming', 'color_name_model.json')
MODEL_SCHEMA_VERSION = 2
ACHROMATIC_FAMILIES = ('black', 'white', 'gray')
# 模型 JSON 的 OKLab 保留 6 位小数，精确命中训练样本会留下 1e-6 内残差
EXACT_MATCH_EPSILON = 1e-6

_LabelT = TypeVar('_LabelT')


def hue_name(hue: float) -> str:
    """HSB 色相角（度）转主项目 12 色名 id"""
    return _HUE_NAMES[int(((hue + 15.0) % 360.0) // 30.0)]


class KnnColorModel:
    """只读 kNN 模型：加载时把训练样本转成数组，推理期不再修改共享数据"""

    def __init__(self, payload: dict, version: str) -> None:
        self.version = version
        self.structure = str(payload['structure'])
        self.k = int(payload['k'])
        self.eps = float(payload['knn_eps'])
        self.thresholds = {key: float(value)
                           for key, value in payload['status_thresholds'].items()}
        self.low_chroma_max = float(payload['low_chroma']['chroma_max'])
        self.allowed_tones: dict[str, list[str]] = payload['allowed_tones']
        self.allowed_modifiers: dict[str, list[str]] = payload['allowed_hue_modifiers']
        samples = payload['samples']
        self.oklab = np.asarray([sample['oklab'] for sample in samples], dtype=np.float64)
        self.families = np.asarray([str(sample['family_id']) for sample in samples])
        self.tones = [sample['tone_id'] for sample in samples]
        self.modifiers = [sample['hue_modifier_id'] for sample in samples]
        self.has_labels = np.asarray([bool(sample['has_modifier_labels'])
                                      for sample in samples], dtype=bool)
        self.achromatic = np.isin(self.families,
                                  np.asarray(ACHROMATIC_FAMILIES, dtype=object))

    def classify(self, rgb: tuple[int, int, int]) -> dict:
        """按当前模型判定一个最终 sRGB 三元组"""
        return _classify(self, rgb)


_model_lock = threading.Lock()
_model_cache: tuple[tuple[int, int], KnnColorModel] | None = None


def _dump_version(payload: dict, path: str) -> str:
    """模型版本：优先取 JSON 的 version 字段，缺失时取文件 SHA256 前 12 位"""
    version = payload.get('version')
    if isinstance(version, str) and version:
        return version
    with open(path, 'rb') as handle:
        return hashlib.sha256(handle.read()).hexdigest()[:12]


def _load_model() -> KnnColorModel:
    """按文件修改时间与大小延迟加载模型；文件变化后重新读取"""
    global _model_cache
    path = os.path.join(get_base_path(), *MODEL_RELATIVE_PATH)
    stat = os.stat(path)
    signature = (stat.st_mtime_ns, stat.st_size)
    cached = _model_cache
    if cached is not None and cached[0] == signature:
        return cached[1]

    with _model_lock:
        cached = _model_cache
        if cached is not None and cached[0] == signature:
            return cached[1]
        with open(path, 'r', encoding='utf-8') as handle:
            payload = json.load(handle)
        if (not isinstance(payload, dict) or payload.get('model_type') != 'oklab_knn'
                or payload.get('schema_version') != MODEL_SCHEMA_VERSION):
            raise ValueError(f'色名模型格式不支持: {path}')
        model = KnnColorModel(payload, _dump_version(payload, path))
        _model_cache = (signature, model)
        return model


def get_naming_model_version() -> str:
    """当前色名模型版本（缓存键用，模型文件更换后随之变化）"""
    return _load_model().version


def _vote(labels: Sequence[_LabelT], indices: np.ndarray,
          weights: np.ndarray) -> dict[_LabelT, float]:
    """近邻标签逆距离加权投票，返回各标签的权重份额"""
    totals: dict[_LabelT, float] = {}
    for index, weight in zip(indices, weights):
        label = labels[int(index)]
        totals[label] = totals.get(label, 0.0) + float(weight)
    total = sum(totals.values())
    return {label: value / total for label, value in totals.items()}


def _ranked(probabilities: dict[_LabelT, float]) -> list[tuple[_LabelT, float]]:
    """按权重降序、标签字典序稳定排序；None 置后"""
    return sorted(probabilities.items(),
                  key=lambda item: (-item[1], '' if item[0] is None else str(item[0])))


def _margin(ranked: list[tuple[_LabelT, float]]) -> float | None:
    """主次权重差；只有一个候选时没有竞争，返回 None"""
    if len(ranked) < 2:
        return None
    return ranked[0][1] - ranked[1][1]


def _window(model: KnnColorModel, rgb: tuple[int, int, int],
            achromatic: bool) -> tuple[dict[str, float], np.ndarray, np.ndarray, np.ndarray]:
    """按输入类型选候选集合，逐样本算距离后取最近的 k 个"""
    lab = srgb255_to_oklab(rgb)
    candidate_mask = model.achromatic if achromatic else np.ones(len(model.families), dtype=bool)
    candidate_indices = np.flatnonzero(candidate_mask)
    distances = np.linalg.norm(model.oklab[candidate_indices] - lab, axis=1)
    count = min(model.k, len(candidate_indices))
    local = np.argsort(distances, kind='stable')[:count]
    weights = 1.0 / (distances[local] + model.eps)
    return (_vote([str(family) for family in model.families[candidate_indices]],
                  local, weights),
            candidate_indices[local], distances[local], weights)


def _modifier_margin(model: KnnColorModel, family_id: str, global_indices: np.ndarray,
                     weights: np.ndarray) -> tuple[dict[str, float],
                                                   dict[str | None, float]]:
    """在支持主色系且有完整修饰标签的近邻中投票；无支持时返回空字典"""
    members = [(int(index), float(weight)) for index, weight in zip(global_indices, weights)
               if model.has_labels[int(index)] and model.families[int(index)] == family_id]
    if not members:
        return {}, {}
    indices = np.asarray([index for index, _ in members])
    member_weights = np.asarray([weight for _, weight in members])
    tones = _vote(model.tones, indices, member_weights)
    modifiers = _vote(model.modifiers, indices, member_weights)
    return tones, modifiers


def _status(model: KnnColorModel, family_ranked: list[tuple[str, float]],
            effective_ratio: float, nearest_distance: float, chroma: float,
            achromatic: bool) -> tuple[str, list[str]]:
    """按冻结阈值判定 three-state；原因只取冻结词表内的四项"""
    reasons: list[str] = []
    margin = _margin(family_ranked)
    if ((margin is not None and margin < model.thresholds['family_margin'])
            or family_ranked[0][1] < model.thresholds['family_top_weight']):
        reasons.append('family_competition')
    # 有效样本数低有两种成因：权重集中在一两个近邻，或近邻整体稀疏。
    # 精确命中训练样本时是前者，不能记为稀疏证据。
    if (effective_ratio < model.thresholds['effective_samples_per_k']
            and nearest_distance > EXACT_MATCH_EPSILON):
        reasons.append('sparse_neighbors')
    if not achromatic and chroma <= model.low_chroma_max:
        # 低彩输入不另换近邻：只要求有彩色系相对无彩候选保持同一主次差阈值，
        # 否则记 low_chroma_boundary，避免在灰／有彩边界给出确定名称。
        achromatic_weight = sum(weight for family, weight in family_ranked
                                if family in ACHROMATIC_FAMILIES)
        if (family_ranked[0][0] not in ACHROMATIC_FAMILIES
                and family_ranked[0][1] - achromatic_weight
                < model.thresholds['family_margin']):
            reasons.append('low_chroma_boundary')
    return ('uncertain' if reasons else 'named'), reasons


def _modifier_state(model: KnnColorModel, family_id: str, global_indices: np.ndarray,
                    weights: np.ndarray) -> tuple[str, str | None, str | None, float | None,
                                                  float | None, list[str]]:
    """M1：只在支持该主色系且有完整修饰标签的近邻中投票；不足回退 broad"""
    tones, modifiers = _modifier_margin(model, family_id, global_indices, weights)
    if not tones:
        return 'broad', None, None, None, None, ['modifier_competition']
    tone_ranked = _ranked(tones)
    modifier_ranked = _ranked(modifiers)
    tone_margin = _margin(tone_ranked)
    modifier_margin = _margin(modifier_ranked)
    tone_id = tone_ranked[0][0]
    if (tone_id not in model.allowed_tones.get(family_id, ('none',))
            or (tone_margin is not None
                and tone_margin < model.thresholds['tone_margin'])):
        return 'broad', None, None, tone_margin, modifier_margin, ['modifier_competition']
    modifier_id = modifier_ranked[0][0]
    if (modifier_id is not None
            and (modifier_id == family_id
                 or modifier_id not in model.allowed_modifiers.get(family_id, ())
                 or (modifier_margin is not None
                     and modifier_margin < model.thresholds['tone_margin']))):
        return 'broad', None, None, tone_margin, modifier_margin, ['modifier_competition']
    return 'named', tone_id, modifier_id, tone_margin, modifier_margin, []


def _independent_modifier(model: KnnColorModel, family_id: str, global_indices: np.ndarray,
                          weights: np.ndarray) -> tuple[str, str | None, str | None,
                                                            float | None, float | None,
                                                            list[str]]:
    """M0：只在有完整修饰标签的近邻中独立投票 tone 与修饰，越界按允许集合投影"""
    labelled = [position for position, index in enumerate(global_indices)
                if model.has_labels[int(index)]]
    if not labelled:
        return 'broad', None, None, None, None, ['modifier_competition']
    label_indices = global_indices[labelled]
    label_weights = weights[labelled]
    tone_ranked = _ranked(_vote(model.tones, label_indices, label_weights))
    modifier_ranked = _ranked(_vote(model.modifiers, label_indices, label_weights))
    tone_margin = _margin(tone_ranked)
    modifier_margin = _margin(modifier_ranked)
    if tone_margin is not None and tone_margin < model.thresholds['tone_margin']:
        return 'broad', None, None, tone_margin, modifier_margin, ['modifier_competition']
    tone_id = tone_ranked[0][0]
    if tone_id not in model.allowed_tones.get(family_id, ('none',)):
        tone_id = 'none'
    modifier_id = modifier_ranked[0][0]
    if (modifier_id is not None and (modifier_id == family_id
            or modifier_id not in model.allowed_modifiers.get(family_id, ()))):
        return 'broad', None, None, tone_margin, modifier_margin, ['modifier_competition']
    if modifier_margin is not None and modifier_margin < model.thresholds['tone_margin']:
        return 'broad', None, None, tone_margin, modifier_margin, ['modifier_competition']
    return 'named', tone_id, modifier_id, tone_margin, modifier_margin, []


def _empty_name() -> dict:
    return {
        'family_id': None,
        'tone_id': None,
        'hue_modifier_id': None,
        'technical_hue_id': None,
    }


def _name_payload(status: str, names: dict, family_probs: dict[str, float],
                  reasons: list[str], evidence: dict) -> dict:
    """按 schema 2 字段组装返回结构；uncertain 时不泄露任何名称字段"""
    return {
        'schema_version': MODEL_SCHEMA_VERSION,
        'status': status,
        'family_id': names['family_id'],
        'tone_id': names['tone_id'],
        'hue_modifier_id': names['hue_modifier_id'],
        'candidate_family_weights': {family: float(weight)
                                     for family, weight in _ranked(family_probs)},
        'uncertainty_reasons': reasons,
        'evidence': evidence,
        'technical_hue_id': names['technical_hue_id'],
    }


def _classify(model: KnnColorModel, rgb: tuple[int, int, int]) -> dict:
    """单次判定：候选集合、状态阈值与修饰证据都只来自模型 JSON"""
    achromatic = rgb[0] == rgb[1] == rgb[2]
    family_probs, global_indices, distances, weights = _window(model, rgb, achromatic)
    family_ranked = _ranked(family_probs)
    chroma = float(oklab_to_lch(srgb255_to_oklab(rgb))[1])
    effective = float(weights.sum() ** 2 / np.square(weights).sum())
    effective_ratio = effective / model.k
    nearest_distance = float(distances.min())
    status, reasons = _status(model, family_ranked, effective_ratio,
                              nearest_distance, chroma, achromatic)
    family_id = family_ranked[0][0]
    evidence = {
        'source': 'achromatic_constrained' if achromatic else 'oklab_knn',
        'family_top_weight': float(family_ranked[0][1]),
        'family_margin': _margin(family_ranked),
        'tone_margin': None,
        'modifier_margin': None,
        'effective_samples': effective,
        'nearest_distance': nearest_distance,
        'window_distance': float(distances.max()),
    }
    if status == 'uncertain':
        return _name_payload('uncertain', _empty_name(), family_probs, reasons, evidence)

    namer = _independent_modifier if model.structure == 'M0' else _modifier_state
    status, tone_id, modifier_id, tone_margin, modifier_margin, reasons = namer(
        model, family_id, global_indices, weights)
    evidence['tone_margin'] = tone_margin
    evidence['modifier_margin'] = modifier_margin
    technical_hue_id = None
    if not achromatic:
        srgb = np.asarray(rgb, dtype=np.float64) / 255.0
        technical_hue_id = hue_name(float(srgb_hsb_hue(srgb)))
    if status == 'broad':
        names = _empty_name()
        names['family_id'] = family_id
        names['technical_hue_id'] = technical_hue_id
        return _name_payload('broad', names, family_probs, reasons, evidence)

    names = _empty_name()
    names['family_id'] = family_id
    names['tone_id'] = tone_id
    names['hue_modifier_id'] = modifier_id
    names['technical_hue_id'] = technical_hue_id
    return _name_payload('named', names, family_probs, reasons, evidence)


def classify_color_name(rgb: tuple[int, int, int]) -> dict:
    """最终 sRGB 0~255 三元组 → schema 2 三态感知色名

    Args:
        rgb: 与绘制色块相同的最终整数 RGB 三元组

    Returns:
        dict: schema_version／status／family_id／tone_id／hue_modifier_id／
        candidate_family_weights／uncertainty_reasons／evidence／technical_hue_id
    """
    return _classify(_load_model(), rgb)