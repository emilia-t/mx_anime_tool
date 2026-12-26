"""书签功能界面测试（offscreen）：播放器刻度 / 快捷键 / 弹窗，书签管理页分组与增删改查。"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QSize, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from minxi import app as app_mod  # noqa: E402
from minxi.cli import main as cli  # noqa: E402
from minxi.core import bookmarks as bm_mod  # noqa: E402
from minxi.core import config as config_mod  # noqa: E402
from minxi.gui import player_view  # noqa: E402
from minxi.gui.bookmark_dialog import (  # noqa: E402
    BookmarkEditDialog,
    GroupManagerDialog,
    GroupNameDialog,
    TagCreateDialog,
    TagGroupMoveDialog,
    TagGroupNameDialog,
    TagPaletteDialog,
    TagPicker,
)
from minxi.gui.bookmark_view import BookmarkRow, BookmarkView  # noqa: E402
from minxi.gui.console import ConsoleWidget  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402
from minxi.gui.player_view import BookmarkTooltip, PlayerSeekBar, PlayerView  # noqa: E402

_APP: QApplication | None = None


def _app() -> QApplication:
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = config_mod.Config()
        self.store = bm_mod.BookmarkStore(self.root / "bookmarks.json", cfg=self.cfg)
        self.console = ConsoleWidget()
        self.addCleanup(self._tmp.cleanup)


class TestCleanupRemoved(unittest.TestCase):
    def test_tool_registry_and_modules_removed(self) -> None:
        keys = [spec.key for spec in app_mod.TOOLS]
        self.assertNotIn("cleanup", keys)
        self.assertIn("bookmarks", keys)
        self.assertIsNone(app_mod.find("cleanup"))
        bookmarks_spec = app_mod.find("bookmarks")
        self.assertEqual(bookmarks_spec.name, "书签管理")
        import importlib.util

        self.assertIsNone(importlib.util.find_spec("minxi.core.cleanup"))
        self.assertIsNone(importlib.util.find_spec("minxi.gui.cleanup_view"))

    def test_cli_has_no_cleanup_command(self) -> None:
        parser = cli.build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["cleanup", "scan", "."])
        help_text = parser.format_help()
        self.assertNotIn("cleanup", help_text)
        self.assertNotIn("文件批量删除", help_text)

    def test_config_has_no_cleanup_fields(self) -> None:
        cfg = config_mod.Config()
        for name in ("cleanup_dir", "cleanup_recursive", "cleanup_sort"):
            self.assertFalse(hasattr(cfg, name), name)
        self.assertTrue(hasattr(cfg, "bookmark_tag_colors"))
        self.assertEqual(cfg.bookmark_tag_colors, {})


class TestSeekBarBookmarks(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.bar = PlayerSeekBar()
        self.bar.resize(500, 30)
        self.bar.setRange(0, 100_000)
        self.bar.setValue(20_000)
        self.store.add_bookmark("v.mkv", 50_000, ["高燃战斗", "名场面"], "高潮")
        self.store.add_bookmark("v.mkv", 25_000, ["神作画"], "作画")
        self.items = self.store.bookmarks_for_video("v.mkv")
        self.bar.set_bookmarks(self.items)

    def test_marker_positions_and_hover_signal(self) -> None:
        self.assertEqual(self.bar.bookmarks()[0]["position_ms"], 25_000)
        x1 = self.bar.marker_x(25_000)
        x2 = self.bar.marker_x(50_000)
        self.assertIsNotNone(x1)
        self.assertIsNotNone(x2)
        self.assertLess(x1, x2)

        seen: list[tuple] = []
        self.bar.bookmark_hovered.connect(lambda bm, x: seen.append((bm, x)))
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(x2, 20.0),
            QPointF(x2, 20.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.bar.mouseMoveEvent(move)
        self.assertEqual(self.bar.hover_bookmark["id"], self.items[1]["id"])
        self.assertEqual(seen[-1][0]["id"], self.items[1]["id"])
        self.assertEqual(seen[-1][0]["primary_color"], "#FF6B35")

        # 移出刻度：清空悬浮并通知上层收起详情
        move_away = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(x2 - 60, 20.0),
            QPointF(x2 - 60, 20.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.bar.mouseMoveEvent(move_away)
        self.assertIsNone(self.bar.hover_bookmark)
        self.assertIsNone(seen[-1][0])

    def test_hover_primary_color_follows_first_tag_and_primary_change(self) -> None:
        x2 = self.bar.marker_x(50_000)
        mark = self.bar.bookmark_at(x2)
        self.assertEqual(mark["primary_tag"], "高燃战斗")
        self.assertEqual(mark["primary_color"], "#FF6B35")
        # 调整主标签后重新设置刻度：颜色改为主标签「名场面」的颜色
        self.store.set_primary_tag(self.items[1]["id"], "名场面")
        self.bar.set_bookmarks(self.store.bookmarks_for_video("v.mkv"))
        mark = self.bar.bookmark_at(x2)
        self.assertEqual(mark["primary_tag"], "名场面")
        self.assertEqual(mark["primary_color"], "#FFB300")

    def test_paint_does_not_crash_and_uses_primary_color(self) -> None:
        img = self.bar.grab().toImage()
        x = round(self.bar.marker_x(50_000))
        # 刻度顶部在轨道上方（约 cy-8 = 13），取该点颜色验证是主标签橙红 #FF6B35
        color = img.pixelColor(int(x), 14)
        self.assertEqual(color.name().upper(), "#FF6B35")

    def test_tooltip_contents(self) -> None:
        tip = BookmarkTooltip()
        tip.set_bookmark(self.items[1])
        self.assertEqual(tip.meta_label.text().count("00:00:50"), 1)
        tags_html = tip.tags_label.text()
        self.assertIn("高燃战斗", tags_html)
        self.assertIn("名场面", tags_html)
        self.assertIn("#FF6B35", tags_html)
        self.assertIn("#FFB300", tags_html)
        self.assertIn("高潮", tip.note_label.text())


class TestBookmarkDialogs(_Base):
    def test_tag_create_requires_unique_name_and_color(self) -> None:
        dialog = TagCreateDialog(self.store)
        good_color = "#12AB34"
        dialog.name_edit.setText("作画神回")
        dialog.save_btn.setEnabled(False)
        dialog.color_picker.set_color(good_color)
        self.assertTrue(dialog.save_btn.isEnabled())
        dialog._submit()
        self.assertEqual(dialog.result_bookmark if hasattr(dialog, "result_bookmark") else dialog.created_tag["name"], "作画神回")
        self.assertEqual(self.store.find_tag("作画神回")["color"], good_color)

        # 与默认标签重名：保存按钮禁用；强行提交仍被核心拒绝
        dup = TagCreateDialog(self.store)
        dup.name_edit.setText("高燃战斗")
        dup.color_picker.set_color(good_color)
        self.assertFalse(dup.save_btn.isEnabled())
        self.assertIn("唯一", dup.error_label.text())
        dup._submit()
        self.assertIsNone(dup.created_tag)
        self.assertEqual(len(self.store.custom_tags()), 1)

        # 不选颜色不能创建
        blank = TagCreateDialog(self.store)
        blank.name_edit.setText("新标签")
        self.assertFalse(blank.save_btn.isEnabled())
        blank._submit()
        self.assertIsNone(blank.created_tag)
        self.assertIn("颜色", blank.error_label.text())

    def test_tag_picker_multi_select_and_primary_combo(self) -> None:
        picker = TagPicker(self.store)
        self.assertEqual(picker.selected_tags(), [])
        picker._toggle("高燃战斗")
        picker._toggle("名场面")
        picker._toggle("神作画")
        self.assertEqual(picker.selected_tags(), ["高燃战斗", "名场面", "神作画"])
        self.assertEqual(picker.primary_tag(), "高燃战斗")
        self.assertEqual(picker.primary_combo.count(), 3)
        # 选第二个作为主标签
        picker.primary_combo.setCurrentIndex(1)
        self.assertEqual(picker.selected_tags(), ["名场面", "高燃战斗", "神作画"])
        # 再点击已选的取消
        picker._toggle("神作画")
        self.assertEqual(picker.selected_tags(), ["名场面", "高燃战斗"])
        # 取消主标签后自动轮到下一个
        picker._toggle("名场面")
        self.assertEqual(picker.selected_tags(), ["高燃战斗"])
        picker._toggle("高燃战斗")
        self.assertEqual(picker.selected_tags(), [])
        self.assertFalse(picker.primary_combo.isEnabled())

    def test_edit_dialog_player_mode_add_and_edit(self) -> None:
        video = self.root / "01.mkv"
        video.write_bytes(b"")
        meta = {
            "anime": "天使的心跳",
            "season": "第1季",
            "season_index": 1,
            "episode": "第01话",
            "work_id": "w1",
        }
        dialog = BookmarkEditDialog(
            self.store, video_path=str(video), position_ms=83_000, meta=meta
        )
        self.assertIsNone(dialog.video_combo)
        self.assertIsNone(dialog.time_edit)
        self.assertIn("00:01:23", dialog.info_label.text())
        # 不选标签不能保存
        dialog._submit()
        self.assertIsNone(dialog.result_bookmark)
        self.assertIn("至少选择一个标签", dialog.error_label.text())
        dialog.tag_picker.set_selected(["高燃战斗", "名场面"])
        dialog.tag_picker.primary_combo.setCurrentIndex(1)
        dialog.note_edit.setPlainText("第一话高潮")
        dialog._submit()
        result = dialog.result_bookmark
        self.assertIsNotNone(result)
        self.assertEqual(result["tags"], ["名场面", "高燃战斗"])
        self.assertEqual(result["primary_color"], "#FFB300")
        self.assertEqual(result["note"], "第一话高潮")
        self.assertEqual(result["position_ms"], 83_000)
        self.assertEqual(result["anime"], "天使的心跳")
        self.assertEqual(result["season"], "第1季")

        # 编辑：改标签与备注
        edit = BookmarkEditDialog(self.store, bookmark=result)
        edit.tag_picker.set_selected(["催泪"])
        edit.note_edit.setPlainText("改成催泪")
        edit._submit()
        self.assertIsNotNone(edit.result_bookmark)
        self.assertEqual(edit.result_bookmark["id"], result["id"])
        self.assertEqual(edit.result_bookmark["tags"], ["催泪"])
        self.assertEqual(self.store.get_bookmark(result["id"])["note"], "改成催泪")

    def test_edit_dialog_manager_mode_add_validates_time(self) -> None:
        video = self.root / "02.mkv"
        video.write_bytes(b"")
        catalog = [
            {
                "path": str(video),
                "anime": "天使的心跳",
                "season": "第2季",
                "season_index": 2,
                "episode": "第02话",
                "work_id": "w1",
                "name": "02.mkv",
            }
        ]
        dialog = BookmarkEditDialog(self.store, catalog=catalog)
        self.assertIsNotNone(dialog.video_combo)
        self.assertIsNotNone(dialog.time_edit)
        dialog.tag_picker.set_selected(["治愈"])
        dialog.time_edit.setText("bad")
        dialog._submit()
        self.assertIsNone(dialog.result_bookmark)
        self.assertIn("时间点格式无效", dialog.error_label.text())
        dialog.time_edit.setText("12:34")
        dialog._submit()
        self.assertIsNotNone(dialog.result_bookmark)
        self.assertEqual(dialog.result_bookmark["position_ms"], 754_000)
        self.assertEqual(dialog.result_bookmark["season"], "第2季")
        self.assertEqual(dialog.result_bookmark["episode"], "第02话")


class TestPlayerBookmarks(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.video = self.root / "01.mkv"
        self.video.write_bytes(b"")
        self.view = PlayerView(self.console, self.cfg, bookmarks=self.store)
        if self.view.player is None:
            self.addCleanup(self.view.shutdown)
            self.skipTest("当前环境缺少 QtMultimedia")
        # 不让真实媒体后端解码假文件
        for name in ("stop", "setSource", "play", "setPlaybackRate"):
            patcher = patch.object(self.view.player, name, lambda *args, **kwargs: 0)
            patcher.start()
            self.addCleanup(patcher.stop)
        pos_patcher = patch.object(
            self.view.player, "position", lambda *args, **kwargs: self.view.seek_slider.value()
        )
        pos_patcher.start()
        self.addCleanup(pos_patcher.stop)
        self.addCleanup(self.view.shutdown)
        self.view._video_path = self.video
        self.view._episodes = [
            {"path": self.video, "label": "第01话", "name": self.video.name, "resume_ms": 0}
        ]
        self.view._episode_index = 0
        self.view._work_title = "天使的心跳"
        self.view._work_id = "w1"
        self.view._work_meta = {
            "anime": "天使的心跳",
            "season": "第1季",
            "season_index": 1,
        }
        self.view._play_state = "paused"
        self.view._duration_ms = 120_000
        self.view.seek_slider.setRange(0, 120_000)
        self.view.seek_slider.setValue(50_000)

    def _fake_dialog_exec(self, tags, note="", primary_index=None):
        def fake_exec(dialog):
            dialog.tag_picker.set_selected(list(tags))
            if primary_index is not None:
                dialog.tag_picker.primary_combo.setCurrentIndex(primary_index)
            dialog.note_edit.setPlainText(note)
            dialog._submit()
            return dialog.result()

        return fake_exec

    def test_bookmark_button_sits_before_episode_button(self) -> None:
        self.assertEqual(self.view.bookmark_btn.text(), "书签")
        self.assertIn("书签", self.view.bookmark_btn.toolTip())
        row = self.view._bottom_layout.itemAt(1).layout()
        widgets = [row.itemAt(i).widget() for i in range(row.count())]
        self.assertIn(self.view.bookmark_btn, widgets)
        self.assertIn(self.view.episode_btn, widgets)
        self.assertEqual(
            widgets.index(self.view.bookmark_btn) + 1, widgets.index(self.view.episode_btn)
        )

    def test_add_bookmark_via_button_updates_seekbar(self) -> None:
        with patch.object(
            BookmarkEditDialog,
            "exec",
            self._fake_dialog_exec(["高燃战斗", "名场面"], "按钮添加", primary_index=1),
        ):
            self.view.bookmark_btn.click()
        items = self.store.bookmarks_for_video(self.video)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["position_ms"], 50_000)
        self.assertEqual(items[0]["tags"], ["名场面", "高燃战斗"])
        self.assertEqual(items[0]["primary_color"], "#FFB300")
        self.assertEqual(items[0]["note"], "按钮添加")
        self.assertEqual(items[0]["anime"], "天使的心跳")
        self.assertEqual(items[0]["season"], "第1季")
        self.assertEqual(items[0]["episode"], "第01话")
        marks = self.view.seek_slider.bookmarks()
        self.assertEqual(len(marks), 1)
        self.assertEqual(marks[0]["primary_color"], "#FFB300")
        self.assertGreater(self.view.seek_slider.marker_x(marks[0]["position_ms"]) or 0, 0)

    def test_shortcut_t_opens_add_dialog(self) -> None:
        with patch.object(
            BookmarkEditDialog,
            "exec",
            self._fake_dialog_exec(["神作画"], "快捷键添加"),
        ):
            event = QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_T,
                Qt.KeyboardModifier.NoModifier,
                "t",
            )
            self.view.keyPressEvent(event)
        # 快捷键直接调用 open_bookmark_dialog；这里验证对话框确实被弹出并写入书签
        self.assertEqual(len(self.store.bookmarks_for_video(self.video)), 1)
        self.assertEqual(self.store.bookmarks_for_video(self.video)[0]["note"], "快捷键添加")

    def test_shortcut_t_registered_on_player(self) -> None:
        self.assertTrue(hasattr(self.view, "_bookmark_shortcut"))
        self.assertEqual(self.view._bookmark_shortcut.key().toString(), "T")
        self.assertEqual(
            self.view._bookmark_shortcut.context(),
            Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )

    def test_shortcut_ignored_when_no_video(self) -> None:
        self.view._video_path = None
        with patch.object(BookmarkEditDialog, "exec") as mocked:
            self.view.open_bookmark_dialog()
        mocked.assert_not_called()

    def test_hover_marker_shows_details_tooltip(self) -> None:
        self.store.add_bookmark(
            self.video,
            50_000,
            ["高燃战斗", "名场面"],
            "这里必看",
            anime="天使的心跳",
            season="第1季",
            season_index=1,
            episode="第01话",
        )
        self.view.refresh_bookmarks()
        self.view.resize(900, 560)
        self.view.show()
        self.view._set_hud_visible(True, force=True)
        QApplication.processEvents()
        mark = self.view.seek_slider.bookmarks()[0]
        x = self.view.seek_slider.marker_x(mark["position_ms"])
        self.view.seek_slider._set_hover_bookmark(mark, x)
        self.assertFalse(self.view.bookmark_tip.isHidden())
        self.assertIn("高燃战斗", self.view.bookmark_tip.tags_label.text())
        self.assertIn("名场面", self.view.bookmark_tip.tags_label.text())
        self.assertIn("这里必看", self.view.bookmark_tip.note_label.text())
        self.assertIn("00:00:50", self.view.bookmark_tip.meta_label.text())
        self.view.seek_slider._set_hover_bookmark(None)
        self.assertTrue(self.view.bookmark_tip.isHidden())

    def test_start_ms_and_meta_passed_to_open_playlist(self) -> None:
        calls = {}

        def fake_load(path):
            calls["path"] = path
            return True

        with patch.object(self.view, "_load_video", side_effect=fake_load):
            ok = self.view.open_playlist(
                "天使的心跳",
                [{"path": str(self.video), "label": "第01话", "name": self.video.name}],
                self.video,
                work_id="w1",
                meta={"anime": "天使的心跳", "season": "第2季", "season_index": 2},
                start_ms=42_000,
            )
        self.assertTrue(ok)
        self.assertEqual(self.view._force_start_ms, 42_000)
        self.assertEqual(self.view._work_meta["season"], "第2季")
        meta = self.view.bookmark_meta()
        self.assertEqual(meta["anime"], "天使的心跳")
        self.assertEqual(meta["season"], "第2季")
        self.assertEqual(meta["season_index"], 2)
        self.assertEqual(meta["episode"], "第01话")
        # 下一集手动切换不应再次强制跳回书签时间
        with patch.object(self.view, "_load_video", return_value=True):
            self.view.open_playlist(
                "天使的心跳",
                [{"path": str(self.video), "label": "第01话", "name": self.video.name}],
                self.video,
                start_ms=None,
            )
        self.assertIsNone(self.view._force_start_ms)

    def test_bookmark_dialog_pauses_and_resumes_playback(self) -> None:
        calls: list[str] = []

        def fake_pause() -> None:
            calls.append("pause")

        def fake_play() -> None:
            calls.append("play")

        def fake_exec(dialog):
            calls.append(f"dialog:{self.view._play_state}")
            dialog.tag_picker.set_selected(["神作画"])
            dialog.note_edit.setPlainText("暂停后添加")
            dialog._submit()
            return dialog.result()

        self.view._play_state = "playing"
        with patch.object(self.view.player, "pause", side_effect=fake_pause), patch.object(
            self.view.player, "play", side_effect=fake_play
        ), patch.object(BookmarkEditDialog, "exec", fake_exec):
            self.view.bookmark_btn.click()
        self.assertEqual(calls, ["pause", "dialog:paused", "play"])
        items = self.store.bookmarks_for_video(self.video)
        self.assertEqual(items[-1]["note"], "暂停后添加")

        # 原本就是暂停状态：不额外暂停、关闭后也不自动播放
        calls.clear()

        def fake_reject(dialog):
            calls.append(f"dialog:{self.view._play_state}")
            return BookmarkEditDialog.DialogCode.Rejected

        self.view._play_state = "paused"
        with patch.object(self.view.player, "pause", side_effect=fake_pause), patch.object(
            self.view.player, "play", side_effect=fake_play
        ), patch.object(BookmarkEditDialog, "exec", fake_reject):
            self.view.bookmark_btn.click()
        self.assertEqual(calls, ["dialog:paused"])

    def test_shortcut_t_pauses_playing_video(self) -> None:
        calls: list[str] = []

        def fake_exec(dialog):
            calls.append(f"dialog:{self.view._play_state}")
            dialog.tag_picker.set_selected(["名场面"])
            dialog._submit()
            return dialog.result()

        self.view._play_state = "playing"
        with patch.object(
            self.view.player, "pause", side_effect=lambda: calls.append("pause")
        ), patch.object(
            self.view.player, "play", side_effect=lambda: calls.append("play")
        ), patch.object(BookmarkEditDialog, "exec", fake_exec):
            self._press_key(Qt.Key.Key_T, "t")
        self.assertEqual(calls, ["pause", "dialog:paused", "play"])

    def _press_key(self, key, text: str = "") -> None:
        event = QKeyEvent(
            QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text
        )
        self.view.keyPressEvent(event)

    def test_shortcut_seek_volume_and_mute(self) -> None:
        with patch.object(self.view.player, "setPosition", lambda target: None):
            self._press_key(Qt.Key.Key_Left, "")
            self.assertEqual(self.view.seek_slider.value(), 45_000)
            self._press_key(Qt.Key.Key_Right, "")
            self.assertEqual(self.view.seek_slider.value(), 50_000)
        self.view.volume_slider.setValue(80)
        self._press_key(Qt.Key.Key_Up, "")
        self.assertEqual(self.view.volume_slider.value(), 85)
        self._press_key(Qt.Key.Key_Down, "")
        self.assertEqual(self.view.volume_slider.value(), 80)
        self.assertFalse(self.view.mute_btn.isChecked())
        self._press_key(Qt.Key.Key_M, "m")
        self.assertTrue(self.view.mute_btn.isChecked())
        self._press_key(Qt.Key.Key_M, "m")
        self.assertFalse(self.view.mute_btn.isChecked())
        self.assertIn("↑", self.view.volume_slider.toolTip())
        self.assertIn("M", self.view.mute_btn.toolTip())

    def test_shortcut_fullscreen_f_and_esc(self) -> None:
        seen: list[bool] = []
        self.view.fullscreen_requested.connect(seen.append)
        self.assertFalse(self.view._fullscreen_ui)
        self._press_key(Qt.Key.Key_F, "f")
        self.assertEqual(seen, [True])
        self.view.set_fullscreen_ui(True)
        self.assertIn("F", self.view.fullscreen_btn.toolTip())
        self._press_key(Qt.Key.Key_F, "f")
        self.assertEqual(seen, [True, False])
        self.view.set_fullscreen_ui(True)
        self._press_key(Qt.Key.Key_Escape, "")
        self.assertEqual(seen, [True, False, False])
        # 非全屏时 Esc 不处理（交给主窗口）
        self.view.set_fullscreen_ui(False)
        self._press_key(Qt.Key.Key_Escape, "")
        self.assertEqual(seen, [True, False, False])
        # 带修饰键的字母不触发快捷键
        ctrl_f = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_F,
            Qt.KeyboardModifier.ControlModifier,
            "f",
        )
        self.view.keyPressEvent(ctrl_f)
        self.assertEqual(seen, [True, False, False])

    def test_shortcut_next_previous_episode(self) -> None:
        self.view._episodes = [
            {"path": self.video, "label": "第01话", "name": "01.mkv"},
            {"path": self.video, "label": "第02话", "name": "02.mkv"},
            {"path": self.video, "label": "第03话", "name": "03.mkv"},
        ]
        self.view._episode_index = 1
        seen: list[int] = []

        def fake_jump(index: int) -> bool:
            seen.append(index)
            return True

        with patch.object(self.view, "jump_to_index", side_effect=fake_jump):
            self._press_key(Qt.Key.Key_N, "n")
            self._press_key(Qt.Key.Key_P, "p")
        self.assertEqual(seen, [2, 0])
        self.assertIn("N", self.view.next_ep_btn.toolTip())
        self.assertIn("P", self.view.prev_ep_btn.toolTip())
        self.assertIn("N", self.view.episode_btn.toolTip())

    def test_shortcut_speed_up_down_reset(self) -> None:
        self.assertEqual(self.view._speed, 1.0)
        self._press_key(Qt.Key.Key_C, "c")
        self.assertEqual(self.view._speed, 1.25)
        self._press_key(Qt.Key.Key_C, "c")
        self.assertEqual(self.view._speed, 1.5)
        self.assertEqual(self.view.speed_btn.text(), "1.5x")
        self._press_key(Qt.Key.Key_X, "x")
        self.assertEqual(self.view._speed, 1.25)
        self._press_key(Qt.Key.Key_Z, "z")
        self.assertEqual(self.view._speed, 1.0)
        self.assertEqual(self.view.speed_btn.text(), "1.0x")
        self.assertIn("C", self.view.speed_btn.toolTip())
        # 到顶 / 到底不越界
        self.view.set_speed(2.0)
        self._press_key(Qt.Key.Key_C, "c")
        self.assertEqual(self.view._speed, 2.0)
        self.view.set_speed(0.5)
        self._press_key(Qt.Key.Key_X, "x")
        self.assertEqual(self.view._speed, 0.5)


class TestBookmarkView(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.video1 = self.root / "Angel Beats" / "01.mkv"
        self.video2 = self.root / "Angel Beats" / "02.mkv"
        self.video3 = self.root / "Angel Beats S2" / "01.mkv"
        for path in (self.video1, self.video2, self.video3):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
        self.bm1 = self.store.add_bookmark(
            self.video1,
            83_000,
            ["高燃战斗", "名场面"],
            "第一话高潮",
            anime="天使的心跳",
            season="第1季",
            season_index=1,
            episode="第01话",
            work_id="w1",
        )
        self.bm2 = self.store.add_bookmark(
            self.video2,
            1_200_000,
            ["神作画", "BGM神插入"],
            "第二话作画",
            anime="天使的心跳",
            season="第1季",
            season_index=1,
            episode="第02话",
            work_id="w1",
        )
        self.bm3 = self.store.add_bookmark(
            self.video3,
            5_000,
            ["泪目"],
            "第二季开篇",
            anime="天使的心跳",
            season="第2季",
            season_index=2,
            episode="第01话",
            work_id="w2",
        )
        self.catalog = [
            {
                "path": str(self.video1),
                "anime": "天使的心跳",
                "season": "第1季",
                "season_index": 1,
                "episode": "第01话",
                "work_id": "w1",
                "name": self.video1.name,
            },
            {
                "path": str(self.video2),
                "anime": "天使的心跳",
                "season": "第1季",
                "season_index": 1,
                "episode": "第02话",
                "work_id": "w1",
                "name": self.video2.name,
            },
            {
                "path": str(self.video3),
                "anime": "天使的心跳",
                "season": "第2季",
                "season_index": 2,
                "episode": "第01话",
                "work_id": "w2",
                "name": self.video3.name,
            },
        ]
        self.view = BookmarkView(
            self.console,
            self.cfg,
            bookmarks=self.store,
            catalog_provider=lambda: list(self.catalog),
        )

    def test_page_has_outer_padding_like_other_pages(self) -> None:
        margins = self.view.layout().contentsMargins()
        self.assertEqual(
            (margins.left(), margins.top(), margins.right(), margins.bottom()),
            (22, 20, 22, 18),
        )
        # 卡片区左右两侧都要留白：页边距 + 列表容器左右边距
        list_margins = self.view.list_layout.contentsMargins()
        self.assertEqual(list_margins.left(), 0)
        self.assertLessEqual(list_margins.right(), 6)

    def test_ticket_waterfall_display(self) -> None:
        self.assertEqual(len(self.view._items), 3)
        # 默认新→旧：最新添加的排在最前；单个按钮显示当前排序
        self.assertEqual(self.view.sort_toggle_btn.text(), "↓ 新到旧")
        self.assertEqual(
            [item["id"] for item in self.view._items],
            [self.bm3["id"], self.bm2["id"], self.bm1["id"]],
        )
        self.assertEqual(
            set(self.view.rows), {self.bm1["id"], self.bm2["id"], self.bm3["id"]}
        )
        row = self.view.rows[self.bm1["id"]]
        self.assertIsInstance(row, BookmarkRow)
        # 书签 id 为整数，仅内部识别用
        self.assertIs(type(row.bookmark_id), int)
        self.assertEqual(row.bookmark_id, self.bm1["id"])
        # 票根类型标题为大号等宽时间点
        kinds = [label.text() for label in row.findChildren(QLabel, "bmTkKind")]
        self.assertEqual(kinds, ["标准书签"])
        times = [label.text() for label in row.findChildren(QLabel, "bmTkTime")]
        self.assertEqual(times, ["00:01:23"])
        chip_texts = [
            label.text() for label in row.findChildren(QLabel, "bmTagChip")
        ]
        self.assertEqual(chip_texts, ["★ 高燃战斗", "名场面"])
        # 标签胶囊与主色一致
        self.assertIn("#FF6B35", row.findChildren(QLabel, "bmTagChip")[0].styleSheet())
        self.assertIn("#FFB300", row.findChildren(QLabel, "bmTagChip")[1].styleSheet())
        # 撕票联显示分组与操作按钮
        groups = [label.text() for label in row.findChildren(QLabel, "bmTkGroup")]
        self.assertEqual(groups, ["未分组"])
        self.assertEqual(row.jump_btn.text(), "跳转")
        self.assertEqual(row.edit_btn.text(), "编辑")
        self.assertEqual(row.delete_btn.text(), "删除")
        self.assertIn("共 3 个书签", self.view.stats_label.text())

    def test_sort_toggle_and_config(self) -> None:
        self.assertEqual(self.view.sort_toggle_btn.text(), "↓ 新到旧")
        self.view.sort_toggle_btn.click()
        self.assertEqual(self.view._sort, "oldest")
        self.assertEqual(self.view.sort_toggle_btn.text(), "↑ 旧到新")
        self.assertEqual(self.cfg.bookmark_sort, "oldest")
        self.assertEqual(
            [item["id"] for item in self.view._items],
            [self.bm1["id"], self.bm2["id"], self.bm3["id"]],
        )
        self.view.sort_toggle_btn.click()
        self.assertEqual(self.view._sort, "newest")
        self.assertEqual(self.view.sort_toggle_btn.text(), "↓ 新到旧")
        self.assertEqual(self.cfg.bookmark_sort, "newest")
        self.assertEqual(
            [item["id"] for item in self.view._items],
            [self.bm3["id"], self.bm2["id"], self.bm1["id"]],
        )
        # 新建视图沿用配置里记住的排序
        self.cfg.bookmark_sort = "oldest"
        other = BookmarkView(
            self.console, self.cfg, bookmarks=self.store, catalog_provider=lambda: []
        )
        self.assertEqual(other._sort, "oldest")
        self.assertEqual(other.sort_toggle_btn.text(), "↑ 旧到新")
        other.deleteLater()

    def test_card_max_width_is_capped(self) -> None:
        # 书签很少、瀑布流很宽时，卡片也不应被拉长；全屏最多保持 5 列
        self.view.waterfall.resize(1920, 200)
        self.view.waterfall._relayout()
        self.assertEqual(self.view.waterfall._cols, 5)
        for card in self.view.rows.values():
            self.assertEqual(card.width(), 300)
        # 宽度自适应：窗口变窄时列宽跟着收缩，仍排 5 列
        self.view.waterfall.resize(1440, 200)
        self.view.waterfall._relayout()
        self.assertEqual(self.view.waterfall._cols, 5)
        for card in self.view.rows.values():
            self.assertEqual(card.width(), 276)
        self.view.waterfall.resize(1200, 200)
        self.view.waterfall._relayout()
        self.assertEqual(self.view.waterfall._cols, 5)
        for card in self.view.rows.values():
            self.assertEqual(card.width(), 228)
            self.assertGreaterEqual(card.width(), 220)
        # 更窄窗口减少列数，保证卡片不小于 220px
        self.view.waterfall.resize(900, 200)
        self.view.waterfall._relayout()
        self.assertEqual(self.view.waterfall._cols, 3)
        for card in self.view.rows.values():
            self.assertGreaterEqual(card.width(), 220)

    def test_long_bookmark_id_display(self) -> None:
        from minxi.gui.bookmark_cards import BookmarkCard

        base = dict(self.view._items[0])
        for big_id in (1000, 123456, 1234567890123, 1234567890123456789012345678901234567890):
            bm = dict(base)
            bm["id"] = big_id
            card = BookmarkCard(bm)
            width = 240
            card.setFixedWidth(width)
            card.resize(width, card.heightForWidth(width))
            card.show()
            _app().processEvents()
            number = card.findChildren(QLabel, "bmTkNo")[0]
            kind = card.findChildren(QLabel, "bmTkKind")[0]
            self.assertEqual(kind.text(), "标准书签")
            if big_id < 10 ** 9:
                self.assertEqual(number.text(), f"NO.{big_id:03d}")
            right = number.mapTo(card, number.rect().topRight()).x()
            self.assertLessEqual(right, width - 1)
            if big_id >= 10 ** 30:
                self.assertIn("…", number.text())
            self.assertGreaterEqual(kind.width(), 20)
            card.deleteLater()

    def test_click_blank_area_clears_selection(self) -> None:
        self.view.select(self.bm1["id"])
        self.assertTrue(self.view.edit_btn.isEnabled())
        self.assertTrue(self.view.rows[self.bm1["id"]].property("selected"))
        press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(5.0, 5.0),
            QPointF(5.0, 5.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        # 瀑布流空白处点击取消选中
        self.view.waterfall.mousePressEvent(press)
        self.assertEqual(self.view._selected_id, 0)
        self.assertFalse(self.view.rows[self.bm1["id"]].property("selected"))
        self.assertFalse(self.view.edit_btn.isEnabled())
        self.assertIsNone(self.view.selected_bookmark())
        # 页面空白处同样取消选中
        self.view.select(self.bm2["id"])
        self.view.mousePressEvent(press)
        self.assertEqual(self.view._selected_id, 0)
        self.assertFalse(self.view.rows[self.bm2["id"]].property("selected"))

    def test_query_and_tag_filter(self) -> None:
        self.view.search_edit.setText("BGM")
        self.assertEqual([item["id"] for item in self.view._items], [self.bm2["id"]])
        self.assertEqual(set(self.view.rows), {self.bm2["id"]})
        # 支持按 ID 查询（纯数字 / #ID / NO.编号）
        self.view.search_edit.setText(str(self.bm2["id"]))
        self.assertEqual([item["id"] for item in self.view._items], [self.bm2["id"]])
        self.view.search_edit.setText(f"#{self.bm1['id']}")
        self.assertEqual([item["id"] for item in self.view._items], [self.bm1["id"]])
        self.view.search_edit.setText(f"NO.{self.bm3['id']:03d}")
        self.assertEqual([item["id"] for item in self.view._items], [self.bm3["id"]])
        self.view.search_edit.setText("")
        self.assertEqual(len(self.view._items), 3)
        index = self.view.tag_filter.findData("高燃战斗")
        self.assertGreater(index, 0)
        self.view.tag_filter.setCurrentIndex(index)
        self.assertEqual([item["id"] for item in self.view._items], [self.bm1["id"]])
        self.assertEqual(self.view._items[0]["season"], "第1季")
        self.view.tag_filter.setCurrentIndex(0)
        self.assertEqual(len(self.view._items), 3)

    def test_selection_and_action_buttons(self) -> None:
        self.assertEqual(self.view.palette_btn.text(), "标签管理")
        self.assertFalse(self.view.edit_btn.isEnabled())
        self.assertFalse(self.view.delete_btn.isEnabled())
        self.assertFalse(self.view.jump_btn.isEnabled())
        self.view.select(self.bm1["id"])
        self.assertTrue(self.view.edit_btn.isEnabled())
        self.assertTrue(self.view.delete_btn.isEnabled())
        self.assertEqual(self.view.selected_bookmark()["id"], self.bm1["id"])
        self.assertTrue(self.view.rows[self.bm1["id"]].property("selected"))
        self.assertFalse(self.view.rows[self.bm2["id"]].property("selected"))

    def test_jump_to_emits_play_requested(self) -> None:
        seen: list[dict] = []
        self.view.play_requested.connect(seen.append)
        self.assertTrue(self.view.jump_to(self.bm1["id"]))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["id"], self.bm1["id"])
        self.assertEqual(seen[0]["video_path"], str(self.video1))
        self.assertEqual(seen[0]["position_ms"], 83_000)
        self.assertEqual(seen[0]["primary_color"], "#FF6B35")

    def test_edit_delete_via_dialog(self) -> None:
        changed: list[bool] = []
        self.view.bookmarks_changed.connect(lambda: changed.append(True))
        self.view.select(self.bm1["id"])

        # 编辑：改备注、时间点与主标签
        def fake_edit(dialog):
            dialog.tag_picker.set_selected(["名场面", "高燃战斗"])
            dialog.tag_picker.primary_combo.setCurrentIndex(1)
            dialog.note_edit.setPlainText("改过的备注")
            dialog.time_edit.setText("00:20")
            dialog._submit()
            return dialog.result()

        with patch.object(BookmarkEditDialog, "exec", fake_edit):
            self.view.edit_bookmark(self.bm1["id"])
        edited = self.store.get_bookmark(self.bm1["id"])
        self.assertEqual(edited["note"], "改过的备注")
        self.assertEqual(edited["tags"], ["高燃战斗", "名场面"])
        self.assertEqual(edited["position_ms"], 20_000)
        self.assertEqual(len(changed), 1)

        # 删除：不弹确认框
        removed = self.view.delete_bookmark(self.bm1["id"], confirm=False)
        self.assertTrue(removed)
        self.assertIsNone(self.store.get_bookmark(self.bm1["id"]))
        self.assertEqual(len(self.store.bookmarks()), 2)
        self.assertEqual(len(changed), 2)
        self.assertEqual(set(self.view.rows), {self.bm2["id"], self.bm3["id"]})

    def test_reload_from_store_keeps_query(self) -> None:
        self.view.search_edit.setText("第二季")
        self.assertEqual(len(self.view._items), 1)
        self.store.add_bookmark(
            self.video3,
            9_000,
            ["治愈"],
            "第二季另一条",
            anime="天使的心跳",
            season="第2季",
            season_index=2,
            episode="第01话",
            work_id="w2",
        )
        self.view.reload_from_store()
        self.assertEqual(len(self.view._items), 2)
        self.assertEqual(self.view.search_edit.text(), "第二季")

    def test_empty_state(self) -> None:
        empty_store = bm_mod.BookmarkStore(self.root / "empty.json", cfg=self.cfg)
        view = BookmarkView(
            self.console, self.cfg, bookmarks=empty_store, catalog_provider=lambda: []
        )
        self.assertEqual(view._items, [])
        self.assertEqual(view.rows, {})
        self.assertIn("还没有书签", view._empty_text())
        self.assertIn("共 0 个书签", view.stats_label.text())


class TestBookmarkDialogLayoutAndGroups(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.video = self.root / "01.mkv"
        self.video.write_bytes(b"")
        self.catalog = [
            {
                "path": str(self.video),
                "anime": "天使的心跳",
                "season": "第1季",
                "season_index": 1,
                "episode": "第01话",
                "work_id": "w1",
                "name": self.video.name,
            }
        ]

    def test_dialog_uses_cards_and_scrollable_body(self) -> None:
        from PySide6.QtWidgets import QFrame, QScrollArea

        dialog = BookmarkEditDialog(
            self.store,
            video_path=str(self.video),
            position_ms=83_000,
            meta={
                "anime": "天使的心跳",
                "season": "第1季",
                "season_index": 1,
                "episode": "第01话",
            },
        )
        self.assertIsInstance(dialog.body_scroll, QScrollArea)
        self.assertIsNone(dialog.group_combo)
        self.assertGreaterEqual(len(dialog.findChildren(QFrame, "bmCard")), 3)
        self.assertIn("00:01:23", dialog.info_label.text())
        self.assertLess(dialog.minimumHeight(), 420)
        # 流式折行容器按宽度排列，标签不再固定 4 列留白
        self.assertTrue(dialog.tag_picker._chips)
        dialog.deleteLater()

    def test_manager_mode_group_selection_and_default(self) -> None:
        self.store.create_group("名场面")
        dialog = BookmarkEditDialog(
            self.store, catalog=self.catalog, default_group="名场面"
        )
        self.assertIsNotNone(dialog.group_combo)
        self.assertEqual(dialog.group_combo.currentData(), "名场面")
        self.assertEqual(dialog.group_combo.itemText(0), "未分组")
        dialog.tag_picker.set_selected(["高燃战斗"])
        dialog.time_edit.setText("01:23")
        dialog._submit()
        self.assertIsNotNone(dialog.result_bookmark)
        self.assertEqual(dialog.result_bookmark["group"], "名场面")
        saved = self.store.get_bookmark(dialog.result_bookmark["id"])
        self.assertEqual(saved["group"], "名场面")

        # 编辑时改分组
        edit = BookmarkEditDialog(
            self.store,
            bookmark=self.store.decorate(saved),
            catalog=self.catalog,
        )
        self.assertEqual(edit.group_combo.currentData(), "名场面")
        edit.group_combo.setCurrentIndex(edit.group_combo.findData(""))
        edit._submit()
        self.assertEqual(self.store.get_bookmark(saved["id"])["group"], "")

    def test_player_mode_edit_preserves_group(self) -> None:
        self.store.create_group("名场面")
        saved = self.store.add_bookmark(
            self.video,
            10_000,
            ["泪目"],
            "",
            anime="天使的心跳",
            season="第1季",
            season_index=1,
            episode="第01话",
            group="名场面",
        )
        dialog = BookmarkEditDialog(
            self.store, bookmark=self.store.decorate(saved)
        )
        self.assertIsNone(dialog.group_combo)
        dialog.tag_picker.set_selected(["治愈"])
        dialog._submit()
        self.assertEqual(self.store.get_bookmark(saved["id"])["group"], "名场面")

    def test_long_video_name_does_not_push_layout_wider(self) -> None:
        """超长视频文件名不能把主体撑宽：卡片右缘、时间点输入框都应留在可视区域内。"""
        from PySide6.QtWidgets import QFrame

        long_name = (
            "[philosophy-raws] Angel Beats! [02][BDRIP][HEVC Main10P FLAC][1920X1080].mkv"
        )
        long_video = self.root / long_name
        long_video.write_bytes(b"")
        catalog = [
            {
                "path": str(long_video),
                "anime": "天使的心跳",
                "season": "第1季",
                "season_index": 1,
                "episode": "第02话",
                "work_id": "w1",
                "name": long_video.name,
            }
        ]
        bookmark = self.store.add_bookmark(
            long_video,
            794_000,
            ["高燃战斗"],
            "",
            anime="天使的心跳",
            season="第1季",
            season_index=1,
            episode="第02话",
            work_id="w1",
        )
        dialog = BookmarkEditDialog(
            self.store, bookmark=self.store.decorate(bookmark), catalog=catalog
        )
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        for _ in range(3):
            _app().processEvents()

        viewport = dialog.body_scroll.viewport()
        self.assertLessEqual(dialog._body.width(), viewport.width())
        self.assertLessEqual(dialog.minimumSizeHint().width(), dialog.width())
        # 视频下拉交给网格列分配宽度，不再按最长文件名撑出上千像素
        self.assertLessEqual(dialog.video_combo.width(), dialog._body.width())
        time_right = dialog.time_edit.mapTo(
            dialog, dialog.time_edit.rect().topRight()
        ).x()
        self.assertLessEqual(time_right, dialog.width() - 20)
        cards = dialog.findChildren(QFrame, "bmCard")
        self.assertGreaterEqual(len(cards), 3)
        for card in cards:
            card_right = card.mapTo(dialog, card.rect().topRight()).x()
            self.assertLessEqual(card_right, dialog.width() - 20)

    def test_new_group_from_dialog(self) -> None:
        self.store.create_group("名场面")
        dialog = BookmarkEditDialog(self.store, catalog=self.catalog)

        def fake_exec(group_dialog):
            group_dialog.name_edit.setText("神回")
            group_dialog._submit()
            return group_dialog.result()

        with patch.object(GroupNameDialog, "exec", fake_exec):
            dialog.new_group_btn.click()
        self.assertIsNotNone(self.store.find_group("神回"))
        self.assertEqual(dialog.group_combo.currentData(), "神回")
        dialog.deleteLater()

    def test_group_name_dialog_validation(self) -> None:
        self.store.create_group("名场面")
        create = GroupNameDialog(self.store)
        create.name_edit.setText("名场面")
        self.assertFalse(create.save_btn.isEnabled())
        self.assertIn("已存在", create.error_label.text())
        create.name_edit.setText("未分组")
        self.assertFalse(create.save_btn.isEnabled())
        self.assertIn("保留", create.error_label.text())
        create.name_edit.setText("待重温")
        self.assertTrue(create.save_btn.isEnabled())
        create._submit()
        self.assertEqual(create.result_group["name"], "待重温")
        self.assertIsNotNone(self.store.find_group("待重温"))


class TestGroupManagerDialog(_Base):
    def test_create_rename_delete_groups(self) -> None:
        video = self.root / "01.mkv"
        video.write_bytes(b"")
        changed: list[bool] = []
        dialog = GroupManagerDialog(self.store)
        dialog.changed.connect(lambda: changed.append(True))

        created = dialog.create_group("名场面")
        self.assertEqual(created["name"], "名场面")
        self.assertIsNone(dialog.create_group("名场面"))
        self.assertIn("已存在", dialog.error_label.text())
        self.assertEqual(len(changed), 1)

        bookmark = self.store.add_bookmark(
            video,
            5_000,
            ["高燃战斗"],
            "",
            anime="天使的心跳",
            season="第1季",
            season_index=1,
            episode="第01话",
            group="名场面",
        )

        def fake_rename(group_dialog):
            group_dialog.name_edit.setText("神回")
            group_dialog._submit()
            return group_dialog.result()

        with patch.object(GroupNameDialog, "exec", fake_rename):
            self.assertTrue(dialog.rename_group("名场面"))
        self.assertEqual(self.store.get_bookmark(bookmark["id"])["group"], "神回")
        self.assertIsNotNone(self.store.find_group("神回"))
        self.assertEqual(len(changed), 2)

        self.assertTrue(dialog.delete_group("神回", confirm=False))
        self.assertEqual(self.store.get_bookmark(bookmark["id"])["group"], "")
        self.assertEqual(self.store.groups(), [])
        self.assertEqual(len(changed), 3)
        self.assertFalse(dialog.delete_group("神回", confirm=False))
        dialog.deleteLater()


class TestBookmarkViewGroups(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.video1 = self.root / "Angel Beats" / "01.mkv"
        self.video2 = self.root / "Angel Beats" / "02.mkv"
        self.video3 = self.root / "Angel Beats" / "S2" / "01.mkv"
        for path in (self.video1, self.video2, self.video3):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
        self.store.create_group("名场面")
        self.store.create_group("待重温")
        self.bm1 = self.store.add_bookmark(
            self.video1,
            83_000,
            ["高燃战斗", "名场面"],
            "第一话高潮",
            anime="天使的心跳",
            season="第1季",
            season_index=1,
            episode="第01话",
            work_id="w1",
            group="名场面",
        )
        self.bm2 = self.store.add_bookmark(
            self.video2,
            1_200_000,
            ["神作画"],
            "第二话作画",
            anime="天使的心跳",
            season="第1季",
            season_index=1,
            episode="第02话",
            work_id="w1",
            group="待重温",
        )
        self.bm3 = self.store.add_bookmark(
            self.video3,
            5_000,
            ["泪目"],
            "未分组书签",
            anime="Clannad",
            season="第1季",
            season_index=1,
            episode="第01话",
            work_id="w2",
        )
        self.catalog = [
            {
                "path": str(path),
                "anime": "天使的心跳",
                "season": "第1季",
                "season_index": 1,
                "episode": f"第0{index}话",
                "work_id": "w1",
                "name": path.name,
            }
            for index, path in enumerate((self.video1, self.video2), start=1)
        ]
        self.view = BookmarkView(
            self.console,
            self.cfg,
            bookmarks=self.store,
            catalog_provider=lambda: list(self.catalog),
        )

    def test_group_badges_and_filter(self) -> None:
        self.assertEqual(self.view.group_filter.itemText(0), "全部分组")
        self.assertIn("名场面（1）", [
            self.view.group_filter.itemText(i) for i in range(self.view.group_filter.count())
        ])
        self.assertIn("未分组（1）", [
            self.view.group_filter.itemText(i) for i in range(self.view.group_filter.count())
        ])
        # 票根撕票联显示所属分组 / 未分组
        badges = [
            label.text()
            for label in self.view.waterfall.findChildren(QLabel, "bmTkGroup")
        ]
        self.assertIn("分组 · 名场面", badges)
        self.assertIn("分组 · 待重温", badges)
        self.assertIn("未分组", badges)
        self.assertEqual(
            set(self.view.rows), {self.bm1["id"], self.bm2["id"], self.bm3["id"]}
        )
        self.assertIn("2 个分组", self.view.stats_label.text())

        # 分组筛选
        index = self.view.group_filter.findData("名场面")
        self.view.group_filter.setCurrentIndex(index)
        self.assertEqual(len(self.view._items), 1)
        self.assertEqual(self.view._items[0]["id"], self.bm1["id"])
        self.assertEqual(set(self.view.rows), {self.bm1["id"]})
        self.assertIn("匹配 1 / 共 3", self.view.stats_label.text())
        self.view.group_filter.setCurrentIndex(0)
        self.assertEqual(
            set(self.view.rows), {self.bm1["id"], self.bm2["id"], self.bm3["id"]}
        )

    def test_no_add_bookmark_entry_in_manager(self) -> None:
        from PySide6.QtWidgets import QPushButton

        self.assertFalse(hasattr(self.view, "add_btn"))
        self.assertFalse(hasattr(self.view, "add_bookmark"))
        button_texts = [button.text() for button in self.view.findChildren(QPushButton)]
        self.assertNotIn("新增书签", button_texts)
        empty_store = bm_mod.BookmarkStore(self.root / "empty.json", cfg=self.cfg)
        empty_view = BookmarkView(
            self.console, self.cfg, bookmarks=empty_store, catalog_provider=lambda: []
        )
        hint = empty_view._empty_text()
        self.assertIn("播放器", hint)
        self.assertIn("T", hint)
        self.assertNotIn("新增书签", hint)
        empty_view.deleteLater()

    def test_open_group_dialog_updates_store_and_filters(self) -> None:
        changed: list[bool] = []

        def fake_exec(dialog):
            dialog.create_group("新分组")
            return dialog.result()

        self.view.bookmarks_changed.connect(lambda: changed.append(True))
        with patch.object(GroupManagerDialog, "exec", fake_exec):
            self.view.groups_btn.click()
        self.assertIsNotNone(self.store.find_group("新分组"))
        self.assertGreaterEqual(self.view.group_filter.findData("新分组"), 0)
        self.assertEqual(len(changed), 1)



class TestTagGroupDialogs(_Base):
    def test_tag_create_dialog_group_selection(self) -> None:
        self.store.create_tag_group("我喜欢的")
        dialog = TagCreateDialog(self.store)
        items = [dialog.group_combo.itemText(i) for i in range(dialog.group_combo.count())]
        self.assertEqual(items[0], bm_mod.CUSTOM_GROUP)
        self.assertIn("高燃/战斗", items)
        self.assertIn("我喜欢的", items)
        self.assertEqual(dialog.group_combo.currentData(), "")
        dialog.name_edit.setText("作画神回")
        dialog.color_picker.set_color("#12AB34")
        dialog.group_combo.setCurrentIndex(dialog.group_combo.findData("我喜欢的"))
        dialog._submit()
        self.assertIsNotNone(dialog.created_tag)
        self.assertEqual(dialog.created_tag["group"], "我喜欢的")
        self.assertEqual(self.store.find_tag("作画神回")["group"], "我喜欢的")
        self.assertEqual(self.store.find_tag("作画神回")["color"], "#12AB34")

        # 归入内置标签分组
        into_builtin = TagCreateDialog(self.store)
        into_builtin.name_edit.setText("神转折")
        into_builtin.color_picker.set_color("#AA3366")
        into_builtin.group_combo.setCurrentIndex(
            into_builtin.group_combo.findData("剧情/叙事")
        )
        into_builtin._submit()
        self.assertEqual(self.store.find_tag("神转折")["group"], "剧情/叙事")

        # 不选分组时默认归入「自定义」
        plain = TagCreateDialog(self.store)
        plain.name_edit.setText("随便记")
        plain.color_picker.set_color("#3388AA")
        plain._submit()
        self.assertEqual(self.store.find_tag("随便记")["group"], bm_mod.CUSTOM_GROUP)

    def test_tag_create_dialog_new_group_button(self) -> None:
        dialog = TagCreateDialog(self.store)

        def fake_exec(group_dialog):
            group_dialog.name_edit.setText("剧情神回")
            group_dialog._submit()
            return group_dialog.result()

        with patch.object(TagGroupNameDialog, "exec", fake_exec):
            dialog.new_group_btn.click()
        self.assertTrue(dialog.groups_changed)
        self.assertEqual(dialog.group_combo.currentData(), "剧情神回")
        self.assertIsNotNone(self.store.find_tag_group("剧情神回"))

    def test_tag_group_name_dialog_validation_and_rename(self) -> None:
        self.store.create_tag_group("我喜欢的")
        self.store.create_tag("作画神回", "#12AB34", group="我喜欢的")
        create = TagGroupNameDialog(self.store)
        for bad, keyword in (
            ("高燃/战斗", "内置"),
            (bm_mod.CUSTOM_GROUP, "保留"),
            ("我喜欢的", "已存在"),
        ):
            create.name_edit.setText(bad)
            self.assertFalse(create.save_btn.isEnabled())
            self.assertIn(keyword, create.error_label.text())
        create.name_edit.setText("剧情神回")
        self.assertTrue(create.save_btn.isEnabled())
        create._submit()
        self.assertEqual(create.result_group["name"], "剧情神回")

        rename = TagGroupNameDialog(
            self.store, initial_name="我喜欢的", rename_from="我喜欢的"
        )
        self.assertTrue(rename.save_btn.isEnabled())
        rename.name_edit.setText("我的收藏")
        rename._submit()
        self.assertEqual(rename.result_group["name"], "我的收藏")
        self.assertEqual(self.store.find_tag("作画神回")["group"], "我的收藏")
        self.assertIsNone(self.store.find_tag_group("我喜欢的"))

    def test_tag_group_move_dialog(self) -> None:
        self.store.create_tag_group("我喜欢的")
        self.store.create_tag_group("剧情神回")
        self.store.create_tag("作画神回", "#12AB34", group="我喜欢的")
        dialog = TagGroupMoveDialog(self.store, "作画神回", current_group="我喜欢的")
        items = [dialog.group_combo.itemText(i) for i in range(dialog.group_combo.count())]
        self.assertEqual(items[0], bm_mod.CUSTOM_GROUP)
        self.assertIn("剧情神回", items)
        self.assertIn("剧情/叙事", items)
        self.assertEqual(dialog.group_combo.currentData(), "我喜欢的")
        dialog.group_combo.setCurrentIndex(dialog.group_combo.findData("剧情神回"))
        dialog._submit()
        self.assertEqual(dialog.result_group, "剧情神回")
        self.assertEqual(self.store.find_tag("作画神回")["group"], "剧情神回")

        # 回到「自定义」分组
        back = TagGroupMoveDialog(self.store, "作画神回", current_group="剧情神回")
        back.group_combo.setCurrentIndex(0)
        back._submit()
        self.assertEqual(back.result_group, "")
        self.assertEqual(self.store.find_tag("作画神回")["group"], bm_mod.CUSTOM_GROUP)

        # 默认标签不能改组；提交时显示错误
        bad = TagGroupMoveDialog(self.store, "高燃战斗", current_group="高燃/战斗")
        bad._submit()
        self.assertIsNone(bad.result_group)
        self.assertIn("自定义标签", bad.error_label.text())


class TestTagPickerGroups(_Base):
    def test_picker_lists_custom_tag_groups(self) -> None:
        from minxi.gui.bookmark_dialog import TagFlowWidget

        self.store.create_tag_group("我喜欢的")
        self.store.create_tag_group("剧情神回")
        self.store.create_tag("作画神回", "#12AB34", group="我喜欢的")
        self.store.create_tag("神转折", "#AA3366", group="剧情/叙事")
        picker = TagPicker(self.store)
        labels = [
            label.text()
            for label in picker.findChildren(QLabel)
            if label.property("role") == "hint"
        ]
        group_labels = [text for text in labels if text in self.store.tag_group_names()]
        self.assertEqual(group_labels, self.store.tag_group_names())
        self.assertIn("作画神回", picker._chips)
        self.assertIn("神转折", picker._chips)
        # 7 个内置分组 + 1 个有标签的自建分组 = 8 个折行容器（空的组不建容器）
        flows = picker.findChildren(TagFlowWidget)
        self.assertEqual(len(flows), 8)
        # 归入内置分组的自定义标签与默认标签共用同一折行容器；自建分组单独成行
        self.assertIs(
            picker._chips["神转折"].parentWidget(),
            picker._chips["剧情反转"].parentWidget(),
        )
        self.assertIsNot(
            picker._chips["作画神回"].parentWidget(),
            picker._chips["高燃战斗"].parentWidget(),
        )
        self.assertTrue(any("暂无标签" in text for text in labels))

    def test_picker_refreshes_after_creating_tag_and_group(self) -> None:
        from PySide6.QtWidgets import QDialog

        picker = TagPicker(self.store)

        def fake_cancel_with_new_group(dialog):
            self.store.create_tag_group("新分组")
            dialog.groups_changed = True
            return 0

        with patch.object(TagCreateDialog, "exec", fake_cancel_with_new_group):
            picker.create_tag()
        labels = [
            label.text()
            for label in picker.findChildren(QLabel)
            if label.property("role") == "hint"
        ]
        self.assertIn("新分组", labels)

        self.store.create_tag_group("我喜欢的")

        def fake_create(dialog):
            self.store.create_tag("新标签", "#112233", group="我喜欢的")
            dialog.created_tag = {"name": "新标签", "group": "我喜欢的"}
            return QDialog.DialogCode.Accepted

        with patch.object(TagCreateDialog, "exec", fake_create):
            picker.create_tag()
        self.assertIn("新标签", picker.selected_tags())
        self.assertIn("新标签", picker._chips)


class TestTagPaletteDialogUI(_Base):
    def _palette(self) -> TagPaletteDialog:
        self.store.create_tag_group("我喜欢的")
        self.store.create_tag_group("剧情神回")
        self.store.create_tag("作画神回", "#12AB34", group="我喜欢的")
        self.store.create_tag("神转折", "#AA3366", group="剧情/叙事")
        self.store.create_tag("随便记", "#3388AA")
        video = self.root / "01.mkv"
        video.write_bytes(b"")
        self.store.add_bookmark(
            video,
            1_000,
            ["神转折"],
            "",
            anime="A",
            season="S1",
            season_index=1,
            episode="E1",
        )
        return TagPaletteDialog(self.store)

    def test_palette_lists_groups_with_actions(self) -> None:
        from PySide6.QtWidgets import QPushButton

        from minxi.gui.bookmark_dialog import TagPill

        dialog = self._palette()
        self.assertEqual(dialog.windowTitle(), "标签管理")
        titles = [
            label.text()
            for label in dialog.findChildren(QLabel)
            if label.property("role") == "dialogTitle"
        ]
        self.assertEqual(titles, ["标签管理"])
        self.assertEqual(dialog.new_tag_btn.text(), "＋ 新建标签")
        titles = [
            label.text()
            for label in dialog._host.findChildren(QLabel)
            if label.property("role") == "section"
        ]
        self.assertEqual(titles, self.store.tag_group_names())
        buttons = [button.text() for button in dialog._host.findChildren(QPushButton)]
        # 自定义标签不再有文字「改组 / ✕」按钮：两个操作图标内嵌在胶囊尾部
        self.assertEqual(buttons.count("改组"), 0)
        self.assertEqual(buttons.count("✕"), 0)
        self.assertEqual(buttons.count("重命名"), 2)
        self.assertEqual(buttons.count("删除"), 2)
        pills = dialog._host.findChildren(TagPill)
        self.assertEqual(len(pills), 3)
        move_btns = [
            button
            for button in dialog._host.findChildren(QPushButton)
            if button.objectName() == "tagMoveBtn"
        ]
        delete_btns = [
            button
            for button in dialog._host.findChildren(QPushButton)
            if button.objectName() == "tagDeleteBtn"
        ]
        self.assertEqual(len(move_btns), 3)
        self.assertEqual(len(delete_btns), 3)
        for pill in pills:
            self.assertIs(pill.move_button.parentWidget(), pill)
            self.assertIs(pill.delete_button.parentWidget(), pill)
            self.assertIn("改组", pill.move_button.toolTip())
            self.assertIn("删除", pill.delete_button.toolTip())
        counts = [
            label.text()
            for label in dialog._host.findChildren(QLabel)
            if label.property("role") == "hint"
        ]
        self.assertIn("1 个标签", counts)
        dialog.deleteLater()

    def test_palette_creates_tag_inside_window(self) -> None:
        from minxi.gui.bookmark_dialog import TagPill

        dialog = self._palette()
        changed: list[bool] = []
        dialog.changed.connect(lambda: changed.append(True))

        def fake_create(create_dialog):
            create_dialog.name_edit.setText("新收藏标签")
            create_dialog.color_picker.set_color("#22AA88")
            create_dialog.group_combo.setCurrentIndex(
                create_dialog.group_combo.findData("我喜欢的")
            )
            create_dialog._submit()
            return create_dialog.result()

        with patch.object(TagCreateDialog, "exec", fake_create):
            self.assertTrue(dialog._create_tag())
        saved = self.store.find_tag("新收藏标签")
        self.assertIsNotNone(saved)
        self.assertEqual(saved["color"], "#22AA88")
        self.assertEqual(saved["group"], "我喜欢的")
        self.assertEqual(len(changed), 1)
        self.assertIn("新收藏标签", dialog.status_label.text())
        self.assertIn("我喜欢的", dialog.status_label.text())
        pills = dialog._host.findChildren(TagPill)
        capsule_texts = [pill.name_button.text() for pill in pills]
        self.assertIn("新收藏标签", capsule_texts)
        self.assertFalse(any("●" in text for text in capsule_texts))
        self.assertTrue(all(not pill.name_button.icon().isNull() for pill in pills))

        # 取消新建标签不改任何数据、不触发 changed
        with patch.object(TagCreateDialog, "exec", lambda create_dialog: 0):
            self.assertFalse(dialog._create_tag())
        self.assertEqual(len(changed), 1)
        dialog.deleteLater()

    def test_chips_keep_full_height_without_bottom_clipping(self) -> None:
        from PySide6.QtWidgets import QPushButton

        from minxi.gui.bookmark_dialog import TagFlowWidget, TagPill, tag_chip_style

        dialog = self._palette()
        dialog.resize(760, 620)
        dialog.show()
        _app().processEvents()
        flows = dialog._host.findChildren(TagFlowWidget)
        self.assertTrue(flows)
        for flow in flows:
            self.assertGreaterEqual(flow.height(), TagFlowWidget.CHIP_HEIGHT)
            for chip in flow.chips():
                geom = chip.geometry()
                self.assertGreaterEqual(geom.height(), chip.sizeHint().height())
                self.assertLessEqual(geom.bottom(), flow.height() - 1)
                # 圆点改为自绘图标：不依赖字体「●」字形（其底部容易被行高裁切）
                if isinstance(chip, QPushButton):
                    self.assertFalse(chip.icon().isNull())
                    self.assertEqual(chip.iconSize(), QSize(8, 8))
                    self.assertNotIn("●", chip.text())
                elif isinstance(chip, TagPill):
                    self.assertFalse(chip.name_button.icon().isNull())
                    self.assertEqual(chip.name_button.iconSize(), QSize(8, 8))
                    self.assertNotIn("●", chip.name_button.text())
        # 普通标签胶囊总高 28（QSS 内容高 26 + 上下描边 2）
        plain = QPushButton("● 测试")
        plain.setStyleSheet(tag_chip_style("#FF6B35", selected=True, compact=True))
        self.assertEqual(plain.sizeHint().height(), 28)
        # 自定义胶囊主体、图标都完整落在胶囊内，且图标在胶囊内垂直居中
        pill = dialog._host.findChild(TagPill)
        self.assertIsNotNone(pill)
        self.assertEqual(pill.height(), TagPill.HEIGHT)
        self.assertGreaterEqual(pill.name_button.height(), pill.name_button.sizeHint().height())
        self.assertLessEqual(pill.move_button.geometry().bottom(), pill.height() - 1)
        self.assertLessEqual(pill.delete_button.geometry().bottom(), pill.height() - 1)
        # 模拟全局 QPushButton 34px 高度样式：图标按钮仍保持 22x22 并居中，不被顶高偏移
        pill.setStyleSheet("QPushButton { min-height: 34px; max-height: 34px; }")
        _app().processEvents()
        for button in (pill.move_button, pill.delete_button):
            self.assertEqual((button.width(), button.height()), (22, 22))
            self.assertEqual(button.geometry().center().y(), pill.rect().center().y())
        dialog.close()
        dialog.deleteLater()

    def test_palette_create_rename_delete_group_and_move_tag(self) -> None:
        dialog = self._palette()
        changed: list[bool] = []
        dialog.changed.connect(lambda: changed.append(True))

        def fake_create(group_dialog):
            group_dialog.name_edit.setText("神作收藏")
            group_dialog._submit()
            return group_dialog.result()

        with patch.object(TagGroupNameDialog, "exec", fake_create):
            self.assertTrue(dialog._create_group())
        self.assertIsNotNone(self.store.find_tag_group("神作收藏"))
        self.assertIn("神作收藏", dialog.status_label.text())
        self.assertEqual(len(changed), 1)

        def fake_rename(group_dialog):
            group_dialog.name_edit.setText("我的收藏")
            group_dialog._submit()
            return group_dialog.result()

        with patch.object(TagGroupNameDialog, "exec", fake_rename):
            self.assertTrue(dialog._rename_group("我喜欢的"))
        self.assertEqual(self.store.find_tag("作画神回")["group"], "我的收藏")
        titles = [
            label.text()
            for label in dialog._host.findChildren(QLabel)
            if label.property("role") == "section"
        ]
        self.assertIn("我的收藏", titles)
        self.assertEqual(len(changed), 2)

        def fake_move(move_dialog):
            move_dialog.group_combo.setCurrentIndex(
                move_dialog.group_combo.findData("剧情神回")
            )
            move_dialog._submit()
            return move_dialog.result()

        with patch.object(TagGroupMoveDialog, "exec", fake_move):
            self.assertTrue(dialog._move_tag("作画神回", "我的收藏"))
        self.assertEqual(self.store.find_tag("作画神回")["group"], "剧情神回")
        self.assertIn("剧情神回", dialog.status_label.text())
        self.assertEqual(len(changed), 3)

        # 删除分组（不确认）：组内标签回到「自定义」，标签本身保留
        self.assertTrue(dialog._delete_group("剧情神回", confirm=False))
        self.assertIsNone(self.store.find_tag_group("剧情神回"))
        self.assertEqual(self.store.find_tag("作画神回")["group"], bm_mod.CUSTOM_GROUP)
        self.assertFalse(dialog._delete_group("剧情神回", confirm=False))
        self.assertEqual(len(changed), 4)

        # 删除自定义标签：被书签使用的拒绝并提示；未使用的成功
        dialog._delete_tag("神转折")
        self.assertIn("正被", dialog.status_label.text())
        self.assertIsNotNone(self.store.find_tag("神转折"))
        dialog._delete_tag("随便记")
        self.assertIsNone(self.store.find_tag("随便记"))
        self.assertIn("已删除自定义标签", dialog.status_label.text())
        dialog.deleteLater()


class TestMainWindowBookmarkWiring(_Base):
    def test_bookmark_meta_for_multi_season_work(self) -> None:
        work = {
            "id": "w2",
            "title": "Angel Beats 第二季",
            "series_title": "Angel Beats",
            "season": 2,
            "season_label": "第二季",
            "season_index": 2,
            "category": "tv",
            "path": str(self.root),
            "resources": [
                {
                    "kind": "video",
                    "type": "episode",
                    "rel": "02.mkv",
                    "name": "02.mkv",
                    "episode": 1,
                    "season": 2,
                }
            ],
        }
        target = self.root / "02.mkv"
        target.write_bytes(b"")
        meta = MainWindow._bookmark_meta_for(None, work, target)
        self.assertEqual(meta["anime"], "Angel Beats")
        self.assertEqual(meta["season"], "第二季")
        self.assertEqual(meta["season_index"], 2)
        self.assertEqual(meta["episode"], "S02E01")
        self.assertEqual(meta["work_id"], "w2")

    def test_play_bookmark_opens_tab_at_position(self) -> None:
        stub = MainWindow.__new__(MainWindow)
        stub.console = ConsoleWidget()
        stub._find_work_for_video = lambda path, work_id="": None
        stub.cfg = SimpleNamespace(library_index_path="")
        captured = {}
        stub._open_playback_tab = lambda work, target, start_ms=None, meta=None: captured.update(
            {"work": work, "target": target, "start_ms": start_ms, "meta": meta}
        )
        video = self.root / "01.mkv"
        video.write_bytes(b"")
        stub._play_bookmark(
            {
                "video_path": str(video),
                "position_ms": 83_000,
                "anime": "天使的心跳",
                "season": "第2季",
                "season_index": 2,
                "episode": "第01话",
                "work_id": "w2",
            }
        )
        self.assertEqual(captured["target"], video)
        self.assertEqual(captured["start_ms"], 83_000)
        self.assertEqual(captured["meta"]["anime"], "天使的心跳")
        self.assertEqual(captured["meta"]["season_index"], 2)

        # 视频不存在：不打开播放页
        captured.clear()
        stub._play_bookmark(
            {"video_path": str(self.root / "missing.mkv"), "position_ms": 1000}
        )
        self.assertEqual(captured, {})

    def test_main_window_has_bookmark_page_and_no_cleanup(self) -> None:
        cfg_path = self.root / "config.json"
        appdata = self.root / "appdata"
        appdata.mkdir()
        env = {"APPDATA": str(appdata), config_mod.ENV_CONFIG: str(cfg_path)}
        with patch.dict(os.environ, env):
            cfg = config_mod.Config.load()
            with patch.object(config_mod.Config, "load", return_value=cfg):
                window = MainWindow()
                try:
                    self.assertIn("bookmarks", window._tool_pages)
                    self.assertNotIn("cleanup", window._tool_pages)
                    self.assertFalse(hasattr(window, "cleanup_view"))
                    self.assertTrue(hasattr(window, "bookmark_view"))
                    self.assertEqual(window.bookmark_view.store, window.bookmarks)
                    self.assertIsNotNone(app_mod.find("bookmarks"))
                    # 切换到书签管理页
                    window._on_tool("bookmarks")
                    self.assertIs(window.stack.currentWidget(), window.bookmark_view)
                    self.assertEqual(window.topbar.tabs.tab_ids(), [])
                finally:
                    window.close()


if __name__ == "__main__":
    unittest.main()
