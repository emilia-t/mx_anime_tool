"""轻量后台任务：把会阻塞界面的活（扫大目录、等模型返回）挪出 UI 线程。

Qt 的信号跨线程是安全的（自动排队回主线程），所以这里只开一个
标准库线程，不引入 QThread 的额外生命周期管理。
"""

from __future__ import annotations

import threading
from typing import Callable

from PySide6.QtCore import QObject, Signal


class Task(QObject):
    finished = Signal(object)
    failed = Signal(str)
    progress = Signal(object)

    def __init__(self, fn: Callable[[], object] | None = None) -> None:
        super().__init__()
        self._fn = fn

    def set_fn(self, fn: Callable[[], object]) -> None:
        self._fn = fn

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        try:
            value = self._fn()
        except Exception as exc:  # noqa: BLE001 - 异常必须回到界面，不能吞掉
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        self.finished.emit(value)

    def report(self, message: str) -> None:
        """后台线程里调用：把进度文字发回界面线程。"""
        self.progress.emit(message)
