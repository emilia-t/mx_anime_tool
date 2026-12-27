"""配置文件位置与日志目录的测试。

用临时 APPDATA 隔离，绝不碰真实的 %APPDATA%\\minxi。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from minxi.core import config as config_mod
from minxi.core import logfile


class TempAppData(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.appdata = self.root / "appdata"
        self.appdata.mkdir()
        self.env = mock.patch.dict(os.environ, {"APPDATA": str(self.appdata)})
        self.env.start()
        os.environ.pop(config_mod.ENV_CONFIG, None)

    def tearDown(self) -> None:
        self.env.stop()
        logfile.set_dir(None)
        self._tmp.cleanup()

    def test_default_path(self) -> None:
        self.assertEqual(config_mod.config_path(), self.appdata / "minxi" / "config.json")
        self.assertEqual(config_mod.config_source()[0], "default")

    def test_env_overrides_pointer(self) -> None:
        ptr = config_mod.pointer_path()
        ptr.parent.mkdir(parents=True, exist_ok=True)
        ptr.write_text(str(self.root / "pointer.json"), encoding="utf-8")

        with mock.patch.dict(os.environ, {config_mod.ENV_CONFIG: str(self.root / "env.json")}):
            self.assertEqual(config_mod.config_path(), self.root / "env.json")
            self.assertEqual(config_mod.config_source()[0], "env")

    def test_pointer_used_when_no_env(self) -> None:
        ptr = config_mod.pointer_path()
        ptr.parent.mkdir(parents=True, exist_ok=True)
        target = self.root / "elsewhere.json"
        ptr.write_text(str(target), encoding="utf-8")
        self.assertEqual(config_mod.config_path(), target)
        self.assertEqual(config_mod.config_source()[0], "pointer")


class TestNormalizeTarget(unittest.TestCase):
    def test_plain_absolute(self) -> None:
        path, err = config_mod.normalize_target(r"D:\minxi\my.json")
        self.assertEqual(err, "")
        self.assertEqual(path, Path(r"D:\minxi\my.json"))

    def test_missing_suffix_appended(self) -> None:
        path, err = config_mod.normalize_target(r"D:\minxi\my")
        self.assertEqual(err, "")
        self.assertEqual(path.name, "my.json")

    def test_directory_gets_default_name(self) -> None:
        path, err = config_mod.normalize_target("D:\\minxi\\")
        self.assertEqual(err, "")
        self.assertEqual(path, Path(r"D:\minxi\config.json"))

    def test_wrong_suffix_rejected(self) -> None:
        _path, err = config_mod.normalize_target(r"D:\minxi\my.txt")
        self.assertIn(".json", err)

    def test_relative_rejected(self) -> None:
        _path, err = config_mod.normalize_target("config.json")
        self.assertIn("绝对路径", err)

    def test_empty_rejected(self) -> None:
        _path, err = config_mod.normalize_target("   ")
        self.assertIn("不能为空", err)


class TestRelocate(TempAppData):
    def _target(self, name: str = "custom.json") -> Path:
        return self.root / "cfg" / name

    def test_move_then_back(self) -> None:
        cfg = config_mod.Config()
        cfg.llm_model = "m1"
        target = self._target()

        ok, message, old = config_mod.relocate(target, cfg)
        self.assertTrue(ok, message)
        self.assertEqual(old, config_mod.default_config_path())
        self.assertEqual(config_mod.config_path(), target)
        self.assertEqual(config_mod.config_source()[0], "pointer")

        saved = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(saved["llm_model"], "m1")

        # 回到默认位置，指针文件必须消失
        ok, message, _ = config_mod.relocate(config_mod.default_config_path(), cfg)
        self.assertTrue(ok, message)
        self.assertFalse(config_mod.pointer_path().exists())
        self.assertEqual(config_mod.config_source()[0], "default")

    def test_old_file_is_kept(self) -> None:
        cfg = config_mod.Config()
        old_path = config_mod.default_config_path()
        old_path.parent.mkdir(parents=True, exist_ok=True)
        old_path.write_text("{}", encoding="utf-8")

        ok, message, reported = config_mod.relocate(self._target(), cfg)
        self.assertTrue(ok, message)
        self.assertEqual(reported, old_path)
        self.assertTrue(old_path.exists(), "旧配置不应被删除")

    def test_load_reads_new_location(self) -> None:
        cfg = config_mod.Config()
        cfg.llm_model = "moved-model"
        target = self._target()

        ok, message, _ = config_mod.relocate(target, cfg)
        self.assertTrue(ok, message)

        loaded = config_mod.Config.load()
        self.assertEqual(loaded.llm_model, "moved-model")

    def test_write_failure_is_reported(self) -> None:
        cfg = config_mod.Config()
        # 用一个文件当作目录，写入必然失败
        blocker = self.root / "blocker"
        blocker.write_text("x", encoding="utf-8")
        ok, message, _ = config_mod.relocate(blocker / "sub" / "x.json", cfg)
        self.assertFalse(ok)
        self.assertTrue(message)


class TestLogDir(TempAppData):
    def test_default_dir(self) -> None:
        self.assertEqual(logfile.log_dir(), self.appdata / "minxi" / "logs")
        self.assertTrue(logfile.log_path().name.startswith("minxi-"))
        self.assertTrue(logfile.log_path().suffix == ".log")

    def test_write_creates_file(self) -> None:
        target = self.root / "logs"
        logfile.set_dir(target)
        logfile.write("ok", "执行改名")
        logfile.write("error", "失败了")

        path = logfile.log_path()
        self.assertTrue(path.is_file())
        text = path.read_text(encoding="utf-8")
        self.assertIn("[OK  ] 执行改名", text)
        self.assertIn("[ERR ] 失败了", text)

    def test_write_never_raises(self) -> None:
        blocker = self.root / "blocker"
        blocker.write_text("x", encoding="utf-8")
        logfile.set_dir(blocker / "logs")  # 目录其实是个文件，必然失败
        logfile.write("info", "不该炸")  # 不抛异常即通过

    def test_config_load_syncs_log_dir(self) -> None:
        custom = self.root / "mylogs"
        cfg = config_mod.Config(log_dir=str(custom))
        cfg.save()

        config_mod.Config.load()
        self.assertEqual(logfile.log_dir(), custom)

    def test_blank_log_dir_falls_back(self) -> None:
        logfile.set_dir(self.root / "somewhere")
        cfg = config_mod.Config(log_dir="")
        cfg.save()
        config_mod.Config.load()
        self.assertEqual(logfile.log_dir(), self.appdata / "minxi" / "logs")


class TestUiScale(TempAppData):
    def test_presets(self) -> None:
        self.assertEqual(config_mod.UI_SCALE_DEFAULT, 100)
        self.assertEqual(config_mod.UI_SCALES, (100, 115, 130, 145, 160))

    def test_normalize_keeps_supported(self) -> None:
        for percent in config_mod.UI_SCALES:
            self.assertEqual(config_mod.normalize_ui_scale(percent), percent)
            self.assertEqual(config_mod.normalize_ui_scale(str(percent)), percent)

    def test_normalize_snaps_nearest_and_bad_values_fall_back(self) -> None:
        self.assertEqual(config_mod.normalize_ui_scale(110), 115)
        self.assertEqual(config_mod.normalize_ui_scale(122), 115)
        self.assertEqual(config_mod.normalize_ui_scale(123), 130)
        self.assertEqual(config_mod.normalize_ui_scale(150), 145)
        self.assertEqual(config_mod.normalize_ui_scale(155), 160)
        self.assertEqual(config_mod.normalize_ui_scale(999), 160)
        self.assertEqual(config_mod.normalize_ui_scale(10), 100)
        for bad in (None, "", "abc", [], 1.5j):
            self.assertEqual(config_mod.normalize_ui_scale(bad), 100)

    def test_scale_factor_text(self) -> None:
        self.assertEqual(config_mod.ui_scale_factor(100), "1")
        self.assertEqual(config_mod.ui_scale_factor(115), "1.15")
        self.assertEqual(config_mod.ui_scale_factor(130), "1.3")
        self.assertEqual(config_mod.ui_scale_factor(145), "1.45")
        self.assertEqual(config_mod.ui_scale_factor(160), "1.6")
        self.assertEqual(config_mod.ui_scale_factor(149), "1.45")

    def test_config_roundtrip_and_default(self) -> None:
        cfg = config_mod.Config()
        self.assertEqual(cfg.ui_scale, 100)
        self.assertEqual(cfg.ui_mode, "dark")
        self.assertEqual(cfg.dock_width, 348)
        self.assertTrue(cfg.player_resume_last)
        self.assertTrue(cfg.player_resume_episode)
        self.assertTrue(cfg.player_save_history)
        self.assertEqual(cfg.player_history_limit, 100)
        cfg.ui_scale = 145
        cfg.save()
        data = json.loads(config_mod.config_path().read_text(encoding="utf-8"))
        self.assertEqual(data["ui_scale"], 145)
        self.assertTrue(data["player_resume_episode"])
        self.assertEqual(config_mod.Config.load().ui_scale, 145)

        # 两个续播开关都能关掉并持久化（默认都为开启）
        cfg.player_resume_last = False
        cfg.player_resume_episode = False
        cfg.save()
        saved = json.loads(config_mod.config_path().read_text(encoding="utf-8"))
        self.assertFalse(saved["player_resume_last"])
        self.assertFalse(saved["player_resume_episode"])
        loaded = config_mod.Config.load()
        self.assertFalse(loaded.player_resume_last)
        self.assertFalse(loaded.player_resume_episode)

        # 观看历史开关与最大保存数量同样可关 / 可改并持久化（默认开启、100 条）
        self.assertTrue(data["player_save_history"])
        self.assertEqual(data["player_history_limit"], 100)
        cfg.player_save_history = False
        cfg.player_history_limit = 250
        cfg.player_super_resolution = "quality"
        cfg.save()
        saved = json.loads(config_mod.config_path().read_text(encoding="utf-8"))
        self.assertFalse(saved["player_save_history"])
        self.assertEqual(saved["player_history_limit"], 250)
        self.assertEqual(saved["player_super_resolution"], "quality")
        loaded = config_mod.Config.load()
        self.assertFalse(loaded.player_save_history)
        self.assertEqual(loaded.player_history_limit, 250)
        self.assertEqual(loaded.player_super_resolution, "quality")

    def test_super_resolution_default_and_invalid_normalized(self) -> None:
        cfg = config_mod.Config()
        self.assertEqual(cfg.player_super_resolution, "off")
        cfg.save()
        data = json.loads(config_mod.config_path().read_text(encoding="utf-8"))
        self.assertEqual(data["player_super_resolution"], "off")
        self.assertEqual(config_mod.Config.load().player_super_resolution, "off")

        # 旧配置缺字段 → 默认 off；坏值 / 中文标签载入时收敛
        path = config_mod.config_path()
        path.write_text('{"ui_scale": 125}', encoding="utf-8")
        self.assertEqual(config_mod.Config.load().player_super_resolution, "off")
        path.write_text('{"player_super_resolution": "效率"}', encoding="utf-8")
        self.assertEqual(config_mod.Config.load().player_super_resolution, "efficiency")
        path.write_text('{"player_super_resolution": "8k"}', encoding="utf-8")
        self.assertEqual(config_mod.Config.load().player_super_resolution, "off")

    def test_frame_gen_default_and_invalid_normalized(self) -> None:
        cfg = config_mod.Config()
        self.assertEqual(cfg.player_frame_gen, "off")
        self.assertEqual(cfg.player_frame_gen_fps, 60)
        cfg.player_frame_gen = "flow"
        cfg.player_frame_gen_fps = 90
        cfg.save()
        data = json.loads(config_mod.config_path().read_text(encoding="utf-8"))
        self.assertEqual(data["player_frame_gen"], "flow")
        self.assertEqual(data["player_frame_gen_fps"], 90)
        loaded = config_mod.Config.load()
        self.assertEqual(loaded.player_frame_gen, "flow")
        self.assertEqual(loaded.player_frame_gen_fps, 90)

        # 旧配置缺字段 → 默认 off / 60；坏值 / 中文标签载入时收敛
        path = config_mod.config_path()
        path.write_text('{"ui_scale": 125}', encoding="utf-8")
        old = config_mod.Config.load()
        self.assertEqual(old.player_frame_gen, "off")
        self.assertEqual(old.player_frame_gen_fps, 60)
        path.write_text('{"player_frame_gen": "光流", "player_frame_gen_fps": 120}', encoding="utf-8")
        loaded = config_mod.Config.load()
        self.assertEqual(loaded.player_frame_gen, "flow")
        self.assertEqual(loaded.player_frame_gen_fps, 120)
        path.write_text('{"player_frame_gen": "dlss", "player_frame_gen_fps": 144}', encoding="utf-8")
        loaded = config_mod.Config.load()
        self.assertEqual(loaded.player_frame_gen, "off")
        self.assertEqual(loaded.player_frame_gen_fps, 60)

    def test_seek_seconds_default_normalize_and_roundtrip(self) -> None:
        cfg = config_mod.Config()
        self.assertEqual(cfg.player_seek_seconds, 10)
        cfg.player_seek_seconds = 25
        cfg.save()
        data = json.loads(config_mod.config_path().read_text(encoding="utf-8"))
        self.assertEqual(data["player_seek_seconds"], 25)
        self.assertEqual(config_mod.Config.load().player_seek_seconds, 25)

        # 旧配置缺字段 → 默认 10 秒；坏值 / 越界载入时收敛到 1~600
        path = config_mod.config_path()
        path.write_text('{"ui_scale": 125}', encoding="utf-8")
        self.assertEqual(config_mod.Config.load().player_seek_seconds, 10)
        path.write_text('{"player_seek_seconds": "abc"}', encoding="utf-8")
        self.assertEqual(config_mod.Config.load().player_seek_seconds, 10)
        path.write_text('{"player_seek_seconds": 0}', encoding="utf-8")
        self.assertEqual(config_mod.Config.load().player_seek_seconds, 1)
        path.write_text('{"player_seek_seconds": 9999}', encoding="utf-8")
        self.assertEqual(config_mod.Config.load().player_seek_seconds, 600)


if __name__ == "__main__":
    unittest.main()
