"""分析中关闭：立即返回、隐藏窗口、丢弃结果、线程结束后才销毁

用可控阻塞 worker 替换 AnalysisWorker，离屏 Qt 下验证关闭时序：
不调用 wait()、不阻塞 UI、完成信号不回传、重复关闭幂等。
"""

import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import threading
import time
from typing import ClassVar

import numpy as np
import pytest
from PySide6.QtCore import QThread, QTimer, Signal

import ui.color_distribution_charts  # noqa: F401  先加载 ui 子模块，绕开 ui/dialogs 包初始化互引
from dialogs import color_distribution_dialog as module
from dialogs.color_distribution_dialog import ColorDistributionDialog
from utils import get_locale_manager


@pytest.fixture(autouse=True)
def _load_locale():
    """加载简体中文词条，测试结束后恢复原语言，避免污染其他测试"""
    manager = get_locale_manager()
    previous = manager.get_current_language()
    manager.load_language('HY_JT')
    yield
    manager.load_language(previous)


class _RecordingCache:
    """记录缓存写入的替身（关闭后不得写缓存）"""

    def __init__(self):
        self.stored: list[tuple[str, str]] = []

    def get(self, image_key: str, sampling_mode: str) -> dict | None:
        return None

    def set(self, image_key: str, result: dict, sampling_mode: str) -> None:
        self.stored.append((image_key, sampling_mode))


class _BlockingWorker(QThread):
    """可控阻塞线程：发出完成信号后仍不结束，便于验证关闭时序"""

    analysis_complete = Signal(object, object, str)
    instances: ClassVar[list['_BlockingWorker']] = []

    def __init__(self, img_array: np.ndarray, sample_step: int,
                 sampling_mode: str):
        super().__init__()
        self._img = img_array
        self._is_running = True
        self.started_event = threading.Event()
        self.release_event = threading.Event()
        _BlockingWorker.instances.append(self)

    def stop(self) -> None:
        self._is_running = False

    def run(self) -> None:
        self.started_event.set()
        self.release_event.wait(5)
        self.analysis_complete.emit('late-result', self._img, 'fast')


class _EmitThenWaitWorker(_BlockingWorker):
    """先发出真实结果、再等待释放（结果已回传但线程未结束的竞态）"""

    def run(self) -> None:
        self.started_event.set()
        self.analysis_complete.emit(
            module.analyze_color_distribution(self._img), self._img, 'fast')
        self.release_event.wait(5)


class _ImmediateWorker(_BlockingWorker):
    """发出真实结果后立即结束（正常完成路径）"""

    def run(self) -> None:
        self.started_event.set()
        self.analysis_complete.emit(
            module.analyze_color_distribution(self._img), self._img, 'fast')


def _open_dialog(qtbot, monkeypatch, worker_class, img_array=None,
                 image_key='img'):
    """替换 worker 与缓存后打开对话框，返回 (dialog, cache)"""
    cache = _RecordingCache()
    monkeypatch.setattr(module, 'AnalysisWorker', worker_class)
    monkeypatch.setattr(module, 'get_color_distribution_cache', lambda: cache)
    _BlockingWorker.instances.clear()
    if img_array is None:
        img_array = np.zeros((8, 8, 3), dtype=np.uint8)
    dialog = ColorDistributionDialog(img_array, image_key=image_key)
    qtbot.addWidget(dialog)
    dialog.show()
    return dialog, cache


@pytest.fixture
def blocking_dialog(qtbot, monkeypatch):
    """阻塞 worker 的对话框，测试结束时释放并等待线程收尾"""
    dialog, cache = _open_dialog(qtbot, monkeypatch, _BlockingWorker)
    worker = _BlockingWorker.instances[0]
    assert worker.started_event.wait(2.0)
    yield dialog, worker, cache
    worker.release_event.set()
    if dialog._worker is not None:
        qtbot.waitUntil(lambda: dialog._worker is None, timeout=3000)


def test_close_while_running_returns_immediately(qtbot, blocking_dialog):
    """分析中关闭：立即返回、窗口隐藏、线程继续、UI 事件仍可处理"""
    dialog, worker, cache = blocking_dialog
    start = time.perf_counter()
    accepted = dialog.close()
    elapsed = time.perf_counter() - start

    assert accepted is False
    assert elapsed < 0.2
    assert dialog.isHidden()
    assert dialog._close_pending is True
    assert worker.isRunning()
    assert dialog._worker is worker

    fired: list[bool] = []
    QTimer.singleShot(0, lambda: fired.append(True))
    qtbot.waitUntil(lambda: bool(fired), timeout=2000)

    worker.release_event.set()
    qtbot.waitUntil(lambda: dialog._worker is None, timeout=3000)
    assert cache.stored == []
    assert dialog._charts_widget.isHidden()
    assert dialog._stat_cards == []
    assert not dialog.isVisible()


def test_repeated_close_is_idempotent(qtbot, blocking_dialog):
    """重复关闭不重复断开信号、不抛异常，收尾仍只发生一次"""
    dialog, worker, _ = blocking_dialog
    assert dialog.close() is False
    assert dialog.close() is False
    assert dialog._close_pending is True
    assert worker.isRunning()

    worker.release_event.set()
    qtbot.waitUntil(lambda: dialog._worker is None, timeout=3000)
    assert dialog._close_pending is False
    assert dialog.close() is True


def test_pending_dialog_retained_until_thread_ends(qtbot, blocking_dialog):
    """关闭挂起期间由模块暂持引用：模态 exec() 提前返回后对象不被回收"""
    dialog, worker, _ = blocking_dialog
    assert dialog.close() is False
    assert dialog in module._PENDING_DIALOGS
    assert worker.isRunning()

    worker.release_event.set()
    qtbot.waitUntil(lambda: dialog._worker is None, timeout=3000)
    assert dialog not in module._PENDING_DIALOGS


def test_close_after_result_waits_for_thread_end(qtbot, monkeypatch):
    """完成竞态：结果已回传但线程未结束时关闭，等线程结束后才真正关闭"""
    dialog, cache = _open_dialog(qtbot, monkeypatch, _EmitThenWaitWorker)
    worker = _BlockingWorker.instances[0]
    assert worker.started_event.wait(2.0)
    qtbot.waitUntil(lambda: dialog._groups_chart._view is not None, timeout=3000)
    assert worker.isRunning()

    assert dialog.close() is False
    assert dialog.isHidden()
    assert dialog._close_pending is True

    worker.release_event.set()
    qtbot.waitUntil(lambda: dialog._worker is None, timeout=3000)
    assert cache.stored == [('img', 'fast')]
    assert not dialog.isVisible()


def test_normal_completion_keeps_dialog_open(qtbot, monkeypatch):
    """正常完成路径不变：结果渲染、线程释放、窗口保持打开"""
    dialog, cache = _open_dialog(qtbot, monkeypatch, _ImmediateWorker)
    qtbot.waitUntil(lambda: dialog._worker is None, timeout=3000)
    assert dialog._close_pending is False
    assert dialog._groups_chart._view is not None
    assert not dialog._charts_widget.isHidden()
    assert cache.stored == [('img', 'fast')]
    assert not dialog.isHidden()
    assert dialog not in module._PENDING_DIALOGS
    assert dialog.close() is True


def test_close_without_worker_uses_base_path(qtbot, monkeypatch):
    """没有运行线程时 close 直接走基类，不进入挂起路径"""
    dialog, _ = _open_dialog(qtbot, monkeypatch, _ImmediateWorker,
                             image_key=None)
    qtbot.waitUntil(lambda: dialog._worker is None, timeout=3000)
    assert dialog.close() is True
    assert dialog._close_pending is False
