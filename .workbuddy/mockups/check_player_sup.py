"""离屏自检：内置播放器识别并显示外挂 .sup（PGS 图形字幕）以及切回关闭。"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = Path(tempfile.mkdtemp(prefix="mx_player_sup_"))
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


def sup_packet(pts_ms: int, seg_type: int, payload: bytes) -> bytes:
    pts = int(round(pts_ms * 90))
    return (
        b"PG"
        + pts.to_bytes(4, "big")
        + pts.to_bytes(4, "big")
        + bytes((seg_type,))
        + len(payload).to_bytes(2, "big")
        + payload
    )


def build_sup() -> bytes:
    def pcs(pts_ms: int, state: int, refs: list[tuple[int, int, int]]) -> bytes:
        payload = (
            (1920).to_bytes(2, "big")
            + (1080).to_bytes(2, "big")
            + bytes((0x10,))
            + (0).to_bytes(2, "big")
            + bytes((state, 0, 0, len(refs)))
        )
        for oid, x, y in refs:
            payload += (
                oid.to_bytes(2, "big") + b"\x00\x00" + x.to_bytes(2, "big") + y.to_bytes(2, "big")
            )
        return sup_packet(pts_ms, 0x16, payload)

    wds = sup_packet(
        1000, 0x17, b"\x01\x00" + (0).to_bytes(2, "big") * 2 + (1920).to_bytes(2, "big") + (1080).to_bytes(2, "big")
    )
    pds_payload = b"\x00\x00" + bytes((0, 16, 128, 128, 0)) + bytes((1, 235, 128, 128, 255))
    pds = sup_packet(1000, 0x14, pds_payload)
    rle = bytes((1,)) * 16
    ods_payload = (
        (1).to_bytes(2, "big")
        + b"\x00\xc0"
        + (len(rle) + 4).to_bytes(3, "big")
        + (4).to_bytes(2, "big")
        + (4).to_bytes(2, "big")
        + rle
    )
    ods = sup_packet(1000, 0x15, ods_payload)
    end1 = sup_packet(1000, 0x80, b"")
    clear = pcs(3000, 0x00, []) + sup_packet(3000, 0x80, b"")
    return pcs(1000, 0x80, [(1, 10, 20)]) + wds + pds + ods + end1 + clear


app = QApplication.instance() or QApplication(sys.argv[:1])
theme.apply_theme(app, "dark")
video = tmp / "[Group] Test [01].mkv"
video.write_bytes(build_video())
sup = tmp / "[Group] Test [01].extractmx.en.sup"
sup.write_bytes(build_sup())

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
check("open synthetic mkv", ok)
check(
    "external .sup discovered",
    view._sub_paths == [sup.resolve()],
    str(view._sub_paths),
)
check(
    "sup auto mounted with image cues",
    view._sub_choice == 1
    and view._track is not None
    and view._track.kind == "sup"
    and view._track.has_images
    and view._track.cue_count == 1,
    f"choice={view._sub_choice} track={view._track.kind if view._track else None}",
)
check(
    "status mentions SUP",
    "SUP" in view._sub_status_text and "已自动挂载" in view._sub_status_text,
    view._sub_status_text,
)
view._update_subtitle(1500)
overlay = view.video.overlay
check(
    "bitmap rendered on overlay at active time",
    overlay._image is not None
    and overlay._text == ""
    and overlay._image.width() == 4
    and overlay._image.height() == 4,
    f"image={overlay._image} text={overlay._text!r}",
)
check(
    "image box and video size retained for scaling",
    overlay._image_box == (10, 20, 4, 4) and overlay._image_video == (1920, 1080),
    f"{overlay._image_box} / {overlay._image_video}",
)
view._update_subtitle(3500)
check(
    "after cue end image cleared",
    overlay._image is None and overlay._text == "",
    f"image={overlay._image}",
)
view._update_subtitle(1500)
view.select_subtitle(0)
pump(80)
check(
    "closing subtitle clears image and track",
    view._track is None and overlay._image is None and overlay._text == "",
)
view.select_subtitle(1)
view._update_subtitle(1500)
check(
    "re-selecting sup restores image",
    view._track is not None and view._track.kind == "sup" and overlay._image is not None,
    f"track={view._track.kind if view._track else None} image={overlay._image}",
)

print("FAILURES:", errors)
view.close()
pump(80)
raise SystemExit(1 if errors else 0)
