"""界面主题：黑夜（夜航 · 剪辑台）与白天（白昼 · 纸面剪辑台）两套视觉令牌。

黑夜沿用 drafts/minxi_style/02-yehang.html 的色值：深墨蓝底、低饱和面板、
青绿（主操作 / 完成 / 当前项）、蓝（AI）、琥珀（待处理）。
白天是同一套布局的纸面版本：冷灰纸底、白色卡片、深墨文字、压深的青绿强调。

界面里的颜色统一从 ``qc("语义名")`` 或模块令牌取，切换模式时由
``set_mode()`` 重新绑定令牌并重刷全局样式；各页面通过 ``refresh_theme()``
把已渲染的表格文字颜色重铺一遍。
"""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtGui import QColor, QFont, QPalette

ASSETS = Path(__file__).resolve().parent / "assets"

DARK: dict[str, str] = {
    # ── 结构色 ─────────────────────────────────────────
    "BG": "#0A0F15",
    "TOP": "#0D131B",
    "RAIL": "#0C1219",
    "PANEL": "#121A23",
    "PANEL_2": "#0F161E",
    "INPUT": "#090E14",
    "RAISED": "#172230",
    "LINE": "#1F2C3A",
    "LINE_2": "#2A3B4D",
    "CARD_LINE": "#223141",
    "INPUT_LINE": "#253445",
    # ── 文字 ───────────────────────────────────────────
    "TEXT": "#E8F0F6",
    "TEXT_2": "#C4D1DD",
    "MUTED": "#8597AA",
    "FAINT": "#6C8094",
    "HINT": "#7D91A5",
    "TITLE": "#EEF5FB",
    "SECTION": "#DCE7F1",
    "LEDE": "#879AAD",
    # ── 语义色 ─────────────────────────────────────────
    "TEAL": "#46D3B6",
    "TEAL_INK": "#04231E",
    "BLUE": "#7FB0FF",
    "AMBER": "#F2B65A",
    "RED": "#FF8585",
    "PURPLE": "#B49CFF",
    "OK_INK": "#55D2B7",
    "WARN_INK": "#E8B15A",
    "ERROR_INK": "#FF8585",
    "MUTED_INK": "#8A9EB2",
    "APPLIED_INK": "#8A9EB2",
    "SELECTION_BG": "rgba(70, 211, 182, 0.25)",
    "SELECTION_TEXT": "#E8F0F6",
    # ── 顶栏 ───────────────────────────────────────────
    "WORDMARK_SUB": "#7F93A7",
    "CRUMB": "#8296AA",
    "CRUMB_CURRENT": "#C9D7E4",
    "KERNEL": "#9CB2C6",
    "VER_PILL_BG": "#101923",
    "VER_PILL_TEXT": "#8094A8",
    "VER_PILL_LINE": "#2A3B4D",
    # ── 按钮 ───────────────────────────────────────────
    "BTN_TEXT": "#DCE8F2",
    "BTN_HOVER_BG": "#1D2B3C",
    "BTN_HOVER_LINE": "#3A5068",
    "BTN_PRESSED_BG": "#121C28",
    "BTN_DISABLED_BG": "#111923",
    "BTN_DISABLED_LINE": "#1F2C3A",
    "BTN_DISABLED_TEXT": "#5E7185",
    "BTN_FOCUS_LINE": "#3D8F83",
    "PRIMARY_HOVER": "#5ADFC3",
    "PRIMARY_PRESSED": "#37BFA4",
    "PRIMARY_DISABLED_BG": "#143A36",
    "PRIMARY_DISABLED_LINE": "#143A36",
    "PRIMARY_DISABLED_TEXT": "#4E7F77",
    "GHOST_TEXT": "#889CAF",
    "GHOST_HOVER_BG": "#111923",
    "GHOST_HOVER_TEXT": "#C7D5E3",
    "GHOST_DISABLED": "#4E6072",
    "DANGER_BG": "#1C1216",
    "DANGER_LINE": "#4A2A2E",
    "DANGER_TEXT": "#FF8A8A",
    "DANGER_HOVER_BG": "#2A171B",
    "DANGER_HOVER_LINE": "#7A3B42",
    "DANGER_DISABLED_BG": "#130E11",
    "DANGER_DISABLED_LINE": "#2A1D20",
    "DANGER_DISABLED_TEXT": "#6B4A4E",
    "DANGERSOLID_BG": "#E5484D",
    "DANGERSOLID_HOVER": "#F05A5F",
    "DANGERSOLID_TEXT": "#FFFFFF",
    "TOOLBTN_TEXT": "#8A9EB2",
    "TOOLBTN_HOVER_TEXT": "#C7D5E3",
    "TOOLBTN_HOVER_BG": "#172230",
    "TOOLBTN_PRESSED_BG": "#121C28",
    "FILTER_ON_BG": "rgba(70, 211, 182, 0.16)",
    "FILTER_ON_BORDER": "#2E8E7F",
    "FILTER_ON_TEXT": "#66E1C9",
    # ── 输入 ───────────────────────────────────────────
    "INPUT_TEXT": "#D5E2ED",
    "INPUT_PH": "#7D91A5",
    "INPUT_HOVER_LINE": "#31475D",
    "INPUT_FOCUS_LINE": "#3D8F83",
    "INPUT_DISABLED_BG": "#0E151D",
    "INPUT_DISABLED_TEXT": "#61748A",
    "SPIN_BTN_BG": "#131D29",
    "SPIN_BTN_HOVER_BG": "#1B2938",
    "POPUP_BG": "#121A23",
    "POPUP_SEL_BG": "rgba(70, 211, 182, 0.18)",
    "POPUP_SEL_TEXT": "#E8F0F6",
    "CHECK_BG": "#090E14",
    "CHECK_BORDER": "#2A3B4D",
    "CHECK_HOVER_BORDER": "#3D556C",
    "CHECK_DISABLED_BG": "#111923",
    "CHECK_DISABLED_BORDER": "#1F2C3A",
    "CHECK_DISABLED_ON_BG": "#1E4A44",
    "CHECK_DISABLED_ON_BORDER": "#1E4A44",
    # ── 表格 / 列表 ────────────────────────────────────
    "TABLE_TEXT": "#C9D7E4",
    "TABLE_HEAD_BG": "#0E151D",
    "TABLE_HEAD_TEXT": "#7C90A5",
    "TABLE_HEAD_LINE": "#1C2835",
    "TABLE_SEL_BG": "rgba(70, 211, 182, 0.14)",
    "TABLE_SEL_TEXT": "#EEF5FB",
    "TABLE_HOVER_BG": "rgba(255, 255, 255, 0.025)",
    "TABLE_SEL_HOVER_BG": "rgba(70, 211, 182, 0.18)",
    "PICKED_BG": "#090E14",
    "PICKED_BORDER": "#253445",
    "LIST_TEXT": "#C7D5E3",
    "HISTORY_HOVER_BG": "#141F2B",
    "HISTORY_SEL_BG": "rgba(70, 211, 182, 0.14)",
    "HISTORY_SEL_TEXT": "#EEF5FB",
    "TYPES_BG": "#0F161E",
    "TYPES_BORDER": "#1F2C3A",
    "TYPES_ITEM_HOVER_BG": "#141F2B",
    "GROUP_ROW_BG": "#1B2938",
    "ROW_SRC": "#B7C8D8",
    "ROW_TGT": "#EEF5FB",
    "ROW_TGT_EMPTY": "#63778A",
    "ROW_WHY": "#8FA2B5",
    "PENDING_ROW_BG": "rgba(242, 182, 90, 0.063)",
    "DIFF_ADD_FG": "#A9F3C6",
    "DIFF_ADD_BG": "rgba(46, 160, 100, 0.39)",
    "DIFF_DEL_FG": "#FFC4C4",
    "DIFF_DEL_BG": "rgba(200, 80, 80, 0.39)",
    "DIFF_SEL_ADD": "#D9FFE8",
    "DIFF_SEL_DEL": "#FFDCDC",
    # ── 面板条 / 底栏 / 目录字段 ───────────────────────
    "PANELBAR_BG": "#0F161E",
    "FOOTER_BG": "#0F161E",
    "PANEL_TITLE": "#B4C4D3",
    "PANEL_COUNT": "#71859A",
    "SUMMARY_TEXT": "#90A3B6",
    "FOOT_NOTE": "#8A9EB2",
    "FIELD_BG": "#090E14",
    "FIELD_BORDER": "#253445",
    "FIELD_FOCUS": "#3D8F83",
    "FIELD_CAPTION": "#BECDDC",
    "PATH_TEXT": "#D5E2ED",
    "BROWSE_BG": "#172230",
    "BROWSE_HOVER_BG": "#1D2B3C",
    "BROWSE_TEXT": "#C7D5E3",
    "BROWSE_HOVER_TEXT": "#EEF5FB",
    "BROWSE_LINE": "#253445",
    "BADGE_TEXT": "#8DBBFF",
    "BADGE_BG": "rgba(127, 176, 255, 0.09)",
    "BADGE_BORDER": "rgba(127, 176, 255, 0.18)",
    "NOTICE_TEXT": "#F2B65A",
    "NOTICE_BG": "rgba(242, 182, 90, 0.10)",
    "NOTICE_BORDER": "rgba(242, 182, 90, 0.35)",
    "RULE_LINE": "#1F2C3A",
    # ── 指标条 ─────────────────────────────────────────
    "METRIC_BG": "#111923",
    "METRIC_BORDER": "#223141",
    "METRIC_LABEL": "#7E92A6",
    "METRIC_VALUE": "#E1EBF4",
    "METRIC_DIV": "#223141",
    "METRIC_OK": "#46D3B6",
    "METRIC_WAIT": "#F2B65A",
    "METRIC_DIM": "#8A9EB2",
    # ── 导航轨 / 主题开关 ──────────────────────────────
    "RAIL_ACTIVE_BG": "rgba(70, 211, 182, 0.11)",
    "RAIL_HOVER_BG": "rgba(255, 255, 255, 0.04)",
    "RAIL_ACTIVE_INK": "#66E1C9",
    "RAIL_HOVER_INK": "#B6C8D8",
    "RAIL_INK": "#7F93A7",
    "SWITCH_TRACK_OFF": "#16212E",
    "SWITCH_TRACK_BORDER": "#2E4155",
    "SWITCH_ON_BG": "#46D3B6",
    "SWITCH_ON_BORDER": "#46D3B6",
    "SWITCH_KNOB": "#F2F7FA",
    "SWITCH_KNOB_BORDER": "#0A161F",
    "SWITCH_ICON_MOON": "#33485C",
    "SWITCH_ICON_SUN": "#B26A0C",
    "SWITCH_CAPTION": "#8A9DB0",
    "SWITCH_HOVER_BG": "rgba(255, 255, 255, 0.04)",
    # ── 终端坞 ─────────────────────────────────────────
    "DOCK_BG": "#0B1118",
    "DOCK_LINE": "#1E2B39",
    "DOCK_TITLE": "#DCE7F1",
    "DOCK_LIVE": "#86A99E",
    "DOCK_LIVE_DOT": "#5E9E92",
    "DOCK_KBD_TEXT": "#8094A8",
    "DOCK_KBD_BG": "#111923",
    "DOCK_KBD_BORDER": "#2A3B4D",
    "CONSOLE_BG": "#080C11",
    "CONSOLE_TEXT": "#C2D0DD",
    "CONSOLE_MUTED": "#8FA3B7",
    "CONSOLE_CMD": "#7FB0FF",
    "CONSOLE_OK": "#55D2B7",
    "CONSOLE_WARN": "#E8B15A",
    "CONSOLE_ERROR": "#FF8585",
    "CONSOLE_SEL_BG": "rgba(70, 211, 182, 0.25)",
    "CONSOLE_BAR_LINE": "#1E2B39",
    "RUN_TITLE": "#72869A",
    "RUN_NOTE": "#8297AB",
    "DOCK_TIP": "#8296AA",
    "DOCK_TIP_LINE": "#2F465C",
    "STEP_BG": "#111923",
    "STEP_BORDER": "#1F2C3A",
    "STEP_LABEL": "#C8D6E3",
    "STEP_DETAIL": "#8A9EB2",
    "STEP_DONE_BORDER": "rgba(70, 211, 182, 0.35)",
    "STEP_DONE_FILL": "rgba(70, 211, 182, 0.09)",
    "STEP_ATTN_BORDER": "rgba(242, 182, 90, 0.4)",
    "STEP_ATTN_FILL": "rgba(242, 182, 90, 0.09)",
    "STEP_RUN_BORDER": "rgba(127, 176, 255, 0.4)",
    "STEP_RUN_FILL": "rgba(127, 176, 255, 0.09)",
    "STEP_IDLE_INK": "#63778A",
    "STEP_IDLE_BORDER": "#2A3B4D",
    "STEP_TAG_IDLE": "#8A9DB0",
    "STEP_TAG_DONE": "#6E9E93",
    "STEP_TAG_ATTN": "#F2B65A",
    "STEP_TAG_RUN": "#7FB0FF",
    "LEGEND_TEXT": "#8498AC",
    # ── 滚动条 / 分隔条 / 菜单 / 提示 ──────────────────
    "SCROLL_HANDLE": "#26384A",
    "SCROLL_HANDLE_HOVER": "#35506A",
    "SPLIT_HANDLE": "#1E2B39",
    "SPLIT_HANDLE_HOVER": "#46D3B6",
    "MENU_BG": "#121A23",
    "MENU_BORDER": "#2A3B4D",
    "MENU_ITEM": "#C4D1DD",
    "MENU_SEL_BG": "rgba(70, 211, 182, 0.14)",
    "MENU_SEL_TEXT": "#EEF5FB",
    "TIP_BG": "#172230",
    "TIP_TEXT": "#E8F0F6",
    "TIP_BORDER": "#2A3B4D",
    # ── 顶部播放标签页 / 播放器 ─────────────────────────
    "TOP_TABS_BG": "#0A1118",
    "TOP_TABS_LINE": "#1C2A38",
    "TOP_TAB_IDLE_TEXT": "#A3B5C7",
    "TOP_TAB_IDLE_HOVER_BG": "#131D29",
    "TOP_TAB_ACTIVE_BG": "#123330",
    "TOP_TAB_ACTIVE_LINE": "#2C8E80",
    "TOP_TAB_ACTIVE_TEXT": "#EFFCF8",
    "TOP_TAB_ICON_PLAYING": "#5BE5C8",
    "TOP_TAB_ICON_PAUSED": "#F2B65A",
    "TOP_TAB_ICON_IDLE": "#7E93A8",
    "TOP_TAB_ICON_ERROR": "#FF8585",
    "TOP_TAB_CLOSE": "#8195AA",
    "TOP_TAB_CLOSE_HOVER_BG": "#332126",
    "TOP_TAB_CLOSE_HOVER": "#FF9A9A",
    "PLAYER_HERO_BG": "#101923",
    "PLAYER_HERO_LINE": "#223244",
    "PLAYER_HERO_TAG_BG": "#12302E",
    "PLAYER_HERO_TAG_TEXT": "#7CEBD2",
    "PLAYER_TITLE": "#F1F7FC",
    "PLAYER_SUB": "#8FA2B5",
    "PLAYER_BAR_BG": "#0E161F",
    "PLAYER_BAR_LINE": "#1F2C3A",
    "PLAYER_DECK_BG": "#0E161F",
    "PLAYER_DECK_LINE": "#223244",
    "PLAYER_DECK_CAPTION": "#7F93A7",
    "PLAYER_STAGE_LINE": "#223244",
    "PLAYER_TIME_TEXT": "#C8D6E3",
}

LIGHT: dict[str, str] = {
    # ── 结构色：冷灰纸底 + 白色卡片 ────────────────────
    "BG": "#EEF2F6",
    "TOP": "#F8FAFC",
    "RAIL": "#F2F6F9",
    "PANEL": "#FFFFFF",
    "PANEL_2": "#F4F7FA",
    "INPUT": "#FFFFFF",
    "RAISED": "#E9EFF4",
    "LINE": "#DCE5ED",
    "LINE_2": "#C6D3DF",
    "CARD_LINE": "#D6E0E9",
    "INPUT_LINE": "#C2D0DC",
    # ── 文字：深墨 ─────────────────────────────────────
    "TEXT": "#14212E",
    "TEXT_2": "#2F4254",
    "MUTED": "#586C7E",
    "FAINT": "#718498",
    "HINT": "#5E7184",
    "TITLE": "#0F1B28",
    "SECTION": "#1C2B3A",
    "LEDE": "#566A7D",
    # ── 语义色：压深一档保证纸上对比度 ─────────────────
    "TEAL": "#0A7869",
    "TEAL_INK": "#FFFFFF",
    "BLUE": "#2563B8",
    "AMBER": "#9A5B06",
    "RED": "#C23B33",
    "PURPLE": "#6B4BC0",
    "OK_INK": "#0A7869",
    "WARN_INK": "#925405",
    "ERROR_INK": "#B9312A",
    "MUTED_INK": "#6B7E90",
    "APPLIED_INK": "#5E7285",
    "SELECTION_BG": "rgba(10, 120, 105, 0.16)",
    "SELECTION_TEXT": "#0E1E2D",
    # ── 顶栏 ───────────────────────────────────────────
    "WORDMARK_SUB": "#66788A",
    "CRUMB": "#5D7082",
    "CRUMB_CURRENT": "#132436",
    "KERNEL": "#3E5366",
    "VER_PILL_BG": "#EDF2F6",
    "VER_PILL_TEXT": "#53677A",
    "VER_PILL_LINE": "#CDD9E3",
    # ── 按钮 ───────────────────────────────────────────
    "BTN_TEXT": "#22303F",
    "BTN_HOVER_BG": "#DDE7EF",
    "BTN_HOVER_LINE": "#9FB2C3",
    "BTN_PRESSED_BG": "#D1DDE7",
    "BTN_DISABLED_BG": "#F1F5F8",
    "BTN_DISABLED_LINE": "#DCE5ED",
    "BTN_DISABLED_TEXT": "#9AABB9",
    "BTN_FOCUS_LINE": "#0A7869",
    "PRIMARY_HOVER": "#0C8576",
    "PRIMARY_PRESSED": "#086458",
    "PRIMARY_DISABLED_BG": "#CFE0DC",
    "PRIMARY_DISABLED_LINE": "#CFE0DC",
    "PRIMARY_DISABLED_TEXT": "#7FA39C",
    "GHOST_TEXT": "#4F6376",
    "GHOST_HOVER_BG": "#E3EBF1",
    "GHOST_HOVER_TEXT": "#1C2E40",
    "GHOST_DISABLED": "#A3B3C1",
    "DANGER_BG": "#FDF3F2",
    "DANGER_LINE": "#E9C2BE",
    "DANGER_TEXT": "#B0322A",
    "DANGER_HOVER_BG": "#FBE8E6",
    "DANGER_HOVER_LINE": "#DCA7A2",
    "DANGER_DISABLED_BG": "#FAF5F4",
    "DANGER_DISABLED_LINE": "#EADAD8",
    "DANGER_DISABLED_TEXT": "#C4A6A3",
    "DANGERSOLID_BG": "#C8392F",
    "DANGERSOLID_HOVER": "#B53027",
    "DANGERSOLID_TEXT": "#FFFFFF",
    "TOOLBTN_TEXT": "#5C7083",
    "TOOLBTN_HOVER_TEXT": "#1B2E40",
    "TOOLBTN_HOVER_BG": "#E6EDF3",
    "TOOLBTN_PRESSED_BG": "#D6E1EA",
    "FILTER_ON_BG": "rgba(10, 120, 105, 0.10)",
    "FILTER_ON_BORDER": "#0A7869",
    "FILTER_ON_TEXT": "#086458",
    # ── 输入 ───────────────────────────────────────────
    "INPUT_TEXT": "#1D2E3F",
    "INPUT_PH": "#8093A5",
    "INPUT_HOVER_LINE": "#A7B9C9",
    "INPUT_FOCUS_LINE": "#0A7869",
    "INPUT_DISABLED_BG": "#F0F4F7",
    "INPUT_DISABLED_TEXT": "#9AABB9",
    "SPIN_BTN_BG": "#EDF2F6",
    "SPIN_BTN_HOVER_BG": "#E0E8EF",
    "POPUP_BG": "#FFFFFF",
    "POPUP_SEL_BG": "rgba(10, 120, 105, 0.13)",
    "POPUP_SEL_TEXT": "#0E1E2D",
    "CHECK_BG": "#FFFFFF",
    "CHECK_BORDER": "#B6C6D5",
    "CHECK_HOVER_BORDER": "#7F97AC",
    "CHECK_DISABLED_BG": "#EEF2F6",
    "CHECK_DISABLED_BORDER": "#D5DFE8",
    "CHECK_DISABLED_ON_BG": "#B9D3CE",
    "CHECK_DISABLED_ON_BORDER": "#B9D3CE",
    # ── 表格 / 列表 ────────────────────────────────────
    "TABLE_TEXT": "#243648",
    "TABLE_HEAD_BG": "#EFF4F8",
    "TABLE_HEAD_TEXT": "#4F6376",
    "TABLE_HEAD_LINE": "#D8E2EB",
    "TABLE_SEL_BG": "rgba(10, 120, 105, 0.12)",
    "TABLE_SEL_TEXT": "#0E1E2D",
    "TABLE_HOVER_BG": "rgba(18, 41, 61, 0.04)",
    "TABLE_SEL_HOVER_BG": "rgba(10, 120, 105, 0.17)",
    "PICKED_BG": "#F7FAFC",
    "PICKED_BORDER": "#C2D0DC",
    "LIST_TEXT": "#2A3D4F",
    "HISTORY_HOVER_BG": "#EAF1F6",
    "HISTORY_SEL_BG": "rgba(10, 120, 105, 0.11)",
    "HISTORY_SEL_TEXT": "#0E1E2D",
    "TYPES_BG": "#F4F7FA",
    "TYPES_BORDER": "#DCE5ED",
    "TYPES_ITEM_HOVER_BG": "#E8EFF5",
    "GROUP_ROW_BG": "#E7EEF4",
    "ROW_SRC": "#2B3E50",
    "ROW_TGT": "#0F1E2D",
    "ROW_TGT_EMPTY": "#7C8EA0",
    "ROW_WHY": "#586C7F",
    "PENDING_ROW_BG": "rgba(154, 91, 6, 0.075)",
    "DIFF_ADD_FG": "#0D5C34",
    "DIFF_ADD_BG": "rgba(120, 205, 155, 0.37)",
    "DIFF_DEL_FG": "#8F2626",
    "DIFF_DEL_BG": "rgba(240, 150, 150, 0.37)",
    "DIFF_SEL_ADD": "#0D5C34",
    "DIFF_SEL_DEL": "#8F2626",
    # ── 面板条 / 底栏 / 目录字段 ───────────────────────
    "PANELBAR_BG": "#F4F7FA",
    "FOOTER_BG": "#F4F7FA",
    "PANEL_TITLE": "#3A4E61",
    "PANEL_COUNT": "#62778B",
    "SUMMARY_TEXT": "#566A7D",
    "FOOT_NOTE": "#677B8E",
    "FIELD_BG": "#FFFFFF",
    "FIELD_BORDER": "#C2D0DC",
    "FIELD_FOCUS": "#0A7869",
    "FIELD_CAPTION": "#3E5366",
    "PATH_TEXT": "#1D2E3F",
    "BROWSE_BG": "#EDF3F7",
    "BROWSE_HOVER_BG": "#E1EAF1",
    "BROWSE_TEXT": "#3A4E61",
    "BROWSE_HOVER_TEXT": "#14212E",
    "BROWSE_LINE": "#C2D0DC",
    "BADGE_TEXT": "#1F55A8",
    "BADGE_BG": "rgba(37, 99, 184, 0.07)",
    "BADGE_BORDER": "rgba(37, 99, 184, 0.20)",
    "NOTICE_TEXT": "#8A5308",
    "NOTICE_BG": "rgba(154, 91, 6, 0.07)",
    "NOTICE_BORDER": "rgba(154, 91, 6, 0.26)",
    "RULE_LINE": "#DCE5ED",
    # ── 指标条 ─────────────────────────────────────────
    "METRIC_BG": "#F4F7FA",
    "METRIC_BORDER": "#D6E0E9",
    "METRIC_LABEL": "#62778B",
    "METRIC_VALUE": "#132333",
    "METRIC_DIV": "#DCE5ED",
    "METRIC_OK": "#0A7869",
    "METRIC_WAIT": "#9A5B06",
    "METRIC_DIM": "#7B8EA0",
    # ── 导航轨 / 主题开关 ──────────────────────────────
    "RAIL_ACTIVE_BG": "rgba(10, 120, 105, 0.10)",
    "RAIL_HOVER_BG": "rgba(15, 35, 53, 0.045)",
    "RAIL_ACTIVE_INK": "#0A7264",
    "RAIL_HOVER_INK": "#263A4C",
    "RAIL_INK": "#5C7083",
    "SWITCH_TRACK_OFF": "#D3DEE8",
    "SWITCH_TRACK_BORDER": "#B9C8D6",
    "SWITCH_ON_BG": "#0A7869",
    "SWITCH_ON_BORDER": "#0A7869",
    "SWITCH_KNOB": "#FFFFFF",
    "SWITCH_KNOB_BORDER": "#B9C8D6",
    "SWITCH_ICON_MOON": "#56697C",
    "SWITCH_ICON_SUN": "#A86208",
    "SWITCH_CAPTION": "#586C7E",
    "SWITCH_HOVER_BG": "rgba(15, 35, 53, 0.04)",
    # ── 终端坞 ─────────────────────────────────────────
    "DOCK_BG": "#F3F7FA",
    "DOCK_LINE": "#D9E3EC",
    "DOCK_TITLE": "#1E3042",
    "DOCK_LIVE": "#3F7C70",
    "DOCK_LIVE_DOT": "#0A7869",
    "DOCK_KBD_TEXT": "#566A7D",
    "DOCK_KBD_BG": "#FFFFFF",
    "DOCK_KBD_BORDER": "#C9D6E1",
    "CONSOLE_BG": "#FFFFFF",
    "CONSOLE_TEXT": "#22323F",
    "CONSOLE_MUTED": "#64778A",
    "CONSOLE_CMD": "#1F55A8",
    "CONSOLE_OK": "#0A7869",
    "CONSOLE_WARN": "#925405",
    "CONSOLE_ERROR": "#B9312A",
    "CONSOLE_SEL_BG": "rgba(10, 120, 105, 0.18)",
    "CONSOLE_BAR_LINE": "#D9E3EC",
    "RUN_TITLE": "#62778B",
    "RUN_NOTE": "#62778B",
    "DOCK_TIP": "#55697C",
    "DOCK_TIP_LINE": "#C9D6E1",
    "STEP_BG": "#FFFFFF",
    "STEP_BORDER": "#D8E2EB",
    "STEP_LABEL": "#1D2F41",
    "STEP_DETAIL": "#6B7E90",
    "STEP_DONE_BORDER": "rgba(10, 120, 105, 0.38)",
    "STEP_DONE_FILL": "rgba(10, 120, 105, 0.08)",
    "STEP_ATTN_BORDER": "rgba(154, 91, 6, 0.38)",
    "STEP_ATTN_FILL": "rgba(154, 91, 6, 0.08)",
    "STEP_RUN_BORDER": "rgba(37, 99, 184, 0.38)",
    "STEP_RUN_FILL": "rgba(37, 99, 184, 0.08)",
    "STEP_IDLE_INK": "#7B8EA0",
    "STEP_IDLE_BORDER": "#C6D3DF",
    "STEP_TAG_IDLE": "#7B8EA0",
    "STEP_TAG_DONE": "#3E7C71",
    "STEP_TAG_ATTN": "#9A5B06",
    "STEP_TAG_RUN": "#1F55A8",
    "LEGEND_TEXT": "#566A7D",
    # ── 滚动条 / 分隔条 / 菜单 / 提示 ──────────────────
    "SCROLL_HANDLE": "#C3D0DB",
    "SCROLL_HANDLE_HOVER": "#A5B7C7",
    "SPLIT_HANDLE": "#D7E1EA",
    "SPLIT_HANDLE_HOVER": "#0A7869",
    "MENU_BG": "#FFFFFF",
    "MENU_BORDER": "#C6D3DF",
    "MENU_ITEM": "#2F4254",
    "MENU_SEL_BG": "rgba(10, 120, 105, 0.12)",
    "MENU_SEL_TEXT": "#0E1E2D",
    "TIP_BG": "#1C2B3A",
    "TIP_TEXT": "#F3F7FA",
    "TIP_BORDER": "#31465A",
    # ── 顶部播放标签页 / 播放器 ─────────────────────────
    "TOP_TABS_BG": "#EEF3F8",
    "TOP_TABS_LINE": "#D4DFE9",
    "TOP_TAB_IDLE_TEXT": "#4F6376",
    "TOP_TAB_IDLE_HOVER_BG": "#E3ECF3",
    "TOP_TAB_ACTIVE_BG": "#FFFFFF",
    "TOP_TAB_ACTIVE_LINE": "#0A7869",
    "TOP_TAB_ACTIVE_TEXT": "#102234",
    "TOP_TAB_ICON_PLAYING": "#0A7869",
    "TOP_TAB_ICON_PAUSED": "#9A5B06",
    "TOP_TAB_ICON_IDLE": "#70859A",
    "TOP_TAB_ICON_ERROR": "#B9312A",
    "TOP_TAB_CLOSE": "#64798D",
    "TOP_TAB_CLOSE_HOVER_BG": "#FBE8E6",
    "TOP_TAB_CLOSE_HOVER": "#B9312A",
    "PLAYER_HERO_BG": "#FFFFFF",
    "PLAYER_HERO_LINE": "#D5E0EA",
    "PLAYER_HERO_TAG_BG": "rgba(10, 120, 105, 0.10)",
    "PLAYER_HERO_TAG_TEXT": "#086458",
    "PLAYER_TITLE": "#0F1B28",
    "PLAYER_SUB": "#5E7285",
    "PLAYER_BAR_BG": "#F7FAFC",
    "PLAYER_BAR_LINE": "#D9E3EC",
    "PLAYER_DECK_BG": "#F7FAFC",
    "PLAYER_DECK_LINE": "#D5E0EA",
    "PLAYER_DECK_CAPTION": "#62778B",
    "PLAYER_STAGE_LINE": "#C8D5E0",
    "PLAYER_TIME_TEXT": "#33485B",
}

MODES = {"dark": DARK, "light": LIGHT}
MODES_LABEL = {"dark": "黑夜模式", "light": "白天模式"}

_missing = set(DARK) ^ set(LIGHT)
if _missing:  # 两套令牌必须一一对应，避免某个模式缺色
    raise RuntimeError(f"主题令牌不一致：{sorted(_missing)}")

_mode = "dark"
_app = None

# 语义别名：页面里只关心「这是成功 / 待定 / 来源名」而不是具体色号
_ALIASES = {
    "ok": "TEAL",
    "rule": "TEAL",
    "teal": "TEAL",
    "ai": "BLUE",
    "size": "BLUE",
    "run": "BLUE",
    "blue": "BLUE",
    "pending": "AMBER",
    "warn": "AMBER",
    "loose": "AMBER",
    "amber": "AMBER",
    "bad": "RED",
    "red": "RED",
    "purple": "PURPLE",
    "applied": "APPLIED_INK",
    "idle": "MUTED_INK",
    "muted_ink": "MUTED_INK",
    "ext": "PURPLE",
    "src": "ROW_SRC",
    "tgt": "ROW_TGT",
    "tgt_empty": "ROW_TGT_EMPTY",
    "why": "ROW_WHY",
    "pending_bg": "PENDING_ROW_BG",
    "group_row": "GROUP_ROW_BG",
    "text": "TEXT",
}

_RGBA_RE = re.compile(r"rgba\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*\)")


def _bind(mode: str) -> None:
    global _mode
    if mode not in MODES:
        mode = "dark"
    _mode = mode
    globals().update(MODES[mode])


_bind("dark")


def current_mode() -> str:
    return _mode


def is_light() -> bool:
    return _mode == "light"


def to_qcolor(value: str) -> QColor:
    """把令牌转成 QColor；支持 #RRGGBB 与 rgba(r, g, b, a)。"""
    text = str(value).strip()
    if text.startswith("#"):
        return QColor(text)
    match = _RGBA_RE.fullmatch(text)
    if match:
        color = QColor(int(float(match[1])), int(float(match[2])), int(float(match[3])))
        color.setAlphaF(max(0.0, min(1.0, float(match[4]))))
        return color
    return QColor(text)


def qc(name: str) -> QColor:
    """按语义名 / 令牌名取当前模式的 QColor（每次调用都读当前令牌）。"""
    key = _ALIASES.get(name, name)
    value = globals().get(key)
    if not isinstance(value, str):
        raise KeyError(f"未知主题令牌：{name}")
    return to_qcolor(value)


def _asset_uri(name: str) -> str:
    return (ASSETS / name).as_posix()


def build_stylesheet() -> str:
    check = _asset_uri("check.svg" if _mode == "dark" else "check-light.svg")
    check_dim = _asset_uri("check-dim.svg")
    chevron_down = _asset_uri(
        "chevron-down.svg" if _mode == "dark" else "chevron-down-light.svg"
    )
    chevron_up = _asset_uri("chevron-up.svg" if _mode == "dark" else "chevron-up-light.svg")
    chevron_right = _asset_uri(
        "chevron-right.svg" if _mode == "dark" else "chevron-right-light.svg"
    )
    return f"""
/* ── 基础 ───────────────────────────────────────────── */
* {{ outline: none; }}
QMainWindow, QDialog {{ background: {BG}; }}
QWidget#page {{ background: {BG}; }}
QWidget#stage {{ background: {BG}; }}
QStackedWidget {{ background: {BG}; }}
QWidget {{ selection-background-color: {SELECTION_BG}; selection-color: {SELECTION_TEXT}; }}

QLabel {{ color: {TEXT_2}; background: transparent; }}
QLabel[role="title"] {{ font-size: 25px; font-weight: 600; color: {TITLE}; }}
QLabel[role="dialogTitle"] {{ font-size: 20px; font-weight: 600; color: {TITLE}; }}
QLabel[role="lede"] {{ font-size: 12px; color: {LEDE}; }}
QLabel[role="hint"] {{ font-size: 12px; color: {HINT}; }}
QLabel[role="notice"] {{
    color: {NOTICE_TEXT}; background: {NOTICE_BG}; border: 1px solid {NOTICE_BORDER};
    border-radius: 5px; padding: 4px 8px; font-size: 11.5px;
}}
QLabel[role="section"] {{ font-size: 12.5px; font-weight: 600; color: {SECTION}; }}
QLabel[role="muted"] {{ color: {MUTED_INK}; }}
QLabel[role="mono"] {{ font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 12px; color: {ROW_TGT}; }}

/* ── 按钮 ───────────────────────────────────────────── */
QPushButton {{
    min-height: 34px; max-height: 34px; padding: 0 15px; border-radius: 6px;
    border: 1px solid {LINE_2}; background: {RAISED}; color: {BTN_TEXT};
    font-family: "MiSans", "Microsoft YaHei UI", "Noto Sans SC";
    font-size: 12px; font-weight: 500;
}}
QPushButton:hover {{ background: {BTN_HOVER_BG}; border-color: {BTN_HOVER_LINE}; }}
QPushButton:pressed {{ background: {BTN_PRESSED_BG}; }}
QPushButton:disabled {{ background: {BTN_DISABLED_BG}; border-color: {BTN_DISABLED_LINE}; color: {BTN_DISABLED_TEXT}; }}
QPushButton:focus {{ border-color: {BTN_FOCUS_LINE}; }}
QPushButton[variant="primary"] {{
    background: {TEAL}; border-color: {TEAL}; color: {TEAL_INK};
    font-weight: 700; padding: 0 19px;
}}
QPushButton[variant="primary"]:hover {{ background: {PRIMARY_HOVER}; border-color: {PRIMARY_HOVER}; }}
QPushButton[variant="primary"]:pressed {{ background: {PRIMARY_PRESSED}; border-color: {PRIMARY_PRESSED}; }}
QPushButton[variant="primary"]:disabled {{ background: {PRIMARY_DISABLED_BG}; border-color: {PRIMARY_DISABLED_LINE}; color: {PRIMARY_DISABLED_TEXT}; }}
QPushButton[variant="soft"] {{
    background: transparent; border-color: {LINE_2}; color: {GHOST_TEXT};
    padding: 0 12px; font-weight: 500;
}}
QPushButton[variant="soft"]:hover {{
    background: {BTN_HOVER_BG}; border-color: {BTN_HOVER_LINE}; color: {BTN_TEXT};
}}
QPushButton[variant="soft"]:pressed {{ background: {BTN_PRESSED_BG}; }}
QPushButton[variant="soft"]:disabled {{
    background: transparent; border-color: {LINE}; color: {BTN_DISABLED_TEXT};
}}
QPushButton[variant="ghost"] {{ background: transparent; border-color: transparent; color: {GHOST_TEXT}; padding: 0 10px; }}
QPushButton[variant="ghost"]:hover {{ background: {GHOST_HOVER_BG}; color: {GHOST_HOVER_TEXT}; border-color: transparent; }}
QPushButton[variant="ghost"]:disabled {{ background: transparent; border-color: transparent; color: {GHOST_DISABLED}; }}
QPushButton[variant="danger"] {{ background: {DANGER_BG}; border-color: {DANGER_LINE}; color: {DANGER_TEXT}; }}
QPushButton[variant="danger"]:hover {{ background: {DANGER_HOVER_BG}; border-color: {DANGER_HOVER_LINE}; }}
QPushButton[variant="danger"]:disabled {{ background: {DANGER_DISABLED_BG}; border-color: {DANGER_DISABLED_LINE}; color: {DANGER_DISABLED_TEXT}; }}
QPushButton[variant="dangerSolid"] {{ background: {DANGERSOLID_BG}; border-color: {DANGERSOLID_BG}; color: {DANGERSOLID_TEXT}; font-weight: 700; }}
QPushButton[variant="dangerSolid"]:hover {{ background: {DANGERSOLID_HOVER}; border-color: {DANGERSOLID_HOVER}; }}
QPushButton[variant="filter"] {{ padding: 0 14px; }}
QPushButton[variant="pill"] {{ padding: 0 10px; }}
QPushButton[variant="filter"]:checked,
QPushButton[variant="filter"]:checked:hover,
QPushButton[variant="pill"]:checked,
QPushButton[variant="pill"]:checked:hover {{
    background: {FILTER_ON_BG}; border: 1px solid {FILTER_ON_BORDER};
    color: {FILTER_ON_TEXT}; font-weight: 600;
}}

QToolButton {{
    background: transparent; border: none; border-radius: 4px; color: {TOOLBTN_TEXT};
    padding: 2px 6px; font-size: 11.5px;
}}
QToolButton:hover {{ color: {TOOLBTN_HOVER_TEXT}; background: {TOOLBTN_HOVER_BG}; }}
QToolButton:pressed {{ background: {TOOLBTN_PRESSED_BG}; }}
QToolButton:disabled {{ color: {BTN_DISABLED_TEXT}; }}

/* ── 输入 ───────────────────────────────────────────── */
QLineEdit, QSpinBox, QComboBox {{
    min-height: 34px; max-height: 34px; background: {INPUT};
    border: 1px solid {INPUT_LINE}; border-radius: 6px; padding: 0 10px;
    color: {INPUT_TEXT}; font-size: 12px;
}}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover {{ border-color: {INPUT_HOVER_LINE}; }}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{ border-color: {INPUT_FOCUS_LINE}; }}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{ background: {INPUT_DISABLED_BG}; color: {INPUT_DISABLED_TEXT}; border-color: {LINE}; }}
QLineEdit[mono="true"] {{ font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 12px; }}

QSpinBox {{ padding-right: 22px; }}
QSpinBox::up-button, QSpinBox::down-button {{
    subcontrol-origin: border; width: 20px; background: {SPIN_BTN_BG};
    border-left: 1px solid {INPUT_LINE};
}}
QSpinBox::up-button {{ subcontrol-position: top right; border-top-right-radius: 5px; }}
QSpinBox::down-button {{ subcontrol-position: bottom right; border-bottom-right-radius: 5px; border-top: 1px solid {LINE}; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: {SPIN_BTN_HOVER_BG}; }}
QSpinBox::up-arrow {{ image: url("{chevron_up}"); width: 9px; height: 9px; }}
QSpinBox::down-arrow {{ image: url("{chevron_down}"); width: 9px; height: 9px; }}

QComboBox {{ padding-right: 26px; }}
QComboBox::drop-down {{ subcontrol-origin: border; subcontrol-position: top right; width: 26px; border: none; background: transparent; }}
QComboBox::down-arrow {{ image: url("{chevron_down}"); width: 11px; height: 11px; }}
QComboBox QAbstractItemView {{
    background: {POPUP_BG}; border: 1px solid {LINE_2}; border-radius: 6px;
    selection-background-color: {POPUP_SEL_BG}; selection-color: {POPUP_SEL_TEXT};
    outline: none; padding: 4px;
}}

QSlider::groove:horizontal {{
    height: 4px; background: {LINE}; border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {TEAL}; border-radius: 2px;
}}
QSlider::add-page:horizontal {{
    background: {LINE_2}; border-radius: 2px;
}}
QSlider::handle:horizontal {{
    width: 10px; height: 10px; margin: -5px 0; border-radius: 7px;
    background: {TEXT}; border: 2px solid {TEAL};
}}
QSlider::handle:horizontal:hover {{ background: {TEAL}; }}
QSlider::handle:horizontal:disabled {{
    background: {BTN_DISABLED_TEXT}; border-color: {BTN_DISABLED_LINE};
}}
QSlider::sub-page:horizontal:disabled {{ background: {LINE_2}; }}
QSlider::add-page:horizontal:disabled {{ background: {LINE}; }}

QProgressBar {{
    background: {INPUT};
    border: 1px solid {LINE};
    border-radius: 4px;
    color: {MUTED_INK};
    font-size: 11px;
    text-align: center;
    padding: 0 6px;
}}
QProgressBar::chunk {{
    background: {TEAL};
    border-radius: 3px;
}}

QPlainTextEdit, QTextEdit {{
    background: {INPUT}; color: {INPUT_TEXT}; border: 1px solid {INPUT_LINE};
    border-radius: 6px; selection-background-color: {SELECTION_BG};
}}
QPlainTextEdit#needEdit {{
    background: {INPUT}; color: {INPUT_TEXT}; border: 1px solid {INPUT_LINE};
    border-radius: 6px; padding: 0 10px; font-size: 12px;
    selection-background-color: {SELECTION_BG};
}}
QPlainTextEdit#needEdit:hover {{ border-color: {INPUT_HOVER_LINE}; }}
QPlainTextEdit#needEdit:focus {{ border-color: {INPUT_FOCUS_LINE}; }}
QPlainTextEdit#needEdit:disabled {{
    background: {INPUT_DISABLED_BG}; color: {INPUT_DISABLED_TEXT}; border-color: {LINE};
}}

QCheckBox {{ color: {BTN_TEXT}; spacing: 7px; font-size: 12px; }}
QCheckBox:disabled {{ color: {BTN_DISABLED_TEXT}; }}
QCheckBox::indicator, QListWidget::indicator, QListView::indicator,
QTreeWidget::indicator, QTreeView::indicator {{
    width: 15px; height: 15px; border-radius: 4px;
    border: 1px solid {CHECK_BORDER}; background: {CHECK_BG};
}}
QCheckBox::indicator:hover, QListWidget::indicator:hover, QTreeWidget::indicator:hover {{ border-color: {CHECK_HOVER_BORDER}; }}
QCheckBox::indicator:checked, QListWidget::indicator:checked, QWidget::indicator:checked, QTreeWidget::indicator:checked {{
    background: {TEAL}; border-color: {TEAL}; image: url("{check}");
}}
QCheckBox::indicator:disabled {{ background: {CHECK_DISABLED_BG}; border-color: {CHECK_DISABLED_BORDER}; }}
QCheckBox::indicator:checked:disabled {{ background: {CHECK_DISABLED_ON_BG}; border-color: {CHECK_DISABLED_ON_BORDER}; image: url("{check_dim}"); }}

/* ── 列表 / 表格 / 树 ───────────────────────────────── */
QTableWidget, QTreeWidget, QListWidget {{
    background: {PANEL}; alternate-background-color: {PANEL_2};
    border: 1px solid {CARD_LINE}; border-radius: 9px;
    color: {TABLE_TEXT}; gridline-color: transparent;
    selection-background-color: {TABLE_SEL_BG}; selection-color: {TABLE_SEL_TEXT};
    font-size: 12px;
}}
QTableWidget::item, QTreeWidget::item, QListWidget::item {{ padding: 0 10px; border: none; }}
QTableWidget::item:selected, QTreeWidget::item:selected, QListWidget::item:selected {{
    background: {TABLE_SEL_BG}; color: {TABLE_SEL_TEXT};
}}
QTableWidget::item:hover, QTreeWidget::item:hover {{ background: {TABLE_HOVER_BG}; }}
QTableWidget::item:selected:hover, QTreeWidget::item:selected:hover {{ background: {TABLE_SEL_HOVER_BG}; }}

QHeaderView {{ background: transparent; }}
QHeaderView::section {{
    background: {TABLE_HEAD_BG}; color: {TABLE_HEAD_TEXT}; border: none;
    border-bottom: 1px solid {TABLE_HEAD_LINE}; padding: 0 10px; min-height: 30px;
    font-size: 11px; font-weight: 600;
}}
QHeaderView::section:first {{ border-top-left-radius: 7px; }}
QHeaderView::section:last {{ border-top-right-radius: 7px; }}
QTableCornerButton::section {{ background: {TABLE_HEAD_BG}; border: none; }}

QTreeView::branch {{ background: transparent; }}
QTreeView::branch:has-children:!has-siblings:closed,
QTreeView::branch:closed:has-children:has-siblings {{ image: url("{chevron_right}"); }}
QTreeView::branch:open:has-children:!has-siblings,
QTreeView::branch:open:has-children:has-siblings {{ image: url("{chevron_down}"); }}

QListWidget#picked, QListWidget#history {{
    background: {PICKED_BG}; border: 1px solid {PICKED_BORDER}; border-radius: 6px;
    padding: 4px 2px; color: {LIST_TEXT};
}}
QListWidget#picked::item, QListWidget#history::item {{ padding: 0 4px; border-radius: 4px; color: {LIST_TEXT}; }}
QListWidget#picked::item:hover, QListWidget#history::item:hover {{ background: {HISTORY_HOVER_BG}; }}
QListWidget#history::item:selected {{ background: {HISTORY_SEL_BG}; color: {HISTORY_SEL_TEXT}; }}

QListWidget#types {{
    background: {TYPES_BG}; border: 1px solid {TYPES_BORDER}; border-radius: 7px; padding: 4px;
}}
QListWidget#types::item {{ padding: 0 6px; border-radius: 5px; color: {LIST_TEXT}; }}
QListWidget#types::item:hover {{ background: {TYPES_ITEM_HOVER_BG}; }}

/* ── 构图部件（直角内容 + 圆角卡片）────────────────── */
QFrame#card {{ background: {PANEL}; border: 1px solid {CARD_LINE}; border-radius: 9px; }}
QFrame#tablePanel {{ background: {PANEL}; border: 1px solid {CARD_LINE}; border-radius: 9px; }}
QFrame#tablePanel QTableWidget, QFrame#tablePanel QTreeWidget {{
    background: transparent; border: none; border-radius: 0;
}}
QWidget#panelBar {{
    background: {PANELBAR_BG}; border: none;
    border-top-left-radius: 8px; border-top-right-radius: 8px;
}}
QWidget#tableFoot {{
    background: {FOOTER_BG}; border: none;
    border-bottom-left-radius: 8px; border-bottom-right-radius: 8px;
}}
QLabel#panelTitle {{ color: {PANEL_TITLE}; font-size: 11.8px; font-weight: 600; }}
QLabel#panelCount {{ color: {PANEL_COUNT}; font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 10.8px; }}
QLabel#summaryText {{ color: {SUMMARY_TEXT}; font-size: 11.5px; }}
QLabel#footNote {{ color: {FOOT_NOTE}; font-size: 11.2px; }}
QLabel#fieldCaption {{ color: {FIELD_CAPTION}; font-size: 11.5px; font-weight: 500; }}
QLabel#extBadge {{
    color: {BADGE_TEXT}; background: {BADGE_BG}; border: 1px solid {BADGE_BORDER};
    border-radius: 4px; padding: 1px 6px;
    font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 9.5px;
}}
QLabel#legendChip {{ color: {LEGEND_TEXT}; font-size: 11px; }}
QLabel#restartHint {{
    color: {NOTICE_TEXT}; background: {NOTICE_BG}; border: 1px solid {NOTICE_BORDER};
    border-radius: 6px; padding: 7px 10px;
}}

/* ── 设置页卡片 ─────────────────────────────────────── */
QFrame#settingsCard {{
    background: {PANEL}; border: 1px solid {CARD_LINE}; border-radius: 12px;
}}
QFrame#cardAccent {{
    background: {TEAL}; border: none; border-radius: 2px;
}}
QLabel[role="cardTitle"] {{
    font-size: 14px; font-weight: 600; color: {TITLE};
}}
QLabel[role="cardSub"] {{
    font-size: 11.5px; color: {HINT};
}}
QFrame#settingsCard QLineEdit,
QFrame#settingsCard QSpinBox,
QFrame#settingsCard QComboBox {{
    border-radius: 8px;
}}
QFrame#settingsCard QPushButton {{ border-radius: 8px; }}
QFrame#settingsCard QPushButton[variant="pill"] {{
    border-radius: 17px; padding: 0 14px;
}}
QFrame#settingsCard QFrame#ruleLine {{ background: {LINE}; }}
QFrame#ruleLine {{ background: {RULE_LINE}; border: none; }}

QFrame#field {{ background: {FIELD_BG}; border: 1px solid {FIELD_BORDER}; border-radius: 6px; }}
QFrame#field[focused="true"] {{ border-color: {FIELD_FOCUS}; }}
QFrame#optionPanel {{ background: {PANEL_2}; border: 1px solid {LINE}; border-radius: 8px; }}
QLineEdit#pathEdit {{
    background: transparent; border: none; border-radius: 0; padding: 0 10px;
    font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 12px; color: {PATH_TEXT};
    min-height: 0; max-height: 16777215px;
}}
QLineEdit#pathEdit:focus {{ border: none; }}
QPushButton#browseBtn {{
    background: {BROWSE_BG}; border: none; border-left: 1px solid {BROWSE_LINE};
    border-top-right-radius: 5px; border-bottom-right-radius: 5px;
    color: {BROWSE_TEXT}; font-size: 11.5px; padding: 0; min-height: 0; max-height: 16777215px;
}}
QPushButton#browseBtn:hover {{ background: {BROWSE_HOVER_BG}; color: {BROWSE_HOVER_TEXT}; border-left-color: {BROWSE_LINE}; }}

QFrame#metricStrip {{ background: {METRIC_BG}; border: 1px solid {METRIC_BORDER}; border-radius: 9px; }}
QFrame#metricStrip[compact="true"] {{ border-radius: 8px; }}
QFrame#metricStrip[compact="true"] QLabel#metricLabel {{ font-size: 9.5px; }}
QFrame#metricStrip[compact="true"] QLabel#metricValue {{ font-size: 13px; }}
QLabel#metricLabel {{ font-size: 10px; color: {METRIC_LABEL}; }}
QLabel#metricValue {{ font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 15px; font-weight: 600; color: {METRIC_VALUE}; }}
QFrame#metricDiv {{ background: {METRIC_DIV}; border: none; }}

/* ── 顶栏 ───────────────────────────────────────────── */
QWidget#topbar {{ background: {TOP}; border-bottom: 1px solid {LINE}; }}
QLabel#logoBadge {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {TEAL}, stop:1 {PRIMARY_PRESSED});
    border-radius: 7px; color: {TEAL_INK}; font-size: 15px; font-weight: 800;
}}
QLabel#wordmark {{ color: {TITLE}; font-size: 15px; font-weight: 600; }}
QLabel#crumb {{ color: {CRUMB}; font-size: 12px; }}
QLabel#kernelState {{ color: {KERNEL}; font-size: 11px; }}
QLabel#verPill {{
    font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 10.5px; color: {VER_PILL_TEXT};
    border: 1px solid {VER_PILL_LINE}; border-radius: 5px; padding: 3px 7px; background: {VER_PILL_BG};
}}

/* ── 终端坞 ─────────────────────────────────────────── */
QWidget#dock {{ background: {DOCK_BG}; border-left: 1px solid {DOCK_LINE}; }}
QWidget#dockHead {{ background: {DOCK_BG}; border-bottom: 1px solid {DOCK_LINE}; }}
QLabel#dockTitle {{ color: {DOCK_TITLE}; font-size: 12.5px; font-weight: 600; }}
QLabel#dockLive {{ color: {DOCK_LIVE}; font-size: 11px; }}
QLabel#dockKbd {{
    font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 10px; color: {DOCK_KBD_TEXT};
    border: 1px solid {DOCK_KBD_BORDER}; border-radius: 4px; padding: 2px 6px; background: {DOCK_KBD_BG};
}}

QWidget#consolePane {{ background: {CONSOLE_BG}; }}
QPlainTextEdit#console {{
    background: {CONSOLE_BG}; border: none; border-radius: 0; color: {CONSOLE_TEXT}; padding: 0;
    font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 12px;
    selection-background-color: {CONSOLE_SEL_BG};
}}
QWidget#termBar {{ background: {CONSOLE_BG}; border-top: 1px solid {CONSOLE_BAR_LINE}; }}
QLabel#termPrompt {{ color: {TEAL}; font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 12.5px; font-weight: 700; }}
QLineEdit#termInput {{
    background: transparent; border: none; border-radius: 0; padding: 0;
    color: {ROW_TGT}; font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 12px;
    min-height: 0; max-height: 16777215px;
}}
QLineEdit#termInput:focus {{ border: none; }}

QLabel#runTitle {{
    font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 10.5px;
    font-weight: 600; color: {RUN_TITLE};
}}
QLabel#runNote {{ color: {RUN_NOTE}; font-size: 11px; }}
QFrame#stepCard {{ background: {STEP_BG}; border: 1px solid {STEP_BORDER}; border-radius: 7px; }}
QLabel#stepLabel {{ color: {STEP_LABEL}; font-size: 12px; }}
QLabel#stepTag {{ font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 10px; }}
QLabel#dockTip {{ color: {DOCK_TIP}; font-size: 12px; border-top: 1px solid {DOCK_TIP_LINE}; padding-top: 9px; }}

/* ── 滚动条 / 分隔条 ───────────────────────────────── */
QScrollBar:vertical {{ width: 9px; background: transparent; margin: 2px 1px 2px 1px; }}
QScrollBar::handle:vertical {{ background: {SCROLL_HANDLE}; border-radius: 3px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: {SCROLL_HANDLE_HOVER}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; background: transparent; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ height: 9px; background: transparent; margin: 1px 2px 1px 2px; }}
QScrollBar::handle:horizontal {{ background: {SCROLL_HANDLE}; border-radius: 3px; min-width: 28px; }}
QScrollBar::handle:horizontal:hover {{ background: {SCROLL_HANDLE_HOVER}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; background: transparent; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}

QSplitter::handle {{ background: {SPLIT_HANDLE}; }}
QSplitter::handle:vertical {{ height: 1px; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter#dockSplit::handle {{ background: {DOCK_LINE}; }}
QSplitter#bodySplit::handle {{ background: transparent; }}

/* ── 对话框 / 菜单 / 提示 ───────────────────────────── */
QMessageBox {{ background: {PANEL_2}; }}
QMessageBox QLabel {{ color: {INPUT_TEXT}; font-size: 12.5px; }}
QMessageBox QPushButton {{ min-width: 112px; padding: 0 16px; }}
QMessageBox QPushButton:default {{ background: {TEAL}; border-color: {TEAL}; color: {TEAL_INK}; font-weight: 700; }}
QMessageBox QPushButton:default:hover {{ background: {PRIMARY_HOVER}; border-color: {PRIMARY_HOVER}; }}
QDialog QLabel {{ color: {TEXT_2}; }}

QMenu {{ background: {MENU_BG}; border: 1px solid {MENU_BORDER}; padding: 4px; }}
QMenu::item {{ padding: 5px 18px; border-radius: 4px; color: {MENU_ITEM}; }}
QMenu::item:selected {{ background: {MENU_SEL_BG}; color: {MENU_SEL_TEXT}; }}
QToolTip {{
    background-color: {TIP_BG}; color: {TIP_TEXT}; border: 1px solid {TIP_BORDER};
    padding: 5px 8px; font-size: 12px;
}}
QScrollArea {{ background: transparent; border: none; }}
"""


STYLE_SHEET = build_stylesheet()

# 字体族：按顺序回退
SANS_FAMILIES = ["MiSans", "Microsoft YaHei UI", "Noto Sans SC"]
MONO_FAMILIES = ["Cascadia Mono", "Consolas", "Courier New"]


def ui_font(px: int = 12, weight: int = 400, *, mono: bool = False, spacing: float = 0.0) -> QFont:
    """按像素给字号，避免不同 DPI 下字号漂移。"""
    font = QFont()
    font.setFamilies(MONO_FAMILIES if mono else SANS_FAMILIES)
    font.setPixelSize(px)
    font.setWeight(QFont.Weight(weight))
    if spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return font


def build_palette() -> QPalette:
    """当前模式的调色板：让 Fusion 自绘的弹窗、复选框、箭头也落在同一套色调里。"""
    palette = QPalette()
    window = QColor(BG)
    panel = QColor(PANEL)
    alternate = QColor(PANEL_2)
    text = QColor(TEXT)
    muted = QColor(MUTED_INK)

    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive, QPalette.ColorGroup.Disabled):
        palette.setColor(group, QPalette.ColorRole.Window, window)
        palette.setColor(group, QPalette.ColorRole.WindowText, text)
        palette.setColor(group, QPalette.ColorRole.Base, QColor(INPUT))
        palette.setColor(group, QPalette.ColorRole.AlternateBase, alternate)
        palette.setColor(group, QPalette.ColorRole.Text, text)
        palette.setColor(group, QPalette.ColorRole.Button, QColor(RAISED))
        palette.setColor(group, QPalette.ColorRole.ButtonText, QColor(BTN_TEXT))
        palette.setColor(group, QPalette.ColorRole.BrightText, QColor(RED))
        palette.setColor(group, QPalette.ColorRole.ToolTipBase, QColor(TIP_BG))
        palette.setColor(group, QPalette.ColorRole.ToolTipText, QColor(TIP_TEXT))
        palette.setColor(group, QPalette.ColorRole.Highlight, QColor(TEAL))
        palette.setColor(group, QPalette.ColorRole.HighlightedText, QColor(TEAL_INK))
        palette.setColor(group, QPalette.ColorRole.Link, QColor(BLUE))
        palette.setColor(group, QPalette.ColorRole.Mid, muted)
        palette.setColor(group, QPalette.ColorRole.Midlight, QColor(GROUP_ROW_BG))
        palette.setColor(group, QPalette.ColorRole.Dark, QColor(LINE))
        palette.setColor(group, QPalette.ColorRole.Light, QColor(LINE_2))
        palette.setColor(group, QPalette.ColorRole.Shadow, QColor("#000000"))
        palette.setColor(group, QPalette.ColorRole.PlaceholderText, QColor(INPUT_PH))

    disabled = QPalette.ColorGroup.Disabled
    palette.setColor(disabled, QPalette.ColorRole.WindowText, QColor(BTN_DISABLED_TEXT))
    palette.setColor(disabled, QPalette.ColorRole.Text, QColor(BTN_DISABLED_TEXT))
    palette.setColor(disabled, QPalette.ColorRole.ButtonText, QColor(BTN_DISABLED_TEXT))
    palette.setColor(disabled, QPalette.ColorRole.Highlight, QColor(PRIMARY_DISABLED_BG))
    palette.setColor(disabled, QPalette.ColorRole.Base, QColor(PANEL if _mode == "light" else INPUT_DISABLED_BG))
    return palette


def apply_theme(app, mode: str | None = None) -> None:
    """在 QApplication 上装好当前模式：Fusion + 调色板 + 全局样式。"""
    global _app
    if mode is not None:
        _bind(mode)
    _app = app
    app.setStyle("Fusion")
    app.setPalette(build_palette())
    app.setFont(ui_font(12))
    app.setStyleSheet(build_stylesheet())


def set_mode(mode: str) -> str:
    """切换主题模式并立即重刷调色板与全局样式；返回生效的模式。"""
    from PySide6.QtWidgets import QApplication

    app = _app or QApplication.instance()
    _bind(mode)
    if app is not None:
        app.setPalette(build_palette())
        app.setStyleSheet(build_stylesheet())
    return _mode
