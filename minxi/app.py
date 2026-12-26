"""工具注册表。

左侧菜单由这里生成。未实现的工具保留位置但置灰，作为工具箱的路线图。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolSpec:
    key: str
    name: str
    summary: str
    ready: bool = False


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec("rename", "字幕文件批量重命名", "字幕目录 + 视频目录，配对后改成同名", ready=True),
    ToolSpec(
        "ainame",
        "文件批量重命名AI",
        "勾好文件和目录，写一句需求，让在线 AI 给出新文件名",
        ready=True,
    ),
    ToolSpec("split", "多语言字幕批量拆分", "一个双语字幕拆成每种语言一份", ready=True),
    ToolSpec(
        "subcheck",
        "MKV剧集字幕检查",
        "扫描目录，整理每个视频有没有字幕（内嵌 / 外挂），缺的可以在线搜来补齐",
        ready=True,
    ),
    ToolSpec(
        "subextract",
        "MKV内嵌字幕提取",
        "递归扫描目录下所有 .mkv，把全部内嵌字幕流导出到视频同级目录（.extractmx 命名，不覆盖已有文件）",
        ready=True,
    ),
    ToolSpec(
        "anime",
        "动漫番剧搜索下载",
        "多站搜索动漫 BT 种子：内置下载器直接下，也可交给比特彗星",
        ready=True,
    ),
    ToolSpec(
        "library",
        "动漫管理",
        "扫描番剧 / 剧场版根目录并构建索引，搜索资源、解析字幕与配套文件、补全 Bangumi 元数据",
        ready=True,
    ),
    ToolSpec(
        "warehouse",
        "动漫仓库",
        "以情报卡浏览已构建索引里的作品：封面、评分、集数 / 字幕 / 资源概况，按番剧 / 剧场版筛选",
        ready=True,
    ),
    ToolSpec(
        "bookmarks",
        "书签管理",
        "按动漫 / 季分组管理视频书签：标签管理与配色、说明备注、搜索筛选与一键跳转播放",
        ready=True,
    ),
)

SYSTEM_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec("presets", "预设管理", "查看与编辑工具预设"),
    ToolSpec("settings", "设置", "在线 AI 服务、BT 下载器、动漫管理根目录、默认目录、编码", ready=True),
)


def find(key: str) -> ToolSpec | None:
    for spec in (*TOOLS, *SYSTEM_TOOLS):
        if spec.key == key:
            return spec
    return None
