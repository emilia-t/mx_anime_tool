"""工作台页面布局回归：各工具页不再渲染冗余的顶部大标题 / 副说明。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from minxi.core import config as config_mod  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402

_APP: QApplication | None = None


def _app() -> QApplication:
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


class TestPageHeaders(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_tool_pages_have_no_title_or_lede_header(self) -> None:
        cfg_path = self.root / "config.json"
        appdata = self.root / "appdata"
        appdata.mkdir()
        env = {"APPDATA": str(appdata), config_mod.ENV_CONFIG: str(cfg_path)}
        with patch.dict(os.environ, env):
            cfg = config_mod.Config.load()
            with patch.object(config_mod.Config, "load", return_value=cfg):
                window = MainWindow()
                try:
                    window.resize(1280, 800)
                    window.show()
                    _app().processEvents()
                    keys = (
                        "rename",
                        "ainame",
                        "split",
                        "subcheck",
                        "subextract",
                        "anime",
                        "library",
                        "bookmarks",
                    )
                    for key in keys:
                        page = window._tool_pages[key]
                        roles = [
                            label.property("role")
                            for label in page.findChildren(QLabel)
                            if label.property("role") in ("title", "lede")
                        ]
                        self.assertEqual(roles, [], f"{key} 仍有顶部标题/副说明")
                    # 设置页保留标题
                    settings_roles = [
                        label.property("role")
                        for label in window.settings_view.findChildren(QLabel)
                        if label.property("role") == "title"
                    ]
                    self.assertEqual(settings_roles, ["title"])

                    # 重命名字幕页：指标条为紧凑样式，嵌入「AI 匹配」与「撤销上次」之间的动作行
                    rename = window.rename_view
                    self.assertEqual(rename.metrics.property("compact"), True)
                    self.assertEqual(rename.metrics.height(), 36)
                    self.assertEqual(rename.layout().indexOf(rename.metrics), -1)
                    self.assertIs(rename.metrics.parentWidget(), rename)
                    self.assertLess(
                        rename.ai_btn.geometry().right(), rename.metrics.geometry().left()
                    )
                    self.assertLess(
                        rename.metrics.geometry().right(), rename.undo_btn.geometry().left()
                    )

                    # 动漫管理页不再展示根目录 / 索引长文案，但保留「去设置…」入口
                    library = window.library_view
                    self.assertFalse(hasattr(library, "root_label"))
                    self.assertEqual(library.settings_btn.text(), "去设置…")
                    self.assertIsNotNone(library.settings_btn.parentWidget())
                finally:
                    window.close()


if __name__ == "__main__":
    unittest.main()
