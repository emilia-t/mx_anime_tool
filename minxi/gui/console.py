"""中下终端面板：输出区 + 单行输入 + 历史翻页。

它承载的是本工具自己的命令语言，不是系统 shell —— 这样 GUI 与 CLI
永远共用同一套内核，也避开了 Windows 上伪终端那一堆坑。

样式跟随主题（黑夜 / 白天）：等宽 12px、提示符 $ 用强调色、
命令蓝、成功青绿、提醒琥珀、错误红。切主题时把已输出的行按新配色重放。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QTextCharFormat,
    QTextCursor,
    QTextOption,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..core import logfile
from . import theme

LEVEL_TOKENS = {
    "info": "CONSOLE_TEXT",
    "muted": "CONSOLE_MUTED",
    "cmd": "CONSOLE_CMD",
    "ok": "CONSOLE_OK",
    "warn": "CONSOLE_WARN",
    "error": "CONSOLE_ERROR",
}
MAX_LINES = 5000


def level_color(level: str) -> QColor:
    token = LEVEL_TOKENS.get(level)
    return theme.qc(token) if token else theme.qc("TEXT_2")

HELP_TEXT = """可用命令
  rename match <字幕目录> --video-dir <视频目录> [-r] [--llm] [--apply --yes]
  rename scan <目录> [-r] [--ext ass,mkv]       扫描文件
  rename undo                                   撤销上一次改名
  rename journal                                查看执行记录
  ainame plan <路径…> --need "需求"              按需求起名（预演，不动盘）
  ainame run  <路径…> --need "需求" --yes         执行起名方案
            「把 A 换成 B」这类替换需求在本地直接算，不调用模型
    可选：--no-recursive 不进子目录，--ext ass,mkv 只处理这些类型（none 表示无后缀）
  split scan <字幕目录> [-r] [--mode auto|style|line|inline] [--out 目录]
  split run  <字幕目录> [--langs zh,ja] [--strip-fonts] [--overwrite] --yes
  subcheck scan <视频目录> [-r] [--csv 文件]     检查每个视频有没有字幕
  subcheck search "作品名" [--source assrt,dmhy]  在线搜字幕
  subcheck grab "作品名" --index N --video-dir 目录 --yes
  subextract <目录> [--json]                    递归提取目录下所有 .mkv 的内嵌字幕到同目录
            输出：基础名.extractmx.语言代码.扩展名（如 anime[01].extractmx.jp.ass）
            多流重名加 .s01/.s02；目标已存在则跳过不覆盖；语言未知用 .cc
  anime search <关键词…> [--source all] [--limit 20]      多站搜索动漫 BT 资源
  anime get  <关键词…> --index N [--save 目录] --yes       取第 N 条结果并下载
  anime add  <种子路径|URL|magnet:> [--save 目录] --yes    直接下载种子 / 链接
            可选：--engine builtin|bitcomet（默认按设置）
  library scan [--tv 目录] [--movie 目录]        只读扫描番剧 / 剧场版根目录
  library build [--mode local|ai] --yes         构建独立索引（默认只预演）
  library fetch-meta [--all] --yes              从 Bangumi 补全 / 重拉元数据
  library bind-meta <作品标题或id> <Bangumi条目id> --yes
  library unbind-meta <作品标题或id> --yes       解除元数据绑定
  library search <关键词…> [--category all|tv|movie]
            在已构建的索引里搜索作品；各子命令均可加 --json
  warehouse list [--type all|tv|movie] [--query 关键词]   列出动漫仓库作品
  warehouse show <作品标题或id>                 查看作品情报卡详情
  warehouse history                             查看观看历史
  bookmarks list [--view anime|group] [--query 关键词] [--tag 标签] [--group 分组]
  bookmarks search <关键词>                     搜索书签（按 ID / 动漫 / 标签 / 备注）
  bookmarks show <id>                           查看单条书签详情
  bookmarks edit <id> [--tags …] [--note …] [--group …] [--time …]
  bookmarks delete <id> --yes                   删除书签
  bookmarks jump <id>                           输出跳转目标（视频路径 + 时间点）
  bookmarks groups | tags | tag-groups          分组 / 标签 / 标签分组管理
  doctor                                        环境自检
  ui                                            打开图形界面
  clear                                         清空终端
  help                                          显示这段说明
提示：界面上的每个按钮都会对应这里的一条等价命令。"""


_NEEDS_QUOTE = ' \t"&|<>^()'


def _quote_argv(argv: list[str]) -> str:
    """把参数拼成能直接粘回终端的一条命令。

    cmd 与 PowerShell 都用 ``""`` 表示参数里的一个双引号，所以含空格或引号的
    参数用双引号包起来、内部的 ``"`` 写成 ``""``。
    """
    parts: list[str] = []
    for item in argv:
        text = str(item)
        if not text:
            parts.append('""')
        elif any(char in text for char in _NEEDS_QUOTE):
            parts.append('"' + text.replace('"', '""') + '"')
        else:
            parts.append(text)
    return " ".join(parts)


class ConsoleWidget(QWidget):
    submitted = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("consolePane")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._history: list[str] = []
        self._cursor = 0
        self._lines: list[tuple[str, str]] = []

        mono = theme.ui_font(12, mono=True)

        self.output = QPlainTextEdit(self)
        self.output.setObjectName("console")
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(5000)
        self.output.setFrameShape(QFrame.Shape.NoFrame)
        self.output.setFont(mono)
        self.output.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.output.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.output.document().setDocumentMargin(0)
        self.output.setPlaceholderText("命令输出会显示在这里")

        self.prompt = QLabel("$", self)
        self.prompt.setObjectName("termPrompt")
        self.prompt.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.input = QLineEdit(self)
        self.input.setObjectName("termInput")
        self.input.setFont(mono)
        self.input.setPlaceholderText("输入命令后回车；输入 help 查看用法")
        self.input.returnPressed.connect(self._on_return)
        self.input.installEventFilter(self)

        bar = QWidget(self)
        bar.setObjectName("termBar")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        bar.setFixedHeight(39)
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(14, 0, 14, 0)
        bar_layout.setSpacing(6)
        bar_layout.addWidget(self.prompt, 0)
        bar_layout.addWidget(self.input, 1)

        out_wrap = QVBoxLayout()
        out_wrap.setContentsMargins(14, 12, 14, 8)
        out_wrap.setSpacing(0)
        out_wrap.addWidget(self.output)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(out_wrap, 1)
        layout.addWidget(bar, 0)

    def _insert_line(self, text: str, level: str) -> None:
        cursor = self.output.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)

        fmt = QTextCharFormat()
        fmt.setForeground(level_color(level))

        if level == "cmd" and text.startswith("$ "):
            prompt_fmt = QTextCharFormat(fmt)
            prompt_fmt.setForeground(theme.qc("TEAL"))
            prompt_fmt.setFontWeight(QFont.Weight.Bold)
            cursor.insertText("$", prompt_fmt)
            cursor.insertText(" " + text[2:], fmt)
        else:
            cursor.insertText(text, fmt)
        cursor.insertText("\n", fmt)

        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.output.setTextCursor(cursor)
        self.output.ensureCursorVisible()

    def write(self, text: str, level: str = "info") -> None:
        self._lines.append((text, level))
        if len(self._lines) > MAX_LINES:
            del self._lines[: len(self._lines) - MAX_LINES]
        self._insert_line(text, level)
        logfile.write(level, text)

    def refresh_theme(self) -> None:
        """按当前主题把历史输出重放一遍（颜色随模式变化，文本不丢）。"""
        self.output.clear()
        for text, level in self._lines:
            self._insert_line(text, level)

    def echo(self, argv: list[str]) -> None:
        self.write(f"$ minxi {_quote_argv(argv)}", "cmd")

    def focus_input(self) -> None:
        self.input.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.input.selectAll()

    def _on_return(self) -> None:
        text = self.input.text().strip()
        self.input.clear()
        if not text:
            return
        self._history.append(text)
        self._cursor = len(self._history)

        lowered = text.lower()
        if lowered in {"help", "?"}:
            self.write("$ " + text, "cmd")
            self.write(HELP_TEXT)
            return
        if lowered in {"clear", "cls"}:
            self.output.clear()
            self._lines.clear()
            return

        self.submitted.emit(text)

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 命名
        if obj is self.input and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Up:
                self._recall(-1)
                return True
            if key == Qt.Key.Key_Down:
                self._recall(1)
                return True
        return super().eventFilter(obj, event)

    def _recall(self, step: int) -> None:
        if not self._history:
            return
        self._cursor = max(0, min(len(self._history), self._cursor + step))
        if self._cursor == len(self._history):
            self.input.clear()
        else:
            self.input.setText(self._history[self._cursor])
