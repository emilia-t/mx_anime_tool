"""动漫仓库右侧详情面板（滑入抽屉）。

面板作为终端坞（``MainWindow.dock``）的子控件覆盖在其上：尺寸与终端完全一致，
拖动内容区与终端之间的分隔条时随终端一起伸缩；选中卡片时从终端右侧向左推入，
点左上角按钮时向右推走收起。所有颜色都在绘制 / 刷新时从 ``theme`` 读取，
切夜航 / 白昼时由主窗口调用 ``refresh_theme()`` 同步。
"""

from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from ..core import library as library_mod
from ..core import watch as watch_mod
from . import theme
from .library_cards import (
    COVER_H,
    COVER_W,
    _FALLBACK_BOTTOM,
    _FALLBACK_TOP,
    _ICON_MOVIE,
    _ICON_TV,
    _cover_pixmap,
    _draw_type_icon,
    _monogram,
    _score_text,
    display_orig,
    display_title,
    unit_text,
)
from .library_view import _video_desc

_ALIGN_LEFT = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
_ALIGN_RIGHT = int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)


# ------------------------------------------------------------------ 顶部收起键


class _CollapseButton(QAbstractButton):
    """详情面板左上角的收起键：自绘圆角方框 + 向右箭头。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setToolTip("收起详情")
        self.setAccessibleName("收起详情")
        self._hover = False

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        if self.isDown():
            fill = QColor(theme.qc("BTN_PRESSED_BG"))
            border = theme.qc("LINE_2")
        elif self._hover:
            fill = QColor(theme.qc("BTN_HOVER_BG"))
            border = theme.qc("BTN_HOVER_LINE")
        elif self.hasFocus():
            fill = QColor(0, 0, 0, 0)
            border = theme.qc("BTN_FOCUS_LINE")
        else:
            fill = QColor(0, 0, 0, 0)
            border = theme.qc("DOCK_LINE")
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, 7.0, 7.0)

        pen = QPen(theme.qc("DOCK_TITLE") if self._hover else theme.qc("MUTED"), 1.7)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        cx = self.width() / 2.0 - 0.2
        cy = self.height() / 2.0
        painter.drawPolyline(
            QPolygonF(
                [
                    QPointF(cx - 2.0, cy - 4.8),
                    QPointF(cx + 2.8, cy),
                    QPointF(cx - 2.0, cy + 4.8),
                ]
            )
        )
        painter.end()


# ------------------------------------------------------------------ 小组件


class _TypeBadge(QWidget):
    """番剧 / 剧场版 胶囊角标（随主题取色）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._category = library_mod.CATEGORY_TV
        self._font = theme.ui_font(10.5, 600)
        self.setFixedHeight(22)
        self._measure()

    @property
    def _label(self) -> str:
        return "剧场版" if self._category == library_mod.CATEGORY_MOVIE else "番剧"

    def _measure(self) -> None:
        width = 8 + 9 + 4 + QFontMetrics(self._font).horizontalAdvance(self._label) + 8
        self.setFixedWidth(int(round(width)))

    def set_category(self, category: str) -> None:
        self._category = (
            library_mod.CATEGORY_MOVIE
            if category == library_mod.CATEGORY_MOVIE
            else library_mod.CATEGORY_TV
        )
        self._measure()
        self.update()

    def refresh_theme(self) -> None:
        self._font = theme.ui_font(10.5, 600)
        self._measure()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        is_movie = self._category == library_mod.CATEGORY_MOVIE
        accent = theme.qc("AMBER") if is_movie else theme.qc("TEAL")
        fill = QColor(accent)
        fill.setAlphaF(0.14 if theme.is_light() else 0.16)
        line = QColor(accent)
        line.setAlphaF(0.45)
        height = float(self.height())
        width = float(self.width())
        painter.setPen(QPen(line, 1.0))
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(0.5, 0.5, width - 1.0, height - 1.0), 6.0, 6.0)
        _draw_type_icon(painter, 8.0, (height - 10.0) / 2.0, 10.0, self._category, accent)
        painter.setFont(self._font)
        painter.setPen(accent)
        painter.drawText(
            QRectF(8.0 + 9.0 + 4.0, 0.0, width - 21.0, height), _ALIGN_LEFT, self._label
        )
        painter.end()


class _DetailCover(QWidget):
    """详情面板里的 92×129 圆角封面（复用卡片封面缓存）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(COVER_W, COVER_H)
        self._file: Path | None = None
        self._category = library_mod.CATEGORY_TV
        self._monogram = "?"

    def set_work(self, work: dict, index_path: Path) -> None:
        meta = work.get("metadata") if isinstance(work.get("metadata"), dict) else {}
        self._file = library_mod.cover_path(index_path, meta) if meta else None
        self._category = (
            library_mod.CATEGORY_MOVIE
            if work.get("category") == library_mod.CATEGORY_MOVIE
            else library_mod.CATEGORY_TV
        )
        self._monogram = _monogram(display_title(work))
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        rect = QRectF(0.0, 0.0, self.width(), self.height())
        clip = QPainterPath()
        clip.addRoundedRect(rect, 10.0, 10.0)
        painter.save()
        painter.setClipPath(clip)

        pixmap = None
        if self._file is not None:
            try:
                dpr = float(self.devicePixelRatioF() or 1.0)
            except AttributeError:
                dpr = 1.0
            pixmap = _cover_pixmap(self._file, COVER_W, COVER_H, dpr)
        if pixmap is not None:
            painter.drawPixmap(rect.toRect(), pixmap)
        else:
            gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
            gradient.setColorAt(0.0, _FALLBACK_TOP)
            gradient.setColorAt(1.0, _FALLBACK_BOTTOM)
            painter.fillRect(rect, gradient)
            glow = QColor(_ICON_MOVIE if self._category == library_mod.CATEGORY_MOVIE else _ICON_TV)
            center = QPointF(rect.left() + rect.width() * 0.18, rect.top() + rect.height() * 0.06)
            radial = QRadialGradient(center, rect.width() * 1.05)
            glow_center = QColor(glow)
            glow_center.setAlphaF(0.30)
            glow_edge = QColor(glow)
            glow_edge.setAlphaF(0.0)
            radial.setColorAt(0.0, glow_center)
            radial.setColorAt(1.0, glow_edge)
            painter.fillRect(rect, radial)

            mono_size = 34 if len(self._monogram) > 1 else 42
            painter.setFont(theme.ui_font(mono_size, 800))
            painter.setPen(QColor(232, 240, 246, 40))
            painter.drawText(
                QRectF(rect.left(), rect.top() - 6.0, rect.width(), rect.height() - 10.0),
                int(Qt.AlignmentFlag.AlignCenter),
                self._monogram,
            )
            painter.setFont(theme.ui_font(9, 500, spacing=0.8))
            painter.setPen(QColor(232, 240, 246, 88))
            painter.drawText(
                QRectF(rect.left(), rect.bottom() - 26.0, rect.width(), 16.0),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                "暂无封面",
            )
        painter.restore()
        painter.end()


class _StatTile(QWidget):
    """一格概览数据：小标题 + 等宽大数字。"""

    def __init__(self, caption: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.caption = caption
        self.value = "—"
        self.tone = "TEXT"
        self.setMinimumHeight(56)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_value(self, value: str, tone: str = "TEXT") -> None:
        self.value = value
        self.tone = tone
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        width = float(self.width())
        height = float(self.height())
        path = QPainterPath()
        path.addRoundedRect(QRectF(0.0, 0.0, width, height), 10.0, 10.0)
        painter.fillPath(path, theme.qc("PANEL"))
        painter.setPen(QPen(theme.qc("CARD_LINE"), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(0.5, 0.5, width - 1.0, height - 1.0), 10.0, 10.0)

        painter.setFont(theme.ui_font(10, 500, spacing=0.3))
        painter.setPen(theme.qc("MUTED"))
        painter.drawText(QRectF(10.0, 8.0, width - 20.0, 14.0), _ALIGN_LEFT, self.caption)

        value_font = theme.ui_font(14, 600)
        metrics = QFontMetrics(value_font)
        painter.setFont(value_font)
        painter.setPen(theme.qc(self.tone))
        text = metrics.elidedText(str(self.value), Qt.TextElideMode.ElideRight, max(10, int(width - 20)))
        painter.drawText(QRectF(10.0, 24.0, width - 20.0, 22.0), _ALIGN_LEFT, text)
        painter.end()


class _StatsGrid(QWidget):
    """六格概览：正片 / 字幕覆盖 / 资源 / 附属文件 / CD 专辑 / 体积。"""

    _SPECS = (
        ("unit", "正片"),
        ("sub", "字幕覆盖"),
        ("resources", "资源"),
        ("accessories", "附属文件"),
        ("cd", "CD 专辑"),
        ("size", "体积"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        self._tiles: dict[str, _StatTile] = {}
        for index, (key, caption) in enumerate(self._SPECS):
            tile = _StatTile(caption, self)
            grid.addWidget(tile, index // 3, index % 3)
            self._tiles[key] = tile

    def set_work(self, work: dict) -> None:
        stats = work.get("stats") if isinstance(work.get("stats"), dict) else {}
        category = (
            library_mod.CATEGORY_MOVIE
            if work.get("category") == library_mod.CATEGORY_MOVIE
            else library_mod.CATEGORY_TV
        )
        unit = self._tiles["unit"]
        unit.caption = "剧场版" if category == library_mod.CATEGORY_MOVIE else "正片"
        unit.set_value(unit_text(stats))

        have = int(stats.get("subtitle_video_count") or 0)
        total = int(stats.get("video_count") or 0)
        if total > 0:
            sub_text = f"{have}/{total}"
            if have >= total:
                sub_tone = "TEAL"
            elif have > 0:
                sub_tone = "AMBER"
            else:
                sub_tone = "FAINT"
        else:
            sub_text = "—"
            sub_tone = "FAINT"
        self._tiles["sub"].set_value(sub_text, sub_tone)
        self._tiles["resources"].set_value(str(int(stats.get("resource_count") or 0)))
        self._tiles["accessories"].set_value(str(int(stats.get("accessory_count") or 0)))
        self._tiles["cd"].set_value(str(int(stats.get("cd_album_count") or 0)))
        size = float(stats.get("total_size") or 0)
        self._tiles["size"].set_value(library_mod.human_size(size) if size > 0 else "—")
        for tile in self._tiles.values():
            tile.update()

    def refresh_theme(self) -> None:
        for tile in self._tiles.values():
            tile.update()


# ------------------------------------------------------------------ 资源清单


class _ResourceList(QWidget):
    """自绘资源清单：按类型分组，组头带色条与计数，行内显示名称 / 说明 / 体积。"""

    video_activated = Signal(str)

    HEADER_H = 32
    ROW_H = 46

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._entries: list[tuple] = []
        self._playable: dict[int, str] = {}
        self._hover = -1
        self._total_h = 0

    def set_work(self, work: dict, watch: watch_mod.WatchStore | None = None) -> None:
        self._entries = self._build_entries(work, watch)
        self._hover = -1
        self._total_h = sum(
            self.HEADER_H if entry[0] == "header" else self.ROW_H for entry in self._entries
        )
        self.setFixedHeight(max(self._total_h, 1))
        self.setVisible(bool(self._entries))
        self.updateGeometry()
        self.update()

    def has_entries(self) -> bool:
        return bool(self._entries)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(240, self._total_h)

    def _build_entries(
        self, work: dict, watch: watch_mod.WatchStore | None = None
    ) -> list[tuple]:
        entries: list[tuple] = []
        self._playable = {}
        resources = [r for r in work.get("resources") or [] if isinstance(r, dict)]
        accessories = [a for a in work.get("accessories") or [] if isinstance(a, dict)]
        by_id = {str(r.get("id")): r for r in resources if r.get("id")}
        raw_root = str(work.get("path") or "").strip()
        root = Path(raw_root) if raw_root else Path(".")
        play_root = Path(raw_root) if raw_root else None

        groups: dict[str, list[dict]] = {}
        for res in resources:
            groups.setdefault(str(res.get("type") or "other"), []).append(res)
        order = {name: idx for idx, name in enumerate(library_mod.TYPE_LABELS)}
        for key in sorted(groups, key=lambda k: (order.get(k, len(order)), k)):
            items = groups[key]
            if key == library_mod.TYPE_EPISODE:
                items = sorted(items, key=_episode_sort_key)
            elif key == library_mod.TYPE_MOVIE:
                items = sorted(items, key=lambda r: str(r.get("rel") or ""))
            label = library_mod.TYPE_LABELS.get(key, str(key or "其他"))
            if key in (library_mod.TYPE_EPISODE, library_mod.TYPE_MOVIE):
                accent = "TEAL"
            elif key == library_mod.TYPE_CD:
                accent = "AMBER"
            elif key == library_mod.TYPE_UNKNOWN:
                accent = "ERROR_INK"
            else:
                accent = "BLUE"
            entries.append(("header", label, len(items), accent))
            for res in items:
                entry = self._resource_entry(res, root, watch)
                if res.get("kind") == "video" and play_root is not None:
                    rel = str(res.get("rel") or res.get("name") or "")
                    if rel:
                        self._playable[len(entries)] = str(play_root / rel)
                entries.append(entry)

        acc_groups: dict[str, list[dict]] = {}
        for acc in accessories:
            acc_groups.setdefault(str(acc.get("type") or "other"), []).append(acc)
        acc_order = {name: idx for idx, name in enumerate(library_mod.ACCESSORY_LABELS)}
        for key in sorted(acc_groups, key=lambda k: (acc_order.get(k, len(acc_order)), k)):
            items = acc_groups[key]
            label = library_mod.ACCESSORY_LABELS.get(key) or str(
                items[0].get("type_label") or key
            )
            entries.append(("header", f"附属 · {label}", len(items), "FAINT"))
            for acc in items:
                entries.append(self._accessory_entry(acc, by_id))
        return entries

    @staticmethod
    def _resource_entry(
        res: dict,
        root: Path | None = None,
        watch: watch_mod.WatchStore | None = None,
    ) -> tuple:
        rel = str(res.get("rel") or res.get("name") or "")
        size = library_mod.human_size(float(res.get("size") or 0))
        if res.get("kind") == "cd":
            name = str(res.get("name") or rel)
            tracks = [t for t in res.get("tracks") or [] if isinstance(t, dict)]
            count = int(res.get("track_count") or len(tracks))
            tip = [rel]
            for track in tracks[:12]:
                tip.append(f"  {track.get('name', '')}")
            if len(tracks) > 12:
                tip.append(f"  … 其余 {len(tracks) - 12} 首")
            return ("row", name, f"{count} 首曲目", size, "\n".join(tip), "")
        label = str(res.get("label") or "").strip()
        type_label = str(res.get("type_label") or "")
        title = f"{label} · {rel}" if label and label != type_label else rel
        desc = _video_desc(res)
        if desc == "—":
            desc = ""
        progress = ""
        if res.get("kind") == "video" and rel and root is not None and watch is not None:
            position = watch.video_position(root / rel)
            if position > 0:
                clock = watch_mod.format_clock(position)
                # 尚未播放（显示为 00:00:00）时不显示进度，保持列表干净
                if clock != watch_mod.ZERO_CLOCK:
                    progress = clock
        tip = f"{rel}\n{desc}" if desc else rel
        if progress:
            tip = f"{tip}\n上次播放进度：{progress}"
        if res.get("kind") == "video" and rel:
            tip = f"{tip}\n双击用内置播放器播放该视频"
        return ("row", title, desc, size, tip, progress)

    @staticmethod
    def _accessory_entry(acc: dict, by_id: dict[str, dict]) -> tuple:
        rel = str(acc.get("rel") or acc.get("name") or "")
        atype = str(acc.get("type") or "")
        parts: list[str] = []
        attached = acc.get("attached_to")
        if attached:
            target = by_id.get(str(attached))
            if target is not None:
                parts.append("归属 " + str(target.get("name") or target.get("rel") or ""))
            else:
                parts.append("归属专辑")
        elif atype in ("subtitle", "audio"):
            parts.append("未归属")
        if acc.get("channels"):
            parts.append(str(acc["channels"]))
        desc = " · ".join(parts)
        size = library_mod.human_size(float(acc.get("size") or 0))
        tip = f"{rel}\n{desc}" if desc else rel
        return ("row", rel, desc, size, tip, "")

    def _index_at(self, y: float) -> int:
        top = 0.0
        for idx, entry in enumerate(self._entries):
            h = float(self.HEADER_H if entry[0] == "header" else self.ROW_H)
            if top <= y < top + h:
                return idx
            top += h
        return -1

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        idx = self._index_at(event.position().y())
        if idx >= 0 and self._entries[idx][0] != "row":
            idx = -1
        if idx != self._hover:
            self._hover = idx
            if idx in self._playable:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.unsetCursor()
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._hover != -1:
            self._hover = -1
            self.unsetCursor()
            self.update()
        super().leaveEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        """双击视频行：播放该视频（组头、CD / 附属等其他行不响应）。"""
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at(event.position().y())
            path = self._playable.get(idx)
            if path:
                self.video_activated.emit(path)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            idx = self._index_at(event.pos().y())
            if 0 <= idx < len(self._entries) and self._entries[idx][0] == "row":
                QToolTip.showText(event.globalPos(), self._entries[idx][4], self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._entries:
            return
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        width = float(self.width())
        header_font = theme.ui_font(11.5, 600)
        count_font = theme.ui_font(10.5, 500)
        title_font = theme.ui_font(12, 500)
        desc_font = theme.ui_font(10.5, 400)
        size_font = theme.ui_font(10.5, 500)
        progress_font = theme.ui_font(10.5, 500, mono=True)
        title_metrics = QFontMetrics(title_font)
        desc_metrics = QFontMetrics(desc_font)
        size_metrics = QFontMetrics(size_font)
        progress_metrics = QFontMetrics(progress_font)
        muted = theme.qc("MUTED")
        text_color = theme.qc("TEXT")
        desc_color = theme.qc("FAINT")
        hover_fill = QColor(theme.qc("PANEL"))
        y = 0.0
        for idx, entry in enumerate(self._entries):
            if entry[0] == "header":
                _, label, count, accent_key = entry
                accent = theme.qc(accent_key)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(accent)
                painter.drawRoundedRect(QRectF(1.0, y + 9.5, 3.0, 13.0), 1.5, 1.5)
                painter.setFont(header_font)
                painter.setPen(theme.qc("TEXT_2"))
                label = QFontMetrics(header_font).elidedText(
                    str(label), Qt.TextElideMode.ElideRight, max(30, int(width - 74.0))
                )
                painter.drawText(
                    QRectF(11.0, y, width - 72.0, float(self.HEADER_H)), _ALIGN_LEFT, label
                )
                painter.setFont(count_font)
                painter.setPen(muted)
                painter.drawText(
                    QRectF(width - 58.0, y, 52.0, float(self.HEADER_H)), _ALIGN_RIGHT, str(count)
                )
                y += self.HEADER_H
                continue
            _, title, desc, size_text, _tip, progress = entry
            if idx == self._hover:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(hover_fill)
                painter.drawRoundedRect(QRectF(0.0, y + 1.0, width, self.ROW_H - 2.0), 7.0, 7.0)
            left = 9.0
            right = width - 6.0
            size_w = size_metrics.horizontalAdvance(size_text)
            progress_w = progress_metrics.horizontalAdvance(progress) if progress else 0.0
            right_col_w = max(size_w, progress_w)
            painter.setFont(size_font)
            painter.setPen(muted)
            painter.drawText(
                QRectF(right - size_w - 2.0, y + 5.0, size_w + 2.0, 17.0), _ALIGN_RIGHT, size_text
            )
            if progress:
                progress_color = (
                    theme.qc("TEAL")
                    if progress != watch_mod.ZERO_CLOCK
                    else desc_color
                )
                painter.setFont(progress_font)
                painter.setPen(progress_color)
                painter.drawText(
                    QRectF(right - progress_w - 2.0, y + 23.0, progress_w + 2.0, 16.0),
                    _ALIGN_RIGHT,
                    progress,
                )
            title_w = max(20.0, right - right_col_w - 10.0 - left)
            painter.setFont(title_font)
            painter.setPen(text_color)
            title_y = y + (5.0 if desc else (self.ROW_H - 18.0) / 2.0)
            painter.drawText(
                QRectF(left, title_y, title_w, 18.0),
                _ALIGN_LEFT,
                title_metrics.elidedText(str(title), Qt.TextElideMode.ElideMiddle, int(title_w)),
            )
            if desc:
                desc_w = max(20.0, width - left - 8.0 - (right_col_w + 10.0 if progress else 0.0))
                painter.setFont(desc_font)
                painter.setPen(desc_color)
                painter.drawText(
                    QRectF(left, y + 23.0, desc_w, 16.0),
                    _ALIGN_LEFT,
                    desc_metrics.elidedText(str(desc), Qt.TextElideMode.ElideRight, int(desc_w)),
                )
            y += self.ROW_H
        painter.end()


def _episode_sort_key(res: dict) -> tuple:
    def _num(value) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 9999

    season = res.get("season")
    season_n = 0 if season in (None, "") else _num(season)
    return (season_n, _num(res.get("episode")), str(res.get("rel") or ""))


# ------------------------------------------------------------------ 季度切换


class _SeasonSwitcher(QFrame):
    """多季番剧的分季切换条：胶囊标题 + 可换行的季度按钮。"""

    season_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("detailSeasons")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._caption = QLabel("季度", self)
        self._caption.setObjectName("detailSeasonCaption")
        self._caption.setFont(theme.ui_font(10.5, 600))
        self._buttons: list[QPushButton] = []
        self._works: list[dict] = []
        self._selected = ""
        self.hide()

    def set_works(self, works: list[dict], selected_id: str) -> None:
        for button in self._buttons:
            button.hide()
            button.setParent(None)
            button.deleteLater()
        self._buttons = []
        self._works = [work for work in works if isinstance(work, dict)]
        self._selected = str(selected_id or "")
        if len(self._works) < 2:
            self.hide()
            return
        self._caption.setFont(theme.ui_font(10.5, 600))
        for work in self._works:
            work_id = str(work.get("id") or "")
            label = str(work.get("season_label") or "").strip() or str(
                work.get("title") or ""
            )
            button = QPushButton(label, self)
            button.setObjectName("detailSeasonBtn")
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setChecked(work_id == self._selected)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            stats = work.get("stats") if isinstance(work.get("stats"), dict) else {}
            title = display_title(work)
            tip = f"{title}"
            unit = unit_text(stats)
            if unit and unit != "—":
                tip += f"\n{unit}"
            tip += "\n点击切换到这一季 / 这一部"
            button.setToolTip(tip)
            button.clicked.connect(
                lambda _checked=False, target=work_id: self._on_clicked(target)
            )
            button.show()
            self._buttons.append(button)
        self.show()
        self._relayout(force=True)

    def refresh_theme(self) -> None:
        self._caption.setFont(theme.ui_font(10.5, 600))
        for button in self._buttons:
            button.style().unpolish(button)
            button.style().polish(button)
        self._relayout(force=True)
        self.update()

    def _on_clicked(self, work_id: str) -> None:
        if work_id and work_id != self._selected:
            self._selected = work_id
            self.season_requested.emit(work_id)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._relayout()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        QTimer.singleShot(0, self._relayout)

    def _relayout(self, force: bool = False) -> None:
        if not self._buttons:
            return
        width = float(self.width())
        if width <= 0:
            parent = self.parentWidget()
            width = float(parent.width()) if parent is not None else 260.0
            if width <= 0:
                width = 260.0
        margin_x = 9.0
        margin_top = 7.0
        margin_bottom = 7.0
        btn_h = 28.0
        gap = 6.0
        row_gap = 6.0
        gap_cap = 9.0
        caption_text = self._caption.text()
        caption_metrics = QFontMetrics(self._caption.font())
        cap_w = float(caption_metrics.horizontalAdvance(caption_text))
        cap_h = float(caption_metrics.height())
        x0 = margin_x + cap_w + gap_cap
        max_x = max(x0 + 44.0, width - margin_x)
        btn_font = theme.ui_font(11.5, 600)
        btn_metrics = QFontMetrics(btn_font)
        x = x0
        y = margin_top
        row = 0
        self._caption.setGeometry(
            int(round(margin_x)),
            int(round(margin_top + (btn_h - cap_h) / 2.0)),
            int(round(cap_w)) + 2,
            int(round(cap_h)),
        )
        for button in self._buttons:
            text = button.text()
            button_w = max(54.0, float(btn_metrics.horizontalAdvance(text)) + 26.0)
            button_w = min(button_w, 168.0)
            if x > x0 and x + button_w > max_x:
                row += 1
                x = x0
                y = margin_top + row * (btn_h + row_gap)
            if x + button_w > max_x:
                button_w = max(40.0, max_x - x)
            button.setGeometry(
                int(round(x)), int(round(y)), int(round(button_w)), int(round(btn_h))
            )
            x += button_w + gap
        total = margin_top + (row + 1) * btn_h + row * row_gap + margin_bottom
        if force or abs(self.height() - total) >= 1.0:
            self.setFixedHeight(int(round(total)))


# ------------------------------------------------------------------ 详情面板


class WorkDetailPanel(QWidget):
    """覆盖在终端坞上的作品详情抽屉：右侧滑入 / 向右滑出。"""

    SHOW_MS = 240
    HIDE_MS = 190

    closed = Signal()
    open_dir_requested = Signal(str)
    edit_meta_requested = Signal(str)
    open_in_library_requested = Signal(str)
    play_requested = Signal(str)
    play_video_requested = Signal(str, str)
    search_sub_requested = Signal(str)
    season_requested = Signal(str)

    def __init__(
        self,
        host: QWidget,
        *,
        watch: watch_mod.WatchStore | None = None,
    ) -> None:
        super().__init__(host)
        self._host = host
        self._watch = watch if watch is not None else watch_mod.WatchStore()
        self.setObjectName("workDetailPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._state = "hidden"
        self._work: dict | None = None
        self._work_id = ""
        self._library: dict | None = None
        self._index_path: Path = library_mod.resolve_index_path(None)
        self._anim = QPropertyAnimation(self, b"pos", self)
        self._anim.finished.connect(self._on_anim_finished)

        # ---- 顶部栏：左上角收起键 + 标题
        self.header = QWidget(self)
        self.header.setObjectName("detailHead")
        self.header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.header.setFixedHeight(44)
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(9, 0, 12, 0)
        header_layout.setSpacing(8)
        self.close_btn = _CollapseButton(self.header)
        self.close_btn.clicked.connect(self.dismiss)
        header_title = QLabel("作品详情", self.header)
        header_title.setObjectName("detailHeadTitle")
        header_title.setFont(theme.ui_font(12.5, 600))
        header_layout.addWidget(self.close_btn, 0)
        header_layout.addWidget(header_title, 0)
        header_layout.addStretch(1)

        # ---- 滚动正文
        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("detailScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        self.body.setObjectName("detailBody")
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(14, 12, 12, 20)
        body_layout.setSpacing(11)

        # 头部信息卡：封面 + 类型 / 标题 / 原名 / 元数据
        self.hero = QFrame(self.body)
        self.hero.setObjectName("detailHero")
        self.hero.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        hero_layout = QHBoxLayout(self.hero)
        hero_layout.setContentsMargins(12, 12, 12, 12)
        hero_layout.setSpacing(12)
        self.cover = _DetailCover(self.hero)
        hero_layout.addWidget(self.cover, 0, Qt.AlignmentFlag.AlignTop)

        info = QVBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(5)
        self.badge = _TypeBadge(self.hero)
        badge_row = QHBoxLayout()
        badge_row.setContentsMargins(0, 0, 0, 0)
        badge_row.setSpacing(0)
        badge_row.addWidget(self.badge, 0)
        badge_row.addStretch(1)
        info.addLayout(badge_row)

        self.title_label = QLabel("", self.hero)
        self.title_label.setObjectName("detailWorkTitle")
        self.title_label.setFont(theme.ui_font(15, 600))
        self.title_label.setWordWrap(True)
        self.title_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.orig_label = QLabel("", self.hero)
        self.orig_label.setObjectName("detailWorkOrig")
        self.orig_label.setFont(theme.ui_font(11, 400))
        self.orig_label.setWordWrap(True)
        self.orig_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.meta_label = QLabel("", self.hero)
        self.meta_label.setObjectName("detailMeta")
        self.meta_label.setFont(theme.ui_font(11, 400))
        self.meta_label.setWordWrap(True)
        self.meta_label.setTextFormat(Qt.TextFormat.RichText)
        self.meta_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.meta_label.setOpenExternalLinks(True)
        self.meta_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.unmatched_badge = QLabel("未匹配元数据", self.hero)
        self.unmatched_badge.setObjectName("detailUnmatched")
        self.unmatched_badge.setFont(theme.ui_font(10.5, 600))
        self.unmatched_badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.unmatched_hint = QLabel(
            "可右键卡片或点下方「编辑元数据」手动绑定 Bangumi 条目。", self.hero
        )
        self.unmatched_hint.setObjectName("detailHint")
        self.unmatched_hint.setFont(theme.ui_font(10.5, 400))
        self.unmatched_hint.setWordWrap(True)
        self.unmatched_hint.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        info.addWidget(self.title_label)
        info.addWidget(self.orig_label)
        info.addWidget(self.meta_label)
        info.addWidget(self.unmatched_badge, 0, Qt.AlignmentFlag.AlignLeft)
        info.addWidget(self.unmatched_hint)
        info.addStretch(1)
        hero_layout.addLayout(info, 1)
        body_layout.addWidget(self.hero)

        # 多季番剧：按季切换（单季或未拆分时隐藏）
        self.season_switcher = _SeasonSwitcher(self.body)
        self.season_switcher.season_requested.connect(self._emit_season)
        body_layout.addWidget(self.season_switcher)

        # 六格数据
        self.stats = _StatsGrid(self.body)
        body_layout.addWidget(self.stats)

        # 上次播放集数（未播放过显示「还未播放」）
        self.playback_label = QLabel("上次播放：还未播放", self.body)
        self.playback_label.setObjectName("detailPlayback")
        self.playback_label.setFont(theme.ui_font(10.5, 400))
        self.playback_label.setWordWrap(True)
        self.playback_label.setTextFormat(Qt.TextFormat.PlainText)
        self.playback_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        body_layout.addWidget(self.playback_label)

        # 章节提示（来自空子目录标注）
        self.chapters_label = QLabel("", self.body)
        self.chapters_label.setObjectName("detailChapters")
        self.chapters_label.setFont(theme.ui_font(10.5, 400))
        self.chapters_label.setWordWrap(True)
        self.chapters_label.setTextFormat(Qt.TextFormat.PlainText)
        self.chapters_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.chapters_label.setVisible(False)
        body_layout.addWidget(self.chapters_label)

        # 主要操作：立即播放 / 搜索字幕
        primary_actions = QHBoxLayout()
        primary_actions.setContentsMargins(0, 0, 0, 0)
        primary_actions.setSpacing(8)
        self.play_btn = self._make_action(
            "立即播放", "用内置播放器打开这部作品的正片", kind="primary"
        )
        self.sub_btn = self._make_action(
            "搜索字幕",
            "按作品名在线搜索字幕（伪射手 / 动漫花园），按集号补齐到视频旁边",
            kind="accent",
        )
        self.play_btn.clicked.connect(self._emit_play)
        self.sub_btn.clicked.connect(self._emit_search_sub)
        primary_actions.addWidget(self.play_btn, 1)
        primary_actions.addWidget(self.sub_btn, 1)
        body_layout.addLayout(primary_actions)

        # 没有可播放视频时的醒目提示：引导重新构建索引，而不是只说「没有文件」
        self.rebuild_hint = QLabel("", self.body)
        self.rebuild_hint.setObjectName("detailRebuildHint")
        self.rebuild_hint.setFont(theme.ui_font(10.5, 500))
        self.rebuild_hint.setWordWrap(True)
        self.rebuild_hint.setTextFormat(Qt.TextFormat.PlainText)
        self.rebuild_hint.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.rebuild_hint.setVisible(False)
        body_layout.addWidget(self.rebuild_hint)

        # 次要操作
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        self.open_dir_btn = self._make_action("打开目录", "打开作品所在文件夹")
        self.meta_btn = self._make_action("编辑元数据", "搜索 Bangumi 并重新绑定 / 解绑元数据")
        self.library_btn = self._make_action("管理页明细", "切换到「动漫管理」页查看资源明细树")
        self.open_dir_btn.clicked.connect(self._emit_open_dir)
        self.meta_btn.clicked.connect(lambda: self.edit_meta_requested.emit(self._work_id))
        self.library_btn.clicked.connect(
            lambda: self.open_in_library_requested.emit(self._work_id)
        )
        actions.addWidget(self.open_dir_btn, 1)
        actions.addWidget(self.meta_btn, 1)
        actions.addWidget(self.library_btn, 1)
        body_layout.addLayout(actions)

        # 资源清单标题
        section_row = QHBoxLayout()
        section_row.setContentsMargins(1, 3, 2, 0)
        section_row.setSpacing(8)
        self.section_title = QLabel("资源清单", self.body)
        self.section_title.setObjectName("detailSectionTitle")
        self.section_title.setFont(theme.ui_font(12.5, 600))
        self.section_count = QLabel("", self.body)
        self.section_count.setObjectName("detailSectionCount")
        self.section_count.setFont(theme.ui_font(10.5, 400))
        section_row.addWidget(self.section_title, 0)
        section_row.addStretch(1)
        section_row.addWidget(self.section_count, 0)
        body_layout.addLayout(section_row)

        self.unknown_label = QLabel("", self.body)
        self.unknown_label.setObjectName("detailUnknown")
        self.unknown_label.setFont(theme.ui_font(11, 400))
        self.unknown_label.setWordWrap(True)
        self.unknown_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.unknown_label.setVisible(False)
        body_layout.addWidget(self.unknown_label)

        self.resource_list = _ResourceList(self.body)
        self.resource_list.video_activated.connect(self._emit_play_video)
        body_layout.addWidget(self.resource_list)

        self.empty_label = QLabel("这部作品下没有识别到资源文件。", self.body)
        self.empty_label.setObjectName("detailHint")
        self.empty_label.setFont(theme.ui_font(11, 400))
        self.empty_label.setWordWrap(True)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setMinimumHeight(80)
        self.empty_label.setVisible(False)
        body_layout.addWidget(self.empty_label)
        body_layout.addStretch(1)

        self.scroll.setWidget(self.body)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.header, 0)
        layout.addWidget(self.scroll, 1)

        self._apply_style()
        self._follow_host()
        self.hide()
        host.installEventFilter(self)

    # -- 对外

    @property
    def work_id(self) -> str:
        return self._work_id

    def is_showing(self) -> bool:
        return self.isVisible() and self._state in ("showing", "shown")

    def present(self, work: dict, index_path: Path, library: dict | None = None) -> None:
        """显示指定作品详情；面板已展开时只刷新内容，隐藏或正在收起时从右滑入。"""
        if not isinstance(work, dict):
            return
        work_id = str(work.get("id") or "")
        was_open = self.is_showing()
        same = work_id == self._work_id and self._work is not None
        self._library = library
        self._populate(work, index_path, reset_scroll=not was_open or not same)
        if was_open:
            return

        host_w = max(1, self._host.width())
        host_h = max(1, self._host.height())
        state = self._state
        self._anim.stop()
        if state == "hiding" and self.isVisible():
            start_x = max(0, min(host_w, self.x()))
        else:
            start_x = host_w
        self.setGeometry(start_x, 0, host_w, host_h)
        self.show()
        self.raise_()
        self._state = "showing"
        self._anim.setDuration(self.SHOW_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setStartValue(QPoint(start_x, 0))
        self._anim.setEndValue(QPoint(0, 0))
        self._anim.start()

    def dismiss(self) -> None:
        """点左上角收起键：向左推走（滑回终端右侧）并隐藏。"""
        if self._state in ("hidden", "hiding") or not self.isVisible():
            return
        host_w = max(1, self._host.width())
        self._anim.stop()
        self._state = "hiding"
        self._anim.setDuration(self.HIDE_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._anim.setStartValue(QPoint(max(0, min(host_w, self.x())), 0))
        self._anim.setEndValue(QPoint(host_w, 0))
        self._anim.start()

    def snap_hide(self) -> None:
        """立即隐藏（切换工具页时用，不播动效）。"""
        self._anim.stop()
        self._state = "hidden"
        self._work = None
        self._work_id = ""
        self.hide()
        host_w = max(1, self._host.width())
        host_h = max(1, self._host.height())
        self.setGeometry(host_w, 0, host_w, host_h)

    def refresh_theme(self) -> None:
        self._apply_style()
        self.close_btn.update()
        self.badge.refresh_theme()
        self.cover.update()
        self.stats.refresh_theme()
        self.resource_list.update()
        self.season_switcher.refresh_theme()
        if self._work is not None:
            meta = self._work.get("metadata")
            if isinstance(meta, dict) and meta.get("id"):
                self.meta_label.setText(self._meta_html(meta))
        self.update()

    # -- 动效 / 宿主跟随

    def _on_anim_finished(self) -> None:
        if self._state == "showing":
            self._state = "shown"
            self.setGeometry(
                0, 0, max(1, self._host.width()), max(1, self._host.height())
            )
            self.raise_()
        elif self._state == "hiding":
            self._state = "hidden"
            self._work = None
            self._work_id = ""
            host_w = max(1, self._host.width())
            host_h = max(1, self._host.height())
            self.setGeometry(host_w, 0, host_w, host_h)
            self.hide()
            self.closed.emit()

    def _follow_host(self) -> None:
        host_w = max(1, self._host.width())
        host_h = max(1, self._host.height())
        state = self._state
        if state == "hidden":
            self.setGeometry(host_w, 0, host_w, host_h)
            return
        x = 0 if state == "shown" else max(0, min(host_w, self.x()))
        self.setGeometry(x, 0, host_w, host_h)
        if (
            state in ("showing", "hiding")
            and self._anim.state() == QAbstractAnimation.State.Running
        ):
            self._anim.setEndValue(QPoint(0, 0) if state == "showing" else QPoint(host_w, 0))
        self.raise_()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if watched is self._host and event.type() == QEvent.Type.Resize:
            self._follow_host()
        return super().eventFilter(watched, event)

    # -- 构建界面

    def _make_action(self, text: str, tooltip: str, *, kind: str = "action") -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName(
            {"primary": "detailPrimary", "accent": "detailAccent"}.get(kind, "detailAction")
        )
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolTip(tooltip)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return button

    def _emit_open_dir(self) -> None:
        if self._work is not None:
            self.open_dir_requested.emit(str(self._work.get("path") or ""))

    def _emit_play(self) -> None:
        if self._work is not None:
            self.play_requested.emit(self._work_id)

    def _emit_play_video(self, path: str) -> None:
        if self._work is not None and path:
            self.play_video_requested.emit(self._work_id, path)

    def _emit_search_sub(self) -> None:
        if self._work is not None:
            self.search_sub_requested.emit(self._work_id)

    def _emit_season(self, work_id: str) -> None:
        if work_id and work_id != self._work_id:
            self.season_requested.emit(work_id)

    def _populate(self, work: dict, index_path: Path, reset_scroll: bool) -> None:
        self._work = work
        self._work_id = str(work.get("id") or "")
        self._index_path = index_path
        meta = work.get("metadata") if isinstance(work.get("metadata"), dict) else {}
        stats = work.get("stats") if isinstance(work.get("stats"), dict) else {}

        self.cover.set_work(work, index_path)
        self.badge.set_category(
            library_mod.CATEGORY_MOVIE
            if work.get("category") == library_mod.CATEGORY_MOVIE
            else library_mod.CATEGORY_TV
        )
        title = display_title(work)
        self.title_label.setText(title)
        self.title_label.setToolTip(title)
        orig = display_orig(work)
        self.orig_label.setText(orig)
        self.orig_label.setVisible(bool(orig))
        if meta.get("id"):
            self.meta_label.setText(self._meta_html(meta))
            self.meta_label.setVisible(True)
            self.unmatched_badge.setVisible(False)
            self.unmatched_hint.setVisible(False)
        else:
            self.meta_label.setVisible(False)
            self.unmatched_badge.setVisible(True)
            self.unmatched_hint.setVisible(True)

        self.stats.set_work(work)
        self.season_switcher.set_works(
            library_mod.series_works(self._library, work), self._work_id
        )

        hints = work.get("chapter_hints") if isinstance(work.get("chapter_hints"), list) else []
        chapters_text = self._chapters_text(hints)
        self.chapters_label.setText(chapters_text)
        self.chapters_label.setVisible(bool(chapters_text))

        resources = [r for r in work.get("resources") or [] if isinstance(r, dict)]
        accessories = [a for a in work.get("accessories") or [] if isinstance(a, dict)]
        self.section_count.setText(f"{len(resources)} 项资源 · {len(accessories)} 个附属")
        unknown = int(stats.get("unknown_count") or 0)
        if unknown > 0:
            self.unknown_label.setText(
                f"有 {unknown} 个视频类型无法从文件名判断，可在「动漫管理」页用 AI 构建纠正。"
            )
            self.unknown_label.setVisible(True)
        else:
            self.unknown_label.setVisible(False)

        self._apply_playback_label(work)
        self.resource_list.set_work(work, self._watch)
        has_items = self.resource_list.has_entries()
        self.section_title.setVisible(has_items)
        self.section_count.setVisible(has_items)

        video_paths = library_mod.work_video_paths(work, existing_only=True)
        missing_video = not video_paths
        rebuild_tip = (
            "如果文件刚被移动、改名或删除，请到「动漫管理」重新构建索引"
            "（构建本地 / AI）后再试。"
        )
        self.rebuild_hint.setText(
            "这部作品下没有可播放的视频文件，播放与搜字幕已停用。\n" + rebuild_tip
            if missing_video
            else ""
        )
        self.rebuild_hint.setToolTip(rebuild_tip if missing_video else "")
        self.rebuild_hint.setVisible(missing_video)
        self.empty_label.setVisible(not has_items and not missing_video)

        last_entry = self._watch.work_last(self._work_id)
        last_path = Path(str(last_entry.get("path") or "")) if last_entry else None
        if last_entry and last_path is not None and str(last_entry.get("path")) and last_path.is_file():
            label = str(last_entry.get("episode_label") or "").strip() or "正片"
            self.play_btn.setEnabled(True)
            self.play_btn.setToolTip(
                f"继续播放上次那一集：{label}（{last_path.name}）"
            )
        else:
            target = library_mod.play_target(work)
            if target is not None:
                self.play_btn.setEnabled(True)
                self.play_btn.setToolTip(f"用内置播放器打开：{target.name}")
            else:
                self.play_btn.setEnabled(False)
                self.play_btn.setToolTip(
                    "这部作品下没有可播放的视频文件。\n" + rebuild_tip
                )
        if video_paths:
            self.sub_btn.setEnabled(True)
            self.sub_btn.setToolTip(
                "按作品名在线搜字幕（伪射手 / 动漫花园），由 AI 逐条判断字幕与视频是否同作品同集再补齐"
            )
        else:
            self.sub_btn.setEnabled(False)
            self.sub_btn.setToolTip(
                "这部作品下没有可补字幕的视频文件。\n" + rebuild_tip
            )

        if reset_scroll:
            self.scroll.verticalScrollBar().setValue(0)
            QTimer.singleShot(0, self._reset_scroll)

    def _apply_playback_label(self, work: dict) -> None:
        entry = self._watch.work_last(str(work.get("id") or ""))
        if not entry:
            self.playback_label.setText("上次播放：还未播放")
            self.playback_label.setToolTip("还没有播放记录，点「立即播放」开始观看")
            return
        label = str(entry.get("episode_label") or "").strip() or "正片"
        pos = watch_mod.format_clock(entry.get("position_ms", 0))
        dur = watch_mod.format_clock(entry.get("duration_ms", 0))
        self.playback_label.setText(f"上次播放：{label}")
        self.playback_label.setToolTip(
            f"上次播放集数：{label}\n上次播放进度：{pos} / {dur}"
        )

    def refresh_playback(self) -> None:
        """播放进度变化后刷新「上次播放」与资源清单里的每个视频进度。"""
        if self._work is None:
            return
        self._apply_playback_label(self._work)
        self.resource_list.set_work(self._work, self._watch)

    def _reset_scroll(self) -> None:
        self.scroll.verticalScrollBar().setValue(0)

    @staticmethod
    def _meta_html(meta: dict) -> str:
        sep = f'<span style="color:{theme.FAINT};"> · </span>'
        chunks: list[str] = []
        score = _score_text(meta)
        if score:
            chunks.append(
                f'<span style="color:{theme.AMBER}; font-weight:600;">★ {html.escape(score)}</span>'
            )
        date = str(meta.get("date") or "").strip()
        if date:
            chunks.append(f'<span style="color:{theme.MUTED};">{html.escape(date)}</span>')
        if meta.get("manual"):
            chunks.append(f'<span style="color:{theme.MUTED};">手动绑定</span>')
        bgm_id = meta.get("id")
        url = str(meta.get("url") or "").strip() or f"https://bgm.tv/subject/{bgm_id}"
        chunks.append(
            f'<a href="{html.escape(url, quote=True)}" '
            f'style="color:{theme.TEAL}; text-decoration:none;">'
            f"Bangumi #{html.escape(str(bgm_id))}</a>"
        )
        return sep.join(chunks)

    @staticmethod
    def _chapters_text(hints: list) -> str:
        parts: list[str] = []
        for hint in hints:
            if not isinstance(hint, dict):
                continue
            name = str(hint.get("name") or hint.get("rel") or "").strip()
            if not name:
                continue
            episode = hint.get("episode")
            prefix = ""
            if episode not in (None, ""):
                try:
                    prefix = f"{int(episode):02d} "
                except (TypeError, ValueError):
                    prefix = f"{episode} "
            parts.append(prefix + name)
        if not parts:
            return ""
        return "章节提示　" + "　·　".join(parts)

    def _apply_style(self) -> None:
        amber = theme.AMBER
        self.setStyleSheet(
            f"""
QWidget#detailHead {{
    background: {theme.DOCK_BG};
    border-bottom: 1px solid {theme.DOCK_LINE};
}}
QLabel#detailHeadTitle {{ color: {theme.DOCK_TITLE}; background: transparent; }}
QScrollArea#detailScroll {{ background: transparent; border: none; }}
QScrollArea#detailScroll QWidget#qt_scrollarea_viewport {{ background: transparent; }}
QWidget#detailBody {{ background: transparent; }}
QFrame#detailHero {{
    background: {theme.PANEL};
    border: 1px solid {theme.CARD_LINE};
    border-radius: 12px;
}}
QLabel#detailWorkTitle {{ color: {theme.TEXT}; background: transparent; }}
QLabel#detailWorkOrig {{ color: {theme.MUTED}; background: transparent; }}
QLabel#detailMeta {{ color: {theme.MUTED}; background: transparent; }}
QLabel#detailHint {{ color: {theme.MUTED}; background: transparent; }}
QLabel#detailUnmatched {{
    color: {amber};
    background: {theme.PANEL_2};
    border: 1px solid {amber};
    border-radius: 6px;
    padding: 2px 8px;
}}
QLabel#detailChapters {{
    color: {theme.MUTED};
    background: {theme.PANEL_2};
    border: 1px solid {theme.LINE};
    border-radius: 8px;
    padding: 7px 9px;
}}
QLabel#detailPlayback {{
    color: {theme.TEXT_2};
    background: {theme.PANEL_2};
    border: 1px solid {theme.LINE};
    border-radius: 8px;
    padding: 7px 9px;
}}
QPushButton#detailAction {{
    min-height: 28px;
    max-height: 28px;
    padding: 0 8px;
    border-radius: 7px;
    background: {theme.PANEL};
    border: 1px solid {theme.LINE_2};
    color: {theme.BTN_TEXT};
    font-size: 11.5px;
    font-weight: 500;
}}
QPushButton#detailAction:hover {{
    background: {theme.BTN_HOVER_BG};
    border-color: {theme.BTN_HOVER_LINE};
}}
QPushButton#detailAction:pressed {{ background: {theme.BTN_PRESSED_BG}; }}
QPushButton#detailAction:focus {{ border-color: {theme.BTN_FOCUS_LINE}; }}
QPushButton#detailPrimary {{
    min-height: 30px;
    max-height: 30px;
    padding: 0 10px;
    border-radius: 8px;
    background: {theme.TEAL};
    border: 1px solid {theme.TEAL};
    color: {theme.TEAL_INK};
    font-size: 12px;
    font-weight: 700;
}}
QPushButton#detailPrimary:hover {{
    background: {theme.PRIMARY_HOVER};
    border-color: {theme.PRIMARY_HOVER};
}}
QPushButton#detailPrimary:pressed {{
    background: {theme.PRIMARY_PRESSED};
    border-color: {theme.PRIMARY_PRESSED};
}}
QPushButton#detailPrimary:disabled {{
    background: {theme.PRIMARY_DISABLED_BG};
    border-color: {theme.PRIMARY_DISABLED_LINE};
    color: {theme.PRIMARY_DISABLED_TEXT};
}}
QPushButton#detailAccent {{
    min-height: 30px;
    max-height: 30px;
    padding: 0 10px;
    border-radius: 8px;
    background: {theme.PANEL_2};
    border: 1px solid {theme.TEAL};
    color: {theme.TEAL};
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#detailAccent:hover {{
    background: {theme.BTN_HOVER_BG};
    border-color: {theme.TEAL};
}}
QPushButton#detailAccent:pressed {{ background: {theme.BTN_PRESSED_BG}; }}
QPushButton#detailAccent:disabled {{
    background: {theme.BTN_DISABLED_BG};
    border-color: {theme.BTN_DISABLED_LINE};
    color: {theme.BTN_DISABLED_TEXT};
}}
QFrame#detailSeasons {{
    background: {theme.PANEL_2};
    border: 1px solid {theme.LINE};
    border-radius: 10px;
}}
QLabel#detailSeasonCaption {{ color: {theme.MUTED}; background: transparent; }}
QPushButton#detailSeasonBtn {{
    min-height: 28px;
    max-height: 28px;
    padding: 0 10px;
    border-radius: 7px;
    background: transparent;
    border: 1px solid transparent;
    color: {theme.MUTED};
    font-size: 11.5px;
    font-weight: 600;
}}
QPushButton#detailSeasonBtn:hover {{
    color: {theme.TEXT};
    background: {theme.BTN_HOVER_BG};
    border-color: {theme.BTN_HOVER_LINE};
}}
QPushButton#detailSeasonBtn:checked {{
    background: {theme.TEAL};
    border-color: {theme.TEAL};
    color: {theme.TEAL_INK};
}}
QPushButton#detailSeasonBtn:checked:hover {{
    background: {theme.PRIMARY_HOVER};
    border-color: {theme.PRIMARY_HOVER};
    color: {theme.TEAL_INK};
}}
QPushButton#detailSeasonBtn:focus {{ border-color: {theme.BTN_FOCUS_LINE}; }}
QLabel#detailSectionTitle {{ color: {theme.SECTION}; background: transparent; }}
QLabel#detailSectionCount {{ color: {theme.MUTED}; background: transparent; }}
QLabel#detailUnknown {{ color: {amber}; background: transparent; }}
QLabel#detailRebuildHint {{
    color: {amber};
    background: {theme.PANEL_2};
    border: 1px solid {amber};
    border-radius: 8px;
    padding: 7px 9px;
}}
"""
        )

    # -- 绘制

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.fillRect(self.rect(), theme.qc("DOCK_BG"))
        painter.setPen(QPen(theme.qc("DOCK_LINE"), 1.0))
        painter.drawLine(QPointF(0.5, 0.0), QPointF(0.5, float(self.height())))
        painter.end()
