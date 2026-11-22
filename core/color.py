# 标准库导入
import colorsys
from typing import Any

# 第三方库导入
import numpy as np
from PySide6.QtGui import QImage

# 项目模块导入
from .color_scheme_cache import get_color_scheme_cache


# ==================== 色彩空间转换矩阵 ====================

_COLORSPACE_MATRICES = {
    'sRGB': {
        'rgb_to_xyz': [
            [0.4124564, 0.3575761, 0.1804375],
            [0.2126729, 0.7151522, 0.0721750],
            [0.0193339, 0.1191920, 0.9503041],
        ],
        'xyz_to_rgb': [
            [ 3.2404542, -1.5371385, -0.4985314],
            [-0.9692660,  1.8760108,  0.0415560],
            [ 0.0556434, -0.2040259,  1.0572252],
        ],
        'white_point': (0.95047, 1.00000, 1.08883),
        'gamma': 2.2,
        'use_srgb_curve': True,
    },
    'Adobe RGB': {
        'rgb_to_xyz': [
            [0.5767309, 0.1855540, 0.1881852],
            [0.2973769, 0.6273491, 0.0752741],
            [0.0270343, 0.0706872, 0.9911085],
        ],
        'xyz_to_rgb': [
            [ 2.0413690, -0.5649464, -0.3446944],
            [-0.9692660,  1.8760108,  0.0415560],
            [ 0.0134474, -0.1183897,  1.0154096],
        ],
        'white_point': (0.95047, 1.00000, 1.08883),
        'gamma': 2.2,
        'use_srgb_curve': False,
    },
    'ProPhoto RGB': {
        'rgb_to_xyz': [
            [0.7976749, 0.1351917, 0.0313534],
            [0.2880402, 0.7118741, 0.0000857],
            [0.0000000, 0.0000000, 0.8252100],
        ],
        'xyz_to_rgb': [
            [ 1.3459433, -0.2556075, -0.0511118],
            [-0.5445989,  1.5081673,  0.0205351],
            [ 0.0000000,  0.0000000,  1.2118128],
        ],
        'white_point': (0.96422, 1.00000, 0.82521),
        'gamma': 1.8,
        'use_srgb_curve': False,
    },
    'DCI-P3': {
        'rgb_to_xyz': [
            [0.4865709, 0.2656677, 0.1982173],
            [0.2289746, 0.6917385, 0.0792869],
            [0.0000000, 0.0451134, 1.0439444],
        ],
        'xyz_to_rgb': [
            [ 2.4934969, -0.9313836, -0.4027108],
            [-0.8294890,  1.7626641,  0.0236247],
            [ 0.0358458, -0.0761724,  0.9568845],
        ],
        'white_point': (0.89459, 1.00000, 1.40634),
        'gamma': 2.6,
        'use_srgb_curve': False,
    },
    'Display P3': {
        'rgb_to_xyz': [
            [0.4865709, 0.2656677, 0.1982173],
            [0.2289746, 0.6917385, 0.0792869],
            [0.0000000, 0.0451134, 1.0439444],
        ],
        'xyz_to_rgb': [
            [ 2.4934969, -0.9313836, -0.4027108],
            [-0.8294890,  1.7626641,  0.0236247],
            [ 0.0358458, -0.0761724,  0.9568845],
        ],
        'white_point': (0.95047, 1.00000, 1.08883),
        'gamma': 2.2,
        'use_srgb_curve': True,
    },
}


def _get_colorspace_matrices(colorspace_name: str) -> dict:
    """获取色彩空间转换矩阵，未知色彩空间回退 sRGB"""
    return _COLORSPACE_MATRICES.get(colorspace_name, _COLORSPACE_MATRICES['sRGB'])


# ==================== Gamma 转换辅助函数 ====================

def _srgb_to_linear(c: float) -> float:
    """sRGB 非线性值转线性值"""
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(c: float) -> float:
    """线性值转 sRGB 非线性值"""
    if c <= 0.0031308:
        return c * 12.92
    return 1.055 * (c ** (1.0 / 2.4)) - 0.055


def _lab_f(t: float) -> float:
    """LAB 色彩空间 f 函数"""
    if t > 0.008856:
        return t ** (1/3)
    return 7.787 * t + 16/116


def _lab_f_inv(t: float) -> float:
    """LAB 色彩空间 f 函数的逆函数"""
    delta = 6 / 29
    if t > delta:
        return t ** 3
    return 3 * (delta ** 2) * (t - 4 / 29)


def _linear_to_gamma_srgb(c: float) -> float:
    """线性值转 sRGB Gamma"""
    if c <= 0.0031308:
        return c * 12.92
    return 1.055 * (c ** (1 / 2.4)) - 0.055


def _linear_to_gamma_generic(c: float, gamma: float) -> float:
    """线性值转通用 Gamma"""
    return c ** (1.0 / gamma)


def calculate_luminance_from_array(rgb_array: np.ndarray, gamma: float = 2.2) -> np.ndarray:
    """从RGB数组计算明度（向量化计算）

    使用 Rec. 709 标准计算亮度值，包含 sRGB Gamma 校正

    Args:
        rgb_array: RGB数组，形状为 (H, W, 3)，值范围 0-255
        gamma: Gamma 值（默认 2.2，sRGB 标准）

    Returns:
        np.ndarray: 明度数组，形状为 (H, W)，值范围 0-255
    """
    # 归一化到 0-1
    rgb = rgb_array.astype(np.float32) / 255.0

    if gamma == 2.2:
        # sRGB Gamma 校正到线性空间
        linear = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    else:
        linear = rgb ** gamma

    # Rec. 709 系数计算线性亮度
    luminance_linear = 0.2126 * linear[:, :, 0] + 0.7152 * linear[:, :, 1] + 0.0722 * linear[:, :, 2]

    if gamma == 2.2:
        # 从线性空间转回 sRGB
        luminance = np.where(
            luminance_linear <= 0.0031308,
            luminance_linear * 12.92,
            1.055 * (luminance_linear ** (1.0 / 2.4)) - 0.055
        )
    else:
        luminance = luminance_linear ** (1.0 / gamma)

    # 转换到 0-255 并四舍五入
    return np.clip(np.round(luminance * 255), 0, 255).astype(np.uint8)


def _qimage_to_numpy(image: QImage) -> np.ndarray:
    """QImage转NumPy数组（使用bits()直接内存访问）

    Args:
        image: QImage对象

    Returns:
        np.ndarray: RGB数组 (H, W, 3)
    """
    width = image.width()
    height = image.height()

    # 确保格式为RGB888
    if image.format() != QImage.Format.Format_RGB888:
        image = image.convertToFormat(QImage.Format.Format_RGB888)

    # 直接访问内存
    ptr = image.bits()
    bytes_per_line = image.bytesPerLine()

    # 创建NumPy数组（考虑行对齐）
    if bytes_per_line == width * 3:
        # 无行对齐，直接转换
        arr = np.array(ptr, dtype=np.uint8).reshape((height, width, 3))
    else:
        # 有行对齐，需要逐行复制
        arr = np.zeros((height, width, 3), dtype=np.uint8)
        for y in range(height):
            offset = y * bytes_per_line
            row = np.array(ptr[offset:offset + width * 3], dtype=np.uint8)
            arr[y] = row.reshape((width, 3))

    return arr


# ==================== 配色常量定义 ====================

SATURATION_STEPS = [1.0, 0.75, 0.5, 0.25]
MIN_SATURATION = 20
DEFAULT_BRIGHTNESS_STEPS = [100.0, 90.0, 80.0, 70.0]

# Zone分区宽度常量 (255/9 = 28.333...)
ZONE_WIDTH = 255 / 9


# 明度三分区（暗/中/亮）的唯一边界来源，供明度分析与色彩分布共同使用
def get_luminance_zone_bounds() -> tuple[int, int, int, int]:
    """返回三分区的闭区间边界：(暗部上界, 中部下界, 中部上界, 亮部下界)

    Returns:
        tuple[int, int, int, int]: 四个边界值，由 ZONE_WIDTH 派生
    """
    dark_max = round(3 * ZONE_WIDTH)
    mid_max = round(6 * ZONE_WIDTH)
    return (dark_max, dark_max + 1, mid_max, mid_max + 1)


def luminance_zone_pcts(gray: np.ndarray) -> dict[str, float]:
    """统计 0~255 灰度的暗/中/亮百分比，三区合计 100

    Args:
        gray: 灰度数组，值为 0-255

    Returns:
        dict[str, float]: 键固定为 dark/mid/bright，空数组返回三个 0.0
    """
    dark_max, mid_min, mid_max, bright_min = get_luminance_zone_bounds()
    total = gray.size
    if total == 0:
        return {'dark': 0.0, 'mid': 0.0, 'bright': 0.0}

    return {
        'dark': float(np.count_nonzero(gray <= dark_max) / total * 100),
        'mid': float(np.count_nonzero((gray >= mid_min) & (gray <= mid_max)) / total * 100),
        'bright': float(np.count_nonzero(gray >= bright_min) / total * 100),
    }


def get_luminance_sample_step(width: int, height: int, sampling_mode: str) -> int:
    """按图片像素数与采样模式返回明度采样步长

    Args:
        width: 图片宽度（像素）
        height: 图片高度（像素）
        sampling_mode: 采样模式，'fine' 返回 1，其余按 fast 规则

    Returns:
        int: 采样步长，fine 为 1，fast 为 2/3/4/5/6
    """
    if sampling_mode == 'fine':
        return 1

    pixel_count = width * height
    if pixel_count > 20_000_000:
        return 6
    if pixel_count > 8_000_000:
        return 5
    if pixel_count > 4_000_000:
        return 4
    if pixel_count > 1_000_000:
        return 3
    return 2


def _generate_saturation_steps(base_saturation: float, count: int) -> list[float]:
    """生成饱和度递减序列

    Args:
        base_saturation: 基准饱和度 (0-100)
        count: 生成数量

    Returns:
        list[float]: 饱和度列表，所有值不低于 MIN_SATURATION
    """
    if count == 4:
        return [
            base_saturation,
            max(MIN_SATURATION, base_saturation * SATURATION_STEPS[1]),
            max(MIN_SATURATION, base_saturation * SATURATION_STEPS[2]),
            max(MIN_SATURATION, base_saturation * SATURATION_STEPS[3])
        ]
    step = (base_saturation - MIN_SATURATION) / max(count - 1, 1)
    return [max(MIN_SATURATION, base_saturation - i * step) for i in range(count)]


def _generate_brightness_steps(count: int) -> list[float]:
    """生成明度递减序列

    Args:
        count: 生成数量

    Returns:
        list[float]: 明度列表
    """
    if count == 4:
        return DEFAULT_BRIGHTNESS_STEPS.copy()
    return [100 - i * (30 / max(count - 1, 1)) for i in range(count)]


def rgb_to_hsb(r: int, g: int, b: int) -> tuple[float, float, float]:
    """将RGB转换为HSB (Hue, Saturation, Brightness)

    Args:
        r: 红色通道值 (0-255)
        g: 绿色通道值 (0-255)
        b: 蓝色通道值 (0-255)

    Returns:
        tuple: (色相 0-360, 饱和度 0-100, 亮度 0-100)
    """
    r_norm, g_norm, b_norm = r / 255.0, g / 255.0, b / 255.0
    h, s, v = colorsys.rgb_to_hsv(r_norm, g_norm, b_norm)
    return h * 360, s * 100, v * 100


def rgb_to_lab(r: int, g: int, b: int, colorspace_name: str = 'sRGB') -> tuple[float, float, float]:
    """将RGB转换为LAB颜色空间

    Args:
        r: 红色通道值 (0-255)
        g: 绿色通道值 (0-255)
        b: 蓝色通道值 (0-255)
        colorspace_name: 色彩空间名称，默认 sRGB

    Returns:
        tuple: (L 0-100, A -128-127, B -128-127)
    """
    cs = _get_colorspace_matrices(colorspace_name)
    m = cs['rgb_to_xyz']
    wp = cs['white_point']
    gamma = cs['gamma']
    use_srgb_curve = cs.get('use_srgb_curve', False)

    r_norm, g_norm, b_norm = r / 255.0, g / 255.0, b / 255.0

    if use_srgb_curve:
        r_norm = ((r_norm + 0.055) / 1.055) ** 2.4 if r_norm > 0.04045 else r_norm / 12.92
        g_norm = ((g_norm + 0.055) / 1.055) ** 2.4 if g_norm > 0.04045 else g_norm / 12.92
        b_norm = ((b_norm + 0.055) / 1.055) ** 2.4 if b_norm > 0.04045 else b_norm / 12.92
    else:
        r_norm = r_norm ** gamma
        g_norm = g_norm ** gamma
        b_norm = b_norm ** gamma

    x = r_norm * m[0][0] + g_norm * m[0][1] + b_norm * m[0][2]
    y = r_norm * m[1][0] + g_norm * m[1][1] + b_norm * m[1][2]
    z = r_norm * m[2][0] + g_norm * m[2][1] + b_norm * m[2][2]

    x, y, z = x / wp[0], y / wp[1], z / wp[2]

    L = 116 * _lab_f(y) - 16
    A = 500 * (_lab_f(x) - _lab_f(y))
    B = 200 * (_lab_f(y) - _lab_f(z))

    return L, A, B


def rgb_to_hex(r: int, g: int, b: int) -> str:
    """将RGB转换为16进制颜色值

    Args:
        r: 红色通道值 (0-255)
        g: 绿色通道值 (0-255)
        b: 蓝色通道值 (0-255)

    Returns:
        str: 16进制颜色值，如 "#FF0000"
    """
    return f"#{r:02X}{g:02X}{b:02X}"


def hex_to_rgb(hex_value: str) -> tuple[int, int, int]:
    """将16进制颜色值转换为RGB

    Args:
        hex_value: 16进制颜色值，如 "#FF0000" 或 "FF0000"

    Returns:
        tuple: (R 0-255, G 0-255, B 0-255)

    Raises:
        ValueError: 当输入格式无效时
    """
    # 移除 # 前缀和空白字符
    hex_value = hex_value.lstrip('#').strip().upper()

    # 验证长度
    if len(hex_value) != 6:
        raise ValueError("无效的16进制颜色值，必须是6位十六进制数")

    # 验证字符有效性
    if not all(c in '0123456789ABCDEF' for c in hex_value):
        raise ValueError("无效的16进制颜色值，包含非法字符")

    # 转换为RGB
    r = int(hex_value[0:2], 16)
    g = int(hex_value[2:4], 16)
    b = int(hex_value[4:6], 16)

    return r, g, b


def rgb_to_hsl(r: int, g: int, b: int) -> tuple[float, float, float]:
    """将RGB转换为HSL (Hue, Saturation, Lightness)

    Args:
        r: 红色通道值 (0-255)
        g: 绿色通道值 (0-255)
        b: 蓝色通道值 (0-255)

    Returns:
        tuple: (色相 0-360, 饱和度 0-100, 亮度 0-100)
    """
    r_norm, g_norm, b_norm = r / 255.0, g / 255.0, b / 255.0
    H, L, S = colorsys.rgb_to_hls(r_norm, g_norm, b_norm)
    return H * 360, S * 100, L * 100


def rgb_to_cmyk(r: int, g: int, b: int) -> tuple[float, float, float, float]:
    """将RGB转换为CMYK (Cyan, Magenta, Yellow, Key/Black)

    Args:
        r: 红色通道值 (0-255)
        g: 绿色通道值 (0-255)
        b: 蓝色通道值 (0-255)

    Returns:
        tuple: (C 0-100, M 0-100, Y 0-100, K 0-100)
    """
    r_norm, g_norm, b_norm = r / 255.0, g / 255.0, b / 255.0

    k = 1 - max(r_norm, g_norm, b_norm)
    if k == 1:
        return 0, 0, 0, 100

    c = (1 - r_norm - k) / (1 - k)
    m = (1 - g_norm - k) / (1 - k)
    y = (1 - b_norm - k) / (1 - k)

    return c * 100, m * 100, y * 100, k * 100


# ==================== 内部辅助函数 (用于批量处理) ====================

def _rgb_to_hsb_normalized(r_norm: float, g_norm: float, b_norm: float) -> tuple[float, float, float]:
    """将归一化的RGB转换为HSB (内部函数)

    Args:
        r_norm: 红色通道归一化值 (0.0-1.0)
        g_norm: 绿色通道归一化值 (0.0-1.0)
        b_norm: 蓝色通道归一化值 (0.0-1.0)

    Returns:
        tuple: (色相 0-360, 饱和度 0-100, 亮度 0-100)
    """
    h, s, v = colorsys.rgb_to_hsv(r_norm, g_norm, b_norm)
    return h * 360, s * 100, v * 100


def _rgb_to_lab_normalized(
    r_norm: float, g_norm: float, b_norm: float,
    colorspace_name: str = 'sRGB'
) -> tuple[float, float, float]:
    """将归一化的RGB转换为LAB (内部函数)

    Args:
        r_norm: 红色通道归一化值 (0.0-1.0)
        g_norm: 绿色通道归一化值 (0.0-1.0)
        b_norm: 蓝色通道归一化值 (0.0-1.0)
        colorspace_name: 色彩空间名称,默认 sRGB

    Returns:
        tuple: (L 0-100, A -128-127, B -128-127)
    """
    cs = _get_colorspace_matrices(colorspace_name)
    m = cs['rgb_to_xyz']
    wp = cs['white_point']
    gamma = cs['gamma']
    use_srgb_curve = cs.get('use_srgb_curve', False)

    # Gamma 校正
    if use_srgb_curve:
        r_norm = ((r_norm + 0.055) / 1.055) ** 2.4 if r_norm > 0.04045 else r_norm / 12.92
        g_norm = ((g_norm + 0.055) / 1.055) ** 2.4 if g_norm > 0.04045 else g_norm / 12.92
        b_norm = ((b_norm + 0.055) / 1.055) ** 2.4 if b_norm > 0.04045 else b_norm / 12.92
    else:
        r_norm = r_norm ** gamma
        g_norm = g_norm ** gamma
        b_norm = b_norm ** gamma

    # 转换到XYZ
    x = r_norm * m[0][0] + g_norm * m[0][1] + b_norm * m[0][2]
    y = r_norm * m[1][0] + g_norm * m[1][1] + b_norm * m[1][2]
    z = r_norm * m[2][0] + g_norm * m[2][1] + b_norm * m[2][2]

    x, y, z = x / wp[0], y / wp[1], z / wp[2]

    # 转换到LAB
    L = 116 * _lab_f(y) - 16
    A = 500 * (_lab_f(x) - _lab_f(y))
    B = 200 * (_lab_f(y) - _lab_f(z))

    return L, A, B


def _rgb_to_hsl_normalized(r_norm: float, g_norm: float, b_norm: float) -> tuple[float, float, float]:
    """将归一化的RGB转换为HSL (内部函数)

    Args:
        r_norm: 红色通道归一化值 (0.0-1.0)
        g_norm: 绿色通道归一化值 (0.0-1.0)
        b_norm: 蓝色通道归一化值 (0.0-1.0)

    Returns:
        tuple: (色相 0-360, 饱和度 0-100, 亮度 0-100)
    """
    H, L, S = colorsys.rgb_to_hls(r_norm, g_norm, b_norm)
    return H * 360, S * 100, L * 100


def _rgb_to_cmyk_normalized(r_norm: float, g_norm: float, b_norm: float) -> tuple[float, float, float, float]:
    """将归一化的RGB转换为CMYK (内部函数)

    Args:
        r_norm: 红色通道归一化值 (0.0-1.0)
        g_norm: 绿色通道归一化值 (0.0-1.0)
        b_norm: 蓝色通道归一化值 (0.0-1.0)

    Returns:
        tuple: (C 0-100, M 0-100, Y 0-100, K 0-100)
    """
    k = 1 - max(r_norm, g_norm, b_norm)
    if k == 1:
        return 0, 0, 0, 100

    c = (1 - r_norm - k) / (1 - k)
    m = (1 - g_norm - k) / (1 - k)
    y = (1 - b_norm - k) / (1 - k)

    return c * 100, m * 100, y * 100, k * 100


def convert_rgb_colorspace(
    r: int, g: int, b: int,
    source_colorspace: str,
    target_colorspace: str
) -> tuple[int, int, int]:
    """将RGB值从源色彩空间转换到目标色彩空间

    使用LAB作为中介色彩空间进行转换。

    Args:
        r: 红色通道值 (0-255)
        g: 绿色通道值 (0-255)
        b: 蓝色通道值 (0-255)
        source_colorspace: 源色彩空间名称
        target_colorspace: 目标色彩空间名称

    Returns:
        tuple: (R, G, B) 目标色彩空间的RGB值
    """
    if source_colorspace == target_colorspace:
        return r, g, b

    try:
        L, A, B_lab = rgb_to_lab(r, g, b, source_colorspace)
        return lab_to_rgb(L, A, B_lab, target_colorspace)
    except (ValueError, KeyError):
        return r, g, b


def get_color_info(r: int, g: int, b: int, colorspace_name: str = 'sRGB') -> dict[str, Any]:
    """获取颜色的完整信息

    Args:
        r: 红色通道值 (0-255)
        g: 绿色通道值 (0-255)
        b: 蓝色通道值 (0-255)
        colorspace_name: 色彩空间名称，默认 sRGB

    Returns:
        dict: 包含RGB、HSB、LAB、HEX、HSL、CMYK颜色信息的字典
    """
    H, S, B = rgb_to_hsb(r, g, b)
    L, A, B_lab = rgb_to_lab(r, g, b, colorspace_name)
    H2, S2, L2 = rgb_to_hsl(r, g, b)
    C, M, Y, K = rgb_to_cmyk(r, g, b)

    return {
        'rgb': (r, g, b),
        'hsb': (round(H), round(S), round(B)),
        'lab': (round(L), round(A), round(B_lab)),
        'hsl': (round(H2), round(S2), round(L2)),
        'cmyk': (round(C), round(M), round(Y), round(K)),
        'rgb_display': (r, g, b),
        'hex': rgb_to_hex(r, g, b)
    }


def get_color_info_batch(rgb_list: list[tuple[int, int, int]], colorspace_name: str = 'sRGB') -> list[dict[str, Any]]:
    """批量获取颜色信息 (性能优化版本)

    预先归一化所有颜色,避免重复计算,适用于批量处理场景

    Args:
        rgb_list: RGB颜色列表,每个元素为 (R, G, B) 元组
        colorspace_name: 色彩空间名称,默认 sRGB

    Returns:
        list: 颜色信息字典列表,每个字典包含 RGB、HSB、LAB、HSL、CMYK、HEX 信息
    """
    results = []
    for r, g, b in rgb_list:
        # 统一归一化一次
        r_norm, g_norm, b_norm = r / 255.0, g / 255.0, b / 255.0

        # 使用内部函数处理
        H, S, B = _rgb_to_hsb_normalized(r_norm, g_norm, b_norm)
        L, A, B_lab = _rgb_to_lab_normalized(r_norm, g_norm, b_norm, colorspace_name)
        H2, S2, L2 = _rgb_to_hsl_normalized(r_norm, g_norm, b_norm)
        C, M, Y, K = _rgb_to_cmyk_normalized(r_norm, g_norm, b_norm)

        results.append({
            'rgb': (r, g, b),
            'hsb': (round(H), round(S), round(B)),
            'lab': (round(L), round(A), round(B_lab)),
            'hsl': (round(H2), round(S2), round(L2)),
            'cmyk': (round(C), round(M), round(Y), round(K)),
            'rgb_display': (r, g, b),
            'hex': rgb_to_hex(r, g, b)
        })

    return results


def get_luminance(r: int, g: int, b: int, gamma: float = 2.2) -> int:
    """计算像素的明度值 (0-255)

    使用 Rec. 709 标准计算亮度值，包含 Gamma 校正
    这是 Lightroom、Photoshop 等专业软件使用的标准方法

    Args:
        r: 红色通道值 (0-255)
        g: 绿色通道值 (0-255)
        b: 蓝色通道值 (0-255)
        gamma: Gamma 值（默认 2.2，sRGB 标准）

    Returns:
        int: 明度值 (0-255)
    """
    r_norm = r / 255.0
    g_norm = g / 255.0
    b_norm = b / 255.0

    if gamma == 2.2:
        r_linear = _srgb_to_linear(r_norm)
        g_linear = _srgb_to_linear(g_norm)
        b_linear = _srgb_to_linear(b_norm)
    else:
        r_linear = r_norm ** gamma
        g_linear = g_norm ** gamma
        b_linear = b_norm ** gamma

    luminance_linear = 0.2126 * r_linear + 0.7152 * g_linear + 0.0722 * b_linear

    if gamma == 2.2:
        luminance_output = _linear_to_srgb(luminance_linear)
    else:
        luminance_output = luminance_linear ** (1.0 / gamma)

    return min(255, round(luminance_output * 255))


def get_zone(luminance: int) -> str:
    """根据明度值返回区域编号

    将 0-255 的明度值分为9个区域：
    Zone 0-1: 0-28     (最暗)
    Zone 1-2: 28-56
    Zone 2-3: 56-85
    Zone 3-4: 85-113
    Zone 4-5: 113-141
    Zone 5-6: 141-170
    Zone 6-7: 170-198
    Zone 7-8: 198-226
    Zone 8-9: 226-255  (最亮)

    Args:
        luminance: 明度值 (0-255)

    Returns:
        str: 区域编号字符串，如 "3-4"
    """
    zone_index = min(int(luminance / ZONE_WIDTH), 8)
    return f"{zone_index}-{zone_index + 1}"


def get_zone_bounds(zone_str: str) -> tuple[int, int]:
    """获取区域对应的明度范围

    Args:
        zone_str: 区域编号，如 "3-4"

    Returns:
        tuple: (min_luminance, max_luminance) 元组
    """
    start = int(zone_str.split('-')[0])
    min_lum = int(start * ZONE_WIDTH)
    max_lum = int((start + 1) * ZONE_WIDTH)
    if max_lum < 255:
        max_lum -= 1
    return (min_lum, max_lum)


def calculate_histogram(image, sample_step: int = 4, gamma: float = 2.2) -> list[int]:
    """计算图片的明度直方图（使用NumPy向量化优化）

    Args:
        image: QImage 对象
        sample_step: 采样步长，每隔N个像素采样一次（默认4）
        gamma: Gamma 值（默认 2.2，sRGB 标准）

    Returns:
        list: 长度为256的列表，表示每个明度值的像素数量
    """
    if image is None or image.isNull():
        return [0] * 256

    arr = _qimage_to_numpy(image)
    sampled = arr[::sample_step, ::sample_step]

    luminance = calculate_luminance_from_array(sampled, gamma)

    histogram = np.bincount(luminance.flatten(), minlength=256)

    return histogram.tolist()


def calculate_rgb_histogram(image, sample_step: int = 4) -> tuple[list[int], list[int], list[int]]:
    """计算图片的RGB直方图（使用NumPy向量化优化）

    Args:
        image: QImage 对象
        sample_step: 采样步长，每隔N个像素采样一次（默认4）

    Returns:
        tuple: 三个长度为256的列表的元组 (R_histogram, G_histogram, B_histogram)
    """
    if image is None or image.isNull():
        return [0] * 256, [0] * 256, [0] * 256

    arr = _qimage_to_numpy(image)
    sampled = arr[::sample_step, ::sample_step]

    r = sampled[:, :, 0].flatten()
    g = sampled[:, :, 1].flatten()
    b = sampled[:, :, 2].flatten()

    histogram_r = np.bincount(r, minlength=256)
    histogram_g = np.bincount(g, minlength=256)
    histogram_b = np.bincount(b, minlength=256)

    return histogram_r.tolist(), histogram_g.tolist(), histogram_b.tolist()


def calculate_hue_histogram(image, sample_step: int = 4) -> list[int]:
    """计算色相直方图（使用NumPy向量化优化）

    Args:
        image: QImage 对象
        sample_step: 采样步长，每隔N个像素采样一次（默认4）

    Returns:
        list: 长度为360的列表，表示每个色相值的像素数量
    """
    if image is None or image.isNull():
        return [0] * 360

    arr = _qimage_to_numpy(image)
    sampled = arr[::sample_step, ::sample_step]

    r = sampled[:, :, 0].astype(np.float32) / 255.0
    g = sampled[:, :, 1].astype(np.float32) / 255.0
    b = sampled[:, :, 2].astype(np.float32) / 255.0

    h, s, v = _rgb_to_hsv_vectorized(r, g, b)

    valid_mask = (s > 0.1) & (v > 0.1)
    valid_hues = h[valid_mask].astype(np.uint16)

    histogram = np.bincount(valid_hues, minlength=360)

    return histogram.tolist()


def _rgb_to_hsv_vectorized(r: np.ndarray, g: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """向量化RGB转HSV

    Args:
        r, g, b: RGB通道数组，值范围0-1

    Returns:
        tuple: (h, s, v) 色相(0-360), 饱和度(0-1), 明度(0-1)
    """
    max_val = np.maximum(np.maximum(r, g), b)
    min_val = np.minimum(np.minimum(r, g), b)
    diff = max_val - min_val

    h = np.zeros_like(r)
    mask = diff != 0

    mask_r = mask & (max_val == r)
    h[mask_r] = (60 * ((g[mask_r] - b[mask_r]) / diff[mask_r]) + 360) % 360

    mask_g = mask & (max_val == g)
    h[mask_g] = (60 * ((b[mask_g] - r[mask_g]) / diff[mask_g]) + 120) % 360

    mask_b = mask & (max_val == b)
    h[mask_b] = (60 * ((r[mask_b] - g[mask_b]) / diff[mask_b]) + 240) % 360

    s = np.zeros_like(r)
    s[max_val != 0] = diff[max_val != 0] / max_val[max_val != 0]

    v = max_val

    return h, s, v


def _hsb_to_rgb_float(h: float, s: float, b: float) -> tuple[float, float, float]:
    """将HSB转换为浮点RGB（内部函数，不取整）

    Args:
        h: 色相 (0-360)
        s: 饱和度 (0-100)
        b: 亮度 (0-100)

    Returns:
        tuple: (R 0-255, G 0-255, B 0-255) 浮点值
    """
    h_norm = h / 360.0
    s_norm = s / 100.0
    v_norm = b / 100.0

    r, g, b_out = colorsys.hsv_to_rgb(h_norm, s_norm, v_norm)
    return r * 255, g * 255, b_out * 255


def hsb_to_rgb(h: float, s: float, b: float) -> tuple[int, int, int]:
    """将HSB转换为RGB

    Args:
        h: 色相 (0-360)
        s: 饱和度 (0-100)
        b: 亮度 (0-100)

    Returns:
        tuple: (R 0-255, G 0-255, B 0-255)
    """
    r, g, b_out = _hsb_to_rgb_float(h, s, b)
    return round(r), round(g), round(b_out)


def _lab_to_rgb_float(
    L: float, A: float, B: float, colorspace_name: str = 'sRGB'
) -> tuple[float, float, float]:
    """将LAB转换为浮点RGB（内部函数，不取整；超色域截断）

    Args:
        L: 亮度 (0-100)
        A: 红绿对立通道 (-128-127)
        B: 黄蓝对立通道 (-128-127)
        colorspace_name: 色彩空间名称，默认 sRGB

    Returns:
        tuple: (R 0-255, G 0-255, B 0-255) 浮点值
    """
    cs = _get_colorspace_matrices(colorspace_name)
    m = cs['xyz_to_rgb']
    wp = cs['white_point']
    gamma = cs['gamma']
    use_srgb_curve = cs.get('use_srgb_curve', False)

    y = (L + 16) / 116
    x = y + A / 500
    z = y - B / 200

    x = wp[0] * _lab_f_inv(x)
    y = wp[1] * _lab_f_inv(y)
    z = wp[2] * _lab_f_inv(z)

    r_linear = x * m[0][0] + y * m[0][1] + z * m[0][2]
    g_linear = x * m[1][0] + y * m[1][1] + z * m[1][2]
    b_linear = x * m[2][0] + y * m[2][1] + z * m[2][2]

    r_linear = max(0, r_linear)
    g_linear = max(0, g_linear)
    b_linear = max(0, b_linear)

    if use_srgb_curve:
        r = _linear_to_gamma_srgb(r_linear)
        g = _linear_to_gamma_srgb(g_linear)
        b_out = _linear_to_gamma_srgb(b_linear)
    else:
        r = _linear_to_gamma_generic(r_linear, gamma)
        g = _linear_to_gamma_generic(g_linear, gamma)
        b_out = _linear_to_gamma_generic(b_linear, gamma)

    r = min(1, r)
    g = min(1, g)
    b_out = min(1, b_out)

    return r * 255, g * 255, b_out * 255


def lab_to_rgb(L: float, A: float, B: float, colorspace_name: str = 'sRGB') -> tuple[int, int, int]:
    """将LAB转换为RGB

    Args:
        L: 亮度 (0-100)
        A: 红绿对立通道 (-128-127)
        B: 黄蓝对立通道 (-128-127)
        colorspace_name: 色彩空间名称，默认 sRGB

    Returns:
        tuple: (R 0-255, G 0-255, B 0-255)
    """
    r, g, b_out = _lab_to_rgb_float(L, A, B, colorspace_name)
    return round(r), round(g), round(b_out)


def _hsl_to_rgb_float(H: float, S: float, L: float) -> tuple[float, float, float]:
    """将HSL转换为浮点RGB（内部函数，不取整）

    Args:
        H: 色相 (0-360)
        S: 饱和度 (0-100)
        L: 亮度 (0-100)

    Returns:
        tuple: (R 0-255, G 0-255, B 0-255) 浮点值
    """
    H_norm = H / 360.0
    S_norm = S / 100.0
    L_norm = L / 100.0

    R, G, B_out = colorsys.hls_to_rgb(H_norm, L_norm, S_norm)
    return R * 255, G * 255, B_out * 255


def hsl_to_rgb(H: float, S: float, L: float) -> tuple[int, int, int]:
    """将HSL转换为RGB

    Args:
        H: 色相 (0-360)
        S: 饱和度 (0-100)
        L: 亮度 (0-100)

    Returns:
        tuple: (R 0-255, G 0-255, B 0-255)
    """
    R, G, B_out = _hsl_to_rgb_float(H, S, L)
    return round(R), round(G), round(B_out)


def _cmyk_to_rgb_float(c: float, m: float, y: float, k: float) -> tuple[float, float, float]:
    """将CMYK转换为浮点RGB（内部函数，不取整）

    Args:
        c: 青色 (0-100)
        m: 品红 (0-100)
        y: 黄色 (0-100)
        k: 黑色 (0-100)

    Returns:
        tuple: (R 0-255, G 0-255, B 0-255) 浮点值
    """
    c_norm = c / 100.0
    m_norm = m / 100.0
    y_norm = y / 100.0
    k_norm = k / 100.0

    r = (1 - c_norm) * (1 - k_norm)
    g = (1 - m_norm) * (1 - k_norm)
    b_out = (1 - y_norm) * (1 - k_norm)

    return r * 255, g * 255, b_out * 255


def cmyk_to_rgb(c: float, m: float, y: float, k: float) -> tuple[int, int, int]:
    """将CMYK转换为RGB

    Args:
        c: 青色 (0-100)
        m: 品红 (0-100)
        y: 黄色 (0-100)
        k: 黑色 (0-100)

    Returns:
        tuple: (R 0-255, G 0-255, B 0-255)
    """
    r, g, b_out = _cmyk_to_rgb_float(c, m, y, k)
    return round(r), round(g), round(b_out)


# ========== 配色方案内部实现（私有函数）==========

def _build_monochromatic_colors(rgb_hue: float, count: int, base_saturation: float) -> list[tuple[float, float, float]]:
    """构建同色系颜色（与色彩空间无关的内部实现）

    Args:
        rgb_hue: RGB色相值 (0-360)
        count: 生成颜色数量
        base_saturation: 基准饱和度 (0-100)

    Returns:
        list: HSB颜色列表 [(h, s, b), ...]
    """
    colors = []
    saturations = _generate_saturation_steps(base_saturation, count)
    brightnesses = _generate_brightness_steps(count)

    for i in range(count):
        s = max(MIN_SATURATION, min(100, saturations[i] if i < len(saturations) else 50))
        b = max(40, min(100, brightnesses[i] if i < len(brightnesses) else 70))
        colors.append((rgb_hue % 360, s, b))

    return colors


def _calculate_analogous_hues(base_hue: float, angle: float, count: int) -> list[float]:
    """计算邻近色的色相值列表

    Args:
        base_hue: 基准色相
        angle: 邻近角度范围
        count: 颜色数量

    Returns:
        list: 色相值列表
    """
    if count == 4:
        return [
            (base_hue - angle) % 360,
            (base_hue - angle / 2) % 360,
            base_hue % 360,
            (base_hue + angle / 2) % 360
        ]
    else:
        step = (2 * angle) / max(count - 1, 1)
        return [(base_hue - angle + i * step) % 360 for i in range(count)]


def _build_analogous_colors(
    rgb_hues: list[float],
    base_saturation: float
) -> list[tuple[float, float, float]]:
    """构建邻近色颜色（与色彩空间无关的内部实现）

    Args:
        rgb_hues: RGB色相值列表 (已计算好的邻近色相)
        base_saturation: 基准饱和度 (0-100)

    Returns:
        list: HSB颜色列表 [(h, s, b), ...]
    """
    colors = []
    for i, h in enumerate(rgb_hues):
        distance_from_center = abs(i - len(rgb_hues) / 2) / (len(rgb_hues) / 2)
        saturation_variation = 1 - distance_from_center * 0.3
        s = max(60, min(100, base_saturation * saturation_variation))
        colors.append((h % 360, s, 90.0))
    return colors


def _build_complementary_colors(
    base_hue: float,
    comp_hue: float,
    count: int,
    base_saturation: float
) -> list[tuple[float, float, float]]:
    """构建互补色颜色（与色彩空间无关的内部实现）

    Args:
        base_hue: 基准RGB色相
        comp_hue: 互补RGB色相
        count: 生成颜色数量
        base_saturation: 基准饱和度

    Returns:
        list: HSB颜色列表 [(h, s, b), ...]
    """
    colors = []

    if count == 5:
        base_saturations = _generate_saturation_steps(base_saturation, 3)
        comp_saturations = _generate_saturation_steps(base_saturation, 2)
        colors = [
            (base_hue, base_saturations[0], 100),
            (base_hue, max(30, base_saturations[1]), 90),
            (base_hue, max(30, base_saturations[2]), 80),
            (comp_hue, comp_saturations[0], 100),
            (comp_hue, max(30, comp_saturations[1]), 90),
        ]
    else:
        base_count = (count + 1) // 2
        comp_count = count - base_count

        base_saturations = _generate_saturation_steps(base_saturation, base_count)
        comp_saturations = _generate_saturation_steps(base_saturation, comp_count)

        for i in range(base_count):
            s = max(30, base_saturations[i])
            b = 100 - i * (20 / max(base_count, 1))
            colors.append((base_hue, s, max(80, b)))

        for i in range(comp_count):
            s = max(30, comp_saturations[i])
            b = 100 - i * (20 / max(comp_count, 1))
            colors.append((comp_hue, s, max(80, b)))

    return colors


def _build_split_complementary_colors(
    base_hue: float,
    left_hue: float,
    right_hue: float,
    count: int,
    base_saturation: float
) -> list[tuple[float, float, float]]:
    """构建分离补色颜色（与色彩空间无关的内部实现）

    Args:
        base_hue: 基准RGB色相
        left_hue: 左侧分离补色RGB色相
        right_hue: 右侧分离补色RGB色相
        count: 生成颜色数量
        base_saturation: 基准饱和度

    Returns:
        list: HSB颜色列表 [(h, s, b), ...]
    """
    colors = []

    if count == 3:
        colors = [
            (base_hue, base_saturation, 100),
            (left_hue, max(50, base_saturation * 0.9), 100),
            (right_hue, max(50, base_saturation * 0.9), 100)
        ]
    else:
        colors.extend([
            (base_hue, base_saturation, 100),
            (left_hue, max(50, base_saturation * 0.9), 100),
            (right_hue, max(50, base_saturation * 0.9), 100)
        ])
        remaining = count - 3
        for i in range(remaining):
            blend_hue = (base_hue + (i + 1) * 60) % 360
            s = max(50, base_saturation * (0.7 - i * 0.1))
            colors.append((blend_hue, s, 85.0))

    return colors


def _build_double_complementary_colors(
    hues: list[float],
    saturations: list[float],
    count: int
) -> list[tuple[float, float, float]]:
    """构建双补色颜色（与色彩空间无关的内部实现）

    Args:
        hues: RGB色相值列表 [基准色, 互补色, 第二色, 第二互补色]
        saturations: 饱和度列表
        count: 生成颜色数量

    Returns:
        list: HSB颜色列表 [(h, s, b), ...]
    """
    colors = []

    if count == 4:
        colors = [
            (hues[0], saturations[0], 100),
            (hues[1], max(50, saturations[1] * 0.9), 100),
            (hues[2], max(50, saturations[2] * 0.9), 100),
            (hues[3], max(50, saturations[3] * 0.8), 100)
        ]
    else:
        for i in range(min(count, 4)):
            colors.append((hues[i], saturations[i], 95))
        for i in range(4, count):
            blend_hue = (hues[0] + i * 45) % 360
            s = max(50, saturations[0] * (0.7 - (i - 4) * 0.1))
            colors.append((blend_hue, s, 85.0))

    return colors


# ========== RGB配色方案公共API ==========

def generate_monochromatic(hue: float, count: int = 4, base_saturation: float = 100) -> list[tuple[float, float, float]]:
    """生成同色系配色方案

    基于同一色相，通过调整饱和度和亮度生成和谐的颜色组合

    Args:
        hue: 基准色相 (0-360)
        count: 生成颜色数量 (默认4)
        base_saturation: 基准饱和度 (0-100)，用于生成变化的饱和度序列

    Returns:
        list: HSB颜色列表 [(h, s, b), ...]
    """
    return _build_monochromatic_colors(hue, count, base_saturation)


def generate_analogous(hue: float, angle: float = 30, count: int = 4, base_saturation: float = 100) -> list[tuple[float, float, float]]:
    """生成邻近色配色方案

    在色相环上选择与基准色相邻的颜色，创造和谐统一的视觉效果

    Args:
        hue: 基准色相 (0-360)
        angle: 邻近角度范围 (默认30度)
        count: 生成颜色数量 (默认4)
        base_saturation: 基准饱和度 (0-100)，用于生成变化的饱和度

    Returns:
        list: HSB颜色列表 [(h, s, b), ...]
    """
    hues = _calculate_analogous_hues(hue, angle, count)
    return _build_analogous_colors(hues, base_saturation)


def generate_complementary(hue: float, count: int = 5, base_saturation: float = 100) -> list[tuple[float, float, float]]:
    """生成互补色配色方案

    选择色相环上相对位置的颜色（相差180度），创造强烈对比
    所有采样点集中在两个区域：基准色区域和互补色区域

    Args:
        hue: 基准色相 (0-360)
        count: 生成颜色数量 (默认5)
        base_saturation: 基准饱和度 (0-100)，用于生成变化的饱和度

    Returns:
        list: HSB颜色列表 [(h, s, b), ...]
    """
    comp_hue = (hue + 180) % 360
    return _build_complementary_colors(hue, comp_hue, count, base_saturation)


def generate_split_complementary(hue: float, angle: float = 30, count: int = 3, base_saturation: float = 100) -> list[tuple[float, float, float]]:
    """生成分离补色配色方案

    选择基准色和互补色两侧的颜色，既有对比又更柔和

    Args:
        hue: 基准色相 (0-360)
        angle: 分离角度 (默认30度)
        count: 生成颜色数量 (默认3)
        base_saturation: 基准饱和度 (0-100)，用于生成变化的饱和度

    Returns:
        list: HSB颜色列表 [(h, s, b), ...]
    """
    comp_hue = (hue + 180) % 360
    left_comp = (comp_hue - angle) % 360
    right_comp = (comp_hue + angle) % 360
    return _build_split_complementary_colors(hue, left_comp, right_comp, count, base_saturation)


def generate_double_complementary(hue: float, angle: float = 30, count: int = 4, base_saturation: float = 100) -> list[tuple[float, float, float]]:
    """生成双补色配色方案

    选择两组互补色，创造丰富而平衡的配色方案

    Args:
        hue: 基准色相 (0-360)
        angle: 分离角度 (默认30度)
        count: 生成颜色数量 (默认4)
        base_saturation: 基准饱和度 (0-100)，用于生成变化的饱和度

    Returns:
        list: HSB颜色列表 [(h, s, b), ...]
    """
    comp_hue = (hue + 180) % 360
    second_hue = (hue + angle) % 360
    second_comp = (second_hue + 180) % 360

    hues = [hue, comp_hue, second_hue, second_comp]
    saturations = [
        base_saturation,
        max(50, base_saturation * 0.9),
        max(50, base_saturation * 0.9),
        max(50, base_saturation * 0.8)
    ]
    return _build_double_complementary_colors(hues, saturations, count)


def adjust_brightness(hsb_colors: list[tuple[float, float, float]], brightness_delta: float) -> list[tuple[float, float, float]]:
    """调整配色方案的明度

    Args:
        hsb_colors: HSB颜色列表 [(h, s, b), ...]
        brightness_delta: 明度调整值 (-100 到 +100)

    Returns:
        list: 调整后的HSB颜色列表
    """
    adjusted = []
    for h, s, b in hsb_colors:
        new_b = max(10, min(100, b + brightness_delta))
        adjusted.append((h, s, new_b))
    return adjusted


def get_scheme_preview_colors(
    scheme_type: str,
    base_hue: float,
    count: int = 5,
    base_saturation: float = 100,
    use_cache: bool = True
) -> list[tuple[int, int, int]]:
    """获取配色方案的预览颜色（RGB格式）

    Args:
        scheme_type: 配色方案类型 ('monochromatic', 'analogous', 'complementary',
                     'split_complementary', 'double_complementary')
        base_hue: 基准色相 (0-360)
        count: 生成颜色数量
        base_saturation: 基准饱和度 (0-100)，用于生成变化的饱和度
        use_cache: 是否使用缓存（默认True）

    Returns:
        list: RGB颜色列表 [(r, g, b), ...]
    """
    # 尝试从缓存获取
    if use_cache:
        cache = get_color_scheme_cache()
        cached_hsb = cache.get(scheme_type, base_hue, count, base_saturation)
        if cached_hsb is not None:
            return [hsb_to_rgb(h, s, b) for h, s, b in cached_hsb]

    # 根据方案类型调用对应的生成器，传递 base_saturation 参数
    if scheme_type == 'monochromatic':
        hsb_colors = generate_monochromatic(base_hue, count, base_saturation)
    elif scheme_type == 'analogous':
        hsb_colors = generate_analogous(base_hue, 30, count, base_saturation)
    elif scheme_type == 'complementary':
        hsb_colors = generate_complementary(base_hue, count, base_saturation)
    elif scheme_type == 'split_complementary':
        hsb_colors = generate_split_complementary(base_hue, 30, count, base_saturation)
    elif scheme_type == 'double_complementary':
        hsb_colors = generate_double_complementary(base_hue, 30, count, base_saturation)
    else:
        hsb_colors = generate_monochromatic(base_hue, count, base_saturation)

    # 存入缓存
    if use_cache:
        cache.set(scheme_type, base_hue, count, base_saturation, hsb_colors)

    return [hsb_to_rgb(h, s, b) for h, s, b in hsb_colors]


# ==================== MMCQ 主色调提取算法 ====================

class _ColorCube:
    """MMCQ 颜色立方体，用于表示颜色空间中的一个区域"""

    def __init__(self, pixels: np.ndarray):
        """
        Args:
            pixels: RGB 像素数组 (N×3)，dtype=np.int32
        """
        self._np_pixels = pixels
        self._cache_volume = None
        self._cache_avg_color = None
        self._cache_ranges = None

    def _get_ranges(self) -> tuple[int, int, int, int, int, int]:
        """获取各颜色通道的范围（使用缓存）"""
        if self._cache_ranges is not None:
            return self._cache_ranges

        if len(self._np_pixels) == 0:
            self._cache_ranges = (0, 0, 0, 0, 0, 0)
            return self._cache_ranges

        # 使用 numpy 快速计算
        r_min, r_max = int(self._np_pixels[:, 0].min()), int(self._np_pixels[:, 0].max())
        g_min, g_max = int(self._np_pixels[:, 1].min()), int(self._np_pixels[:, 1].max())
        b_min, b_max = int(self._np_pixels[:, 2].min()), int(self._np_pixels[:, 2].max())

        self._cache_ranges = (r_min, r_max, g_min, g_max, b_min, b_max)
        return self._cache_ranges

    def get_volume(self) -> int:
        """计算立方体体积（各颜色通道的范围乘积）"""
        if self._cache_volume is not None:
            return self._cache_volume

        if len(self._np_pixels) == 0:
            self._cache_volume = 0
            return 0

        r_min, r_max, g_min, g_max, b_min, b_max = self._get_ranges()
        self._cache_volume = (r_max - r_min) * (g_max - g_min) * (b_max - b_min)
        return self._cache_volume

    def get_count(self) -> int:
        """获取像素数量"""
        return len(self._np_pixels)

    def get_average_color(self) -> tuple[int, int, int]:
        """计算立方体内像素的平均颜色"""
        if self._cache_avg_color is not None:
            return self._cache_avg_color

        if len(self._np_pixels) == 0:
            self._cache_avg_color = (0, 0, 0)
            return self._cache_avg_color

        # 使用 numpy 快速计算
        avg = self._np_pixels.mean(axis=0)
        self._cache_avg_color = (int(round(avg[0])), int(round(avg[1])), int(round(avg[2])))

        return self._cache_avg_color

    def get_longest_axis(self) -> str:
        """获取最长的颜色轴 ('r', 'g', 或 'b')"""
        if len(self._np_pixels) == 0:
            return 'r'

        r_min, r_max, g_min, g_max, b_min, b_max = self._get_ranges()

        r_range = r_max - r_min
        g_range = g_max - g_min
        b_range = b_max - b_min

        max_range = max(r_range, g_range, b_range)
        if max_range == r_range:
            return 'r'
        elif max_range == g_range:
            return 'g'
        else:
            return 'b'

    def split(self) -> tuple['_ColorCube', '_ColorCube']:
        """沿最长轴的中位数切分立方体"""
        if len(self._np_pixels) == 0:
            empty = np.array([], dtype=np.int32).reshape(0, 3)
            return _ColorCube(empty), _ColorCube(empty)

        axis = self.get_longest_axis()
        axis_index = {'r': 0, 'g': 1, 'b': 2}[axis]

        # 使用 numpy 排序和切片
        sorted_indices = np.argsort(self._np_pixels[:, axis_index])
        mid = len(sorted_indices) // 2

        # 直接使用 numpy 数组切片
        pixels1 = self._np_pixels[sorted_indices[:mid]]
        pixels2 = self._np_pixels[sorted_indices[mid:]]

        return _ColorCube(pixels1), _ColorCube(pixels2)


def _mmcq_quantize(pixels: np.ndarray, count: int) -> list[_ColorCube]:
    """MMCQ 算法核心实现

    Args:
        pixels: RGB 像素数组 (N×3)
        count: 目标颜色数量

    Returns:
        list: 颜色立方体列表
    """
    if len(pixels) == 0 or count <= 0:
        return []

    # 初始立方体包含所有像素
    cubes = [_ColorCube(pixels)]

    # 递归切分直到达到目标数量
    while len(cubes) < count:
        # 找到体积最大的立方体进行切分
        max_volume = -1
        cube_to_split = None
        cube_index = -1

        for i, cube in enumerate(cubes):
            # 优先切分像素数量多且体积大的立方体
            volume = cube.get_volume()
            pixel_count = cube.get_count()
            if pixel_count > 1 and volume > max_volume:
                max_volume = volume
                cube_to_split = cube
                cube_index = i

        if cube_to_split is None or cube_to_split.get_count() <= 1:
            break

        # 移除原立方体，添加切分后的两个立方体
        cubes.pop(cube_index)
        cube1, cube2 = cube_to_split.split()
        cubes.append(cube1)
        cubes.append(cube2)

    return cubes


def _extract_pixels_fast(image, sample_step: int = 4) -> np.ndarray:
    """快速提取图片像素数据

    Args:
        image: QImage 或 PIL Image 对象
        sample_step: 采样步长

    Returns:
        np.ndarray: RGB 像素数组 (N×3)，dtype=np.uint8
    """
    # 处理 QImage
    if hasattr(image, 'width') and hasattr(image, 'height'):
        width = image.width()
        height = image.height()

        if hasattr(image, 'bits'):
            arr = _qimage_to_numpy(image)

            # 采样像素
            sampled = arr[::sample_step, ::sample_step].reshape(-1, 3)

            # 合并边缘像素
            if width > 0 and height > 0:
                right_edge = arr[::sample_step, -1]
                bottom_edge = arr[-1, ::sample_step]
                edges = np.vstack([right_edge, bottom_edge])
                return np.vstack([sampled, edges])

            return sampled

    # 处理 PIL Image
    elif hasattr(image, 'size') and hasattr(image, 'getpixel'):
        width, height = image.size

        if hasattr(image, 'convert'):
            arr = np.array(image.convert('RGB'))

            # 采样像素
            sampled = arr[::sample_step, ::sample_step].reshape(-1, 3)

            # 合并边缘像素
            if width > 0 and height > 0:
                right_edge = arr[::sample_step, -1]
                bottom_edge = arr[-1, ::sample_step]
                edges = np.vstack([right_edge, bottom_edge])
                return np.vstack([sampled, edges])

            return sampled

    return np.array([], dtype=np.uint8).reshape(0, 3)


def _kmeans_plus_plus_init(pixels: np.ndarray, k: int) -> np.ndarray:
    """K-Means++ 初始化聚类中心"""
    rng = np.random.default_rng()
    n = len(pixels)

    # 随机选择第一个中心
    centroids = [pixels[rng.integers(n)]]
    # 计算所有像素到第一个中心的距离
    diff = pixels - centroids[0]
    min_dist_sq = np.sum(diff * diff, axis=1)

    for _ in range(1, k):
        probs = min_dist_sq / min_dist_sq.sum()
        new_centroid = pixels[rng.choice(n, p=probs)]
        centroids.append(new_centroid)

        # 只计算新中心的距离，增量更新最小值
        diff = pixels - new_centroid
        new_dist_sq = np.sum(diff * diff, axis=1)
        np.minimum(min_dist_sq, new_dist_sq, out=min_dist_sq)

    return np.array(centroids, dtype=np.float32)


def extract_dominant_colors_kmeans(
    image,
    count: int = 5,
    sample_step: int = 4,
    original_pixels: np.ndarray | None = None,
    max_iterations: int = 10
) -> list[tuple[int, int, int]]:
    """使用 K-Means 聚类提取主色调"""
    count = max(3, min(8, count))

    if original_pixels is not None:
        arr_sampled = original_pixels[::sample_step, ::sample_step].reshape(-1, 3)
        # 合并边缘像素
        if original_pixels.size > 0:
            right_edge = original_pixels[::sample_step, -1]
            bottom_edge = original_pixels[-1, ::sample_step]
            edges = np.vstack([right_edge, bottom_edge])
            pixels_np = np.vstack([arr_sampled, edges]).astype(np.float32)
        else:
            pixels_np = arr_sampled.astype(np.float32)
    else:
        pixels_arr = _extract_pixels_fast(image, sample_step)
        pixels_np = pixels_arr.astype(np.float32)

    if len(pixels_np) == 0:
        return []

    centroids = _kmeans_plus_plus_init(pixels_np, count)
    # 预计算像素范数平方，避免每轮重复计算
    pixel_norms = np.sum(pixels_np * pixels_np, axis=1)

    for _ in range(max_iterations):
        # 展开式: ||p-c||^2 = ||p||^2 - 2*p.c + ||c||^2，矩阵乘法避免 (N,k,3) 中间数组
        centroid_norms = np.sum(centroids * centroids, axis=1)
        distances = pixel_norms[:, np.newaxis] - 2 * (pixels_np @ centroids.T) + centroid_norms
        labels = np.argmin(distances, axis=1)

        new_centroids = np.array([
            pixels_np[labels == i].mean(axis=0) if (labels == i).any() else centroids[i]
            for i in range(count)
        ], dtype=np.float32)
        if np.allclose(centroids, new_centroids):
            break
        centroids = new_centroids

    cluster_sizes = [(labels == i).sum() for i in range(count)]
    sorted_indices = np.argsort(cluster_sizes)[::-1]

    return [tuple(int(round(c)) for c in centroids[i]) for i in sorted_indices]  # type: ignore[return-value]


def extract_dominant_colors(
    image,
    count: int = 5,
    sample_step: int = 4,
    original_pixels: np.ndarray | None = None,
    algorithm: str = 'mmcq',
) -> list[tuple[int, int, int]]:
    """提取图片主色调，支持 MMCQ 和 K-Means 两种算法

    Args:
        image: QImage 或 PIL Image 对象
        count: 提取颜色数量 (3-8，默认5)
        sample_step: 采样步长，每隔N个像素采样一次（默认4）
        original_pixels: 原始色彩空间像素数组 (H,W,3)，优先于 image 使用
        algorithm: 算法类型 ('mmcq' 或 'kmeans'，默认 'mmcq')

    Returns:
        list: RGB 主色调列表 [(r, g, b), ...]，按重要性排序
    """
    if algorithm == 'kmeans':
        return extract_dominant_colors_kmeans(
            image, count, sample_step, original_pixels
        )

    count = max(3, min(8, count))

    if original_pixels is not None:
        arr_sampled = original_pixels[::sample_step, ::sample_step].reshape(-1, 3)
        # 合并边缘像素
        if original_pixels.size > 0:
            right_edge = original_pixels[::sample_step, -1]
            bottom_edge = original_pixels[-1, ::sample_step]
            edges = np.vstack([right_edge, bottom_edge])
            pixels = np.vstack([arr_sampled, edges])
        else:
            pixels = arr_sampled
    else:
        pixels = _extract_pixels_fast(image, sample_step)

    if len(pixels) == 0:
        return []

    # 转换为 int32 用于 MMCQ
    pixels_int32 = pixels.astype(np.int32)
    cubes = _mmcq_quantize(pixels_int32, count)
    cubes.sort(key=lambda c: c.get_count(), reverse=True)
    dominant_colors = [cube.get_average_color() for cube in cubes]

    return dominant_colors


def _extract_pixels_with_positions_fast(
    image,
    sample_step: int = 4
) -> tuple[int, int, np.ndarray]:
    """快速提取图片像素数据及其位置

    Args:
        image: QImage 或 PIL Image 对象
        sample_step: 采样步长

    Returns:
        tuple: (width, height, pixel_data) 其中 pixel_data 是 (N×5) 数组
               列顺序: x, y, r, g, b
    """
    width, height = 0, 0

    # 处理 QImage
    if hasattr(image, 'width') and hasattr(image, 'height'):
        width = image.width()
        height = image.height()

        if hasattr(image, 'bits'):
            arr = _qimage_to_numpy(image)

            # 使用 numpy 生成坐标网格
            ys = np.arange(0, height, sample_step)
            xs = np.arange(0, width, sample_step)
            y_grid, x_grid = np.meshgrid(ys, xs, indexing='ij')

            # 扁平化坐标
            x_flat = x_grid.ravel()
            y_flat = y_grid.ravel()

            # 获取对应像素
            pixels_flat = arr[::sample_step, ::sample_step].reshape(-1, 3)

            # 合并为 (x, y, r, g, b) 数组
            pixel_data = np.column_stack([x_flat, y_flat, pixels_flat])

            return width, height, pixel_data.astype(np.int32)

    # 处理 PIL Image
    elif hasattr(image, 'size') and hasattr(image, 'getpixel'):
        width, height = image.size

        if hasattr(image, 'convert'):
            arr = np.array(image.convert('RGB'))

            # 使用 numpy 生成坐标网格
            ys = np.arange(0, height, sample_step)
            xs = np.arange(0, width, sample_step)
            y_grid, x_grid = np.meshgrid(ys, xs, indexing='ij')

            # 扁平化坐标
            x_flat = x_grid.ravel()
            y_flat = y_grid.ravel()

            # 获取对应像素
            pixels_flat = arr[::sample_step, ::sample_step].reshape(-1, 3)

            # 合并为 (x, y, r, g, b) 数组
            pixel_data = np.column_stack([x_flat, y_flat, pixels_flat])

            return width, height, pixel_data.astype(np.int32)

    return width, height, np.array([], dtype=np.int32).reshape(0, 5)


def find_dominant_color_positions(
    image,
    dominant_colors: list[tuple[int, int, int]],
    sample_step: int = 4,
    original_pixels: np.ndarray | None = None,
) -> list[tuple[float, float]]:
    """找到每种主色调在图片中的代表性位置

    Args:
        image: QImage 或 PIL Image 对象
        dominant_colors: 主色调列表 [(r, g, b), ...]
        sample_step: 采样步长（默认4）
        original_pixels: 原始色彩空间像素数组 (H,W,3)，优先于 image 使用

    Returns:
        list: 相对坐标列表 [(rel_x, rel_y), ...]，与 dominant_colors 一一对应
    """
    if not dominant_colors:
        return []

    if original_pixels is not None:
        height, width = original_pixels.shape[:2]
        arr = original_pixels[::sample_step, ::sample_step]
        ys, xs = np.mgrid[0:height:sample_step, 0:width:sample_step]

        # 使用 numpy 列向量合并
        x_flat = xs.ravel()
        y_flat = ys.ravel()
        pixels_flat = arr.reshape(-1, 3)
        pixel_data = np.column_stack([x_flat, y_flat, pixels_flat]).astype(np.float32)
    else:
        width, height, pixel_data = _extract_pixels_with_positions_fast(image, sample_step)
        pixel_data = pixel_data.astype(np.float32)

    if len(pixel_data) == 0 or width == 0 or height == 0:
        return [(0.5, 0.5)] * len(dominant_colors)

    dominant_array = np.array(dominant_colors, dtype=np.float32)

    pixel_colors = pixel_data[:, 2:5]

    # 展开式: ||p-c||^2 = ||p||^2 - 2*p.c + ||c||^2，矩阵乘法避免 (N,k,3) 中间数组
    color_norms = np.sum(pixel_colors * pixel_colors, axis=1)
    dominant_norms = np.sum(dominant_array * dominant_array, axis=1)
    distances = color_norms[:, np.newaxis] - 2 * (pixel_colors @ dominant_array.T) + dominant_norms

    closest_indices = np.argmin(distances, axis=1)

    positions = []
    for i in range(len(dominant_colors)):
        mask = closest_indices == i
        cluster = pixel_data[mask]

        if len(cluster) > 0:
            avg_x = cluster[:, 0].mean()
            avg_y = cluster[:, 1].mean()
            positions.append((avg_x / width, avg_y / height))
        else:
            positions.append((0.5, 0.5))

    return positions


# ==================== RYB 色彩空间支持 ====================


def rgb_hue_to_ryb_hue(rgb_hue: float) -> float:
    """将 RGB 色相转换为 RYB 色相

    RYB色轮是传统美术色轮，三原色为红、黄、蓝
    与RGB色轮的主要差异：
    - RYB中绿色在180度（黄和蓝之间）
    - RGB中绿色在120度

    Args:
        rgb_hue: RGB色相 (0-360)

    Returns:
        float: RYB色相 (0-360)
    """
    # 规范化色相到 0-360
    hue = rgb_hue % 360

    # 分段线性映射
    # RGB: 红(0) -> 黄(60) -> 绿(120) -> 青(180) -> 蓝(240) -> 紫(300) -> 红(360)
    # RYB: 红(0) -> 橙(60) -> 黄(120) -> 绿(180) -> 蓝(240) -> 紫(300) -> 红(360)

    if hue <= 60:
        # 红到黄区域：RGB 0-60 -> RYB 0-120
        return hue * 2
    elif hue <= 120:
        # 黄到绿区域：RGB 60-120 -> RYB 120-180
        return 120 + (hue - 60)
    elif hue <= 180:
        # 绿到青区域：RGB 120-180 -> RYB 180-210
        return 180 + (hue - 120) * 0.5
    elif hue <= 240:
        # 青到蓝区域：RGB 180-240 -> RYB 210-240
        return 210 + (hue - 180) * 0.5
    else:
        # 蓝到红区域：RGB 240-360 -> RYB 240-360
        return hue


def ryb_hue_to_rgb_hue(ryb_hue: float) -> float:
    """将 RYB 色相转换为 RGB 色相

    Args:
        ryb_hue: RYB色相 (0-360)

    Returns:
        float: RGB色相 (0-360)
    """
    # 规范化色相到 0-360
    hue = ryb_hue % 360

    # 反向映射
    if hue <= 120:
        # 红到黄区域：RYB 0-120 -> RGB 0-60
        return hue * 0.5
    elif hue <= 180:
        # 黄到绿区域：RYB 120-180 -> RGB 60-120
        return 60 + (hue - 120)
    elif hue <= 210:
        # 绿到青区域：RYB 180-210 -> RGB 120-180
        return 120 + (hue - 180) * 2
    elif hue <= 240:
        # 青到蓝区域：RYB 210-240 -> RGB 180-240
        return 180 + (hue - 210) * 2
    else:
        # 蓝到红区域：RYB 240-360 -> RGB 240-360
        return hue


# ========== RYB配色方案公共API ==========

def generate_ryb_monochromatic(ryb_hue: float, count: int = 4, base_saturation: float = 100) -> list[tuple[float, float, float]]:
    """生成 RYB 同色系配色方案

    Args:
        ryb_hue: RYB基准色相 (0-360)
        count: 生成颜色数量 (默认4)
        base_saturation: 基准饱和度 (0-100)，用于生成变化的饱和度序列

    Returns:
        list: HSB颜色列表 [(h, s, b), ...] (RGB色相)
    """
    rgb_hue = ryb_hue_to_rgb_hue(ryb_hue)
    return _build_monochromatic_colors(rgb_hue, count, base_saturation)


def generate_ryb_analogous(ryb_hue: float, angle: float = 30, count: int = 4, base_saturation: float = 100) -> list[tuple[float, float, float]]:
    """生成 RYB 邻近色配色方案

    Args:
        ryb_hue: RYB基准色相 (0-360)
        angle: 邻近角度范围 (默认30度)
        count: 生成颜色数量 (默认4)
        base_saturation: 基准饱和度 (0-100)，用于生成变化的饱和度

    Returns:
        list: HSB颜色列表 [(h, s, b), ...] (RGB色相)
    """
    # 在RYB空间计算邻近色相
    ryb_hues = _calculate_analogous_hues(ryb_hue, angle, count)
    # 转换为RGB色相
    rgb_hues = [ryb_hue_to_rgb_hue(h) for h in ryb_hues]
    return _build_analogous_colors(rgb_hues, base_saturation)


def generate_ryb_complementary(ryb_hue: float, count: int = 5, base_saturation: float = 100) -> list[tuple[float, float, float]]:
    """生成 RYB 互补色配色方案

    在RYB色轮中，互补色相差180度

    Args:
        ryb_hue: RYB基准色相 (0-360)
        count: 生成颜色数量 (默认5)
        base_saturation: 基准饱和度 (0-100)，用于生成变化的饱和度

    Returns:
        list: HSB颜色列表 [(h, s, b), ...] (RGB色相)
    """
    # 在RYB空间计算互补色
    ryb_comp_hue = (ryb_hue + 180) % 360
    # 转换为RGB色相
    rgb_hue = ryb_hue_to_rgb_hue(ryb_hue)
    rgb_comp_hue = ryb_hue_to_rgb_hue(ryb_comp_hue)
    return _build_complementary_colors(rgb_hue, rgb_comp_hue, count, base_saturation)


def generate_ryb_split_complementary(ryb_hue: float, angle: float = 30, count: int = 3, base_saturation: float = 100) -> list[tuple[float, float, float]]:
    """生成 RYB 分离补色配色方案

    Args:
        ryb_hue: RYB基准色相 (0-360)
        angle: 分离角度 (默认30度)
        count: 生成颜色数量 (默认3)
        base_saturation: 基准饱和度 (0-100)，用于生成变化的饱和度

    Returns:
        list: HSB颜色列表 [(h, s, b), ...] (RGB色相)
    """
    # 在RYB空间计算
    ryb_comp_hue = (ryb_hue + 180) % 360
    ryb_left = (ryb_comp_hue - angle) % 360
    ryb_right = (ryb_comp_hue + angle) % 360

    # 转换为RGB色相
    rgb_hue = ryb_hue_to_rgb_hue(ryb_hue)
    rgb_left = ryb_hue_to_rgb_hue(ryb_left)
    rgb_right = ryb_hue_to_rgb_hue(ryb_right)

    return _build_split_complementary_colors(rgb_hue, rgb_left, rgb_right, count, base_saturation)


def generate_ryb_double_complementary(ryb_hue: float, angle: float = 30, count: int = 4, base_saturation: float = 100) -> list[tuple[float, float, float]]:
    """生成 RYB 双补色配色方案

    Args:
        ryb_hue: RYB基准色相 (0-360)
        angle: 分离角度 (默认30度)
        count: 生成颜色数量 (默认4)
        base_saturation: 基准饱和度 (0-100)，用于生成变化的饱和度

    Returns:
        list: HSB颜色列表 [(h, s, b), ...] (RGB色相)
    """
    # 在RYB空间计算
    ryb_comp_hue = (ryb_hue + 180) % 360
    ryb_second_hue = (ryb_hue + angle) % 360
    ryb_second_comp = (ryb_second_hue + 180) % 360

    # 转换为RGB色相
    rgb_hues = [
        ryb_hue_to_rgb_hue(ryb_hue),
        ryb_hue_to_rgb_hue(ryb_comp_hue),
        ryb_hue_to_rgb_hue(ryb_second_hue),
        ryb_hue_to_rgb_hue(ryb_second_comp)
    ]
    saturations = [
        base_saturation,
        max(50, base_saturation * 0.9),
        max(50, base_saturation * 0.9),
        max(50, base_saturation * 0.8)
    ]

    return _build_double_complementary_colors(rgb_hues, saturations, count)


def get_scheme_preview_colors_ryb(
    scheme_type: str,
    base_hue: float,
    count: int = 5,
    base_saturation: float = 100,
    use_cache: bool = True
) -> list[tuple[int, int, int]]:
    """获取 RYB 配色方案的预览颜色（RGB格式）

    Args:
        scheme_type: 配色方案类型 ('monochromatic', 'analogous', 'complementary',
                     'split_complementary', 'double_complementary')
        base_hue: 基准色相 (0-360，RGB色相)
        count: 生成颜色数量
        base_saturation: 基准饱和度 (0-100)，用于生成变化的饱和度
        use_cache: 是否使用缓存（默认True）

    Returns:
        list: RGB颜色列表 [(r, g, b), ...]
    """
    # RYB缓存键添加前缀区分
    cache_key_type = f"ryb_{scheme_type}"

    # 尝试从缓存获取
    if use_cache:
        cache = get_color_scheme_cache()
        cached_hsb = cache.get(cache_key_type, base_hue, count, base_saturation)
        if cached_hsb is not None:
            return [hsb_to_rgb(h, s, b) for h, s, b in cached_hsb]

    # 先将 RGB 色相转换为 RYB 色相
    ryb_hue = rgb_hue_to_ryb_hue(base_hue)

    # 根据方案类型调用对应的 RYB 生成器，传递 base_saturation 参数
    if scheme_type == 'monochromatic':
        hsb_colors = generate_ryb_monochromatic(ryb_hue, count, base_saturation)
    elif scheme_type == 'analogous':
        hsb_colors = generate_ryb_analogous(ryb_hue, 30, count, base_saturation)
    elif scheme_type == 'complementary':
        hsb_colors = generate_ryb_complementary(ryb_hue, count, base_saturation)
    elif scheme_type == 'split_complementary':
        hsb_colors = generate_ryb_split_complementary(ryb_hue, 30, count, base_saturation)
    elif scheme_type == 'double_complementary':
        hsb_colors = generate_ryb_double_complementary(ryb_hue, 30, count, base_saturation)
    else:
        hsb_colors = generate_ryb_monochromatic(ryb_hue, count, base_saturation)

    # 存入缓存
    if use_cache:
        cache.set(cache_key_type, base_hue, count, base_saturation, hsb_colors)

    return [hsb_to_rgb(h, s, b) for h, s, b in hsb_colors]
