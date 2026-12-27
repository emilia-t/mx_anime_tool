"""内置播放器读取 MKV 章节（Chapters）测试：解析、进度条刻度、章节菜单与跳转。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import bookmarks as bm_mod  # noqa: E402
from minxi.core import config as config_mod  # noqa: E402
from minxi.core import mkv  # noqa: E402
from minxi.gui.console import ConsoleWidget  # noqa: E402
from minxi.gui.player_view import (  # noqa: E402
    BookmarkTooltip,
    PlayerSeekBar,
    PlayerView,
)
from tests.fixture_mkv import (  # noqa: E402
    ID_CLUSTER,
    ID_EBML_HEADER,
    ID_SEGMENT,
    ID_TRACKS,
    elem,
    text,
    track_entry,
    uint,
    unknown_elem,
)

_APP: QApplication | None = None


def _app() -> QApplication:
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


# ---- 测试用最小 Matroska 章节结构（ID 全部按 EBML 规范） ----

ID_SEEK_HEAD = b"\x11\x4d\x9b\x74"
ID_SEEK = b"\x4d\xbb"
ID_SEEK_ID = b"\x53\xab"
ID_SEEK_POSITION = b"\x53\xac"
ID_CHAPTERS = b"\x10\x43\xa7\x70"
ID_EDITION_ENTRY = b"\x45\xb9"
ID_EDITION_UID = b"\x45\xbc"
ID_EDITION_FLAG_DEFAULT = b"\x45\xdb"
ID_EDITION_FLAG_HIDDEN = b"\x45\xbd"
ID_CHAPTER_ATOM = b"\xb6"
ID_CHAPTER_UID = b"\x73\xc4"
ID_CHAPTER_TIME_START = b"\x91"
ID_CHAPTER_TIME_END = b"\x92"
ID_CHAPTER_FLAG_HIDDEN = b"\x98"
ID_CHAPTER_FLAG_ENABLED = b"\x45\x98"
ID_CHAPTER_DISPLAY = b"\x80"
ID_CHAP_STRING = b"\x85"
ID_CHAP_LANGUAGE = b"\x43\x7c"


def chapter_atom(
    title: str,
    start_ms: int,
    *,
    lang: str = "eng",
    uid: int = 1,
    hidden: bool = False,
    enabled: bool = True,
    end_ms: int | None = None,
    displays: tuple[tuple[str, str], ...] = (),
    children: tuple[bytes, ...] = (),
) -> bytes:
    payload = elem(ID_CHAPTER_UID, uint(uid))
    payload += elem(ID_CHAPTER_TIME_START, uint(int(start_ms) * 1_000_000))
    if end_ms is not None:
        payload += elem(ID_CHAPTER_TIME_END, uint(int(end_ms) * 1_000_000))
    if hidden:
        payload += elem(ID_CHAPTER_FLAG_HIDDEN, uint(1))
    if not enabled:
        payload += elem(ID_CHAPTER_FLAG_ENABLED, uint(0))
    for text_value, language in ((title, lang),) + tuple(displays):
        if not text_value and not language:
            continue
        display = b""
        if text_value:
            display += elem(ID_CHAP_STRING, text(text_value))
        if language:
            display += elem(ID_CHAP_LANGUAGE, text(language))
        payload += elem(ID_CHAPTER_DISPLAY, display)
    payload += b"".join(children)
    return elem(ID_CHAPTER_ATOM, payload)


def edition(
    atoms: tuple[bytes, ...],
    *,
    default: bool = False,
    hidden: bool = False,
    uid: int = 1,
) -> bytes:
    payload = elem(ID_EDITION_UID, uint(uid))
    payload += elem(ID_EDITION_FLAG_DEFAULT, uint(1 if default else 0))
    payload += elem(ID_EDITION_FLAG_HIDDEN, uint(1 if hidden else 0))
    payload += b"".join(atoms)
    return elem(ID_EDITION_ENTRY, payload)


def chapters_block(editions: tuple[bytes, ...]) -> bytes:
    return elem(ID_CHAPTERS, b"".join(editions))


SAMPLE_CHAPTERS = (
    ("Avant", 0),
    ("Opening", 45_712),
    ("A Part", 138_138),
    ("B Part", 646_646),
    ("Ending", 1_349_348),
    ("Trailer", 1_456_455),
)


def sample_chapters_blob() -> bytes:
    atoms = tuple(
        chapter_atom(title, start_ms, uid=index + 1)
        for index, (title, start_ms) in enumerate(SAMPLE_CHAPTERS)
    )
    return chapters_block((edition(atoms, default=True),))


def build_mkv_with_chapters(
    chapters_payload: bytes = b"",
    *,
    placement: str = "before",
    seek_head: bool = False,
    unknown_cluster: bool = False,
    unknown_segment: bool = True,
) -> bytes:
    """拼一个带章节的测试 MKV，可控制章节位置、SeekHead 与未知长度 Cluster。"""
    header = elem(ID_EBML_HEADER, elem(b"\x42\x82", text("matroska")))
    tracks = elem(
        ID_TRACKS,
        track_entry(1, 1, codec="V_MPEG4/ISO/HEVC", default=True),
    )
    cluster_body = b"\x00" * 2048
    cluster = (
        unknown_elem(ID_CLUSTER, cluster_body)
        if unknown_cluster
        else elem(ID_CLUSTER, cluster_body)
    )
    if seek_head:
        def seek_at(position: int) -> bytes:
            seek = elem(
                ID_SEEK,
                elem(ID_SEEK_ID, ID_CHAPTERS)
                + elem(ID_SEEK_POSITION, position.to_bytes(4, "big")),
            )
            return elem(ID_SEEK_HEAD, seek)

        head = seek_at(0)
        rel = len(head) + len(tracks) + len(cluster)
        rebuilt = seek_at(rel)
        if len(rebuilt) != len(head):
            raise AssertionError("SeekHead 长度应保持固定")
        body = rebuilt + tracks + cluster + chapters_payload
    elif placement == "before":
        body = tracks + chapters_payload + cluster
    else:
        body = tracks + cluster + chapters_payload
    segment = (
        unknown_elem(ID_SEGMENT, body)
        if unknown_segment
        else elem(ID_SEGMENT, body)
    )
    return header + segment


class ChapterParseTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def write(self, name: str, data: bytes) -> Path:
        path = self.root / name
        path.write_bytes(data)
        return path

    def test_reads_nanosecond_times_titles_and_languages(self) -> None:
        path = self.write("chapters.mkv", build_mkv_with_chapters(sample_chapters_blob()))
        chapters = mkv.read_chapters(path)
        self.assertEqual([c.start_ms for c in chapters], [ms for _t, ms in SAMPLE_CHAPTERS])
        self.assertEqual([c.title for c in chapters], [t for t, _ms in SAMPLE_CHAPTERS])
        self.assertEqual([c.clock() for c in chapters][:3], ["00:00", "00:45", "02:18"])
        self.assertEqual(chapters[5].clock(), "24:16")
        self.assertTrue(all(c.language == "eng" for c in chapters))
        self.assertTrue(all(c.level == 0 for c in chapters))
        self.assertEqual([c.uid for c in chapters], [1, 2, 3, 4, 5, 6])
        self.assertEqual(chapters[1].end_ms, None)

    def test_chapters_after_unknown_size_cluster_found_via_seek_head(self) -> None:
        data = build_mkv_with_chapters(
            sample_chapters_blob(), seek_head=True, unknown_cluster=True
        )
        chapters = mkv.read_chapters(self.write("seek.mkv", data))
        self.assertEqual([c.title for c in chapters], [t for t, _ in SAMPLE_CHAPTERS])

    def test_chapters_after_known_size_cluster_found_by_linear_scan(self) -> None:
        data = build_mkv_with_chapters(
            sample_chapters_blob(), placement="after", unknown_cluster=False
        )
        chapters = mkv.read_chapters(self.write("after.mkv", data))
        self.assertEqual(len(chapters), 6)
        self.assertEqual(chapters[2].title, "A Part")

    def test_default_edition_preferred_hidden_and_nested_atoms(self) -> None:
        first = edition((chapter_atom("Intro", 0, uid=1),), default=False, uid=10)
        nested_child = chapter_atom("Part 1", 60_000, uid=4, children=())
        hidden_child = chapter_atom("秘密结局", 200_000, uid=5, hidden=True)
        disabled = chapter_atom("禁用章节", 210_000, uid=6, enabled=False)
        second = edition(
            (
                chapter_atom("正片", 10_000, uid=2, children=(nested_child,)),
                chapter_atom("花絮", 120_000, uid=3, hidden=True, children=(hidden_child,)),
                disabled,
                chapter_atom("预告", 300_000, uid=7),
            ),
            default=True,
            uid=20,
        )
        blob = chapters_block((first, second))
        chapters = mkv.read_chapters(self.write("editions.mkv", build_mkv_with_chapters(blob)))
        self.assertEqual([c.title for c in chapters], ["正片", "Part 1", "预告"])
        self.assertEqual([c.level for c in chapters], [0, 1, 0])
        self.assertEqual(chapters[0].start_ms, 10_000)

    def test_multiple_displays_prefer_chinese_title(self) -> None:
        atom = chapter_atom(
            "Opening",
            45_712,
            lang="eng",
            displays=(("片头曲", "chi"),),
        )
        blob = chapters_block((edition((atom,), default=True),))
        chapters = mkv.read_chapters(self.write("displays.mkv", build_mkv_with_chapters(blob)))
        self.assertEqual(len(chapters), 1)
        self.assertEqual(chapters[0].title, "片头曲")
        self.assertEqual(chapters[0].language, "chi")

    def test_no_chapters_and_bad_files_return_empty(self) -> None:
        plain = self.write("plain.mkv", build_mkv_with_chapters(b""))
        self.assertEqual(mkv.read_chapters(plain), [])
        self.assertEqual(mkv.read_chapters(self.write("not.mkv", b"not matroska")), [])
        self.assertEqual(mkv.read_chapters(self.root / "missing.mkv"), [])

    def test_unknown_size_cluster_without_seek_head_returns_empty(self) -> None:
        data = build_mkv_with_chapters(
            sample_chapters_blob(), placement="after", unknown_cluster=True
        )
        self.assertEqual(mkv.read_chapters(self.write("noclue.mkv", data)), [])

    def test_file_with_chapters_still_reads_tracks(self) -> None:
        path = self.write("both.mkv", build_mkv_with_chapters(sample_chapters_blob()))
        info = mkv.read_info(path)
        self.assertTrue(info.ok, info.error)
        self.assertTrue(info.videos)
        self.assertEqual(len(mkv.read_chapters(path)), 6)


class SeekBarChapterTest(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self.bar = PlayerSeekBar()
        self.bar.resize(500, 30)
        self.bar.setRange(0, 100_000)
        self.bar.setValue(0)
        self.chapters = [
            {"position_ms": 0, "title": "Avant", "clock_text": "00:00"},
            {"position_ms": 30_000, "title": "Opening", "clock_text": "00:30"},
            {"position_ms": 65_000, "title": "A Part", "clock_text": "01:05"},
        ]
        self.bar.set_chapters(self.chapters)

    def test_ticks_are_painted_below_track_in_white(self) -> None:
        self.assertEqual(len(self.bar.chapters()), 3)
        x = round(self.bar.marker_x(65_000))
        image = self.bar.grab().toImage()
        # 章节刻度在轨道下方：小圆点为白色（R/G/B 接近且明显高于深色底）
        colors = [
            QColor(image.pixel(xx, yy))
            for xx in range(x - 2, x + 3)
            for yy in (25, 26, 27)
        ]
        self.assertTrue(
            any(
                color.red() > 190
                and color.green() > 190
                and color.blue() > 190
                and max(color.red(), color.green(), color.blue())
                - min(color.red(), color.green(), color.blue())
                <= 12
                for color in colors
            ),
            [color.name() for color in colors],
        )

    def test_hover_chapter_signal_and_clear(self) -> None:
        x = self.bar.marker_x(30_000)
        seen: list[tuple] = []
        self.bar.chapter_hovered.connect(lambda item, px: seen.append((item, px)))
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(x, 20.0),
            QPointF(x, 20.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.bar.mouseMoveEvent(move)
        self.assertEqual(self.bar.hover_chapter["title"], "Opening")
        self.assertEqual(seen[-1][0]["title"], "Opening")

        # 移开刻度：清空章节悬浮并通知上层收起详情
        away = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(x - 40, 18.0),
            QPointF(x - 40, 18.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.bar.mouseMoveEvent(away)
        self.assertIsNone(self.bar.hover_chapter)
        self.assertIsNone(seen[-1][0])

        # 重新悬浮后清空章节列表：悬浮状态也应清除
        self.bar.mouseMoveEvent(move)
        self.bar.set_chapters([])
        self.assertIsNone(self.bar.hover_chapter)
        self.assertIsNone(seen[-1][0])

    def test_bookmark_hover_takes_priority_over_chapter_tick(self) -> None:
        self.bar.set_bookmarks(
            [{"id": "b1", "position_ms": 30_000, "primary_color": "#FF6B35"}]
        )
        x = self.bar.marker_x(30_000)
        self.bar._hover_x = x
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(x, 20.0),
            QPointF(x, 20.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.bar.mouseMoveEvent(move)
        self.assertIsNotNone(self.bar.hover_bookmark)
        self.assertIsNone(self.bar.hover_chapter)

    def test_chapter_tooltip_shows_title_and_time(self) -> None:
        tip = BookmarkTooltip()
        tip.set_chapter(self.chapters[1])
        self.assertIn("Opening", tip.meta_label.text())
        self.assertIn("00:30", tip.meta_label.text())
        self.assertTrue(tip.tags_label.isHidden())
        self.assertTrue(tip.note_label.isHidden())

        tip.set_bookmark(
            {
                "id": "b1",
                "position_ms": 30_000,
                "anime": "天使的心跳",
                "episode": "第04话",
                "tag_items": [{"name": "名场面", "color": "#FF6B35", "ink": "#FFFFFF"}],
                "note": "测试备注",
            }
        )
        self.assertFalse(tip.tags_label.isHidden())
        self.assertFalse(tip.note_label.isHidden())
        self.assertIn("名场面", tip.tags_label.text())


class PlayerChapterIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.cfg = config_mod.Config()
        self.store = bm_mod.BookmarkStore(self.root / "bookmarks.json", cfg=self.cfg)
        self.console = ConsoleWidget()
        self.video = self.root / "ep04.mkv"
        self.video.write_bytes(build_mkv_with_chapters(sample_chapters_blob()))
        self.view = PlayerView(self.console, self.cfg, bookmarks=self.store)
        if self.view.player is None:
            self.addCleanup(self.view.shutdown)
            self.skipTest("当前环境缺少 QtMultimedia")
        self.addCleanup(self.view.shutdown)
        self.pos = 0
        for name in ("stop", "setSource", "play", "setPlaybackRate"):
            patcher = patch.object(self.view.player, name, lambda *args, **kwargs: 0)
            patcher.start()
            self.addCleanup(patcher.stop)
        pos_patcher = patch.object(self.view.player, "position", side_effect=lambda: self.pos)
        pos_patcher.start()
        self.addCleanup(pos_patcher.stop)
        set_patcher = patch.object(self.view.player, "setPosition", side_effect=self._record_pos)
        set_patcher.start()
        self.addCleanup(set_patcher.stop)
        sub_patcher = patch.object(self.view, "_start_subtitle_load", lambda *args, **kwargs: None)
        sub_patcher.start()
        self.addCleanup(sub_patcher.stop)

        self.assertTrue(self.view._load_video(self.video))
        self.view._duration_ms = 1_481_480
        self.view.seek_slider.setRange(0, 1_481_480)
        self.view._set_play_state("paused")

    def _record_pos(self, target: int) -> None:
        self.pos = max(0, int(target))

    def test_load_reads_chapters_marks_seekbar_and_enables_button(self) -> None:
        self.assertEqual(
            [c.title for c in self.view._chapters],
            [title for title, _ms in SAMPLE_CHAPTERS],
        )
        ticks = self.view.seek_slider.chapters()
        self.assertEqual(len(ticks), 6)
        self.assertEqual(ticks[1]["position_ms"], 45_712)
        self.assertEqual(ticks[2]["clock_text"], "02:18")
        self.assertGreater(self.view.seek_slider.marker_x(ticks[2]["position_ms"]) or 0, 0)
        self.assertTrue(self.view.chapter_btn.isEnabled())
        self.assertIn("共 6 章", self.view.chapter_btn.toolTip())
        lines = [text for text, _level in self.console._lines]
        self.assertTrue(any("已读取内置章节：共 6 章" in line for line in lines))

    def test_menu_lists_chapters_highlights_current_and_jumps(self) -> None:
        self.pos = 500_000
        self.view.seek_slider.setValue(500_000)
        self.view.chapter_btn.click()
        _app().processEvents()
        self.assertFalse(self.view.chapter_menu.isHidden())
        self.assertEqual(self.view._popup_kind, "chapter")
        self.assertEqual(
            self.view.chapter_menu.item_labels(),
            [
                "00:00  Avant",
                "00:45  Opening",
                "02:18  A Part",
                "10:46  B Part",
                "22:29  Ending",
                "24:16  Trailer",
            ],
        )
        self.assertEqual(self.view.chapter_menu._current, 2)  # 500s 属于 A Part

        self.view._on_chapter_menu_chosen(1)
        _app().processEvents()
        self.assertEqual(self.pos, 45_712)
        self.assertEqual(self.view.seek_slider.value(), 45_712)
        self.assertEqual(self.view.time_label.text(), "00:45 / 24:41")
        self.assertEqual(self.view._popup_kind, "")
        self.assertTrue(self.view.chapter_menu.isHidden())
        lines = [text for text, _level in self.console._lines]
        self.assertTrue(any("跳到章节：00:45 Opening" in line for line in lines))

    def test_hover_chapter_tick_shows_chapter_tooltip(self) -> None:
        self.view.resize(1100, 680)
        self.view.show()
        _app().processEvents()
        item = self.view.seek_slider.chapters()[1]
        x = self.view.seek_slider.marker_x(item["position_ms"])
        self.view.seek_slider._set_hover_chapter(item, x)
        _app().processEvents()
        self.assertFalse(self.view.bookmark_tip.isHidden())
        self.assertIn("Opening", self.view.bookmark_tip.meta_label.text())
        self.assertIn("00:45", self.view.bookmark_tip.meta_label.text())
        self.assertTrue(self.view.bookmark_tip.tags_label.isHidden())

        self.view.seek_slider._set_hover_chapter(None)
        _app().processEvents()
        self.assertTrue(self.view.bookmark_tip.isHidden())

    def test_video_without_chapters_clears_ticks_and_disables_button(self) -> None:
        plain = self.root / "plain.mkv"
        plain.write_bytes(build_mkv_with_chapters(b""))
        # 先把当前进度条滚到一个章节刻度的悬浮状态，再切到无章节视频
        self.view.seek_slider.setValue(45_712)
        item = self.view.seek_slider.chapters()[1]
        self.view.seek_slider._set_hover_chapter(item, self.view.seek_slider.marker_x(45_712))

        self.assertTrue(self.view._load_video(plain))
        self.view._set_play_state("paused")
        self.assertEqual(self.view._chapters, [])
        self.assertEqual(self.view.seek_slider.chapters(), [])
        self.assertIsNone(self.view.seek_slider.hover_chapter)
        self.assertFalse(self.view.chapter_btn.isEnabled())
        self.assertIn("没有内置章节", self.view.chapter_btn.toolTip())

    def test_jump_to_chapter_ignored_when_loading(self) -> None:
        self.view._set_play_state("loading")
        self.assertFalse(self.view.jump_to_chapter(1))
        self.assertEqual(self.pos, 0)


if __name__ == "__main__":
    unittest.main()
