"""设置页：在线 AI 服务 + 文件位置（日志、配置文件）。

只要对方兼容 OpenAI 的 /chat/completions，DeepSeek、通义、本地
Ollama / vLLM 都能填在这里。地址末尾带不带 /v1 都行，代码会自己拼。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core import btclient
from ..core import config as config_mod
from ..core import framegen
from ..core import library as library_mod
from ..core import llm, logfile
from ..core import player as player_mod
from ..core import superres
from ..core import watch as watch_mod
from . import theme
from .console import ConsoleWidget
from .task import Task
from .widgets import NoWheelComboBox, NoWheelSpinBox, page_header, set_variant

PRESETS: tuple[tuple[str, str, str], ...] = (
    # (名称, 接口地址, 模型)
    ("DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat"),
    ("通义千问", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    ("本地 Ollama", "http://127.0.0.1:11434/v1", "qwen2.5:7b"),
)


def _section(title: str, parent: QWidget) -> QLabel:
    label = QLabel(title, parent)
    label.setProperty("role", "section")
    return label


def _hint(text: str, parent: QWidget) -> QLabel:
    label = QLabel(text, parent)
    label.setProperty("role", "hint")
    label.setWordWrap(True)
    return label


def _rule(parent: QWidget) -> QFrame:
    line = QFrame(parent)
    line.setFrameShape(QFrame.HLine)
    line.setFrameShadow(QFrame.Plain)
    line.setObjectName("ruleLine")
    line.setFixedHeight(1)
    return line


def _field_label(text: str, parent: QWidget) -> QLabel:
    """表单字段标签：弱化颜色 + 小字号，统一左列节奏。"""
    label = QLabel(text, parent)
    label.setObjectName("fieldCaption")
    return label


def _settings_card(
    parent: QWidget, title: str, subtitle: str = ""
) -> tuple[QFrame, QVBoxLayout]:
    """设置页分组卡片：左侧强调条 + 标题 + 一行副标题，正文由调用方填入。"""
    card = QFrame(parent)
    card.setObjectName("settingsCard")
    box = QVBoxLayout(card)
    box.setContentsMargins(18, 15, 18, 17)
    box.setSpacing(12)

    head = QVBoxLayout()
    head.setContentsMargins(0, 0, 0, 0)
    head.setSpacing(3)
    title_row = QHBoxLayout()
    title_row.setContentsMargins(0, 0, 0, 0)
    title_row.setSpacing(8)
    accent = QFrame(card)
    accent.setObjectName("cardAccent")
    accent.setFixedSize(3, 14)
    title_row.addWidget(accent, 0, Qt.AlignmentFlag.AlignVCenter)
    label = QLabel(title, card)
    label.setProperty("role", "cardTitle")
    title_row.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
    title_row.addStretch(1)
    head.addLayout(title_row)
    if subtitle:
        sub = QLabel(subtitle, card)
        sub.setProperty("role", "cardSub")
        sub.setWordWrap(True)
        head.addWidget(sub)
    box.addLayout(head)
    return card, box


def _action_button(parent: QWidget, text: str, tooltip: str = "") -> QPushButton:
    """输入框右侧的次级操作按钮：紧凑、手型光标、统一提示。"""
    button = QPushButton(text, parent)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip:
        button.setToolTip(tooltip)
    set_variant(button, "soft")
    return button


def _checkbox_row(parent: QWidget, checkbox: QCheckBox) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(0)
    row.addWidget(checkbox, 0)
    row.addStretch(1)
    return row


class SettingsView(QWidget):
    # 播放器设置里的观看历史开关 / 上限改动已生效（主窗口据此刷新观看历史条与进度显示）
    watch_changed = Signal()
    # 播放器设置（超分辨率等）已保存：主窗口让已打开的播放页立即应用
    player_changed = Signal()

    def __init__(
        self,
        cfg: config_mod.Config,
        console: ConsoleWidget,
        parent: QWidget | None = None,
        *,
        active_scale: int | None = None,
        watch: watch_mod.WatchStore | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.cfg = cfg
        self.console = console
        self._watch = watch
        self._tasks: list[Task] = []
        self._pending_restart = False
        self._active_scale = config_mod.normalize_ui_scale(
            active_scale
            if active_scale is not None
            else getattr(cfg, "ui_scale", config_mod.UI_SCALE_DEFAULT)
        )

        body = QWidget()
        body.setObjectName("settingsBody")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 6)
        layout.setSpacing(14)

        layout.addWidget(page_header("设置", "所有改动离开本页时自动保存。"))

        # ---------------------------------------------------------- 界面大小
        scale_card, scale_box = _settings_card(
            body, "界面大小", "整界面等比缩放：文字、按钮、图标与间距一起变，重启后生效。"
        )
        self.scale_group = QButtonGroup(scale_card)
        self.scale_group.setExclusive(True)
        self.scale_buttons: dict[int, QPushButton] = {}
        scale_row = QHBoxLayout()
        scale_row.setContentsMargins(0, 0, 0, 0)
        scale_row.setSpacing(8)
        scale_row.addWidget(_field_label("缩放档位", scale_card), 0, Qt.AlignmentFlag.AlignVCenter)
        for percent in config_mod.UI_SCALES:
            is_default = percent == config_mod.UI_SCALE_DEFAULT
            button = QPushButton(f"{percent}%", scale_card)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            set_variant(button, "pill")
            button.setToolTip(
                "默认大小"
                if is_default
                else f"界面放大到 {percent}%（{config_mod.ui_scale_factor(percent)} 倍），重启后生效"
            )
            button.clicked.connect(
                lambda _checked=False, p=percent: self._choose_scale(p)
            )
            self.scale_group.addButton(button)
            self.scale_buttons[percent] = button
            scale_row.addWidget(button)
        scale_row.addStretch(1)
        scale_box.addLayout(scale_row)

        # 当前生效 / 已保存说明与「立即重启」同排靠左：放大后首屏也能直接点到重启
        self.scale_current = QLabel("", scale_card)
        self.scale_current.setProperty("role", "hint")
        self.scale_restart_btn = _action_button(
            scale_card,
            "立即重启",
            "关闭当前窗口并按新的界面大小重新打开 mx_anime_tool",
        )
        set_variant(self.scale_restart_btn, "primary")
        self.scale_restart_btn.clicked.connect(self._restart_now)
        scale_status_row = QHBoxLayout()
        scale_status_row.setContentsMargins(0, 0, 0, 0)
        scale_status_row.setSpacing(10)
        scale_status_row.addWidget(self.scale_current, 0, Qt.AlignmentFlag.AlignVCenter)
        scale_status_row.addWidget(self.scale_restart_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        scale_status_row.addStretch(1)
        scale_box.addLayout(scale_status_row)

        self.scale_note = QLabel("", scale_card)
        self.scale_note.setObjectName("restartHint")
        self.scale_note.setWordWrap(True)
        scale_box.addWidget(self.scale_note)
        self.scale_note.hide()
        self.scale_restart_btn.hide()
        layout.addWidget(scale_card)

        # ---------------------------------------------------------- AI 服务
        ai_card, ai_box = _settings_card(
            body, "在线 AI 服务", "用于字幕「AI 匹配」，兼容任意 OpenAI 接口。"
        )

        preset_row = QHBoxLayout()
        preset_row.setContentsMargins(0, 0, 0, 0)
        preset_row.setSpacing(8)
        preset_row.addWidget(_field_label("常用预设", ai_card), 0, Qt.AlignmentFlag.AlignVCenter)
        for name, base_url, model in PRESETS:
            btn = QPushButton(name, ai_card)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"{base_url}\n{model}")
            set_variant(btn, "pill")
            btn.clicked.connect(
                lambda _checked=False, b=base_url, m=model: self._apply_preset(b, m)
            )
            preset_row.addWidget(btn)
        preset_row.addStretch(1)
        ai_box.addLayout(preset_row)

        self.base_edit = QLineEdit(ai_card)
        self.base_edit.setPlaceholderText("例如 https://api.deepseek.com/v1")
        self.base_edit.setText(cfg.llm_base_url)

        self.model_edit = QLineEdit(ai_card)
        self.model_edit.setPlaceholderText("例如 deepseek-chat")
        self.model_edit.setText(cfg.llm_model)

        self.key_edit = QLineEdit(ai_card)
        self.key_edit.setPlaceholderText("sk-...")
        self.key_edit.setText(cfg.llm_api_key)
        self.key_edit.setEchoMode(QLineEdit.Password)

        self.show_key = QCheckBox("显示", ai_card)
        self.show_key.setCursor(Qt.CursorShape.PointingHandCursor)
        self.show_key.toggled.connect(self._toggle_key)

        key_row = QHBoxLayout()
        key_row.setContentsMargins(0, 0, 0, 0)
        key_row.setSpacing(8)
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.show_key, 0, Qt.AlignmentFlag.AlignVCenter)

        self.max_items = NoWheelSpinBox(ai_card)
        self.max_items.setRange(5, 300)
        self.max_items.setFixedWidth(96)
        self.max_items.setValue(max(5, min(300, cfg.llm_max_items)))
        self.max_items.setToolTip("单次最多把多少条待定项送给模型")

        max_row = QHBoxLayout()
        max_row.setContentsMargins(0, 0, 0, 0)
        max_row.setSpacing(8)
        max_row.addWidget(self.max_items)
        max_row.addWidget(QLabel("条 / 批", ai_card), 0, Qt.AlignmentFlag.AlignVCenter)
        max_row.addStretch(1)

        ai_grid = QGridLayout()
        ai_grid.setContentsMargins(0, 2, 0, 0)
        ai_grid.setHorizontalSpacing(14)
        ai_grid.setVerticalSpacing(10)
        ai_grid.addWidget(_field_label("接口地址", ai_card), 0, 0)
        ai_grid.addWidget(self.base_edit, 0, 1, 1, 2)
        ai_grid.addWidget(_field_label("模型名称", ai_card), 1, 0)
        ai_grid.addWidget(self.model_edit, 1, 1, 1, 2)
        ai_grid.addWidget(_field_label("API Key", ai_card), 2, 0)
        ai_grid.addLayout(key_row, 2, 1, 1, 2)
        ai_grid.addWidget(_field_label("单批上限", ai_card), 3, 0)
        ai_grid.addLayout(max_row, 3, 1, 1, 2)

        self.test_btn = _action_button(
            ai_card,
            "测试AI连接",
            "用当前填写的接口地址、模型与 API Key 发送一个 1 token 的请求，验证服务是否连通",
        )
        set_variant(self.test_btn, "primary")
        self.test_btn.clicked.connect(self.test)
        self.ai_status = QLabel("", ai_card)
        self.ai_status.setWordWrap(True)
        self.ai_status.setProperty("role", "hint")
        self.ai_status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        # 长错误信息只在本行内折行，不把设置页横向撑宽
        self.ai_status.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )

        ai_action_row = QHBoxLayout()
        ai_action_row.setContentsMargins(0, 2, 0, 0)
        ai_action_row.setSpacing(10)
        ai_action_row.addWidget(self.test_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        ai_action_row.addWidget(self.ai_status, 1, Qt.AlignmentFlag.AlignVCenter)
        ai_grid.addLayout(ai_action_row, 4, 1, 1, 2)
        ai_grid.setColumnStretch(1, 1)
        ai_box.addLayout(ai_grid)
        ai_box.addWidget(
            _hint("密钥以明文保存在本机配置；环境变量 MINXI_LLM_API_KEY 优先。", ai_card)
        )
        layout.addWidget(ai_card)

        # ---------------------------------------------------------- 文件位置
        pos_card, pos_box = _settings_card(
            body, "文件位置", "日志目录自动保存后立即生效；配置文件迁移需重启。"
        )

        self.log_edit = QLineEdit(pos_card)
        self.log_edit.setPlaceholderText(str(logfile.default_log_dir()))
        self.log_edit.setText(cfg.log_dir)
        log_browse = _action_button(pos_card, "浏览…", "选择日志输出目录")
        log_browse.clicked.connect(self._pick_log_dir)
        log_open = _action_button(pos_card, "打开", "在资源管理器中打开日志目录")
        log_open.clicked.connect(self._open_log_dir)

        log_row = QHBoxLayout()
        log_row.setContentsMargins(0, 0, 0, 0)
        log_row.setSpacing(8)
        log_row.addWidget(self.log_edit, 1)
        log_row.addWidget(log_browse)
        log_row.addWidget(log_open)

        self.cfg_edit = QLineEdit(pos_card)
        self.cfg_edit.setText(str(config_mod.config_path()))

        cfg_browse = _action_button(pos_card, "更改…", "选择另一个位置存放 config.json")
        cfg_browse.clicked.connect(self._pick_config_path)
        self.cfg_apply_btn = _action_button(
            pos_card,
            "迁移…",
            "把配置文件迁移到上面的路径（确认后立即执行，重启软件后生效）",
        )
        self.cfg_apply_btn.setEnabled(False)
        self.cfg_apply_btn.clicked.connect(self._apply_config_path)
        self.cfg_edit.textChanged.connect(self._sync_cfg_apply_btn)
        cfg_open = _action_button(pos_card, "打开", "在资源管理器中定位当前配置文件")
        cfg_open.clicked.connect(self._open_config_dir)

        cfg_row = QHBoxLayout()
        cfg_row.setContentsMargins(0, 0, 0, 0)
        cfg_row.setSpacing(8)
        cfg_row.addWidget(self.cfg_edit, 1)
        cfg_row.addWidget(cfg_browse)
        cfg_row.addWidget(self.cfg_apply_btn)
        cfg_row.addWidget(cfg_open)

        self.log_default_hint = _hint("", pos_card)
        self.restart_hint = QLabel("", pos_card)
        self.restart_hint.setObjectName("restartHint")
        self.restart_hint.setWordWrap(True)
        self.restart_hint.hide()

        pos_grid = QGridLayout()
        pos_grid.setContentsMargins(0, 2, 0, 0)
        pos_grid.setHorizontalSpacing(14)
        pos_grid.setVerticalSpacing(10)
        pos_grid.addWidget(_field_label("日志目录", pos_card), 0, 0)
        pos_grid.addLayout(log_row, 0, 1)
        pos_grid.addWidget(_field_label("配置文件", pos_card), 1, 0)
        pos_grid.addLayout(cfg_row, 1, 1)
        pos_grid.addWidget(self.log_default_hint, 2, 1)
        pos_grid.setColumnStretch(1, 1)
        pos_box.addLayout(pos_grid)
        pos_box.addWidget(self.restart_hint)
        layout.addWidget(pos_card)

        # ---------------------------------------------------------- 动漫管理
        lib_card, lib_box = _settings_card(
            body, "动漫管理", "「动漫管理」页使用的番剧 / 剧场版根目录与索引文件。"
        )

        self.lib_tv_edit = QLineEdit(lib_card)
        self.lib_tv_edit.setPlaceholderText("例如 E:\\anime\\B番剧")
        self.lib_tv_edit.setText(cfg.library_tv_root)
        self.lib_tv_edit.setClearButtonEnabled(True)
        lib_tv_browse = _action_button(lib_card, "浏览…", "选择番剧根目录")
        lib_tv_browse.clicked.connect(
            lambda _checked=False: self._pick_library_dir(self.lib_tv_edit, "选择番剧根目录")
        )
        lib_tv_row = QHBoxLayout()
        lib_tv_row.setContentsMargins(0, 0, 0, 0)
        lib_tv_row.setSpacing(8)
        lib_tv_row.addWidget(self.lib_tv_edit, 1)
        lib_tv_row.addWidget(lib_tv_browse)

        self.lib_movie_edit = QLineEdit(lib_card)
        self.lib_movie_edit.setPlaceholderText("例如 E:\\anime\\A剧场版")
        self.lib_movie_edit.setText(cfg.library_movie_root)
        self.lib_movie_edit.setClearButtonEnabled(True)
        lib_movie_browse = _action_button(lib_card, "浏览…", "选择剧场版根目录")
        lib_movie_browse.clicked.connect(
            lambda _checked=False: self._pick_library_dir(
                self.lib_movie_edit, "选择剧场版根目录"
            )
        )
        lib_movie_row = QHBoxLayout()
        lib_movie_row.setContentsMargins(0, 0, 0, 0)
        lib_movie_row.setSpacing(8)
        lib_movie_row.addWidget(self.lib_movie_edit, 1)
        lib_movie_row.addWidget(lib_movie_browse)

        self.lib_index_edit = QLineEdit(lib_card)
        self.lib_index_edit.setPlaceholderText(str(library_mod.default_index_path()))
        self.lib_index_edit.setText(cfg.library_index_path)
        self.lib_index_edit.setClearButtonEnabled(True)
        lib_index_browse = _action_button(
            lib_card, "浏览…", "选择索引 JSON 的存放位置（默认放在程序数据目录）"
        )
        lib_index_browse.clicked.connect(self._pick_library_index)
        lib_index_row = QHBoxLayout()
        lib_index_row.setContentsMargins(0, 0, 0, 0)
        lib_index_row.setSpacing(8)
        lib_index_row.addWidget(self.lib_index_edit, 1)
        lib_index_row.addWidget(lib_index_browse)

        lib_grid = QGridLayout()
        lib_grid.setContentsMargins(0, 2, 0, 0)
        lib_grid.setHorizontalSpacing(14)
        lib_grid.setVerticalSpacing(10)
        lib_grid.addWidget(_field_label("番剧根目录", lib_card), 0, 0)
        lib_grid.addLayout(lib_tv_row, 0, 1)
        lib_grid.addWidget(_field_label("剧场版根目录", lib_card), 1, 0)
        lib_grid.addLayout(lib_movie_row, 1, 1)
        lib_grid.addWidget(_field_label("索引文件位置", lib_card), 2, 0)
        lib_grid.addLayout(lib_index_row, 2, 1)
        lib_grid.setColumnStretch(1, 1)
        lib_box.addLayout(lib_grid)
        lib_box.addWidget(
            _hint(
                f"索引文件留空则写到默认位置：{library_mod.default_index_path()}；"
                "封面图片缓存在同目录的 covers 文件夹。",
                lib_card,
            )
        )
        layout.addWidget(lib_card)

        # ---------------------------------------------------------- 播放器设置
        player_card, player_box = _settings_card(
            body, "播放器设置", "续播、观看历史与画面增强。"
        )
        # 配置键沿用 player_resume_last；界面用「播放进度」避免和「播放集数」混淆
        self.player_resume_last = QCheckBox("自动跳转到上次播放进度", player_card)
        self.player_resume_last.setCursor(Qt.CursorShape.PointingHandCursor)
        self.player_resume_last.setToolTip(
            "开启后：打开看过的视频会自动跳到上次退出的播放进度继续播放。\n"
            "关闭后：每次打开都从头开始播放（播放进度仍会记录，详情页仍显示上次进度）。"
        )
        self.player_resume_episode = QCheckBox("自动跳转至上次播放集数", player_card)
        self.player_resume_episode.setCursor(Qt.CursorShape.PointingHandCursor)
        self.player_resume_episode.setToolTip(
            "开启后：在动漫仓库点「立即播放」时自动打开上次观看的那一集。\n"
            "关闭后：每次从作品详情点「立即播放」都从第 1 集开始（仍可在播放页内选集 / 切集；\n"
            "观看历史卡片是手动点选某一集，仍播放卡片上显示的那一集）。"
        )
        self.player_save_history = QCheckBox("保存历史播放记录", player_card)
        self.player_save_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self.player_save_history.setToolTip(
            "开启后：观看作品会记录到「动漫仓库」顶部的观看历史条（同一部作品只留一条，最近看的在最前）。\n"
            "关闭后：不再新增观看历史，也不再更新已有历史条目的进度；\n"
            "各视频的播放进度与续播仍照常记录（不受影响）。"
        )
        player_options = QVBoxLayout()
        player_options.setContentsMargins(0, 0, 0, 0)
        player_options.setSpacing(8)
        for checkbox in (
            self.player_resume_last,
            self.player_resume_episode,
            self.player_save_history,
        ):
            player_options.addLayout(_checkbox_row(player_card, checkbox))
        player_box.addLayout(player_options)
        player_box.addWidget(_rule(player_card))

        self.player_history_limit = NoWheelSpinBox(player_card)
        self.player_history_limit.setRange(
            watch_mod.HISTORY_LIMIT_MIN, watch_mod.HISTORY_LIMIT_MAX
        )
        self.player_history_limit.setValue(watch_mod.HISTORY_LIMIT)
        self.player_history_limit.setSuffix(" 条")
        self.player_history_limit.setFixedWidth(104)
        self.player_history_limit.setToolTip(
            "观看历史最多保留多少部作品（同一部作品只占一条，新看的挤掉最旧的）。\n"
            f"默认 {watch_mod.HISTORY_LIMIT}，可填 {watch_mod.HISTORY_LIMIT_MIN}~"
            f"{watch_mod.HISTORY_LIMIT_MAX}；调小后立即裁掉超出部分。"
        )
        self.player_save_history.toggled.connect(self._sync_history_limit_enabled)

        self.player_seek_seconds = NoWheelSpinBox(player_card)
        self.player_seek_seconds.setRange(
            player_mod.SEEK_SECONDS_MIN, player_mod.SEEK_SECONDS_MAX
        )
        self.player_seek_seconds.setValue(player_mod.SEEK_SECONDS_DEFAULT)
        self.player_seek_seconds.setSuffix(" 秒")
        self.player_seek_seconds.setFixedWidth(104)
        self.player_seek_seconds.setToolTip(
            "播放时按 ← / → 单次快退 / 快进的时长（秒）。\n"
            f"默认 {player_mod.SEEK_SECONDS_DEFAULT} 秒，可填 "
            f"{player_mod.SEEK_SECONDS_MIN}~{player_mod.SEEK_SECONDS_MAX}；保存后立即生效。"
        )

        self.player_super_resolution = NoWheelComboBox(player_card)
        for mode_value, mode_text in superres.MODES:
            self.player_super_resolution.addItem(mode_text, mode_value)
        self.player_super_resolution.setFixedWidth(120)
        self.player_super_resolution.setToolTip(
            "内置播放器的 GPU 超分辨率（参考 PiliPlus 的 Anime4K 着色器链思路）：\n"
            "禁用：直接显示原始画面；\n"
            "效率：高光钳制去光环 → Catmull-Rom 双三次超采样 → 轻度边缘修复；\n"
            "画质：高光钳制去光环 → Lanczos3 超采样 → 双尺度边缘自适应修复（GPU 占用更高）。\n"
            "没有 OpenGL 时自动退回 CPU 高质量缩放。"
        )

        self.player_frame_gen = NoWheelComboBox(player_card)
        for mode_value, mode_text in framegen.MODES:
            self.player_frame_gen.addItem(mode_text, mode_value)
        self.player_frame_gen.setFixedWidth(120)
        self.player_frame_gen.setToolTip(
            "内置播放器的实时补帧（参考 mpv + VapourSynth / Magpie 的实时管道约束）：\n"
            "禁用：直接按源帧率显示；\n"
            "混合：相邻两帧按相位线性混合，最快，CPU 回退也可用；\n"
            "光流：GPU 在低分辨率上做双向运动估计，再运动补偿插帧，平移镜头更清晰。\n"
            "实时补帧需要等下一帧来配对，画面比声音晚约一个源帧间隔，"
            "播放仍以音频为主时钟；源帧率已达目标时自动直通。"
        )
        self.player_frame_gen_fps = NoWheelComboBox(player_card)
        for fps in framegen.FPS_OPTIONS:
            self.player_frame_gen_fps.addItem(framegen.fps_label(fps), fps)
        self.player_frame_gen_fps.setFixedWidth(110)
        self.player_frame_gen_fps.setToolTip(
            "补帧的显示节奏上限：60 / 90 / 120 fps。\n"
            "源帧到达间隔已短于目标帧间隔时不再插帧（直通），避免白费 GPU 又多一帧延迟；"
            "目标帧率越高，GPU 与显示端压力越大。"
        )
        fg_row = QHBoxLayout()
        fg_row.setContentsMargins(0, 0, 0, 0)
        fg_row.setSpacing(10)
        fg_row.addWidget(self.player_frame_gen, 0, Qt.AlignmentFlag.AlignVCenter)
        fg_row.addWidget(_field_label("目标帧率", player_card), 0, Qt.AlignmentFlag.AlignVCenter)
        fg_row.addWidget(self.player_frame_gen_fps, 0, Qt.AlignmentFlag.AlignVCenter)
        fg_row.addStretch(1)

        player_grid = QGridLayout()
        player_grid.setContentsMargins(0, 0, 0, 0)
        player_grid.setHorizontalSpacing(14)
        player_grid.setVerticalSpacing(10)
        player_grid.addWidget(_field_label("快退快进时长", player_card), 0, 0)
        player_grid.addWidget(self.player_seek_seconds, 0, 1)
        player_grid.addWidget(_field_label("最大播放记录", player_card), 1, 0)
        player_grid.addWidget(self.player_history_limit, 1, 1)
        player_grid.addWidget(_field_label("超分辨率", player_card), 2, 0)
        player_grid.addWidget(self.player_super_resolution, 2, 1)
        player_grid.addWidget(_field_label("实时补帧", player_card), 3, 0)
        player_grid.addLayout(fg_row, 3, 1)
        player_grid.setColumnStretch(1, 1)
        player_box.addLayout(player_grid)
        player_box.addWidget(
            _hint("「超分」「补帧」也可在播放页工具栏随时切换，立即生效。", player_card)
        )
        layout.addWidget(player_card)

        # ---------------------------------------------------------- BT 下载器
        bt_card, bt_box = _settings_card(
            body,
            "下载器设置",
            "内置下载器无需外部程序；使用 BitComet 时需指定安装目录。",
        )

        self.engine_combo = NoWheelComboBox(bt_card)
        self.engine_combo.addItem("内置下载器（无需外部程序）", btclient.ENGINE_BUILTIN)
        self.engine_combo.addItem("比特彗星 BitComet（外部程序）", btclient.ENGINE_BITCOMET)
        self.engine_combo.setToolTip("默认使用内置下载器；需要下载磁力链接时可切换为比特彗星")

        self.bitcomet_edit = QLineEdit(bt_card)
        self.bitcomet_edit.setPlaceholderText(
            "例如 C:\\Program Files\\BitComet（含 BitComet.exe 的文件夹）"
        )
        self.bitcomet_edit.setClearButtonEnabled(True)
        bitcomet_browse = _action_button(bt_card, "浏览…", "选择比特彗星目录")
        bitcomet_browse.clicked.connect(self._pick_bitcomet_dir)
        bitcomet_check = _action_button(bt_card, "检测", "检查这个目录里有没有 BitComet.exe")
        bitcomet_check.clicked.connect(self._check_bitcomet)

        bitcomet_row = QHBoxLayout()
        bitcomet_row.setContentsMargins(0, 0, 0, 0)
        bitcomet_row.setSpacing(8)
        bitcomet_row.addWidget(self.bitcomet_edit, 1)
        bitcomet_row.addWidget(bitcomet_browse)
        bitcomet_row.addWidget(bitcomet_check)

        self.anime_dir_edit = QLineEdit(bt_card)
        self.anime_dir_edit.setPlaceholderText(str(btclient.default_download_dir()))
        self.anime_dir_edit.setClearButtonEnabled(True)
        anime_browse = _action_button(bt_card, "浏览…", "选择动漫下载保存目录")
        anime_browse.clicked.connect(self._pick_anime_dir)

        anime_dir_row = QHBoxLayout()
        anime_dir_row.setContentsMargins(0, 0, 0, 0)
        anime_dir_row.setSpacing(8)
        anime_dir_row.addWidget(self.anime_dir_edit, 1)
        anime_dir_row.addWidget(anime_browse)

        self.bt_port = NoWheelSpinBox(bt_card)
        self.bt_port.setRange(1024, 65535)
        self.bt_port.setFixedWidth(96)
        self.bt_port.setToolTip("内置下载器向 tracker 报告 / 监听的端口；被占用时换一个即可")
        self.bt_max_peers = NoWheelSpinBox(bt_card)
        self.bt_max_peers.setRange(5, 200)
        self.bt_max_peers.setFixedWidth(88)
        self.bt_max_peers.setToolTip("单个内置下载任务同时连接的节点上限")

        bt_row = QHBoxLayout()
        bt_row.setContentsMargins(0, 0, 0, 0)
        bt_row.setSpacing(8)
        bt_row.addWidget(_field_label("端口", bt_card), 0, Qt.AlignmentFlag.AlignVCenter)
        bt_row.addWidget(self.bt_port, 0, Qt.AlignmentFlag.AlignVCenter)
        bt_row.addSpacing(12)
        bt_row.addWidget(
            _field_label("最大连接节点数", bt_card), 0, Qt.AlignmentFlag.AlignVCenter
        )
        bt_row.addWidget(self.bt_max_peers, 0, Qt.AlignmentFlag.AlignVCenter)
        bt_row.addStretch(1)

        self.bt_retries = NoWheelSpinBox(bt_card)
        self.bt_retries.setRange(0, 10)
        self.bt_retries.setSpecialValueText("不自动重试")
        self.bt_retries.setFixedWidth(104)
        self.bt_retries.setToolTip("内置下载器失败后自动重新开始的次数；0 表示失败就停")
        self.bt_retry_delay = NoWheelSpinBox(bt_card)
        self.bt_retry_delay.setRange(1, 600)
        self.bt_retry_delay.setSuffix(" 秒")
        self.bt_retry_delay.setFixedWidth(94)
        self.bt_retry_delay.setToolTip("第 1 次重试前等待的秒数；第 n 次等 n 倍（5 秒、10 秒……）")
        self.bt_notify = QCheckBox("下载失败时提醒（托盘通知 + 任务栏闪烁）", bt_card)
        self.bt_notify.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bt_notify.setToolTip("自动重试用完后仍然失败时提醒；不勾也会在任务表里标红并写进终端")

        retry_row = QHBoxLayout()
        retry_row.setContentsMargins(0, 0, 0, 0)
        retry_row.setSpacing(8)
        retry_row.addWidget(_field_label("重试次数", bt_card), 0, Qt.AlignmentFlag.AlignVCenter)
        retry_row.addWidget(self.bt_retries, 0, Qt.AlignmentFlag.AlignVCenter)
        retry_row.addSpacing(12)
        retry_row.addWidget(
            _field_label("每次重试等待", bt_card), 0, Qt.AlignmentFlag.AlignVCenter
        )
        retry_row.addWidget(self.bt_retry_delay, 0, Qt.AlignmentFlag.AlignVCenter)
        retry_row.addStretch(1)

        # 提醒勾选框单独一行：避免把设置页撑宽
        retry_box = QVBoxLayout()
        retry_box.setContentsMargins(0, 0, 0, 0)
        retry_box.setSpacing(8)
        retry_box.addLayout(retry_row)
        retry_box.addLayout(_checkbox_row(bt_card, self.bt_notify))

        self.bt_status = QLabel("", bt_card)
        self.bt_status.setWordWrap(True)
        self.bt_status.setProperty("role", "hint")

        bt_grid = QGridLayout()
        bt_grid.setContentsMargins(0, 2, 0, 0)
        bt_grid.setHorizontalSpacing(14)
        bt_grid.setVerticalSpacing(10)
        bt_grid.addWidget(_field_label("下载方式", bt_card), 0, 0)
        bt_grid.addWidget(self.engine_combo, 0, 1)
        bt_grid.addWidget(_field_label("比特彗星目录", bt_card), 1, 0)
        bt_grid.addLayout(bitcomet_row, 1, 1)
        bt_grid.addWidget(_field_label("下载保存目录", bt_card), 2, 0)
        bt_grid.addLayout(anime_dir_row, 2, 1)
        bt_grid.addWidget(_field_label("内置下载器", bt_card), 3, 0)
        bt_grid.addLayout(bt_row, 3, 1)
        bt_grid.addWidget(_field_label("失败与重试", bt_card), 4, 0)
        bt_grid.addLayout(retry_box, 4, 1)
        bt_grid.addWidget(self.bt_status, 5, 1)
        bt_grid.setColumnStretch(1, 1)
        bt_box.addLayout(bt_grid)
        bt_box.addWidget(
            _hint("BitComet 目录需含 BitComet.exe；下载目录留空使用默认位置。", bt_card)
        )
        self.engine_combo.currentIndexChanged.connect(self._on_engine_changed)
        layout.addWidget(bt_card)

        # ---------------------------------------------------------- 状态
        self._status_level = ""
        self._bt_level = ""
        self.status = QLabel("", body)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.path_note = QLabel("", body)
        self.path_note.setProperty("role", "hint")
        self.path_note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.path_note.setWordWrap(True)
        layout.addWidget(self.path_note)

        layout.addStretch(1)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(body)
        scroll.viewport().setAutoFillBackground(False)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 20, 22, 18)
        outer.setSpacing(0)
        outer.addWidget(scroll)

        self._ai_level = ""
        self.reload()

    # ------------------------------------------------------------------ 状态

    def has_unsaved_changes(self) -> bool:
        """当前表单相对已保存配置是否有改动（离开设置页时用来决定是否自动保存）。"""
        cfg = self.cfg
        if self.base_edit.text().strip() != (cfg.llm_base_url or "").strip():
            return True
        if self.model_edit.text().strip() != (cfg.llm_model or "").strip():
            return True
        if self.key_edit.text().strip() != (cfg.llm_api_key or "").strip():
            return True
        if self.max_items.value() != max(5, min(300, int(cfg.llm_max_items or 60))):
            return True
        if btclient.normalize_engine(self.engine_combo.currentData()) != btclient.normalize_engine(
            cfg.anime_engine
        ):
            return True
        if self.bitcomet_edit.text().strip() != (cfg.bitcomet_dir or "").strip():
            return True
        if self.anime_dir_edit.text().strip() != (cfg.anime_save_dir or "").strip():
            return True
        if self.bt_port.value() != max(1024, min(65535, int(cfg.bt_port or 6881))):
            return True
        if self.bt_max_peers.value() != max(5, min(200, int(cfg.bt_max_peers or 50))):
            return True
        if self.bt_retries.value() != max(
            0, min(10, int(getattr(cfg, "bt_max_retries", 2)))
        ):
            return True
        if self.bt_retry_delay.value() != max(
            1, min(600, int(getattr(cfg, "bt_retry_delay", 5) or 5))
        ):
            return True
        if bool(self.bt_notify.isChecked()) != bool(getattr(cfg, "bt_notify", True)):
            return True
        if self.log_edit.text().strip() != (cfg.log_dir or "").strip():
            return True
        if self.lib_tv_edit.text().strip() != (cfg.library_tv_root or "").strip():
            return True
        if self.lib_movie_edit.text().strip() != (cfg.library_movie_root or "").strip():
            return True
        if self.lib_index_edit.text().strip() != (cfg.library_index_path or "").strip():
            return True
        if bool(self.player_resume_last.isChecked()) != bool(
            getattr(cfg, "player_resume_last", True)
        ):
            return True
        if bool(self.player_resume_episode.isChecked()) != bool(
            getattr(cfg, "player_resume_episode", True)
        ):
            return True
        if bool(self.player_save_history.isChecked()) != bool(
            getattr(cfg, "player_save_history", True)
        ):
            return True
        if self.player_history_limit.value() != watch_mod.normalize_history_limit(
            getattr(cfg, "player_history_limit", watch_mod.HISTORY_LIMIT)
        ):
            return True
        if self.player_seek_seconds.value() != player_mod.normalize_seek_seconds(
            getattr(cfg, "player_seek_seconds", player_mod.SEEK_SECONDS_DEFAULT)
        ):
            return True
        if superres.normalize_mode(self.player_super_resolution.currentData()) != (
            superres.normalize_mode(
                getattr(cfg, "player_super_resolution", superres.DEFAULT_MODE)
            )
        ):
            return True
        if framegen.normalize_mode(self.player_frame_gen.currentData()) != (
            framegen.normalize_mode(
                getattr(cfg, "player_frame_gen", framegen.DEFAULT_MODE)
            )
        ):
            return True
        if framegen.normalize_fps(self.player_frame_gen_fps.currentData()) != (
            framegen.normalize_fps(
                getattr(cfg, "player_frame_gen_fps", framegen.DEFAULT_FPS)
            )
        ):
            return True
        if self.cfg_edit.text().strip() != str(config_mod.config_path()):
            return True
        if self._selected_scale() != config_mod.normalize_ui_scale(cfg.ui_scale):
            return True
        return False

    def autosave_on_leave(self) -> bool:
        """离开设置页时调用：有改动就自动保存，返回是否真的写入了配置。"""
        if not self.has_unsaved_changes():
            return False
        return self._save(auto=True)

    def reload(self) -> None:
        """从配置重新读一遍，避免设置页与别处改动的值不一致。"""
        self.base_edit.setText(self.cfg.llm_base_url)
        self.model_edit.setText(self.cfg.llm_model)
        self.key_edit.setText(self.cfg.llm_api_key)
        self.max_items.setValue(max(5, min(300, self.cfg.llm_max_items)))

        self.log_edit.setText(self.cfg.log_dir)
        self.lib_tv_edit.setText(self.cfg.library_tv_root)
        self.lib_movie_edit.setText(self.cfg.library_movie_root)
        self.lib_index_edit.setText(self.cfg.library_index_path)
        self.player_resume_last.setChecked(
            bool(getattr(self.cfg, "player_resume_last", True))
        )
        self.player_resume_episode.setChecked(
            bool(getattr(self.cfg, "player_resume_episode", True))
        )
        self.player_save_history.setChecked(
            bool(getattr(self.cfg, "player_save_history", True))
        )
        self.player_history_limit.setValue(
            watch_mod.normalize_history_limit(
                getattr(self.cfg, "player_history_limit", watch_mod.HISTORY_LIMIT)
            )
        )
        self.player_seek_seconds.setValue(
            player_mod.normalize_seek_seconds(
                getattr(
                    self.cfg, "player_seek_seconds", player_mod.SEEK_SECONDS_DEFAULT
                )
            )
        )
        sr_mode = superres.normalize_mode(
            getattr(self.cfg, "player_super_resolution", superres.DEFAULT_MODE)
        )
        sr_index = self.player_super_resolution.findData(sr_mode)
        self.player_super_resolution.setCurrentIndex(max(0, sr_index))
        fg_mode = framegen.normalize_mode(
            getattr(self.cfg, "player_frame_gen", framegen.DEFAULT_MODE)
        )
        fg_index = self.player_frame_gen.findData(fg_mode)
        self.player_frame_gen.setCurrentIndex(max(0, fg_index))
        fg_fps = framegen.normalize_fps(
            getattr(self.cfg, "player_frame_gen_fps", framegen.DEFAULT_FPS)
        )
        fps_index = self.player_frame_gen_fps.findData(fg_fps)
        self.player_frame_gen_fps.setCurrentIndex(max(0, fps_index))
        self._sync_history_limit_enabled(self.player_save_history.isChecked())
        self._refresh_path_note()

        self.engine_combo.blockSignals(True)
        engine_index = self.engine_combo.findData(
            btclient.normalize_engine(self.cfg.anime_engine)
        )
        self.engine_combo.setCurrentIndex(max(0, engine_index))
        self.engine_combo.blockSignals(False)
        self.bitcomet_edit.setText(self.cfg.bitcomet_dir)
        self.anime_dir_edit.setText(self.cfg.anime_save_dir)
        self.anime_dir_edit.setPlaceholderText(str(btclient.default_download_dir()))
        self.bt_port.setValue(max(1024, min(65535, int(self.cfg.bt_port or 6881))))
        self.bt_max_peers.setValue(max(5, min(200, int(self.cfg.bt_max_peers or 50))))
        self.bt_retries.setValue(max(0, min(10, int(getattr(self.cfg, "bt_max_retries", 2)))))
        self.bt_retry_delay.setValue(
            max(1, min(600, int(getattr(self.cfg, "bt_retry_delay", 5) or 5)))
        )
        self.bt_notify.setChecked(bool(getattr(self.cfg, "bt_notify", True)))
        if (
            btclient.normalize_engine(self.cfg.anime_engine) == btclient.ENGINE_BITCOMET
            and self.cfg.bitcomet_dir.strip()
        ):
            probe = btclient.probe_bitcomet(self.cfg.bitcomet_dir)
            self._set_bt_status(probe.text(), "ok" if probe.ok else "warn")
        else:
            self._set_bt_status("", "")

        if os.environ.get("MINXI_LLM_API_KEY", "").strip():
            self._set_status("检测到环境变量 MINXI_LLM_API_KEY，实际调用会优先用它。", "warn")
        else:
            self._set_status("", "")

        default_dir = logfile.default_log_dir()
        self.log_default_hint.setText(f"留空则写到默认位置：{default_dir}")

        source, note = config_mod.config_source()
        editable = source != "env"
        self.cfg_edit.setReadOnly(not editable)
        self._sync_cfg_apply_btn()
        self._set_ai_status("", "")
        if note:
            self.cfg_edit.setToolTip(note)
            self.restart_hint.setText(note)
            self.restart_hint.show()
        elif not self._pending_restart:
            self.restart_hint.hide()
        self._refresh_scale_note()

    def _refresh_path_note(self) -> None:
        source, _note = config_mod.config_source()
        label = {"env": "环境变量", "pointer": "指针文件", "default": "默认位置"}[source]
        self.path_note.setText(f"当前配置文件（{label}）：{config_mod.config_path()}")

    @staticmethod
    def _level_color(level: str) -> str:
        colors = {
            "ok": theme.OK_INK,
            "warn": theme.AMBER,
            "error": theme.ERROR_INK,
            "": theme.MUTED_INK,
        }
        return colors.get(level, theme.MUTED_INK)

    def _apply_status(self) -> None:
        self.status.setStyleSheet(f"color: {self._level_color(self._status_level)};")

    def _set_status(self, text: str, level: str) -> None:
        self._status_level = level
        self._apply_status()
        self.status.setText(text)

    def _set_ai_status(self, text: str, level: str = "") -> None:
        self._ai_level = level
        self.ai_status.setStyleSheet(f"color: {self._level_color(level)};")
        self.ai_status.setText(text)

    def _sync_history_limit_enabled(self, checked: bool) -> None:
        """不保存历史时，「最大播放记录」输入框置灰（数值仍保留，重新勾选即可恢复）。"""
        self.player_history_limit.setEnabled(bool(checked))

    def _toggle_key(self, show: bool) -> None:
        self.key_edit.setEchoMode(QLineEdit.Normal if show else QLineEdit.Password)

    def _apply_preset(self, base_url: str, model: str) -> None:
        self.base_edit.setText(base_url)
        self.model_edit.setText(model)
        self._set_ai_status("已填入预设，填写 API Key 后可点「测试AI连接」验证。", "")

    # ------------------------------------------------------------------ 界面大小

    def _selected_scale(self) -> int:
        for percent, button in self.scale_buttons.items():
            if button.isChecked():
                return percent
        return config_mod.normalize_ui_scale(
            getattr(self.cfg, "ui_scale", config_mod.UI_SCALE_DEFAULT)
        )

    def _refresh_scale_note(self) -> None:
        """同步档位选中态，并说明「已保存 vs 当前生效」与是否需要重启。"""
        saved = config_mod.normalize_ui_scale(
            getattr(self.cfg, "ui_scale", config_mod.UI_SCALE_DEFAULT)
        )
        for percent, button in self.scale_buttons.items():
            button.setChecked(percent == saved)
        active = self._active_scale
        suffix = "（默认大小）" if active == config_mod.UI_SCALE_DEFAULT else ""
        if saved != active:
            self.scale_current.setText(
                f"当前生效：{active}%{suffix} · 已保存：{saved}%（重启后生效）"
            )
            self.scale_note.setText(
                f"界面大小已保存为 {saved}%。重启 mx_anime_tool 后，整个界面会按这个比例重新打开。"
            )
            self.scale_note.show()
            self.scale_restart_btn.show()
        else:
            self.scale_current.setText(f"当前生效：{active}%{suffix}")
            self.scale_note.hide()
            self.scale_restart_btn.hide()

    def _choose_scale(self, percent: int) -> None:
        percent = config_mod.normalize_ui_scale(percent)
        previous = config_mod.normalize_ui_scale(
            getattr(self.cfg, "ui_scale", config_mod.UI_SCALE_DEFAULT)
        )
        self.cfg.ui_scale = percent
        try:
            self.cfg.save()
        except OSError as exc:
            self.cfg.ui_scale = previous
            self._refresh_scale_note()
            self._set_status(f"界面大小保存失败：{exc}", "error")
            self.console.write(f"界面大小保存失败：{exc}", "error")
            return
        self._refresh_scale_note()
        if percent != self._active_scale:
            self._reveal_scale_hint()
            self.console.write(f"界面大小已设为 {percent}%，重启 mx_anime_tool 后生效", "ok")
        elif percent != previous:
            self.console.write(f"界面大小已设为 {percent}%（与当前生效大小一致）", "ok")

    def _reveal_scale_hint(self) -> None:
        """放大后窗口变矮，待重启提示可能落在视口外：滚动内外两层滚动区让它露出来。"""
        if not self.scale_note.isVisible():
            return
        inner = self.findChild(QScrollArea)
        outer = getattr(self.window(), "stage_scroll", None)

        def reveal() -> None:
            if inner is not None:
                inner.ensureWidgetVisible(self.scale_restart_btn, 16, 24)
            if outer is not None:
                outer.ensureWidgetVisible(self.scale_restart_btn, 24, 24)

        QTimer.singleShot(0, reveal)

    def _restart_now(self) -> None:
        saved = config_mod.normalize_ui_scale(
            getattr(self.cfg, "ui_scale", config_mod.UI_SCALE_DEFAULT)
        )
        if saved == self._active_scale:
            self._refresh_scale_note()
            return
        answer = QMessageBox.question(
            self,
            "重启 mx_anime_tool",
            f"现在以 {saved}% 的界面大小重新打开 mx_anime_tool？\n\n"
            "当前窗口会关闭，正在进行的任务（改名、下载等）会被中断。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            self.cfg.save()
        except OSError as exc:
            self._set_status(f"保存失败，无法重启：{exc}", "error")
            return
        project_root = str(Path(__file__).resolve().parents[2])
        started = QProcess.startDetached(sys.executable, ["-m", "minxi"], project_root)
        if isinstance(started, tuple):
            started = bool(started and started[0])
        if not started:
            self._set_status(
                f"没能自动重启，请手动关闭并重新打开 mx_anime_tool（已保存 {saved}%）。",
                "warn",
            )
            return
        self.window().close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # ------------------------------------------------------------------ 文件位置

    def _pick_log_dir(self) -> None:
        start = self.log_edit.text().strip() or str(logfile.log_dir())
        chosen = QFileDialog.getExistingDirectory(self, "选择日志输出目录", start)
        if chosen:
            self.log_edit.setText(Path(chosen).as_posix())

    def _pick_config_path(self) -> None:
        current = self.cfg_edit.text().strip() or str(config_mod.config_path())
        chosen, _filter = QFileDialog.getSaveFileName(
            self,
            "配置文件另存到",
            current,
            "配置文件 (*.json)",
        )
        if chosen:
            self.cfg_edit.setText(Path(chosen).as_posix())

    def _sync_cfg_apply_btn(self) -> None:
        """只有配置文件路径确实改了且可编辑时，「迁移…」按钮才可用。"""
        target = self.cfg_edit.text().strip()
        current = str(config_mod.config_path())
        changed = bool(target) and target != current
        self.cfg_apply_btn.setEnabled(changed and not self.cfg_edit.isReadOnly())

    def _apply_config_path(self) -> bool:
        """把配置文件迁移到输入框里的位置（确认后生效，需重启软件）。"""
        target_raw = self.cfg_edit.text().strip()
        target, problem = config_mod.normalize_target(target_raw)
        if problem:
            self._set_status(problem, "error")
            return False
        if target == config_mod.config_path():
            self._set_status("配置文件位置没有变化。", "warn")
            self._sync_cfg_apply_btn()
            return False
        return self._save(auto=False)

    def _open_log_dir(self) -> None:
        directory = Path(self.log_edit.text().strip() or logfile.log_dir())
        self._open_in_explorer(directory)

    def _open_config_dir(self) -> None:
        self._open_in_explorer(Path(self.cfg_edit.text().strip() or config_mod.config_path()).parent)

    def _open_in_explorer(self, directory: Path) -> None:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            os.startfile(str(directory))  # type: ignore[attr-defined]
        except (AttributeError, OSError) as exc:
            self._set_status(f"打开目录失败：{exc}", "error")

    def _resolve_log_dir(self) -> tuple[str, Path | None, str]:
        """返回 (要存进配置的值, 预演用的目录, 错误说明)。"""
        raw = self.log_edit.text().strip().strip('"')
        if not raw:
            return "", logfile.default_log_dir(), ""
        path = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not path.is_absolute():
            return "", None, "日志目录要填绝对路径，例如 D:\\minxi\\logs。"
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".minxi_write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            return "", None, f"日志目录不可写：{exc}"
        stored = "" if path == logfile.default_log_dir() else str(path)
        return stored, path, ""

    # ------------------------------------------------------------------ BT 下载器

    def _pick_bitcomet_dir(self) -> None:
        start = self.bitcomet_edit.text().strip() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(
            self, "选择比特彗星程序目录（含 BitComet.exe）", start
        )
        if chosen:
            self.bitcomet_edit.setText(chosen)
            self._check_bitcomet()

    def _pick_library_dir(self, edit: QLineEdit, title: str) -> None:
        start = edit.text().strip() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, title, start)
        if chosen:
            edit.setText(chosen)

    def _pick_library_index(self) -> None:
        current = self.lib_index_edit.text().strip() or str(library_mod.default_index_path())
        chosen, _filter = QFileDialog.getSaveFileName(
            self, "选择索引文件位置", current, "索引文件 (*.json)"
        )
        if chosen:
            self.lib_index_edit.setText(Path(chosen).as_posix())

    def _resolve_library_dir(self, raw: str, label: str) -> tuple[str, str]:
        text = raw.strip().strip('"').strip("'")
        if not text:
            return "", ""
        path = Path(os.path.expandvars(os.path.expanduser(text)))
        if not path.is_absolute():
            return "", f"{label}要填绝对路径，例如 E:\\anime。"
        if not path.is_dir():
            return "", f"{label}不存在：{path}"
        return str(path), ""

    def _pick_anime_dir(self) -> None:
        start = self.anime_dir_edit.text().strip() or str(btclient.default_download_dir())
        chosen = QFileDialog.getExistingDirectory(self, "选择动漫下载保存目录", start)
        if chosen:
            self.anime_dir_edit.setText(chosen)

    def _check_bitcomet(self) -> btclient.BitCometProbe:
        probe = btclient.probe_bitcomet(self.bitcomet_edit.text())
        self._set_bt_status(probe.text(), "ok" if probe.ok else "warn")
        return probe

    def _apply_bt_status(self) -> None:
        colors = {
            "ok": theme.OK_INK,
            "warn": theme.AMBER,
            "error": theme.ERROR_INK,
            "": theme.MUTED_INK,
        }
        self.bt_status.setStyleSheet(
            f"color: {colors.get(self._bt_level, theme.MUTED_INK)};"
        )

    def _set_bt_status(self, text: str, level: str) -> None:
        self._bt_level = level
        self._apply_bt_status()
        self.bt_status.setText(text)

    def refresh_theme(self) -> None:
        """白天 / 黑夜切换后：重刷状态文字颜色。"""
        self._apply_status()
        self._apply_bt_status()
        self.ai_status.setStyleSheet(f"color: {self._level_color(self._ai_level)};")

    def _on_engine_changed(self, _index: int) -> None:
        engine = btclient.normalize_engine(self.engine_combo.currentData())
        if engine == btclient.ENGINE_BUILTIN:
            self._set_bt_status("当前：内置下载器，不需要配置 BitComet。", "")
        elif self.bitcomet_edit.text().strip():
            self._check_bitcomet()
        else:
            self._set_bt_status("当前：比特彗星。请填写比特彗星目录后点「检测」。", "warn")

    # ------------------------------------------------------------------ 动作

    def _collect(self, *, report=None) -> llm.LlmConfig | None:
        report = report or self._set_status
        base_url = self.base_edit.text().strip()
        model = self.model_edit.text().strip()
        key = self.key_edit.text().strip()
        if not base_url.startswith(("http://", "https://")):
            report("接口地址要以 http:// 或 https:// 开头。", "error")
            return None
        if not model:
            report("模型名称不能为空。", "error")
            return None
        return llm.LlmConfig(
            base_url=base_url,
            model=model,
            api_key=llm.resolve_key(key),
            timeout=30,
            max_items=self.max_items.value(),
        )

    def _fail(self, message: str, auto: bool) -> bool:
        if auto:
            text = f"设置未自动保存：{message}"
            self._set_status(text, "error")
            self.console.write(text, "warn")
        else:
            self._set_status(message, "error")
        return False

    def save(self) -> None:
        self._save(auto=False)

    def _save(self, *, auto: bool) -> bool:
        llm_cfg = self._collect()
        if llm_cfg is None:
            return self._fail(self.status.text(), auto)

        engine = btclient.normalize_engine(self.engine_combo.currentData())
        bitcomet_dir = self.bitcomet_edit.text().strip()
        if engine == btclient.ENGINE_BITCOMET:
            probe = btclient.probe_bitcomet(bitcomet_dir)
            if not probe.ok:
                self._set_bt_status(probe.text(), "error")
                return self._fail(
                    f"比特彗星不可用：{probe.message}。请改对目录，或把下载方式换成内置下载器。",
                    auto,
                )
        anime_dir_value = ""
        anime_dir_raw = self.anime_dir_edit.text().strip()
        if anime_dir_raw:
            expanded = btclient.resolve_save_dir(anime_dir_raw)
            if not expanded.is_absolute():
                return self._fail(
                    "下载保存目录要填绝对路径，例如 D:\\Anime，或留空使用默认目录。", auto
                )
            try:
                expanded.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return self._fail(f"下载保存目录不可用：{exc}", auto)
            anime_dir_value = (
                anime_dir_raw if expanded != btclient.default_download_dir() else ""
            )

        log_value, _log_dir, problem = self._resolve_log_dir()
        if problem:
            return self._fail(problem, auto)

        target_raw = self.cfg_edit.text().strip()
        target, problem = config_mod.normalize_target(target_raw)
        skip_relocate = False
        if auto and (problem or target != config_mod.config_path()):
            # 自动保存不擅自迁移配置文件位置（需要用户明确确认），其余字段照常保存
            target = config_mod.config_path()
            problem = ""
            skip_relocate = True
        if problem:
            return self._fail(problem, auto)

        tv_root, problem = self._resolve_library_dir(self.lib_tv_edit.text(), "番剧根目录")
        if problem:
            return self._fail(problem, auto)
        movie_root, problem = self._resolve_library_dir(self.lib_movie_edit.text(), "剧场版根目录")
        if problem:
            return self._fail(problem, auto)
        index_value, problem = library_mod.normalize_index_setting(self.lib_index_edit.text())
        if problem:
            return self._fail(problem, auto)
        if index_value:
            try:
                Path(index_value).parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return self._fail(f"索引文件目录不可用：{exc}", auto)

        moving = target != config_mod.config_path()
        if moving:
            note = ""
            source, _ = config_mod.config_source()
            if source == "env":
                return self._fail(
                    f"当前路径由环境变量 {config_mod.ENV_CONFIG} 指定，界面无法修改。", auto
                )
            if config_mod.default_config_path().is_file() and source == "default":
                note = "\n\n注意：原配置文件会保留在原处，不会自动删除。"
            answer = QMessageBox.question(
                self,
                "更改配置文件位置",
                f"把配置文件保存到：\n{target}\n\n"
                f"原位置：{config_mod.config_path()}\n\n"
                f"更改后需要重启软件才会生效。{note}",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return False

        # 先更新内存里的值，再落盘——迁移时写出去的必须是完整配置
        self.cfg.llm_base_url = self.base_edit.text().strip()
        self.cfg.llm_model = self.model_edit.text().strip()
        self.cfg.llm_api_key = self.key_edit.text().strip()
        self.cfg.llm_max_items = self.max_items.value()
        self.cfg.ui_scale = self._selected_scale()
        self.cfg.log_dir = log_value
        self.cfg.anime_engine = engine
        self.cfg.bitcomet_dir = bitcomet_dir
        self.cfg.anime_save_dir = anime_dir_value
        self.cfg.bt_port = self.bt_port.value()
        self.cfg.bt_max_peers = self.bt_max_peers.value()
        self.cfg.bt_max_retries = self.bt_retries.value()
        self.cfg.bt_retry_delay = self.bt_retry_delay.value()
        self.cfg.bt_notify = self.bt_notify.isChecked()
        self.cfg.library_tv_root = tv_root
        self.cfg.library_movie_root = movie_root
        self.cfg.library_index_path = index_value
        self.cfg.player_resume_last = self.player_resume_last.isChecked()
        self.cfg.player_resume_episode = self.player_resume_episode.isChecked()
        self.cfg.player_save_history = self.player_save_history.isChecked()
        self.cfg.player_history_limit = watch_mod.normalize_history_limit(
            self.player_history_limit.value()
        )
        self.cfg.player_seek_seconds = player_mod.normalize_seek_seconds(
            self.player_seek_seconds.value()
        )

        self.cfg.player_super_resolution = superres.normalize_mode(
            self.player_super_resolution.currentData()
        )
        self.cfg.player_frame_gen = framegen.normalize_mode(
            self.player_frame_gen.currentData()
        )
        self.cfg.player_frame_gen_fps = framegen.normalize_fps(
            self.player_frame_gen_fps.currentData()
        )

        if moving:
            ok, message, old_path = config_mod.relocate(target, self.cfg)
            if not ok:
                self.console.write(f"配置文件迁移失败：{message}", "error")
                return self._fail(f"更改配置文件位置失败：{message}", auto)
            self._pending_restart = True
            kept = "（原文件已保留）" if old_path.exists() else ""
            self.restart_hint.setText(
                f"配置文件已改到 {target}，建议重启软件。旧位置：{old_path}{kept}"
            )
            self.restart_hint.show()
            self.console.write(f"配置文件已迁移到 {target}", "ok")
            QMessageBox.information(
                self,
                "需要重启",
                "配置文件位置已更改。\n\n"
                "本次会话已经切换到新位置，但为确保所有环节都从新文件读取，"
                "请关闭并重新打开 mx_anime_tool。\n\n"
                f"新位置：{target}\n"
                f"旧位置：{old_path}{kept}",
            )
        else:
            try:
                self.cfg.save()
            except OSError as exc:
                if not auto:
                    self.console.write(f"设置保存失败：{exc}", "error")
                return self._fail(f"保存失败：{exc}", auto)

        # 日志目录即时换过去，不必重启
        logfile.set_dir(log_value)
        # 观看历史开关 / 上限立即生效：裁剪超出部分、落盘并刷新界面
        self._apply_watch_settings()
        # 超分辨率等播放器设置立即应用到已打开的播放页
        self.player_changed.emit()
        self._refresh_path_note()
        self.reload()

        if auto:
            if skip_relocate:
                # 自动保存不擅自迁移配置文件：输入框保留刚填的新路径，等回设置页点「迁移…」
                self._set_status(
                    "其余设置已自动保存；配置文件位置需回到设置页点「迁移…」确认。",
                    "warn",
                )
                self.console.write("设置已自动保存（离开设置页）", "ok")
                self.console.write(
                    "配置文件位置改动需回到设置页点「迁移…」确认。", "warn"
                )
            else:
                self._set_status("已自动保存。", "ok")
                self.console.write("设置已自动保存（离开设置页）", "ok")
            return True

        if moving:
            self._set_status("配置文件位置已迁移，重启后生效。", "ok")
        else:
            self._set_status("已保存。现在可以回「字幕文件批量重命名」点 AI 匹配了。", "ok")
            self.console.write(
                f"设置已保存：在线 AI 服务，日志目录 {logfile.log_dir()}",
                "ok",
            )
        return True

    def _apply_watch_settings(self) -> None:
        """把「保存历史播放记录 / 最大播放记录」应用到共享的观看记录实例。"""
        if self._watch is None:
            return
        self._watch.configure(
            save_history=bool(getattr(self.cfg, "player_save_history", True)),
            history_limit=getattr(self.cfg, "player_history_limit", watch_mod.HISTORY_LIMIT),
        )
        if self._watch.dirty:
            self._watch.flush()
        self.watch_changed.emit()

    def test(self) -> None:
        cfg = self._collect(report=self._set_ai_status)
        if cfg is None:
            return
        if not cfg.api_key:
            self._set_ai_status("还没有填 API Key。", "error")
            return

        self.test_btn.setEnabled(False)
        self._set_ai_status(f"正在连接 {cfg.endpoint} …", "")

        task = Task(lambda: llm.test_connection(cfg))
        task.finished.connect(self._on_test_ok)
        task.failed.connect(self._on_test_fail)
        task.finished.connect(lambda _v, t=task: self._forget(t))
        task.failed.connect(lambda _m, t=task: self._forget(t))
        self._tasks.append(task)
        task.start()

    def _forget(self, task: Task) -> None:
        if task in self._tasks:
            self._tasks.remove(task)

    def _on_test_ok(self, detail: str) -> None:
        self.test_btn.setEnabled(True)
        self._set_ai_status(detail, "ok")
        self.console.write(f"AI 连接测试通过：{detail}", "ok")

    def _on_test_fail(self, message: str) -> None:
        self.test_btn.setEnabled(True)
        self._set_ai_status(f"连接失败：{message}", "error")
        self.console.write(f"AI 连接测试失败：{message}", "error")
