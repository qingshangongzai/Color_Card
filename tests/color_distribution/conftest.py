"""色彩分布分析测试共享工具

合成信号辅助：只构造色相／彩度数组的用例，需要把 sRGB 三元组换算成
引擎统计所用的 OKLCH 色相角。
"""

import numpy as np

from core.color_space import oklab_to_lch, srgb_to_oklab


def ok_hue(rgb: tuple[int, int, int]) -> float:
    """sRGB 0~255 三元组的 OKLCH 色相角（构造合成信号的 h_ok）"""
    return float(oklab_to_lch(srgb_to_oklab(np.array([rgb], dtype=np.uint8)))[2][0])
