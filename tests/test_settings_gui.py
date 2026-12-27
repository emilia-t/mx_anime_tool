"""设置页界面测试（offscreen）：自动保存去掉底部保存按钮、AI 测试移入在线 AI 服务区、配置文件迁移按钮。"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QPoint, Signal  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from minxi.core import config as config_mod  # noqa: E402
from minxi.gui import settings_view as settings_mod  # noqa: E402
from minxi.gui.console import ConsoleWidget  # noqa: E402
from minxi.gui.settings_view import SettingsView  # noqa: E402

_APP: QApplication | None = None


def _app() -> QApplication:
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


class _FakeTask(QObject):
    """替换真实线程任务：只记录传入的请求，不发起网络调用。"""

    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, fn=None) -> None:
        super().__init__()
        self.fn = fn
        self.started = False

    def start(self) -> None:
        self.started = True


class TestSettingsView(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self.view = SettingsView(config_mod.Config(), ConsoleWidget())
        self.view.resize(1100, 900)
        self.view.show()
        _app().processEvents()

    def tearDown(self) -> None:
        self.view.close()
        self.view.deleteLater()
        _app().processEvents()

    def test_bottom_save_button_removed_and_test_button_moved_into_ai_section(self) -> None:
        buttons = [button.text() for button in self.view.findChildren(QPushButton)]
        self.assertNotIn("保存文件设置", buttons)
        self.assertFalse(hasattr(self.view, "save_btn"))
        # 测试AI连接按钮在在线 AI 服务区，与输入框同列对齐，并位于文件位置之前
        self.assertEqual(self.view.test_btn.text(), "测试AI连接")
        test_pos = self.view.test_btn.mapTo(self.view, QPoint(0, 0))
        base_pos = self.view.base_edit.mapTo(self.view, QPoint(0, 0))
        log_pos = self.view.log_edit.mapTo(self.view, QPoint(0, 0))
        self.assertEqual(test_pos.x(), base_pos.x())
        self.assertGreater(test_pos.y(), base_pos.y())
        self.assertLess(test_pos.y(), log_pos.y())

    def test_test_connection_reports_inside_ai_section(self) -> None:
        with patch.dict(os.environ, {"MINXI_LLM_API_KEY": ""}):
            self.view.base_edit.setText("https://api.example.com/v1")
            self.view.model_edit.setText("demo-model")
            self.view.key_edit.setText("")
            self.view.test()
            self.assertIn("API Key", self.view.ai_status.text())
            self.assertEqual(self.view.status.text(), "")

        self.view.key_edit.setText("sk-test")
        created: list[_FakeTask] = []

        def make_task(fn=None):
            task = _FakeTask(fn)
            created.append(task)
            return task

        with patch.object(settings_mod, "Task", make_task), patch.dict(
            os.environ, {"MINXI_LLM_API_KEY": ""}
        ):
            self.view.test()
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].started)
        self.assertFalse(self.view.test_btn.isEnabled())
        self.assertIn("正在连接", self.view.ai_status.text())

        self.view._on_test_ok("连接成功 · demo-model · 12ms")
        self.assertTrue(self.view.test_btn.isEnabled())
        self.assertIn("连接成功", self.view.ai_status.text())
        self.assertEqual(self.view.status.text(), "")

        self.view.test_btn.setEnabled(False)
        self.view._on_test_fail("timeout")
        self.assertTrue(self.view.test_btn.isEnabled())
        self.assertIn("连接失败", self.view.ai_status.text())

    def test_config_migrate_button_enabled_only_when_path_changed(self) -> None:
        current = str(config_mod.config_path())
        moved = Path(current).with_name("config-moved-test.json").as_posix()
        self.assertFalse(self.view.cfg_apply_btn.isEnabled())
        self.view.cfg_edit.setText(moved)
        self.assertTrue(self.view.cfg_apply_btn.isEnabled())
        with patch.object(self.view, "_save", return_value=True) as save:
            self.assertTrue(self.view._apply_config_path())
        save.assert_called_once_with(auto=False)

        self.view.cfg_edit.setText(current)
        self.assertFalse(self.view.cfg_apply_btn.isEnabled())
        with patch.object(self.view, "_save", return_value=True) as save:
            self.assertFalse(self.view._apply_config_path())
        save.assert_not_called()
        self.assertIn("没有变化", self.view.status.text())

    def test_sections_use_cards_and_compact_copy(self) -> None:
        from PySide6.QtWidgets import QFrame, QLabel

        cards = self.view.findChildren(QFrame, "settingsCard")
        self.assertEqual(len(cards), 6)
        titles = [
            label.text()
            for card in cards
            for label in card.findChildren(QLabel)
            if label.property("role") == "cardTitle"
        ]
        self.assertEqual(
            titles,
            [
                "界面大小",
                "在线 AI 服务",
                "文件位置",
                "动漫管理",
                "播放器设置",
                "下载器设置",
            ],
        )
        # 字段标签统一走弱化的 fieldCaption 样式
        captions = [
            label.text()
            for label in self.view.findChildren(QLabel, "fieldCaption")
        ]
        for name in ("接口地址", "模型名称", "日志目录", "配置文件", "超分辨率", "实时补帧"):
            self.assertIn(name, captions)
        # 旧的逐条长说明已移除，说明文字保持精简
        hints = [
            label.text()
            for label in self.view.findChildren(QLabel)
            if label.property("role") == "hint"
        ]
        self.assertFalse(any("实时补帧必然带来" in text for text in hints))
        self.assertFalse(any("高光钳制 → 超采样放大" in text for text in hints))

    def test_player_seek_seconds_defaults_to_10_and_saves(self) -> None:
        self.assertEqual(self.view.player_seek_seconds.value(), 10)
        self.assertEqual(self.view.player_seek_seconds.suffix(), " 秒")
        self.assertFalse(self.view.has_unsaved_changes())
        self.view.player_seek_seconds.setValue(15)
        self.assertTrue(self.view.has_unsaved_changes())
        with patch.object(self.view.cfg, "save") as save:
            self.view._save(auto=False)
        save.assert_called_once()
        self.assertEqual(self.view.cfg.player_seek_seconds, 15)
        self.assertEqual(self.view.player_seek_seconds.value(), 15)
        self.assertFalse(self.view.has_unsaved_changes())

    def test_ui_scale_tiers_are_five_steps(self) -> None:
        self.assertEqual(
            [percent for percent in self.view.scale_buttons],
            [100, 115, 130, 145, 160],
        )
        self.assertEqual(
            [button.text() for button in self.view.scale_buttons.values()],
            ["100%", "115%", "130%", "145%", "160%"],
        )
        # 已移除的旧档位不再出现在界面按钮中
        labels = [button.text() for button in self.view.findChildren(QPushButton)]
        for stale in ("175%", "200%", "250%", "300%"):
            self.assertNotIn(stale, labels)
        self.assertTrue(self.view.scale_buttons[100].isChecked())

        with patch.object(self.view.cfg, "save") as save:
            self.view.scale_buttons[145].click()
        save.assert_called_once()
        self.assertEqual(self.view.cfg.ui_scale, 145)
        self.assertTrue(self.view.scale_buttons[145].isChecked())
        self.assertFalse(self.view.scale_buttons[100].isChecked())
        self.assertIn("145%", self.view.scale_current.text())
        self.assertTrue(self.view.scale_restart_btn.isVisible())


if __name__ == "__main__":
    unittest.main()
