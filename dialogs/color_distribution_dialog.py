"""色彩分布分析对话框

与明度分析对话框（tone_analysis_dialog）同构的一对：一个管明度、一个管色彩。
core 引擎输出 label_key + label_args，本对话框负责翻译成文案并渲染，
图表控件只接收已翻译的视图模型，业务判定全部留在 core。
"""

from __future__ import annotations

import math
import sys

import numpy as np
from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import BodyLabel, InfoBar, InfoBarPosition, qconfig

from core import (
    analyze_color_distribution,
    get_color_distribution_cache,
    get_config_manager,
    get_luminance_sample_step,
)
from core.color_naming import hue_name
from core.color_space import hsb_hue_span, srgb_hsb_hue
from ui.color_distribution_charts import (
    DominantColorsBarWidget,
    HueGroupsWidget,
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

# 构成条目中可展开的两种条目：色系展开为色名类别，不确定展开为候选分组
_EXPANDABLE_ITEM_KINDS = ('family', 'uncertain')

# 色相角展示阈值（度）：跨度 ≤5° 按精确角度显示，≤30° 加 ≈ 前缀，更大视为不可展示。
# 5° 对齐色相直方图一格（core/color_distribution.HUE_BINS 为 72 格），
# 30° 对齐技术色名一段（core/color_naming.hue_name 为 12 段）。
_HUE_EXACT_SPAN_DEG = 5.0
_HUE_APPROX_SPAN_DEG = 30.0

# 复制提示的停留时长（毫秒）：够看清又不挡住后续操作
_COPY_INFO_DURATION_MS = 2000

# 不确定悬停最多列出的候选色系个数：其余只报总数，明细行仍走全量
_UNCERTAIN_HINT_CANDIDATES = 3

# 分析中关闭但线程尚未结束的对话框：模态 exec() 在 hide() 时立即返回，
# 调用方局部引用随之释放；这里暂持引用到 worker 自然结束，避免 QThread
# 在运行中被销毁。仅存放关闭挂起的实例，收尾后立即移除。
_PENDING_DIALOGS: set[ColorDistributionDialog] = set()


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
        self._close_pending = False
        self._stat_cards: list[StatCard] = []

        self.setWindowTitle(tr('color_distribution.dialog_title'))
        self.setMinimumSize(960, 640)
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
        self._content_widget = content_widget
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

        # 左区 2×2：预览／色轮、分区条／主色卡；右侧色相群通高列
        charts_layout = QHBoxLayout(self._charts_widget)
        charts_layout.setContentsMargins(0, 0, 0, 0)
        charts_layout.setSpacing(10)

        left_column = QVBoxLayout()
        left_column.setSpacing(10)
        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        self._preview = ImagePreviewWidget()
        self._wheel_chart = HueWheelWidget()
        top_row.addWidget(self._preview, stretch=1)
        top_row.addWidget(self._wheel_chart, stretch=1)
        mid_row = QHBoxLayout()
        mid_row.setSpacing(10)
        self._zone_chart = ZoneToningBarWidget()
        self._palette_chart = DominantColorsBarWidget()
        self._palette_chart.copy_requested.connect(self._on_copy_requested)
        mid_row.addWidget(self._zone_chart, stretch=1)
        mid_row.addWidget(self._palette_chart, stretch=1)
        left_column.addLayout(top_row, stretch=1)
        left_column.addLayout(mid_row, stretch=1)
        charts_layout.addLayout(left_column, stretch=3)

        self._groups_chart = HueGroupsWidget()
        self._groups_chart.setMinimumWidth(340)
        charts_layout.addWidget(self._groups_chart, stretch=2)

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
        self._worker.finished.connect(self._on_worker_finished)
        self._worker.start()

    def _on_analysis_complete(self, result: dict, img_array: np.ndarray,
                              sampling_mode: str) -> None:
        """分析完成回调

        关闭挂起时丢弃本次结果：不写缓存、不更新界面。worker 的释放统一
        由 finished 收尾槽负责，避免与关闭路径重复销毁。

        Args:
            result: 分析结果
            img_array: 图片数组
            sampling_mode: 本次分析使用的采样模式
        """
        if self._close_pending:
            return
        if self._image_key:
            get_color_distribution_cache().set(self._image_key, result, sampling_mode)

        self._display_result(result, img_array)

    def _on_worker_finished(self) -> None:
        """线程结束收尾：释放 worker；关闭挂起时在此时真正关闭（幂等）

        finished 发出时线程未必已完全退出，仍在运行则延后一次再收尾；
        重复进入时引用已清空，直接返回。
        """
        worker = self._worker
        if worker is None:
            return
        if worker.isRunning():
            QTimer.singleShot(0, self._on_worker_finished)
            return
        self._worker = None
        worker.deleteLater()
        _PENDING_DIALOGS.discard(self)
        if self._close_pending:
            self._close_pending = False
            self.close()

    def _display_result(self, result: dict, img_array: np.ndarray) -> None:
        """显示分析结果"""
        self._loading_label.hide()

        self._preview.set_image(img_array)
        self._wheel_chart.update_data(result['wheel'], self._wheel_axis_labels())
        self._groups_chart.update_data(self._hue_groups_view(result['hue_groups']))
        self._zone_chart.update_data(self._zones_view(result['zones']))
        self._palette_chart.update_data(self._palette_view(result['palette']))
        self._charts_widget.show()

        self._create_stat_cards(result)
        self._stats_widget.show()

    def _on_copy_requested(self, hex_value: str) -> None:
        """主色条点击复制：写剪贴板并在内容区顶部提示

        InfoBar 挂内容容器而不是对话框本身：无边框标题栏由对话框自绘，
        挂到对话框上会盖住标题栏与关闭按钮。

        Args:
            hex_value: 该行颜色的 #RRGGBB 文本
        """
        QApplication.clipboard().setText(hex_value)
        InfoBar.success(
            title=tr('messages.copy_success.title'),
            content=tr('messages.copy_success.content', value=hex_value),
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=_COPY_INFO_DURATION_MS,
            parent=self._content_widget,
        )

    # ==================== label_key → 已翻译文案 ====================

    @staticmethod
    def _color_name_text(color_name: dict) -> str:
        """结构化色名 → 译文（只翻译 ID 并套词条模板，不在 Python 内拼语序）

        三态：`named` 按 tone／hue_modifier 组合选模板，`broad` 只出基本色系，
        `uncertain` 出统一状态词、不拼候选（候选与分歧原因在悬停说明里）。
        灰族修饰词按冷暖分组落到暖灰/冷灰，明暗修饰进入对应暖冷模板；
        其余色系走通用修饰模板。
        """
        status = color_name['status']
        if status == 'uncertain':
            return tr('color_distribution.color_name_uncertain')
        family = tr(f'color_name.family_{color_name["family_id"]}')
        if status == 'broad':
            return tr('color_name.template_plain', family=family)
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

    @staticmethod
    def _family_list(family_ids: list[str]) -> str:
        """色系 ID 列表 → 已翻译色名列表（分隔符随语言）"""
        separator = tr('color_distribution.hue_group_list_separator')
        return separator.join(tr(f'color_name.family_{family_id}')
                              for family_id in family_ids)

    @staticmethod
    def _uncertainty_text(reasons: list[str]) -> str:
        """分歧原因 ID 列表 → 已翻译原因列表（原因词表由命名契约冻结）"""
        separator = tr('color_distribution.hue_group_list_separator')
        return separator.join(
            tr(f'color_distribution.uncertain_reason_{reason}')
            for reason in reasons)

    @staticmethod
    def _uncertain_hint(color_name: dict) -> str:
        """名称不确定时的悬停说明：候选色系与分歧原因；确定名称返回空串

        候选色系只列前 _UNCERTAIN_HINT_CANDIDATES 个，超出时在列表后追加
        候选总数；候选表本身不改写。
        """
        if color_name['status'] != 'uncertain':
            return ''
        candidates = list(color_name['candidate_family_weights'])
        shown = candidates[:_UNCERTAIN_HINT_CANDIDATES]
        families = ColorDistributionDialog._family_list(shown)
        if len(candidates) > len(shown):
            families += tr('color_distribution.dominant_uncertain_more',
                           count=len(candidates))
        return tr('color_distribution.dominant_uncertain_hint',
                  families=families,
                  reasons=ColorDistributionDialog._uncertainty_text(
                      color_name['uncertainty_reasons']))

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

    # ==================== 色相群视图模型 ====================

    @staticmethod
    def _hue_groups_view(hue_groups: dict) -> dict:
        """色相群视图模型（文案已翻译；全部底层条目注入，不按数量截断）

        `groups` 是唯一计入群数的集合；其他彩色与近中性及极暗内容作为独立
        补充块。缺少顶层集合时返回对应空状态文案，不伪造群数。
        """
        groups = hue_groups['groups']
        other = hue_groups['other_colored']
        neutral = hue_groups['neutral_and_dark']
        raws = [group['area_pct'] for group in groups]
        raws += [entry['area_pct'] for entry in (other, neutral) if entry]
        texts = ColorDistributionDialog._area_texts(raws)
        state = {'chroma_none_shown': False}
        blocks = []
        for index, group in enumerate(groups, 1):
            blocks.append(ColorDistributionDialog._group_block(
                group, index, texts[index - 1], state))
        offset = len(groups)
        if other is not None:
            blocks.append(ColorDistributionDialog._other_block(
                other, texts[offset], state))
            offset += 1
        if neutral is not None:
            blocks.append(ColorDistributionDialog._neutral_block(
                neutral, texts[offset], state))
        return {
            'header': ColorDistributionDialog._hue_groups_header(groups, other),
            'share_bar': [
                {'kind': block['kind'], 'area_pct': block['area_pct'],
                 'hue': block['hue']}
                for block in blocks if block['area_pct'] > 0.0
            ],
            'blocks': blocks,
        }

    @staticmethod
    def _hue_groups_header(groups: list[dict], other: dict | None) -> dict:
        """区域标题与群数摘要：群数只计独立色相群，其他彩色不计数"""
        if groups:
            count_text = tr('color_distribution.hue_group_count', n=len(groups))
        elif other is not None:
            count_text = tr('color_distribution.hue_group_count_zero_direction')
        else:
            count_text = tr('color_distribution.hue_group_count_zero_neutral')
        return {
            'title': tr('color_distribution.hue_groups_title'),
            'estimate_tag': tr('color_distribution.hue_group_estimate_tag'),
            'count_text': count_text,
            'estimate_note': tr('color_distribution.hue_group_estimate_note'),
        }

    @staticmethod
    def _group_block(group: dict, index: int, area_text: str,
                     state: dict) -> dict:
        """独立群块：主方向、集中范围、总覆盖段、高彩色系提示与口径"""
        concentrated = ColorDistributionDialog._range_text(
            (group['concentrated_range']['start'],
             group['concentrated_range']['end']))
        composition = group['composition']
        family_hint, family_hint_name = \
            ColorDistributionDialog._family_hint(composition)
        title_text = tr('color_distribution.hue_group_title', index=index,
                        direction=tr(f'color_wheel.hue_'
                                     f'{group["direction_name"]}'))
        details = [
            ColorDistributionDialog._area_detail(group['area_pct']),
            ColorDistributionDialog._detail_text(
                'hue_group_detail_coverage',
                ColorDistributionDialog._ranges_text(group['coverage_ranges'])),
            ColorDistributionDialog._detail_text(
                'hue_group_detail_concentrated', concentrated),
            ColorDistributionDialog._detail_text(
                'hue_group_detail_chroma',
                ColorDistributionDialog._chroma_value(group['chroma_pct'], state)),
            ColorDistributionDialog._detail_text(
                'hue_group_detail_retention',
                tr(f'color_distribution.hue_group_retention_'
                   f'{group["retention_reason"]}')),
            ColorDistributionDialog._detail_text(
                'hue_group_detail_method',
                tr('color_distribution.hue_group_method_text')),
            tr('color_distribution.hue_group_detail_naming_note'),
        ]
        return {
            'kind': 'group',
            'title': title_text,
            'note': '',
            'badge': (tr('color_distribution.hue_group_chroma_only')
                      if group['retention_reason'] == 'chroma' else ''),
            'hue': group['direction_hue'],
            'area_pct': group['area_pct'],
            'area_text': area_text,
            'family_hint': family_hint,
            'family_hint_name': family_hint_name,
            'details': details,
            'sections': [ColorDistributionDialog._composition_section(
                composition, state)],
            **ColorDistributionDialog._row_accessibility(title_text),
        }

    @staticmethod
    def _other_block(other: dict, area_text: str, state: dict) -> dict:
        """其他彩色块：不输出父级方向或范围，展开后给方向段与构成"""
        title_text = tr('color_distribution.hue_group_other_title')
        return {
            'kind': 'other',
            'title': title_text,
            'note': tr('color_distribution.hue_group_other_note'),
            'badge': '',
            'hue': None,
            'area_pct': other['area_pct'],
            'area_text': area_text,
            'family_hint': '',
            'family_hint_name': '',
            'details': [ColorDistributionDialog._area_detail(other['area_pct']),
                        ColorDistributionDialog._detail_text(
                            'hue_group_detail_chroma',
                            ColorDistributionDialog._chroma_value(
                                other['chroma_pct'], state)),
                        tr('color_distribution.'
                           'hue_group_other_detail_naming_note')],
            'sections': [
                ColorDistributionDialog._composition_section(
                    other['composition'], state,
                    other_label_key='hue_group_other_composition_remaining'),
                ColorDistributionDialog._segment_section(
                    other['segments'], state),
            ],
            **ColorDistributionDialog._row_accessibility(title_text),
        }

    @staticmethod
    def _neutral_block(neutral: dict, area_text: str, state: dict) -> dict:
        """近中性及极暗内容块：五个固定明度组，不经过模型命名"""
        title_text = tr('color_distribution.hue_group_neutral_title')
        return {
            'kind': 'neutral',
            'title': title_text,
            'note': '',
            'badge': '',
            'hue': None,
            'area_pct': neutral['area_pct'],
            'area_text': area_text,
            'family_hint': '',
            'family_hint_name': '',
            'details': [ColorDistributionDialog._area_detail(
                            neutral['area_pct']),
                        ColorDistributionDialog._detail_text(
                            'hue_group_detail_chroma',
                            ColorDistributionDialog._chroma_value(
                                neutral['chroma_pct'], state))],
            'sections': [ColorDistributionDialog._composition_section(
                neutral['composition'], state,
                title_key='hue_group_neutral_composition_title',
                note_key='hue_group_neutral_composition_note',
                other_label_key='hue_group_neutral_composition_remaining')],
            **ColorDistributionDialog._row_accessibility(title_text),
        }

    @staticmethod
    def _composition_section(composition: list[dict], state: dict,
                             title_key: str = 'hue_group_composition_title',
                             note_key: str = 'hue_group_composition_note',
                             other_label_key: str = (
                                 'hue_group_composition_other')) -> dict:
        """构成小节：面积整数同层合计 100%，chroma 只在详情

        Args:
            composition: 引擎构成条目（含合并后的其他条目）
            state: 本次视图的彩度说明首次出现状态
            title_key: 小节标题词条名（固定格命名或固定明度组）
            note_key: 小节说明词条名
            other_label_key: 其他条目名称词条名（按父块上下文）
        """
        texts = ColorDistributionDialog._area_texts(
            [item['area_pct'] for item in composition])
        return {
            'title': tr(f'color_distribution.{title_key}'),
            'note': tr(f'color_distribution.{note_key}'),
            'items': [ColorDistributionDialog._composition_item(
                          item, text, state, other_label_key)
                      for item, text in zip(composition, texts)],
        }

    @staticmethod
    def _composition_item(item: dict, area_text: str, state: dict,
                          other_label_key: str) -> dict:
        """构成条目：色系只显示主色系名，其他按父块上下文命名

        不确定条目不带代表色块与色相，名称是统一状态词；它的分组明细
        逐项给出候选色系集合与分歧原因。
        """
        if item['kind'] == 'other':
            name = tr(f'color_distribution.{other_label_key}')
            return {
                'text': tr('color_distribution.hue_group_item_line',
                           name=name, area=area_text),
                'name': name,
                'rgb': None,
                'badge': '',
                'preview': ColorDistributionDialog._other_preview(
                    item['details']),
                'details': ColorDistributionDialog._item_details(item, state),
                'children': [ColorDistributionDialog._merged_item(child, state)
                             for child in item['details']],
                **ColorDistributionDialog._row_accessibility(name),
            }
        name = ColorDistributionDialog._composition_name(item)
        expandable = item['kind'] in _EXPANDABLE_ITEM_KINDS
        children = ([ColorDistributionDialog._merged_item(child, state)
                     for child in item['details']] if expandable else [])
        return {
            'text': tr('color_distribution.hue_group_item_line',
                       name=name, area=area_text),
            'name': name,
            'rgb': item['rgb'],
            'badge': (tr('color_distribution.hue_group_chroma_only')
                      if item['kind'] == 'family'
                      and item['retention_reason'] == 'chroma' else ''),
            'details': ColorDistributionDialog._item_details(item, state),
            'children': children,
            **ColorDistributionDialog._row_accessibility(name),
        }

    @staticmethod
    def _merged_item(item: dict, state: dict) -> dict:
        """展开层级条目：色系与不确定条目保留子项，类别与明度组为叶项"""
        name = ColorDistributionDialog._composition_name(item)
        expandable = item['kind'] in _EXPANDABLE_ITEM_KINDS
        children = ([ColorDistributionDialog._merged_item(child, state)
                     for child in item['details']] if expandable else [])
        return {
            'text': tr('color_distribution.hue_group_item_line',
                       name=name,
                       area=ColorDistributionDialog._pct_text(
                           item['area_pct'])),
            'name': name,
            'rgb': item['rgb'],
            'badge': '',
            'details': ColorDistributionDialog._item_details(item, state),
            'children': children,
            **ColorDistributionDialog._row_accessibility(name),
        }

    @staticmethod
    def _item_details(item: dict, state: dict) -> list[str]:
        """条目详情：面积、chroma 贡献、保留依据，不确定分组另列候选与原因"""
        details = [
            ColorDistributionDialog._area_detail(item['area_pct']),
            ColorDistributionDialog._detail_text(
                'hue_group_detail_chroma',
                ColorDistributionDialog._chroma_value(item['chroma_pct'], state)),
        ]
        if item['retention_reason']:
            details.append(ColorDistributionDialog._detail_text(
                'hue_group_detail_retention',
                tr(f'color_distribution.hue_group_retention_'
                   f'{item["retention_reason"]}')))
        candidates = item.get('candidate_family_ids')
        if candidates:
            details.append(ColorDistributionDialog._detail_text(
                'hue_group_detail_candidates',
                ColorDistributionDialog._family_list(candidates)))
        reasons = item.get('uncertainty_reasons')
        if reasons:
            details.append(ColorDistributionDialog._detail_text(
                'hue_group_detail_uncertainty',
                ColorDistributionDialog._uncertainty_text(reasons)))
        return details

    @staticmethod
    def _family_label(item: dict) -> str:
        """色系摘要名：只翻译主色系，不含明暗或细色相修饰"""
        return tr(f'color_name.family_{item["color_name"]["family_id"]}')

    @staticmethod
    def _family_hint(composition: list[dict]) -> tuple[str, str]:
        """群行相对彩度提示：在仅凭 chroma 保留的色系中取平均彩度最高者

        平均彩度按 chroma 贡献占比 / 面积占比计算，与父群平均彩度之比同序；
        并列依次按面积、代表 RGB 决胜。
        """
        chroma_only = [item for item in composition
                       if item['kind'] == 'family'
                       and item['retention_reason'] == 'chroma']
        if not chroma_only:
            return '', ''
        best = min(chroma_only,
                   key=lambda item: (-(item['chroma_pct'] / item['area_pct']),
                                     -item['area_pct'], str(item['rgb'])))
        name = ColorDistributionDialog._family_label(best)
        if len(chroma_only) == 1:
            return (tr('color_distribution.hue_group_family_hint_single',
                       name=name), name)
        return (tr('color_distribution.hue_group_family_hint_multiple',
                   name=name, count=len(chroma_only)), name)

    @staticmethod
    def _other_preview(items: list[dict]) -> str:
        """彩色其他预览：首项最大面积，次项其余色系中 chroma 贡献最高"""
        families = [item for item in items if item['kind'] == 'family']
        if not families:
            return ''
        count = len(families)
        first_name = ColorDistributionDialog._family_label(families[0])
        ranked = [item for item in families[1:]
                  if item['chroma_pct'] is not None]
        if not ranked:
            return tr('color_distribution.hue_group_other_preview_single',
                      name=first_name, count=count)
        second = min(ranked,
                     key=lambda item: (-(item['chroma_pct'] or 0.0),
                                       -item['area_pct'], str(item['rgb'])))
        return tr('color_distribution.hue_group_other_preview_pair',
                  first_name=first_name,
                  second_name=ColorDistributionDialog._family_label(second),
                  count=count)

    @staticmethod
    def _row_accessibility(name: str) -> dict:
        """行展开无障碍文案：名称由视图模型注入，控件内不翻译"""
        return {
            'expand_accessible': tr(
                'color_distribution.hue_group_row_expand_accessible',
                name=name),
            'collapse_accessible': tr(
                'color_distribution.hue_group_row_collapse_accessible',
                name=name),
        }

    @staticmethod
    def _composition_name(item: dict) -> str:
        """构成条目名称：色系只取主色系；不确定出状态词或候选集合

        其余取完整色名（三态由 _color_name_text 处理）或固定明度组词条。
        """
        if item['kind'] == 'family':
            return ColorDistributionDialog._family_label(item)
        if item['kind'] == 'uncertain':
            return tr('color_distribution.color_name_uncertain')
        if item['kind'] == 'uncertain_group':
            return ColorDistributionDialog._family_list(
                item['candidate_family_ids'])
        if item['color_name'] is not None:
            return ColorDistributionDialog._color_name_text(item['color_name'])
        return tr(f'color_distribution.hue_group_{item["neutral_L_id"]}')

    @staticmethod
    def _segment_section(segments: list[dict], state: dict) -> dict:
        """其他彩色的 OKLCH 邻接方向段小节（随行展开）"""
        return {
            'title': tr('color_distribution.hue_group_segments_title'),
            'note': '',
            'items': [ColorDistributionDialog._segment_item(segment, state)
                      for segment in segments],
        }

    @staticmethod
    def _segment_item(segment: dict, state: dict) -> dict:
        """方向段：段内平均方向（分散时明示）、多段范围与彩度"""
        if segment['direction_name'] is None:
            direction = tr('color_distribution.hue_group_direction_scattered')
        else:
            direction = tr(
                'color_distribution.hue_group_segment_direction',
                hue=tr(f'color_wheel.hue_{segment["direction_name"]}'))
        return {
            'text': tr('color_distribution.hue_group_item_line', name=direction,
                       area=ColorDistributionDialog._pct_text(
                           segment['area_pct'])),
            'name': direction,
            'rgb': None,
            'badge': '',
            'details': [
                ColorDistributionDialog._area_detail(segment['area_pct']),
                ColorDistributionDialog._detail_text(
                    'hue_group_detail_coverage',
                    ColorDistributionDialog._ranges_text(
                        segment['coverage_ranges'])),
                ColorDistributionDialog._detail_text(
                    'hue_group_detail_chroma',
                    ColorDistributionDialog._chroma_value(
                        segment['chroma_pct'], state)),
            ],
            'children': [],
            **ColorDistributionDialog._row_accessibility(direction),
        }

    @staticmethod
    def _detail_text(label_key: str, value: str) -> str:
        """详情行文案：标签与数值由词条模板拼装，避免 Python 硬拼语序"""
        return tr('color_distribution.hue_group_detail_line',
                  label=tr(f'color_distribution.{label_key}'), value=value)

    @staticmethod
    def _area_detail(area_pct: float) -> str:
        """详情面积：保留一位小数，与摘要整数取整互为核对"""
        return ColorDistributionDialog._detail_text(
            'hue_group_detail_area',
            ColorDistributionDialog._pct_text(area_pct))

    @staticmethod
    def _pct_text(value: float) -> str:
        """一位小数百分比：精确零报 0%，非零但不足 0.05% 报 <0.1%"""
        if value == 0.0:
            return '0%'
        if value < 0.05:
            return tr('color_distribution.hue_group_less_than_point_one')
        return f'{value:.1f}%'

    @staticmethod
    def _ranges_text(ranges: list[dict]) -> str:
        """多段覆盖范围：每段实际起止角，跨零段附标记"""
        if not ranges:
            return tr('color_distribution.hue_group_chroma_none')
        separator = tr('color_distribution.hue_group_range_separator')
        parts = []
        for item in ranges:
            text = f'{item["start"]:.0f}°~{item["end"] % 360:.0f}°'
            if item['wraps']:
                text += tr('color_distribution.hue_group_range_wraps')
            parts.append(text)
        return separator.join(parts)

    @staticmethod
    def _chroma_value(chroma_pct: float | None, state: dict) -> str:
        """彩度贡献：零分母显示 —，首次出现附总彩度为零说明"""
        if chroma_pct is not None:
            return ColorDistributionDialog._pct_text(chroma_pct)
        key = ('color_distribution.hue_group_chroma_none_first'
               if not state['chroma_none_shown']
               else 'color_distribution.hue_group_chroma_none')
        state['chroma_none_shown'] = True
        return tr(key)

    @staticmethod
    def _area_texts(values: list[float]) -> list[str]:
        """同层面积取整到整数：小比例非零保留项显示 <1%，合计恒为 100%"""
        rounded = ColorDistributionDialog._largest_remainder(values, 0)
        return [ColorDistributionDialog._area_text(raw, unit)
                for raw, unit in zip(values, rounded)]

    @staticmethod
    def _area_text(raw: float, rounded: float) -> str:
        """单个面积文案：0<原始值<1 且取整为 0 时输出 <1%"""
        if 0.0 < raw < 1.0 and rounded == 0:
            return tr('color_distribution.hue_group_less_than_one')
        return f'{rounded:.0f}%'

    @staticmethod
    def _largest_remainder(values: list[float], decimals: int) -> list[float]:
        """最大余数法：把同层合计 100 的原始百分比取整到指定小数位

        先按精度向下取整，缺额按小数余数降序逐个补一；余数并列时按输入
        顺序，调用方据此固定同层并列决胜顺序。

        Args:
            values: 同层原始面积百分比（非负，合计 100）
            decimals: 保留小数位（0 或 1）

        Returns:
            list[float]: 与输入等长的取整结果，合计恰为 100
        """
        scale = 10 ** decimals
        units = [math.floor(value * scale) for value in values]
        missing = 100 * scale - sum(units)
        order = sorted(range(len(values)),
                       key=lambda i: (values[i] * scale - units[i], -i),
                       reverse=True)
        for i in range(missing):
            units[order[i % len(order)]] += 1
        return [unit / scale for unit in units]

    @staticmethod
    def _rounded_zone_shares(zones: dict) -> dict[str, str] | None:
        """三项分区硬占比按 0.1% 取整并保持合计 100.0%

        输入顺序固定暗→中→亮，并列余数按此序分配；全零不分配余数（否则
        会被补成三个 0.1%）。任一项缺失或为 None 时返回 None，由视图让
        三区统一显示空值，不做部分补数。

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
        rounded = ColorDistributionDialog._largest_remainder(raw, 1)
        return {key: f'{rounded[i]:.1f}%' for i, key in enumerate(_ZONE_KEYS)}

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
        """主色卡视图模型（色相角由该条色块 RGB 现算，与色块同源）

        每条始终带色块、HEX 来源 rgb 与占比；名称按三态显示，不确定条目的
        候选色系与分歧原因进 uncertain_hint，其中候选色系只列前三位、超出时
        附候选总数。hue_hint 是角度不可信时的悬停
        说明，full_name_hint 带完整色名，供色名被省略时悬停查看；提示都由
        主色条按需拼接，全为空则不弹提示。
        """
        views = []
        for item in palette:
            color_name = item['color_name']
            display_name = ColorDistributionDialog._color_name_text(color_name)
            hue_text, hue_hint = ColorDistributionDialog._hue_display(item['rgb'])
            views.append({
                'rgb': item['rgb'], 'pct': item['weight_pct'],
                'display_name': display_name,
                'hue_text': hue_text, 'hue_hint': hue_hint,
                'uncertain_hint': ColorDistributionDialog._uncertain_hint(
                    color_name),
                'full_name_hint': tr('color_distribution.full_name_hint',
                                     name=display_name),
            })
        return views

    @staticmethod
    def _hue_display(rgb: tuple[int, int, int]) -> tuple[str, str]:
        """主色色块的色相角文案与悬停说明

        说明为空表示角度可信、无需解释。三通道相等是纯中性色，没有色相；
        其余按该色 ±1 通道邻域内的色相跨度分档：跨度越大，这个角度越只是粗略
        位置。跨度用 _HUE_EXACT_SPAN_DEG 与 _HUE_APPROX_SPAN_DEG 判定，两者都含等号。
        """
        if max(rgb) == min(rgb):
            return (tr('color_distribution.hue_none'),
                    tr('color_distribution.hue_neutral_hint'))
        span = hsb_hue_span(rgb)
        if span > _HUE_APPROX_SPAN_DEG:
            return (tr('color_distribution.hue_none'),
                    tr('color_distribution.hue_unstable_hint'))
        hue = float(srgb_hsb_hue(np.asarray(rgb, dtype=np.float64) / 255.0))
        angle = f'{round(hue) % 360}°'
        if span <= _HUE_EXACT_SPAN_DEG:
            return angle, ''
        return f'≈{angle}', tr('color_distribution.hue_approx_hint')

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
        self._groups_chart.update_theme()
        self._zone_chart.update_theme()
        self._palette_chart.update_theme()
        for card in self._stat_cards:
            card._update_styles()

    def _update_styles(self) -> None:
        """更新样式"""
        super()._update_styles()

    def closeEvent(self, event) -> None:
        """关闭事件：分析中先隐藏窗口，线程自然结束后再真正关闭

        不调用 quit()/wait() 阻塞 UI，也不强杀线程；分析完成信号在此断开，
        配合 _close_pending 保证关闭后不再回传结果或写缓存。重复关闭时
        直接再次隐藏并忽略，收尾由 finished 收尾槽幂等完成。
        """
        worker = self._worker
        if worker is not None and worker.isRunning():
            if not self._close_pending:
                worker.stop()
                worker.analysis_complete.disconnect(self._on_analysis_complete)
                self._close_pending = True
            _PENDING_DIALOGS.add(self)
            self.hide()
            event.ignore()
            return
        super().closeEvent(event)
