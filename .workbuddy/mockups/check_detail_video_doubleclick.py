"""离屏自检：动漫仓库作品详情页双击视频文件直接播放。"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from check_detail_actions import make_fixture  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402


def pump(ms: int = 120) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def row_y(resource_list, idx: int) -> int:
    y = 0
    for pos, entry in enumerate(resource_list._entries):
        if pos == idx:
            break
        y += resource_list.HEADER_H if entry[0] == "header" else resource_list.ROW_H
    return y + resource_list.ROW_H // 2


tmp, index_path, show_video, movie_video = make_fixture()
app = QApplication(sys.argv[:1])
theme.apply_theme(app, "dark")
window = MainWindow()
window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
window.resize(1440, 900)
window.show()
pump(260)
errors: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" :: {detail}" if detail else ""))
    if not ok:
        errors.append(name)


window._on_tool("warehouse")
pump(220)
window._on_warehouse_work_selected("tv:测试番")
pump(320)
panel = window.detail_panel
rl = panel.resource_list
check("detail panel shown with resources", panel.isVisible() and rl.has_entries())
video_idx = next(
    (idx for idx, path in rl._playable.items() if Path(path) == show_video),
    -1,
)
check("video row is playable", video_idx >= 0, str(rl._playable))
row_tip = rl._entries[video_idx][4] if video_idx >= 0 else ""
check("video tooltip mentions double click", "双击" in row_tip and "播放" in row_tip, row_tip)

# 悬停视频行 → 手型光标；双击组头不播放
if video_idx >= 0:
    move_point = QPoint(20, row_y(rl, video_idx))
    move_event = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(move_point),
        QPointF(rl.mapToGlobal(move_point)),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    rl.mouseMoveEvent(move_event)
    check(
        "hover video row shows pointing cursor",
        rl._hover == video_idx
        and rl.cursor().shape() == Qt.CursorShape.PointingHandCursor,
        f"hover={rl._hover} cursor={rl.cursor().shape()}",
    )

players_before = len(window._players)
QTest.mouseDClick(rl, Qt.MouseButton.LeftButton, pos=QPoint(rl.width() // 2, 10))
pump(160)
check(
    "double click group header does not open player",
    len(window._players) == players_before,
    str(len(window._players)),
)

# 双击视频行 → 新建播放标签并打开该视频
QTest.mouseDClick(
    rl,
    Qt.MouseButton.LeftButton,
    pos=QPoint(rl.width() // 2, row_y(rl, video_idx)),
)
pump(420)
check("double click video opens a player", len(window._players) == players_before + 1)
view = window._players.get(window._active_player_id)
check(
    "player opens the clicked video",
    view is not None
    and view._video_path is not None
    and Path(view._video_path) == show_video
    and window.stack.currentWidget() is view,
    None if view is None else str(view._video_path),
)
check("detail panel hides after playback starts", not panel.isVisible())
check("topbar tab added", window.topbar.tabs.count() == 1, str(window.topbar.tabs.count()))

# 双击剧场版作品里的视频文件 -> 打开对应剧场版
window._on_tool("warehouse")
pump(220)
window._on_warehouse_work_selected("movie:剧场版测试")
pump(320)
rl = panel.resource_list
movie_idx = next(
    (idx for idx, path in rl._playable.items() if Path(path) == movie_video),
    -1,
)
check("movie video row playable", movie_idx >= 0, str(rl._playable))
QTest.mouseDClick(
    rl,
    Qt.MouseButton.LeftButton,
    pos=QPoint(rl.width() // 2, row_y(rl, movie_idx)),
)
pump(420)
view2 = window._players.get(window._active_player_id)
check(
    "double click movie video opens movie in new tab",
    len(window._players) == players_before + 2
    and view2 is not None
    and Path(view2._video_path) == movie_video,
    None if view2 is None else str(view2._video_path),
)

# 视频文件不存在时给出提示且不新建标签
window._on_tool("warehouse")
pump(160)
window._on_warehouse_work_selected("tv:测试番")
pump(280)
players_now = len(window._players)
window._play_warehouse_video("tv:测试番", str(tmp / "missing.mp4"))
pump(120)
console_text = window.console.output.toPlainText()
check(
    "missing video reports error without opening player",
    len(window._players) == players_now
    and "视频文件不存在" in console_text
    and "重新构建索引" in console_text,
)

print("FAILURES:", errors)
for player in list(window._players.values()):
    player.shutdown()
window.close()
pump(80)
shutil.rmtree(tmp, ignore_errors=True)
raise SystemExit(1 if errors else 0)
