"""色彩分布分析服务模块（OKLCH 引擎）

回答摄影师的四个问题：色偏、分区调色、配色结构、主色卡，
附冷暖倾向与彩度分布。

设计原则：
- 用 OKLab / OKLCH 取代 HSV，暗部噪点的 chroma 天然趋近 0，无需防御代码
- 用 chroma 加权取代硬阈值过滤，用环形合矢量长度 R 取代人为置信度
- 纯 NumPy 向量化，无逐像素 Python 循环；明度分区与采样步长复用 core.color
  的同一套实现（该模块另供界面使用，因此本模块间接依赖 PySide6）
- 结论输出 label_key + label_args（色名/档名均为 id），成品文案由 UI 层
  经 locales 词条翻译，引擎不内嵌任何语言的成品文案

入参约定：主程序图片加载层已完成 ICC→sRGB 归一，本模块不做 ICC 转换。
"""

from __future__ import annotations

import math

import numpy as np
from PIL import Image

from .cache_base import BaseCache
from .color import (
    calculate_luminance_from_array,
    get_luminance_sample_step,
    luminance_zone_pcts,
)
from .color_naming import (
    MODEL_SCHEMA_VERSION,
    PERCEPT_COOL_NAMES,
    PERCEPT_WARM_NAMES,
    PERCEPT_ZONE_MIX_MIN_PCT,
    classify_color_name,
    get_naming_model_version,
    hue_name,
)
from .color_space import (
    oklab_to_lch,
    oklab_to_srgb,
    oklab_to_srgb_float,
    srgb_hsb_hue,
    srgb_to_oklab,
)

# ==================== 阈值常量（验证集标定后冻结） ====================

MAX_DIM = 1024                    # 降采样长边上限（约 1M 像素）

# 色偏检测（双证据 + 三态语义）
CAST_CHROMA_CAP = 0.05            # 近中性候选 chroma 上限（与 P30 取小）
CAST_L_LOW = 0.2                  # 候选像素明度下限（排除死黑）
CAST_L_HIGH = 0.9                 # 候选像素明度上限（排除死白）
CAST_CANDIDATE_MIN_PCT = 5.0      # 候选占比低于此值证据一不可用
CAST_WEAK = 0.01                  # 轻微偏色下限（证据一尺度）
CAST_STRONG = 0.03                # 明显偏色下限（证据一尺度）
CAST_REF_BRIGHT_Q = (0.75, 0.98)  # 证据二亮部参照带（L 秩分位，Cheng 2014 简化）
CAST_REF_DARK_Q = (0.005, 0.10)   # 亮带空时的暗部参照带回退（如极端高调图）
CAST_REF_CLIP_L = 0.985           # 参照带排除剪切白（a/b 被剪切压缩到 0）
CAST_REF_BLACK_L = 0.05           # 暗带排除死黑
CAST_REF_CHROMA_CAP = 0.08        # 参照带低彩上限（排除高彩场景内容）
CAST_REF_MIN_PX = 50              # 参照带最少像素数，不足视为空带
CAST_REF_WEAK = 0.01              # 证据二轻微偏色下限（参照带含近剪切高光，
CAST_REF_STRONG = 0.02            # 偏移幅度系统性压缩，等级阈值按组 4 单独标定）
CAST_AGREE_MAX_DEG = 60.0         # 双证据方向夹角上限，超过视为结论相悖
CAST_OVERRIDE_CONC = 5.0          # 参照带 D/σ 达此值才可否决证据一 / 暗带才可用
CAST_SKY_HUE = (225.0, 262.0)     # 天空蓝色相区（OKLab ab 角）：蓝天/雪地与冷
                                  # 偏移统计同构，此区内的参照带不得否决证据一
CAST_WB_RESID_MAX = 0.09          # 参照带救援/否决路径下，去除检出偏移后残差
                                  # 彩度 P50 低于此判白平衡偏差，否则判风格化
                                  # （极高彩场景的参照带多为场景内容而非中性面）

# 分区调色（平滑隶属度）
ZONE_DARK_MAX = 0.35              # 暗部过渡带中心（OKLab L）
ZONE_BRIGHT_MIN = 0.7            # 亮部过渡带中心
ZONE_TRANSITION = 0.08            # smoothstep 过渡带半宽（验证集标定项）
ZONE_MEMBER_MIN = 0.01            # 隶属度低于此的像素不参与该区统计（省算力）
ZONE_NEUTRAL_CHROMA = 0.02        # 低于此加权彩度视为无染色
ZONE_MIN_R = 0.4                  # 环形合矢量长度低于此视为色相分散
ZONE_MIN_PCT = 2.0                # 分区占比低于此标"内容极少"

# 色相直方图与找峰（色相群与配色结构共用）
HUE_BINS = 72                     # 色相直方图 bin 数（每 bin 5°）
HUE_SMOOTH_SIGMA = 10.0           # 环形高斯平滑标准差（度）

# 色相群（固定种子分层抽样 + 固定格命名估算；口径版本整体冻结）
HUE_GROUP_SAMPLE_LONG_EDGE = 1024        # 分层抽样长边预算（原像素坐标网格）
HUE_GROUP_SAMPLE_SEED = 0                # 空间分层抽样固定种子
HUE_GROUP_NEUTRAL_CHROMA = 0.02          # 可见彩色 chroma 下限（含边界）
HUE_GROUP_DARK_L = 0.08                  # 可见彩色明度下限（含边界）
HUE_GROUP_MAX_DISTANCE = 60.0            # 成员距所属峰中心的最大 OKLCH 角距（度）
HUE_GROUP_GRID_STEP = 0.03               # 固定格绝对 OKLab 步长（构成估算）
HUE_GROUP_MIN_AREA_PCT = 2.0             # 群／类别保留面积下限（%）
HUE_GROUP_MIN_CHROMA_PCT = 3.0           # 群／类别保留 chroma 下限（%）
HUE_GROUP_DIRECTION_MIN_RESULTANT = 0.1  # 方向段合成向量长度下限
HUE_GROUP_NEUTRAL_L_GROUPS = 5           # 近中性及极暗内容的明度等距组数
HUE_GROUP_ALGORITHM_VERSION = 2          # 口径版本，参与结果缓存键

# 配色结构（Matsuda 模板拟合，验证集标定项）
HARMONY_FIT_GOOD = 14.5           # 拟合达标基线（度）：各模板达标线按覆盖宽度折减
                                  # line = GOOD * (1 - 扇区总宽/360)，宽模板须拟合得
                                  # 更好才算数；全部不达标判"自由配色 / 复杂"
HARMONY_FIT_MAX = 15.0            # 置信度尺度：confidence = 1 - E / MAX
HARMONY_SECTOR_BALANCE = 0.25     # 双扇区模板弱扇区质量须 >= 强扇区的此比例，
                                  # 防近空扇区白嫖单色分布

# 全局灰调判定（边界分支）
ACHROMATIC_EPS = 0.005            # 平均 chroma 低于此判黑白/灰调

# 色名构成（分区调色条用）
COMP_MIN_PCT = 1.0                # 色名区域 chroma 权重占比下限（%）
COMP_MIN_AREA_PCT = 2.0           # 或：可见彩度面积占比下限（%）
COMP_VISIBLE_CHROMA = 0.02        # 可见彩度下限：面积口径只计高于此的像素
                                  # chroma 口径的段代表值也只在其上计算
COMP_MAX = 4                      # 最多输出构成条目数

# 冷暖倾向
WARM_HUE = 55.0                   # 暖极色相角（OKLCH 橙）
WARMTH_STRONG = 0.5              # 明显偏冷暖阈值
WARMTH_WEAK = 0.15               # 偏冷暖阈值

# 彩度分布
CHROMA_LOW_MAX = 0.05             # 低饱和上限（P50）
CHROMA_HIGH_MIN = 0.12            # 高饱和下限（P50）

# 主色卡（bin 初始化去随机）
PALETTE_K = 6                     # 聚类数上限（合并后自适应输出 3~6 个）
PALETTE_L_SCALE = 0.3             # 聚类时明度轴降权，避免纯色渐变图只按明度切分
PALETTE_BIN_STEP = 0.02           # OKLab 网格 bin 步长（降权特征空间）
PALETTE_INIT_MIN_DIST = 0.05      # 初始化距离抑制半径（已选中心邻域内不再选）
PALETTE_MERGE_DE = 0.04           # 聚类后中心合并阈值（未降权 ΔE_OK）

# 彩色度（Hasler & Süsstrunk 2003 心理物理七档）
COLORFULNESS_BOUNDS = (15.0, 33.0, 45.0, 59.0, 82.0, 109.0)
COLORFULNESS_KEYS = ('colorfulness_none', 'colorfulness_slight',
                     'colorfulness_moderate', 'colorfulness_medium_high',
                     'colorfulness_strong', 'colorfulness_high',
                     'colorfulness_extreme')

# 色轮密度图可视化（随结果缓存）
WHEEL_HUE_BINS = 72        # 色轮角度 bin 数（每 bin 5°，HSB 色相）
WHEEL_CHROMA_BINS = 24     # 色轮半径 bin 数（OKLCH chroma）
WHEEL_CHROMA_MAX = 0.35    # 色轮半径上限（chroma 裁剪）


def _neutral_zone_mix(comp: list[dict]) -> bool:
    """近中性分区是否存在可感知的冷暖双向成分

    暖侧与冷侧的 chroma 权重占比均超 PERCEPT_ZONE_MIX_MIN_PCT 时，
    说明"整体近中性"掩盖了内部冷暖抵消结构（如蓝灰地面 + 暖棕阴影）。
    近中性分区可见彩度像素稀少，用权重口径（少数着色像素的色相分布）
    而非面积口径衡量方向对立。
    """
    warm = sum(c['weight_pct'] for c in comp if c['name'] in PERCEPT_WARM_NAMES)
    cool = sum(c['weight_pct'] for c in comp if c['name'] in PERCEPT_COOL_NAMES)
    return warm >= PERCEPT_ZONE_MIX_MIN_PCT and cool >= PERCEPT_ZONE_MIX_MIN_PCT


# ==================== 环形统计工具 ====================

def circular_stats(h_deg: np.ndarray, weights: np.ndarray) -> tuple[float, float]:
    """加权环形平均色相与合矢量长度 R

    Returns:
        (平均色相角[度], R)。总权重为 0 时返回 (nan, 0.0)。
    """
    total = float(weights.sum())
    if total <= 0:
        return math.nan, 0.0
    rad = np.radians(h_deg)
    x = float(np.sum(weights * np.cos(rad)))
    y = float(np.sum(weights * np.sin(rad)))
    R = math.hypot(x, y) / total
    mean_hue = math.degrees(math.atan2(y, x)) % 360.0
    return mean_hue, R


def circular_diff(a: float, b: float) -> float:
    """两色相角的环形最小夹角（0~180 度）"""
    d = abs((a - b) % 360.0)
    return min(d, 360.0 - d)


# ==================== 各模块 ====================

def _cast_evidence(a: np.ndarray, b: np.ndarray, C: np.ndarray, L: np.ndarray) -> dict:
    """双证据统计量（供 analyze_cast 判定与标定脚本复用）

    证据一：近中性候选像素 a/b 均值（经典白平衡参照）；
    证据二：亮部参照带（L 秩分位带∩低彩，Cheng JOSA A 2014 亮暗投影
    思想的简化版），高光多为受光中性面，不依赖证据一的候选阈值，
    覆盖白纸 L>0.9 被排除、伪中性候选报反的场景；亮带空（如极端
    高调图全剪切）时回退暗部参照带。
    等效圆统计（Gasparini）：参照集均值距 D 与散布半径 σ 之比高 →
    参照整体平移（干净的偏移签名），低 → 参照本身杂散（不可信）。
    """
    # 证据一：近中性候选
    p30 = float(np.percentile(C, 30))
    chroma_cap = min(p30, CAST_CHROMA_CAP)
    mask = (C < chroma_cap) & (L > CAST_L_LOW) & (L < CAST_L_HIGH)
    candidate_pct = float(mask.mean() * 100.0)
    ev1_ok = candidate_pct >= CAST_CANDIDATE_MIN_PCT

    def _stats(sel: np.ndarray) -> tuple[tuple[float, float], float]:
        va, vb = float(a[sel].mean()), float(b[sel].mean())
        sigma = math.hypot(float(a[sel].std()), float(b[sel].std()))
        d = math.hypot(va, vb)
        return (va, vb), (d / sigma if sigma > 1e-9 else math.inf)

    v1, conc1 = _stats(mask) if ev1_ok else ((0.0, 0.0), 0.0)

    # 证据二：亮部参照带，排除剪切白（a/b 被剪切压缩）与高彩内容
    q_lo, q_hi = np.quantile(L, CAST_REF_BRIGHT_Q)
    band = (L >= q_lo) & (L <= min(q_hi, CAST_REF_CLIP_L)) & (C < CAST_REF_CHROMA_CAP)
    ref_dark = False
    if band.sum() < CAST_REF_MIN_PX:
        d_lo, d_hi = np.quantile(L, CAST_REF_DARK_Q)
        band = (L >= max(d_lo, CAST_REF_BLACK_L)) & (L <= d_hi) & (C < CAST_REF_CHROMA_CAP)
        ref_dark = True
    ev2_ok = int(band.sum()) >= CAST_REF_MIN_PX
    v2, conc2 = _stats(band) if ev2_ok else ((0.0, 0.0), 0.0)

    return {
        'v1': v1, 'ev1_ok': ev1_ok, 'candidate_pct': candidate_pct, 'conc1': conc1,
        'v2': v2, 'ev2_ok': ev2_ok, 'conc2': conc2, 'ref_dark': ref_dark,
    }


def _vec_angle(u: tuple[float, float], v: tuple[float, float]) -> float:
    """两矢量夹角（度）0~180"""
    du = math.degrees(math.atan2(u[1], u[0]))
    dv = math.degrees(math.atan2(v[1], v[0]))
    return circular_diff(du, dv)


def _in_sky_hue(v: tuple[float, float]) -> bool:
    """矢量方向是否落在天空蓝色相区（蓝天/雪地与冷偏移统计同构）"""
    ang = math.degrees(math.atan2(v[1], v[0])) % 360.0
    return CAST_SKY_HUE[0] <= ang <= CAST_SKY_HUE[1]


def analyze_cast(a: np.ndarray, b: np.ndarray, C: np.ndarray, L: np.ndarray) -> dict:
    """色偏检测：双证据 + 三态语义

    三态：中性 / 白平衡偏差 / 风格化倾向。两者按证据结构区分：方向来自
    参照带对证据一的否决/救援（中性参照体系被破坏，白平衡错误的结构性
    签名）判白平衡偏差；双证据一致的整体色彩倾向（调色/固有色与 WB
    错误在统计上不可分，把判断留给摄影师）判风格化倾向。另保留双证据
    均不可用时的"不可判"态（kind='unknown'）。两证据方向一致为高置信，
    矛盾或仅单证据可用时降为低置信（UI 按 confidence<1 追加低置信后缀）。
    """
    ev = _cast_evidence(a, b, C, L)
    v1, v2 = ev['v1'], ev['v2']
    s1, s2 = math.hypot(*v1), math.hypot(*v2)

    # 证据二能否独立定方向：带有效且幅度达下限；暗带回退额外要求高度
    # 集中；天空蓝区方向仅在证据一在场时被封禁（蓝天/雪地不得否决
    # 中性候选的结论；证据一缺席时带是唯一线索，低置信报出）
    sky_block = ev['ev1_ok'] and _in_sky_hue(v2)
    decisive2 = (ev['ev2_ok'] and s2 >= CAST_REF_WEAK and not sky_block
                 and (not ev['ref_dark'] or ev['conc2'] >= CAST_OVERRIDE_CONC))

    verdict = None                     # (矢量, 强度, 明显档阈值, 是否参照带救援)
    if ev['ev1_ok']:
        if s1 >= CAST_WEAK:
            agree = (ev['ev2_ok'] and s2 >= CAST_REF_WEAK
                     and _vec_angle(v1, v2) <= CAST_AGREE_MAX_DEG)
            if agree:
                verdict, confidence = (v1, s1, CAST_STRONG, False), 1.0
            elif (decisive2 and ev['conc2'] >= CAST_OVERRIDE_CONC
                  and ev['conc2'] > ev['conc1']):
                # 证据二否决证据一（伪中性候选陷阱：候选被有色场景带偏）
                verdict, confidence = (v2, s2, CAST_REF_STRONG, True), 0.5
            else:
                verdict, confidence = (v1, s1, CAST_STRONG, False), 0.5
        elif decisive2 and ev['conc2'] >= CAST_OVERRIDE_CONC:
            # 候选报中性但参照带整体高度集中地偏移（候选漏抓真实偏色）
            verdict, confidence = (v2, s2, CAST_REF_STRONG, True), 0.5
        else:
            verdict, confidence = 'neutral', 1.0
    else:
        if decisive2:
            verdict, confidence = (v2, s2, CAST_REF_STRONG, True), 0.5
        elif ev['ev2_ok'] and not ev['ref_dark'] and s2 < CAST_REF_WEAK:
            verdict, confidence = 'neutral', 0.5
        else:
            verdict, confidence = 'unknown', 0.0

    if verdict == 'unknown':
        kind, strength, vector = 'unknown', 0.0, (0.0, 0.0)
        label_key, label_args = 'cast_unknown', {}
    elif verdict == 'neutral':
        kind, strength, vector = 'neutral', s1 if ev['ev1_ok'] else s2, v1 if ev['ev1_ok'] else v2
        label_key, label_args = 'cast_neutral', {}
    else:
        vector, strength, strong_thr, rescued = verdict
        level = 'weak' if strength < strong_thr else 'strong'
        direction = _cast_direction(*vector)
        # 三态区分（证据结构）：参照带救援/否决路径 = 白平衡错误签名；
        # 但去除偏移后仍极高彩的场景（如深蓝单色调）参照带多为场景
        # 内容，回归风格化；双证据一致的整体倾向一律报风格化倾向
        if rescued:
            resid = np.hypot(a - vector[0], b - vector[1])
            rescued = float(np.percentile(resid, 50)) < CAST_WB_RESID_MAX
        kind = 'wb_error' if rescued else 'styled'
        label_key = 'cast_wb_error' if rescued else 'cast_styled'
        label_args = {'level': level, 'direction': direction}

    return {
        'vector': vector,
        'vector2': v2,
        'strength': strength,
        'kind': kind,
        'confidence': confidence,
        'label_key': label_key,
        'label_args': label_args,
        'candidate_pct': ev['candidate_pct'],
    }


def _cast_direction(a: float, b: float) -> tuple[str, ...]:
    """由 a/b 符号组合出方向 id 元组（UI 逐个翻译后拼接）

    b>0 暖黄 / b<0 冷蓝 / a>0 品红 / a<0 绿
    """
    parts: list[str] = []
    if b > 0:
        parts.append('warm_yellow' if b >= abs(a) else 'yellow')
    elif b < 0:
        parts.append('cool_blue' if abs(b) >= abs(a) else 'blue')
    if a > 0:
        parts.append('magenta')
    elif a < 0:
        parts.append('green')
    if not parts:
        return ('neutral',)
    return tuple(parts[:2])


def _smoothstep(x: np.ndarray, edge0: float, edge1: float) -> np.ndarray:
    """标准 smoothstep：edge0 以下为 0，edge1 以上为 1，中间三次平滑过渡"""
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def analyze_zones(L: np.ndarray, C: np.ndarray, h_ok: np.ndarray,
                  hsb_h: np.ndarray) -> dict:
    """分区调色分析（split toning）

    每像素对暗/中/亮的隶属度用 smoothstep 过渡带（中心 L=0.35/0.7，
    半宽 ZONE_TRANSITION，三区隶属度和恒为 1），隶属度×chroma 双重加权；
    环形统计在 OKLCH 色相轴上做（感知均匀），展示角度/色名换算 HSB；
    构成统计直接在 HSB 轴上按 12 色名区域切分。

    每个分区另带两个规模字段：
    - visible_pct：可见彩面积占比，分母为分区内软隶属度之和（不是像素数、
      全图或硬分区），分子为其中 chroma 达 COMP_VISIBLE_CHROMA 的软隶属度
      之和；无软内容时为 None。不受构成阈值与 COMP_MAX 截断影响。
    - luminance_pct：硬分区占比占位，恒为 None；只有 analyze_color_distribution()
      在完整图上按 Rec.709 明度重算后替换，直接调用本函数的路径保留占位。
    """
    total = L.shape[0]
    w_bright = _smoothstep(L, ZONE_BRIGHT_MIN - ZONE_TRANSITION,
                           ZONE_BRIGHT_MIN + ZONE_TRANSITION)
    w_dark = 1.0 - _smoothstep(L, ZONE_DARK_MAX - ZONE_TRANSITION,
                               ZONE_DARK_MAX + ZONE_TRANSITION)
    memberships = {
        'dark': w_dark,
        'mid': 1.0 - w_dark - w_bright,
        'bright': w_bright,
    }

    zones: dict = {}
    for key, w_zone in memberships.items():
        pixel_pct = float(w_zone.sum()) / total * 100.0 if total else 0.0
        sel = w_zone > ZONE_MEMBER_MIN
        denom = float(w_zone[sel].sum())
        visible = sel & (C >= COMP_VISIBLE_CHROMA)
        visible_pct = (
            float(w_zone[visible].sum()) / denom * 100.0
            if denom > 0.0 else None
        )
        if not sel.any():
            zones[key] = _empty_zone(key, pixel_pct, visible_pct)
            continue

        wz = w_zone[sel]
        zc = C[sel]
        weight = wz * zc                       # 隶属度 × chroma 双重加权
        _, R = circular_stats(h_ok[sel], weight)
        # 展示色相：分区像素的 HSB 加权环形均值（与拾色器读数一致）
        mean_hue_hsb, _ = circular_stats(hsb_h[sel], weight)
        zone_chroma = float(weight.sum() / wz.sum())

        zones[key] = _zone_result(key, mean_hue_hsb, R, zone_chroma,
                                  pixel_pct, visible_pct)
        # 分区内部色彩构成（HSB 轴按色名区域统计，含 8.6 感知色名）
        if zone_chroma >= ZONE_NEUTRAL_CHROMA:
            zones[key]['composition'] = analyze_hue_composition(
                zc, hsb_h[sel], wz, L[sel], h_ok[sel])
        elif zones[key]['label_key'] == 'zone_neutral':
            # 8.6 补充：近中性分区若内部冷暖双向抵消，标记混合（UI 追加后缀词条）
            comp = analyze_hue_composition(zc, hsb_h[sel], wz, L[sel], h_ok[sel])
            if _neutral_zone_mix(comp):
                zones[key]['composition'] = comp
                zones[key]['mix'] = True
            else:
                zones[key]['composition'] = []
        else:
            zones[key]['composition'] = []

    return zones


def _empty_zone(key: str, pixel_pct: float, visible_pct: float | None) -> dict:
    """隶属度全为 0 的空分区（如无暗部像素的高调图）"""
    return {
        'hue': None, 'hue_name': None, 'R': 0.0, 'chroma': 0.0,
        'pixel_pct': pixel_pct, 'visible_pct': visible_pct,
        'luminance_pct': None,
        'label_key': 'zone_no_pixels',
        'label_args': {'zone': key}, 'mix': False, 'composition': [],
    }


def _zone_result(key: str, hue_hsb: float, R: float, chroma: float,
                 pixel_pct: float, visible_pct: float | None) -> dict:
    """单分区结论判定（hue_hsb 为展示角）"""
    hsb = hue_hsb if not math.isnan(hue_hsb) else None
    if pixel_pct < ZONE_MIN_PCT:
        valid = chroma >= ZONE_NEUTRAL_CHROMA and R >= ZONE_MIN_R and hsb is not None
        return {
            'hue': hsb if valid else None,
            'hue_name': hue_name(hsb) if valid else None,
            'R': R, 'chroma': chroma, 'pixel_pct': pixel_pct,
            'visible_pct': visible_pct, 'luminance_pct': None,
            'label_key': 'zone_scarce', 'label_args': {'zone': key}, 'mix': False,
        }

    if chroma < ZONE_NEUTRAL_CHROMA:
        return {
            'hue': None, 'hue_name': None, 'R': R, 'chroma': chroma,
            'pixel_pct': pixel_pct,
            'visible_pct': visible_pct, 'luminance_pct': None,
            'label_key': 'zone_neutral', 'label_args': {'zone': key}, 'mix': False,
        }
    if R < ZONE_MIN_R:
        return {
            'hue': None, 'hue_name': None, 'R': R, 'chroma': chroma,
            'pixel_pct': pixel_pct,
            'visible_pct': visible_pct, 'luminance_pct': None,
            'label_key': 'zone_scattered', 'label_args': {'zone': key}, 'mix': False,
        }
    cn = hue_name(hsb)
    return {
        'hue': hsb, 'hue_name': cn, 'R': R, 'chroma': chroma,
        'pixel_pct': pixel_pct,
        'visible_pct': visible_pct, 'luminance_pct': None,
        'label_key': 'zone_tinted', 'label_args': {'zone': key, 'hue': cn}, 'mix': False,
    }


def _circular_gaussian_smooth(hist: np.ndarray, sigma_bins: float) -> np.ndarray:
    """首尾相接的环形高斯平滑"""
    radius = max(1, math.ceil(sigma_bins * 3))
    offsets = np.arange(-radius, radius + 1)
    kernel = np.exp(-(offsets ** 2) / (2 * sigma_bins ** 2))
    kernel /= kernel.sum()

    out = np.zeros_like(hist)
    for k, off in zip(kernel, offsets):
        out += k * np.roll(hist, off)
    return out


def _find_circular_peaks(arr: np.ndarray) -> list[int]:
    """环形局部极大值下标"""
    n = len(arr)
    peaks = []
    for i in range(n):
        left = arr[(i - 1) % n]
        right = arr[(i + 1) % n]
        if arr[i] > left and arr[i] >= right and arr[i] > 0:
            peaks.append(i)
    return peaks


def _rep_rgb(rep_l: float, rep_c: float, rep_h_ok: float) -> tuple[int, int, int]:
    """段代表 OKLCH → sRGB 0~255 三元组（超界由 oklab_to_srgb_float 裁剪）"""
    a = rep_c * math.cos(math.radians(rep_h_ok))
    b = rep_c * math.sin(math.radians(rep_h_ok))
    srgb = oklab_to_srgb_float(np.array([[rep_l, a, b]], dtype=np.float64))
    r, g, b = (srgb[0] * 255.0).round().astype(int).tolist()
    return (r, g, b)


def _segment_rep(C: np.ndarray, L: np.ndarray | None, h_ok: np.ndarray | None,
                 rep_sel: np.ndarray, rep_w: np.ndarray
                 ) -> tuple[float, tuple[int, int, int] | None]:
    """段代表彩度/真实代表色（与感知色名同权重口径、同源合成）

    rep_sel 为参与代表值计算的成员掩码（'chroma' 口径限定可见彩度成员），
    rep_w 为对应权重。rep_w_sum=0（如分区内整段均为不可见低彩成员）时
    L/C 走灰族回退 (0.6, 0.0)、rgb 输出对应中性灰——保证 UI 端恒有有效
    色值且名称与色块一致。h_ok=None 时 rgb 为 None（仅供不关心代表色的
    直调方）。
    """
    rep_w_sum = float(rep_w.sum())
    rep_c = float(np.average(C[rep_sel], weights=rep_w)) if rep_w_sum > 0 else 0.0
    rep_l = (float(np.average(L[rep_sel], weights=rep_w))
             if L is not None and rep_w_sum > 0 else 0.6)
    if h_ok is None:
        rgb = None
    elif rep_w_sum > 0:
        rep_h_ok, _ = circular_stats(h_ok[rep_sel], rep_w)
        rgb = _rep_rgb(rep_l, rep_c, float(rep_h_ok))
    else:
        rgb = _rep_rgb(0.6, 0.0, 0.0)
    return rep_c, rgb


def _rep_selection(mask: np.ndarray, visible: np.ndarray, area_w: np.ndarray,
                   weight: np.ndarray, rep_weight: str
                   ) -> tuple[np.ndarray, np.ndarray]:
    """段代表值的成员掩码与权重（口径由 rep_weight 决定）

    'chroma' 只在可见彩度成员上取代表，避免段代表被近白高光（HSB 色相
    数值落段但无色彩感知）拉偏——红裙实测：red 段成员 82% 为 C≈0.006
    近白高光，全量加权 rep_l=0.73 误判粉，限定可见成员后 rep=(0.64, 0.10)
    忠实判红。'area' 与分区构成一致，用全段面积权重。
    """
    if rep_weight == 'chroma':
        sel = mask & visible
        return sel, weight[sel]
    return mask, area_w[mask]


def analyze_hue_composition(C: np.ndarray, h: np.ndarray,
                            area_w: np.ndarray | None = None,
                            L: np.ndarray | None = None,
                            h_ok: np.ndarray | None = None,
                            max_results: int | None = COMP_MAX,
                            rep_weight: str = 'area') -> list[dict]:
    """色名构成：按 HSB 12 色名区域统计，不依赖找峰

    双口径：chroma 权重占比回答"什么颜色主导色彩感"，可见彩度面积占比
    回答"什么颜色占多少画面"——低饱和但成片的成分（如蓝天里的灰云）
    按面积口径也能列入。

    Args:
        C: 逐像素 OKLCH chroma。
        h: 逐像素 HSB 展示轴色相（度），段归属与展示角度用。
        area_w: 分区隶属度权重，None 时按全像素等权；
            权重口径按 area_w*C 加权，面积口径按 area_w 软计数。
        L: 逐像素 OKLab 明度（段代表色合成用），None 时代表明度回退 0.6。
        h_ok: 逐像素 OKLCH 色相（度），段真实代表色合成用；None 时
            条目不携带 rgb。
        max_results: 返回条目上限，None 不截断；默认 COMP_MAX 为分区调色
            条固定 4 槽 UI 沿革（控噪由 COMP_MIN_PCT / COMP_MIN_AREA_PCT
            门槛承担）。
        rep_weight: 段代表 L/C 的权重口径，'area' 按面积权重（与分区构成
            一致），'chroma' 按 C*area_w 权重（防止高彩成员被分区内大量
            低彩像素稀释判成灰族）；两者同口径切换。
            'chroma' 口径的代表值只在可见彩度成员（C >= COMP_VISIBLE_CHROMA）
            上计算——不可见像素（近白高光/深黑阴影）的 HSB 色相无感知意义，
            且面积口径本就不计它们。

    Returns:
        [{'name', 'color_name', 'hue', 'weight_pct', 'area_pct', 'range',
          'rep_c', 'rgb'}, ...]，
        权重 >= COMP_MIN_PCT 或可见面积 >= COMP_MIN_AREA_PCT 的条目
        按权重降序，最多 max_results 个。name 为 12 段技术色名 id，rgb 为段
        真实代表色（rep_l/rep_c + 段内 OKLCH 色相均值合成），color_name 由
        该 rgb 调用统一命名入口得到，保证名称与色块来自同一三元组；rgb 为
        None（未传 h_ok）时 color_name 为 None，不回退到其他命名输入。
    """
    if area_w is None:
        area_w = np.ones_like(C)
    weight = C * area_w
    total = float(weight.sum())
    area_total = float(area_w.sum())
    if total <= 0 or area_total <= 0:
        return []

    visible = C >= COMP_VISIBLE_CHROMA
    results: list[dict] = []
    for seg in range(12):
        lo = (seg * 30.0 - 15.0) % 360.0     # 色名居中：red 345°~15°、orange_red 15°~45° ...
        rel = (h - lo) % 360.0               # 环形平移，跨 0° 区域也能线性处理
        mask = rel < 30.0
        w = weight[mask]
        pct = float(w.sum()) / total * 100.0
        area_pct = float(area_w[mask & visible].sum()) / area_total * 100.0
        if pct < COMP_MIN_PCT and area_pct < COMP_MIN_AREA_PCT:
            continue
        hues = lo + rel[mask]                # 可能超 360，报告时取模
        mean_hue = float(np.average(hues, weights=w))
        q10, q90 = _weighted_quantile(hues, w, (0.10, 0.90))
        # 先定段代表色 rgb，再由该 rgb 计算结构化色名
        rep_sel, rep_w = _rep_selection(mask, visible, area_w, weight, rep_weight)
        rep_c, rgb = _segment_rep(C, L, h_ok, rep_sel, rep_w)
        results.append({
            'name': hue_name(seg * 30.0),
            'color_name': classify_color_name(rgb) if rgb is not None else None,
            'hue': mean_hue % 360.0,
            'weight_pct': pct,
            'area_pct': area_pct,
            'range': (q10 % 360.0 if q10 >= 360.0 else q10, q90),
            'rep_c': rep_c,
            'rgb': rgb,
        })

    results.sort(key=lambda r: r['weight_pct'], reverse=True)
    if max_results is not None:
        results = results[:max_results]
    return results


def _weighted_quantile(values: np.ndarray, weights: np.ndarray,
                       qs: tuple[float, ...]) -> tuple[float, ...]:
    """加权分位数（调用方已将区域内色相平移为连续值，线性即可）"""
    order = np.argsort(values)
    v = values[order]
    cum = np.cumsum(weights[order])
    cum = cum / cum[-1]
    return tuple(float(np.interp(q, cum, v)) for q in qs)


# ==================== 配色结构：Matsuda 模板拟合 ====================

# 模板定义（Cohen-Or et al. 2006 扇区宽度）：((扇区中心, 扇区宽度), ...)，
# rotation=0 时首扇区中心在 0°，拟合时整体旋转
_HARMONY_TEMPLATES = {
    'i': ((0.0, 18.0),),
    'V': ((0.0, 93.6),),
    'L': ((0.0, 18.0), (90.0, 79.2)),
    'I': ((0.0, 18.0), (180.0, 18.0)),
    'T': ((0.0, 180.0),),
    'Y': ((0.0, 93.6), (180.0, 18.0)),
    'X': ((0.0, 93.6), (180.0, 93.6)),
}

# 模板 → 配色结构 label key（自由配色为 harmony_free）
_HARMONY_LABELS = {
    'i': 'harmony_monochromatic',
    'V': 'harmony_monochromatic',
    'L': 'harmony_complementary',
    'I': 'harmony_complementary',
    'T': 'harmony_analogous',
    'Y': 'harmony_split_complementary',
    'X': 'harmony_double_complementary',
    'N': 'harmony_achromatic',
}

# 模板优先序：先单扇区（连续分布的最简描述，i/V 窄→宽），
# 再多扇区与半环大扇区按总宽窄→宽（I 36°、L 97.2°、Y 111.6°、T 180°、X 187.2°），
# 对抗"宽模板必然误差更小"的选型偏置
_HARMONY_ORDER = ('i', 'V', 'I', 'L', 'Y', 'T', 'X')


def _template_dist_matrix(sectors: tuple[tuple[float, float], ...]) -> np.ndarray:
    """模板的 (旋转, bin) 误差矩阵：bin 中心到最近扇区边缘的环形弧距（度）

    行 k 对应模板旋转 k*bin_width 度；扇区内距离为 0。
    """
    bin_width = 360.0 / HUE_BINS
    centers = np.arange(HUE_BINS) * bin_width + bin_width / 2
    dist0 = np.full(HUE_BINS, 360.0)
    for c, w in sectors:
        d = np.abs((centers - c + 180.0) % 360.0 - 180.0)
        dist0 = np.minimum(dist0, np.maximum(0.0, d - w / 2))
    # 旋转 k 个 bin 后 dist[b] = dist0[(b - k) % n]，一次索引生成全部旋转
    idx = (np.arange(HUE_BINS)[None, :] - np.arange(HUE_BINS)[:, None]) % HUE_BINS
    return dist0[idx]


def _sector_mass_matrices(sectors: tuple[tuple[float, float], ...]) -> list[np.ndarray]:
    """每个扇区的 (旋转, bin) 指示矩阵，与 hist 相乘得各旋转下该扇区质量"""
    bin_width = 360.0 / HUE_BINS
    centers = np.arange(HUE_BINS) * bin_width + bin_width / 2
    idx = (np.arange(HUE_BINS)[None, :] - np.arange(HUE_BINS)[:, None]) % HUE_BINS
    mats = []
    for c, w in sectors:
        d = np.abs((centers - c + 180.0) % 360.0 - 180.0)
        inside = (d <= w / 2).astype(np.float64)
        mats.append(inside[idx])
    return mats


_HARMONY_DIST = {name: _template_dist_matrix(sectors)
                 for name, sectors in _HARMONY_TEMPLATES.items()}
_HARMONY_MASS = {name: _sector_mass_matrices(sectors)
                 for name, sectors in _HARMONY_TEMPLATES.items()
                 if len(sectors) > 1}
# 各模板达标线：按扇区总宽折减，覆盖越宽要求拟合越严
_HARMONY_GOOD_LINE = {
    name: HARMONY_FIT_GOOD * (1.0 - sum(w for _, w in sectors) / 360.0)
    for name, sectors in _HARMONY_TEMPLATES.items()
}


def analyze_harmony_fit(C: np.ndarray, h: np.ndarray,
                        mean_chroma: float) -> tuple[str, dict]:
    """配色结构判定：Matsuda 模板旋转拟合，OKLCH 色相轴

    对 chroma 加权色相直方图逐模板求最优旋转角与归一化误差 E
    （加权平均弧距，单位度）；双扇区模板只在扇区质量满足均衡约束的
    旋转角中取最优（防近空扇区白嫖单色分布）；按 _HARMONY_ORDER 优先序
    取第一个 E 不超自身达标线（按覆盖宽度折减）的模板；无一达标则判
    自由配色 harmony_free（template 报全局最小误差模板，供参考）。

    Returns:
        (label_key, {'template', 'rotation', 'error', 'confidence'})
    """
    if mean_chroma < ACHROMATIC_EPS:
        return _HARMONY_LABELS['N'], {
            'template': 'N', 'rotation': 0.0, 'error': 0.0, 'confidence': 1.0,
        }

    bin_width = 360.0 / HUE_BINS
    idx = np.clip((h / bin_width).astype(int), 0, HUE_BINS - 1)
    hist = np.bincount(idx, weights=C, minlength=HUE_BINS).astype(np.float64)
    hist /= hist.sum()

    fits: dict[str, tuple[float, float]] = {}
    for name in _HARMONY_ORDER:
        errors = _HARMONY_DIST[name] @ hist
        if name in _HARMONY_MASS:
            masses = np.stack([m @ hist for m in _HARMONY_MASS[name]])
            # 均衡约束：各扇区都须持有实质质量（排除空扇区白嫖）
            balanced = ((masses.min(axis=0) >= HARMONY_SECTOR_BALANCE * masses.max(axis=0))
                        & (masses.min(axis=0) > 0))
            if not balanced.any():
                continue
            errors = np.where(balanced, errors, np.inf)
        k = int(np.argmin(errors))
        fits[name] = (float(errors[k]), k * bin_width)

    best = next((n for n in _HARMONY_ORDER
                 if n in fits and fits[n][0] <= _HARMONY_GOOD_LINE[n]), None)
    adequate = best is not None
    if best is None:
        best = min(fits, key=lambda n: fits[n][0])
    error, rotation = fits[best]
    confidence = max(0.0, min(1.0, 1.0 - error / HARMONY_FIT_MAX))
    label_key = _HARMONY_LABELS[best] if adequate else 'harmony_free'
    return label_key, {
        'template': best, 'rotation': rotation,
        'error': error, 'confidence': confidence,
    }


def analyze_warmth(C: np.ndarray, h: np.ndarray) -> dict:
    """冷暖倾向：色相投影到冷暖轴，chroma 加权"""
    total = float(C.sum())
    if total <= 0:
        return {'value': 0.0, 'label_key': 'warmth_neutral'}
    rad = np.radians(h - WARM_HUE)
    value = float(np.sum(C * np.cos(rad)) / total)

    if value >= WARMTH_STRONG:
        label_key = 'warmth_strong_warm'
    elif value >= WARMTH_WEAK:
        label_key = 'warmth_warm'
    elif value <= -WARMTH_STRONG:
        label_key = 'warmth_strong_cool'
    elif value <= -WARMTH_WEAK:
        label_key = 'warmth_cool'
    else:
        label_key = 'warmth_neutral'
    return {'value': value, 'label_key': label_key}


def analyze_chroma_dist(C: np.ndarray) -> dict:
    """彩度分布：P25/P50/P75 + 分档"""
    p25 = float(np.percentile(C, 25))
    p50 = float(np.percentile(C, 50))
    p75 = float(np.percentile(C, 75))

    if p50 < CHROMA_LOW_MAX:
        label_key = 'chroma_low'
    elif p50 >= CHROMA_HIGH_MIN:
        label_key = 'chroma_high'
    else:
        label_key = 'chroma_medium'
    return {'p25': p25, 'p50': p50, 'p75': p75, 'label_key': label_key}


def analyze_colorfulness(srgb255: np.ndarray) -> dict:
    """彩色度（Hasler & Süsstrunk 2003）：M = σ_rgyb + 0.3·μ_rgyb

    rg = R-G、yb = (R+G)/2 - B（0~255 尺度），七档分类沿用论文
    心理物理实验阈值，与 chroma P50 分档并列互验。
    """
    rg = srgb255[..., 0] - srgb255[..., 1]
    yb = 0.5 * (srgb255[..., 0] + srgb255[..., 1]) - srgb255[..., 2]
    sigma = math.hypot(float(rg.std()), float(yb.std()))
    mu = math.hypot(float(rg.mean()), float(yb.mean()))
    m = sigma + 0.3 * mu
    idx = int(np.searchsorted(np.array(COLORFULNESS_BOUNDS), m, side='right'))
    return {'colorfulness': m, 'colorfulness_key': COLORFULNESS_KEYS[idx]}


def analyze_palette(lab: np.ndarray, k: int = PALETTE_K) -> list:
    """主色卡提取：bin 加速加权 k-means，确定性无随机

    Chang et al. 2015 思路：L 降权特征空间按固定网格 bin 统计 →
    最密 bin + 距离抑制取初始中心 → 对 bin 质心加权 k-means →
    合并 ΔE_OK 过近的中心，输出自适应个数的主色。

    Returns:
        [{'rgb': (r, g, b), 'weight_pct': float, 'color_name': {...}}, ...]，
        按占比降序（color_name 由最终 rgb 计算）。
    """
    n = lab.shape[0]
    if n == 0 or k <= 0:
        return []

    feat = lab.copy()
    feat[:, 0] *= PALETTE_L_SCALE

    # 网格 bin 统计：坐标量化编码为一维 key，bincount 得质心与权重
    grid = np.floor(feat / PALETTE_BIN_STEP).astype(np.int64)
    grid -= grid.min(axis=0)
    dims = grid.max(axis=0) + 1
    key = (grid[:, 0] * dims[1] + grid[:, 1]) * dims[2] + grid[:, 2]
    _, inv = np.unique(key, return_inverse=True)
    w = np.bincount(inv).astype(np.float64)
    pts = np.stack([np.bincount(inv, weights=feat[:, i]) for i in range(3)],
                   axis=1) / w[:, None]

    centers = _bin_init(pts, w, min(k, len(pts)))
    labels = _weighted_kmeans(pts, w, centers)
    cw = np.bincount(labels, weights=w, minlength=len(centers))

    # 聚类在降权空间，合并与输出前把 L 还原
    restored = centers.copy()
    restored[:, 0] /= PALETTE_L_SCALE
    merged = _merge_centers(restored, cw)

    total = sum(mw for _, mw in merged)
    result: list[dict] = []
    for center, mw in merged:
        r, g, b = (int(v) for v in oklab_to_srgb(center))
        rgb = (r, g, b)
        result.append({
            'rgb': rgb,
            'weight_pct': float(mw / total * 100.0),
            'color_name': classify_color_name(rgb),
        })
    result.sort(key=lambda item: item['weight_pct'], reverse=True)
    return result


def _bin_init(pts: np.ndarray, w: np.ndarray, k: int) -> np.ndarray:
    """最密 bin + 距离抑制初始化（Chang 2015），确定性

    每轮取当前最重 bin 为新中心，抑制其 PALETTE_INIT_MIN_DIST 邻域；
    可选 bin 耗尽时提前结束（初始中心数自适应减少）。
    """
    centers = []
    avail = w.copy()
    while len(centers) < k:
        i = int(np.argmax(avail))
        if avail[i] <= 0:
            break
        centers.append(pts[i])
        d = np.linalg.norm(pts - pts[i], axis=1)
        avail[d < PALETTE_INIT_MIN_DIST] = 0.0
    return np.array(centers)


def _weighted_kmeans(pts: np.ndarray, w: np.ndarray, centers: np.ndarray,
                     max_iter: int = 30) -> np.ndarray:
    """对 bin 质心的加权 k-means（原地更新 centers），返回归属标签"""
    labels = np.argmin(
        np.linalg.norm(pts[:, None, :] - centers[None, :, :], axis=2), axis=1)
    for _ in range(max_iter):
        for c in range(len(centers)):
            m = labels == c
            if w[m].sum() > 0:
                centers[c] = np.average(pts[m], axis=0, weights=w[m])
        new_labels = np.argmin(
            np.linalg.norm(pts[:, None, :] - centers[None, :, :], axis=2), axis=1)
        if np.array_equal(new_labels, labels):
            break
        labels = new_labels
    return labels


def _merge_centers(centers: np.ndarray, weights: np.ndarray) -> list[tuple[np.ndarray, float]]:
    """合并 ΔE_OK < PALETTE_MERGE_DE 的中心（权重加权），按权重降序处理"""
    order = np.argsort(weights)[::-1]
    merged: list[list] = []          # [center, weight]
    for i in order:
        if weights[i] <= 0:
            continue
        for entry in merged:
            if float(np.linalg.norm(entry[0] - centers[i])) < PALETTE_MERGE_DE:
                total = entry[1] + weights[i]
                entry[0] = (entry[0] * entry[1] + centers[i] * weights[i]) / total
                entry[1] = total
                break
        else:
            merged.append([centers[i].copy(), float(weights[i])])
    return [(c, mw) for c, mw in merged]


# ==================== 色相群（固定抽样 + 固定格构成） ====================

def sample_hue_group_pixels(
        img_array: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """固定种子空间分层抽样

    长边不超过预算时取全部原像素（权重 1）；否则按长边预算切成整数网格，
    每层用 `default_rng(seed)` 独立选一个实际原像素，层权重为宽×高。
    权重和恒等于原图像素数，不做插值、不生成平均色，避免混出原图没有的颜色。
    """
    h, w = img_array.shape[:2]
    if max(h, w) <= HUE_GROUP_SAMPLE_LONG_EDGE:
        rgb = np.ascontiguousarray(img_array.reshape(-1, 3), dtype=np.uint8)
        return rgb, np.ones(rgb.shape[0], dtype=np.float64)

    scale = HUE_GROUP_SAMPLE_LONG_EDGE / max(h, w)
    nx = max(1, math.ceil(w * scale))
    ny = max(1, math.ceil(h * scale))
    x_edges = np.round(np.linspace(0.0, w, nx + 1)).astype(np.int64)
    y_edges = np.round(np.linspace(0.0, h, ny + 1)).astype(np.int64)
    widths = x_edges[1:] - x_edges[:-1]
    heights = y_edges[1:] - y_edges[:-1]

    rng = np.random.default_rng(HUE_GROUP_SAMPLE_SEED)
    x_off = (rng.random((ny, nx)) * widths[None, :]).astype(np.int64)
    y_off = (rng.random((ny, nx)) * heights[:, None]).astype(np.int64)
    xs = x_edges[:-1][None, :] + x_off
    ys = y_edges[:-1][:, None] + y_off
    rgb = np.ascontiguousarray(img_array[ys, xs].reshape(-1, 3), dtype=np.uint8)
    weights = (widths[None, :] * heights[:, None]).astype(np.float64)
    return rgb, weights.reshape(-1)


def _hue_group_visible(C: np.ndarray, L: np.ndarray) -> np.ndarray:
    """可见彩色掩码：C >= 0.02 且 L >= 0.08（边界值属于可见彩色）"""
    return (C >= HUE_GROUP_NEUTRAL_CHROMA) & (L >= HUE_GROUP_DARK_L)


def _hue_group_bin_index(h_deg: np.ndarray) -> np.ndarray:
    """色相角 → 72 bin 下标（越界裁到边界 bin）"""
    return np.clip((h_deg / (360.0 / HUE_BINS)).astype(int), 0, HUE_BINS - 1)


def _hue_group_density(C: np.ndarray, weights: np.ndarray,
                       idx: np.ndarray, visible: np.ndarray) -> np.ndarray | None:
    """面积密度与 chroma 密度各归一化后各占 50%，再环形高斯平滑

    无可见样本时返回 None（无集中方向可言）；可见样本保证
    C >= 0.02 且权重为正，两个密度总量必大于零。
    """
    if not visible.any():
        return None
    w = weights[visible]
    area = np.bincount(idx[visible], weights=w, minlength=HUE_BINS)
    chroma = np.bincount(idx[visible], weights=w * C[visible],
                         minlength=HUE_BINS)
    density = 0.5 * area / area.sum() + 0.5 * chroma / chroma.sum()
    return _circular_gaussian_smooth(density, HUE_SMOOTH_SIGMA / (360.0 / HUE_BINS))


def _hue_group_valley_bin(smoothed: np.ndarray, p: int, q: int) -> int:
    """峰 p→q 之间的谷底 bin：密度最低，并列取近角距中点者，再取较小下标"""
    n = len(smoothed)
    forward = (q - p) % n
    midpoint = p + forward / 2.0
    best_bin, best_key = p, None
    for step in range(1, forward):
        b = (p + step) % n
        distance = abs(((b - midpoint + n / 2.0) % n) - n / 2.0)
        key = (float(smoothed[b]), distance, b)
        if best_key is None or key < best_key:
            best_bin, best_key = b, key
    return best_bin


def _hue_group_valleys(smoothed: np.ndarray, peaks: list[int]) -> list[int]:
    """相邻峰之间的谷底 bin 列表（第 k 项位于 peaks[k] 与下一峰之间）"""
    if len(peaks) < 2:
        return []
    return [_hue_group_valley_bin(smoothed, p, peaks[(k + 1) % len(peaks)])
            for k, p in enumerate(peaks)]


def _hue_group_bin_owner(peaks: list[int], valleys: list[int]) -> np.ndarray:
    """每个 bin 归属的峰区域下标；区域为「上一谷底后一 bin 至下一谷底（含）」"""
    owner = np.zeros(HUE_BINS, dtype=np.int64)
    if len(peaks) < 2:
        return owner
    for k in range(len(peaks)):
        b = (valleys[k - 1] + 1) % HUE_BINS
        end = valleys[k]
        while True:
            owner[b] = k
            if b == end:
                break
            b = (b + 1) % HUE_BINS
    return owner


def _hue_group_keep(h_deg: np.ndarray, peak_center: float) -> np.ndarray:
    """距峰中心的 OKLCH 环形角距 <= 60°（恰为 60° 保留）"""
    distance = np.abs((h_deg - peak_center + 180.0) % 360.0 - 180.0)
    return distance <= HUE_GROUP_MAX_DISTANCE


def _hue_group_retention(area_pct: float,
                         chroma_pct: float | None) -> str | None:
    """保留原因：面积 >=2% 或 chroma >=3%；均不满足返回 None"""
    area_ok = area_pct >= HUE_GROUP_MIN_AREA_PCT
    chroma_ok = (chroma_pct is not None
                 and chroma_pct >= HUE_GROUP_MIN_CHROMA_PCT)
    if area_ok and chroma_ok:
        return 'both'
    if area_ok:
        return 'area'
    if chroma_ok:
        return 'chroma'
    return None


def _hue_group_area_chroma(weights: np.ndarray, C: np.ndarray,
                           total_area: float,
                           total_chroma: float) -> tuple[float, float | None]:
    """成员集的全图面积百分比与全图 chroma 百分比（零 chroma 分母 None）"""
    area_pct = float(weights.sum()) / total_area * 100.0
    chroma_pct = (float(np.sum(weights * C)) / total_chroma * 100.0
                  if total_chroma > 0 else None)
    return area_pct, chroma_pct


def _hue_group_components(occupied: np.ndarray) -> list[list[int]]:
    """环形占用 bin 的连通分量，每项按环形顺序排列；全占用只返回一个分量"""
    if not occupied.any():
        return []
    n = len(occupied)
    if occupied.all():
        return [list(range(n))]
    start = int(np.argmin(occupied))
    components: list[list[int]] = []
    current: list[int] = []
    for step in range(1, n + 1):
        b = (start + step) % n
        if occupied[b]:
            current.append(b)
        elif current:
            components.append(current)
            current = []
    if current:
        components.append(current)
    return components


def _hue_group_coverage_ranges(hsb_h: np.ndarray,
                               weights: np.ndarray) -> list[dict]:
    """HSB 轴总覆盖：相邻占用段输出成员实际最小/最大角与跨零标记"""
    nonzero = weights > 0.0
    if not nonzero.any():
        return []
    hsb_h = hsb_h[nonzero]
    bins = _hue_group_bin_index(hsb_h)
    occupied = np.zeros(HUE_BINS, dtype=bool)
    occupied[np.unique(bins)] = True
    ranges: list[dict] = []
    for component in _hue_group_components(occupied):
        first, last = component[0], component[-1]
        first_vals = hsb_h[bins == first]
        last_vals = hsb_h[bins == last]
        ranges.append({
            'start': float(first_vals.min()),
            'end': float(last_vals.max()),
            'wraps': bool(last < first),
        })
    ranges.sort(key=lambda item: item['start'])
    return ranges


def _hue_group_concentrated_range(hsb_h: np.ndarray, weights: np.ndarray,
                                  direction: float) -> dict:
    """以主方向为中心的 HSB 面积加权 P10~P90 集中范围"""
    rel = (hsb_h - direction + 180.0) % 360.0 - 180.0
    q10, q90 = _weighted_quantile(rel, weights, (0.10, 0.90))
    start = (direction + q10) % 360.0
    end = (direction + q90) % 360.0
    return {'start': float(start), 'end': float(end),
            'wraps': bool(start > end)}


def _hue_group_grid_cells(lab: np.ndarray, C: np.ndarray, weights: np.ndarray,
                          sel: np.ndarray) -> tuple[np.ndarray, np.ndarray,
                                                   np.ndarray, np.ndarray]:
    """固定格聚合：绝对 OKLab 格索引、(格心最终 RGB, 面积, chroma)

    格键按 (L, a, b) 索引字典序编码后 bincount 聚合，避免对全部样本排序；
    编码偏移只做常量平移，键序与逐行 unique 的字典序一致。
    """
    grid = np.floor(lab[sel] / HUE_GROUP_GRID_STEP).astype(np.int64)
    mins = grid.min(axis=0)
    spans = grid.max(axis=0) - mins + 1
    flat = ((grid[:, 0] - mins[0]) * spans[1] * spans[2]
            + (grid[:, 1] - mins[1]) * spans[2] + (grid[:, 2] - mins[2]))
    size = int(spans[0]) * int(spans[1]) * int(spans[2])
    w = weights[sel]
    counts = np.bincount(flat, weights=w, minlength=size)
    chroma = np.bincount(flat, weights=w * C[sel], minlength=size)
    occupied = np.flatnonzero(counts)
    stride_ab = int(spans[1]) * int(spans[2])
    rest = occupied % stride_ab
    cells = np.column_stack((
        occupied // stride_ab + mins[0],
        rest // spans[2] + mins[1],
        rest % spans[2] + mins[2],
    ))
    centers = (cells + 0.5) * HUE_GROUP_GRID_STEP
    rgb = (oklab_to_srgb_float(centers) * 255.0).round().astype(int)
    return cells, rgb, counts[occupied], chroma[occupied]


def _hue_group_family_accumulate(families: dict, name: dict,
                                 rgb: tuple[int, int, int], area: float,
                                 chroma: float, index: int) -> None:
    """把一个已命名格累加到主色系聚合（面积、chroma、代表格与色名类别）

    色系维护面积最大与 chroma 贡献最大两种代表候选，格索引用于稳定决胜；
    色名类别只维护面积最大候选。宽泛 X（tone 为 None）与具名 X／none
    （tone 为 'none'）展示文本相同，归为同一类别。
    """
    family = families.get(name['family_id'])
    if family is None:
        family = {'area': 0.0, 'chroma': 0.0, 'categories': {},
                  'area_best': (-1.0, -1.0, 0),
                  'chroma_best': (-1.0, -1.0, 0)}
        families[name['family_id']] = family
    family['area'] += area
    family['chroma'] += chroma
    area_candidate = (area, chroma, -index)
    if area_candidate > family['area_best']:
        family['area_best'] = area_candidate
        family['area_rgb'] = rgb
        family['area_name'] = name
    chroma_candidate = (chroma, area, -index)
    if chroma_candidate > family['chroma_best']:
        family['chroma_best'] = chroma_candidate
        family['chroma_rgb'] = rgb
        family['chroma_name'] = name
    key = (name['family_id'], name['tone_id'] or 'none',
           name['hue_modifier_id'])
    category = family['categories'].get(key)
    if category is None:
        category = {'name': name, 'rgb': rgb, 'area': 0.0, 'chroma': 0.0,
                    'best': (-1.0, -1.0, 0)}
        family['categories'][key] = category
    category['area'] += area
    category['chroma'] += chroma
    candidate = (area, chroma, -index)
    if candidate > category['best']:
        category['best'] = candidate
        category['rgb'] = rgb
        category['name'] = name


def _hue_group_uncertain_accumulate(uncertain: dict, name: dict,
                                    rgb: tuple[int, int, int], area: float,
                                    chroma: float, index: int) -> None:
    """把名称不确定的格按（候选色系集合, 分歧原因）分组累加

    分组键取候选权重表的色系顺序与原因顺序，二者由模型稳定给出；同组只留
    面积最大的代表格。候选色系不获得任何面积。
    """
    key = (tuple(name['candidate_family_weights']),
           tuple(name['uncertainty_reasons']))
    entry = uncertain.get(key)
    if entry is None:
        entry = {'area': 0.0, 'chroma': 0.0,
                 'candidate_family_ids': list(key[0]),
                 'uncertainty_reasons': list(key[1]),
                 'best': (-1.0, -1.0, 0)}
        uncertain[key] = entry
    entry['area'] += area
    entry['chroma'] += chroma
    candidate = (area, chroma, -index)
    if candidate > entry['best']:
        entry['best'] = candidate
        entry['rgb'] = rgb


def _hue_group_named_families(cells: np.ndarray, cell_rgb: np.ndarray,
                              cell_area: np.ndarray, cell_chroma: np.ndarray,
                              name_cache: dict) -> tuple[dict, dict]:
    """按命名状态拆分格面积/chroma：命名色系聚合与不确定聚合两部分

    每个格心只进一个桶：`named`／`broad` 按主色系归入色系聚合，`uncertain`
    归入不确定聚合，键为（候选色系集合, 分歧原因）。色系内按色系／明暗／
    细色相归为色名类别，宽泛 X 与具名 X／none 合并为一类。
    """
    families: dict[str, dict] = {}
    uncertain: dict[tuple, dict] = {}
    for i in range(len(cells)):
        rgb = (int(cell_rgb[i][0]), int(cell_rgb[i][1]), int(cell_rgb[i][2]))
        name = name_cache.get(rgb)
        if name is None:
            name = classify_color_name(rgb)
            name_cache[rgb] = name
        area = float(cell_area[i])
        chroma = float(cell_chroma[i])
        if name['status'] == 'uncertain':
            _hue_group_uncertain_accumulate(uncertain, name, rgb, area,
                                            chroma, i)
        else:
            _hue_group_family_accumulate(families, name, rgb, area, chroma, i)
    return families, uncertain


def _hue_group_composition_sort_key(item: dict) -> tuple:
    """构成排序：面积降序，chroma 降序（None 排后），再按代表色稳定决胜"""
    cp = item['chroma_pct']
    return (-item['area_pct'], cp is None, -(cp or 0.0), str(item['rgb']))


def _hue_group_other_item(merged: list[dict],
                          parent_chroma: float) -> dict:
    """未保留色系汇总为 `其他` 条目（无代表色块），明细保留父内百分比与代表色"""
    chroma = (sum(item['chroma_pct'] for item in merged)
              if parent_chroma > 0 else None)
    return {
        'kind': 'other', 'color_name': None, 'neutral_L_id': None,
        'rgb': None, 'area_pct': sum(item['area_pct'] for item in merged),
        'chroma_pct': chroma, 'retention_reason': None, 'details': merged,
    }


def _hue_group_split_retained(items: list[dict], uncertain_item: dict | None,
                              parent_chroma: float) -> list[dict]:
    """按保留门槛拆分条目，未保留的合并为 `其他` 条目（排最后）

    不确定条目始终保留：它不经过面积／chroma 门槛，也不并入 `其他`，
    只参与同层的面积排序。
    """
    kept: list[dict] = []
    merged: list[dict] = []
    for item in items:
        reason = _hue_group_retention(item['area_pct'], item['chroma_pct'])
        if reason is None:
            merged.append(item)
        else:
            item['retention_reason'] = reason
            kept.append(item)
    if uncertain_item is not None:
        kept.append(uncertain_item)
    kept.sort(key=_hue_group_composition_sort_key)
    merged.sort(key=_hue_group_composition_sort_key)
    if merged:
        kept.append(_hue_group_other_item(merged, parent_chroma))
    return kept


def _hue_group_family_item(entry: dict, parent_area: float,
                           parent_chroma: float) -> dict:
    """色系条目：按保留原因选代表格，明细为全部色名类别（宽泛与具名 none 合并）"""
    area_pct = entry['area'] / parent_area * 100.0
    chroma_pct = (entry['chroma'] / parent_chroma * 100.0
                  if parent_chroma > 0 else None)
    reason = _hue_group_retention(area_pct, chroma_pct)
    if reason == 'chroma':
        rgb, name = entry['chroma_rgb'], entry['chroma_name']
    else:
        rgb, name = entry['area_rgb'], entry['area_name']
    details = [_hue_group_category_item(category, parent_area, parent_chroma)
               for category in entry['categories'].values()]
    details.sort(key=_hue_group_composition_sort_key)
    return {
        'kind': 'family', 'color_name': name, 'neutral_L_id': None,
        'rgb': rgb, 'area_pct': area_pct, 'chroma_pct': chroma_pct,
        'retention_reason': reason, 'details': details,
    }


def _hue_group_category_item(entry: dict, parent_area: float,
                             parent_chroma: float) -> dict:
    """色系内三字段色名类别：面积最大格代表，不再单独参与保留门槛"""
    return {
        'kind': 'category', 'color_name': entry['name'], 'neutral_L_id': None,
        'rgb': entry['rgb'], 'area_pct': entry['area'] / parent_area * 100.0,
        'chroma_pct': (entry['chroma'] / parent_chroma * 100.0
                       if parent_chroma > 0 else None),
        'retention_reason': None, 'details': [],
    }


def _hue_group_uncertain_group(entry: dict, parent_area: float,
                               parent_chroma: float) -> dict:
    """不确定格的分组明细：候选集合与分歧原因相同的一组，保留代表格"""
    return {
        'kind': 'uncertain_group', 'color_name': None, 'neutral_L_id': None,
        'rgb': entry['rgb'],
        'area_pct': entry['area'] / parent_area * 100.0,
        'chroma_pct': (entry['chroma'] / parent_chroma * 100.0
                       if parent_chroma > 0 else None),
        'retention_reason': None, 'details': [],
        'candidate_family_ids': list(entry['candidate_family_ids']),
        'uncertainty_reasons': list(entry['uncertainty_reasons']),
    }


def _hue_group_uncertain_item(groups: dict, parent_area: float,
                              parent_chroma: float) -> dict:
    """名称不确定的格汇总为单个顶层条目（不经过保留门槛）

    顶层不带代表色块与色相：这些格没有稳定色名，给一个代表色会被读成该
    区域的名称；分组明细保留各自代表格、面积与 chroma。
    """
    details = [_hue_group_uncertain_group(entry, parent_area, parent_chroma)
               for entry in groups.values()]
    details.sort(key=_hue_group_composition_sort_key)
    area = sum(entry['area'] for entry in groups.values())
    chroma = (sum(entry['chroma'] for entry in groups.values())
              / parent_chroma * 100.0 if parent_chroma > 0 else None)
    return {
        'kind': 'uncertain', 'color_name': None, 'neutral_L_id': None,
        'rgb': None, 'area_pct': area / parent_area * 100.0,
        'chroma_pct': chroma, 'retention_reason': None, 'details': details,
    }


def _hue_group_grid_composition(lab: np.ndarray, C: np.ndarray,
                                weights: np.ndarray, sel: np.ndarray,
                                name_cache: dict) -> list[dict]:
    """固定格命名估算：格心按命名状态汇总，色系内保留全部色名类别（宽泛与具名 none 合并）

    名称不确定的格单列为顶层条目，命名色系继续按面积／chroma 门槛保留。
    """
    parent_area = float(weights[sel].sum())
    if parent_area <= 0.0:
        return []
    parent_chroma = float(np.sum(weights[sel] * C[sel]))
    cells, cell_rgb, cell_area, cell_chroma = _hue_group_grid_cells(
        lab, C, weights, sel)
    families, uncertain = _hue_group_named_families(
        cells, cell_rgb, cell_area, cell_chroma, name_cache)
    items = [_hue_group_family_item(entry, parent_area, parent_chroma)
             for entry in families.values()]
    uncertain_item = (_hue_group_uncertain_item(uncertain, parent_area,
                                                parent_chroma)
                      if uncertain else None)
    return _hue_group_split_retained(items, uncertain_item, parent_chroma)


def _hue_group_neutral_composition(lab: np.ndarray, C: np.ndarray,
                                   weights: np.ndarray,
                                   sel: np.ndarray) -> list[dict]:
    """近中性及极暗内容：按固定 L 组汇总，代表色取组内 OKLab 面积均值

    不调用共享命名模型，名称只由固定 L 组决定。
    """
    parent_area = float(weights[sel].sum())
    if parent_area <= 0.0:
        return []
    member_lab = lab[sel]
    member_c = C[sel]
    member_w = weights[sel]
    parent_chroma = float(np.sum(member_w * member_c))
    group_ids = np.minimum(
        np.floor(member_lab[:, 0] * HUE_GROUP_NEUTRAL_L_GROUPS).astype(np.int64),
        HUE_GROUP_NEUTRAL_L_GROUPS - 1)
    items: list[dict] = []
    for group in range(HUE_GROUP_NEUTRAL_L_GROUPS):
        mask = group_ids == group
        if not mask.any():
            continue
        w = member_w[mask]
        area_pct = float(w.sum()) / parent_area * 100.0
        chroma_pct = (float(np.sum(w * member_c[mask])) / parent_chroma * 100.0
                      if parent_chroma > 0 else None)
        mean_lab = np.average(member_lab[mask], axis=0, weights=w)
        rgb = tuple(int(v) for v in
                    (oklab_to_srgb_float(mean_lab) * 255.0).round())
        items.append({
            'kind': 'category', 'color_name': None,
            'neutral_L_id': f'neutral_{group}', 'rgb': rgb,
            'area_pct': area_pct, 'chroma_pct': chroma_pct,
            'retention_reason': None, 'details': [],
        })
    return _hue_group_split_retained(items, None, parent_chroma)


def _hue_group_build_entry(lab: np.ndarray, C: np.ndarray, h: np.ndarray,
                           hsb_h: np.ndarray, weights: np.ndarray,
                           members: np.ndarray, peak_bin: int,
                           total_area: float, total_chroma: float,
                           name_cache: dict) -> dict:
    """单个独立群的摘要、范围、保留原因与固定格构成"""
    area_pct, chroma_pct = _hue_group_area_chroma(
        weights[members], C[members], total_area, total_chroma)
    in_peak = members[_hue_group_bin_index(h[members]) == peak_bin]
    direction, _ = circular_stats(hsb_h[in_peak], weights[in_peak])
    if math.isnan(direction):
        direction, _ = circular_stats(hsb_h[members], weights[members])
    return {
        'direction_hue': float(direction),
        'direction_name': hue_name(direction),
        'area_pct': area_pct,
        'chroma_pct': chroma_pct,
        'retention_reason': _hue_group_retention(area_pct, chroma_pct),
        'coverage_ranges': _hue_group_coverage_ranges(
            hsb_h[members], weights[members]),
        'concentrated_range': _hue_group_concentrated_range(
            hsb_h[members], weights[members], direction),
        'composition': _hue_group_grid_composition(
            lab, C, weights, members, name_cache),
    }


def _hue_group_group_sort_key(group: dict) -> tuple:
    """独立群排序：面积降序、chroma 降序（None 排后）、主方向角升序"""
    cp = group['chroma_pct']
    return (-group['area_pct'], cp is None, -(cp or 0.0),
            group['direction_hue'])


def _hue_group_decompose(lab: np.ndarray, C: np.ndarray, h: np.ndarray,
                         hsb_h: np.ndarray, weights: np.ndarray,
                         visible: np.ndarray, total_area: float,
                         total_chroma: float,
                         name_cache: dict) -> tuple[list[dict], np.ndarray]:
    """找峰、归属、远距剔除与保留判定；返回 (独立群, 其他彩色样本下标)"""
    idx = _hue_group_bin_index(h)
    smoothed = _hue_group_density(C, weights, idx, visible)
    if smoothed is None:
        return [], np.flatnonzero(visible)
    peaks = _find_circular_peaks(smoothed)
    if not peaks:
        return [], np.flatnonzero(visible)

    owner = _hue_group_bin_owner(peaks, _hue_group_valleys(smoothed, peaks))
    bin_width = 360.0 / HUE_BINS
    groups: list[dict] = []
    residual_parts: list[np.ndarray] = []
    for k, peak in enumerate(peaks):
        region = np.flatnonzero(visible & (owner[idx] == k))
        if region.size == 0:
            continue
        keep = _hue_group_keep(h[region], peak * bin_width + bin_width / 2.0)
        residual_parts.append(region[~keep])
        members = region[keep]
        if members.size == 0:
            continue
        area_pct, chroma_pct = _hue_group_area_chroma(
            weights[members], C[members], total_area, total_chroma)
        if _hue_group_retention(area_pct, chroma_pct) is None:
            residual_parts.append(members)
            continue
        groups.append(_hue_group_build_entry(
            lab, C, h, hsb_h, weights, members, peak,
            total_area, total_chroma, name_cache))
    groups.sort(key=_hue_group_group_sort_key)
    residual = (np.concatenate(residual_parts) if residual_parts
                else np.array([], dtype=np.int64))
    return groups, residual


def _hue_group_segment_sort_key(segment: dict) -> tuple:
    """方向段排序：面积降序、chroma 降序（None 排后）、方向角升序（None 排后）"""
    cp = segment['chroma_pct']
    direction = segment['direction_hue']
    return (-segment['area_pct'], cp is None, -(cp or 0.0),
            direction is None, direction or 0.0)


def _hue_group_segment_direction(hsb_h: np.ndarray, weights: np.ndarray
                                 ) -> tuple[float | None, str | None]:
    """方向段平均方向与色名；合成向量长度不足时二者均为 None（方向分散）"""
    direction, resultant = circular_stats(hsb_h, weights)
    if resultant < HUE_GROUP_DIRECTION_MIN_RESULTANT:
        return None, None
    return float(direction), hue_name(direction)


def _hue_group_other_segments(h: np.ndarray, hsb_h: np.ndarray,
                              C: np.ndarray, weights: np.ndarray,
                              members: np.ndarray, total_area: float,
                              total_chroma: float) -> list[dict]:
    """其他彩色按 OKLCH 邻接关系重算方向段；近似均匀时方向为 None"""
    bins = _hue_group_bin_index(h[members])
    occupied = np.zeros(HUE_BINS, dtype=bool)
    occupied[np.unique(bins)] = True
    components = _hue_group_components(occupied)
    bin_owner = np.full(HUE_BINS, -1, dtype=np.int64)
    for index, component in enumerate(components):
        bin_owner[component] = index
    sample_component = bin_owner[bins]
    segments: list[dict] = []
    for index in range(len(components)):
        seg_members = members[sample_component == index]
        area_pct, chroma_pct = _hue_group_area_chroma(
            weights[seg_members], C[seg_members], total_area, total_chroma)
        direction, direction_name = _hue_group_segment_direction(
            hsb_h[seg_members], weights[seg_members])
        segments.append({
            'direction_hue': direction,
            'direction_name': direction_name,
            'area_pct': area_pct,
            'chroma_pct': chroma_pct,
            'coverage_ranges': _hue_group_coverage_ranges(
                hsb_h[seg_members], weights[seg_members]),
        })
    segments.sort(key=_hue_group_segment_sort_key)
    return segments


def _hue_group_other_entry(lab: np.ndarray, C: np.ndarray, h: np.ndarray,
                           hsb_h: np.ndarray, weights: np.ndarray,
                           members: np.ndarray, total_area: float,
                           total_chroma: float,
                           name_cache: dict) -> dict:
    """其他彩色父级：面积/chroma、固定格构成与方向段（不输出统一方向）"""
    area_pct, chroma_pct = _hue_group_area_chroma(
        weights[members], C[members], total_area, total_chroma)
    return {
        'area_pct': area_pct,
        'chroma_pct': chroma_pct,
        'composition': _hue_group_grid_composition(
            lab, C, weights, members, name_cache),
        'segments': _hue_group_other_segments(
            h, hsb_h, C, weights, members, total_area, total_chroma),
    }


def analyze_hue_groups(img_array: np.ndarray) -> dict:
    """从完整 sRGB RGB uint8 数组返回完整色相群分解

    面积口径以固定种子分层抽样估计；找峰与归属在 OKLCH 轴，范围与主方向
    展示在 HSB 轴。原始等通道样本的 a/b 规范化为 0，消除浮点误差造成的
    近中性残差 chroma。近中性及极暗内容单列，不计入群数。
    """
    rgb, weights = sample_hue_group_pixels(img_array)
    rgb01 = rgb.astype(np.float64) / 255.0
    lab = srgb_to_oklab(rgb01)
    equal = (rgb[:, 0] == rgb[:, 1]) & (rgb[:, 1] == rgb[:, 2])
    lab[equal, 1] = 0.0
    lab[equal, 2] = 0.0
    L, C, h = oklab_to_lch(lab)
    hsb_h = srgb_hsb_hue(rgb01)
    total_area = float(weights.sum())
    total_chroma = float(np.sum(weights * C))
    visible = _hue_group_visible(C, L)
    name_cache: dict = {}
    groups, other_members = _hue_group_decompose(
        lab, C, h, hsb_h, weights, visible, total_area, total_chroma,
        name_cache)
    other = (_hue_group_other_entry(
        lab, C, h, hsb_h, weights, other_members, total_area, total_chroma,
        name_cache) if other_members.size else None)
    neutral = None
    neutral_mask = ~visible
    if neutral_mask.any():
        area_pct, chroma_pct = _hue_group_area_chroma(
            weights[neutral_mask], C[neutral_mask], total_area, total_chroma)
        neutral = {
            'area_pct': area_pct,
            'chroma_pct': chroma_pct,
            'composition': _hue_group_neutral_composition(
                lab, C, weights, neutral_mask),
        }
    return {'groups': groups, 'other_colored': other,
            'neutral_and_dark': neutral}


# ==================== 主入口 ====================

def analyze_lab(lab: np.ndarray) -> dict:
    """分析 OKLab 像素数组，返回结果字典（另附 wheel 可视化字段）

    统计权重用 OKLCH chroma；对外报告的色相角度/色名 id 用 HSB 轴
    （主项目色相标准）；冷暖投影仍用 OKLCH 色相（感知均匀）。
    """
    L, C, h = oklab_to_lch(lab)
    # sRGB 只还原一次，HSB 色相轴与彩色度 M 共用（往返误差可忽略）
    srgb = oklab_to_srgb_float(lab)
    hsb_h = srgb_hsb_hue(srgb)
    a = lab[:, 1]
    b = lab[:, 2]
    mean_chroma = float(C.mean())

    # 全局灰调边界分支：整图彩度趋近 0 时视为黑白/灰调，
    # 色相无意义，冷暖统一置中性（配色结构另有同名判定）
    warmth = ({'value': 0.0, 'label_key': 'warmth_neutral'}
              if mean_chroma < ACHROMATIC_EPS else analyze_warmth(C, h))

    harmony_key, harmony_fit = analyze_harmony_fit(C, h, mean_chroma)

    chroma_dist = analyze_chroma_dist(C)
    chroma_dist.update(analyze_colorfulness(srgb * 255.0))

    # 色轮密度图：角度 = HSB 色相，半径 = OKLCH chroma（复用上方中间量，免重复计算）
    wheel, _, _ = np.histogram2d(
        hsb_h, np.clip(C, 0.0, WHEEL_CHROMA_MAX),
        bins=[WHEEL_HUE_BINS, WHEEL_CHROMA_BINS],
        range=[[0.0, 360.0], [0.0, WHEEL_CHROMA_MAX]],
    )

    return {
        'cast': analyze_cast(a, b, C, L),
        'zones': analyze_zones(L, C, h, hsb_h),
        'harmony': harmony_key,
        'harmony_fit': harmony_fit,
        'palette': analyze_palette(lab),
        'warmth': warmth,
        'chroma_dist': chroma_dist,
        'wheel': wheel,
    }


def analyze_color_distribution(
    img_array: np.ndarray,
    sample_step: int | None = None,
) -> dict:
    """分析一张图片的色彩分布（core 公开 API）

    Args:
        img_array: RGB uint8 数组 (H, W, 3)，已由图片加载层完成 ICC→sRGB 归一
        sample_step: 硬分区占比的采样步长；None 按 fast 自适应，与明度分析
            共用 get_luminance_sample_step()，避免调用方漏传时对 24MP 全图逐像素计算

    Returns:
        结果字典，另附可视化字段：
        wheel（72 角度 × 24 半径的 chroma 直方图，色轮密度图用）、
        hue_groups（按原图像素分层抽样得到的色相群、其他彩色与近中性及极暗
        内容完整分解）、image_size（原始宽高 (w, h)）。zones[*]['luminance_pct']
        为 Rec.709 明度硬分区占比（三区合计 100），与明度分析同图同步长结果
        一致；其余分区字段仍来自降采样后的 1024 数组。整个 dict 可直接进缓存，
        命中零计算。
    """
    h0, w0 = img_array.shape[:2]
    if sample_step is None:
        sample_step = get_luminance_sample_step(w0, h0, 'fast')
    # 硬占比在长边降到 1024 之前、按调用方传入的完整图采样计算：口径与明度
    # 分析相同，同图同步长下三区占比逐值一致
    hard = luminance_zone_pcts(
        calculate_luminance_from_array(img_array[::sample_step, ::sample_step]))

    # 色相群必须从原像素抽样：双线性缩图会把细密纹理混成原图不存在的颜色
    hue_groups = analyze_hue_groups(img_array)
    if max(h0, w0) > MAX_DIM:
        # 长边降采样到 MAX_DIM（BILINEAR），统计结果几乎无差别
        scale = MAX_DIM / max(h0, w0)
        new_size = (max(1, round(w0 * scale)), max(1, round(h0 * scale)))
        img = Image.fromarray(img_array, mode='RGB').resize(
            new_size, Image.Resampling.BILINEAR)
        img_array = np.asarray(img, dtype=np.uint8)

    result = analyze_lab(srgb_to_oklab(img_array.reshape(-1, 3)))
    for key in ('dark', 'mid', 'bright'):
        result['zones'][key]['luminance_pct'] = hard[key]
    result['hue_groups'] = hue_groups
    result['image_size'] = (w0, h0)
    return result


# ==================== 结果缓存 ====================

def _hue_group_token() -> tuple:
    """色相群口径标识：任一常量变化都会换键，旧结果不再命中

    每次取键时读取当前常量，便于测试逐项替换后验证隔离。
    """
    return (
        HUE_GROUP_ALGORITHM_VERSION,
        HUE_GROUP_SAMPLE_SEED,
        HUE_GROUP_SAMPLE_LONG_EDGE,
        HUE_BINS,
        HUE_SMOOTH_SIGMA,
        HUE_GROUP_NEUTRAL_CHROMA,
        HUE_GROUP_DARK_L,
        HUE_GROUP_MAX_DISTANCE,
        HUE_GROUP_GRID_STEP,
        HUE_GROUP_MIN_AREA_PCT,
        HUE_GROUP_MIN_CHROMA_PCT,
        HUE_GROUP_DIRECTION_MIN_RESULTANT,
        HUE_GROUP_NEUTRAL_L_GROUPS,
    )


class ColorDistributionCache(BaseCache):
    """色彩分布分析缓存管理器

    使用LRU策略管理分析结果缓存，避免重复计算同一张图片的色彩分布。

    缓存键格式: (image_fingerprint, naming_model_version,
    naming_schema_version, sampling_mode, hue_group_token)
    """

    def __init__(self, max_size: int = 20):
        """初始化色彩分布分析缓存

        Args:
            max_size: 最大缓存条目数，默认20
        """
        super().__init__(max_size)

    def get(self, image_key: str, sampling_mode: str) -> dict | None:
        """获取缓存的分析结果

        Args:
            image_key: 图片指纹键
            sampling_mode: 采样模式，'fast' 或 'fine'

        Returns:
            dict | None: 缓存的分析结果，未命中返回None
        """
        key = self._get_key(image_key, sampling_mode)
        return self._get_from_cache(key)

    def set(self, image_key: str, result: dict, sampling_mode: str) -> None:
        """存储分析结果到缓存

        Args:
            image_key: 图片指纹键
            result: 分析结果
            sampling_mode: 采样模式，'fast' 或 'fine'
        """
        key = self._get_key(image_key, sampling_mode)
        self._set_to_cache(key, result)

    def _get_key(self, image_key: str, sampling_mode: str) -> tuple:
        """生成缓存键（任一构成变化即不命中）

        键含图片指纹、命名模型版本、命名契约 schema 版本、采样模式与色相群
        口径。模型版本由构建器从 schema、结构、k、状态阈值、低彩参数、训练
        数据与词表指纹派生，因此模型或词表更换都会换键；schema 版本另列，
        使契约升版而模型文件未同步时旧结果也不会命中。

        Args:
            image_key: 图片指纹键
            sampling_mode: 采样模式，'fast' 或 'fine'

        Returns:
            tuple: 缓存键元组
        """
        return (image_key, get_naming_model_version(), MODEL_SCHEMA_VERSION,
                sampling_mode, _hue_group_token())


# 全局缓存实例
_color_distribution_cache: ColorDistributionCache | None = None


def get_color_distribution_cache() -> ColorDistributionCache:
    """获取全局色彩分布分析缓存实例

    Returns:
        ColorDistributionCache: 全局缓存实例
    """
    global _color_distribution_cache
    if _color_distribution_cache is None:
        _color_distribution_cache = ColorDistributionCache()
    return _color_distribution_cache


def clear_color_distribution_cache() -> None:
    """清空全局色彩分布分析缓存"""
    if _color_distribution_cache is not None:
        _color_distribution_cache.clear()
