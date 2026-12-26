"""命令行入口：参数解析与命令分发。

约定：
  * 任何写盘操作都必须显式给 --yes（M2 起生效），默认只做 dry-run。
  * --json 输出机器可读结构，供图形界面或脚本消费。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Callable

from .. import __version__
from ..core import config as config_mod
from ..core import airename
from ..core import bt, btclient, btsearch, torrent as torrent_mod
from ..core import bookmarks as bookmarks_mod
from ..core import library as library_mod
from ..core import watch as watch_mod
from ..core import execute, fs, journal as journal_mod, lang, llm, logfile, pipeline, split
from ..core import subcheck
from ..core import subextract
from ..core import subsearch
from . import output

OutFn = Callable[[str, str], None]

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_FAILED = 1


def _console_out(text: str, level: str = "info") -> None:
    prefix = {"warn": "! ", "error": "x "}.get(level, "")
    stream = sys.stderr if level == "error" else sys.stdout
    # pythonw / 无控制台启动时 stdout / stderr 是 None，不要在这里抛异常
    if stream is None:
        stream = sys.stdout or sys.stderr
    if stream is not None:
        try:
            stream.write(prefix + text + "\n")
            stream.flush()
        except (OSError, ValueError):
            pass
    logfile.write(level, text)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="minxi",
        description="mx_anime_tool —— 个人日常工具箱（命令行调试入口）",
    )
    parser.add_argument("--version", action="version", version=f"minxi {__version__}")

    sub = parser.add_subparsers(dest="command", metavar="<命令>")

    sub.add_parser("doctor", help="环境自检")
    sub.add_parser("ui", help="启动图形界面")

    rename = sub.add_parser("rename", help="批量文件重命名")
    rsub = rename.add_subparsers(dest="verb", metavar="<动作>")

    scan = rsub.add_parser("scan", help="扫描目录中可处理的文件")
    scan.add_argument("path", nargs="?", default=".", help="目标目录，默认当前目录")
    scan.add_argument("-r", "--recursive", action="store_true", help="递归子目录")
    scan.add_argument("--ext", default=None, help=f"扩展名，默认 {','.join(fs.DEFAULT_EXTS)}")
    scan.add_argument("--exclude", default=None, help="排除关键词，逗号分隔")
    scan.add_argument("--json", action="store_true", help="输出 JSON")

    plan = rsub.add_parser("plan", help="生成重命名计划（尚未实现）")
    plan.add_argument("path", nargs="?", default=".")

    match = rsub.add_parser("match", help="把字幕配对到视频文件名（播放器靠同名自动挂载）")
    match.add_argument("subs", nargs="?", default=".", help="字幕所在目录")
    match.add_argument("--video-dir", dest="video_dir", required=True, help="视频所在目录")
    match.add_argument("-r", "--recursive", action="store_true", help="递归扫描子目录")
    match.add_argument(
        "--ext", default=None,
        help="字幕扩展名，逗号分隔；默认 " + ",".join(e.lstrip(".") for e in pipeline.DEFAULT_SUB_EXTS),
    )
    match.add_argument("--video-ext", dest="video_ext", default=None, help="视频扩展名")
    match.add_argument(
        "--policy", choices=("auto", "strict", "number"), default="auto",
        help="auto 同类型优先可跨类型；strict 只配同类型；number 只看集号",
    )
    match.add_argument("--llm", action="store_true", help="用外部大模型仲裁未能确定的配对")
    match.add_argument("--no-cache", action="store_true", help="忽略大模型结果缓存")
    match.add_argument("--apply", action="store_true", help="真正执行改名")
    match.add_argument("--yes", action="store_true", help="确认执行（--apply 必须同时给）")
    match.add_argument(
        "--keep-origin", dest="keep_origin", action="store_true",
        help="复制到视频目录，保留原字幕（默认移动，原字幕目录不再保留）",
    )
    match.add_argument("--json", action="store_true", help="输出 JSON")

    undo = rsub.add_parser("undo", help="撤销上一次执行")
    undo.add_argument("--id", default=None, help="指定日志 ID，默认撤销最近一次")

    rsub.add_parser("journal", help="列出执行记录")

    # ---------------------------------------------------------- AI 批量改名

    ainame = sub.add_parser("ainame", help="按一句需求让在线 AI 给文件改名字")
    asub = ainame.add_subparsers(dest="verb", metavar="<动作>")

    def _ainame_common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "paths", nargs="+", help="文件或目录；目录会展开成里面的文件（含子目录）"
        )
        parser.add_argument(
            "--need", required=True,
            help=f"改名需求，最多 {airename.MAX_NEED_LEN} 字，例如：把「某番」加到集号前",
        )
        parser.add_argument(
            "--no-recursive", dest="no_recursive", action="store_true",
            help="目录只取第一层，不进子目录",
        )
        parser.add_argument(
            "--ext", default=None,
            help="只处理这些扩展名，逗号分隔，例如 ass,mkv；none 表示无后缀。默认全部",
        )
        parser.add_argument("--no-cache", action="store_true", help="忽略模型结果缓存")
        parser.add_argument("--json", action="store_true", help="输出 JSON")

    plan_ai = asub.add_parser("plan", help="请在线模型给出改名方案（不动硬盘）")
    _ainame_common(plan_ai)

    run_ai = asub.add_parser("run", help="按方案真正改名")
    _ainame_common(run_ai)
    run_ai.add_argument("--yes", action="store_true", help="确认写盘（不给则只预演）")

    # ---------------------------------------------------------- 字幕拆分

    group = sub.add_parser("split", help="多语言字幕批量拆分")
    ssub = group.add_subparsers(dest="verb", metavar="<动作>")

    def _split_common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("path", nargs="?", default=".", help="字幕所在目录，默认当前目录")
        parser.add_argument("-r", "--recursive", action="store_true", help="递归子目录")
        parser.add_argument(
            "--mode",
            choices=(split.MODE_AUTO, split.MODE_STYLE, split.MODE_LINE, split.MODE_INLINE),
            default=split.MODE_AUTO,
            help="切分依据：auto 依次试样式/行/分隔符，默认 auto",
        )
        parser.add_argument("--ext", default=None, help="字幕扩展名，默认 ass,ssa,srt,vtt")
        parser.add_argument(
            "--out", default=None,
            help="输出目录，默认与源文件同目录；给目录时按源目录结构镜像",
        )

    scan_split = ssub.add_parser("scan", help="扫描目录并预览拆分方案")
    _split_common(scan_split)
    scan_split.add_argument("--json", action="store_true", help="输出 JSON")

    run_split = ssub.add_parser("run", help="执行拆分")
    _split_common(run_split)
    run_split.add_argument(
        "--langs", default=None,
        help="只导出这些语言，逗号分隔，例如 zh,ja（用基础语言代码，不看 sc/jp 写法）；默认全部",
    )
    run_split.add_argument(
        "--strip-fonts", dest="strip_fonts", action="store_true",
        help="丢弃 [Fonts]/[Graphics] 段（内嵌字体有几 MB，拆成 N 份就是 N 倍）",
    )
    run_split.add_argument(
        "--overwrite", action="store_true", help="覆盖已存在的输出文件（默认跳过）"
    )
    run_split.add_argument("--yes", action="store_true", help="确认写盘（不给则只预演）")
    run_split.add_argument("--json", action="store_true", help="输出 JSON")

    # ---------------------------------------------------------- 剧集字幕检查

    check = sub.add_parser("subcheck", help="MKV 剧集字幕检查：每个视频有没有字幕")
    csub = check.add_subparsers(dest="verb", metavar="<动作>")

    scan_check = csub.add_parser("scan", help="扫描目录并列表统计内嵌/外挂字幕")
    scan_check.add_argument("path", nargs="?", default=".", help="视频所在目录，默认当前目录")
    scan_check.add_argument("-r", "--recursive", action="store_true", help="递归子目录")
    scan_check.add_argument(
        "--ext", default=None, help=f"视频扩展名，默认 {','.join(subcheck.VIDEO_EXTS)}"
    )
    scan_check.add_argument(
        "--sub-ext", dest="sub_ext", default=None,
        help=f"外挂字幕扩展名，默认 {','.join(e.lstrip('.') for e in subcheck.EXTERNAL_EXTS)}",
    )
    scan_check.add_argument(
        "--no-embedded", dest="no_embedded", action="store_true", help="不解析容器内嵌字幕轨"
    )
    scan_check.add_argument(
        "--no-external", dest="no_external", action="store_true", help="不查找外挂字幕"
    )
    scan_check.add_argument("--csv", default=None, help="把结果写成 CSV（UTF-8 BOM，Excel 直接开）")
    scan_check.add_argument("--json", action="store_true", help="输出 JSON")

    search_check = csub.add_parser("search", help="在线搜索字幕（伪射手 / 动漫花园）")
    search_check.add_argument("query", help="搜索关键词，一般填作品名")
    search_check.add_argument(
        "--source", default="all",
        help=f"来源，逗号分隔：{','.join(subsearch.PROVIDER_KEYS)}，或 all（默认）",
    )
    search_check.add_argument("--limit", type=int, default=30, help="每个来源最多几条，默认 30")
    search_check.add_argument("--json", action="store_true", help="输出 JSON")

    grab_check = csub.add_parser(
        "grab", help="取搜索结果的第 N 条，下载并补齐到视频目录（--ai 用 AI 理解配对）"
    )
    grab_check.add_argument("query", help="搜索关键词，一般填作品名")
    grab_check.add_argument("--index", type=int, default=1, help="取第几条结果，默认 1")
    grab_check.add_argument("--source", default="all", help="来源，同 search")
    grab_check.add_argument(
        "--out", default="",
        help="下载缓存目录，默认 %%APPDATA%%\\minxi\\subsearch",
    )
    grab_check.add_argument(
        "--video-dir", dest="video_dir", default="",
        help="把这些字幕按集号配到该目录的视频上（需要同时给 -r 才会进子目录）",
    )
    grab_check.add_argument("--video-ext", dest="video_ext", default=None, help="视频扩展名")
    grab_check.add_argument("-r", "--recursive", action="store_true", help="递归子目录找视频")
    grab_check.add_argument("--overwrite", action="store_true", help="覆盖已存在的目标字幕")
    grab_check.add_argument(
        "--set", dest="sub_set", default="",
        help="压缩包里有多套字幕时用哪一套（名字见 grab 输出，如「雪飘」）",
    )
    grab_check.add_argument(
        "--ai", action="store_true",
        help="解压后把每个字幕与本地视频交给 AI 理解配对（高置信 + 复核通过才写入，不回退规则配对）",
    )
    grab_check.add_argument("--yes", action="store_true", help="确认下载并写盘（不给则只预演）")
    grab_check.add_argument("--json", action="store_true", help="输出 JSON")

    # ---------------------------------------------------------- MKV 内嵌字幕提取

    extract_sub = sub.add_parser(
        "subextract",
        help="MKV内嵌字幕提取：递归导出 .mkv 的全部内嵌字幕到视频同级目录（不覆盖已有文件）",
    )
    extract_sub.add_argument("path", nargs="?", default=".", help="要扫描的目录，默认当前目录")
    extract_sub.add_argument("--json", action="store_true", help="输出 JSON")

    # ---------------------------------------------------------- 动漫番剧搜索下载

    anime = sub.add_parser("anime", help="动漫番剧搜索下载：多站搜索 BT 种子并用内置下载器 / 比特彗星下载")
    asub = anime.add_subparsers(dest="verb", metavar="<动作>")

    search_anime = asub.add_parser("search", help="在多个动漫资源站搜索 BT 种子")
    search_anime.add_argument("query", nargs="+", help="搜索关键词，一般填作品名（空格可直接写，不必加引号）")
    search_anime.add_argument(
        "--source", default="all",
        help=f"来源，逗号分隔：{','.join(btsearch.PROVIDER_KEYS)}，或 all（默认）",
    )
    search_anime.add_argument("--limit", type=int, default=20, help="每个来源最多几条，默认 20")
    search_anime.add_argument("--json", action="store_true", help="输出 JSON")

    get_anime = asub.add_parser("get", help="取搜索结果的第 N 条并下载（默认只预演）")
    get_anime.add_argument("query", nargs="+", help="搜索关键词")
    get_anime.add_argument("--index", type=int, default=1, help="取第几条结果（序号同 search 表），默认 1")
    get_anime.add_argument("--source", default="all", help="来源，同 search")
    get_anime.add_argument(
        "--save", default="",
        help="保存目录，默认用设置里的下载目录（未设置则 ~\\Downloads\\minxi_anime）",
    )
    get_anime.add_argument(
        "--engine", choices=btclient.ENGINE_KEYS, default=None,
        help="下载方式：builtin 内置下载器（默认）/ bitcomet 比特彗星",
    )
    get_anime.add_argument(
        "--timeout", type=float, default=0.0,
        help="内置下载器无进展超时秒数（默认 0 不限；命令行可给 300 避免死等）",
    )
    get_anime.add_argument("--yes", action="store_true", help="确认下载并开始（不给则只预演）")
    get_anime.add_argument("--json", action="store_true", help="输出 JSON")

    add_anime = asub.add_parser("add", help="直接下载本地 .torrent / 种子 URL / 磁力链接（默认只预演）")
    add_anime.add_argument("target", help="本地 .torrent 路径、http(s) 种子链接或 magnet: 链接")
    add_anime.add_argument("--save", default="", help="保存目录")
    add_anime.add_argument("--engine", choices=btclient.ENGINE_KEYS, default=None, help="下载方式，同 get")
    add_anime.add_argument("--title", default="", help="任务显示名（可选）")
    add_anime.add_argument("--timeout", type=float, default=0.0, help="内置下载器无进展超时秒数")
    add_anime.add_argument("--yes", action="store_true", help="确认开始（不给则只预演）")
    add_anime.add_argument("--json", action="store_true", help="输出 JSON")

    # ---------------------------------------------------------- 动漫管理

    libr = sub.add_parser("library", help="动漫管理：只读扫描 / 构建索引 / 搜索 / 拉取 Bangumi 元数据")
    lsub = libr.add_subparsers(dest="verb", metavar="<动作>")

    scan_lib = lsub.add_parser("scan", help="只读扫描番剧 / 剧场版根目录，清点文件资产（不写盘）")
    scan_lib.add_argument("--tv", default=None, help="临时覆盖设置里的番剧根目录")
    scan_lib.add_argument("--movie", default=None, help="临时覆盖设置里的剧场版根目录")
    scan_lib.add_argument("--json", action="store_true", help="输出 JSON")

    build_lib = lsub.add_parser("build", help="构建索引 JSON（默认只预演，加 --yes 才写盘）")
    build_lib.add_argument("--mode", choices=("local", "ai"), default="local", help="local 本地规则 / ai 请模型翻译标题并纠正资源类型")
    build_lib.add_argument("--tv", default=None, help="临时覆盖设置里的番剧根目录")
    build_lib.add_argument("--movie", default=None, help="临时覆盖设置里的剧场版根目录")
    build_lib.add_argument("--yes", action="store_true", help="确认写入索引文件")
    build_lib.add_argument("--json", action="store_true", help="输出 JSON")

    meta_lib = lsub.add_parser("fetch-meta", help="从 Bangumi 拉取元数据（默认只补没有的，--all 全部重拉）")
    meta_lib.add_argument("--all", dest="all_works", action="store_true", help="重新拉取已有元数据的作品（手动绑定的不覆盖）")
    meta_lib.add_argument("--yes", action="store_true", help="确认请求网络并写入索引（不给只预演）")
    meta_lib.add_argument("--json", action="store_true", help="输出 JSON")

    bind_lib = lsub.add_parser("bind-meta", help="手动把某部作品绑定到指定的 Bangumi 条目")
    bind_lib.add_argument("work", help="作品标题或作品 id")
    bind_lib.add_argument("subject", type=int, help="Bangumi 条目 id")
    bind_lib.add_argument("--yes", action="store_true", help="确认请求网络并写入索引")
    bind_lib.add_argument("--json", action="store_true", help="输出 JSON")

    unbind_lib = lsub.add_parser("unbind-meta", help="解除某部作品的元数据绑定")
    unbind_lib.add_argument("work", help="作品标题或作品 id")
    unbind_lib.add_argument("--yes", action="store_true", help="确认写入索引")
    unbind_lib.add_argument("--json", action="store_true", help="输出 JSON")

    search_lib = lsub.add_parser("search", help="在已构建的索引里搜索作品")
    search_lib.add_argument("query", nargs="+", help="搜索关键词（作品名 / 原名 / 文件名 / 字幕组等）")
    search_lib.add_argument("--category", choices=("all", "tv", "movie"), default="all", help="限定类别，默认全部")
    search_lib.add_argument("--json", action="store_true", help="输出 JSON")

    # ---------------------------------------------------------- 动漫仓库

    wh = sub.add_parser("warehouse", help="动漫仓库：以情报卡浏览已构建索引里的作品")
    wsub = wh.add_subparsers(dest="verb", metavar="<动作>")

    wlist = wsub.add_parser("list", help="列出仓库作品（可按类别筛选 / 关键词搜索）")
    wlist.add_argument("--category", choices=("all", "tv", "movie"), default="all", help="限定类别，默认全部")
    wlist.add_argument("--query", "-q", default="", help="关键词（作品名 / 原名 / 文件名 / 字幕组）")
    wlist.add_argument("--limit", type=int, default=0, help="最多列出 N 部作品（0 为全部）")
    wlist.add_argument("--json", action="store_true", help="输出 JSON")

    wshow = wsub.add_parser("show", help="查看某部作品的情报卡详情（标题 / 数据 / 元数据 / 封面）")
    wshow.add_argument("work", help="作品标题或作品 id")
    wshow.add_argument("--json", action="store_true", help="输出 JSON")

    whist = wsub.add_parser("history", help="查看观看历史（仓库顶部历史条）")
    whist.add_argument("--limit", type=int, default=20, help="最多列出 N 条，默认 20（0 为全部）")
    whist.add_argument("--json", action="store_true", help="输出 JSON")

    # ---------------------------------------------------------- 书签管理

    bmp = sub.add_parser("bookmarks", help="书签管理：列表 / 搜索 / 编辑 / 删除 / 跳转与分组、标签、标签分组管理")
    bsub = bmp.add_subparsers(dest="verb", metavar="<动作>")

    def _bm_filter_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--tag", default="", help="按标签筛选")
        p.add_argument("--group", default="", help="按书签分组筛选（填「未分组」只看未分组）")
        p.add_argument("--view", choices=("anime", "group"), default="anime",
                       help="anime 按动漫 → 季；group 按书签分组")
        p.add_argument("--limit", type=int, default=0, help="最多显示 N 条（0 为全部）")
        p.add_argument("--json", action="store_true", help="输出 JSON")

    def _bm_write_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--yes", action="store_true", help="确认写入（不给只预演）")
        p.add_argument("--json", action="store_true", help="输出 JSON")

    bm_list = bsub.add_parser("list", help="列出书签（按动漫 → 季或按书签分组）")
    bm_list.add_argument("--query", "-q", default="", help="关键词（动漫 / 季 / 集数 / 标签 / 分组 / 备注 / 时间点）")
    _bm_filter_args(bm_list)

    bm_search = bsub.add_parser("search", help="按关键词搜索书签（等价 list --query）")
    bm_search.add_argument("query", nargs="+", help="搜索关键词")
    _bm_filter_args(bm_search)

    bm_show = bsub.add_parser("show", help="查看单条书签详情")
    bm_show.add_argument("id", type=int, help="书签 id")
    bm_show.add_argument("--json", action="store_true", help="输出 JSON")

    bm_edit = bsub.add_parser("edit", help="编辑书签（标签 / 主标签 / 分组 / 备注 / 集数 / 时间点）")
    bm_edit.add_argument("id", type=int, help="书签 id")
    bm_edit.add_argument("--tags", default=None, help="新的标签列表，用逗号分隔（如「高燃战斗,名场面」）；第一个为主标签")
    bm_edit.add_argument("--primary-tag", dest="primary_tag", default=None, help="指定主标签（必须在最终标签中）")
    bm_edit.add_argument("--group", default=None, help="所属书签分组；填「未分组」或空串清空分组")
    bm_edit.add_argument("--note", default=None, help="说明备注；填空串清空")
    bm_edit.add_argument("--clear-note", action="store_true", help="清空说明备注")
    bm_edit.add_argument("--episode", default=None, help="集数文本（如「第01话」）")
    bm_edit.add_argument("--season", default=None, help="季文本（如「第1季」）")
    bm_edit.add_argument("--anime", default=None, help="动漫名称")
    bm_edit.add_argument("--time", default=None, help="时间点，MM:SS / HH:MM:SS / 秒数")
    _bm_write_args(bm_edit)

    bm_del = bsub.add_parser("delete", help="删除书签")
    bm_del.add_argument("id", type=int, help="书签 id")
    _bm_write_args(bm_del)

    bm_jump = bsub.add_parser("jump", help="输出某条书签的跳转目标（视频路径 + 时间点，不启动播放器）")
    bm_jump.add_argument("id", type=int, help="书签 id")
    bm_jump.add_argument("--json", action="store_true", help="输出 JSON")

    # -- 书签分组

    bm_groups = bsub.add_parser("groups", help="书签分组管理（列表 / 新建 / 重命名 / 删除）")
    bm_gsub = bm_groups.add_subparsers(dest="groups_action", metavar="<动作>")
    bm_glist = bm_gsub.add_parser("list", help="列出书签分组")
    bm_glist.add_argument("--json", action="store_true", help="输出 JSON")
    bm_gcreate = bm_gsub.add_parser("create", help="新建书签分组")
    bm_gcreate.add_argument("name", help="分组名称")
    _bm_write_args(bm_gcreate)
    bm_grename = bm_gsub.add_parser("rename", help="重命名书签分组")
    bm_grename.add_argument("old", help="原分组名称")
    bm_grename.add_argument("new", help="新分组名称")
    _bm_write_args(bm_grename)
    bm_gdelete = bm_gsub.add_parser("delete", help="删除书签分组（组内书签回到未分组）")
    bm_gdelete.add_argument("name", help="分组名称")
    _bm_write_args(bm_gdelete)

    # -- 标签

    bm_tags = bsub.add_parser("tags", help="标签管理（列表 / 新建 / 改色 / 改组 / 删除 / 恢复默认色）")
    bm_tsub = bm_tags.add_subparsers(dest="tags_action", metavar="<动作>")
    bm_tlist = bm_tsub.add_parser("list", help="列出全部标签（内置 + 自定义）")
    bm_tlist.add_argument("--json", action="store_true", help="输出 JSON")
    bm_tcreate = bm_tsub.add_parser("create", help="新建自定义标签")
    bm_tcreate.add_argument("name", help="标签名称（全局唯一）")
    bm_tcreate.add_argument("--color", required=True, help="颜色，如 #FF6B35")
    bm_tcreate.add_argument("--group", default="", help="标签分组（内置 / 自建 / 自定义）")
    _bm_write_args(bm_tcreate)
    bm_trecolor = bm_tsub.add_parser("recolor", help="修改标签颜色（内置标签写入配置覆盖）")
    bm_trecolor.add_argument("name", help="标签名称")
    bm_trecolor.add_argument("color", help="新颜色，如 #FF6B35")
    _bm_write_args(bm_trecolor)
    bm_tmove = bm_tsub.add_parser("move", help="把自定义标签移到指定标签分组")
    bm_tmove.add_argument("name", help="自定义标签名称")
    bm_tmove.add_argument("group", help="目标标签分组")
    _bm_write_args(bm_tmove)
    bm_tdelete = bm_tsub.add_parser("delete", help="删除自定义标签（未被书签使用）")
    bm_tdelete.add_argument("name", help="自定义标签名称")
    _bm_write_args(bm_tdelete)
    bm_treset = bm_tsub.add_parser("reset-colors", help="恢复默认标签颜色（可指定单个标签）")
    bm_treset.add_argument("name", nargs="?", default="", help="只恢复这个内置标签；省略则恢复全部")
    _bm_write_args(bm_treset)

    # -- 标签分组

    bm_tgroups = bsub.add_parser("tag-groups", help="标签分组管理（列表 / 新建 / 重命名 / 删除）")
    bm_tgsub = bm_tgroups.add_subparsers(dest="tag_groups_action", metavar="<动作>")
    bm_tglist = bm_tgsub.add_parser("list", help="列出标签分组")
    bm_tglist.add_argument("--json", action="store_true", help="输出 JSON")
    bm_tgcreate = bm_tgsub.add_parser("create", help="新建标签分组")
    bm_tgcreate.add_argument("name", help="分组名称")
    _bm_write_args(bm_tgcreate)
    bm_tgrename = bm_tgsub.add_parser("rename", help="重命名标签分组")
    bm_tgrename.add_argument("old", help="原分组名称")
    bm_tgrename.add_argument("new", help="新分组名称")
    _bm_write_args(bm_tgrename)
    bm_tgdelete = bm_tgsub.add_parser("delete", help="删除标签分组（组内标签回到「自定义」）")
    bm_tgdelete.add_argument("name", help="分组名称")
    _bm_write_args(bm_tgdelete)

    return parser


def _cmd_doctor(out: OutFn) -> int:
    cfg = config_mod.Config.load()
    checks: list[tuple[str, str, str]] = []

    checks.append(("Python", f"{sys.version.split()[0]}", f"{sys.executable}"))

    has_qt = importlib.util.find_spec("PySide6") is not None
    checks.append(
        ("PySide6", "已安装" if has_qt else "未安装",
         "可启动图形界面" if has_qt else "仅命令行可用，安装：pip install PySide6")
    )
    has_mm = has_qt and importlib.util.find_spec("PySide6.QtMultimedia") is not None
    checks.append(
        (
            "视频播放器",
            "可用" if has_mm else "未安装 QtMultimedia",
            "内置 MP4 / MKV 播放器与同名字幕叠加"
            if has_mm
            else "内置播放器会降级为提示页，其它工具不受影响",
        )
    )

    cfg_path = config_mod.config_path()
    source, _note = config_mod.config_source()
    label = {"env": "环境变量", "pointer": "指针文件", "default": "默认位置"}[source]
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        probe = cfg_path.parent / ".minxi_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        checks.append(("配置文件", f"可写（{label}）", str(cfg_path)))
    except OSError as exc:
        checks.append(("配置文件", "不可写", f"{cfg_path}：{exc}"))

    try:
        log_path = logfile.log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        checks.append(("运行日志", "可写", str(log_path)))
    except OSError as exc:
        checks.append(("运行日志", "不可写", str(exc)))

    stdout = sys.stdout
    if stdout is None:
        checks.append(
            ("控制台编码", "无控制台", "图形界面内置终端 / pythonw 启动，不经过系统控制台")
        )
    else:
        checks.append(
            (
                "控制台编码",
                getattr(stdout, "encoding", None) or "?",
                "非 UTF-8 时中文可能乱码",
            )
        )

    key = llm.resolve_key(cfg.llm_api_key)
    checks.append(
        (
            "大模型",
            "已配置" if key else "未配置",
            f"{cfg.llm_model} @ {cfg.llm_base_url}"
            if key
            else "设置环境变量 MINXI_LLM_API_KEY 后可用 --llm",
        )
    )

    engine = btclient.normalize_engine(cfg.anime_engine)
    if engine == btclient.ENGINE_BUILTIN:
        checks.append(
            (
                "BT下载",
                "内置下载器",
                f"纯标准库，监听端口 {cfg.bt_port}，最多 {cfg.bt_max_peers} 个节点，"
                f"失败自动重试 {cfg.bt_max_retries} 次",
            )
        )
    else:
        probe = btclient.probe_bitcomet(cfg.bitcomet_dir)
        checks.append(
            (
                "BT下载",
                "比特彗星可用" if probe.ok else "比特彗星不可用",
                probe.message if probe.message else "请在设置页填写 BitComet 程序目录",
            )
        )

    out(f"minxi {__version__}", "info")
    out("", "info")
    output.table(("检查项", "结果", "说明"), checks, out)
    return EXIT_OK


def _cmd_rename_scan(args: argparse.Namespace, out: OutFn) -> int:
    exts = fs.normalize_exts(args.ext)
    excludes = fs.normalize_excludes(args.exclude)

    result = fs.scan(args.path, recursive=args.recursive, exts=exts, excludes=excludes)

    if args.json:
        output.emit_json(
            {
                "root": str(result.root),
                "count": len(result.files),
                "files": [str(p) for p in result.files],
                "skipped": [{"path": str(p), "reason": r} for p, r in result.skipped],
            },
            out,
        )
        return EXIT_OK

    if not result.root.is_dir():
        out(f"目录不存在：{result.root}", "error")
        return EXIT_FAILED

    out(f"目录    {result.root}", "info")
    out(f"扩展名  {' '.join(exts)}", "info")
    out(f"排除词  {' '.join(excludes)}", "info")
    out("", "info")
    out(f"命中 {len(result.files)} 个，跳过 {len(result.skipped)} 个", "ok")

    if result.files:
        out("", "info")
        rows = [(str(i + 1).rjust(3), p.name) for i, p in enumerate(result.files)]
        output.table(("序号", "文件名"), rows, out)

    if result.skipped:
        out("", "info")
        out("跳过明细", "warn")
        rows = [(p.name, reason) for p, reason in result.skipped[:50]]
        output.table(("文件名", "原因"), rows, out)
        if len(result.skipped) > 50:
            out(f"... 其余 {len(result.skipped) - 50} 条省略", "warn")

    return EXIT_OK


def _clip(text: str, width: int = 44) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def _cmd_rename_match(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    # 不给 --ext 时用流水线的多格式默认值（ass / ssa / srt / vtt / ...），
    # 不要退回 fs.DEFAULT_EXTS——那会让 CLI 与界面扫到的字幕格式不一致。
    raw_exts = args.ext if args.ext is not None else pipeline.DEFAULT_SUB_EXTS
    sub_exts = fs.normalize_exts(raw_exts)
    video_exts = fs.normalize_exts(args.video_ext or cfg.video_exts)

    run = pipeline.scan_inputs(
        args.subs,
        args.video_dir,
        recursive=args.recursive,
        sub_exts=sub_exts,
        video_exts=video_exts,
    )

    if run.sub_missing:
        out(f"字幕目录不存在：{run.sub_root}", "error")
        return EXIT_FAILED
    if run.video_missing:
        out(f"视频目录不存在：{run.video_root}", "error")
        return EXIT_FAILED
    if not run.subs:
        out(f"字幕目录里没有 {', '.join(sub_exts)} 文件", "error")
        evidence = pipeline.subdir_evidence(run.sub_root, sub_exts)
        if evidence:
            out(f"{evidence}，加 -r 递归扫描", "warn")
        return EXIT_FAILED
    if not run.videos:
        out(f"视频目录里没有 {', '.join(video_exts)} 文件", "error")
        evidence = pipeline.subdir_evidence(run.video_root, video_exts)
        if evidence:
            out(f"{evidence}，加 -r 递归扫描", "warn")
        return EXIT_FAILED

    out(f"字幕 {len(run.subs)} 个 · 视频 {len(run.videos)} 个", "info")
    run = pipeline.pair(run, policy=args.policy)
    result = run.result
    out(f"规则配对成功 {run.paired} 条，待定 {run.pending} 条", "ok")

    if args.llm:
        llm_cfg = llm.LlmConfig(
            base_url=cfg.llm_base_url,
            model=cfg.llm_model,
            api_key=llm.resolve_key(cfg.llm_api_key),
            max_items=cfg.llm_max_items,
        )
        if not llm_cfg.ready:
            out("未配置 API Key。设置环境变量 MINXI_LLM_API_KEY，或写入配置文件 llm_api_key。", "error")
            return EXIT_FAILED

        out(
            f"请求 {llm_cfg.model} 仲裁 {run.pending} 条字幕 / "
            f"{len(result.unused_videos)} 个视频 ...",
            "info",
        )
        run = pipeline.pair(
            run,
            policy=args.policy,
            llm_cfg=llm_cfg,
            use_cache=not args.no_cache,
        )
        result = run.result

        if run.llm_status == "失败":
            out(f"大模型调用失败：{run.llm_detail}", "error")
            return EXIT_FAILED
        if run.llm_status == "无需调用":
            out("规则已全部配上，跳过模型仲裁", "ok")
        elif run.llm_status == "无候选":
            out("没有剩余视频可供大模型选择，待定项需要人工处理", "warn")
        else:
            out(
                f"大模型返回 {run.llm_added} 条配对"
                f"（{'命中缓存' if run.llm_status == '缓存' else '在线调用'}）",
                "ok" if run.llm_added else "warn",
            )

    rows = [
        (_clip(p.sub.path.name), _clip(p.target.name), p.reason)
        for p in result.pairs
    ]

    if args.json:
        output.emit_json(
            {
                "subs_root": str(run.sub_root),
                "video_root": str(run.video_root),
                "pairs": [
                    {
                        "sub": str(p.sub.path),
                        "video": str(p.video.path),
                        "target": str(p.target),
                        "reason": p.reason,
                        "score": p.score,
                        "by_llm": p.by_llm,
                    }
                    for p in result.pairs
                ],
                "unmatched": [{"path": str(p), "reason": r} for p, r in result.unmatched],
                "conflicts": result.conflicts,
            },
            out,
        )
    else:
        if rows:
            out("", "info")
            output.table(("字幕", "改成", "依据"), rows, out)

        if result.unmatched:
            out("", "info")
            out(f"未能配对 {len(result.unmatched)} 条", "warn")
            output.table(("字幕", "原因"), [(_clip(p.name), r) for p, r in result.unmatched], out)

        if result.unused_videos:
            out("", "info")
            out(f"未被使用的视频 {len(result.unused_videos)} 个", "warn")
            for info in result.unused_videos[:15]:
                out(f"  {_clip(info.path.name, 70)}", "info")
            if len(result.unused_videos) > 15:
                out(f"  ... 其余 {len(result.unused_videos) - 15} 个省略", "info")

        for conflict in result.conflicts:
            out(f"冲突：{conflict}", "error")

    if not args.apply:
        out("", "info")
        out("这是预演。确认无误后加 --apply --yes 执行。", "info")
        out("默认把字幕移动过去（原字幕目录不再保留）；要留下原件加 --keep-origin。", "info")
        return EXIT_OK if result.pairs else EXIT_FAILED

    if not args.yes:
        out("--apply 需要同时给 --yes 明确确认。", "error")
        return EXIT_USAGE
    if result.conflicts:
        out("存在冲突，拒绝执行。先处理上面的冲突项。", "error")
        return EXIT_FAILED

    mode = execute.MODE_COPY if args.keep_origin else execute.MODE_MOVE
    label = execute.MODE_LABELS[mode]
    pairs = [(p.sub.path, p.target) for p in result.pairs]
    problems = execute.precheck(pairs, mode)
    if problems:
        for problem in problems:
            out(problem, "error")
        return EXIT_FAILED

    out("", "info")
    out(f"开始执行（{label}模式）：{len(pairs)} 项", "info")
    result_exec = execute.apply(pairs, out, mode)
    if result_exec.state == "已完成":
        kept = "原字幕已保留" if mode == execute.MODE_COPY else "原字幕已移走"
        out(f"完成 {result_exec.done} 个文件（{label}，{kept}）。撤销：minxi rename undo", "ok")
        return EXIT_OK
    out(f"执行未完成：{result_exec.state}", "error")
    return EXIT_FAILED


def _cmd_undo(args: argparse.Namespace, out: OutFn) -> int:
    if args.id:
        target = next((j for j in journal_mod.list_journals(50) if j.id == args.id), None)
    else:
        target = journal_mod.latest_usable()

    if target is None:
        out("没有可撤销的执行记录", "warn")
        return EXIT_FAILED
    if target.state != "committed":
        out(f"该记录状态为 {target.state}，不执行撤销", "warn")
        return EXIT_FAILED

    out(f"撤销 {target.id}（{len(target.items)} 项，{execute.MODE_LABELS.get(getattr(target, 'mode', 'move'), '移动')}模式）", "info")
    result = execute.undo(target, out)
    if result.mode == execute.MODE_COPY:
        if result.errors:
            out(f"撤销部分失败：{result.state}", "error")
            return EXIT_FAILED
        out(result.state, "ok")
        return EXIT_OK
    if result.state == "已完成":
        out(f"已还原 {result.done} 个文件", "ok")
        return EXIT_OK
    out(f"撤销失败：{result.state}", "error")
    return EXIT_FAILED


def _cmd_split_scan(args: argparse.Namespace, out: OutFn) -> int:
    exts = fs.normalize_exts(args.ext or split.SUBTITLE_EXTS)
    result = split.scan(
        args.path,
        recursive=args.recursive,
        mode=args.mode,
        out_dir=args.out,
        exts=exts,
    )

    if args.json:
        output.emit_json(
            {
                "root": str(result.root),
                "out_root": str(result.out_root) if result.out_root else None,
                "plans": [
                    {
                        "source": str(plan.source),
                        "mode": plan.mode,
                        "ok": plan.ok,
                        "note": plan.note,
                        "error": plan.error,
                        "und": plan.und,
                        "groups": [
                            {
                                "lang": group.lang,
                                "count": group.count,
                                "chars": group.chars,
                                "styles": list(group.styles),
                                "target": str(group.target),
                                "badge": group.badge,
                                "duplicate": group.duplicate,
                                "conflict": group.conflict,
                            }
                            for group in plan.groups
                        ],
                    }
                    for plan in result.plans
                ],
            },
            out,
        )
        return EXIT_OK if result.plans else EXIT_FAILED

    if not result.root.is_dir():
        out(f"目录不存在：{result.root}", "error")
        return EXIT_FAILED

    out(f"目录    {result.root}", "info")
    out(f"切分    {split.MODE_LABELS.get(args.mode, args.mode)}", "info")
    out(f"扩展名  {' '.join(exts)}", "info")
    if result.out_root:
        out(f"输出到  {result.out_root}", "info")
    out("", "info")

    if not result.plans:
        out("没有找到可拆分的字幕文件。", "warn")
        return EXIT_FAILED

    rows = []
    for plan in result.plans:
        if plan.ok:
            detail = " ".join(
                f"{lang.label(g.lang)}:{g.count}" + ("*" if g.duplicate else "")
                for g in plan.groups
            )
            rows.append((_clip(plan.source.name), split.MODE_LABELS[plan.mode],
                         detail, str(plan.files)))
        else:
            rows.append((_clip(plan.source.name),
                         split.MODE_LABELS.get(plan.mode, plan.mode),
                         _clip(plan.summary(), 46), "0"))
    out("", "info")
    output.table(("文件", "方式", "语言分布", "产出"), rows, out)

    out("", "info")
    if any(g.duplicate for plan in result.plans for g in plan.groups):
        out("＊ 同一集、同一语言的两份源文件内容一致，只写一份", "info")
    out(result.summary(), "ok" if result.ready else "warn")
    # 「扩展名不符」是视频、封面之类的正常排除，不值得逐条念
    noise = ("扩展名不符", "隐藏文件")
    noted = [(p, r) for p, r in result.skipped if r not in noise]
    for path, reason in noted[:10]:
        out(f"跳过 {path.name}：{reason}", "info")
    out("", "info")
    out("这是预演。确认无误后：minxi split run <目录> --yes", "info")
    return EXIT_OK if result.ready else EXIT_FAILED


def _cmd_split_run(args: argparse.Namespace, out: OutFn) -> int:
    exts = fs.normalize_exts(args.ext or split.SUBTITLE_EXTS)
    result = split.scan(
        args.path,
        recursive=args.recursive,
        mode=args.mode,
        out_dir=args.out,
        exts=exts,
    )

    if not result.root.is_dir():
        out(f"目录不存在：{result.root}", "error")
        return EXIT_FAILED
    if not result.ready:
        out(result.summary(), "warn")
        for plan in result.plans:
            out(f"  {plan.source.name}：{plan.summary()}", "info")
        return EXIT_FAILED

    langs = None
    if args.langs:
        langs = {token.strip().lower() for token in args.langs.split(",") if token.strip()}

    if not args.yes:
        out(f"{len(result.ready)} 个文件会产生 {result.outputs} 份输出：", "info")
        for plan in result.ready:
            for group in plan.groups:
                if langs and group.lang not in langs:
                    continue
                out(f"  {group.target.name}  ←  {lang_name(group.lang)} {group.count} 条", "info")
        out("", "info")
        out("这是预演。确认无误后加 --yes 执行。", "info")
        return EXIT_OK

    written = split.apply(
        result,
        out,
        overwrite=args.overwrite,
        strip_fonts=args.strip_fonts,
        langs=langs,
    )

    if args.json:
        output.emit_json(
            {
                "written": [str(path) for path in written.written],
                "skipped": [{"path": str(p), "reason": r} for p, r in written.skipped],
                "failed": [{"path": str(p), "reason": r} for p, r in written.failed],
            },
            out,
        )
    out("", "info")
    out(
        f"{written.state}：写入 {len(written.written)} 份，跳过 {len(written.skipped)} 份，"
        f"失败 {len(written.failed)} 份",
        "ok" if written.written and not written.failed else "warn",
    )
    if written.failed:
        return EXIT_FAILED
    return EXIT_OK if written.written else EXIT_FAILED


def _cmd_subcheck_scan(args: argparse.Namespace, out: OutFn) -> int:
    video_exts = fs.normalize_exts(args.ext or subcheck.VIDEO_EXTS)
    sub_exts = fs.normalize_exts(args.sub_ext or subcheck.EXTERNAL_EXTS)

    report = subcheck.scan(
        args.path,
        recursive=args.recursive,
        video_exts=video_exts,
        sub_exts=sub_exts,
        check_embedded=not args.no_embedded,
        check_external=not args.no_external,
    )

    if args.json:
        output.emit_json(
            {
                "root": str(report.root),
                "video_exts": list(report.video_exts),
                "recursive": report.recursive,
                "embedded_checked": report.embedded_checked,
                "external_checked": report.external_checked,
                "summary": {
                    "groups": len(report.groups),
                    "videos": report.total,
                    "with_subtitle": report.with_subtitle,
                    "without_subtitle": len(report.without_subtitle),
                    "embedded": report.embedded_count,
                    "external": report.external_count,
                    "loose": report.loose_count,
                },
                "groups": [
                    {
                        "title": group.title,
                        "parent": str(group.parent),
                        "episodes": [
                            {
                                "video": str(entry.video),
                                "episode": entry.parsed.episode,
                                "season": entry.parsed.season,
                                "kind": entry.parsed.kind,
                                "episode_label": entry.episode_label,
                                "status": entry.status,
                                "ok": entry.ok,
                                "embedded": [
                                    {
                                        "number": track.number,
                                        "codec": track.codec,
                                        "format": track.codec_label,
                                        "language": track.language,
                                        "lang_label": track.lang_label,
                                        "name": track.name,
                                        "forced": track.forced,
                                    }
                                    for track in entry.embedded
                                ],
                                "external": [str(sub.path) for sub in entry.external],
                                "loose": [str(sub.path) for sub in entry.loose],
                                "error": entry.info.error if entry.info else "",
                            }
                            for entry in group.episodes
                        ],
                    }
                    for group in report.groups
                ],
                "skipped": [{"path": str(p), "reason": r} for p, r in report.skipped],
            },
            out,
        )
        return EXIT_OK if report.total else EXIT_FAILED

    if report.missing_root:
        out(f"目录不存在：{report.root}", "error")
        return EXIT_FAILED

    out(f"目录    {report.root}", "info")
    out(f"视频    {' '.join(video_exts)}{'' if report.recursive else '（不含子目录）'}", "info")
    checked = []
    if report.embedded_checked:
        checked.append("内嵌")
    if report.external_checked:
        checked.append("外挂")
    out(f"检查    {' + '.join(checked) if checked else '未检查任何来源'}", "info")
    out("", "info")

    if not report.total:
        out(f"目录里没有 {', '.join(video_exts)} 文件", "error")
        evidence = pipeline.subdir_evidence(report.root, video_exts)
        if evidence:
            out(f"{evidence}，加 -r 递归扫描", "warn")
        return EXIT_FAILED

    for group in report.groups:
        out(f"■ {group.header_text()}", "warn" if group.missing else "ok")
        out(f"  {group.parent}", "info")
        rows = [
            (
                entry.episode_label,
                _clip(entry.video.name, 56),
                entry.embedded_text,
                entry.external_text,
                entry.status,
            )
            for entry in group.episodes
        ]
        output.table(("集号", "视频文件", "内嵌字幕", "外挂字幕", "结论"), rows, out)
        out("", "info")

    out(report.summary(), "ok" if not report.without_subtitle else "warn")

    for entry in report.without_subtitle[:10]:
        detail = entry.info.error if entry.info is not None and entry.info.error else entry.status
        out(f"  无字幕：{entry.episode_label} {_clip(entry.video.name, 60)}（{detail}）", "warn")
    if len(report.without_subtitle) > 10:
        out(f"  ... 其余 {len(report.without_subtitle) - 10} 个见上表", "info")

    if args.csv:
        try:
            target = subcheck.write_csv(report, args.csv)
        except OSError as exc:
            out(f"CSV 写入失败：{exc}", "error")
            return EXIT_FAILED
        out(f"CSV 已写入 {target}", "ok")

    return EXIT_OK


def _sources_of(raw: str) -> tuple[str, ...]:
    """``all`` 或 ``assrt,dmhy`` → 来源元组的写法。"""
    text = (raw or "").strip().lower()
    if not text or text == "all":
        return subsearch.PROVIDER_KEYS
    return tuple(token.strip() for token in text.split(",") if token.strip())


def _cmd_subcheck_search(args: argparse.Namespace, out: OutFn) -> int:
    try:
        reports = subsearch.search(
            args.query, sources=_sources_of(args.source), limit=args.limit
        )
    except subsearch.SearchError as exc:
        out(str(exc), "error")
        return EXIT_FAILED

    hits = [hit for report in reports for hit in report.hits]

    if args.json:
        output.emit_json(
            {
                "query": args.query,
                "reports": [
                    {
                        "provider": report.provider,
                        "error": report.error,
                        "hits": [
                            {
                                "provider": hit.provider,
                                "title": hit.title,
                                "page": hit.page,
                                "download": hit.download,
                                "magnet": hit.magnet,
                                "langs": hit.langs,
                                "format": hit.fmt,
                                "date": hit.date,
                                "publisher": hit.publisher,
                                "note": hit.note,
                                "downloads": hit.downloads,
                            }
                            for hit in report.hits
                        ],
                    }
                    for report in reports
                ],
            },
            out,
        )
        return EXIT_OK if hits else EXIT_FAILED

    out(f"关键词  {args.query}", "info")
    out("", "info")
    # 序号跨来源连续编：grab --index N 取的就是这张表里的第 N 条
    offset = 0
    for report in reports:
        out(f"■ {report.summary()}", "info" if report.ok else "error")
        if report.error or not report.hits:
            continue
        rows = [
            (
                str(offset + index + 1),
                _clip(hit.title, 62),
                _clip(hit.detail_text, 34),
                hit.date,
                f"{hit.downloads}" if hit.downloads else "",
            )
            for index, hit in enumerate(report.hits)
        ]
        offset += len(report.hits)
        output.table(("序号", "标题", "说明", "日期", "下载"), rows, out)
        out("", "info")

    if not hits:
        out("没有搜到结果。换个关键词试试：优先用中文名，实在没有再用日文原名。", "warn")
        return EXIT_FAILED

    out(
        "取第 N 条：minxi subcheck grab \"关键词\" --index N "
        "--video-dir <视频目录> --yes",
        "info",
    )
    return EXIT_OK


def _cmd_subcheck_grab(args: argparse.Namespace, out: OutFn) -> int:
    try:
        reports = subsearch.search(
            args.query, sources=_sources_of(args.source), limit=max(30, args.index)
        )
    except subsearch.SearchError as exc:
        out(str(exc), "error")
        return EXIT_FAILED

    hits = [hit for report in reports for hit in report.hits]
    if not hits:
        for report in reports:
            if report.error:
                out(f"{report.label}：{report.error}", "warn")
        out("没有搜到结果，无法下载。", "error")
        return EXIT_FAILED
    if not 1 <= args.index <= len(hits):
        out(f"--index 超出范围（1~{len(hits)}）", "error")
        return EXIT_USAGE

    hit = hits[args.index - 1]
    out(f"选中  {hit.provider_label} · {hit.title}", "info")
    if hit.detail_text:
        out(f"      {hit.detail_text}", "info")

    videos: list = []
    if args.video_dir:
        video_exts = fs.normalize_exts(args.video_ext or subcheck.VIDEO_EXTS)
        scan_result = fs.scan(
            args.video_dir, recursive=args.recursive, exts=video_exts, excludes=()
        )
        if not scan_result.root.is_dir():
            out(f"视频目录不存在：{scan_result.root}", "error")
            return EXIT_FAILED
        videos = scan_result.files
        out(f"将匹配 {len(videos)} 个视频（{scan_result.root}）", "info")

    if not args.yes:
        out("", "info")
        if getattr(args, "ai", False):
            out("配对方式：AI 高置信配对 + 独立复核 + 本地校验（不靠集号规则配对）", "info")
        out("这是预演：确认后加 --yes 才会下载并写盘。", "info")
        return EXIT_OK

    ai_cfg = None
    if getattr(args, "ai", False):
        cfg = config_mod.Config.load()
        ai_cfg = _library_llm_config(cfg)
        if not ai_cfg.ready:
            out(
                "尚未配置 AI 服务，请先到「设置 → 在线 AI 服务」填写接口地址、模型与 API Key。",
                "error",
            )
            return EXIT_FAILED

    cache = Path(args.out).expanduser() if args.out else subsearch.cache_dir(config_mod.app_dir())
    try:
        result = subsearch.grab(
            hit,
            dest_dir=cache,
            videos=videos,
            overwrite=args.overwrite,
            prefer_set=args.sub_set or None,
            ai_cfg=ai_cfg,
            work_title=args.query,
        )
    except subsearch.SearchError as exc:
        out(f"下载失败：{exc}", "error")
        return EXIT_FAILED

    if args.json:
        output.emit_json(
            {
                "hit": {"provider": hit.provider, "title": hit.title, "page": hit.page},
                "saved": str(result.saved) if result.saved else None,
                "files": [str(path) for path in result.files],
                "placed": [
                    {"source": str(src), "target": str(dst)} for src, dst in result.placed
                ],
                "skipped": [
                    {"path": str(path), "reason": reason} for path, reason in result.skipped
                ],
                "note": result.note,
                "set": result.chosen,
                "sets": [{"name": s.label, "files": len(s.files)} for s in result.sets],
                "ai": result.ai,
                "ai_cached": result.ai_cached,
                "error": result.error,
                "torrent": (
                    {
                        "name": result.meta.name,
                        "files": len(result.meta.files),
                        "subtitles": len(result.meta.subtitle_files()),
                        "size": result.meta.size_text,
                    }
                    if result.meta is not None
                    else None
                ),
            },
            out,
        )
    out("", "info")
    if result.error:
        out(result.error, "error")
        return EXIT_FAILED
    out(result.summary(), "ok" if result.ok else "warn")
    if len(result.sets) > 1:
        # 包里几套字幕都列出来：--set 后面填的就是这里的名字
        out("", "info")
        out(f"压缩包里 {len(result.sets)} 套字幕，这次用「{result.chosen}」：", "info")
        for subset in result.sets:
            mark = "*" if subset.label == result.chosen else " "
            out(f" {mark} {subset.label}：{len(subset.files)} 个文件", "info")
        out("   想换一套：加 --set 雪飘 重跑（压缩包已缓存，不会重复下载）", "info")
    for source, target in result.placed:
        out(f"  {source.name} → {target}", "ok")
    for path, reason in result.skipped[:10]:
        out(f"  跳过 {path.name}：{reason}", "info")
    if len(result.skipped) > 10:
        out(f"  ... 其余 {len(result.skipped) - 10} 个省略", "info")

    if result.meta is not None:
        out("", "info")
        out(result.meta.describe(), "info")
        out(result.saved.as_uri() if result.saved else "", "info")
        out("种子已保存，可用 BT 客户端打开：只勾选字幕文件即可。", "info")

    return EXIT_OK if result.ok else EXIT_FAILED


def _ainame_json(plan: airename.Plan) -> dict:
    return {
        "need": plan.need,
        "engine": plan.engine,
        "rules": [{"old": r.old, "new": r.new} for r in plan.rules],
        "cached": plan.cached,
        "error": plan.error,
        "state": plan.state,
        "journal": plan.journal_id,
        "items": [
            {
                "source": str(p.source),
                "target": str(p.target),
                "new_name": p.new_name,
                "status": p.status,
                "reason": p.reason,
                "detail": p.detail,
            }
            for p in plan.proposals
        ],
    }


def _cmd_ainame(args: argparse.Namespace, out: OutFn, *, apply: bool) -> int:
    cfg = config_mod.Config.load()
    llm_cfg = llm.LlmConfig(
        base_url=cfg.llm_base_url,
        model=cfg.llm_model,
        api_key=llm.resolve_key(cfg.llm_api_key),
        max_items=cfg.llm_max_items,
    )

    exts = None
    if args.ext is not None:
        exts = [
            airename.normalize_ext(part) for part in args.ext.split(",") if part.strip()
        ]
    files = airename.expand(args.paths, recursive=not args.no_recursive, exts=exts)
    need = " ".join(args.need.split())
    if not files:
        out("没有找到可改名的文件（隐藏文件不计入，检查一下 --ext）。", "error")
        return EXIT_FAILED
    if len(need) > airename.MAX_NEED_LEN:
        out(f"需求最多 {airename.MAX_NEED_LEN} 字。", "error")
        return EXIT_USAGE
    # 纯替换需求在本地就能算，没配模型也照样预演
    local_rules = airename.parse_replace_rules(need)
    if not llm_cfg.ready and not local_rules:
        out("未配置在线 AI 服务：先在设置里填地址 / 模型 / API Key，或设 MINXI_LLM_API_KEY。", "error")
        return EXIT_FAILED

    engine = "字面替换（本地）" if local_rules else f"模型 {llm_cfg.model}"
    out(f"文件 {len(files)} 个 · 需求「{need}」 · {engine}", "info")
    types = airename.scan_types(files)
    if types:
        out(
            "类型："
            + "、".join(f"{airename.ext_label(ext)} {count}" for ext, count in types),
            "info",
        )
    plan = airename.analyze(
        files, need, llm_cfg, on_event=out, use_cache=not args.no_cache
    )
    if not plan.proposals:
        out(plan.error or "没有可改名的文件", "error")
        return EXIT_FAILED

    if plan.error and not plan.state:
        out(plan.error, "error")

    rows = [
        (
            _clip(p.source.name, 46),
            _clip(p.new_name, 46),
            p.status,
            _clip(p.reason or p.detail, 30),
        )
        for p in plan.proposals
    ]
    if not args.json:
        out("", "info")
        output.table(("旧名称", "新名称", "状态", "说明"), rows, out)

    if apply and args.yes and plan.ready:
        out("", "info")
        plan = airename.apply(plan, out)

    if args.json:
        output.emit_json(_ainame_json(plan), out)
        if plan.error and apply and not plan.state:
            return EXIT_FAILED
        return EXIT_OK if (plan.state == "已完成" or plan.ready or not apply) else EXIT_FAILED

    out("", "info")
    out(plan.summary(), "ok" if plan.ready or plan.state == "已完成" else "warn")

    if not apply:
        out("这是预演。确认无误后：minxi ainame run <路径…> --need \"…\" --yes", "info")
        return EXIT_OK if plan.ready else EXIT_FAILED
    if not args.yes:
        out(f"共 {len(plan.ready)} 条待执行：确认后加 --yes 才会改名。", "info")
        return EXIT_OK
    if plan.state == "已完成":
        out(f"完成 {plan.count(airename.STATUS_DONE)} 个文件；撤销：minxi rename undo", "ok")
        return EXIT_OK
    out(f"执行未完成：{plan.error or plan.state}", "error")
    return EXIT_FAILED


def _cmd_subextract(args: argparse.Namespace, out: OutFn) -> int:
    """递归提取目录下 .mkv 的全部内嵌字幕；输出逐条成功 / 跳过 / 失败与汇总日志。"""
    report = subextract.extract_dir(args.path)
    if args.json:
        output.emit_json(report.to_dict(), out)
    else:
        for text, level in subextract.log_entries(report):
            out(text, level)
    if not report.ok or report.failed or not report.files:
        return EXIT_FAILED
    return EXIT_OK


def lang_name(code: str) -> str:
    return lang.label(code)


# ------------------------------------------------------------------ 动漫番剧搜索下载


def _anime_sources(raw: str) -> tuple[str, ...]:
    text = (raw or "").strip().lower()
    if not text or text == "all":
        return btsearch.PROVIDER_KEYS
    return tuple(token.strip() for token in text.split(",") if token.strip())


def _anime_engine(args_engine: str | None, cfg: config_mod.Config) -> str:
    return btclient.normalize_engine(args_engine or cfg.anime_engine)


def _anime_save_dir(args_save: str, cfg: config_mod.Config) -> Path:
    return btclient.resolve_save_dir(args_save or cfg.anime_save_dir)


def _release_json(release: btsearch.Release) -> dict:
    return {
        "provider": release.provider,
        "title": release.title,
        "page": release.page,
        "torrent": release.torrent,
        "magnet": release.magnet,
        "size": release.size_text,
        "date": release.date,
        "category": release.category,
        "publisher": release.publisher,
        "seeders": release.seeders,
        "leechers": release.leechers,
        "downloads": release.downloads,
        "source": release.source_text,
    }


def _cmd_anime_search(args: argparse.Namespace, out: OutFn) -> int:
    query = " ".join(args.query).strip()
    reports = btsearch.search(
        query, sources=_anime_sources(args.source), limit=max(1, args.limit)
    )
    hits = [hit for report in reports for hit in report.releases]

    if args.json:
        output.emit_json(
            {
                "query": query,
                "reports": [
                    {
                        "provider": report.provider,
                        "label": report.label,
                        "error": report.error,
                        "releases": [_release_json(item) for item in report.releases],
                    }
                    for report in reports
                ],
            },
            out,
        )
        return EXIT_OK if hits else EXIT_FAILED

    out(f"关键词  {query}", "info")
    out("", "info")
    offset = 0
    for report in reports:
        out(f"■ {report.summary()}", "info" if report.ok else "error")
        if report.error or not report.releases:
            continue
        rows = []
        for index, release in enumerate(report.releases):
            seeders = str(release.seeders) if release.seeders >= 0 else "—"
            rows.append(
                (
                    str(offset + index + 1),
                    _clip(release.title, 58),
                    release.size_text,
                    release.date,
                    seeders,
                    release.source_text,
                )
            )
        offset += len(report.releases)
        output.table(("序号", "标题", "大小", "日期", "做种", "下载"), rows, out)
        out("", "info")

    if not hits:
        out("没有搜到结果。换关键词试试：中文名优先；Nyaa 用原名 / 罗马音更准。", "warn")
        return EXIT_FAILED

    out(f'取第 N 条并下载：minxi anime get "{query}" --index N --yes', "info")
    return EXIT_OK


def _cli_progress(stats: bt.BtStats) -> None:
    """命令行进度：状态变化立刻打，下载中每 2 秒一行。"""
    state = stats.state
    now = time.monotonic()
    last_state = _cli_progress.__dict__.get("state")
    last_time = _cli_progress.__dict__.get("time", 0.0)
    if state != last_state:
        _cli_progress.__dict__["state"] = state
        _cli_progress.__dict__["time"] = now
        if state in (
            bt.ST_VERIFYING,
            bt.ST_CONNECTING,
            bt.ST_PAUSED,
            bt.ST_CANCELLED,
            bt.ST_FAILED,
            bt.ST_COMPLETED,
        ):
            _console_out(f"[{stats.state_label}] {stats.message}")
        return
    if state == bt.ST_DOWNLOADING and now - last_time >= 2.0:
        _cli_progress.__dict__["time"] = now
        _console_out(
            f"  {stats.percent:5.1f}%  {bt.format_size(stats.downloaded)} / {bt.format_size(stats.total)}"
            f"  {bt.format_speed(stats.speed)}  节点 {stats.peers}  剩余 {bt.format_eta(stats.eta)}"
        )


def _run_builtin_cli(
    torrent_bytes: bytes,
    *,
    title: str,
    save_dir: Path,
    cfg: config_mod.Config,
    timeout: float,
    out: OutFn,
) -> tuple[bool, dict]:
    try:
        detail = torrent_mod.parse_detail(torrent_bytes)
    except torrent_mod.TorrentError as exc:
        out(f"种子解析失败：{exc}", "error")
        return False, {"ok": False, "error": str(exc)}

    out(f"任务    {title or detail.name}", "info")
    out(f"大小    {detail.size_text} · {detail.piece_count} 块 · 端口 {cfg.bt_port}", "info")
    out(f"保存到  {bt.target_dir(detail, save_dir)}", "info")
    out("", "info")

    task_name = title or detail.name
    max_retries = max(0, int(getattr(cfg, "bt_max_retries", 2)))
    retry_base = max(0.0, float(getattr(cfg, "bt_retry_delay", 5)))
    attempts = 0
    while True:
        _cli_progress.__dict__["state"] = None
        stats = bt.BtDownloader(
            detail,
            save_dir,
            port=cfg.bt_port,
            max_peers=cfg.bt_max_peers,
            on_update=_cli_progress,
            idle_timeout=timeout if timeout and timeout > 0 else None,
        ).run()
        _cli_progress.__dict__["state"] = None

        payload = {
            "ok": stats.state == bt.ST_COMPLETED,
            "state": stats.state,
            "state_label": stats.state_label,
            "name": stats.name,
            "info_hash": stats.info_hash,
            "total": stats.total,
            "downloaded": stats.downloaded,
            "percent": round(stats.percent, 1),
            "save_dir": stats.save_dir,
            "output_dir": stats.output_dir,
            "error": stats.error,
            "message": stats.message,
            "retries": attempts,
        }
        if stats.state == bt.ST_COMPLETED:
            out(f"下载完成：{stats.name}（{bt.format_size(stats.total)}）→ {stats.output_dir}", "ok")
            return True, payload
        if stats.state == bt.ST_PAUSED:
            out("已暂停：已校验的分片已保留，下次重新运行时会先校验再续传。", "warn")
            return False, payload
        if stats.state == bt.ST_CANCELLED:
            out("已取消。", "warn")
            return False, payload

        error = stats.error or stats.message or "未知错误"
        if attempts < max_retries and not bt.is_permanent_failure(error):
            attempts += 1
            wait = retry_base * attempts
            when = f"{wait:.0f} 秒后" if wait >= 1 else "马上"
            out(
                f"下载失败：{error}；{when}自动重试（第 {attempts}/{max_retries} 次）",
                "warn",
            )
            if wait > 0:
                time.sleep(wait)
            continue

        suffix = f"（已自动重试 {attempts} 次）" if attempts else ""
        out(f"下载失败：{error}{suffix}", "error")
        if bool(getattr(cfg, "bt_notify", True)):
            out(
                f"【提醒】下载没有完成：{task_name}。\n"
                "可以在界面「动漫番剧搜索下载」页选中该任务点「继续」重试，或重新运行本命令。",
                "error",
            )
        return False, payload


def _download_release_cli(
    release: btsearch.Release,
    *,
    cfg: config_mod.Config,
    save_dir: Path,
    engine: str,
    timeout: float,
    out: OutFn,
) -> tuple[bool, dict]:
    if engine == btclient.ENGINE_BITCOMET:
        try:
            target, resolved = btclient.prepare_target(release, config_mod.app_dir())
            save_dir.mkdir(parents=True, exist_ok=True)
            exe = btclient.launch_bitcomet(cfg.bitcomet_dir, target)
        except (btsearch.SearchError, torrent_mod.TorrentError, btclient.ClientError, OSError) as exc:
            out(f"交给比特彗星失败：{exc}", "error")
            return False, {"ok": False, "engine": engine, "error": str(exc)}
        shown = target if not target.lower().startswith("magnet:") else "磁力链接"
        out(f"已交给比特彗星（{exe.name}）：{shown}", "ok")
        out(f"下载目录由 BitComet 自己的设置决定；这里记录的保存目录：{save_dir}", "info")
        return True, {
            "ok": True,
            "engine": engine,
            "target": target,
            "exe": str(exe),
            "save_dir": str(save_dir),
            "title": resolved.title,
        }

    try:
        resolved, data = btsearch.fetch_torrent(release)
    except btsearch.SearchError as exc:
        out(f"获取种子失败：{exc}", "error")
        return False, {"ok": False, "engine": engine, "error": str(exc)}
    out(f"选中    {resolved.provider_name} · {resolved.title}", "info")
    return _run_builtin_cli(
        data,
        title=resolved.title,
        save_dir=save_dir,
        cfg=cfg,
        timeout=timeout,
        out=out,
    )


def _cmd_anime_get(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    query = " ".join(args.query).strip()
    engine = _anime_engine(args.engine, cfg)
    save_dir = _anime_save_dir(args.save, cfg)

    reports = btsearch.search(
        query, sources=_anime_sources(args.source), limit=max(20, args.index)
    )
    hits = [hit for report in reports for hit in report.releases]
    if not hits:
        for report in reports:
            if report.error:
                out(f"{report.label}：{report.error}", "warn")
        out("没有搜到结果，无法下载。", "error")
        return EXIT_FAILED
    if not 1 <= args.index <= len(hits):
        out(f"--index 超出范围（1~{len(hits)}）", "error")
        return EXIT_USAGE

    release = hits[args.index - 1]
    if args.json and not args.yes:
        output.emit_json(
            {
                "preview": True,
                "engine": engine,
                "save_dir": str(save_dir),
                "release": _release_json(release),
            },
            out,
        )
        return EXIT_OK

    out(f"选中    {release.provider_name} · {release.title}", "info")
    out(f"大小    {release.size_text} · {release.date or '日期未知'} · {release.source_text}", "info")
    out(f"方式    {btclient.engine_label(engine)}", "info")
    out(f"保存到  {save_dir}", "info")

    if not args.yes:
        out("", "info")
        out("这是预演：确认后加 --yes 才会下载。", "info")
        return EXIT_OK

    ok, payload = _download_release_cli(
        release, cfg=cfg, save_dir=save_dir, engine=engine, timeout=args.timeout, out=out
    )
    if args.json:
        output.emit_json({**payload, "release": _release_json(release)}, out)
    return EXIT_OK if ok else EXIT_FAILED


def _cmd_anime_add(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    engine = _anime_engine(args.engine, cfg)
    save_dir = _anime_save_dir(args.save, cfg)
    target = args.target.strip()
    lowered = target.lower()
    out(f"方式    {btclient.engine_label(engine)}", "info")
    out(f"保存到  {save_dir}", "info")

    if lowered.startswith("magnet:"):
        if engine != btclient.ENGINE_BITCOMET:
            out(
                "这是磁力链接：内置下载器需要 .torrent 种子文件，无法直接处理磁力。"
                "可以在设置里把下载方式改成比特彗星，或用 --engine bitcomet 重试。",
                "error",
            )
            return EXIT_FAILED
        if not args.yes:
            out("这是预演：确认后加 --yes 才会交给比特彗星。", "info")
            return EXIT_OK
        try:
            save_dir.mkdir(parents=True, exist_ok=True)
            exe = btclient.launch_bitcomet(cfg.bitcomet_dir, target)
        except (btclient.ClientError, OSError) as exc:
            out(f"交给比特彗星失败：{exc}", "error")
            return EXIT_FAILED
        out(f"已交给比特彗星（{exe.name}）：磁力链接", "ok")
        if args.json:
            output.emit_json({"ok": True, "engine": engine, "target": target, "exe": str(exe)}, out)
        return EXIT_OK

    if lowered.startswith(("http://", "https://")):
        if not args.yes:
            out("这是预演：确认后加 --yes 才会下载种子并开始。", "info")
            return EXIT_OK
        try:
            data = subsearch._http_get(target, timeout=30)
        except subsearch.SearchError as exc:
            out(f"下载种子失败：{exc}", "error")
            return EXIT_FAILED
    else:
        path = Path(target).expanduser()
        if not path.is_file():
            out(f"找不到种子文件：{path}", "error")
            return EXIT_FAILED
        if not args.yes:
            if engine == btclient.ENGINE_BUILTIN:
                try:
                    detail = torrent_mod.read_detail(path)
                    out(f"种子    {detail.name} · {detail.size_text} · {detail.piece_count} 块", "info")
                except torrent_mod.TorrentError as exc:
                    out(f"种子解析失败：{exc}", "error")
                    return EXIT_FAILED
            out("", "info")
            out("这是预演：确认后加 --yes 才会开始。", "info")
            return EXIT_OK
        if engine == btclient.ENGINE_BITCOMET:
            try:
                save_dir.mkdir(parents=True, exist_ok=True)
                exe = btclient.launch_bitcomet(cfg.bitcomet_dir, path.resolve())
            except (btclient.ClientError, OSError) as exc:
                out(f"交给比特彗星失败：{exc}", "error")
                return EXIT_FAILED
            out(f"已交给比特彗星（{exe.name}）：{path.name}", "ok")
            if args.json:
                output.emit_json(
                    {"ok": True, "engine": engine, "target": str(path.resolve()), "exe": str(exe)},
                    out,
                )
            return EXIT_OK
        try:
            data = path.read_bytes()
        except OSError as exc:
            out(f"读取种子失败：{exc}", "error")
            return EXIT_FAILED

    if engine == btclient.ENGINE_BITCOMET:
        try:
            cached = btclient.cache_torrent_bytes(data, config_mod.app_dir())
            save_dir.mkdir(parents=True, exist_ok=True)
            exe = btclient.launch_bitcomet(cfg.bitcomet_dir, cached)
        except (torrent_mod.TorrentError, btclient.ClientError, OSError) as exc:
            out(f"交给比特彗星失败：{exc}", "error")
            return EXIT_FAILED
        out(f"已交给比特彗星（{exe.name}）：{cached.name}", "ok")
        if args.json:
            output.emit_json({"ok": True, "engine": engine, "target": str(cached), "exe": str(exe)}, out)
        return EXIT_OK

    ok, payload = _run_builtin_cli(
        data,
        title=args.title,
        save_dir=save_dir,
        cfg=cfg,
        timeout=args.timeout,
        out=out,
    )
    if args.json:
        output.emit_json(payload, out)
    return EXIT_OK if ok else EXIT_FAILED



# ------------------------------------------------------------------ 动漫管理


def _library_roots(args: argparse.Namespace, cfg: config_mod.Config) -> tuple[str, str]:
    tv = getattr(args, "tv", None)
    movie = getattr(args, "movie", None)
    return (
        tv if tv is not None else cfg.library_tv_root,
        movie if movie is not None else cfg.library_movie_root,
    )


def _library_compact_scan(scan_result: dict) -> dict:
    stats = scan_result.get("summary", {})
    return {
        "scanned_at": scan_result.get("scanned_at", ""),
        "roots": scan_result.get("roots", {}),
        "summary": stats,
        "problems": scan_result.get("problems", []),
        "works": [
            {
                "id": work.get("id"),
                "category": work.get("category"),
                "title": work.get("title"),
                "path": work.get("path"),
                "files": len(work.get("files", [])),
                "size": sum(int(item.get("size", 0)) for item in work.get("files", [])),
                "empty_dirs": len(work.get("empty_dirs", [])),
            }
            for work in scan_result.get("works", [])
        ],
    }


def _cmd_library_scan(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    tv, movie = _library_roots(args, cfg)
    scan_result = library_mod.scan(tv, movie, log=lambda m: out(m, "info"))
    if args.json:
        output.emit_json(_library_compact_scan(scan_result), out)
        return EXIT_OK if scan_result.get("works") else EXIT_FAILED

    out(f"番剧根目录    {tv or '（未配置）'}", "info")
    out(f"剧场版根目录  {movie or '（未配置）'}", "info")
    out(library_mod.scan_summary(scan_result), "ok" if scan_result.get("works") else "warn")
    for problem in scan_result.get("problems", []):
        out(f"! {problem}", "warn")
    ext_counts = (scan_result.get("summary") or {}).get("ext_counts", {})
    if ext_counts:
        out("", "info")
        top = list(ext_counts.items())[:10]
        output.table(("类型", "数量"), [(ext, str(count)) for ext, count in top], out)
    out("", "info")
    out("扫描只读，未写入任何文件；确认后运行：minxi library build --mode local --yes", "info")
    return EXIT_OK if scan_result.get("works") else EXIT_FAILED


def _library_llm_config(cfg: config_mod.Config) -> llm.LlmConfig:
    return llm.LlmConfig(
        base_url=cfg.llm_base_url,
        model=cfg.llm_model,
        api_key=llm.resolve_key(cfg.llm_api_key),
        timeout=180,
        max_items=cfg.llm_max_items,
    )


def _cmd_library_build(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    tv, movie = _library_roots(args, cfg)
    index_path = library_mod.resolve_index_path(cfg.library_index_path)

    llm_cfg = None
    if args.mode == "ai":
        llm_cfg = _library_llm_config(cfg)
        if not llm_cfg.ready:
            out("尚未配置 AI 服务，请先到「设置 → 在线 AI 服务」填写接口、模型与 API Key。", "error")
            return EXIT_FAILED

    scan_result = library_mod.scan(tv, movie, log=lambda m: out(m, "info"))
    if not scan_result.get("works"):
        for problem in scan_result.get("problems", []):
            out(problem, "error")
        out("没有可构建的作品，请检查番剧 / 剧场版根目录。", "error")
        return EXIT_FAILED

    if not args.yes:
        if args.json:
            output.emit_json(
                {
                    "dry_run": True,
                    "mode": args.mode,
                    "index_path": str(index_path),
                    "scan": _library_compact_scan(scan_result),
                },
                out,
            )
            return EXIT_OK
        out(f"预演：{library_mod.scan_summary(scan_result)}", "info")
        out(f"将写入索引：{index_path}", "info")
        out(f"确认构建运行：minxi library build --mode {args.mode} --yes", "warn")
        return EXIT_OK

    existing = library_mod.load_index(cfg.library_index_path)
    library = library_mod.build(
        scan_result,
        mode=args.mode,
        existing=existing,
        llm_cfg=llm_cfg,
        log=lambda m: out(m, "info"),
    )
    saved = library_mod.save_index(library, cfg.library_index_path)
    stats = library_mod.library_stats(library)
    summary = {
        "path": str(saved),
        "mode": args.mode,
        "built_at": library.get("built_at", ""),
        "stats": stats,
        "warnings": library.get("warnings", []),
    }
    if args.json:
        output.emit_json(summary, out)
        return EXIT_OK
    out(f"索引已写入：{saved}", "ok")
    out(
        f"构建方式：{'AI 构建' if args.mode == 'ai' else '本地构建'} · "
        f"{stats.get('works', 0)} 部作品 · 正片 {stats.get('episodes', 0)} 集 · "
        f"剧场版 {stats.get('movies', 0)} 部 · CD {stats.get('cd_albums', 0)} 张 · "
        f"附属文件 {stats.get('accessories', 0)} 个",
        "ok",
    )
    for warning in library.get("warnings", []):
        out(f"! {warning}", "warn")
    return EXIT_OK


def _cmd_library_fetch_meta(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    index = library_mod.load_index(cfg.library_index_path)
    if index is None:
        out(f"索引不存在或无法读取：{library_mod.resolve_index_path(cfg.library_index_path)}", "error")
        out("请先运行：minxi library build --mode local --yes", "info")
        return EXIT_FAILED
    works = index.get("works", [])
    if not args.yes:
        missing = sum(1 for w in works if not (isinstance(w.get("metadata"), dict) and w["metadata"].get("id")))
        out(f"预演：共 {len(works)} 部作品，其中 {missing} 部还没有元数据。", "info")
        out("确认联网拉取并写入索引：minxi library fetch-meta --yes", "warn")
        return EXIT_OK
    summary = library_mod.fetch_metadata(
        index,
        index_file=cfg.library_index_path,
        only_missing=not args.all_works,
        log=lambda m: out(m, "info"),
    )
    saved = library_mod.save_index(index, cfg.library_index_path)
    summary["path"] = str(saved)
    if args.json:
        output.emit_json(summary, out)
        return EXIT_OK if not summary.get("failed") else EXIT_FAILED
    out(
        f"元数据：匹配 {summary['matched']} · 跳过 {summary['skipped']} · "
        f"未匹配 {len(summary['unmatched'])} · 失败 {len(summary['failed'])}",
        "ok" if not summary["failed"] else "warn",
    )
    if summary["unmatched"]:
        out("未匹配：" + "、".join(summary["unmatched"][:10]), "warn")
    for failure in summary["failed"]:
        out(f"  失败：{failure.get('title')}（{failure.get('error')}）", "warn")
    out(f"索引已更新：{saved}", "ok")
    return EXIT_OK if not summary.get("failed") else EXIT_FAILED


def _resolve_library_work(index: dict, keyword: str) -> dict | None:
    text = (keyword or "").strip()
    for work in index.get("works", []):
        if work.get("id") == text:
            return work
    for work in index.get("works", []):
        if str(work.get("title", "")).casefold() == text.casefold():
            return work
    matches = library_mod.search_works(index, text)
    return matches[0] if len(matches) == 1 else None


def _cmd_library_bind(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    index = library_mod.load_index(cfg.library_index_path)
    if index is None:
        out("索引不存在或无法读取，请先构建索引。", "error")
        return EXIT_FAILED
    work = _resolve_library_work(index, args.work)
    if work is None:
        out(f"找不到唯一的作品：{args.work}（可先用 library search 查 id）", "error")
        return EXIT_FAILED
    if not args.yes:
        out(f"预演：把「{work.get('title')}」绑定到 Bangumi 条目 {args.subject}。加 --yes 才会请求网络并写入。", "info")
        return EXIT_OK
    try:
        meta = library_mod.bind_metadata(
            index, work["id"], args.subject, index_file=cfg.library_index_path
        )
    except library_mod.MetadataError as exc:
        out(f"绑定失败：{exc}", "error")
        return EXIT_FAILED
    saved = library_mod.save_index(index, cfg.library_index_path)
    if args.json:
        output.emit_json({"work": work["id"], "metadata": meta, "path": str(saved)}, out)
        return EXIT_OK
    out(f"已绑定：{work.get('title')} → {meta.get('name_cn') or meta.get('name')}（#{meta.get('id')}）", "ok")
    return EXIT_OK


def _cmd_library_unbind(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    index = library_mod.load_index(cfg.library_index_path)
    if index is None:
        out("索引不存在或无法读取，请先构建索引。", "error")
        return EXIT_FAILED
    work = _resolve_library_work(index, args.work)
    if work is None:
        out(f"找不到唯一的作品：{args.work}", "error")
        return EXIT_FAILED
    if not args.yes:
        out(f"预演：解除「{work.get('title')}」的元数据绑定。加 --yes 才会写入。", "info")
        return EXIT_OK
    library_mod.unbind_metadata(index, work["id"])
    saved = library_mod.save_index(index, cfg.library_index_path)
    if args.json:
        output.emit_json({"work": work["id"], "metadata": None, "path": str(saved)}, out)
        return EXIT_OK
    out(f"已解绑：{work.get('title')}", "ok")
    return EXIT_OK


def _cmd_library_search(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    index = library_mod.load_index(cfg.library_index_path)
    if index is None:
        out(f"索引不存在或无法读取：{library_mod.resolve_index_path(cfg.library_index_path)}", "error")
        out("请先运行：minxi library build --mode local --yes", "info")
        return EXIT_FAILED
    query = " ".join(args.query)
    works = library_mod.search_works(index, query, category=args.category)
    if args.json:
        output.emit_json(
            {
                "query": query,
                "count": len(works),
                "works": [
                    {
                        "id": work.get("id"),
                        "category": work.get("category"),
                        "title": work.get("title"),
                        "metadata": work.get("metadata"),
                        "ai": work.get("ai"),
                        "stats": work.get("stats"),
                    }
                    for work in works
                ],
            },
            out,
        )
        return EXIT_OK
    if not works:
        out(f"没有找到匹配「{query}」的作品。", "warn")
        return EXIT_OK
    rows = []
    for work in works:
        meta = work.get("metadata") or {}
        meta_text = (meta.get("name_cn") or meta.get("name") or "—") if isinstance(meta, dict) else "—"
        stats = work.get("stats") or {}
        bits = [
            f"正片{stats.get('episode_count', 0)}",
            f"剧场版{stats.get('movie_count', 0)}",
            f"特典{stats.get('extra_video_count', 0)}",
        ]
        if stats.get("cd_album_count"):
            bits.append(f"CD{stats.get('cd_album_count')}")
        rows.append(
            (
                str(work.get("title", "")),
                str(work.get("category_label", "")),
                meta_text,
                " ".join(bits),
                library_mod.human_size(stats.get("total_size", 0)),
            )
        )
    output.table(("作品", "类别", "元数据", "资源", "体积"), rows, out)
    out(f"共 {len(works)} 部作品", "info")
    return EXIT_OK


# ------------------------------------------------------------------ 动漫仓库


def _warehouse_title(work: dict) -> str:
    """情报卡主标题：优先 AI 中文标题，再退回作品标题 / 文件夹名，并补上季标。"""
    ai = work.get("ai") if isinstance(work.get("ai"), dict) else {}
    title = str(ai.get("title_zh") or "").strip()
    title = title or str(work.get("title") or work.get("folder") or "").strip() or "（未命名）"
    label = str(work.get("season_label") or "").strip()
    if label and label.casefold() not in title.casefold():
        title = f"{title} {label}"
    return title


def _warehouse_orig(work: dict) -> str:
    ai = work.get("ai") if isinstance(work.get("ai"), dict) else {}
    meta = work.get("metadata") if isinstance(work.get("metadata"), dict) else {}
    title = _warehouse_title(work)
    for candidate in (ai.get("title_ja"), meta.get("name"), ai.get("title_romaji"), ai.get("title_en")):
        text = str(candidate or "").strip()
        if text and text != title:
            return text
    return ""


def _warehouse_unit(stats: dict) -> str:
    episodes = int(stats.get("episode_count") or 0)
    movies = int(stats.get("movie_count") or 0)
    videos = int(stats.get("video_count") or 0)
    if episodes > 0:
        return f"{episodes} 集"
    if movies > 0:
        return f"{movies} 部"
    return f"{videos} 个视频" if videos else "—"


def _warehouse_sub_text(stats: dict) -> str:
    total = int(stats.get("video_count") or 0)
    if total <= 0:
        return "—"
    have = int(stats.get("subtitle_video_count") or 0)
    return f"{have}/{total}"


def _warehouse_meta_text(work: dict) -> str:
    meta = work.get("metadata") if isinstance(work.get("metadata"), dict) else {}
    if not meta.get("id"):
        return "未匹配"
    try:
        score = float(meta.get("score") or 0)
    except (TypeError, ValueError):
        score = 0.0
    return f"已匹配 ★{score:g}" if score > 0 else "已匹配"


def _warehouse_cover(work: dict, index_path: Path):
    meta = work.get("metadata") if isinstance(work.get("metadata"), dict) else {}
    if not meta.get("id"):
        return None
    return library_mod.cover_path(index_path, meta)


def _warehouse_payload(work: dict, index_path: Path) -> dict:
    meta = work.get("metadata") if isinstance(work.get("metadata"), dict) else {}
    ai = work.get("ai") if isinstance(work.get("ai"), dict) else {}
    stats = work.get("stats") if isinstance(work.get("stats"), dict) else {}
    cover = _warehouse_cover(work, index_path)
    episodes = library_mod.work_episodes(work)
    return {
        "id": work.get("id"),
        "category": work.get("category"),
        "category_label": work.get("category_label")
        or library_mod.CATEGORY_LABELS.get(str(work.get("category") or ""), ""),
        "title": _warehouse_title(work),
        "orig": _warehouse_orig(work),
        "folder": str(work.get("path") or ""),
        "series_title": work.get("series_title") or "",
        "season_label": work.get("season_label") or "",
        "season": work.get("season") or "",
        "season_index": work.get("season_index") or 0,
        "stats": stats,
        "metadata": meta,
        "ai": ai,
        "matched_metadata": bool(meta.get("id")),
        "cover": str(cover) if cover is not None else "",
        "episode_labels": [str(item.get("label") or "") for item in episodes],
    }


def _warehouse_load(out: OutFn) -> tuple[Path | None, dict | None]:
    cfg = config_mod.Config.load()
    index_path = library_mod.resolve_index_path(cfg.library_index_path)
    index = library_mod.load_index(cfg.library_index_path)
    if not isinstance(index, dict):
        out(f"索引不存在或无法读取：{index_path}", "error")
        out("请先运行：minxi library build --mode local --yes", "info")
        return None, None
    return index_path, index


def _warehouse_counts(index: dict) -> dict[str, int]:
    works = [work for work in index.get("works", []) if isinstance(work, dict)]
    counts = {"all": len(works), library_mod.CATEGORY_TV: 0, library_mod.CATEGORY_MOVIE: 0}
    for work in works:
        category = work.get("category")
        if category in counts:
            counts[category] += 1
    return counts


def _cmd_warehouse_list(args: argparse.Namespace, out: OutFn) -> int:
    index_path, index = _warehouse_load(out)
    if index_path is None or index is None:
        return EXIT_FAILED
    query = str(getattr(args, "query", "") or "").strip()
    category = args.category or "all"
    all_works = [work for work in index.get("works", []) if isinstance(work, dict)]
    counts = _warehouse_counts(index)
    matched = sum(
        1
        for work in all_works
        if isinstance(work.get("metadata"), dict) and work["metadata"].get("id")
    )
    covers = sum(1 for work in all_works if _warehouse_cover(work, index_path) is not None)
    works = library_mod.search_works(index, query, category=category)
    limit = max(0, int(getattr(args, "limit", 0) or 0))
    listed = works[:limit] if limit else works

    if args.json:
        output.emit_json(
            {
                "query": query,
                "category": category,
                "total": counts["all"],
                "counts": counts,
                "matched_metadata": matched,
                "covers": covers,
                "matched": len(works),
                "count": len(listed),
                "works": [_warehouse_payload(work, index_path) for work in listed],
            },
            out,
        )
        return EXIT_OK

    summary = (
        f"共 {counts['all']} 部作品 · 番剧 {counts[library_mod.CATEGORY_TV]} · "
        f"剧场版 {counts[library_mod.CATEGORY_MOVIE]} · "
        f"已匹配元数据 {matched} / {counts['all']} · 封面缓存 {covers}"
    )
    if query:
        summary = f"匹配 {len(works)} / {counts['all']} · {summary}"
    out(summary, "info")
    if not listed:
        if query:
            out(f"没有找到匹配「{query}」的作品，换个关键词试试。", "warn")
        else:
            out("这个分类下还没有作品。", "warn")
        return EXIT_OK

    rows = []
    for work in listed:
        stats = work.get("stats") if isinstance(work.get("stats"), dict) else {}
        size = float(stats.get("total_size") or 0)
        rows.append(
            (
                str(work.get("category_label") or ""),
                _clip(_warehouse_title(work), 36),
                _clip(_warehouse_orig(work) or "—", 24),
                _warehouse_unit(stats),
                _warehouse_sub_text(stats),
                str(int(stats.get("resource_count") or 0)),
                str(int(stats.get("accessory_count") or 0)),
                library_mod.human_size(size) if size > 0 else "—",
                _warehouse_meta_text(work),
            )
        )
    output.table(
        ("类别", "标题", "原名", "正片", "字幕", "资源", "附属", "体积", "元数据"),
        rows,
        out,
    )
    if len(listed) < len(works):
        out(f"显示 {len(listed)} / {len(works)} 部（--limit {limit}）", "info")
    return EXIT_OK


def _resolve_warehouse_work(index: dict, selector: str) -> tuple[dict | None, list[dict]]:
    """按 id / 标题 / 文件夹名精确匹配，否则退回 search_works 模糊匹配。"""
    works = [work for work in index.get("works", []) if isinstance(work, dict)]
    target = str(selector or "").strip()
    if not target:
        return None, []
    for work in works:
        if str(work.get("id") or "") == target:
            return work, [work]
    norm = target.casefold()
    exact = [
        work
        for work in works
        if _warehouse_title(work).casefold() == norm
        or str(work.get("title") or "").strip().casefold() == norm
        or str(work.get("folder") or "").strip().casefold() == norm
        or Path(str(work.get("path") or "")).name.casefold() == norm
    ]
    if len(exact) == 1:
        return exact[0], exact
    if len(exact) > 1:
        return None, exact
    matches = library_mod.search_works(index, target)
    if len(matches) == 1:
        return matches[0], matches
    return None, matches


def _cmd_warehouse_show(args: argparse.Namespace, out: OutFn) -> int:
    index_path, index = _warehouse_load(out)
    if index_path is None or index is None:
        return EXIT_FAILED
    work, matches = _resolve_warehouse_work(index, args.work)
    if work is None:
        if not matches:
            out(f"没有找到作品：{args.work}", "error")
            out("可先用 minxi warehouse list --query 关键词 找作品。", "info")
            return EXIT_FAILED
        out(f"匹配到 {len(matches)} 部作品，请用作品 id 或更完整的标题指定：", "warn")
        rows = [
            (str(item.get("id") or ""), _warehouse_title(item),
             str(item.get("category_label") or ""))
            for item in matches[:20]
        ]
        output.table(("作品 id", "标题", "类别"), rows, out)
        return EXIT_FAILED

    payload = _warehouse_payload(work, index_path)
    if args.json:
        output.emit_json(payload, out)
        return EXIT_OK

    stats = payload["stats"]
    meta = payload["metadata"]
    ai = payload["ai"]
    out(f"《{payload['title']}》 · {payload['category_label']}", "ok")
    if payload["orig"]:
        out(f"原名      {payload['orig']}", "info")
    out(f"作品 id   {payload['id']}", "info")
    out(f"文件夹    {payload['folder']}", "info")
    if payload["series_title"]:
        series = str(payload["series_title"])
        if payload["season_label"]:
            series += f" · 当前 {payload['season_label']}"
        out(f"系列      {series}", "info")
    size = float(stats.get("total_size") or 0)
    out(
        f"数据      正片 {_warehouse_unit(stats)} · 字幕 {_warehouse_sub_text(stats)} · "
        f"资源 {int(stats.get('resource_count') or 0)} · "
        f"附属 {int(stats.get('accessory_count') or 0)} · "
        f"体积 {library_mod.human_size(size) if size > 0 else '—'}",
        "info",
    )
    if payload["matched_metadata"]:
        bits = [f"Bangumi #{meta.get('id')}"]
        if meta.get("name_cn"):
            bits.append(str(meta["name_cn"]))
        try:
            score = float(meta.get("score") or 0)
        except (TypeError, ValueError):
            score = 0.0
        if score > 0:
            bits.append(f"评分 {score:g}")
        if meta.get("date"):
            bits.append(str(meta["date"]))
        out("元数据    " + " · ".join(bits), "info")
    else:
        out("元数据    未匹配（可在界面右键「编辑元数据…」手动绑定）", "warn")
    titles = [
        str(ai.get(key) or "").strip()
        for key in ("title_ja", "title_romaji", "title_en")
        if str(ai.get(key) or "").strip()
    ]
    if titles:
        out("AI 标题   " + " / ".join(titles), "info")
    unknown = int(stats.get("unknown_count") or 0)
    if unknown:
        out(f"未知类型  {unknown} 个未知类型视频，可用「构建（AI）」纠正", "warn")
    if payload["cover"]:
        out(f"封面      {payload['cover']}", "info")
    labels = payload["episode_labels"]
    if labels:
        shown = " / ".join(labels[:12])
        if len(labels) > 12:
            shown += f" …（共 {len(labels)} 集）"
        out(f"集数      {shown}", "info")
    return EXIT_OK


def _cmd_warehouse_history(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    store = watch_mod.WatchStore(
        save_history=bool(getattr(cfg, "player_save_history", True)),
        history_limit=watch_mod.normalize_history_limit(
            getattr(cfg, "player_history_limit", watch_mod.HISTORY_LIMIT)
        ),
    )
    entries = store.history()
    limit = max(0, int(getattr(args, "limit", 20) or 0))
    if limit:
        entries = entries[:limit]
    payload = [
        {
            **entry,
            "position_text": watch_mod.format_clock(entry.get("position_ms")),
            "duration_text": watch_mod.format_clock(entry.get("duration_ms")),
        }
        for entry in entries
    ]
    if args.json:
        output.emit_json({"count": len(payload), "entries": payload}, out)
        return EXIT_OK
    if not payload:
        out("还没有观看记录。", "info")
        return EXIT_OK
    rows = []
    for entry in payload:
        duration = int(entry.get("duration_ms") or 0)
        progress = entry["position_text"]
        if duration:
            progress += " / " + entry["duration_text"]
        played_at = float(entry.get("played_at") or 0.0)
        when = (
            time.strftime("%Y-%m-%d %H:%M", time.localtime(played_at))
            if played_at > 0
            else "—"
        )
        rows.append(
            (
                _clip(str(entry.get("title") or entry.get("work_id") or "—"), 30),
                str(entry.get("episode_label") or "正片"),
                progress,
                when,
            )
        )
    output.table(("作品", "集数", "进度", "最近观看"), rows, out)
    out(f"共 {len(payload)} 条观看历史", "info")
    return EXIT_OK


# ------------------------------------------------------------------ 书签管理


def _bm_store() -> bookmarks_mod.BookmarkStore:
    cfg = config_mod.Config.load()
    return bookmarks_mod.BookmarkStore(cfg=cfg)


def _bm_payload(bookmark: dict) -> dict:
    """书签对外字段：保持 id 为整数，方便命令行 / 脚本引用。"""
    return {
        "id": bookmark.get("id"),
        "anime": bookmark.get("anime") or "",
        "season": bookmark.get("season") or "",
        "episode": bookmark.get("episode") or "",
        "position_ms": int(bookmark.get("position_ms") or 0),
        "time_text": bookmark.get("time_text")
        or bookmarks_mod.format_time(bookmark.get("position_ms")),
        "clock_text": bookmark.get("clock_text")
        or bookmarks_mod.format_clock(bookmark.get("position_ms")),
        "video_path": bookmark.get("video_path") or "",
        "tags": list(bookmark.get("tags") or []),
        "primary_tag": bookmark.get("primary_tag") or "",
        "group": bookmark.get("group") or "",
        "note": bookmark.get("note") or "",
        "created_at": float(bookmark.get("created_at") or 0.0),
        "updated_at": float(bookmark.get("updated_at") or 0.0),
    }


def _bm_flat_entries(groups: list[dict], view: str) -> list[dict]:
    entries: list[dict] = []
    if view == "group":
        for group in groups:
            entries.extend(group.get("bookmarks") or [])
    else:
        for anime in groups:
            for season in anime.get("seasons") or []:
                entries.extend(season.get("bookmarks") or [])
    return entries


def _bm_trim_groups(groups: list[dict], view: str, limit: int) -> list[dict]:
    if limit <= 0:
        return groups
    remaining = limit
    result: list[dict] = []
    if view == "group":
        for group in groups:
            if remaining <= 0:
                break
            kept = (group.get("bookmarks") or [])[:remaining]
            remaining -= len(kept)
            if kept:
                result.append(
                    {"group": group["group"], "count": len(kept), "bookmarks": kept}
                )
        return result
    for anime in groups:
        if remaining <= 0:
            break
        seasons = []
        for season in anime.get("seasons") or []:
            if remaining <= 0:
                break
            kept = (season.get("bookmarks") or [])[:remaining]
            remaining -= len(kept)
            if kept:
                seasons.append(
                    {
                        "season": season["season"],
                        "season_index": season.get("season_index", 0),
                        "count": len(kept),
                        "bookmarks": kept,
                    }
                )
        if seasons:
            result.append(
                {
                    "anime": anime["anime"],
                    "count": sum(item["count"] for item in seasons),
                    "seasons": seasons,
                }
            )
    return result


def _bm_groups_json(groups: list[dict], view: str) -> list[dict]:
    if view == "group":
        return [
            {
                "group": group["group"],
                "count": group["count"],
                "bookmarks": [_bm_payload(item) for item in group.get("bookmarks") or []],
            }
            for group in groups
        ]
    return [
        {
            "anime": anime["anime"],
            "count": anime["count"],
            "seasons": [
                {
                    "season": season["season"],
                    "season_index": season.get("season_index", 0),
                    "count": season["count"],
                    "bookmarks": [
                        _bm_payload(item) for item in season.get("bookmarks") or []
                    ],
                }
                for season in anime.get("seasons") or []
            ],
        }
        for anime in groups
    ]


def _bm_stats_line(store: bookmarks_mod.BookmarkStore, matched: int | None = None) -> str:
    stats = store.stats()
    text = (
        f"共 {stats['bookmarks']} 个书签 · {stats['anime']} 部动漫 · "
        f"{stats['seasons']} 季 · {stats['groups']} 个分组（未分组 {stats['ungrouped']}）"
    )
    if matched is not None:
        text = f"匹配 {matched} / {stats['bookmarks']} 个书签 · " + text
    return text


def _cmd_bookmarks_list(args: argparse.Namespace, out: OutFn) -> int:
    store = _bm_store()
    raw_query = getattr(args, "query", "")
    if isinstance(raw_query, (list, tuple)):
        query = " ".join(str(part) for part in raw_query).strip()
    else:
        query = str(raw_query or "").strip()
    tag = str(getattr(args, "tag", "") or "").strip()
    group = str(getattr(args, "group", "") or "").strip()
    view = "group" if getattr(args, "view", "anime") == "group" else "anime"
    if view == "group":
        groups = store.grouped_by_group(query=query, tag=tag, group=group)
    else:
        groups = store.grouped(query=query, tag=tag, group=group)
    matched = len(_bm_flat_entries(groups, view))
    limit = max(0, int(getattr(args, "limit", 0) or 0))
    trimmed = _bm_trim_groups(groups, view, limit)
    entries = _bm_flat_entries(trimmed, view)

    if args.json:
        output.emit_json(
            {
                "view": view,
                "query": query,
                "tag": tag,
                "group": group,
                "stats": store.stats(),
                "matched": matched,
                "count": len(entries),
                "groups": _bm_groups_json(trimmed, view),
            },
            out,
        )
        return EXIT_OK

    out(_bm_stats_line(store, matched if (query or tag or group) else None), "info")
    if not entries:
        if query or tag or group:
            out("没有匹配的书签：换个关键词或清除标签 / 分组筛选试试。", "warn")
        else:
            out("还没有书签。在视频播放器内按 T 或点底部「书签」按钮添加。", "info")
        return EXIT_OK

    if view == "group":
        headers = ("ID", "分组", "动漫", "季", "集数", "时间", "标签", "备注")
        rows = [
            (
                str(entry.get("id") or ""),
                _clip(str(entry.get("group") or "未分组"), 12),
                _clip(str(entry.get("anime") or "未分类动漫"), 18),
                _clip(str(entry.get("season") or "未分季"), 8),
                _clip(str(entry.get("episode") or "—"), 12),
                str(entry.get("clock_text") or ""),
                _clip(" / ".join(entry.get("tags") or []) or "—", 24),
                _clip(str(entry.get("note") or "").strip() or "—", 24),
            )
            for entry in entries
        ]
    else:
        headers = ("ID", "动漫", "季", "集数", "时间", "分组", "标签", "备注")
        rows = [
            (
                str(entry.get("id") or ""),
                _clip(str(entry.get("anime") or "未分类动漫"), 18),
                _clip(str(entry.get("season") or "未分季"), 8),
                _clip(str(entry.get("episode") or "—"), 12),
                str(entry.get("clock_text") or ""),
                _clip(str(entry.get("group") or "—"), 12),
                _clip(" / ".join(entry.get("tags") or []) or "—", 24),
                _clip(str(entry.get("note") or "").strip() or "—", 24),
            )
            for entry in entries
        ]
    output.table(headers, rows, out)
    if len(entries) < matched:
        out(f"显示 {len(entries)} / {matched} 条（--limit {limit}）", "info")
    return EXIT_OK


def _cmd_bookmarks_show(args: argparse.Namespace, out: OutFn) -> int:
    store = _bm_store()
    entry = store.get_bookmark(args.id)
    if entry is None:
        out(f"书签不存在：{args.id}", "error")
        return EXIT_FAILED
    bookmark = store.decorate(entry)
    payload = _bm_payload(bookmark)
    if args.json:
        output.emit_json(payload, out)
        return EXIT_OK
    tags = list(bookmark.get("tags") or [])
    tag_text = " / ".join(
        ("★ " + str(name) if index == 0 else str(name)) for index, name in enumerate(tags)
    ) or "—"
    anime = str(bookmark.get("anime") or "未分类动漫")
    season = str(bookmark.get("season") or "未分季")
    out(f"书签    #{bookmark.get('id')}  《{anime}》 {season} · {bookmark.get('episode') or '未命名集'}", "ok")
    out(f"时间    {bookmark.get('clock_text')}（{bookmark.get('time_text')}）", "info")
    out(f"标签    {tag_text}", "info")
    out(f"分组    {bookmark.get('group') or '未分组'}", "info")
    out(f"备注    {str(bookmark.get('note') or '').strip() or '—'}", "info")
    out(f"视频    {bookmark.get('video_path') or '（未记录）'}", "info")
    return EXIT_OK


def _cmd_bookmarks_edit(args: argparse.Namespace, out: OutFn) -> int:
    store = _bm_store()
    entry = store.get_bookmark(args.id)
    if entry is None:
        out(f"书签不存在：{args.id}", "error")
        return EXIT_FAILED
    changes: dict[str, object] = {}
    try:
        if args.tags is not None:
            raw_tags = [
                piece.strip()
                for piece in str(args.tags).replace("，", ",").split(",")
                if piece.strip()
            ]
            if not raw_tags:
                raise ValueError("请至少选择一个标签。")
            names: list[str] = []
            for piece in raw_tags:
                tag = store.find_tag(piece)
                if tag is None:
                    raise ValueError(f"未知标签：{piece}")
                if tag["name"] not in names:
                    names.append(tag["name"])
            changes["tags"] = names
        if args.primary_tag is not None:
            tag = store.find_tag(args.primary_tag)
            if tag is None:
                raise ValueError(f"未知标签：{args.primary_tag}")
            final_tags = changes.get("tags") or list(entry.get("tags") or [])
            if tag["name"] not in final_tags:
                raise ValueError("主标签必须在已选标签中。")
            changes["primary_tag"] = tag["name"]
        if args.group is not None:
            text = str(args.group).strip()
            if not text or text.casefold() == bookmarks_mod.UNGROUPED_GROUP.casefold():
                changes["group"] = ""
            else:
                target = store.find_group(text)
                if target is None:
                    raise ValueError(f"未知分组：{text}")
                changes["group"] = str(target["name"])
        if args.clear_note:
            changes["note"] = ""
        elif args.note is not None:
            changes["note"] = str(args.note).strip()
        if args.episode is not None:
            changes["episode"] = args.episode
        if args.season is not None:
            changes["season"] = args.season
        if args.anime is not None:
            changes["anime"] = args.anime
        if args.time is not None:
            position_ms = bookmarks_mod.parse_time_text(args.time)
            if position_ms is None:
                raise ValueError(
                    f"时间点格式非法：{args.time}（用 MM:SS / HH:MM:SS / 秒数）"
                )
            changes["position_ms"] = position_ms
    except ValueError as exc:
        out(str(exc), "error")
        return EXIT_FAILED
    if not changes:
        out(
            "没有要修改的字段。可用 --tags / --primary-tag / --group / --note / "
            "--episode / --season / --anime / --time。",
            "warn",
        )
        return EXIT_USAGE

    if not args.yes:
        if args.json:
            output.emit_json({"dry_run": True, "id": args.id, "changes": changes}, out)
        else:
            summary = ", ".join(f"{key}={value!r}" for key, value in changes.items())
            out(f"预演：将更新书签 #{args.id}（{summary}）；确认后加 --yes 才会写入。", "warn")
        return EXIT_OK

    try:
        updated = store.update_bookmark(args.id, **changes)
    except (KeyError, ValueError) as exc:
        out(str(exc), "error")
        return EXIT_FAILED
    bookmark = store.decorate(updated)
    if args.json:
        output.emit_json(_bm_payload(bookmark), out)
        return EXIT_OK
    out(
        f"已更新书签 #{bookmark.get('id')}：《{bookmark.get('anime') or '未分类动漫'}》"
        f" {bookmark.get('episode') or ''} · {bookmark.get('clock_text')}",
        "ok",
    )
    return EXIT_OK


def _cmd_bookmarks_delete(args: argparse.Namespace, out: OutFn) -> int:
    store = _bm_store()
    entry = store.get_bookmark(args.id)
    if entry is None:
        out(f"书签不存在：{args.id}", "error")
        return EXIT_FAILED
    bookmark = store.decorate(entry)
    if not args.yes:
        if args.json:
            output.emit_json({"dry_run": True, "bookmark": _bm_payload(bookmark)}, out)
        else:
            out(
                f"将删除书签 #{bookmark.get('id')}：《{bookmark.get('anime') or '未分类动漫'}》"
                f" {bookmark.get('episode') or ''} · {bookmark.get('clock_text')}；"
                "确认后加 --yes 才会删除。",
                "warn",
            )
        return EXIT_OK
    removed = store.delete_bookmark(args.id)
    if not removed:
        out(f"书签不存在：{args.id}", "error")
        return EXIT_FAILED
    if args.json:
        output.emit_json({"deleted": True, "id": args.id}, out)
        return EXIT_OK
    out(
        f"已删除书签 #{bookmark.get('id')}：《{bookmark.get('anime') or '未分类动漫'}》"
        f" {bookmark.get('episode') or ''} · {bookmark.get('clock_text')}",
        "ok",
    )
    return EXIT_OK


def _cmd_bookmarks_jump(args: argparse.Namespace, out: OutFn) -> int:
    store = _bm_store()
    entry = store.get_bookmark(args.id)
    if entry is None:
        out(f"书签不存在：{args.id}", "error")
        return EXIT_FAILED
    bookmark = store.decorate(entry)
    video = str(bookmark.get("video_path") or "").strip()
    exists = bool(video) and Path(video).is_file()
    payload = {**_bm_payload(bookmark), "video_exists": exists}
    if args.json:
        output.emit_json(payload, out)
        return EXIT_OK
    out(
        f"书签    #{bookmark.get('id')}  《{bookmark.get('anime') or '未分类动漫'}》"
        f" {bookmark.get('episode') or ''} · {bookmark.get('clock_text')}",
        "ok",
    )
    out(f"视频    {video or '（未记录）'}", "info" if exists or not video else "warn")
    if video and not exists:
        out("文件不存在或已移动，播放器可能无法跳转。", "warn")
    out(f"时间点  {bookmark.get('clock_text')}（{int(bookmark.get('position_ms') or 0)} ms）", "info")
    out("提示    命令行只输出跳转目标；实际播放请在图形界面双击书签或点「跳转播放」。", "info")
    return EXIT_OK


def _bm_write_reply(
    args: argparse.Namespace,
    out: OutFn,
    payload: dict,
    message: str,
    *,
    ok: bool = True,
) -> int:
    if getattr(args, "json", False):
        output.emit_json(payload, out)
    else:
        out(message, "ok" if ok else "warn")
    return EXIT_OK


def _cmd_bookmarks_groups(args: argparse.Namespace, out: OutFn) -> int:
    store = _bm_store()
    action = getattr(args, "groups_action", None)
    if action == "list":
        groups = store.groups()
        if args.json:
            output.emit_json(
                {"count": len(groups), "ungrouped": store.stats()["ungrouped"], "groups": groups},
                out,
            )
            return EXIT_OK
        if not groups:
            out("还没有书签分组。", "info")
            return EXIT_OK
        output.table(
            ("分组", "书签数"),
            [(str(group["name"]), str(group["count"])) for group in groups],
            out,
        )
        out(f"共 {len(groups)} 个书签分组 · 未分组书签 {store.stats()['ungrouped']} 个", "info")
        return EXIT_OK
    try:
        if action == "create":
            if not args.yes:
                return _bm_write_reply(
                    args,
                    out,
                    {"dry_run": True, "action": "create", "name": args.name},
                    f"预演：将新建书签分组「{args.name}」；确认后加 --yes 才会写入。",
                    ok=False,
                )
            created = store.create_group(args.name)
            return _bm_write_reply(
                args,
                out,
                {"ok": True, "name": created.get("name")},
                f"已新建书签分组「{created.get('name')}」。",
            )
        if action in ("rename", "delete"):
            target = store.find_group(args.old if action == "rename" else args.name)
            if target is None:
                raise ValueError("分组不存在。")
            name = str(target["name"])
            if action == "rename":
                if not args.yes:
                    return _bm_write_reply(
                        args,
                        out,
                        {"dry_run": True, "action": "rename", "old": name, "new": args.new},
                        f"预演：将书签分组「{name}」重命名为「{args.new}」；确认后加 --yes 才会写入。",
                        ok=False,
                    )
                result = store.rename_group(name, args.new)
                return _bm_write_reply(
                    args,
                    out,
                    {"ok": True, "old": name, "new": result.get("name")},
                    f"已将书签分组「{name}」重命名为「{result.get('name')}」。",
                )
            count = int(target.get("count") or 0)
            if not args.yes:
                return _bm_write_reply(
                    args,
                    out,
                    {"dry_run": True, "action": "delete", "name": name, "bookmarks": count},
                    f"预演：将删除书签分组「{name}」，其中 {count} 条书签回到未分组；"
                    "确认后加 --yes 才会删除。",
                    ok=False,
                )
            store.delete_group(name)
            return _bm_write_reply(
                args,
                out,
                {"ok": True, "name": name, "bookmarks_ungrouped": count},
                f"已删除书签分组「{name}」，{count} 条书签已回到未分组。",
            )
    except ValueError as exc:
        out(str(exc), "error")
        return EXIT_FAILED
    out("用法：minxi bookmarks groups list|create|rename|delete …", "warn")
    return EXIT_USAGE


def _bm_tag_source(tag: dict) -> str:
    if not tag.get("builtin"):
        return "自定义"
    return "默认（已改色）" if tag.get("overridden") else "默认"


def _cmd_bookmarks_tags(args: argparse.Namespace, out: OutFn) -> int:
    store = _bm_store()
    action = getattr(args, "tags_action", None)
    if action == "list":
        counts = store.tag_counts()
        tags = store.all_tags()
        items = [
            {
                "name": tag["name"],
                "color": tag["color"],
                "group": tag["group"],
                "builtin": bool(tag.get("builtin")),
                "overridden": bool(tag.get("overridden")),
                "source": _bm_tag_source(tag),
                "usage": int(counts.get(tag["name"], 0)),
            }
            for tag in tags
        ]
        if args.json:
            output.emit_json(
                {
                    "count": len(items),
                    "custom": sum(1 for tag in items if not tag["builtin"]),
                    "tag_groups": len(store.tag_groups()),
                    "tags": items,
                },
                out,
            )
            return EXIT_OK
        rows = [
            (
                str(tag["name"]),
                str(tag["group"]),
                str(tag["color"]),
                str(tag["source"]),
                str(tag["usage"]),
            )
            for tag in items
        ]
        output.table(("标签", "分组", "颜色", "来源", "使用次数"), rows, out)
        out(
            f"共 {len(items)} 个标签（默认 {len(bookmarks_mod.DEFAULT_TAG_ORDER)} · "
            f"自定义 {sum(1 for tag in items if not tag['builtin'])}） · "
            f"标签分组 {len(store.tag_groups())} 个（自建）",
            "info",
        )
        return EXIT_OK

    try:
        if action == "create":
            color = bookmarks_mod.normalize_color(args.color)
            if not color:
                raise ValueError(f"颜色格式非法：{args.color}（用 #RRGGBB）")
            if not args.yes:
                return _bm_write_reply(
                    args,
                    out,
                    {
                        "dry_run": True,
                        "action": "create",
                        "name": args.name,
                        "color": color,
                        "group": args.group,
                    },
                    f"预演：将新建自定义标签「{args.name}」{color}；确认后加 --yes 才会写入。",
                    ok=False,
                )
            created = store.create_tag(args.name, color, args.group)
            return _bm_write_reply(
                args,
                out,
                {"ok": True, "tag": created},
                f"已新建自定义标签「{created.get('name')}」（{created.get('color')}，"
                f"分组 {created.get('group')}）。",
            )
        if action == "recolor":
            tag = store.find_tag(args.name)
            if tag is None:
                raise ValueError(f"未知标签：{args.name}")
            color = bookmarks_mod.normalize_color(args.color)
            if not color:
                raise ValueError(f"颜色格式非法：{args.color}（用 #RRGGBB）")
            builtin = bool(tag.get("builtin"))
            if not args.yes:
                return _bm_write_reply(
                    args,
                    out,
                    {
                        "dry_run": True,
                        "action": "recolor",
                        "name": tag["name"],
                        "old_color": tag["color"],
                        "new_color": color,
                        "builtin": builtin,
                    },
                    f"预演：将{'默认' if builtin else '自定义'}标签「{tag['name']}」颜色由 "
                    f"{tag['color']} 改为 {color}；确认后加 --yes 才会写入。",
                    ok=False,
                )
            if builtin:
                saved = store.set_default_tag_color(tag["name"], color)
            else:
                saved = store.set_custom_tag_color(tag["name"], color)["color"]
            return _bm_write_reply(
                args,
                out,
                {"ok": True, "name": tag["name"], "color": saved, "builtin": builtin},
                f"已将标签「{tag['name']}」颜色改为 {saved}。",
            )
        if action == "move":
            tag = store.find_tag(args.name)
            if tag is None:
                raise ValueError(f"未知标签：{args.name}")
            if tag.get("builtin"):
                raise ValueError("只能调整自定义标签的分组。")
            if not args.yes:
                return _bm_write_reply(
                    args,
                    out,
                    {
                        "dry_run": True,
                        "action": "move",
                        "name": tag["name"],
                        "from_group": tag["group"],
                        "to_group": args.group,
                    },
                    f"预演：将自定义标签「{tag['name']}」从「{tag['group']}」移到「{args.group}」；"
                    "确认后加 --yes 才会写入。",
                    ok=False,
                )
            moved = store.set_custom_tag_group(tag["name"], args.group)
            return _bm_write_reply(
                args,
                out,
                {"ok": True, "name": moved["name"], "group": moved.get("group")},
                f"已将自定义标签「{moved['name']}」移到「{moved.get('group')}」分组。",
            )
        if action == "delete":
            tag = store.find_tag(args.name)
            if tag is None:
                raise ValueError(f"未知标签：{args.name}")
            if tag.get("builtin"):
                raise ValueError("默认标签不能删除。")
            if not args.yes:
                return _bm_write_reply(
                    args,
                    out,
                    {"dry_run": True, "action": "delete", "name": tag["name"]},
                    f"预演：将删除自定义标签「{tag['name']}」；确认后加 --yes 才会删除。",
                    ok=False,
                )
            store.delete_custom_tag(tag["name"])
            return _bm_write_reply(
                args,
                out,
                {"ok": True, "deleted": tag["name"]},
                f"已删除自定义标签「{tag['name']}」。",
            )
        if action == "reset-colors":
            if args.name:
                if args.name not in bookmarks_mod.DEFAULT_TAG_COLORS:
                    raise ValueError("只能重置内置默认标签的颜色。")
                if not args.yes:
                    return _bm_write_reply(
                        args,
                        out,
                        {"dry_run": True, "action": "reset-color", "name": args.name},
                        f"预演：将默认标签「{args.name}」颜色恢复为默认值；确认后加 --yes 才会写入。",
                        ok=False,
                    )
                store.reset_default_tag_color(args.name)
                return _bm_write_reply(
                    args,
                    out,
                    {"ok": True, "name": args.name, "color": bookmarks_mod.DEFAULT_TAG_COLORS[args.name]},
                    f"已将默认标签「{args.name}」颜色恢复为 "
                    f"{bookmarks_mod.DEFAULT_TAG_COLORS[args.name]}。",
                )
            if not args.yes:
                return _bm_write_reply(
                    args,
                    out,
                    {"dry_run": True, "action": "reset-colors"},
                    "预演：将全部默认标签颜色恢复为默认值；确认后加 --yes 才会写入。",
                    ok=False,
                )
            store.reset_default_tag_colors()
            return _bm_write_reply(
                args,
                out,
                {"ok": True, "reset": list(bookmarks_mod.DEFAULT_TAG_ORDER)},
                "已将全部默认标签颜色恢复为默认值。",
            )
    except ValueError as exc:
        out(str(exc), "error")
        return EXIT_FAILED
    out("用法：minxi bookmarks tags list|create|recolor|move|delete|reset-colors …", "warn")
    return EXIT_USAGE


def _cmd_bookmarks_tag_groups(args: argparse.Namespace, out: OutFn) -> int:
    store = _bm_store()
    action = getattr(args, "tag_groups_action", None)
    if action == "list":
        usage: dict[str, int] = {}
        for tag in store.all_tags():
            group = str(tag.get("group") or bookmarks_mod.CUSTOM_GROUP)
            usage[group] = usage.get(group, 0) + 1
        items = [
            {"name": name, "kind": "builtin", "tag_count": usage.get(name, 0)}
            for name, _tags in bookmarks_mod.DEFAULT_TAG_GROUPS
        ]
        items.extend(
            {
                "name": group["name"],
                "kind": "custom",
                "tag_count": usage.get(group["name"], 0),
                "created_at": group.get("created_at", 0.0),
            }
            for group in store.tag_groups()
        )
        items.append(
            {
                "name": bookmarks_mod.CUSTOM_GROUP,
                "kind": "fallback",
                "tag_count": usage.get(bookmarks_mod.CUSTOM_GROUP, 0),
            }
        )
        if args.json:
            output.emit_json({"count": len(items), "groups": items}, out)
            return EXIT_OK
        kind_labels = {"builtin": "内置", "custom": "自建", "fallback": "兜底"}
        output.table(
            ("标签分组", "类型", "标签数"),
            [
                (item["name"], kind_labels[item["kind"]], str(item["tag_count"]))
                for item in items
            ],
            out,
        )
        out(
            f"共 {len(items)} 个标签分组（内置 {len(bookmarks_mod.DEFAULT_TAG_GROUPS)} · "
            f"自建 {len(store.tag_groups())} · 兜底 1）",
            "info",
        )
        return EXIT_OK

    try:
        if action == "create":
            if not args.yes:
                return _bm_write_reply(
                    args,
                    out,
                    {"dry_run": True, "action": "create", "name": args.name},
                    f"预演：将新建标签分组「{args.name}」；确认后加 --yes 才会写入。",
                    ok=False,
                )
            created = store.create_tag_group(args.name)
            return _bm_write_reply(
                args,
                out,
                {"ok": True, "name": created.get("name")},
                f"已新建标签分组「{created.get('name')}」。",
            )
        if action in ("rename", "delete"):
            target = store.find_tag_group(args.old if action == "rename" else args.name)
            if target is None:
                raise ValueError("标签分组不存在。")
            name = str(target["name"])
            if action == "rename":
                if not args.yes:
                    return _bm_write_reply(
                        args,
                        out,
                        {"dry_run": True, "action": "rename", "old": name, "new": args.new},
                        f"预演：将标签分组「{name}」重命名为「{args.new}」；确认后加 --yes 才会写入。",
                        ok=False,
                    )
                result = store.rename_tag_group(name, args.new)
                return _bm_write_reply(
                    args,
                    out,
                    {"ok": True, "old": name, "new": result.get("name")},
                    f"已将标签分组「{name}」重命名为「{result.get('name')}」。",
                )
            count = int(target.get("count") or 0)
            if not args.yes:
                return _bm_write_reply(
                    args,
                    out,
                    {"dry_run": True, "action": "delete", "name": name, "tags": count},
                    f"预演：将删除标签分组「{name}」，其中 {count} 个自定义标签回到「自定义」；"
                    "确认后加 --yes 才会删除。",
                    ok=False,
                )
            store.delete_tag_group(name)
            return _bm_write_reply(
                args,
                out,
                {"ok": True, "name": name, "tags_moved": count},
                f"已删除标签分组「{name}」，{count} 个标签已回到「自定义」分组。",
            )
    except ValueError as exc:
        out(str(exc), "error")
        return EXIT_FAILED
    out("用法：minxi bookmarks tag-groups list|create|rename|delete …", "warn")
    return EXIT_USAGE


def _cmd_journal(out: OutFn) -> int:
    journals = journal_mod.list_journals(20)
    if not journals:
        out("还没有执行记录", "info")
        return EXIT_OK
    rows = [
        (
            j.id,
            str(len(j.items)),
            execute.MODE_LABELS.get(getattr(j, "mode", "move"), "移动"),
            j.state,
            j.root,
        )
        for j in journals
    ]
    output.table(("时间", "项数", "方式", "状态", "目录"), rows, out)
    return EXIT_OK


def run(argv: list[str], out: OutFn | None = None) -> int:
    """执行一条命令行。GUI 终端面板直接调用这个函数。"""
    out = out or _console_out
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "doctor":
        return _cmd_doctor(out)

    if args.command == "ui":
        from ..gui.main_window import run_gui

        return run_gui([])

    if args.command == "rename":
        verb = getattr(args, "verb", None)
        if verb == "scan":
            return _cmd_rename_scan(args, out)
        if verb == "match":
            return _cmd_rename_match(args, out)
        if verb == "undo":
            return _cmd_undo(args, out)
        if verb == "journal":
            return _cmd_journal(out)
        if verb == "plan":
            out("rename plan 属于 M1 里程碑，当前未实现。", "warn")
            out("可先用：minxi rename match <字幕目录> --video-dir <视频目录>", "info")
            return EXIT_FAILED
        parser.parse_args(["rename", "--help"])
        return EXIT_USAGE

    if args.command == "split":
        verb = getattr(args, "verb", None)
        if verb == "scan":
            return _cmd_split_scan(args, out)
        if verb == "run":
            return _cmd_split_run(args, out)
        parser.parse_args(["split", "--help"])
        return EXIT_USAGE

    if args.command == "subextract":
        return _cmd_subextract(args, out)

    if args.command == "ainame":
        verb = getattr(args, "verb", None)
        if verb == "plan":
            return _cmd_ainame(args, out, apply=False)
        if verb == "run":
            return _cmd_ainame(args, out, apply=True)
        parser.parse_args(["ainame", "--help"])
        return EXIT_USAGE

    if args.command == "subcheck":
        verb = getattr(args, "verb", None)
        if verb == "scan":
            return _cmd_subcheck_scan(args, out)
        if verb == "search":
            return _cmd_subcheck_search(args, out)
        if verb == "grab":
            return _cmd_subcheck_grab(args, out)
        parser.parse_args(["subcheck", "--help"])
        return EXIT_USAGE

    if args.command == "library":
        verb = getattr(args, "verb", None)
        if verb == "scan":
            return _cmd_library_scan(args, out)
        if verb == "build":
            return _cmd_library_build(args, out)
        if verb == "fetch-meta":
            return _cmd_library_fetch_meta(args, out)
        if verb == "bind-meta":
            return _cmd_library_bind(args, out)
        if verb == "unbind-meta":
            return _cmd_library_unbind(args, out)
        if verb == "search":
            return _cmd_library_search(args, out)
        parser.parse_args(["library", "--help"])
        return EXIT_USAGE

    if args.command == "anime":
        verb = getattr(args, "verb", None)
        if verb == "search":
            return _cmd_anime_search(args, out)
        if verb == "get":
            return _cmd_anime_get(args, out)
        if verb == "add":
            return _cmd_anime_add(args, out)
        parser.parse_args(["anime", "--help"])
        return EXIT_USAGE

    if args.command == "warehouse":
        verb = getattr(args, "verb", None)
        if verb == "list":
            return _cmd_warehouse_list(args, out)
        if verb == "show":
            return _cmd_warehouse_show(args, out)
        if verb == "history":
            return _cmd_warehouse_history(args, out)
        parser.parse_args(["warehouse", "--help"])
        return EXIT_USAGE

    if args.command == "bookmarks":
        verb = getattr(args, "verb", None)
        if verb == "list":
            return _cmd_bookmarks_list(args, out)
        if verb == "search":
            return _cmd_bookmarks_list(args, out)
        if verb == "show":
            return _cmd_bookmarks_show(args, out)
        if verb == "edit":
            return _cmd_bookmarks_edit(args, out)
        if verb == "delete":
            return _cmd_bookmarks_delete(args, out)
        if verb == "jump":
            return _cmd_bookmarks_jump(args, out)
        if verb == "groups":
            if not getattr(args, "groups_action", None):
                parser.parse_args(["bookmarks", "groups", "--help"])
                return EXIT_USAGE
            return _cmd_bookmarks_groups(args, out)
        if verb == "tags":
            if not getattr(args, "tags_action", None):
                parser.parse_args(["bookmarks", "tags", "--help"])
                return EXIT_USAGE
            return _cmd_bookmarks_tags(args, out)
        if verb == "tag-groups":
            if not getattr(args, "tag_groups_action", None):
                parser.parse_args(["bookmarks", "tag-groups", "--help"])
                return EXIT_USAGE
            return _cmd_bookmarks_tag_groups(args, out)
        parser.parse_args(["bookmarks", "--help"])
        return EXIT_USAGE

    parser.print_help()
    return EXIT_USAGE


def main(argv: list[str] | None = None) -> int:
    return run(list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
