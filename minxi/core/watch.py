"""观看历史与视频播放进度持久化。

数据保存在 ``%APPDATA%\\minxi\\watch.json``（与配置文件位置无关）：

* ``videos``：按视频绝对路径记录上次播放位置与时长，详情页为每个视频显示进度；
* ``works``：按作品 id 记录上次播放的是哪一集及进度；
* ``history``：观看历史（每部作品一条，最近观看的在最前，最多 ``HISTORY_LIMIT`` 条）。

纯标准库实现，界面与命令行共用；写盘失败不影响播放（调用方吞掉异常即可）。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import config as config_mod

WATCH_FILE_NAME = "watch.json"
# 观看历史默认最多保留 100 条；实际上限可由配置覆盖
HISTORY_LIMIT = 100
HISTORY_LIMIT_MIN = 1
HISTORY_LIMIT_MAX = 9999
ZERO_CLOCK = "00:00:00"


def normalize_history_limit(value: object, default: int = HISTORY_LIMIT) -> int:
    """把观看历史最大保存数量收敛到 1~9999，非法值回退默认值。"""
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(HISTORY_LIMIT_MIN, min(HISTORY_LIMIT_MAX, number))


def default_path() -> Path:
    return config_mod.app_dir() / WATCH_FILE_NAME


def video_key(path: str | os.PathLike[str]) -> str:
    """视频路径比较键：与 library 的规范化方式一致（不区分大小写 / 统一分隔符）。"""
    return os.path.normcase(os.path.normpath(str(path)))


def format_clock(milliseconds: int | float | None) -> str:
    """毫秒 → ``HH:MM:SS``（固定带小时两位，默认 0 即 ``00:00:00``）。"""
    try:
        value = int(milliseconds or 0)
    except (TypeError, ValueError):
        value = 0
    total = max(0, value) // 1000
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _int(value: object, default: int = 0) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default


def _clock_value(value: object, default: float = 0.0) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _empty() -> dict:
    return {"version": 1, "videos": {}, "works": {}, "history": []}


def _normalize_video(entry: object) -> dict | None:
    if not isinstance(entry, dict):
        return None
    path = str(entry.get("path") or "").strip()
    if not path:
        return None
    position = _int(entry.get("position_ms"))
    duration = _int(entry.get("duration_ms"))
    if duration and position > duration:
        position = duration
    return {
        "path": path,
        "position_ms": position,
        "duration_ms": duration,
        "updated_at": _clock_value(entry.get("updated_at")),
    }


def _normalize_work(entry: object) -> dict | None:
    if not isinstance(entry, dict):
        return None
    work_id = str(entry.get("work_id") or "").strip()
    path = str(entry.get("path") or "").strip()
    if not work_id or not path:
        return None
    position = _int(entry.get("position_ms"))
    duration = _int(entry.get("duration_ms"))
    if duration and position > duration:
        position = duration
    return {
        "work_id": work_id,
        "title": str(entry.get("title") or "").strip(),
        "path": path,
        "episode_label": str(entry.get("episode_label") or "").strip() or "正片",
        "position_ms": position,
        "duration_ms": duration,
        "played_at": _clock_value(entry.get("played_at")),
    }


def load(
    path: str | os.PathLike[str] | None = None, *, limit: int = HISTORY_LIMIT
) -> dict:
    """读取观看记录；文件不存在或损坏时返回空结构，不抛异常。"""
    max_history = normalize_history_limit(limit)
    target = Path(path) if path is not None else default_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty()
    if not isinstance(raw, dict):
        return _empty()
    data = _empty()

    videos = raw.get("videos")
    if isinstance(videos, dict):
        for entry in videos.values():
            normalized = _normalize_video(entry)
            if normalized is not None:
                data["videos"][video_key(normalized["path"])] = normalized

    works = raw.get("works")
    if isinstance(works, dict):
        for entry in works.values():
            normalized = _normalize_work(entry)
            if normalized is not None:
                data["works"][normalized["work_id"]] = normalized

    history = raw.get("history")
    if isinstance(history, list):
        seen: set[str] = set()
        for entry in history:
            normalized = _normalize_work(entry)
            if normalized is None or normalized["work_id"] in seen:
                continue
            seen.add(normalized["work_id"])
            data["history"].append(normalized)
            if len(data["history"]) >= max_history:
                break
    return data


def save(data: dict, path: str | os.PathLike[str] | None = None) -> Path:
    """原子写入观看记录（先写临时文件再替换），返回实际路径。"""
    target = Path(path) if path is not None else default_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, target)
    return target


class WatchStore:
    """观看记录与播放进度的内存视图，所有界面共用一个实例。"""

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        save_history: bool = True,
        history_limit: int = HISTORY_LIMIT,
    ) -> None:
        self.path = Path(path) if path is not None else default_path()
        self.save_history = bool(save_history)
        self.history_limit = normalize_history_limit(history_limit)
        self.data = load(self.path, limit=self.history_limit)
        self.dirty = False

    # ------------------------------------------------------------------ 读取

    def configure(
        self,
        *,
        save_history: bool | None = None,
        history_limit: object | None = None,
    ) -> None:
        """应用设置页的「保存历史播放记录 / 最大保存数量」；缩小上限时立即裁剪。"""
        if save_history is not None:
            self.save_history = bool(save_history)
        if history_limit is not None:
            value = normalize_history_limit(history_limit, self.history_limit)
            self.history_limit = value
            history = self.data.get("history")
            if isinstance(history, list) and len(history) > value:
                self.data["history"] = history[:value]
                self.dirty = True

    def reload(self) -> None:
        self.data = load(self.path, limit=self.history_limit)
        self.dirty = False

    def video_entry(self, video_path: str | os.PathLike[str]) -> dict:
        entry = self.data.get("videos", {}).get(video_key(video_path))
        if not isinstance(entry, dict):
            return {"path": str(video_path), "position_ms": 0, "duration_ms": 0, "updated_at": 0.0}
        return dict(entry)

    def video_position(self, video_path: str | os.PathLike[str]) -> int:
        return _int(self.video_entry(video_path).get("position_ms"))

    def video_duration(self, video_path: str | os.PathLike[str]) -> int:
        return _int(self.video_entry(video_path).get("duration_ms"))

    def work_last(self, work_id: str) -> dict | None:
        entry = self.data.get("works", {}).get(str(work_id or ""))
        return dict(entry) if isinstance(entry, dict) else None

    def history(self) -> list[dict]:
        return [
            dict(entry)
            for entry in self.data.get("history", [])
            if isinstance(entry, dict)
        ]

    # ------------------------------------------------------------------ 写入

    def _touch(self, video_path: str, position_ms: int, duration_ms: int, when: float) -> dict:
        normalized_path = str(video_path)
        key = video_key(normalized_path)
        videos = self.data.setdefault("videos", {})
        previous = videos.get(key) if isinstance(videos.get(key), dict) else {}
        position = max(0, int(position_ms))
        duration = max(0, int(duration_ms or previous.get("duration_ms") or 0))
        if duration and position > duration:
            position = duration
        entry = {
            "path": normalized_path,
            "position_ms": position,
            "duration_ms": duration,
            "updated_at": float(when),
        }
        videos[key] = entry

        # 同一视频对应的作品记录 / 历史条目同步进度（不改变排序）
        for item in self.data.get("works", {}).values():
            if isinstance(item, dict) and video_key(item.get("path", "")) == key:
                item["position_ms"] = position
                item["duration_ms"] = duration
        if self.save_history:
            for item in self.data.get("history", []):
                if isinstance(item, dict) and video_key(item.get("path", "")) == key:
                    item["position_ms"] = position
                    item["duration_ms"] = duration
        self.dirty = True
        return entry

    def update_progress(
        self,
        video_path: str | os.PathLike[str],
        position_ms: int,
        duration_ms: int = 0,
        *,
        when: float | None = None,
    ) -> dict:
        """记录某个视频的播放位置（不影响观看历史顺序）。"""
        return self._touch(
            str(video_path),
            _int(position_ms),
            _int(duration_ms),
            time.time() if when is None else float(when),
        )

    def record_episode(
        self,
        work_id: str,
        work_title: str,
        video_path: str | os.PathLike[str],
        episode_label: str = "",
        *,
        position_ms: int | None = None,
        duration_ms: int = 0,
        when: float | None = None,
    ) -> dict:
        """开始播放某一集：更新该视频进度、作品上次播放集数与观看历史。"""
        now = time.time() if when is None else float(when)
        path_text = str(video_path)
        existing = self.video_entry(path_text)
        position = (
            _int(position_ms)
            if position_ms is not None
            else _int(existing.get("position_ms"))
        )
        duration = _int(duration_ms) or _int(existing.get("duration_ms"))
        self._touch(path_text, position, duration, now)

        entry = {
            "work_id": str(work_id),
            "title": str(work_title or "").strip(),
            "path": path_text,
            "episode_label": str(episode_label or "").strip() or "正片",
            "position_ms": min(position, duration) if duration else position,
            "duration_ms": duration,
            "played_at": now,
        }
        if not entry["work_id"]:
            return entry

        works = self.data.setdefault("works", {})
        works[entry["work_id"]] = dict(entry)
        if self.save_history:
            history = [
                item
                for item in self.data.get("history", [])
                if isinstance(item, dict) and item.get("work_id") != entry["work_id"]
            ]
            history.insert(0, dict(entry))
            self.data["history"] = history[: self.history_limit]
        self.dirty = True
        return entry

    def clear_progress(self, video_path: str | os.PathLike[str]) -> None:
        """把某个视频的进度清零（播放结束 / 手动停止时用）。"""
        self.update_progress(video_path, 0, self.video_duration(video_path))

    # ------------------------------------------------------------------ 落盘

    def flush(self) -> bool:
        """写入磁盘；失败返回 False 但不抛异常（不能因为记进度失败影响播放）。"""
        if not self.dirty:
            return True
        try:
            save(self.data, self.path)
        except OSError:
            return False
        self.dirty = False
        return True
