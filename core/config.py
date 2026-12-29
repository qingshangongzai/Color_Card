# 标准库导入
import builtins
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

# 第三方库导入
from PySide6.QtCore import QObject, Signal

# 项目模块导入
from app_mode import get_config_dir
from version import version_manager

from .logger import get_logger


def get_base_path() -> str:
    """获取应用程序基础路径

    支持开发环境和 PyInstaller 打包后的环境

    Returns:
        str: 应用程序基础路径
    """
    if getattr(sys, 'frozen', False):
        # PyInstaller 打包后的环境
        if hasattr(sys, '_MEIPASS'):
            return sys._MEIPASS
        return os.path.dirname(sys.executable)
    # 开发环境 - 返回当前文件所在目录的父目录（项目根目录）
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


logger = get_logger("config")

# 关闭窗口动作的取值真源，配置默认值、关闭分流与设置页下拉统一引用
CLOSE_ACTION_ASK = "ask"
CLOSE_ACTION_TRAY = "tray"
CLOSE_ACTION_QUIT = "quit"


class ConfigManager(QObject):
    """配置管理器，处理应用程序配置的加载和保存"""

    # 信号：收藏数据变更时发射，由下方写方法触发；save() 与 cleanup_deleted_favorites() 等不发射
    favorites_changed = Signal()

    CONFIG_VERSION: str = "1.0"
    CONFIG_DIR_NAME: str = ".color_card"
    CONFIG_FILE_NAME: str = "config.json"

    def __init__(self) -> None:
        """初始化配置管理器"""
        super().__init__()
        self._config_path: Path = self._get_config_path()
        self._config: dict[str, Any] = {}
        self._load_default_config()

    def _get_config_path(self) -> Path:
        """获取配置文件路径

        Returns:
            Path: 配置文件的完整路径
        """
        config_dir = get_config_dir()
        return config_dir / self.CONFIG_FILE_NAME

    def _ensure_config_dir(self) -> None:
        """确保配置目录存在"""
        config_dir = self._config_path.parent
        config_dir.mkdir(parents=True, exist_ok=True)

    def _load_default_config(self) -> None:
        """加载默认配置"""
        self._config = {
            "version": self.CONFIG_VERSION,
            "app_version": version_manager.get_version(),
            "settings": {
                "hex_visible": True,
                "color_modes": ["HSB", "LAB"],
                "color_sample_count": 5,
                "luminance_sample_count": 5,
                "histogram_scaling_mode": "adaptive",
                "luminance_histogram_style": "line",
                "color_wheel_mode": "RGB",
                "theme": "auto",
                "color_wheel_labels_visible": True,
                "language": "auto",
                "gradient_mode": "gradient",
                "gradient_start_color": "#FF5733",
                "gradient_mid_color": "#C8B943",
                "gradient_end_color": "#33FF57",
                "gradient_mid_position": 0.5,
                "gradient_mode_steps": {"gradient": 2, "three_color": 2, "shade": 5},
                "gradient_color_space": "lab",
                "gradient_color_space_rgb_suspended": False,
                "palette_tuning_mode": "hsb",
                "palette_tuning_base_rgb": [63.75, 127.5, 127.5],
                "palette_tuning_edited": None,
                "palette_tuning_count": 6,
                "palette_tuning_items": [],
                "dominant_color_algorithm": "mmcq",
                "luminance_default_grayscale": False,
                "color_picker_mode": "original",
                "auto_check_update": True,
                "last_check_time": None,
                "close_action": CLOSE_ACTION_ASK
            },
            "scheme": {
                "default_scheme": "monochromatic",
                "color_count": 5,
                "brightness_adjustment": 0
            },
            "window": {
                "width": 940,
                "height": 660,
                "is_maximized": False,
                "is_fullscreen": False
            },
            "favorites": [],
            "scene_templates": {}
        }

    def load(self) -> dict[str, Any]:
        """从文件加载配置

        Returns:
            dict[str, Any]: 加载的配置字典
        """
        if not self._config_path.exists():
            logger.info("配置文件不存在，使用默认配置")
            return self._config

        try:
            with open(self._config_path, 'r', encoding='utf-8') as f:
                loaded_config = json.load(f)

            self._merge_config(self._config, loaded_config)
            
            version = self._config.get("version", "unknown")
            logger.info(f"配置加载完成: version={version}")

        except (json.JSONDecodeError, IOError, OSError) as e:
            logger.error(f"加载配置文件失败，使用默认配置: error={e}")
            # 备份损坏的配置文件（如果存在）
            self._backup_corrupted_config()

        return self._config

    def _backup_corrupted_config(self) -> None:
        """备份损坏的配置文件"""
        if not self._config_path.exists():
            return
        try:
            backup_path = self._config_path.with_suffix(
                f'.corrupted.{datetime.now().strftime("%Y%m%d_%H%M%S")}.json'
            )
            self._config_path.rename(backup_path)
            logger.info(f"已备份损坏的配置文件: {backup_path.name}")
        except (IOError, OSError) as e:
            logger.warning(f"备份损坏配置文件失败: {e}")

    def _merge_config(self, base: dict[str, Any], override: dict[str, Any]) -> None:
        """递归合并配置字典

        Args:
            base: 基础配置字典（会被修改）
            override: 覆盖配置字典
        """
        for key, value in override.items():
            if key in base and isinstance(base[key], dict) and isinstance(value, dict):
                self._merge_config(base[key], value)
            else:
                base[key] = value

    def save(self, config: dict[str, Any] | None = None) -> None:
        """保存配置到文件

        Args:
            config: 要保存的配置字典，如果为 None 则保存当前配置
        """
        if config is not None:
            self._config = config

        self._ensure_config_dir()

        try:
            with open(self._config_path, 'w', encoding='utf-8') as f:
                json.dump(self._config, f, ensure_ascii=False, indent=4)
            logger.debug("配置保存完成")
        except (IOError, OSError) as e:
            logger.error(f"保存配置文件失败: error={e}")

    def get(self, key: str, default: Any = None) -> Any:
        """获取配置项

        Args:
            key: 配置键，支持点号分隔的嵌套路径（如 "settings.hex_visible"）
            default: 默认值

        Returns:
            Any: 配置值，如果不存在则返回默认值
        """
        keys = key.split('.')
        value = self._config

        for k in keys:
            if isinstance(value, dict) and k in value:
                value = value[k]
            else:
                return default
        return value

    def set(self, key: str, value: Any) -> None:
        """设置配置项

        Args:
            key: 配置键，支持点号分隔的嵌套路径（如 "settings.hex_visible"）
            value: 配置值

        Raises:
            ValueError: 键以 favorites 开头时抛出。收藏是列表结构，点号路径会在
                list 上按字符串建键并抛 TypeError，且绕过 favorites_changed，
                故统一拦下，改由收藏专用写方法处理
        """
        keys = key.split('.')
        if keys[0] == "favorites":
            raise ValueError(
                "收藏数据不能通过 set() 修改，"
                "请使用 add_favorite / update_favorite / set_favorite_pinned 等专用方法"
            )
        config = self._config

        for k in keys[:-1]:
            if k not in config:
                config[k] = {}
            config = config[k]

        config[keys[-1]] = value

    def get_favorites(self, include_deleted: bool = False) -> list[dict[str, Any]]:
        """获取收藏列表

        Args:
            include_deleted: 是否包含已删除的收藏

        Returns:
            list[dict[str, Any]]: 收藏配色方案列表
        """
        favorites = self._config.get("favorites", [])
        if include_deleted:
            return favorites
        return [f for f in favorites if not f.get('_deleted')]

    def get_favorite(self, favorite_id: str, include_deleted: bool = False) -> dict[str, Any] | None:
        """获取单个收藏项

        Args:
            favorite_id: 收藏ID
            include_deleted: 是否包含已删除的收藏

        Returns:
            dict[str, Any] | None: 收藏数据字典，未找到返回None
        """
        favorites = self.get_favorites(include_deleted=include_deleted)
        for favorite in favorites:
            if favorite.get("id") == favorite_id:
                return favorite
        return None

    def add_favorite(self, favorite_data: dict[str, Any]) -> str:
        """添加收藏

        Args:
            favorite_data: 收藏数据字典，必须包含id字段

        Returns:
            str: 收藏ID
        """
        if "favorites" not in self._config:
            self._config["favorites"] = []

        favorite_id = favorite_data["id"]

        # 检查是否已存在
        for i, existing in enumerate(self._config["favorites"]):
            if existing.get("id") == favorite_id:
                # 同 id 覆盖时保留原工作区状态字段，避免整份替换丢失常用标记与软删标记
                for state_key in ("pinned", "_deleted"):
                    if state_key in existing and state_key not in favorite_data:
                        favorite_data[state_key] = existing[state_key]
                self._config["favorites"][i] = favorite_data
                self.favorites_changed.emit()
                return favorite_id

        self._config["favorites"].append(favorite_data)
        self.favorites_changed.emit()
        return favorite_id

    def delete_favorite(self, favorite_id: str) -> bool:
        """标记删除收藏（软删除）

        Args:
            favorite_id: 收藏ID

        Returns:
            bool: 是否成功标记删除
        """
        favorite = self.get_favorite(favorite_id, include_deleted=True)
        if favorite:
            favorite['_deleted'] = True
            self.favorites_changed.emit()
            return True
        return False

    def cleanup_deleted_favorites(self) -> int:
        """清理所有标记为删除的收藏

        Returns:
            int: 清理的数量
        """
        favorites = self._config.get('favorites', [])
        original_count = len(favorites)
        self._config['favorites'] = [f for f in favorites if not f.get('_deleted')]
        return original_count - len(self._config['favorites'])

    def get_valid_indices(self) -> builtins.set[int]:
        """获取有效（未删除）数据的索引集合

        Returns:
            set[int]: 有效数据的索引集合
        """
        favorites = self._config.get('favorites', [])
        return {i for i, f in enumerate(favorites) if not f.get('_deleted')}

    def get_favorite_index(self, favorite_id: str) -> int:
        """获取指定收藏在原始列表中的索引

        Args:
            favorite_id: 收藏ID

        Returns:
            int: 索引位置，未找到返回 -1
        """
        favorites = self._config.get('favorites', [])
        for i, f in enumerate(favorites):
            if f.get('id') == favorite_id:
                return i
        return -1

    def clear_favorites(self) -> None:
        """清空所有收藏"""
        self._config["favorites"] = []
        self.favorites_changed.emit()

    def set_favorites(self, favorites: list[dict[str, Any]]) -> None:
        """设置收藏列表（用于批量替换）

        Args:
            favorites: 收藏列表
        """
        self._config["favorites"] = favorites

    def update_favorite_color(self, favorite_id: str, color_index: int, color_info: dict[str, Any]) -> bool:
        """更新收藏中的颜色

        Args:
            favorite_id: 收藏ID
            color_index: 颜色索引
            color_info: 新的颜色信息

        Returns:
            bool: 是否更新成功
        """
        if "favorites" not in self._config:
            return False

        favorites = self._config["favorites"]
        for fav in favorites:
            if fav.get("id") == favorite_id:
                colors = fav.get("colors", [])
                if 0 <= color_index < len(colors):
                    colors[color_index] = color_info
                    self.favorites_changed.emit()
                    return True

        return False

    def update_favorite(self, favorite_id: str, palette_data: dict[str, Any]) -> bool:
        """更新整个收藏配色

        Args:
            favorite_id: 收藏ID
            palette_data: 新的配色数据

        Returns:
            bool: 是否更新成功
        """
        if "favorites" not in self._config:
            return False

        favorites = self._config["favorites"]
        for fav in favorites:
            if fav.get("id") == favorite_id:
                fav['name'] = palette_data.get('name', fav.get('name', ''))
                fav['colors'] = palette_data.get('colors', fav.get('colors', []))
                self.favorites_changed.emit()
                return True

        return False

    def set_favorite_pinned(self, favorite_id: str, pinned: bool) -> bool:
        """设置单个收藏的「常用」标记

        只改内存，save() 由调用方执行。

        Args:
            favorite_id: 收藏ID
            pinned: 是否设为常用

        Returns:
            bool: 是否设置成功（收藏不存在或已软删除时返回 False）
        """
        favorite = self.get_favorite(favorite_id)
        if favorite is None:
            return False
        favorite["pinned"] = bool(pinned)
        self.favorites_changed.emit()
        return True

    def set_favorites_pinned(self, ids: builtins.set[str], pinned: bool) -> int:
        """批量设置收藏的「常用」标记

        只改内存，save() 由调用方执行；已软删除的收藏不参与。

        Args:
            ids: 收藏ID集合
            pinned: 是否设为常用

        Returns:
            int: 实际修改的收藏数量
        """
        favorites = self._config.get("favorites", [])
        changed = 0
        for fav in favorites:
            if fav.get("_deleted") or fav.get("id") not in ids:
                continue
            fav["pinned"] = bool(pinned)
            changed += 1
        if changed:
            self.favorites_changed.emit()
        return changed

    def add_scene_template(self, scene_type: str, template_data: dict[str, Any]) -> bool:
        """添加场景模板

        Args:
            scene_type: 场景类型ID
            template_data: 模板数据（包含 path, name, added_at）

        Returns:
            bool: 是否添加成功
        """
        if "scene_templates" not in self._config:
            self._config["scene_templates"] = {}

        if scene_type not in self._config["scene_templates"]:
            self._config["scene_templates"][scene_type] = []

        templates = self._config["scene_templates"][scene_type]
        template_path = template_data.get("path", "")

        if any(t.get("path") == template_path for t in templates):
            return False

        templates.append(template_data)
        return True

    def remove_scene_template(self, scene_type: str, template_path: str) -> bool:
        """移除场景模板

        Args:
            scene_type: 场景类型ID
            template_path: 模板路径

        Returns:
            bool: 是否移除成功
        """
        if "scene_templates" not in self._config:
            return False

        if scene_type not in self._config["scene_templates"]:
            return False

        templates = self._config["scene_templates"][scene_type]
        original_count = len(templates)
        self._config["scene_templates"][scene_type] = [
            t for t in templates if t.get("path") != template_path
        ]

        return len(self._config["scene_templates"][scene_type]) < original_count

    def get_scene_templates_by_type(self, scene_type: str) -> list[dict[str, Any]]:
        """获取指定场景类型的模板列表

        Args:
            scene_type: 场景类型ID

        Returns:
            list[dict[str, Any]]: 模板列表
        """
        templates = self._config.get("scene_templates", {})
        return templates.get(scene_type, [])


class SceneConfigManager:
    """场景配置管理器，处理预览场景配置的加载、保存和导入导出"""

    SCENES_DIR_NAME: str = "scenes_data"
    USER_SCENES_DIR_NAME: str = "user_scenes"

    def __init__(self) -> None:
        """初始化场景配置管理器"""
        self._scenes_dir: Path = self._get_scenes_dir()
        self._user_scenes_dir: Path = self._scenes_dir / self.USER_SCENES_DIR_NAME
        self._user_scenes: list[dict[str, Any]] = []
        self._loaded: bool = False  # 延迟加载标志

    def _get_scenes_dir(self) -> Path:
        """获取场景配置目录路径

        Returns:
            Path: 场景配置目录的完整路径
        """
        # 从项目根目录查找
        base_path = get_base_path()
        return Path(base_path) / self.SCENES_DIR_NAME

    def _ensure_loaded(self) -> None:
        """确保场景数据已加载（延迟加载）"""
        if not self._loaded:
            self._load_all_scenes()
            self._loaded = True

    def _load_all_scenes(self) -> None:
        """加载所有场景配置"""
        self._load_user_scenes()

    def _load_user_scenes(self) -> None:
        """加载用户自定义场景配置"""
        self._user_scenes = []

        if not self._user_scenes_dir.exists():
            return

        for scene_file in self._user_scenes_dir.glob("*.json"):
            try:
                with open(scene_file, 'r', encoding='utf-8') as f:
                    scene_config = json.load(f)

                scene_config["builtin"] = False
                scene_config["_source_file"] = scene_file.name
                self._user_scenes.append(scene_config)

            except (json.JSONDecodeError, IOError, OSError) as e:
                print(f"加载用户场景失败 {scene_file.name}: {e}")

        print(f"已加载 {len(self._user_scenes)} 个用户场景")


# 全局配置管理器实例
_config_manager: ConfigManager | None = None
_scene_config_manager: SceneConfigManager | None = None


def get_config_manager() -> ConfigManager:
    """获取全局配置管理器实例

    Returns:
        ConfigManager: 配置管理器实例
    """
    global _config_manager
    if _config_manager is None:
        _config_manager = ConfigManager()
    return _config_manager


def get_scene_config_manager() -> SceneConfigManager:
    """获取全局场景配置管理器实例

    Returns:
        SceneConfigManager: 场景配置管理器实例
    """
    global _scene_config_manager
    if _scene_config_manager is None:
        _scene_config_manager = SceneConfigManager()
    return _scene_config_manager


class SceneTypeManager:
    """场景类型管理器 - 从 scenes_data/ 目录加载场景配置和SVG模板"""

    SCENES_DATA_DIR = "scenes_data"
    SCENE_TYPES_FILE = "scene_types.json"

    def __init__(self) -> None:
        """初始化场景类型管理器"""
        self._scenes_data_dir: Path = self._get_scenes_data_dir()
        self._scene_types: list[dict[str, Any]] = []
        self._loaded: bool = False

    def _get_scenes_data_dir(self) -> Path:
        """获取 scenes_data 目录路径

        Returns:
            Path: scenes_data 目录的完整路径
        """
        base_path = get_base_path()
        return Path(base_path) / self.SCENES_DATA_DIR

    def _ensure_loaded(self) -> None:
        """确保场景数据已加载（延迟加载）"""
        if not self._loaded:
            self._load_scene_types()
            self._loaded = True

    def _load_scene_types(self) -> None:
        """从 scene_types.json 加载场景类型"""
        scene_types_file = self._scenes_data_dir / self.SCENE_TYPES_FILE

        if not scene_types_file.exists():
            logger.error(f"场景类型配置文件不存在: {scene_types_file}")
            self._scene_types = []
            return

        try:
            with open(scene_types_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            self._scene_types = data.get("scene_types", [])
            logger.info(f"已加载 {len(self._scene_types)} 个场景类型")
        except (json.JSONDecodeError, IOError, OSError) as e:
            logger.error(f"加载场景类型配置失败: {e}", exc_info=True)
            self._scene_types = []

    def get_all_scene_types(self) -> list[dict[str, Any]]:
        """获取所有场景类型配置

        Returns:
            list[dict[str, Any]]: 场景类型配置列表
        """
        self._ensure_loaded()
        return self._scene_types.copy()

    def get_scene_type_by_id(self, scene_id: str) -> dict[str, Any] | None:
        """根据ID获取场景类型配置

        Args:
            scene_id: 场景类型ID

        Returns:
            dict[str, Any] | None: 场景类型配置，如果不存在则返回None
        """
        self._ensure_loaded()
        for scene_type in self._scene_types:
            if scene_type.get("id") == scene_id:
                return scene_type.copy()
        return None

    def get_builtin_svg_path(self, scene_type: str) -> str | None:
        """获取内置SVG模板路径

        Args:
            scene_type: 场景类型ID（如 'ui', 'web'）

        Returns:
            str: SVG文件路径，如果不存在则返回None
        """
        svg_path = self._scenes_data_dir / scene_type / "default.svg"
        logger.debug(f"Checking SVG path: {svg_path}, exists: {svg_path.exists()}")
        if svg_path.exists():
            return str(svg_path)
        logger.warning(f"SVG file not found: {svg_path}")
        return None

    def get_layout_config(self, scene_type: str) -> dict[str, Any]:
        """加载场景的布局配置

        Args:
            scene_type: 场景类型ID

        Returns:
            dict: 布局配置字典
        """
        layout_file = self._scenes_data_dir / scene_type / "layout.json"

        if not layout_file.exists():
            return {}

        try:
            with open(layout_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError, OSError) as e:
            print(f"加载布局配置失败: {e}")
            return {}

    def get_all_templates(self, scene_type: str) -> list[dict[str, Any]]:
        """获取场景类型的所有模板（内置 + 用户模板）

        Args:
            scene_type: 场景类型ID

        Returns:
            list[dict[str, Any]]: 模板列表，每个模板包含 path, is_builtin 字段
        """
        templates = []

        # 内置模板 - 加载场景目录下所有svg文件
        scene_dir = self._scenes_data_dir / scene_type
        logger.debug(f"Looking for templates in: {scene_dir} (exists: {scene_dir.exists()})")
        if scene_dir.exists():
            # 获取所有svg文件，按文件名排序
            svg_files = sorted(scene_dir.glob("*.svg"))
            logger.debug(f"Found {len(svg_files)} SVG files")
            for svg_path in svg_files:
                templates.append({
                    "path": str(svg_path),
                    "is_builtin": True
                })

        # 用户模板
        config_manager = get_config_manager()
        user_templates = config_manager.get_scene_templates_by_type(scene_type)
        for template in user_templates:
            template_path = template.get("path", "")
            if template_path and Path(template_path).exists():
                templates.append({
                    "path": template_path,
                    "is_builtin": False
                })

        return templates


_scene_type_manager: SceneTypeManager | None = None


def get_scene_type_manager() -> SceneTypeManager:
    """获取全局场景类型管理器实例

    Returns:
        SceneTypeManager: 场景类型管理器实例
    """
    global _scene_type_manager
    if _scene_type_manager is None:
        _scene_type_manager = SceneTypeManager()
    return _scene_type_manager
