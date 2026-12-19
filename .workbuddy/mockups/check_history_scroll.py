"""离屏自检：观看历史横向滚动条（滚轮左右滚 + 滚动条不遮挡历史卡片）。"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = Path(tempfile.mkdtemp(prefix="mx_hist_scroll_"))
os.environ["APPDATA"] = str(tmp / "appdata")
os.makedirs(os.environ["APPDATA"], exist_ok=True)

from PySide6.QtCore import QEventLoop, QPoint, QPointF, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import watch as watch_mod  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.library_cards import CardsPage, HistoryChip  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv[:1])
theme.apply_theme(app, "dark")

store = watch_mod.WatchStore(tmp / "watch.json")
for i in range(10):
    store.record_episode(
        f"tv:work{i}",
        f"测试作品 {i + 1}",
        str(tmp / "videos" / f"{i + 1}.mp4"),
        f"第{i + 1:02d}话",
        position_ms=(i + 1) * 1000,
        duration_ms=100_000,
        when=1000.0 + i,
    )

page = CardsPage(watch=store)
page.resize(1100, 320)
page.show()


def pump(ms: int = 120) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


pump(180)
errors: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" :: {detail}" if detail else ""))
    if not ok:
        errors.append(name)


scroll = page.history_scroll
bar = scroll.horizontalScrollBar()
check("history chips rendered", page.history_count() == 10, str(page.history_count()))
check("horizontal overflow exists", bar.maximum() > 120, f"max={bar.maximum()}")
check(
    "scroll area reserves extra height for horizontal bar",
    scroll.height() > HistoryChip.HEIGHT + 2
    and scroll.viewport().height() >= HistoryChip.HEIGHT,
    f"scroll_h={scroll.height()} viewport_h={scroll.viewport().height()} bar_h={bar.height()} hint={bar.sizeHint().height()}",
)
bar_top = bar.mapTo(scroll, QPoint(0, 0)).y()
check(
    "scrollbar sits below chips inside history bar (no overlap)",
    bar_top >= scroll.viewport().geometry().bottom()
    and page._history_chips[0].geometry().bottom() <= scroll.viewport().height(),
    f"viewport_rect={scroll.viewport().geometry().getRect()} bar_top={bar_top} chip_h={page._history_chips[0].height()}",
)
page.grab().save(str(Path(__file__).resolve().parent / "history_scroll_dark.png"))


def send_wheel(target, *, angle=(0, 0), pixel=(0, 0)) -> None:
    local = QPointF(target.width() / 2.0, target.height() / 2.0)
    event = QWheelEvent(
        local,
        QPointF(target.mapToGlobal(local.toPoint())),
        QPoint(*pixel),
        QPoint(*angle),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.ScrollUpdate,
        False,
    )
    QApplication.sendEvent(target, event)


bar.setValue(0)
chip = page._history_chips[0]
send_wheel(chip, angle=(0, -120))
pump(40)
after_down = bar.value()
check(
    "mouse wheel down over a history chip scrolls right (horizontal)",
    after_down > 0 and scroll.verticalScrollBar().value() == 0,
    f"value={after_down}",
)
send_wheel(chip, angle=(0, 120))
pump(40)
check(
    "mouse wheel up scrolls back left",
    bar.value() < after_down,
    f"from {after_down} to {bar.value()}",
)
bar.setValue(0)
send_wheel(scroll.viewport(), pixel=(0, -30))
pump(40)
check(
    "trackpad vertical pixel delta maps to horizontal scroll",
    bar.value() == 30,
    f"value={bar.value()}",
)
bar.setValue(0)
send_wheel(chip, angle=(-120, 0))
pump(40)
check(
    "horizontal trackpad delta scrolls right",
    bar.value() > 0,
    f"value={bar.value()}",
)

# 窗口变宽后不再溢出：滚动区高度收回，不留下空白
page.resize(2600, 320)
pump(160)
check(
    "no overflow collapses scroll height back",
    bar.maximum() == 0 and scroll.height() == HistoryChip.HEIGHT + 2,
    f"max={bar.maximum()} h={scroll.height()}",
)
page.resize(1100, 320)
pump(160)
check(
    "overflow restored after narrowing",
    bar.maximum() > 0 and scroll.viewport().height() >= HistoryChip.HEIGHT,
    f"max={bar.maximum()} h={scroll.height()}",
)

# 少数历史（不溢出）：保持紧凑高度
small_store = watch_mod.WatchStore(tmp / "watch_small.json")
for i in range(2):
    small_store.record_episode(
        f"tv:s{i}", f"短历史 {i + 1}", str(tmp / "videos" / f"s{i}.mp4"), "正片"
    )
page._watch = small_store
page.refresh_history()
QTimer.singleShot(0, page._sync_history_height)
pump(140)
check(
    "two history chips use compact height without scrollbar",
    page.history_count() == 2
    and bar.maximum() == 0
    and scroll.height() == HistoryChip.HEIGHT + 2,
    f"count={page.history_count()} max={bar.maximum()} h={scroll.height()}",
)

print("FAILURES:", errors)
page.close()
pump(60)
raise SystemExit(1 if errors else 0)
