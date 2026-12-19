"""AI 批量改名：展开目录、逐个复核、执行与互换。全部离线，模型用假响应。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from minxi.core import airename, journal as journal_mod, llm


def fake(names: list[str]) -> dict:
    return {
        "renames": [
            {"index": index + 1, "name": name, "reason": "测试"}
            for index, name in enumerate(names)
        ]
    }


class AirenameCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = llm.LlmConfig(api_key="test", model="deepseek-chat", max_items=10)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def touch(self, name: str, text: str = "x") -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path


class TestExpand(AirenameCase):
    def test_directory_is_expanded_recursively(self) -> None:
        sub = self.root / "作品" / "第一季"
        sub.mkdir(parents=True)
        self.touch("作品/01.ass")
        (sub / "02.ass").write_text("x", encoding="utf-8")
        (self.root / "作品" / "cover.jpg").write_text("x", encoding="utf-8")

        files = airename.expand([self.root / "作品"])
        # 先按所在目录分组，目录内按自然序——和资源管理器看到的顺序一致
        self.assertEqual([p.name for p in files], ["01.ass", "cover.jpg", "02.ass"])

    def test_first_level_only_when_not_recursive(self) -> None:
        sub = self.root / "第一季"
        sub.mkdir()
        self.touch("顶层.ass")
        (sub / "子层.ass").write_text("x", encoding="utf-8")

        files = airename.expand([self.root], recursive=False)
        self.assertEqual([p.name for p in files], ["顶层.ass"])

    def test_hidden_files_and_duplicates_are_skipped(self) -> None:
        self.touch(".hidden.ass")
        path = self.touch("a.ass")
        files = airename.expand([path, self.root])
        self.assertEqual([p.name for p in files], ["a.ass"])

    def test_missing_entry_is_ignored(self) -> None:
        self.assertEqual(airename.expand([self.root / "nope"]), [])

    def test_exts_filter_keeps_only_picked_types(self) -> None:
        self.touch("01.ass")
        self.touch("01.mkv")
        self.touch("config.ini")
        self.touch("无后缀")

        files = airename.expand([self.root], exts=[".ass", "none"])
        self.assertEqual(sorted(p.name for p in files), ["01.ass", "无后缀"])

    def test_exts_filter_with_empty_list_keeps_nothing(self) -> None:
        self.touch("01.ass")
        self.assertEqual(airename.expand([self.root], exts=[]), [])


class TestFileTypes(AirenameCase):
    def test_normalize_ext_accepts_common_spellings(self) -> None:
        self.assertEqual(airename.normalize_ext("ASS"), ".ass")
        self.assertEqual(airename.normalize_ext(".Ass"), ".ass")
        self.assertEqual(airename.normalize_ext(" .ass "), ".ass")
        self.assertEqual(airename.normalize_ext("none"), "")
        self.assertEqual(airename.normalize_ext(""), "")
        self.assertEqual(airename.normalize_ext(airename.NO_EXT_LABEL), "")

    def test_ext_cli_value_round_trips(self) -> None:
        for ext in (".ass", ".mkv", ""):
            self.assertEqual(
                airename.normalize_ext(airename.ext_cli_value(ext)), ext
            )

    def test_scan_types_counts_and_sorts(self) -> None:
        self.touch("a.ass")
        self.touch("b.ass")
        self.touch("c.MKV")
        self.touch("d")
        files = airename.expand([self.root])
        types = airename.scan_types(files)
        self.assertEqual(types[0], (".ass", 2))
        self.assertIn((".mkv", 1), types)
        self.assertIn(("", 1), types)
        # 数量相同按类型名排，结果是稳定的
        self.assertEqual(types, sorted(types, key=lambda item: (-item[1], item[0])))

    def test_config_files_are_unchecked_by_default(self) -> None:
        self.assertFalse(airename.default_checked(".ini"))
        self.assertFalse(airename.default_checked(".yaml"))
        self.assertFalse(airename.default_checked(".config"))
        self.assertTrue(airename.default_checked(".ass"))
        self.assertTrue(airename.default_checked(".mkv"))
        self.assertTrue(airename.default_checked(""))


class TestDiffNames(AirenameCase):
    """名称差异：拼回去必须严格还原旧名 / 新名，界面全靠它上色。"""

    def rebuild(self, segments, kind: str) -> str:
        return "".join(text for k, text in segments if k != kind)

    def assert_round_trip(self, old: str, new: str) -> list[tuple[str, str]]:
        segments = airename.diff_names(old, new)
        self.assertEqual(self.rebuild(segments, airename.DIFF_ADD), old)
        self.assertEqual(self.rebuild(segments, airename.DIFF_DEL), new)
        kinds = [kind for kind, text in segments if text]
        # 相邻同类片段必须合并，否则界面会出现无意义的色块边界
        self.assertEqual(kinds, [k for i, k in enumerate(kinds) if i == 0 or k != kinds[i - 1]])
        return segments

    def test_identical_name_has_one_same_segment(self) -> None:
        self.assertEqual(
            airename.diff_names("a.ass", "a.ass"), [(airename.DIFF_SAME, "a.ass")]
        )
        self.assertEqual(airename.diff_names("", ""), [])

    def test_prefix_insertion_keeps_old_name_intact(self) -> None:
        segments = self.assert_round_trip("01.ass", "异世界舅舅 01.ass")
        self.assertEqual(
            segments,
            [
                (airename.DIFF_ADD, "异世界舅舅 "),
                (airename.DIFF_SAME, "01.ass"),
            ],
        )

    def test_middle_replacement_is_del_then_add(self) -> None:
        segments = self.assert_round_trip("ab.sc.ass", "ax.sc.ass")
        self.assertIn((airename.DIFF_DEL, "b"), segments)
        self.assertIn((airename.DIFF_ADD, "x"), segments)
        self.assertEqual(segments[0], (airename.DIFF_SAME, "a"))
        self.assertEqual(segments[-1], (airename.DIFF_SAME, ".sc.ass"))

    def test_bracket_removal_only_marks_removed_part(self) -> None:
        old = "[DBD-Raws][Isekai Ojisan][01][1080p].ass"
        new = "[Isekai Ojisan][01][1080p].ass"
        segments = self.assert_round_trip(old, new)
        deleted = "".join(t for k, t in segments if k == airename.DIFF_DEL)
        self.assertIn("DBD-Raws", deleted)
        self.assertNotIn(airename.DIFF_ADD, [kind for kind, _text in segments])

    def test_suffix_swap_is_flagged(self) -> None:
        segments = self.assert_round_trip("01.scjp.ass", "01.chs.ass")
        # 中间的 c 被夹在两处修改之间，合并成整块，不要碎成 s / c / jp / hs
        self.assertEqual(
            segments,
            [
                (airename.DIFF_SAME, "01."),
                (airename.DIFF_DEL, "scjp"),
                (airename.DIFF_ADD, "chs"),
                (airename.DIFF_SAME, ".ass"),
            ],
        )

    def test_round_trip_on_messy_pairs(self) -> None:
        for old, new in (
            ("作品名 第01話 [1080p].mkv", "第01話 作品名 [1080p].mkv"),
            ("abc", "cba"),
            ("aaa.ass", "aaaa.ass"),
            ("日本語のファイル.srt", "日本語ファイル.srt"),
            (
                "非常非常长的作品名字" * 6 + " 第01話 [1080p].ass",
                "很长的名字" + " 第01話 [1080p].ass",
            ),
        ):
            self.assert_round_trip(old, new)

    def test_very_long_names_fall_back_to_whole_replace(self) -> None:
        old = "旧" * 300
        new = "新" * 300
        self.assertEqual(
            airename.diff_names(old, new),
            [(airename.DIFF_DEL, old), (airename.DIFF_ADD, new)],
        )


class TestReplaceRules(AirenameCase):
    """需求能读成「把 A 换成 B」时走本地字面替换，不调模型。"""

    def test_user_reported_need_keeps_brackets_out(self) -> None:
        # 线上问题回归：模型只换了括号里的字，方括号留着成了 `[ Foo ]`
        name = "[FLsnow][Gekkan_Shoujo_Nozaki-kun][02][BDRIP][AVC_FLAC].mkv"
        paths = [self.touch(name)]
        need = '将"[Gekkan_Shoujo_Nozaki-kun]"替换为" Gekkan Shoujo Nozaki-kun "'
        plan = airename.analyze(paths, need, self.cfg)
        proposal = plan.proposals[0]
        self.assertEqual(
            proposal.new_name,
            "[FLsnow] Gekkan Shoujo Nozaki-kun [02][BDRIP][AVC_FLAC].mkv",
        )
        self.assertNotIn("[ Gekkan", proposal.new_name)
        self.assertEqual(proposal.status, airename.STATUS_READY)
        self.assertTrue(plan.local)

    def test_local_path_never_calls_model(self) -> None:
        paths = [self.touch("[A][01].mkv")]
        with mock.patch.object(
            llm, "request_json", side_effect=AssertionError("不该调用模型")
        ):
            plan = airename.analyze(paths, '把"[A]"换成"B"', self.cfg)
        self.assertEqual(plan.proposals[0].new_name, "B[01].mkv")
        self.assertTrue(plan.local)

    def test_local_path_works_without_ai_config(self) -> None:
        # 纯替换不需要模型，没配接口也该能用
        paths = [self.touch("[A][01].mkv")]
        plan = airename.analyze(paths, '把"[A]"换成"B"', llm.LlmConfig())
        self.assertEqual(plan.error, "")
        self.assertEqual(plan.proposals[0].new_name, "B[01].mkv")

    def test_unmatched_file_is_skipped_not_same(self) -> None:
        hit = self.touch("[A][01].mkv")
        miss = self.touch("nothing.mkv")
        plan = airename.analyze([hit, miss], '把"[A]"换成"B"', self.cfg)
        by_name = {p.source.name: p for p in plan.proposals}
        self.assertEqual(by_name["[A][01].mkv"].status, airename.STATUS_READY)
        self.assertEqual(by_name["nothing.mkv"].status, airename.STATUS_SKIP)
        self.assertIn("没有要替换", by_name["nothing.mkv"].detail)

    def test_suffix_mismatch_from_rule_is_invalid(self) -> None:
        # 需求里改了后缀：不偷偷改后缀，直接判无效说明原因
        paths = [self.touch("[A]01.mkv"), self.touch("[A]02.mkv")]
        plan = airename.analyze(paths, '把".mkv"换成".mp4"', self.cfg)
        proposal = plan.proposals[0]
        self.assertEqual(proposal.status, airename.STATUS_INVALID)
        self.assertEqual(proposal.new_name, "[A]01.mkv")
        self.assertIn(".mkv", proposal.detail)

    def test_rule_may_include_suffix_when_it_keeps_it(self) -> None:
        paths = [self.touch("[A][01].mkv"), self.touch("[A]02.mkv")]
        plan = airename.analyze(paths, '把"[A][01].mkv"换成"X.mkv"', self.cfg)
        by_name = {p.source.name: p for p in plan.proposals}
        self.assertEqual(by_name["[A][01].mkv"].new_name, "X.mkv")
        self.assertEqual(by_name["[A][01].mkv"].status, airename.STATUS_READY)
        self.assertEqual(by_name["[A]02.mkv"].status, airename.STATUS_SKIP)

    def test_quoted_spaces_are_kept_as_written(self) -> None:
        paths = [self.touch("01.mkv")]
        plan = airename.analyze(paths, '把"1"换成" 1 "', self.cfg)
        self.assertEqual(plan.proposals[0].new_name, "0 1 .mkv")

    def test_no_hit_falls_back_to_model(self) -> None:
        paths = [self.touch("x.ass")]
        with mock.patch.object(
            llm, "request_json", return_value=(fake(["新名字.ass"]), False)
        ) as patched:
            plan = airename.analyze(paths, '把"不存在"换成"B"', self.cfg)
        patched.assert_called_once()
        self.assertEqual(plan.proposals[0].new_name, "新名字.ass")
        self.assertFalse(plan.local)

    def test_local_plan_still_reviews_illegal_characters(self) -> None:
        paths = [self.touch("[A]01.mkv")]
        plan = airename.analyze(paths, '把"[A]"换成"B:C"', self.cfg)
        proposal = plan.proposals[0]
        self.assertEqual(proposal.status, airename.STATUS_INVALID)
        self.assertEqual(proposal.new_name, "[A]01.mkv")

    def test_target_occupied_by_unmatched_file_is_conflict(self) -> None:
        # [A]1 → [B]1，但 [B]1 本身没命中规则、不会挪走 → 真冲突
        paths = [self.touch("[A]1.mkv"), self.touch("[B]1.mkv")]
        plan = airename.analyze(paths, '把"[A]"换成"[B]"', self.cfg)
        by_name = {p.source.name: p for p in plan.proposals}
        self.assertEqual(by_name["[B]1.mkv"].status, airename.STATUS_SKIP)
        self.assertEqual(by_name["[A]1.mkv"].status, airename.STATUS_CONFLICT)
        self.assertIn("已存在", by_name["[A]1.mkv"].detail)

    def test_duplicate_targets_in_one_batch_are_conflict(self) -> None:
        # 两条规则把两个文件换成同一个名字，都应该被判冲突
        paths = [self.touch("x1.mkv"), self.touch("x2.mkv")]
        need = '把"x1"换成"z"，把"x2"换成"z"'
        plan = airename.analyze(paths, need, self.cfg)
        self.assertEqual(
            [p.status for p in plan.proposals],
            [airename.STATUS_CONFLICT, airename.STATUS_CONFLICT],
        )

    def test_parse_variants(self) -> None:
        cases = {
            '把 "sc" 换成 "chs"': ("sc", "chs"),
            '用"作品名"替换"OLD"': ("OLD", "作品名"),
            '"Foo" -> "Bar"': ("Foo", "Bar"),
            "把 _ 都换成空格": ("_", "空格"),
            "将「作品名」替换为「○○」": ("作品名", "○○"),
        }
        for need, (old, new) in cases.items():
            rules = airename.parse_replace_rules(need)
            self.assertEqual([(r.old, r.new) for r in rules], [(old, new)], need)

    def test_parse_ignores_non_replace_needs(self) -> None:
        for need in ("去掉所有方括号", "在文件名前面加上作品名", "补上作品名", ""):
            self.assertEqual(airename.parse_replace_rules(need), [], need)

    def test_parse_accepts_multi_clause_rules(self) -> None:
        rules = airename.parse_replace_rules("把A换成B，把C换成D")
        self.assertEqual([(r.old, r.new) for r in rules], [("A", "B"), ("C", "D")])

    def test_parse_rejects_two_verbs_in_one_clause(self) -> None:
        # 一句里两个连接词且没有停顿，切不准：宁可不认
        self.assertEqual(airename.parse_replace_rules("把A换成B或者C换成D"), [])

    def test_parse_does_not_eat_name_start(self) -> None:
        # 「对马岛之魂」「京都」「首都」开头那个字是名字本身，剥掉就会改错文件
        for need, old in (
            ("把对马岛之魂换成Ghost", "对马岛之魂"),
            ("把京都替换为Kyoto", "京都"),
            ("把首都换成X", "首都"),
        ):
            rules = airename.parse_replace_rules(need)
            self.assertEqual(rules[0].old, old, need)

    def test_standalone_adverb_is_dropped(self) -> None:
        # 前面带空格的「都」才是副词
        rules = airename.parse_replace_rules("把 _ 都换成空格")
        self.assertEqual((rules[0].old, rules[0].new), ("_", "空格"))

    def test_parse_gives_up_when_other_actions_are_asked_for(self) -> None:
        # 既有替换又要删东西，本地只做替换会漏掉一半意图
        for need in ("把 _ 换成 - 再把 [ 去掉", "去掉所有方括号，把空格换成下划线"):
            self.assertEqual(airename.parse_replace_rules(need), [], need)


class TestAnalyze(AirenameCase):
    def test_valid_names_become_ready(self) -> None:
        paths = [self.touch("x.ass"), self.touch("y.ass")]
        payload = fake(["异世界舅舅 第01話.ass", "异世界舅舅 第02話.ass"])
        with mock.patch.object(llm, "request_json", return_value=(payload, False)):
            plan = airename.analyze(paths, "补上作品名", self.cfg)
        self.assertEqual(plan.error, "")
        self.assertEqual([p.new_name for p in plan.proposals],
                         ["异世界舅舅 第01話.ass", "异世界舅舅 第02話.ass"])
        self.assertTrue(all(p.status == airename.STATUS_READY for p in plan.proposals))

    def test_missing_suffix_is_filled_from_source(self) -> None:
        paths = [self.touch("x.ass")]
        with mock.patch.object(llm, "request_json", return_value=(fake(["新名字"]), False)):
            plan = airename.analyze(paths, "改名", self.cfg)
        self.assertEqual(plan.proposals[0].new_name, "新名字.ass")
        self.assertEqual(plan.proposals[0].status, airename.STATUS_READY)

    def test_wrong_suffix_is_invalid_and_name_reverted(self) -> None:
        paths = [self.touch("x.ass")]
        with mock.patch.object(llm, "request_json", return_value=(fake(["新名字.mkv"]), False)):
            plan = airename.analyze(paths, "改名", self.cfg)
        proposal = plan.proposals[0]
        self.assertEqual(proposal.status, airename.STATUS_INVALID)
        self.assertEqual(proposal.new_name, "x.ass")
        self.assertIn(".ass", proposal.detail)

    def test_illegal_character_is_invalid(self) -> None:
        paths = [self.touch("x.ass")]
        with mock.patch.object(llm, "request_json", return_value=(fake(['新:名.ass']), False)):
            plan = airename.analyze(paths, "改名", self.cfg)
        self.assertEqual(plan.proposals[0].status, airename.STATUS_INVALID)

    def test_duplicate_new_names_conflict(self) -> None:
        paths = [self.touch("x.ass"), self.touch("y.ass")]
        with mock.patch.object(llm, "request_json", return_value=(fake(["同名.ass", "同名.ass"]), False)):
            plan = airename.analyze(paths, "改名", self.cfg)
        self.assertTrue(all(p.status == airename.STATUS_CONFLICT for p in plan.proposals))

    def test_existing_target_conflicts(self) -> None:
        self.touch("占位.ass")
        paths = [self.touch("x.ass")]
        with mock.patch.object(llm, "request_json", return_value=(fake(["占位.ass"]), False)):
            plan = airename.analyze(paths, "改名", self.cfg)
        self.assertEqual(plan.proposals[0].status, airename.STATUS_CONFLICT)

    def test_omitted_file_is_marked_missing(self) -> None:
        paths = [self.touch("x.ass"), self.touch("y.ass")]
        with mock.patch.object(llm, "request_json", return_value=(fake(["新x.ass"]), False)):
            plan = airename.analyze(paths, "改名", self.cfg)
        self.assertEqual(plan.proposals[0].status, airename.STATUS_READY)
        self.assertEqual(plan.proposals[1].status, airename.STATUS_MISSING)

    def test_same_name_is_unchanged(self) -> None:
        paths = [self.touch("x.ass")]
        with mock.patch.object(llm, "request_json", return_value=(fake(["x.ass"]), False)):
            plan = airename.analyze(paths, "改名", self.cfg)
        self.assertEqual(plan.proposals[0].status, airename.STATUS_SAME)

    def test_batches_follow_max_items(self) -> None:
        paths = [self.touch(f"{index:02d}.ass") for index in range(25)]
        calls: list[int] = []

        def fake_request(_cfg, _system, user_prompt, **_kwargs):
            count = len([line for line in user_prompt.splitlines() if line[:1].isdigit()])
            calls.append(count)
            return {"renames": []}, False

        with mock.patch.object(llm, "request_json", side_effect=fake_request):
            plan = airename.analyze(paths, "改名", self.cfg)
        self.assertEqual(calls, [10, 10, 5])
        self.assertTrue(all(p.status == airename.STATUS_MISSING for p in plan.proposals))

    def test_need_is_required_and_limited(self) -> None:
        paths = [self.touch("x.ass")]
        self.assertEqual(airename.analyze(paths, "  ", self.cfg).error, "需求不能为空")
        self.assertEqual(airename.MAX_NEED_LEN, 120)
        long_need = "改" * (airename.MAX_NEED_LEN + 1)
        self.assertEqual(
            airename.analyze(paths, long_need, self.cfg).error, "需求最多 120 字"
        )

    def test_failed_batch_still_reviews_earlier_results(self) -> None:
        """第二批调用失败时，第一批拿到名字也要过复核，不能带着未校验的名字执行。"""
        paths = [self.touch(f"{index:02d}.ass") for index in range(11)]
        calls = {"count": 0}

        def fake_request(_cfg, _system, _user_prompt, **_kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                return fake(["同名.ass"] * 10), False
            raise llm.LlmError("网络不可达")

        with mock.patch.object(llm, "request_json", side_effect=fake_request):
            plan = airename.analyze(paths, "改名", self.cfg)

        self.assertIn("网络不可达", plan.error)
        self.assertTrue(
            all(p.status == airename.STATUS_CONFLICT for p in plan.proposals[:10])
        )
        self.assertEqual(plan.proposals[10].status, airename.STATUS_FAILED)

    def test_unconfigured_service_reports_error(self) -> None:
        paths = [self.touch("x.ass")]
        plan = airename.analyze(paths, "改名", llm.LlmConfig())
        self.assertIn("未配置", plan.error)

    def test_conflict_cascades_to_dependents(self) -> None:
        """y 改不动了，原本指望 y 让位的 x 也必须跟着判冲突。"""
        self.touch("z.ass")
        paths = [self.touch("x.ass"), self.touch("y.ass")]
        payload = fake(["y.ass", "z.ass"])
        with mock.patch.object(llm, "request_json", return_value=(payload, False)):
            plan = airename.analyze(paths, "改名", self.cfg)
        self.assertTrue(all(p.status == airename.STATUS_CONFLICT for p in plan.proposals))


class TestApply(AirenameCase):
    def build(self, mapping: list[tuple[Path, str]]) -> airename.Plan:
        plan = airename.Plan(
            need="测试",
            proposals=[airename.Proposal(source=src, new_name=name) for src, name in mapping],
        )
        airename._review(plan.proposals)
        return plan

    def test_files_are_renamed(self) -> None:
        first = self.touch("a.ass", "AAA")
        plan = self.build([(first, "异世界舅舅 第01話.ass")])
        plan = airename.apply(plan)
        self.assertEqual(plan.state, "已完成")
        self.assertEqual(plan.proposals[0].status, airename.STATUS_DONE)
        self.assertEqual((self.root / "异世界舅舅 第01話.ass").read_text(encoding="utf-8"), "AAA")
        self.assertFalse(first.exists())

    def test_swap_is_safe(self) -> None:
        first = self.touch("a.ass", "AAA")
        second = self.touch("b.ass", "BBB")
        plan = self.build([(first, "b.ass"), (second, "a.ass")])
        self.assertTrue(all(p.ready for p in plan.proposals))

        plan = airename.apply(plan)
        self.assertEqual(plan.state, "已完成")
        self.assertEqual((self.root / "a.ass").read_text(encoding="utf-8"), "BBB")
        self.assertEqual((self.root / "b.ass").read_text(encoding="utf-8"), "AAA")

    def test_conflicting_items_are_not_touched(self) -> None:
        self.touch("占位.ass", "OLD")
        target = self.touch("x.ass", "NEW")
        plan = self.build([(target, "占位.ass")])
        self.assertEqual(plan.proposals[0].status, airename.STATUS_CONFLICT)

        plan = airename.apply(plan)
        self.assertEqual(plan.ready, [])
        self.assertEqual((self.root / "占位.ass").read_text(encoding="utf-8"), "OLD")

    def test_missing_source_is_reported_not_fatal(self) -> None:
        gone = self.root / "gone.ass"
        alive = self.touch("alive.ass")
        plan = self.build([(gone, "新 gone.ass"), (alive, "新 alive.ass")])
        self.assertEqual(plan.proposals[0].status, airename.STATUS_FAILED)
        self.assertTrue(plan.proposals[1].ready)

        plan = airename.apply(plan)
        self.assertEqual(plan.state, "已完成")
        self.assertTrue((self.root / "新 alive.ass").exists())

    def test_journal_is_written_for_undo(self) -> None:
        first = self.touch("a.ass")
        plan = self.build([(first, "b.ass")])
        with mock.patch.object(journal_mod, "app_dir", return_value=self.root / "appdata"):
            plan = airename.apply(plan)
        self.assertEqual(plan.state, "已完成")
        self.assertTrue(plan.journal_id)
        journals = sorted((self.root / "appdata" / "journal").glob("*.json"))
        self.assertEqual(len(journals), 1)


if __name__ == "__main__":
    unittest.main()
