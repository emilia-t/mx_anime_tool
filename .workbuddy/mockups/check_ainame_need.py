"""离屏自检：文件批量重命名AI 的自定义需求输入框（120 字上限 + 两行高度）。"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = Path(tempfile.mkdtemp(prefix="mx_ainame_need_"))
os.environ["APPDATA"] = str(tmp / "appdata")
os.environ["MINXI_CONFIG"] = str(tmp / "config.json")
os.makedirs(os.environ["APPDATA"], exist_ok=True)

from PySide6.QtCore import QEventLoop, QTimer, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import config as config_mod  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.ainame_view import AiRenameView  # noqa: E402
from minxi.gui.console import ConsoleWidget  # noqa: E402

app = QApplication(sys.argv[:1])
theme.apply_theme(app, "dark")
view = AiRenameView(ConsoleWidget(), config_mod.Config.load())
view.resize(1100, 620)
view.show()


def pump(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


pump(150)
edit = view.need_edit
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {name} :: {detail}")
    if not ok:
        failures.append(name)


# 1) 两行文字高度：高度 = 字体两行 + 边距 + 边框 + 余量，比单行输入框（34px）高
line_h = edit.fontMetrics().lineSpacing()
expected_h = line_h * 2 + 5 * 2 + 2 + 2
check("two-line height", edit.height() == expected_h and edit.height() >= 40,
      f"height={edit.height()} expected={expected_h} line={line_h}")
check("default counter", view.counter.text() == "0/120", view.counter.text())

# 2) 两行文本完整显示且不出现滚动条
edit.setPlainText("第一行需求内容\n第二行需求内容")
pump(80)
check("two lines fit without scrollbar",
      edit.verticalScrollBar().maximum() == 0 and not edit.verticalScrollBar().isVisible(),
      f"scrollmax={edit.verticalScrollBar().maximum()}")
check("counter updates", view.counter.text() == "15/120", view.counter.text())

# 3) 超过两行保持两行高度、可滚动
edit.setPlainText("这是一段很长的自定义需求" * 10)
pump(80)
check("long text keeps two-line height",
      edit.height() == expected_h and edit.verticalScrollBar().maximum() > 0,
      f"height={edit.height()} scrollmax={edit.verticalScrollBar().maximum()}")

# 4) 120 字限制：setText / 粘贴 / 键盘输入都截断
edit.setPlainText("改" * 150)
pump(60)
check("setPlainText truncates to 120", len(edit.text()) == 120, str(len(edit.text())))
check("counter at limit", view.counter.text() == "120/120", view.counter.text())
edit.clear()
edit.setFocus()
pump(20)
QTest.keyClicks(edit, "a" * 125)
pump(60)
check("typing truncates to 120", len(edit.text()) == 120, str(len(edit.text())))
edit.setPlainText("字" * 120)
pump(40)
check("120 chars accepted intact", len(edit.text()) == 120 and edit.text() == "字" * 120)

# 5) 回车触发分析信号（不换行）；Shift+回车换行
calls: list[int] = []
edit.returnPressed.connect(lambda: calls.append(1))
edit.setPlainText("把 A 换成 B")
edit.setFocus()
pump(20)
QTest.keyClick(edit, Qt.Key.Key_Return)
check("enter triggers returnPressed without newline",
      calls == [1] and edit.text() == "把 A 换成 B", f"calls={calls} text={edit.text()!r}")
QTest.keyClick(edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
pump(25)
check("shift+enter inserts newline", "\n" in edit.text(), repr(edit.text()))

# 6) 历史需求仍可填回并全选
view.cfg.ainame_history = ["把「异世界舅舅」加到集号前面"]
view._fill_history()
view._use_history(0)
pump(30)
check("history fill works", edit.text() == "把「异世界舅舅」加到集号前面", edit.text())
check("selectAll works", edit.textCursor().selectedText() == edit.text(),
      edit.textCursor().selectedText()[:20])

print("FAILURES:", failures)
view.close()
raise SystemExit(1 if failures else 0)
