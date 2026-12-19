"""ASS / SSA 字幕文件的解析与重写。

只做两件事：读得准、写得回。

* **读**：按 `[段]` 切分，Events 的 Text 字段允许出现逗号，所以必须按
  `Format:` 声明的字段数切分（`str.split(",", n-1)`），不能直接 split(",")。
  字段顺序以 Format 行为准，不假设固定位置——SSA v4 和 ASS v4+ 的 Events
  与 Styles 字段就不同（v4 用 `Marked` 而不是 `Layer`）。
* **写**：原始行全部保留，只替换 Styles / Events 两段的正文。注释、`[Fonts]`、
  `[Graphics]`、文件编码和换行符都原样带回去——字幕文件里内嵌字体的段
  动辄几 MB，重建整个文件既慢又容易丢东西。

编码识别与换行处理在 :mod:`textio` 里，这里只管结构。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import textio

# 事件行的前缀。Picture/Sound/Movie/Command 不是字幕文本，拆分时要全量保留。
EVENT_KINDS = ("dialogue", "comment", "picture", "sound", "movie", "command")
TEXT_KINDS = ("dialogue", "comment")

_SECTION = re.compile(r"^\s*\[(.+?)\]\s*$")
_STYLE_SECTIONS = {"v4+ styles", "v4 styles", "v4++ styles"}


def _decode(raw: bytes) -> tuple[str, str, bool]:
    """兼容旧调用点：直接转交 textio。"""
    return textio.decode(raw)


@dataclass
class StyleLine:
    name: str
    raw: str
    values: dict[str, str] = field(default_factory=dict)


@dataclass
class Event:
    kind: str                      # 小写：dialogue / comment / ...
    values: dict[str, str]         # 字段名 → 值，顺序即 Format 顺序
    order: int = 0

    @property
    def text(self) -> str:
        return self.values.get("Text", "")

    @text.setter
    def text(self, value: str) -> None:
        self.values["Text"] = value

    @property
    def style(self) -> str:
        return self.values.get("Style", "")

    @property
    def is_text(self) -> bool:
        return self.kind in TEXT_KINDS


class AssFile:
    """一份字幕文件的内存表示。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lines: list[str] = []
        self.encoding = "utf-8"
        self.bom = False
        self.newline = "\n"
        self.events_format: list[str] = []
        self.style_format: list[str] = []
        self.styles: list[StyleLine] = []
        self.events: list[Event] = []

    # ------------------------------------------------------------------ 解析

    @classmethod
    def parse(cls, path: Path) -> "AssFile":
        self = cls(path)
        text, encoding, bom = _decode(path.read_bytes())
        self.encoding = encoding
        self.bom = bom
        self.newline = "\r\n" if "\r\n" in text else "\n"
        self.lines = text.replace("\r\n", "\n").split("\n")

        section = ""
        for index, line in enumerate(self.lines):
            header = _SECTION.match(line)
            if header:
                section = header.group(1).strip().lower()
                continue

            stripped = line.strip()
            if not stripped:
                continue

            if stripped.lower().startswith("format:"):
                fields = [x.strip() for x in stripped[7:].split(",")]
                if section == "events" and not self.events_format:
                    self.events_format = fields
                elif section in _STYLE_SECTIONS and not self.style_format:
                    self.style_format = fields
                continue

            if section in _STYLE_SECTIONS and stripped.lower().startswith("style:"):
                values = _split_fields(stripped[6:].strip(), self.style_format)
                name = values.get("Name") or next(iter(values.values()), "")
                self.styles.append(StyleLine(name=name, raw=line.rstrip(), values=values))
                continue

            if section == "events" or self.events_format:
                kind, sep, payload = stripped.partition(":")
                kind = kind.strip().lower()
                if sep and kind in EVENT_KINDS:
                    values = _split_fields(payload.strip(), self.events_format)
                    self.events.append(
                        Event(kind=kind, values=values, order=len(self.events))
                    )
        return self

    # ------------------------------------------------------------------ 重写

    def render(
        self,
        events: list[Event],
        styles: list[StyleLine],
        drop_sections: tuple[str, ...] = (),
    ) -> str:
        """用给定的事件与样式重建全文，其余行原样保留。

        ``drop_sections`` 里的段（小写名，如 ``"fonts"``）整段丢弃——拆字幕时
        ``[Fonts]`` 内嵌字体动辄几 MB，N 份输出就是 N 倍体积。
        """
        out: list[str] = []
        index = 0
        total = len(self.lines)

        while index < total:
            line = self.lines[index]
            header = _SECTION.match(line)
            if header is None:
                out.append(line)
                index += 1
                continue

            name = header.group(1).strip().lower()
            end = index + 1
            while end < total and _SECTION.match(self.lines[end]) is None:
                end += 1
            body = self.lines[index + 1 : end]

            if name in drop_sections:
                index = end
                continue

            out.append(line)
            tail = _tail_blanks(body)
            if name == "events":
                fmt = _format_line(body) or _format_of(self.events_format)
                if fmt:
                    out.append(fmt)
                out.extend(self._render_event(event) for event in events)
            elif name in _STYLE_SECTIONS:
                fmt = _format_line(body) or _format_of(self.style_format)
                if fmt:
                    out.append(fmt)
                out.extend(style.raw for style in styles)
            else:
                out.extend(body)
                tail = 0
            if tail:
                # 段与段之间的空行、文件结尾的换行都原样留住
                out.extend([""] * tail)

            index = end

        text = self.newline.join(out)
        return text if text.endswith(self.newline) else text + self.newline

    def _render_event(self, event: Event) -> str:
        if not self.events_format:
            return f"{event.kind.capitalize()}: " + ",".join(event.values.values())
        payload = ",".join(event.values.get(name, "") for name in self.events_format)
        return f"{event.kind.capitalize()}: {payload}"

    def write(self, target: Path, text: str) -> None:
        textio.write(target, text, self.encoding, self.bom, self.newline)


def _tail_blanks(body: list[str]) -> int:
    """段尾有几个空行。重建 Events/Styles 正文时要把它们补回去。"""
    count = 0
    for line in reversed(body):
        if line.strip():
            break
        count += 1
    return count


def _format_line(body: list[str]) -> str | None:
    for line in body:
        if line.strip().lower().startswith("format:"):
            return line
    return None


def _format_of(fields: list[str]) -> str | None:
    return "Format: " + ", ".join(fields) if fields else None


def _split_fields(payload: str, fields: list[str]) -> dict[str, str]:
    """按 Format 字段数切分。Text 里含逗号时，多余的部分全部归入最后一列。"""
    if not fields:
        return {"Text": payload}
    parts = payload.split(",", len(fields) - 1)
    if len(parts) < len(fields):
        parts += [""] * (len(fields) - len(parts))
    return dict(zip(fields, (part.strip() for part in parts)))
