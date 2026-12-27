"""配置读写。

配置文件默认落在 %APPDATA%\\minxi\\config.json，但允许搬到别处。

「配置文件的路径」不能存在配置文件自己里面（鸡生蛋），所以用两个
固定位置的间接层：

1. 环境变量 ``MINXI_CONFIG`` —— 最高优先级，方便临时调试或便携部署；
2. 指针文件 ``%APPDATA%\\minxi\\config.path`` —— 一行绝对路径，由设置页写入。

两者都没有时才回落到默认路径。``app_dir()`` 始终是 %APPDATA%\\minxi，
不随配置文件搬走，撤销日志因此不会因为换配置位置而失联。
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_NAME = "minxi"
ENV_CONFIG = "MINXI_CONFIG"
POINTER_NAME = "config.path"

# 界面大小（百分比）：默认 100%，另设 115% / 130% / 145% / 160% 四档（共 5 档）；
# 超过默认值时经 QT_SCALE_FACTOR 整界面等比放大
UI_SCALE_DEFAULT = 100
UI_SCALES: tuple[int, ...] = (100, 115, 130, 145, 160)


def normalize_ui_scale(value: object) -> int:
    """把配置里的界面缩放收敛到支持的档位（坏值回落 100%，其余取最近档）。"""
    try:
        percent = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return UI_SCALE_DEFAULT
    if percent in UI_SCALES:
        return percent
    return min(UI_SCALES, key=lambda step: (abs(step - percent), step))


def ui_scale_factor(percent: int) -> str:
    """把 115 这样的百分比换成 QT_SCALE_FACTOR 用的字符串（如 "1.15"）。"""
    scale = normalize_ui_scale(percent)
    return f"{scale / 100:.2f}".rstrip("0").rstrip(".")


def app_dir() -> Path:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return Path(base) / APP_NAME


def default_config_path() -> Path:
    return app_dir() / "config.json"


def pointer_path() -> Path:
    return app_dir() / POINTER_NAME


def _expand(raw: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(raw)))


def config_path() -> Path:
    """当前生效的配置文件路径。"""
    env = os.environ.get(ENV_CONFIG, "").strip()
    if env:
        return _expand(env)
    try:
        text = pointer_path().read_text(encoding="utf-8").strip()
    except OSError:
        text = ""
    if text:
        return _expand(text)
    return default_config_path()


def config_source() -> tuple[str, str]:
    """返回 (来源, 说明)。界面用它解释为什么路径改不了。"""
    env = os.environ.get(ENV_CONFIG, "").strip()
    if env:
        return "env", f"当前由环境变量 {ENV_CONFIG} 指定，界面无法修改。"
    try:
        if pointer_path().read_text(encoding="utf-8").strip():
            return "pointer", ""
    except OSError:
        pass
    return "default", ""


@dataclass
class Config:
    last_dir: str = ""
    exts: list[str] = field(default_factory=lambda: [".ass", ".srt", ".ssa", ".vtt"])
    excludes: list[str] = field(default_factory=lambda: ["sample", "ncop", "nced"])
    recursive: bool = False
    default_template: str = "{title} S{season:02}E{episode:02} [{lang}]"
    console_height: int = 130
    # 界面主题（dark 黑夜 / light 白天）、界面缩放（百分比）与右侧终端坞宽度（像素）
    ui_mode: str = "dark"
    ui_scale: int = UI_SCALE_DEFAULT
    dock_width: int = 348
    # 播放器：打开视频时自动跳转到上次播放进度（关闭后仍记录进度，只是每次都从头播）
    # 配置键沿用 player_resume_last，避免影响已有配置文件
    player_resume_last: bool = True
    # 播放器：点「立即播放」时自动打开上次播放的那一集（关闭后每次都从第 1 集开始）
    player_resume_episode: bool = True
    # 播放器：是否保存观看历史（关闭后不再记录 / 更新观看历史，播放进度与续播仍照常记录）
    player_save_history: bool = True
    # 观看历史最多保留条数（默认 100，可在播放器设置里调整；范围 1~9999 由 watch 模块收敛）
    player_history_limit: int = 100
    # 单次快退 / 快进秒数（← / → 键，默认 10 秒，范围 1~600 由 player 模块收敛）
    player_seek_seconds: int = 10
    # 播放器超分辨率：off / efficiency / quality（禁用 / 效率 / 画质，由 superres 模块规范化）
    player_super_resolution: str = "off"
    # 播放器实时补帧：off / blend / flow（禁用 / 混合 / 光流，由 framegen 模块规范化）
    player_frame_gen: str = "off"
    # 播放器实时补帧的目标输出帧率：60 / 90 / 120（坏值回落 60）
    player_frame_gen_fps: int = 60
    video_exts: list[str] = field(
        default_factory=lambda: [".mkv", ".mp4", ".avi", ".m2ts", ".ts", ".mov"]
    )
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_api_key: str = ""
    llm_max_items: int = 60
    # 字幕预配工作台记住的两个目录
    match_sub_dir: str = ""
    match_video_dir: str = ""
    match_recursive: bool = True
    # 多语言字幕拆分记住的目录与切分方式
    split_dir: str = ""
    split_out_dir: str = ""
    split_recursive: bool = True
    split_mode: str = "auto"
    # MKV 剧集字幕检查记住的目录与检查范围
    subcheck_dir: str = ""
    subcheck_recursive: bool = True
    subcheck_embedded: bool = True
    subcheck_external: bool = True
    # MKV 内嵌字幕提取记住的目录
    subextract_dir: str = ""
    # 文件批量重命名AI：历史需求（新的在前，最多 30 条）与上次使用的目录
    ainame_history: list[str] = field(default_factory=list)
    ainame_last_dir: str = ""
    ainame_recursive: bool = True
    # 字幕在线搜索：记住勾选的来源，免得每次重选
    subsearch_sources: list[str] = field(default_factory=lambda: ["assrt", "dmhy"])
    subsearch_overwrite: bool = False
    # 视频书签：默认标签颜色覆盖（标签名 → #RRGGBB；未覆盖的沿用 core.bookmarks 内置默认色）
    bookmark_tag_colors: dict[str, str] = field(default_factory=dict)
    # 书签管理页排序：newest（新→旧，默认）/ oldest（旧→新）
    bookmark_sort: str = "newest"
    # 动漫番剧搜索下载：来源勾选、保存目录、下载方式（builtin 内置 / bitcomet）
    anime_sources: list[str] = field(
        default_factory=lambda: ["dmhy", "mikan", "nyaa", "acgrip"]
    )
    anime_save_dir: str = ""
    anime_engine: str = "builtin"
    # 比特彗星程序目录（含 BitComet.exe 的文件夹，或 exe 的完整路径）
    bitcomet_dir: str = ""
    # 内置 BT 下载器的监听端口与单任务最大节点连接数
    bt_port: int = 6881
    bt_max_peers: int = 50
    # 下载失败自动重试：最多重试次数（0 = 不重试）、每次重试的基础等待秒数（第 n 次等 n 倍）
    bt_max_retries: int = 2
    bt_retry_delay: int = 5
    # 下载失败时通过系统托盘通知 + 任务栏闪烁提醒
    bt_notify: bool = True
    # 运行日志输出目录；留空表示默认 %APPDATA%\minxi\logs
    log_dir: str = ""
    # 动漫管理：番剧 / 剧场版根目录（只在设置页配置）与独立的索引 JSON 路径（留空用默认位置）
    library_tv_root: str = ""
    library_movie_root: str = ""
    library_index_path: str = ""

    @classmethod
    def load(cls) -> "Config":
        path = config_path()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cfg = cls()
        else:
            known = {f for f in cls.__dataclass_fields__}
            cfg = cls(**{k: v for k, v in raw.items() if k in known})

        # 日志目录随配置一起生效，CLI 与界面都不必各自记着设置它
        from . import framegen
        from . import logfile
        from . import player
        from . import superres

        logfile.set_dir(cfg.log_dir)
        # 坏值 / 旧值统一收敛成 off / efficiency / quality
        cfg.player_super_resolution = superres.normalize_mode(
            cfg.player_super_resolution
        )
        # 补帧模式与目标帧率同样收敛成 off / blend / flow 与 60 / 90 / 120
        cfg.player_frame_gen = framegen.normalize_mode(cfg.player_frame_gen)
        cfg.player_frame_gen_fps = framegen.normalize_fps(cfg.player_frame_gen_fps)
        cfg.player_seek_seconds = player.normalize_seek_seconds(cfg.player_seek_seconds)
        return cfg

    def save(self) -> None:
        write_config(self, config_path())


def dumps(cfg: Config) -> str:
    return json.dumps(asdict(cfg), ensure_ascii=False, indent=2)


def write_config(cfg: Config, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(cfg), encoding="utf-8")


# --------------------------------------------------------------- 配置文件迁移


def normalize_target(raw: str) -> tuple[Path | None, str]:
    """把用户输入的路径整理成可用的绝对路径，返回 (路径, 错误说明)。"""
    text = raw.strip().strip('"').strip("'")
    if not text:
        return None, "路径不能为空。"

    path = _expand(text)
    if text.endswith(("\\", "/")):
        # 用户给的是目录，补上默认文件名，而不是生成 "目录名.json"
        path = path / "config.json"
    elif path.suffix == "":
        path = path.with_name(path.name + ".json")
    if path.suffix.lower() != ".json":
        return None, "配置文件名要以 .json 结尾。"
    if not path.is_absolute():
        return None, "请填写绝对路径，例如 D:\\minxi\\config.json。"
    return path, ""


def relocate(new_path: Path, cfg: Config) -> tuple[bool, str, Path]:
    """把配置存到新位置并让下次启动生效。

    返回 (是否成功, 说明, 旧配置文件路径)。旧文件不删除——万一新位置
    写坏了用户还能从原处找回；界面上会把这个路径显示出来。
    """
    old_path = config_path()
    target = new_path

    try:
        write_config(cfg, target)
    except OSError as exc:
        return False, f"写入失败：{exc}", old_path

    try:
        if target == default_config_path():
            # 回到默认位置：指针文件必须删掉，否则还会指向别处
            ptr = pointer_path()
            if ptr.exists():
                ptr.unlink()
        else:
            ptr = pointer_path()
            ptr.parent.mkdir(parents=True, exist_ok=True)
            ptr.write_text(str(target), encoding="utf-8")
    except OSError as exc:
        return False, f"配置已写入 {target}，但指针文件更新失败：{exc}", old_path

    return True, "", old_path
