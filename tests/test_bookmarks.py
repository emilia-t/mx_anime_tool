"""视频书签与标签管理核心逻辑测试：默认标签配色、全局唯一、多标签主标签与分组查询。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from minxi.core import bookmarks as bm
from minxi.core import config as config_mod


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.path = self.root / "bookmarks.json"
        self.cfg = config_mod.Config()
        self.store = bm.BookmarkStore(self.path, cfg=self.cfg)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class TestDefaults(unittest.TestCase):
    def test_default_tag_table(self) -> None:
        self.assertEqual(len(bm.DEFAULT_TAG_ORDER), 26)
        self.assertEqual(len({name for name, _ in bm.DEFAULT_TAG_GROUPS}), 7)
        expected = {
            "高燃战斗": "#FF6B35",
            "特效爆炸": "#FF3D00",
            "高能预警": "#FFA000",
            "名场面": "#FFB300",
            "神作画": "#00BFA5",
            "转场": "#00ACC1",
            "BGM神插入": "#7C4DFF",
            "声优演技": "#5C6BC0",
            "作画崩坏": "#8D6E63",
            "剧情反转": "#D81B60",
            "伏笔回收": "#8E24AA",
            "值得二刷": "#3949AB",
            "泪目": "#42A5F5",
            "催泪": "#1E88E5",
            "治愈": "#43A047",
            "致郁": "#546E7A",
            "刀": "#C62828",
            "糖": "#F06292",
            "爆笑": "#FDD835",
            "沙雕": "#FB8C00",
            "颜艺": "#9CCC65",
            "告白": "#F48FB1",
            "发糖": "#EC407A",
            "片尾彩蛋": "#6D4C41",
            "下集预告": "#78909C",
            "建议跳过": "#9E9E9E",
        }
        self.assertEqual(bm.DEFAULT_TAG_COLORS, expected)
        self.assertEqual(bm.TAG_GROUPS["高燃战斗"], "高燃/战斗")
        self.assertEqual(bm.TAG_GROUPS["建议跳过"], "功能/提示")
        # 语义预设色板包含默认标签的代表色
        palette = {hex_value for _name, hex_value in bm.PRESET_COLORS}
        self.assertIn("#FF6B35", palette)
        self.assertIn("#00BFA5", palette)
        self.assertIn("#9E9E9E", palette)
        self.assertTrue(all(bm.normalize_color(value) == value for value in palette))


class TestColorAndTime(unittest.TestCase):
    def test_normalize_color(self) -> None:
        self.assertEqual(bm.normalize_color("#ff6b35"), "#FF6B35")
        self.assertEqual(bm.normalize_color("ff6b35"), "#FF6B35")
        self.assertEqual(bm.normalize_color("#f63"), "#FF6633")
        self.assertEqual(bm.normalize_color("red"), "")
        self.assertEqual(bm.normalize_color(""), "")
        self.assertEqual(bm.normalize_color("#12345"), "")
        self.assertFalse(bm.is_valid_color("12345G"))

    def test_contrast_ink(self) -> None:
        self.assertEqual(bm.contrast_ink("#111111"), "#FFFFFF")
        self.assertEqual(bm.contrast_ink("#FDD835"), bm.DEFAULT_INK)
        self.assertEqual(bm.contrast_ink("#FF6B35"), bm.DEFAULT_INK)
        self.assertEqual(bm.contrast_ink("#8E24AA"), "#FFFFFF")
        self.assertEqual(bm.contrast_ink("not-a-color"), bm.DEFAULT_INK)

    def test_time_format_and_parse(self) -> None:
        self.assertEqual(bm.format_time(0), "00:00")
        self.assertEqual(bm.format_time(83_000), "01:23")
        self.assertEqual(bm.format_time(3_723_000), "1:02:03")
        self.assertEqual(bm.format_clock(3_723_000), "01:02:03")
        self.assertEqual(bm.parse_time_text("01:23"), 83_000)
        self.assertEqual(bm.parse_time_text("1:02:03"), 3_723_000)
        self.assertEqual(bm.parse_time_text("1：02：03"), 3_723_000)
        self.assertEqual(bm.parse_time_text("45"), 45_000)
        for bad in ("", "abc", "01:60", "1:60:00", "1:2:3:4", "-1:00"):
            self.assertIsNone(bm.parse_time_text(bad), bad)


class TestTags(_Base):
    def test_custom_tag_create_and_uniqueness(self) -> None:
        tag = self.store.create_tag("作画神回", "#123ABC")
        self.assertEqual(tag["name"], "作画神回")
        self.assertEqual(tag["color"], "#123ABC")
        names = [item["name"] for item in self.store.all_tags()]
        self.assertIn("作画神回", names)
        self.assertEqual(names[-1], "作画神回")

        # 默认标签不可重复创建（含大小写 / 空白差异）
        with self.assertRaises(ValueError) as ctx:
            self.store.create_tag(" 高燃战斗 ", "#FF0000")
        self.assertIn("唯一", str(ctx.exception))
        with self.assertRaises(ValueError):
            self.store.create_tag("bgm神插入", "#FF0000")
        # 自定义标签不可重复
        with self.assertRaises(ValueError):
            self.store.create_tag("作画神回", "#000000")
        # 名称 / 颜色校验
        with self.assertRaises(ValueError):
            self.store.create_tag("   ", "#FF0000")
        with self.assertRaises(ValueError):
            self.store.create_tag("没有颜色", "")
        with self.assertRaises(ValueError):
            self.store.create_tag("坏颜色", "red")
        with self.assertRaises(ValueError):
            self.store.create_tag("x" * 30, "#FF0000")
        self.assertEqual(len(self.store.custom_tags()), 1)

    def test_custom_tag_persists_and_can_recolor_or_delete(self) -> None:
        self.store.create_tag("作画神回", "#123ABC")
        reloaded = bm.BookmarkStore(self.path, cfg=self.cfg)
        self.assertEqual(reloaded.find_tag("作画神回")["color"], "#123ABC")
        reloaded.set_custom_tag_color("作画神回", "#FF00AA")
        self.assertEqual(reloaded.tag_color("作画神回"), "#FF00AA")
        with self.assertRaises(ValueError):
            reloaded.set_custom_tag_color("高燃战斗", "#FF00AA")
        self.assertTrue(reloaded.delete_custom_tag("作画神回"))
        self.assertIsNone(reloaded.find_tag("作画神回"))
        with self.assertRaises(ValueError):
            reloaded.delete_custom_tag("高燃战斗")

    def test_delete_custom_tag_blocked_when_used(self) -> None:
        self.store.create_tag("作画神回", "#123ABC")
        bm_id = self.store.add_bookmark("a.mkv", 1000, ["作画神回"])["id"]
        with self.assertRaises(ValueError) as ctx:
            self.store.delete_custom_tag("作画神回")
        self.assertIn("1 个书签", str(ctx.exception))
        self.store.delete_bookmark(bm_id)
        self.assertTrue(self.store.delete_custom_tag("作画神回"))

    def test_default_tag_color_configurable(self) -> None:
        self.assertEqual(self.store.tag_color("高燃战斗"), "#FF6B35")
        self.store.set_default_tag_color("高燃战斗", "#112233")
        self.assertEqual(self.store.tag_color("高燃战斗"), "#112233")
        self.assertEqual(self.cfg.bookmark_tag_colors, {"高燃战斗": "#112233"})
        tagged = [t for t in self.store.default_tags() if t["name"] == "高燃战斗"][0]
        self.assertTrue(tagged["overridden"])
        self.assertEqual(tagged["default_color"], "#FF6B35")
        # 未覆盖的默认标签保持内置默认色
        self.assertEqual(self.store.tag_color("神作画"), "#00BFA5")
        # 重新加载配置后覆盖仍生效
        fresh = bm.BookmarkStore(self.path, cfg=self.cfg)
        self.assertEqual(fresh.tag_color("高燃战斗"), "#112233")
        fresh.reset_default_tag_color("高燃战斗")
        self.assertEqual(fresh.tag_color("高燃战斗"), "#FF6B35")
        fresh.set_default_tag_color("名场面", "#FF0000")
        fresh.reset_default_tag_colors()
        self.assertEqual(fresh.tag_color("名场面"), "#FFB300")
        with self.assertRaises(ValueError):
            fresh.set_default_tag_color("不存在", "#FF0000")
        with self.assertRaises(ValueError):
            fresh.set_default_tag_color("高燃战斗", "nothex")


class TestBookmarks(_Base):
    def _add(self, **kwargs) -> dict:
        defaults = {
            "video_path": "D:/anime/Angel Beats/01.mkv",
            "position_ms": 83_000,
            "tags": ["高燃战斗", "名场面"],
            "note": "第一话高潮",
            "anime": "天使的心跳",
            "season": "第1季",
            "season_index": 1,
            "episode": "第01话",
            "work_id": "w1",
        }
        defaults.update(kwargs)
        return self.store.add_bookmark(**defaults)

    def test_add_multi_tags_and_primary_color(self) -> None:
        saved = self._add()
        self.assertTrue(saved["id"])
        self.assertEqual(saved["tags"], ["高燃战斗", "名场面"])
        self.assertEqual(saved["note"], "第一话高潮")
        marked = self.store.bookmarks_for_video("d:\\anime\\Angel Beats\\01.mkv")
        self.assertEqual(len(marked), 1)
        item = marked[0]
        self.assertEqual(item["primary_tag"], "高燃战斗")
        self.assertEqual(item["primary_color"], "#FF6B35")
        self.assertEqual([t["name"] for t in item["tag_items"]], ["高燃战斗", "名场面"])
        self.assertEqual([t["color"] for t in item["tag_items"]], ["#FF6B35", "#FFB300"])
        self.assertEqual([t["primary"] for t in item["tag_items"]], [True, False])
        self.assertEqual(item["time_text"], "01:23")
        self.assertEqual(item["clock_text"], "00:01:23")

    def test_add_validation(self) -> None:
        with self.assertRaises(ValueError):
            self._add(tags=[])
        with self.assertRaises(ValueError):
            self._add(tags=["不存在的标签"])
        with self.assertRaises(ValueError):
            self._add(video_path="")
        # 去重并保留首个顺序
        saved = self._add(tags=["神作画", "神作画", "转场"])
        self.assertEqual(saved["tags"], ["神作画", "转场"])

    def test_update_primary_tag_and_edit_fields(self) -> None:
        saved = self._add()
        updated = self.store.set_primary_tag(saved["id"], "名场面")
        self.assertEqual(updated["tags"], ["名场面", "高燃战斗"])
        self.assertEqual(updated["note"], "第一话高潮")
        marked = self.store.bookmarks_for_video(saved["video_path"])[0]
        self.assertEqual(marked["primary_color"], "#FFB300")
        # 调整主标签同时改备注 / 标签
        updated = self.store.update_bookmark(
            saved["id"], tags=["催泪", "名场面"], primary_tag="催泪", note="改成催泪"
        )
        self.assertEqual(updated["tags"], ["催泪", "名场面"])
        self.assertEqual(updated["note"], "改成催泪")
        with self.assertRaises(ValueError):
            self.store.update_bookmark(saved["id"], primary_tag="爆笑")
        with self.assertRaises(KeyError):
            self.store.update_bookmark("nope", note="x")

    def test_delete_and_filter_by_video(self) -> None:
        first = self._add(position_ms=50_000)
        second = self._add(position_ms=10_000, tags=["泪目"], note="")
        other = self._add(video_path="D:/anime/Angel Beats/02.mkv", position_ms=0)
        items = self.store.bookmarks_for_video("D:/anime/Angel Beats/01.mkv")
        self.assertEqual([item["id"] for item in items], [second["id"], first["id"]])
        self.assertEqual(self.store.bookmarks_for_video("D:/anime/Angel Beats/02.mkv")[0]["id"], other["id"])
        self.assertTrue(self.store.delete_bookmark(first["id"]))
        self.assertFalse(self.store.delete_bookmark(first["id"]))
        self.assertEqual(len(self.store.bookmarks_for_video("D:/anime/Angel Beats/01.mkv")), 1)

    def test_persistence_roundtrip(self) -> None:
        self.store.create_tag("作画神回", "#123ABC")
        saved = self._add(tags=["作画神回", "高燃战斗"])
        fresh = bm.BookmarkStore(self.path, cfg=self.cfg)
        items = fresh.bookmarks_for_video(saved["video_path"])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["tags"], ["作画神回", "高燃战斗"])
        self.assertEqual(items[0]["primary_color"], "#123ABC")
        self.assertEqual(items[0]["note"], "第一话高潮")
        self.assertEqual(items[0]["anime"], "天使的心跳")
        self.assertEqual(fresh.custom_tags()[0]["name"], "作画神回")

    def test_corrupted_file_is_empty(self) -> None:
        self.path.write_text("{not json", encoding="utf-8")
        store = bm.BookmarkStore(self.path, cfg=self.cfg)
        self.assertEqual(store.bookmarks(), [])
        self.assertEqual(store.default_tags()[0]["name"], "高燃战斗")

    def test_grouped_hierarchy_and_filters(self) -> None:
        self._add(position_ms=83_000, tags=["高燃战斗", "名场面"], note="第一话高潮")
        self._add(position_ms=1_200_000, tags=["神作画"], note="第二话作画")
        self._add(
            video_path="D:/anime/Angel Beats S2/01.mkv",
            anime="天使的心跳",
            season="第2季",
            season_index=2,
            episode="第01话",
            position_ms=10_000,
            tags=["泪目"],
            note="第二季开篇",
        )
        self._add(
            video_path="D:/anime/Clannad/01.mkv",
            anime="Clannad",
            season="第1季",
            season_index=1,
            episode="第01话",
            position_ms=5_000,
            tags=["治愈"],
            note="",
        )
        groups = self.store.grouped()
        self.assertEqual([group["anime"] for group in groups], ["Clannad", "天使的心跳"])
        angel = groups[1]
        self.assertEqual(angel["count"], 3)
        self.assertEqual([s["season"] for s in angel["seasons"]], ["第1季", "第2季"])
        self.assertEqual(angel["seasons"][0]["count"], 2)
        self.assertEqual(
            [b["position_ms"] for b in angel["seasons"][0]["bookmarks"]],
            [83_000, 1_200_000],
        )
        self.assertEqual(angel["seasons"][1]["count"], 1)

        # 关键词：备注 / 标签 / 动漫 / 时间点
        self.assertEqual(self.store.grouped(query="作画")[0]["count"], 1)
        self.assertEqual(self.store.grouped(query="Clannad")[0]["anime"], "Clannad")
        self.assertEqual(self.store.grouped(query="天使")[0]["anime"], "天使的心跳")
        self.assertEqual(self.store.grouped(query="01:23")[0]["count"], 1)
        self.assertEqual(self.store.grouped(query="泪目")[0]["seasons"][0]["season"], "第2季")
        self.assertEqual(self.store.grouped(query="没有这个"), [])
        # 标签筛选
        filtered = self.store.grouped(tag="名场面")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["count"], 1)
        self.assertEqual(filtered[0]["seasons"][0]["bookmarks"][0]["note"], "第一话高潮")
        self.assertEqual(self.store.grouped(tag="不存在"), [])

    def test_tag_counts_and_stats(self) -> None:
        self._add()
        self._add(tags=["名场面", "神作画"])
        counts = self.store.tag_counts()
        self.assertEqual(counts, {"高燃战斗": 1, "名场面": 2, "神作画": 1})
        stats = self.store.stats()
        self.assertEqual(stats["bookmarks"], 2)
        self.assertEqual(stats["anime"], 1)
        self.assertEqual(stats["seasons"], 1)

    def test_default_color_override_applies_to_decorations(self) -> None:
        saved = self._add(tags=["高燃战斗", "名场面"])
        self.store.set_default_tag_color("高燃战斗", "#000000")
        marked = self.store.bookmarks_for_video(saved["video_path"])[0]
        self.assertEqual(marked["primary_color"], "#000000")
        self.assertEqual(marked["tag_items"][1]["color"], "#FFB300")


class TestGroups(_Base):
    def _add(self, **kwargs) -> dict:
        defaults = {
            "video_path": "D:/anime/Angel Beats/01.mkv",
            "position_ms": 83_000,
            "tags": ["高燃战斗"],
            "note": "",
            "anime": "天使的心跳",
            "season": "第1季",
            "season_index": 1,
            "episode": "第01话",
            "work_id": "w1",
        }
        defaults.update(kwargs)
        return self.store.add_bookmark(**defaults)

    def test_group_create_validation_and_persistence(self) -> None:
        created = self.store.create_group(" 名场面 ")
        self.assertEqual(created["name"], "名场面")
        self.assertEqual([g["name"] for g in self.store.groups()], ["名场面"])
        for bad, keyword in (
            ("   ", "不能为空"),
            ("未分组", "保留"),
            ("名场面", "已存在"),
            ("x" * 20, "最多"),
        ):
            with self.assertRaises(ValueError) as ctx:
                self.store.create_group(bad)
            self.assertIn(keyword, str(ctx.exception))
        reloaded = bm.BookmarkStore(self.path, cfg=self.cfg)
        self.assertEqual([g["name"] for g in reloaded.groups()], ["名场面"])

    def test_group_assignment_filter_and_grouped_view(self) -> None:
        self.store.create_group("名场面")
        self.store.create_group("待重温")
        first = self._add(group="名场面", note="第一话高潮")
        second = self._add(
            video_path="D:/anime/Angel Beats/02.mkv",
            position_ms=1_200_000,
            tags=["神作画"],
            anime="天使的心跳",
            season="第1季",
            season_index=1,
            episode="第02话",
            group="待重温",
        )
        third = self._add(
            video_path="D:/anime/Clannad/01.mkv",
            position_ms=5_000,
            tags=["治愈"],
            anime="Clannad",
            season="第1季",
            season_index=1,
            episode="第01话",
        )
        self.assertEqual(first["group"], "名场面")
        self.assertEqual(second["group"], "待重温")
        self.assertEqual(third["group"], "")
        self.assertEqual(
            [(g["name"], g["count"]) for g in self.store.groups()],
            [("名场面", 1), ("待重温", 1)],
        )
        with self.assertRaises(ValueError):
            self._add(group="不存在")

        # 按分组筛选：动漫分组视图与按分组聚合视图都生效
        filtered = self.store.grouped(group="名场面")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["seasons"][0]["bookmarks"][0]["id"], first["id"])
        ungrouped = self.store.grouped(group=bm.UNGROUPED_GROUP)
        self.assertEqual(ungrouped[0]["anime"], "Clannad")
        # 关键词同时匹配分组名
        self.assertEqual(self.store.grouped(query="待重温")[0]["count"], 1)

        by_group = self.store.grouped_by_group()
        self.assertEqual([g["group"] for g in by_group], ["名场面", "待重温", bm.UNGROUPED_GROUP])
        self.assertEqual([g["count"] for g in by_group], [1, 1, 1])
        self.assertEqual(by_group[0]["bookmarks"][0]["id"], first["id"])
        self.assertEqual(by_group[2]["bookmarks"][0]["anime"], "Clannad")
        self.assertEqual(
            [g["group"] for g in self.store.grouped_by_group(group="待重温")],
            ["待重温"],
        )
        stats = self.store.stats()
        self.assertEqual(stats["groups"], 2)
        self.assertEqual(stats["ungrouped"], 1)

        # 修改 / 清空分组
        updated = self.store.update_bookmark(first["id"], group="待重温")
        self.assertEqual(updated["group"], "待重温")
        cleared = self.store.update_bookmark(first["id"], group="")
        self.assertEqual(cleared["group"], "")
        with self.assertRaises(ValueError):
            self.store.update_bookmark(first["id"], group="不存在")

    def test_group_rename_and_delete(self) -> None:
        self.store.create_group("名场面")
        self.store.create_group("待重温")
        first = self._add(group="名场面")
        renamed = self.store.rename_group("名场面", "神回")
        self.assertEqual(renamed["name"], "神回")
        self.assertEqual(self.store.get_bookmark(first["id"])["group"], "神回")
        self.assertEqual([g["name"] for g in self.store.groups()], ["神回", "待重温"])
        with self.assertRaises(ValueError):
            self.store.rename_group("神回", "待重温")
        with self.assertRaises(ValueError):
            self.store.rename_group("没有", "新名")

        self.assertTrue(self.store.delete_group("神回"))
        self.assertEqual(self.store.get_bookmark(first["id"])["group"], "")
        self.assertEqual([g["name"] for g in self.store.groups()], ["待重温"])
        with self.assertRaises(ValueError):
            self.store.delete_group("神回")

    def test_load_auto_registers_referenced_group(self) -> None:
        self.path.write_text(
            '{"version": 1, "groups": [], "custom_tags": [], "bookmarks": ['
            '{"id": "bm-x", "video_path": "a.mkv", "position_ms": 1000, '
            '"tags": ["泪目"], "group": "复习"}]}',
            encoding="utf-8",
        )
        store = bm.BookmarkStore(self.path, cfg=self.cfg)
        self.assertEqual([g["name"] for g in store.groups()], ["复习"])
        # 旧字符串 id 在加载时迁移为整数 id（从 1 开始）
        self.assertEqual(store.get_bookmark(1)["group"], "复习")
        self.assertEqual(store.bookmarks()[0]["id"], 1)

    def test_ids_are_auto_increment_integers(self) -> None:
        first = self._add(position_ms=1000)
        second = self._add(position_ms=2000)
        third = self._add(position_ms=3000)
        self.assertEqual([first["id"], second["id"], third["id"]], [1, 2, 3])
        for item in (first, second, third):
            self.assertIs(type(item["id"]), int)

        # 删除后新增：id 继续递增、不回收已用过的号
        self.assertTrue(self.store.delete_bookmark(third["id"]))
        fourth = self._add(position_ms=4000)
        self.assertEqual(fourth["id"], 4)
        self.assertTrue(self.store.delete_bookmark(second["id"]))
        fifth = self._add(position_ms=5000)
        self.assertEqual(fifth["id"], 5)

        reloaded = bm.BookmarkStore(self.path, cfg=self.cfg)
        self.assertEqual([item["id"] for item in reloaded.bookmarks()], [1, 4, 5])
        self.assertEqual(reloaded.data["next_id"], 6)
        sixth = reloaded.add_bookmark(
            "D:/anime/Angel Beats/01.mkv", 6000, ["泪目"], anime="天使的心跳"
        )
        self.assertEqual(sixth["id"], 6)

    def test_legacy_bookmarks_get_integer_ids(self) -> None:
        self.path.write_text(
            '{"version": 1, "groups": [], "custom_tags": [], "bookmarks": ['
            '{"id": "bm-aaaa", "video_path": "a.mkv", "position_ms": 1000, "tags": ["泪目"]},'
            '{"id": "bm-bbbb", "video_path": "a.mkv", "position_ms": 2000, "tags": ["治愈"]}'
            "]}",
            encoding="utf-8",
        )
        store = bm.BookmarkStore(self.path, cfg=self.cfg)
        self.assertEqual([item["id"] for item in store.bookmarks()], [1, 2])
        self.assertTrue(all(type(item["id"]) is int for item in store.bookmarks()))
        added = store.add_bookmark("a.mkv", 3000, ["泪目"])
        self.assertEqual(added["id"], 3)
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("bm-", raw)
        self.assertIn('"next_id": 4', raw)
        again = bm.BookmarkStore(self.path, cfg=self.cfg)
        self.assertEqual([item["id"] for item in again.bookmarks()], [1, 2, 3])

    def test_invalid_and_duplicate_ids_are_reassigned(self) -> None:
        self.path.write_text(
            '{"version": 1, "custom_tags": [], "bookmarks": ['
            '{"id": 5, "video_path": "a.mkv", "position_ms": 1000, "tags": ["泪目"]},'
            '{"id": 5, "video_path": "a.mkv", "position_ms": 2000, "tags": ["泪目"]},'
            '{"id": "bad", "video_path": "a.mkv", "position_ms": 3000, "tags": ["泪目"]}'
            "]}",
            encoding="utf-8",
        )
        store = bm.BookmarkStore(self.path, cfg=self.cfg)
        self.assertEqual([item["id"] for item in store.bookmarks()], [5, 6, 7])
        self.assertEqual(store.add_bookmark("a.mkv", 4000, ["泪目"])["id"], 8)

    def test_get_and_delete_reject_invalid_ids(self) -> None:
        saved = self._add()
        self.assertEqual(saved["id"], 1)
        self.assertIsNone(self.store.get_bookmark("bm-x"))
        self.assertIsNone(self.store.get_bookmark(0))
        self.assertFalse(self.store.delete_bookmark("bm-x"))
        self.assertEqual(len(self.store.bookmarks()), 1)
        # 兼容数字字符串形式的 id 查找
        self.assertEqual(self.store.get_bookmark("1")["id"], 1)


class TestTagGroups(_Base):
    def test_tag_group_create_validation_and_persistence(self) -> None:
        created = self.store.create_tag_group(" 我喜欢的 ")
        self.assertEqual(created["name"], "我喜欢的")
        self.assertEqual(created["count"], 0)
        self.assertEqual([g["name"] for g in self.store.tag_groups()], ["我喜欢的"])
        self.assertEqual(
            self.store.tag_group_names(),
            [
                "高燃/战斗",
                "作画/演出",
                "剧情/叙事",
                "情绪/感受",
                "搞笑/梗",
                "恋爱/关系",
                "功能/提示",
                "我喜欢的",
                bm.CUSTOM_GROUP,
            ],
        )
        for bad, keyword in (
            ("   ", "不能为空"),
            ("自定义", "保留"),
            ("高燃/战斗", "内置"),
            ("我喜欢的", "已存在"),
            ("x" * 13, "最多"),
        ):
            with self.assertRaises(ValueError) as ctx:
                self.store.create_tag_group(bad)
            self.assertIn(keyword, str(ctx.exception))
        self.assertEqual(self.store.stats()["tag_groups"], 1)
        reloaded = bm.BookmarkStore(self.path, cfg=self.cfg)
        self.assertEqual([g["name"] for g in reloaded.tag_groups()], ["我喜欢的"])

    def test_custom_tag_group_assignment_and_move(self) -> None:
        self.store.create_tag_group("我喜欢的")
        self.store.create_tag_group("剧情神回")
        self.store.create_tag("作画神回", "#123ABC", group="我喜欢的")
        self.store.create_tag("神转折", "#AA3366", group="剧情/叙事")
        self.store.create_tag("随便记", "#3388AA")
        self.store.create_tag("显式自定义", "#3388AA", group=bm.CUSTOM_GROUP)

        self.assertEqual(self.store.find_tag("作画神回")["group"], "我喜欢的")
        self.assertEqual(self.store.find_tag("神转折")["group"], "剧情/叙事")
        self.assertEqual(self.store.find_tag("随便记")["group"], bm.CUSTOM_GROUP)
        self.assertEqual(
            [(g["name"], g["count"]) for g in self.store.tag_groups()],
            [("我喜欢的", 1), ("剧情神回", 0)],
        )
        with self.assertRaises(ValueError):
            self.store.create_tag("坏分组", "#123456", group="不存在")

        # 持久化后分组保留
        reloaded = bm.BookmarkStore(self.path, cfg=self.cfg)
        self.assertEqual(reloaded.find_tag("作画神回")["group"], "我喜欢的")
        self.assertEqual(reloaded.find_tag("神转折")["group"], "剧情/叙事")

        # 自定义标签改组：到其他自定义分组、到内置分组、回到自定义
        moved = self.store.set_custom_tag_group("作画神回", "剧情神回")
        self.assertEqual(moved["group"], "剧情神回")
        self.assertEqual(
            [(g["name"], g["count"]) for g in self.store.tag_groups()],
            [("我喜欢的", 0), ("剧情神回", 1)],
        )
        self.assertEqual(self.store.set_custom_tag_group("作画神回", "情绪/感受")["group"], "情绪/感受")
        self.assertEqual(self.store.set_custom_tag_group("作画神回", "")["group"], "")
        self.assertEqual(self.store.find_tag("作画神回")["group"], bm.CUSTOM_GROUP)
        with self.assertRaises(ValueError):
            self.store.set_custom_tag_group("高燃战斗", "我喜欢的")
        with self.assertRaises(ValueError):
            self.store.set_custom_tag_group("作画神回", "不存在")
        with self.assertRaises(ValueError):
            self.store.set_custom_tag_group("没有这个标签", "我喜欢的")

    def test_tag_group_rename_and_delete(self) -> None:
        self.store.create_tag_group("我喜欢的")
        self.store.create_tag_group("剧情神回")
        self.store.create_tag("作画神回", "#123ABC", group="我喜欢的")
        self.assertEqual(self.store.rename_tag_group("我喜欢的", "神作收藏")["name"], "神作收藏")
        self.assertEqual(self.store.find_tag("作画神回")["group"], "神作收藏")
        self.assertEqual([g["name"] for g in self.store.tag_groups()], ["神作收藏", "剧情神回"])
        for old, new, keyword in (
            ("神作收藏", "剧情神回", "已存在"),
            ("神作收藏", "高燃/战斗", "内置"),
            ("神作收藏", "自定义", "保留"),
            ("没有", "新名", "不存在"),
            ("神作收藏", "x" * 13, "最多"),
        ):
            with self.assertRaises(ValueError) as ctx:
                self.store.rename_tag_group(old, new)
            self.assertIn(keyword, str(ctx.exception))
        with self.assertRaises(ValueError):
            self.store.rename_tag_group("高燃/战斗", "改名")

        # 删除分组只把组内标签移回「自定义」，不删标签
        self.assertTrue(self.store.delete_tag_group("神作收藏"))
        self.assertEqual(self.store.find_tag("作画神回")["group"], bm.CUSTOM_GROUP)
        self.assertEqual([g["name"] for g in self.store.tag_groups()], ["剧情神回"])
        self.assertEqual(len(self.store.custom_tags()), 1)
        with self.assertRaises(ValueError):
            self.store.delete_tag_group("神作收藏")

    def test_load_normalizes_tag_groups(self) -> None:
        self.path.write_text(
            '{"version": 1, "tag_groups": ['
            '{"name": "高燃/战斗"}, {"name": "自定义"}, {"name": "新分组"}, '
            '{"name": "新分组"}, {"name": "这个标签分组名字实在是太长了"}], '
            '"custom_tags": ['
            '{"name": "甲", "color": "#112233", "group": "新分组"}, '
            '{"name": "乙", "color": "#112233", "group": "自定义"}, '
            '{"name": "丙", "color": "#112233", "group": "高燃/战斗"}, '
            '{"name": "丁", "color": "#112233", "group": "未登记组"}, '
            '{"name": "戊", "color": "#112233", "group": "这真的是一个超长的标签分组名称"}, '
            '{"name": "己", "color": "#112233", "group": ""}], '
            '"bookmarks": []}',
            encoding="utf-8",
        )
        store = bm.BookmarkStore(self.path, cfg=self.cfg)
        self.assertEqual([g["name"] for g in store.tag_groups()], ["新分组", "未登记组"])
        groups = {tag["name"]: tag["group"] for tag in store.custom_tags()}
        self.assertEqual(
            groups,
            {
                "甲": "新分组",
                "乙": bm.CUSTOM_GROUP,
                "丙": "高燃/战斗",
                "丁": "未登记组",
                "戊": bm.CUSTOM_GROUP,
                "己": bm.CUSTOM_GROUP,
            },
        )
        self.assertEqual([g["name"] for g in store.tag_groups()], ["新分组", "未登记组"])


if __name__ == "__main__":
    unittest.main()
