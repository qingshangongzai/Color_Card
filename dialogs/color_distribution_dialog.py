"""色彩分布分析对话框

与明度分析对话框（tone_analysis_dialog）同构的一对：一个管明度、一个管色彩。
core 引擎输出 label_key + label_args，本对话框负责翻译成文案并渲染，
图表控件只接收已翻译的视图模型，业务判定全部留在 core。
"""

from __future__ import annotations

import math
import sys

import numpy as np
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import BodyLabel, qconfig

from core import (
    analyze_color_distribution,
    get_color_distribution_cache,
    get_config_manager,
    get_luminance_sample_step,
)
from core.color_naming import hue_name
from core.color_space import srgb_hsb_hue
from ui.color_distribution_charts import (
    DominantColorsBarWidget,
    HuePeaksWidget,
    HueWheelWidget,
    ZoneToningBarWidget,
)
from utils import tr

from .base_frameless_dialog import BaseFramelessDialog
from .tone_analysis_dialog import StatCard

# 灰族保留暖灰/冷灰语义：细色相修饰按冷暖分组落到专属词条，其余走通用模板
_GRAY_WARM_MODIFIERS = ('red', 'orange', 'yellow')
_GRAY_COOL_MODIFIERS = ('cyan', 'blue', 'purple')

# 分区固定顺序：视图与三区合计取整都按此序（并列余数也按此序分配）
_ZONE_KEYS = ('dark', 'mid', 'bright')
_PCT_SCALE = 10                    # 分区占比按一位小数展示，0.1% 为一个取整单位
_PCT_UNITS = 100 * _PCT_SCALE      # 三项合计 100.0% 对应的单位数


class AnalysisWorker(QThread):
    """色彩分布分析工作线程"""
    # 信号：结果, 原图数组, 本次分析使用的采样模式
    analysis_complete = Signal(object, object, str)

    def __init__(self, img_array: np.ndarray, sample_step: int,
                 sampling_mode: str):
        super().__init__()
        self._img_array = img_array
        self._sample_step = sample_step
        self._sampling_mode = sampling_mode
        self._is_running = True

    def stop(self) -> None:
        """标记停止，阻止分析完成后向已关闭的对话框发信号"""
        self._is_running = False

    def run(self) -> None:
        """执行分析（步长与采样模式在构造时已固定，本次分析内不再读取配置）"""
        result = analyze_color_distribution(self._img_array, self._sample_step)
        if self._is_running:
            self.analysis_complete.emit(result, self._img_array, self._sampling_mode)


class ImagePreviewWidget(QWidget):
    """原图预览（单图等比缩放）"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._label = QLabel()
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.setStyleSheet("background: transparent;")
        self._label.setMinimumSize(100, 100)
        layout.addWidget(self._label)

        self._img_rgb: np.ndarray | None = None

    def set_image(self, img_rgb: np.ndarray) -> None:
        """设置图片（RGB uint8 数组）"""
        self._img_rgb = img_rgb
        self._update_display()

    def _update_display(self) -> None:
        if self._img_rgb is None:
            return
        h, w = self._img_rgb.shape[:2]
        display_w = max(self.width() - 10, 100)
        display_h = max(self.height() - 10, 100)

        q_image = QImage(self._img_rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888)
        pixmap = QPixmap.fromImage(q_image).scaled(
            display_w, display_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )
        self._label.setPixmap(pixmap)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_display()


class ColorDistributionDialog(BaseFramelessDialog):
    """色彩分布分析对话框"""

    def __init__(self, img_array: np.ndarray | None, image_key: str | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._img_array = img_array
        self._image_key = image_key
        self._worker: AnalysisWorker | None = None
        self._stat_cards: list[StatCard] = []

        self.setWindowTitle(tr('color_distribution.dialog_title'))
        self.setMinimumSize(900, 600)
        self.resize(1100, 750)

        # 显示标题栏的最大化和最小化按钮（FramelessDialog 默认隐藏）
        self.titleBar.minBtn.show()
        self.titleBar.maxBtn.show()
        self.titleBar.setDoubleClickEnabled(True)

        # 恢复最大化按钮样式（FramelessDialog 初始化时禁用了）
        if sys.platform == 'win32':
            import win32con
            import win32gui
            hWnd = int(self.winId())
            style = win32gui.GetWindowLong(hWnd, win32con.GWL_STYLE)
            win32gui.SetWindowLong(hWnd, win32con.GWL_STYLE, style | win32con.WS_MAXIMIZEBOX)

        self._setup_title_bar()
        self._setup_ui()
        self._update_styles()

        self._theme_connection = qconfig.themeChangedFinished.connect(self._on_theme_changed)

        if self._img_array is not None:
            self.start_analysis()

        self._enable_show()

    def _setup_ui(self) -> None:
        """设置界面（三段式：顶部图表行 + 中部图表行 + 卡片网格）"""
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(20, 40, 20, 10)
        main_layout.setSpacing(8)

        content_widget = QWidget()
        content_layout = QVBoxLayout(content_widget)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(8)

        # 加载中标签
        self._loading_label = BodyLabel(tr('color_distribution.loading'), self)
        self._loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        content_layout.addWidget(self._loading_label)

        # 图表区（初始隐藏）
        self._charts_widget = QWidget(self)
        self._charts_widget.hide()
        charts_layout = QVBoxLayout(self._charts_widget)
        charts_layout.setContentsMargins(0, 0, 0, 0)
        charts_layout.setSpacing(10)

        # 顶部行：原图预览 + 色轮密度图 + 色相峰列表
        top_widget = QWidget()
        top_layout = QHBoxLayout(top_widget)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(10)
        self._preview = ImagePreviewWidget()
        self._wheel_chart = HueWheelWidget()
        self._peaks_chart = HuePeaksWidget()
        top_layout.addWidget(self._preview, stretch=1)
        top_layout.addWidget(self._wheel_chart, stretch=1)
        top_layout.addWidget(self._peaks_chart, stretch=1)
        charts_layout.addWidget(top_widget, stretch=4)

        # 中部行：分区调色条 + 主色卡条
        mid_widget = QWidget()
        mid_layout = QHBoxLayout(mid_widget)
        mid_layout.setContentsMargins(0, 0, 0, 0)
        mid_layout.setSpacing(10)
        self._zone_chart = ZoneToningBarWidget()
        self._palette_chart = DominantColorsBarWidget()
        mid_layout.addWidget(self._zone_chart, stretch=1)
        mid_layout.addWidget(self._palette_chart, stretch=1)
        charts_layout.addWidget(mid_widget, stretch=5)

        content_layout.addWidget(self._charts_widget, stretch=1)

        # 统计卡片区域（初始隐藏）
        self._stats_widget = QWidget(self)
        self._stats_widget.hide()
        stats_layout: QGridLayout = QGridLayout(self._stats_widget)
        stats_layout.setSpacing(12)
        content_layout.addWidget(self._stats_widget)

        main_layout.addWidget(content_widget)

    def start_analysis(self) -> None:
        """开始分析（先查缓存，未命中起线程）"""
        if self._img_array is None:
            return

        # 采样模式与步长在本次分析内固定，避免配置中途变更导致缓存与结果错配；
        # 步长与明度分析共用同一函数，两者对同一图片取到同一步长
        config_manager = get_config_manager()
        sampling_mode = config_manager.get('settings.histogram_sampling_mode', 'fast')
        height, width = self._img_array.shape[:2]
        sample_step = get_luminance_sample_step(width, height, sampling_mode)

        if self._image_key:
            cache = get_color_distribution_cache()
            cached_result = cache.get(self._image_key, sampling_mode)
            if cached_result is not None:
                self._display_result(cached_result, self._img_array)
                return

        self._worker = AnalysisWorker(self._img_array, sample_step, sampling_mode)
        self._worker.analysis_complete.connect(self._on_analysis_complete)
        self._worker.start()

    def _on_analysis_complete(self, result: dict, img_array: np.ndarray,
                              sampling_mode: str) -> None:
        """分析完成回调

        Args:
            result: 分析结果
            img_array: 图片数组
            sampling_mode: 本次分析使用的采样模式
        """
        if self._image_key:
            get_color_distribution_cache().set(self._image_key, result, sampling_mode)

        self._display_result(result, img_array)

        if self._worker:
            self._worker.deleteLater()
            self._worker = None

    def _display_result(self, result: dict, img_array: np.ndarray) -> None:
        """显示分析结果"""
        self._loading_label.hide()

        self._preview.set_image(img_array)
        self._wheel_chart.update_data(result['wheel'], self._wheel_axis_labels())
        self._peaks_chart.update_data(self._peaks_view(result['hue_peaks']))
        self._zone_chart.update_data(self._zones_view(result['zones']))
        self._palette_chart.update_data(self._palette_view(result['palette']))
        self._charts_widget.show()

        self._create_stat_cards(result)
        self._stats_widget.show()

    # ==================== label_key → 已翻译文案 ====================

    @staticmethod
    def _color_name_text(color_name: dict) -> str:
        """结构化色名 → 译文（只翻译 ID 并套词条模板，不在 Python 内拼语序）

        过渡名称只显示两个色系；单名称按 tone/hue_modifier 组合选模板。
        灰族修饰词按冷暖分组落到暖灰/冷灰，明暗修饰进入对应暖冷模板；
        其余色系走通用修饰模板。
        """
        if color_name['secondary_family_id']:
            return tr('color_name.template_transition',
                      first=tr(f'color_name.family_{color_name["family_id"]}'),
                      second=tr(f'color_name.family_{color_name["secondary_family_id"]}'))
        family = tr(f'color_name.family_{color_name["family_id"]}')
        tone_id = color_name['tone_id']
        modifier_id = color_name['hue_modifier_id']
        if modifier_id and color_name['family_id'] == 'gray':
            warmth = ('warm' if modifier_id in _GRAY_WARM_MODIFIERS
                      else 'cool' if modifier_id in _GRAY_COOL_MODIFIERS else None)
            if warmth:
                if tone_id in ('light', 'dark'):
                    return tr(f'color_name.gray_{warmth}_{tone_id}')
                return tr(f'color_name.gray_{warmth}')
        if tone_id == 'none' and modifier_id is None:
            return tr('color_name.template_plain', family=family)
        if tone_id == 'none':
            return tr('color_name.template_modifier', family=family,
                      modifier=tr(f'color_name.modifier_{modifier_id}'))
        tone = tr(f'color_name.tone_{tone_id}')
        if modifier_id is None:
            return tr('color_name.template_tone', family=family, tone=tone)
        return tr('color_name.template_tone_modifier', family=family, tone=tone,
                  modifier=tr(f'color_name.modifier_{modifier_id}'))

    def _cast_text(self, cast: dict) -> str:
        """色偏结论文案（含方向/级别参数与低置信后缀）"""
        args = cast['label_args']
        if args:
            direction = '、'.join(
                tr(f'color_distribution.dir_{d}') for d in args['direction'])
            text = tr(f'color_distribution.{cast["label_key"]}',
                      level=tr(f'color_distribution.level_{args["level"]}'),
                      direction=direction)
        else:
            text = tr(f'color_distribution.{cast["label_key"]}')
        if 0.0 < cast['confidence'] < 1.0:
            text += tr('color_distribution.low_confidence_suffix')
        return text

    @staticmethod
    def _harmony_text(result: dict) -> str:
        """配色结构文案（附置信度百分比，仿影调类型卡）"""
        base = tr(f'color_distribution.{result["harmony"]}')
        confidence = result['harmony_fit']['confidence']
        return f'{base} ({int(confidence * 100)}%)'

    @staticmethod
    def _split_word(zone: dict) -> str:
        """分离色调一端的文案：染色端出全称色名，其余端出分区状态词"""
        if zone['label_key'] == 'zone_tinted':
            return tr(f'color_wheel.hue_long_{zone["hue_name"]}')
        return tr(f'color_distribution.{zone["label_key"]}')

    @staticmethod
    def _split_text(zones: dict) -> str:
        """分离色调值行：暗部端 → 亮部端（两端同状态且非染色时只出一个词）

        两端状态与色名都取自分区既有字段，视图只做翻译与拼接；
        本卡不输出分离角。
        """
        dark, bright = zones['dark'], zones['bright']
        if dark['label_key'] == bright['label_key'] == 'zone_no_pixels':
            return tr('color_distribution.split_empty')
        if dark['label_key'] == bright['label_key'] != 'zone_tinted':
            return ColorDistributionDialog._split_word(dark)
        return (f'{ColorDistributionDialog._split_word(dark)} → '
                f'{ColorDistributionDialog._split_word(bright)}')

    @staticmethod
    def _warmth_text(warmth: dict) -> str:
        """冷暖倾向文案（档名 + 连续值）"""
        label = tr(f'color_distribution.{warmth["label_key"]}')
        return f'{label} ({warmth["value"]:+.2f})'

    def _zone_text(self, zone: dict) -> str:
        """分区状态文案（卡片用，卡片标题已含分区名）"""
        args = zone['label_args']
        kwargs = {}
        if 'hue' in args:
            kwargs['hue'] = tr(f'color_wheel.hue_{args["hue"]}')
        text = tr(f'color_distribution.{zone["label_key"]}', **kwargs)
        if zone.get('mix'):
            text += tr('color_distribution.zone_mix_suffix')
        return text

    @staticmethod
    def _chroma_text(chroma_dist: dict) -> str:
        """饱和度文案（彩度分档 · 彩色度分档，分隔符拼两个已译词条）"""
        chroma = tr(f'color_distribution.{chroma_dist["label_key"]}')
        colorfulness = tr(f'color_distribution.{chroma_dist["colorfulness_key"]}')
        return f'{chroma} · {colorfulness}'

    # ==================== 图表视图模型 ====================

    @staticmethod
    def _wheel_axis_labels() -> list[str]:
        """色轮四方位（0°/90°/180°/270°）翻译后的色名"""
        return [tr(f'color_wheel.hue_{hue_name(deg)}') for deg in (0, 90, 180, 270)]

    @staticmethod
    def _range_text(rng: tuple[float, float]) -> str:
        """构成条目角度区间文案（末端跨 0° 时取模）"""
        lo, hi = rng
        return f'{lo:.0f}°~{hi % 360:.0f}°'

    @staticmethod
    def _start_text(rng: tuple[float, float]) -> str:
        """构成条目起始角文案（单行放不下完整区间时的降级表述）"""
        return f'{rng[0]:.0f}°'

    @staticmethod
    def _weight_text(comp: dict) -> str:
        """构成条目占比文案：权重 <1% 时改报可见面积口径"""
        if comp['weight_pct'] < 1.0:
            return tr('color_distribution.area', pct=round(comp['area_pct']))
        return f'{comp["weight_pct"]:.0f}%'

    @staticmethod
    def _peaks_view(peaks: list[dict]) -> dict:
        """色相峰列表视图模型（文案已翻译；条目不截断，全量注入）

        峰标题按有效构成项数量分两种语义：只有单一构成时显示该构成项
        名称与纯色块（主导色），区间和权重仍取峰级；多构成或空构成只
        显示峰序号、峰级区间与权重，不借用某个子项的名称或代表色。
        峰序号按传入顺序（权重降序）从 1 开始，视图层不得二次排序。
        """
        views = []
        for index, p in enumerate(peaks, 1):
            minor = tr('color_distribution.peak_minor') if p['minor'] else ''
            range_text = ColorDistributionDialog._range_text(p['range'])
            weight_text = f'{p["weight_pct"]:.1f}%'
            items = []
            for c in p['composition']:
                items.append({
                    'rgb': c['rgb'],
                    'text': (f'{ColorDistributionDialog._color_name_text(c["color_name"])} '
                             f'{ColorDistributionDialog._range_text(c["range"])} '
                             f'{ColorDistributionDialog._weight_text(c)}'),
                })
            if len(p['composition']) == 1:
                item = p['composition'][0]
                title = tr('color_distribution.peak_title_single', index=index,
                           range=range_text, weight=weight_text, minor=minor,
                           name=ColorDistributionDialog._color_name_text(item['color_name']))
                swatch_rgb = item['rgb']
            else:
                title = tr('color_distribution.peak_title_multi', index=index,
                           range=range_text, weight=weight_text, minor=minor)
                swatch_rgb = None
            views.append({
                'title_text': title,
                'show_swatch': swatch_rgb is not None,
                'swatch_rgb': swatch_rgb,
                'items': items,
            })
        return {'peaks': views, 'empty_text': tr('color_distribution.peaks_empty')}

    @staticmethod
    def _rounded_zone_shares(zones: dict) -> dict[str, str] | None:
        """三项分区硬占比按 0.1% 取整并保持合计 100.0%

        最大余数法：先对 `v * 10` 向下取整，缺额按小数部分从大到小逐个补 1，
        并列时按暗→中→亮；全零不分配余数（否则会被补成三个 0.1%）。
        任一项缺失或为 None 时返回 None，由视图让三区统一显示空值，不做部分补数。

        Args:
            zones: 分区结果字典，读各区的 luminance_pct

        Returns:
            dict[str, str] | None: 三区一位小数文本（含 %），缺值时 None
        """
        raw = [zones[key].get('luminance_pct') for key in _ZONE_KEYS]
        if any(value is None for value in raw):
            return None
        if not any(raw):
            return {key: '0.0%' for key in _ZONE_KEYS}

        units = [math.floor(value * _PCT_SCALE) for value in raw]
        missing = _PCT_UNITS - sum(units)
        # 并列按暗→中→亮：小数部分相同时下标小者优先（-i 参与降序排序）
        order = sorted(range(len(_ZONE_KEYS)),
                       key=lambda i: (raw[i] * _PCT_SCALE - units[i], -i),
                       reverse=True)
        for i in range(missing):
            units[order[i % len(order)]] += 1
        return {key: f'{units[i] / _PCT_SCALE:.1f}%'
                for i, key in enumerate(_ZONE_KEYS)}

    @staticmethod
    def _zones_view(zones: dict) -> list[dict]:
        """分区调色条视图模型（文案已翻译；两行标注：分区名+硬占比、可见彩+可见彩面积）

        第一行数值由 _rounded_zone_shares 统一取整，保证三区合计 100.0%；
        单区原始值为 0 或任一项缺值（三区统一）时显示空值词条。第二行的
        visible_pct 为 None（分区无软内容）与 0.0（有软内容但无可见彩）语义
        不同，分别显示空值词条与 0.0%。段内仍只留区间与占比，不承载色名。
        """
        shares = ColorDistributionDialog._rounded_zone_shares(zones)
        zone_views = []
        for key in _ZONE_KEYS:
            zone = zones[key]
            composition = []
            for c in zone['composition']:
                line1 = ColorDistributionDialog._range_text(c['range'])
                line2 = ColorDistributionDialog._weight_text(c)
                composition.append({
                    'weight_pct': c['weight_pct'], 'line1': line1, 'line2': line2,
                    'start_text': ColorDistributionDialog._start_text(c['range']),
                    'rgb': c['rgb'],
                })
            share_label = tr(f'color_distribution.zone_{key}')
            zone_views.append({
                'key': key,
                'share_label': share_label,
                'share_value': ColorDistributionDialog._share_text(zone, shares, key),
                'visible_label': tr('color_distribution.visible_color'),
                'visible_value': ColorDistributionDialog._visible_text(zone),
                'is_empty': zone['pixel_pct'] < 0.05,
                'status_text': ColorDistributionDialog._zone_status_text(zone),
                'composition': composition,
            })
        return zone_views

    @staticmethod
    def _share_text(zone: dict, shares: dict[str, str] | None, key: str) -> str:
        """第一行数值：三区统一缺值或单区原始占比为 0 时用空值词条"""
        if shares is None or not zone.get('luminance_pct'):
            return tr('color_distribution.zone_value_empty')
        return shares[key]

    @staticmethod
    def _visible_text(zone: dict) -> str:
        """第二行数值：无软内容（None）用空值词条，0.0 与非零值同样按一位小数"""
        visible_pct = zone.get('visible_pct')
        if visible_pct is None:
            return tr('color_distribution.zone_value_empty')
        return f'{visible_pct:.1f}%'

    @staticmethod
    def _zone_status_text(zone: dict) -> str:
        """无构成分区的状态词（不含分区名：分区名由第一行标注显示）"""
        return tr(f'color_distribution.{zone["label_key"]}')

    @staticmethod
    def _palette_view(palette: list) -> list[dict]:
        """主色卡视图模型（色相角由该条色块 RGB 现算，与色块同源）"""
        views = []
        for i, item in enumerate(palette, 1):
            views.append({
                'rgb': item['rgb'], 'pct': item['weight_pct'],
                'display_name': ColorDistributionDialog._color_name_text(item['color_name']),
                'hue_text': ColorDistributionDialog._hue_text(item['rgb']),
                'index_label': tr('color_distribution.dominant', index=i),
            })
        return views

    @staticmethod
    def _hue_text(rgb: tuple[int, int, int]) -> str:
        """主色色块的色相角文案（HSB 轴，与色块同一 RGB 三元组）

        三通道相等的纯中性色没有色相，显示占位符；其余按整数度显示，
        四舍五入后到 360° 的按环形回绕为 0°。
        """
        if max(rgb) == min(rgb):
            return tr('color_distribution.hue_none')
        hue = float(srgb_hsb_hue(np.asarray(rgb, dtype=np.float64) / 255.0))
        return f'{round(hue) % 360}°'

    # ==================== 卡片 ====================

    def _create_stat_cards(self, result: dict) -> None:
        """创建 2×4 统计卡片"""
        for card in self._stat_cards:
            card.deleteLater()
        self._stat_cards.clear()

        stats_layout = self._stats_widget.layout()
        assert stats_layout is not None

        zones = result['zones']
        stats = [
            (tr('color_distribution.card_cast'), self._cast_text(result['cast']),
             tr('color_distribution.cast_hint')),
            (tr('color_distribution.card_harmony'), self._harmony_text(result), ''),
            (tr('color_distribution.card_split'), self._split_text(zones), ''),
            (tr('color_distribution.card_warmth'), self._warmth_text(result['warmth']), ''),
            (tr('color_distribution.card_dark'), self._zone_text(zones['dark']), ''),
            (tr('color_distribution.card_mid'), self._zone_text(zones['mid']), ''),
            (tr('color_distribution.card_bright'), self._zone_text(zones['bright']), ''),
            (tr('color_distribution.card_chroma'), self._chroma_text(result['chroma_dist']), ''),
        ]

        columns = 4
        for i, (title, value, hint) in enumerate(stats):
            card = StatCard(title, value, self._stats_widget, hint)
            stats_layout.addWidget(card, i // columns, i % columns)
            self._stat_cards.append(card)

    def _on_theme_changed(self) -> None:
        """主题变化回调"""
        self._update_styles()
        self._wheel_chart.update_theme()
        self._peaks_chart.update_theme()
        self._zone_chart.update_theme()
        self._palette_chart.update_theme()
        for card in self._stat_cards:
            card._update_styles()

    def _update_styles(self) -> None:
        """更新样式"""
        super()._update_styles()

    def closeEvent(self, event) -> None:
        """关闭事件"""
        if self._worker and self._worker.isRunning():
            self._worker.stop()
            self._worker.quit()
            self._worker.wait(1000)
        super().closeEvent(event)
