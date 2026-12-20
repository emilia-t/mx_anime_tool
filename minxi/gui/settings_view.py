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
    QVBoxLayout,
    QWidget,
)

from ..core import btclient
from ..core import config as config_mod
from ..core import framegen
from ..core import library as library_mod
from ..core import llm, logfile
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
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        layout.addWidget(
            page_header(
                "设置",
                "界面大小、在线 AI 服务、文件位置、播放器与 BT 下载器；界面大小点选即保存、"
                "重启后生效，日志目录保存后立即生效。",
            )
        )

        # ---------------------------------------------------------- 界面大小
        layout.addWidget(_section("界面大小", body))
        layout.addWidget(
            _hint(
                "把整个界面等比例缩放：文字、按钮、图标、表格行高与间距一起变，最高 300%。\n"
                "默认 100%，另有 125% / 150% / 175% / 200% / 250% / 300% 六档可选；"
                "点选后立即保存并写入配置，重启 mx_anime_tool 后按新的大小打开。",
                body,
            )
        )

        self.scale_group = QButtonGroup(body)
        self.scale_group.setExclusive(True)
        self.scale_buttons: dict[int, QPushButton] = {}
        scale_row = QHBoxLayout()
        scale_row.setSpacing(6)
        scale_row.addWidget(QLabel("界面缩放", body))
        for percent in config_mod.UI_SCALES:
            is_default = percent == config_mod.UI_SCALE_DEFAULT
            button = QPushButton(f"{percent}%", body)
            button.setCheckable(True)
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
        layout.addLayout(scale_row)

        # 当前生效 / 已保存说明与「立即重启」同排靠左：300% 放大后首屏也能直接点到重启
        self.scale_current = QLabel("", body)
        self.scale_current.setProperty("role", "hint")
        self.scale_restart_btn = QPushButton("立即重启", body)
        self.scale_restart_btn.setToolTip("关闭当前窗口并按新的界面大小重新打开 mx_anime_tool")
        self.scale_restart_btn.clicked.connect(self._restart_now)
        scale_status_row = QHBoxLayout()
        scale_status_row.setSpacing(8)
        scale_status_row.addWidget(self.scale_current, 0, Qt.AlignmentFlag.AlignVCenter)
        scale_status_row.addWidget(self.scale_restart_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        scale_status_row.addStretch(1)
        layout.addLayout(scale_status_row)

        self.scale_note = QLabel("", body)
        self.scale_note.setObjectName("restartHint")
        self.scale_note.setWordWrap(True)
        layout.addWidget(self.scale_note)
        self.scale_note.hide()
        self.scale_restart_btn.hide()

        # ---------------------------------------------------------- AI 服务
        layout.addWidget(_rule(body))
        layout.addWidget(_section("在线 AI 服务", body))
        layout.addWidget(
            _hint(
                "用于「AI 匹配」：规则没能判断的字幕与视频对应关系，交给模型裁决。\n"
                "任何 OpenAI 兼容接口都可用；下面几个是常用预设，点一下就会填好地址与模型。",
                body,
            )
        )

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        preset_row.addWidget(QLabel("常用预设", body))
        for name, base_url, model in PRESETS:
            btn = QPushButton(name, body)
            btn.setToolTip(f"{base_url}\n{model}")
            btn.clicked.connect(lambda _checked=False, b=base_url, m=model: self._apply_preset(b, m))
            preset_row.addWidget(btn)
        preset_row.addStretch(1)
        layout.addLayout(preset_row)

        self.base_edit = QLineEdit(body)
        self.base_edit.setPlaceholderText("例如 https://api.deepseek.com/v1")
        self.base_edit.setText(cfg.llm_base_url)

        self.model_edit = QLineEdit(body)
        self.model_edit.setPlaceholderText("例如 deepseek-chat")
        self.model_edit.setText(cfg.llm_model)

        self.key_edit = QLineEdit(body)
        self.key_edit.setPlaceholderText("sk-...")
        self.key_edit.setText(cfg.llm_api_key)
        self.key_edit.setEchoMode(QLineEdit.Password)

        self.show_key = QCheckBox("显示", body)
        self.show_key.toggled.connect(self._toggle_key)

        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.show_key)

        self.max_items = NoWheelSpinBox(body)
        self.max_items.setRange(5, 300)
        self.max_items.setMaximumWidth(90)
        self.max_items.setValue(max(5, min(300, cfg.llm_max_items)))
        self.max_items.setToolTip("单次最多把多少条待定项送给模型")

        max_row = QHBoxLayout()
        max_row.setSpacing(6)
        max_row.addWidget(self.max_items)
        max_row.addWidget(QLabel("条待定项", body))
        max_row.addStretch(1)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.addWidget(QLabel("接口地址", body), 0, 0)
        grid.addWidget(self.base_edit, 0, 1, 1, 2)
        grid.addWidget(QLabel("模型名称", body), 1, 0)
        grid.addWidget(self.model_edit, 1, 1, 1, 2)
        grid.addWidget(QLabel("API Key", body), 2, 0)
        grid.addLayout(key_row, 2, 1, 1, 2)
        grid.addWidget(QLabel("单批上限", body), 3, 0)
        grid.addLayout(max_row, 3, 1, 1, 2)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        layout.addWidget(
            _hint(
                "优先级：环境变量 MINXI_LLM_API_KEY > 这里的输入框。"
                "填在框里的密钥以明文保存在本机配置文件，仅此一台机器使用。",
                body,
            )
        )

        # ---------------------------------------------------------- 文件位置
        layout.addWidget(_rule(body))
        layout.addWidget(_section("文件位置", body))

        self.log_edit = QLineEdit(body)
        self.log_edit.setPlaceholderText(str(logfile.default_log_dir()))
        self.log_edit.setText(cfg.log_dir)

        log_browse = QPushButton("浏览…", body)
        log_browse.clicked.connect(self._pick_log_dir)
        log_open = QPushButton("打开", body)
        log_open.setToolTip("在资源管理器中打开日志目录")
        log_open.clicked.connect(self._open_log_dir)

        log_row = QHBoxLayout()
        log_row.setSpacing(6)
        log_row.addWidget(self.log_edit, 1)
        log_row.addWidget(log_browse)
        log_row.addWidget(log_open)

        self.cfg_edit = QLineEdit(body)
        self.cfg_edit.setText(str(config_mod.config_path()))

        cfg_browse = QPushButton("更改…", body)
        cfg_browse.setToolTip("选择另一个位置存放 config.json")
        cfg_browse.clicked.connect(self._pick_config_path)
        cfg_open = QPushButton("打开", body)
        cfg_open.setToolTip("在资源管理器中定位当前配置文件")
        cfg_open.clicked.connect(self._open_config_dir)

        cfg_row = QHBoxLayout()
        cfg_row.setSpacing(6)
        cfg_row.addWidget(self.cfg_edit, 1)
        cfg_row.addWidget(cfg_browse)
        cfg_row.addWidget(cfg_open)

        pos_grid = QGridLayout()
        pos_grid.setHorizontalSpacing(10)
        pos_grid.setVerticalSpacing(8)
        pos_grid.addWidget(QLabel("日志目录", body), 0, 0)
        pos_grid.addLayout(log_row, 0, 1)
        pos_grid.addWidget(QLabel("配置文件", body), 1, 0)
        pos_grid.addLayout(cfg_row, 1, 1)
        pos_grid.setColumnStretch(1, 1)
        layout.addLayout(pos_grid)

        self.log_default_hint = _hint("", body)
        layout.addWidget(self.log_default_hint)
        layout.addWidget(
            _hint(
                "日志每天一个文件（minxi-20261209.log），保存后立即生效。"
                "配置文件改到别处需要重启软件才生效，旧文件不会被删除。",
                body,
            )
        )

        self.restart_hint = QLabel("", body)
        self.restart_hint.setObjectName("restartHint")
        self.restart_hint.setWordWrap(True)
        self.restart_hint.hide()
        layout.addWidget(self.restart_hint)

        # ---------------------------------------------------------- 动漫管理
        layout.addWidget(_rule(body))
        layout.addWidget(_section("动漫管理", body))
        layout.addWidget(
            _hint(
                "「动漫管理」页使用的番剧 / 剧场版根目录与索引文件位置，只在这里配置。\n"
                "扫描是只读的；构建索引与拉取元数据会写入独立的 JSON 文件（不存进 config.json）。",
                body,
            )
        )

        self.lib_tv_edit = QLineEdit(body)
        self.lib_tv_edit.setPlaceholderText("例如 E:\\anime\\B番剧")
        self.lib_tv_edit.setText(cfg.library_tv_root)
        self.lib_tv_edit.setClearButtonEnabled(True)
        lib_tv_browse = QPushButton("浏览…", body)
        lib_tv_browse.clicked.connect(
            lambda _checked=False: self._pick_library_dir(self.lib_tv_edit, "选择番剧根目录")
        )
        lib_tv_row = QHBoxLayout()
        lib_tv_row.setSpacing(6)
        lib_tv_row.addWidget(self.lib_tv_edit, 1)
        lib_tv_row.addWidget(lib_tv_browse)

        self.lib_movie_edit = QLineEdit(body)
        self.lib_movie_edit.setPlaceholderText("例如 E:\\anime\\A剧场版")
        self.lib_movie_edit.setText(cfg.library_movie_root)
        self.lib_movie_edit.setClearButtonEnabled(True)
        lib_movie_browse = QPushButton("浏览…", body)
        lib_movie_browse.clicked.connect(
            lambda _checked=False: self._pick_library_dir(self.lib_movie_edit, "选择剧场版根目录")
        )
        lib_movie_row = QHBoxLayout()
        lib_movie_row.setSpacing(6)
        lib_movie_row.addWidget(self.lib_movie_edit, 1)
        lib_movie_row.addWidget(lib_movie_browse)

        self.lib_index_edit = QLineEdit(body)
        self.lib_index_edit.setPlaceholderText(str(library_mod.default_index_path()))
        self.lib_index_edit.setText(cfg.library_index_path)
        self.lib_index_edit.setClearButtonEnabled(True)
        lib_index_browse = QPushButton("浏览…", body)
        lib_index_browse.setToolTip("选择索引 JSON 的存放位置（默认放在程序数据目录）")
        lib_index_browse.clicked.connect(self._pick_library_index)
        lib_index_row = QHBoxLayout()
        lib_index_row.setSpacing(6)
        lib_index_row.addWidget(self.lib_index_edit, 1)
        lib_index_row.addWidget(lib_index_browse)

        lib_grid = QGridLayout()
        lib_grid.setHorizontalSpacing(10)
        lib_grid.setVerticalSpacing(8)
        lib_grid.addWidget(QLabel("番剧根目录", body), 0, 0)
        lib_grid.addLayout(lib_tv_row, 0, 1)
        lib_grid.addWidget(QLabel("剧场版根目录", body), 1, 0)
        lib_grid.addLayout(lib_movie_row, 1, 1)
        lib_grid.addWidget(QLabel("索引文件位置", body), 2, 0)
        lib_grid.addLayout(lib_index_row, 2, 1)
        lib_grid.setColumnStretch(1, 1)
        layout.addLayout(lib_grid)
        layout.addWidget(
            _hint(
                f"索引文件留空则写到默认位置：{library_mod.default_index_path()}；"
                "封面图片缓存在索引文件同一目录下的 covers 文件夹。",
                body,
            )
        )

        # ---------------------------------------------------------- 播放器设置
        layout.addWidget(_rule(body))
        layout.addWidget(_section("播放器设置", body))
        # 配置键沿用 player_resume_last；界面用「播放进度」避免和「播放集数」混淆
        self.player_resume_last = QCheckBox("自动跳转到上次播放进度", body)
        self.player_resume_last.setToolTip(
            "开启后：打开看过的视频会自动跳到上次退出的播放进度继续播放。\n"
            "关闭后：每次打开都从头开始播放（播放进度仍会记录，详情页仍显示上次进度）。"
        )
        self.player_resume_episode = QCheckBox("自动跳转至上次播放集数", body)
        self.player_resume_episode.setToolTip(
            "开启后：在动漫仓库点「立即播放」时自动打开上次观看的那一集。\n"
            "关闭后：每次从作品详情点「立即播放」都从第 1 集开始（仍可在播放页内选集 / 切集；\n"
            "观看历史卡片是手动点选某一集，仍播放卡片上显示的那一集）。"
        )
        self.player_save_history = QCheckBox("保存历史播放记录", body)
        self.player_save_history.setToolTip(
            "开启后：观看作品会记录到「动漫仓库」顶部的观看历史条（同一部作品只留一条，最近看的在最前）。\n"
            "关闭后：不再新增观看历史，也不再更新已有历史条目的进度；\n"
            "各视频的播放进度与续播仍照常记录（不受影响）。"
        )
        # 勾选框各占一行、左对齐（与单行时一样只占文字宽度，不整行横拉）
        player_options = QVBoxLayout()
        player_options.setContentsMargins(0, 0, 0, 0)
        player_options.setSpacing(8)
        for checkbox in (
            self.player_resume_last,
            self.player_resume_episode,
            self.player_save_history,
        ):
            checkbox_row = QHBoxLayout()
            checkbox_row.setContentsMargins(0, 0, 0, 0)
            checkbox_row.setSpacing(0)
            checkbox_row.addWidget(checkbox, 0)
            checkbox_row.addStretch(1)
            player_options.addLayout(checkbox_row)

        self.player_history_limit = NoWheelSpinBox(body)
        self.player_history_limit.setRange(
            watch_mod.HISTORY_LIMIT_MIN, watch_mod.HISTORY_LIMIT_MAX
        )
        self.player_history_limit.setValue(watch_mod.HISTORY_LIMIT)
        self.player_history_limit.setSuffix(" 条")
        self.player_history_limit.setMaximumWidth(110)
        self.player_history_limit.setToolTip(
            "观看历史最多保留多少部作品（同一部作品只占一条，新看的挤掉最旧的）。\n"
            f"默认 {watch_mod.HISTORY_LIMIT}，可填 {watch_mod.HISTORY_LIMIT_MIN}~"
            f"{watch_mod.HISTORY_LIMIT_MAX}；调小后立即裁掉超出部分。"
        )
        history_row = QHBoxLayout()
        history_row.setContentsMargins(0, 0, 0, 0)
        history_row.setSpacing(8)
        history_row.addWidget(QLabel("最大保存数量", body), 0)
        history_row.addWidget(self.player_history_limit, 0)
        history_row.addStretch(1)
        player_options.addLayout(history_row)

        self.player_save_history.toggled.connect(self._sync_history_limit_enabled)

        self.player_super_resolution = NoWheelComboBox(body)
        for mode_value, mode_text in superres.MODES:
            self.player_super_resolution.addItem(mode_text, mode_value)
        self.player_super_resolution.setMaximumWidth(110)
        self.player_super_resolution.setToolTip(
            "内置播放器的 GPU 超分辨率（参考 PiliPlus 的 Anime4K 着色器链思路）：\n"
            "禁用：直接显示原始画面；\n"
            "效率：高光钳制去光环 → Catmull-Rom 双三次超采样 → 轻度边缘修复；\n"
            "画质：高光钳制去光环 → Lanczos3 超采样 → 双尺度边缘自适应修复（GPU 占用更高）。\n"
            "没有 OpenGL 时自动退回 CPU 高质量缩放。"
        )
        sr_row = QHBoxLayout()
        sr_row.setContentsMargins(0, 0, 0, 0)
        sr_row.setSpacing(8)
        sr_row.addWidget(QLabel("超分辨率", body), 0)
        sr_row.addWidget(self.player_super_resolution, 0)
        sr_row.addStretch(1)
        player_options.addLayout(sr_row)

        self.player_frame_gen = NoWheelComboBox(body)
        for mode_value, mode_text in framegen.MODES:
            self.player_frame_gen.addItem(mode_text, mode_value)
        self.player_frame_gen.setMaximumWidth(110)
        self.player_frame_gen.setToolTip(
            "内置播放器的实时补帧（参考 mpv + VapourSynth / Magpie 的实时管道约束）：\n"
            "禁用：直接按源帧率显示；\n"
            "混合：相邻两帧按相位线性混合，最快，CPU 回退也可用；\n"
            "光流：GPU 在低分辨率上做双向运动估计，再运动补偿插帧，平移镜头更清晰。\n"
            "实时补帧需要等下一帧来配对，画面比声音晚约一个源帧间隔，"
            "播放仍以音频为主时钟；源帧率已达目标时自动直通。"
        )
        self.player_frame_gen_fps = NoWheelComboBox(body)
        for fps in framegen.FPS_OPTIONS:
            self.player_frame_gen_fps.addItem(framegen.fps_label(fps), fps)
        self.player_frame_gen_fps.setMaximumWidth(110)
        self.player_frame_gen_fps.setToolTip(
            "补帧的显示节奏上限：60 / 90 / 120 fps。\n"
            "源帧到达间隔已短于目标帧间隔时不再插帧（直通），避免白费 GPU 又多一帧延迟；"
            "目标帧率越高，GPU 与显示端压力越大。"
        )
        fg_row = QHBoxLayout()
        fg_row.setContentsMargins(0, 0, 0, 0)
        fg_row.setSpacing(8)
        fg_row.addWidget(QLabel("实时补帧", body), 0)
        fg_row.addWidget(self.player_frame_gen, 0)
        fg_row.addWidget(QLabel("目标帧率", body), 0)
        fg_row.addWidget(self.player_frame_gen_fps, 0)
        fg_row.addStretch(1)
        player_options.addLayout(fg_row)

        layout.addLayout(player_options)
        layout.addWidget(
            _hint(
                "· 自动跳转到上次播放进度：打开看过的视频时接着上次的播放进度播放（按视频记忆，"
                "临近结尾视为看完从头开始；关闭后从头播放，进度照常记录）。\n"
                "· 自动跳转至上次播放集数：点「立即播放」时打开上次观看的那一集；"
                "取消后每次都从第 1 集开始播放。\n"
                "· 保存历史播放记录：是否记录「动漫仓库」顶部的观看历史条；关闭后不再新增 / 更新历史，"
                "播放进度与续播照常记录。「最大保存数量」控制历史条最多保留多少部作品。\n"
                "· 超分辨率：GPU 着色器实时放大并修复动画线条（高光钳制 → 超采样放大 → "
                "边缘修复锐化，类似 PiliPlus 的 Anime4K 着色器链）。「效率」较轻量，「画质」"
                "超采样与双尺度修复更强；输出窗口不大于源视频时只做高质量重采样与修复，不强行放大。"
                "播放页底部工具栏的「超分」按钮也可随时切换，立即生效。\n"
                "· 实时补帧：解码帧按 PTS 组成 (A, B) 配对，低延迟、最新优先，按目标帧率轮询"
                "相位合成中间帧；「混合」最快，「光流」用 GPU 双向运动估计 + 运动补偿，"
                "平移镜头下更清晰。目标帧率可选 60 / 90 / 120 fps，源帧率已达标时自动直通。"
                "实时补帧必然带来约一个源帧间隔的配对等待延迟，播放以音频为主时钟；"
                "播放页「补帧」按钮可随时切换并查看输入 / 输出帧率、晚到配对与估算延迟。",
                body,
            )
        )

        # ---------------------------------------------------------- BT 下载器
        layout.addWidget(_rule(body))
        layout.addWidget(_section("动漫番剧下载 / BT 下载器", body))
        layout.addWidget(
            _hint(
                "「动漫番剧搜索下载」用哪种方式下载：\n"
                "· 内置下载器：mx_anime_tool 自己下载（纯标准库），进度、暂停、续传都在任务表里；\n"
                "· 比特彗星：把 .torrent 文件或磁力链接交给本机安装的 BitComet。",
                body,
            )
        )

        self.engine_combo = NoWheelComboBox(body)
        self.engine_combo.addItem("内置下载器（无需外部程序）", btclient.ENGINE_BUILTIN)
        self.engine_combo.addItem("比特彗星 BitComet（外部程序）", btclient.ENGINE_BITCOMET)
        self.engine_combo.setToolTip("默认使用内置下载器；需要下载磁力链接时可切换为比特彗星")

        self.bitcomet_edit = QLineEdit(body)
        self.bitcomet_edit.setPlaceholderText(
            "例如 C:\\Program Files\\BitComet（含 BitComet.exe 的文件夹）"
        )
        self.bitcomet_edit.setClearButtonEnabled(True)
        bitcomet_browse = QPushButton("浏览…", body)
        bitcomet_browse.clicked.connect(self._pick_bitcomet_dir)
        bitcomet_check = QPushButton("检测", body)
        bitcomet_check.setToolTip("检查这个目录里有没有 BitComet.exe")
        bitcomet_check.clicked.connect(self._check_bitcomet)

        bitcomet_row = QHBoxLayout()
        bitcomet_row.setSpacing(6)
        bitcomet_row.addWidget(self.bitcomet_edit, 1)
        bitcomet_row.addWidget(bitcomet_browse)
        bitcomet_row.addWidget(bitcomet_check)

        self.anime_dir_edit = QLineEdit(body)
        self.anime_dir_edit.setPlaceholderText(str(btclient.default_download_dir()))
        self.anime_dir_edit.setClearButtonEnabled(True)
        anime_browse = QPushButton("浏览…", body)
        anime_browse.clicked.connect(self._pick_anime_dir)

        anime_dir_row = QHBoxLayout()
        anime_dir_row.setSpacing(6)
        anime_dir_row.addWidget(self.anime_dir_edit, 1)
        anime_dir_row.addWidget(anime_browse)

        self.bt_port = NoWheelSpinBox(body)
        self.bt_port.setRange(1024, 65535)
        self.bt_port.setMaximumWidth(100)
        self.bt_port.setToolTip("内置下载器向 tracker 报告 / 监听的端口；被占用时换一个即可")
        self.bt_max_peers = NoWheelSpinBox(body)
        self.bt_max_peers.setRange(5, 200)
        self.bt_max_peers.setMaximumWidth(90)
        self.bt_max_peers.setToolTip("单个内置下载任务同时连接的节点上限")

        bt_row = QHBoxLayout()
        bt_row.setSpacing(6)
        bt_row.addWidget(QLabel("BT 端口", body))
        bt_row.addWidget(self.bt_port)
        bt_row.addSpacing(10)
        bt_row.addWidget(QLabel("最大连接节点数", body))
        bt_row.addWidget(self.bt_max_peers)
        bt_row.addStretch(1)

        self.bt_retries = NoWheelSpinBox(body)
        self.bt_retries.setRange(0, 10)
        self.bt_retries.setSpecialValueText("不自动重试")
        self.bt_retries.setMaximumWidth(110)
        self.bt_retries.setToolTip("内置下载器失败后自动重新开始的次数；0 表示失败就停")
        self.bt_retry_delay = NoWheelSpinBox(body)
        self.bt_retry_delay.setRange(1, 600)
        self.bt_retry_delay.setSuffix(" 秒")
        self.bt_retry_delay.setMaximumWidth(96)
        self.bt_retry_delay.setToolTip("第 1 次重试前等待的秒数；第 n 次等 n 倍（5 秒、10 秒……）")
        self.bt_notify = QCheckBox("下载失败时提醒（托盘通知 + 任务栏闪烁）", body)
        self.bt_notify.setToolTip("自动重试用完后仍然失败时提醒；不勾也会在任务表里标红并写进终端")

        retry_row = QHBoxLayout()
        retry_row.setSpacing(6)
        retry_row.addWidget(QLabel("重试次数", body))
        retry_row.addWidget(self.bt_retries)
        retry_row.addSpacing(10)
        retry_row.addWidget(QLabel("每次重试等待", body))
        retry_row.addWidget(self.bt_retry_delay)
        retry_row.addStretch(1)

        # 提醒勾选框单独一行：整行挤在一起会把设置页撑到 760 px 宽，界面放大后必然横向滚动
        notify_row = QHBoxLayout()
        notify_row.setSpacing(0)
        notify_row.addWidget(self.bt_notify)
        notify_row.addStretch(1)

        retry_box = QVBoxLayout()
        retry_box.setSpacing(8)
        retry_box.addLayout(retry_row)
        retry_box.addLayout(notify_row)

        bt_grid = QGridLayout()
        bt_grid.setHorizontalSpacing(10)
        bt_grid.setVerticalSpacing(8)
        bt_grid.addWidget(QLabel("下载方式", body), 0, 0)
        bt_grid.addWidget(self.engine_combo, 0, 1)
        bt_grid.addWidget(QLabel("BitComet 程序目录", body), 1, 0)
        bt_grid.addLayout(bitcomet_row, 1, 1)
        bt_grid.addWidget(QLabel("下载保存目录", body), 2, 0)
        bt_grid.addLayout(anime_dir_row, 2, 1)
        bt_grid.addWidget(QLabel("内置下载器", body), 3, 0)
        bt_grid.addLayout(bt_row, 3, 1)
        bt_grid.addWidget(QLabel("失败与提醒", body), 4, 0)
        bt_grid.addLayout(retry_box, 4, 1)
        bt_grid.setColumnStretch(1, 1)
        layout.addLayout(bt_grid)

        self.bt_status = QLabel("", body)
        self.bt_status.setWordWrap(True)
        layout.addWidget(self.bt_status)
        layout.addWidget(
            _hint(
                "BitComet 目录填安装文件夹（里面有 BitComet.exe）或直接填 exe 的完整路径，"
                "保存前会检查一次。下载保存目录留空则用默认位置。\n"
                "自动重试只对内置下载器生效：第 n 次重试前等待 n ×「每次重试等待」秒；"
                "重试用完仍失败才提醒（任务表标红 + 托盘通知 + 任务栏闪烁）。",
                body,
            )
        )
        self.engine_combo.currentIndexChanged.connect(self._on_engine_changed)

        # ---------------------------------------------------------- 动作
        self.save_btn = QPushButton("保存文件设置", body)
        self.save_btn.setDefault(True)
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self.save)
        set_variant(self.save_btn, "primary")

        self.test_btn = QPushButton("测试AI连接", body)
        self.test_btn.clicked.connect(self.test)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addWidget(self.save_btn)
        actions.addWidget(self.test_btn)
        actions.addStretch(1)
        layout.addLayout(actions)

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

    def _apply_status(self) -> None:
        colors = {
            "ok": theme.OK_INK,
            "warn": theme.AMBER,
            "error": theme.ERROR_INK,
            "": theme.MUTED_INK,
        }
        self.status.setStyleSheet(f"color: {colors.get(self._status_level, theme.MUTED_INK)};")

    def _set_status(self, text: str, level: str) -> None:
        self._status_level = level
        self._apply_status()
        self.status.setText(text)

    def _sync_history_limit_enabled(self, checked: bool) -> None:
        """不保存历史时，「最大保存数量」输入框置灰（数值仍保留，重新勾选即可恢复）。"""
        self.player_history_limit.setEnabled(bool(checked))

    def _toggle_key(self, show: bool) -> None:
        self.key_edit.setEchoMode(QLineEdit.Normal if show else QLineEdit.Password)

    def _apply_preset(self, base_url: str, model: str) -> None:
        self.base_edit.setText(base_url)
        self.model_edit.setText(model)
        self._set_status("已填入预设，别忘了保存。", "warn")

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

    def _on_engine_changed(self, _index: int) -> None:
        engine = btclient.normalize_engine(self.engine_combo.currentData())
        if engine == btclient.ENGINE_BUILTIN:
            self._set_bt_status("当前：内置下载器，不需要配置 BitComet。", "")
        elif self.bitcomet_edit.text().strip():
            self._check_bitcomet()
        else:
            self._set_bt_status("当前：比特彗星。请填写 BitComet 程序目录后点「检测」。", "warn")

    # ------------------------------------------------------------------ 动作

    def _collect(self) -> llm.LlmConfig | None:
        base_url = self.base_edit.text().strip()
        model = self.model_edit.text().strip()
        key = self.key_edit.text().strip()
        if not base_url.startswith(("http://", "https://")):
            self._set_status("接口地址要以 http:// 或 https:// 开头。", "error")
            return None
        if not model:
            self._set_status("模型名称不能为空。", "error")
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
                self._set_status(
                    "其余设置已自动保存；配置文件位置改动未自动保存，请回到设置页手动确认。",
                    "warn",
                )
                self.console.write("设置已自动保存（离开设置页）", "ok")
                self.console.write(
                    "配置文件位置改动未自动保存，请回到设置页手动保存。", "warn"
                )
            else:
                self._set_status("已自动保存。", "ok")
                self.console.write("设置已自动保存（离开设置页）", "ok")
            return True

        tip = "现在可以回「字幕文件批量重命名」点 AI 匹配了。" if not moving else "重启后所有环节都从新配置读取。"
        self._set_status(f"已保存。{tip}", "ok")
        if not moving:
            self.console.write(
                f"设置已保存：在线 AI 服务，日志目录 {logfile.log_dir()}",
                "ok",
            )
        return True

    def _apply_watch_settings(self) -> None:
        """把「保存历史播放记录 / 最大保存数量」应用到共享的观看记录实例。"""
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
        cfg = self._collect()
        if cfg is None:
            return
        if not cfg.api_key:
            self._set_status("还没有填 API Key。", "error")
            return

        self.test_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        self._set_status(f"正在连接 {cfg.endpoint} …", "")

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
        self.save_btn.setEnabled(True)
        self._set_status(detail, "ok")
        self.console.write(f"AI 连接测试通过：{detail}", "ok")

    def _on_test_fail(self, message: str) -> None:
        self.test_btn.setEnabled(True)
        self.save_btn.setEnabled(True)
        self._set_status(f"连接失败：{message}", "error")
        self.console.write(f"AI 连接测试失败：{message}", "error")
