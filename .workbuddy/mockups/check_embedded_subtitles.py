"""离屏自检：内置播放器挂载并切换 MKV 内嵌文本字幕（ASS / SRT）。"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = Path(tempfile.mkdtemp(prefix="mx_embed_subs_"))
os.environ["APPDATA"] = str(tmp / "appdata")
os.environ["MINXI_CONFIG"] = str(tmp / "config.json")
os.makedirs(os.environ["APPDATA"], exist_ok=True)

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import config as config_mod  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.console import ConsoleWidget  # noqa: E402
from minxi.gui.player_view import PlayerView  # noqa: E402
from tests.test_embed import build_video  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv[:1])
theme.apply_theme(app, "dark")
video = tmp / "[Group] Test [01][ASSx2].mkv"
video.write_bytes(build_video())

view = PlayerView(ConsoleWidget(), config_mod.Config.load())
view.resize(1000, 650)
view.show()


def pump(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


pump(100)
errors: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" :: {detail}" if detail else ""))
    if not ok:
        errors.append(name)


ok = view.open_video(video)
pump(150)
check("open synthetic mkv", ok and view._video_path == video.resolve())
check(
    "embedded tracks discovered and sorted",
    [(t.display_name, t.track_number, t.kind) for t in view._embedded_tracks]
    == [
        ("内嵌 #3 SC", 3, "ass"),
        ("内嵌 #5 简体", 5, "srt"),
        ("内嵌 #4 TC", 4, "ass"),
    ],
    str([(t.display_name, t.track_number) for t in view._embedded_tracks]),
)
check("PGS kept as unsupported error", len(view._embedded_errors) == 1 and "PGS" in view._embedded_errors[0].error,
      str([e.error for e in view._embedded_errors]))
check(
    "external subtitles list untouched",
    view._sub_paths == [],
    str(view._sub_paths),
)
check(
    "auto mounts first embedded track",
    view._sub_choice == 1
    and view._track is not None
    and view._track.embedded
    and view._track.track_number == 3,
    f"choice={view._sub_choice} track={view._track.display_name if view._track else None}",
)
check(
    "status text mentions embedded",
    "已自动挂载：内嵌 #3 SC" in view._sub_status_text and "ASS" in view._sub_status_text,
    view._sub_status_text,
)
check(
    "subtitle button tooltip shows embedded",
    "当前字幕：内嵌 #3 SC" in view.subtitle_btn.toolTip(),
    view.subtitle_btn.toolTip(),
)
# 位置 1600ms：第一句（1500-2700），\\an8 覆盖标签已去掉
view._seek_to(1600)
pump(80)
check("renders embedded ASS cue at 1.6s", view.video.overlay._text == "你好，世界", repr(view.video.overlay._text))
view._seek_to(3600)
pump(80)
check("renders second ASS cue with comma", view.video.overlay._text == "第二句,带逗号", repr(view.video.overlay._text))
view._seek_to(6200)
pump(80)
check("positioned karaoke merged into one row", view.video.overlay._text == "歌词", repr(view.video.overlay._text))

# 菜单
view.subtitle_btn.click()
pump(100)
menu = view.sub_menu
labels = menu.item_labels()
check(
    "subtitle menu lists external + embedded",
    menu.isVisible()
    and labels == ["关闭字幕", "内嵌 #3 SC", "内嵌 #5 简体", "内嵌 #4 TC"],
    str(labels),
)
check("current checked in menu", bool(menu._buttons[1].property("current")))
# 切到第 3 项（内嵌 SRT）
view.select_subtitle(2)
pump(80)
check(
    "switch to embedded SRT track",
    view._track is not None and view._track.kind == "srt" and view._track.track_number == 5,
    view._sub_status_text,
)
view._seek_to(2000)
pump(80)
check("renders embedded SRT cue", view.video.overlay._text == "内嵌 SRT 字幕", repr(view.video.overlay._text))
view.select_subtitle(3)
pump(80)
view._seek_to(1600)
pump(80)
check(
    "switch to traditional track",
    view._track is not None and view._track.track_number == 4
    and view.video.overlay._text == "你好，世界",
    f"{view._sub_status_text} overlay={view.video.overlay._text!r}",
)
# 关闭 / 重开
view.select_subtitle(0)
pump(60)
check("close subtitle clears overlay", view._track is None and view.video.overlay._text == "" and "字幕已关闭" in view._sub_status_text)
view.select_subtitle(2)
pump(60)
check("reopen embedded subtitle", view._track is not None and view._track.track_number == 5)

print("FAILURES:", errors)
view.close()
pump(60)
raise SystemExit(1 if errors else 0)
