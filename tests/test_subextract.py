"""MKV 内嵌字幕提取：命名 / 语言规范化 / 多流冲突 / 不覆盖 / 格式 / 异常 / 递归。"""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path

from minxi import app as app_mod
from minxi.cli import main as cli_main
from minxi.core import config as config_mod
from minxi.core import mkv, subextract
from tests import fixture_mkv as fx

ID_TRACK_NUMBER = b"\xd7"
ID_TRACK_TYPE = b"\x83"
ID_CODEC_ID = b"\x86"
ID_TRACK_NAME = b"\x53\x6e"
ID_LANGUAGE = b"\x22\xb5\x9c"
ID_LANGUAGE_IETF = b"\x22\xb5\x9d"
ID_FLAG_DEFAULT = b"\x88"
ID_FLAG_FORCED = b"\x55\xaa"
ID_FLAG_ENABLED = b"\xb9"
ID_CODEC_PRIVATE = b"\x63\xa2"
ID_CONTENT_ENCODINGS = b"\x6d\x80"
ID_CONTENT_ENCODING = b"\x62\x40"
ID_CONTENT_ENCRYPTION = b"\x50\x35"
ID_TIME_CODE = b"\xe7"
ID_SIMPLE_BLOCK = b"\xa3"
ID_BLOCK_GROUP = b"\xa0"
ID_BLOCK = b"\xa1"
ID_BLOCK_DURATION = b"\x9b"

ASS_PRIVATE = """[Script Info]
Title: Test
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,1,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def track_entry(
    number: int,
    track_type: int,
    *,
    codec: str,
    language: str = "",
    language_ietf: str = "",
    name: str = "",
    default: bool = False,
    forced: bool = False,
    enabled: bool = True,
    private: bytes = b"",
    encrypted: bool = False,
) -> bytes:
    parts = [
        fx.elem(ID_TRACK_NUMBER, fx.uint(number)),
        fx.elem(ID_TRACK_TYPE, fx.uint(track_type)),
        fx.elem(ID_CODEC_ID, fx.text(codec)),
        fx.elem(ID_FLAG_DEFAULT, fx.uint(1 if default else 0)),
        fx.elem(ID_FLAG_FORCED, fx.uint(1 if forced else 0)),
        fx.elem(ID_FLAG_ENABLED, fx.uint(1 if enabled else 0)),
    ]
    if name:
        parts.append(fx.elem(ID_TRACK_NAME, fx.text(name)))
    if language:
        parts.append(fx.elem(ID_LANGUAGE, fx.text(language)))
    if language_ietf:
        parts.append(fx.elem(ID_LANGUAGE_IETF, fx.text(language_ietf)))
    if private:
        parts.append(fx.elem(ID_CODEC_PRIVATE, private))
    if encrypted:
        parts.append(
            fx.elem(
                ID_CONTENT_ENCODINGS,
                fx.elem(
                    ID_CONTENT_ENCODING,
                    fx.elem(ID_CONTENT_ENCRYPTION, fx.elem(b"\x47\xe2", fx.uint(5))),
                ),
            )
        )
    return fx.elem(fx.ID_TRACK_ENTRY, b"".join(parts))


def block(track_no: int, rel_ms: int, payload: bytes | str) -> bytes:
    data = payload.encode("utf-8") if isinstance(payload, str) else payload
    return (
        fx.vint(track_no)
        + int(rel_ms).to_bytes(2, "big", signed=True)
        + b"\x00"
        + data
    )


def simple(track_no: int, rel_ms: int, payload: bytes | str) -> bytes:
    return fx.elem(ID_SIMPLE_BLOCK, block(track_no, rel_ms, payload))


def group(track_no: int, rel_ms: int, payload: bytes | str, duration: int) -> bytes:
    return fx.elem(
        ID_BLOCK_GROUP,
        fx.elem(ID_BLOCK, block(track_no, rel_ms, payload))
        + fx.elem(ID_BLOCK_DURATION, fx.uint(duration)),
    )


def cluster(at_ms: int, *elements: bytes) -> bytes:
    return fx.elem(
        fx.ID_CLUSTER, fx.elem(ID_TIME_CODE, fx.uint(at_ms)) + b"".join(elements)
    )


def build_mkv(
    *,
    tracks: list[bytes] | None = None,
    clusters: list[bytes] | None = None,
) -> bytes:
    entries = [track_entry(1, 1, codec="V_MPEG4/ISO/AVC", default=True)]
    entries.extend(tracks or [])
    tracks_elem = fx.elem(fx.ID_TRACKS, b"".join(entries))
    body = tracks_elem + b"".join(clusters or [])
    header = fx.elem(fx.ID_EBML_HEADER, fx.elem(b"\x42\x82", fx.text("matroska")))
    return header + fx.elem(fx.ID_SEGMENT, body)


def ass_line(text: str, *, style: str = "Default", actor: str = "", layer: int = 0) -> str:
    return f"1,{layer},{style},{actor},0,0,0,,{text}"


def pgs_segments(payloads: list[tuple[int, bytes]]) -> bytes:
    return b"".join(
        bytes([seg_type]) + len(data).to_bytes(2, "big") + data
        for seg_type, data in payloads
    )


class _Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, rel: str, data: bytes) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


class TestNamingAndLanguage(unittest.TestCase):
    def test_base_name_uses_first_dot(self) -> None:
        self.assertEqual(
            subextract.base_name("[DB_row]anime_name[01].mkv"),
            "[DB_row]anime_name[01]",
        )
        self.assertEqual(subextract.base_name("Show.Name.01.1080p.mkv"), "Show")
        self.assertEqual(subextract.base_name("A.B.MKV"), "A")
        self.assertEqual(subextract.base_name("NoDots.mkv"), "NoDots")

    def test_normalize_language(self) -> None:
        for raw, expected in (
            ("jpn", "jp"),
            ("ja", "jp"),
            ("jp", "jp"),
            ("Japanese", "jp"),
            ("日本語", "jp"),
            ("chi", "zh"),
            ("zho", "zh"),
            ("zh-Hans", "zh"),
            ("zh-Hant", "zh"),
            ("zh-CN", "zh"),
            ("中文", "zh"),
            ("eng", "en"),
            ("en-US", "en"),
            ("English", "en"),
            ("kor", "ko"),
            ("fre", "fr"),
            ("und", "cc"),
            ("undetermined", "cc"),
            ("mul", "cc"),
            ("", "cc"),
            ("???", "cc"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(subextract.normalize_language(raw), expected)

    def test_output_target_conflict_suffix(self) -> None:
        path = Path(r"E:\anime\Show.01.mkv")
        self.assertEqual(
            subextract.output_target(path, "jp", ".ass"),
            Path(r"E:\anime\Show.extractmx.jp.ass"),
        )
        self.assertEqual(
            subextract.output_target(path, "jp", ".ass", conflict_index=2),
            Path(r"E:\anime\Show.extractmx.jp.s02.ass"),
        )


class TestExtractFormats(_Tmp):
    def test_ass_utf8_webvtt_and_ssa_outputs(self) -> None:
        video = self.write(
            "sub/[DB_row]anime_name[01].mkv",
            build_mkv(
                tracks=[
                    track_entry(
                        3, 17, codec="S_TEXT/ASS", language="jpn", name="SC",
                        default=True, private=ASS_PRIVATE.encode("utf-8"),
                    ),
                    track_entry(4, 17, codec="S_TEXT/UTF8", language="chi", name="简体"),
                    track_entry(5, 17, codec="S_TEXT/WEBVTT", language="eng", name="EN"),
                    track_entry(6, 17, codec="S_TEXT/SSA", language="jpn", name="SSA"),
                ],
                clusters=[
                    cluster(
                        1000,
                        group(
                            3, 500,
                            ass_line("你好，世界", style="SC", actor="旁白", layer=2),
                            1200,
                        ),
                        simple(3, 2000, ass_line("第二句,带逗号")),
                        simple(3, 5000, ass_line("第三句")),
                        group(4, 500, "第一行\\N第二行", 2000),
                        group(5, 500, "Hello <i>VTT</i>", 1500),
                        group(6, 500, ass_line("SSA 行"), 1000),
                    ),
                ],
            ),
        )
        report = subextract.extract_dir(self.root)
        self.assertTrue(report.ok)
        self.assertEqual((report.files_scanned, report.extracted, report.skipped, report.failed), (1, 4, 0, 0))
        outputs = {path.name: path for path in video.parent.glob("*.extractmx.*")}
        self.assertEqual(
            sorted(outputs),
            sorted(
                [
                    "[DB_row]anime_name[01].extractmx.jp.ass",
                    "[DB_row]anime_name[01].extractmx.jp.ssa",
                    "[DB_row]anime_name[01].extractmx.zh.srt",
                    "[DB_row]anime_name[01].extractmx.en.vtt",
                ]
            ),
        )
        # 同名语言但不同扩展名（ASS / SSA）不算冲突，不追加 .s01
        ass = outputs["[DB_row]anime_name[01].extractmx.jp.ass"].read_text("utf-8")
        self.assertIn("Title: Test", ass)
        self.assertIn("Style: Default,Arial,48", ass)
        self.assertIn(
            "Dialogue: 2,0:00:01.50,0:00:02.70,SC,旁白,0000,0000,0000,,你好，世界",
            ass,
        )
        # 无 BlockDuration 的 SimpleBlock 按下一事件起点补结束时间
        self.assertIn(
            "Dialogue: 0,0:00:03.00,0:00:06.00,Default,,0000,0000,0000,,第二句,带逗号",
            ass,
        )
        ssa = outputs["[DB_row]anime_name[01].extractmx.jp.ssa"].read_text("utf-8")
        self.assertIn("ScriptType: v4.00", ssa)
        self.assertIn("Dialogue: Marked=0,0:00:01.50,0:00:02.50,Default,,0000,0000,0000,,SSA 行", ssa)
        srt = outputs["[DB_row]anime_name[01].extractmx.zh.srt"].read_text("utf-8")
        self.assertEqual(
            srt,
            "1\n00:00:01,500 --> 00:00:03,500\n第一行\n第二行\n",
        )
        vtt = outputs["[DB_row]anime_name[01].extractmx.en.vtt"].read_text("utf-8")
        self.assertTrue(vtt.startswith("WEBVTT\n\n"))
        self.assertIn("00:00:01.500 --> 00:00:03.000\nHello VTT", vtt)

    def test_conflicting_streams_get_sequence_suffix_and_never_overwrite(self) -> None:
        video = self.write(
            "Video.Name.01.mkv",
            build_mkv(
                tracks=[
                    track_entry(3, 17, codec="S_TEXT/ASS", language="jpn"),
                    track_entry(4, 17, codec="S_TEXT/ASS", language="ja"),
                    track_entry(5, 17, codec="S_TEXT/UTF8", language="und"),
                    track_entry(6, 17, codec="S_TEXT/UTF8", language=""),
                    track_entry(7, 17, codec="S_TEXT/ASS", language="zh-Hant"),
                    track_entry(8, 17, codec="S_TEXT/UTF8", language="eng"),
                ],
                clusters=[
                    cluster(
                        1000,
                        group(3, 0, ass_line("JP1"), 1000),
                        group(4, 0, ass_line("JP2"), 1000),
                        group(5, 0, "CC1", 1000),
                        group(6, 0, "CC2", 1000),
                        group(7, 0, ass_line("ZH"), 1000),
                        group(8, 0, "EN", 1000),
                    )
                ],
            ),
        )
        existing = video.parent / "Video.extractmx.jp.s02.ass"
        existing.write_text("KEEP-ME", encoding="utf-8")
        report = subextract.extract_dir(self.root)
        names = sorted(path.name for path in video.parent.glob("*.extractmx.*"))
        self.assertEqual(
            names,
            sorted(
                [
                    "Video.extractmx.jp.s01.ass",
                    "Video.extractmx.jp.s02.ass",  # 已存在 → 保留旧内容并跳过
                    "Video.extractmx.cc.s01.srt",
                    "Video.extractmx.cc.s02.srt",
                    "Video.extractmx.zh.ass",
                    "Video.extractmx.en.srt",
                ]
            ),
        )
        self.assertEqual(existing.read_text("utf-8"), "KEEP-ME")
        self.assertEqual((report.extracted, report.skipped, report.failed), (5, 1, 0))
        skipped = [s for s in report.streams if s.status == subextract.STATUS_SKIPPED]
        self.assertEqual(skipped[0].track_number, 4)
        self.assertIn("已存在", skipped[0].reason)
        self.assertEqual(skipped[0].target, existing)

        # 再次运行：所有目标都已存在，全部跳过且不改任何已有文件
        before = {p.name: p.read_bytes() for p in video.parent.iterdir()}
        again = subextract.extract_dir(self.root)
        self.assertEqual((again.extracted, again.skipped, again.failed), (0, 6, 0))
        after = {p.name: p.read_bytes() for p in video.parent.iterdir()}
        self.assertEqual(before, after)
        log = subextract.format_log(again)
        self.assertIn("[跳过]", log)
        self.assertIn("成功 0 条，跳过 6 条，失败 0 条", log)

    def test_ass_header_moves_sections_after_events(self) -> None:
        private = (
            "[Script Info]\nTitle: demo\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname\nStyle: Default,Arial\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n\n"
            "[Aegisub Extradata]\nData: 1,abc\n"
        )
        header, marked = subextract._ass_header("S_TEXT/ASS", private.encode("utf-8"))
        self.assertFalse(marked)
        self.assertIn("Data: 1,abc", header)
        self.assertGreater(header.index("[Events]"), header.index("[Aegisub Extradata]"))
        self.assertTrue(header.rstrip().endswith("Effect, Text"))

    def test_pgs_extracts_to_sup_and_unsupported_graphics_skip(self) -> None:
        segment_bytes = pgs_segments(
            [
                (0x16, bytes(range(19))),
                (0x17, b"\x00\x00\x00\x00"),
                (0x14, b"palette"),
                (0x15, b"object"),
                (0x80, b""),
            ]
        )
        compressed = zlib.compress(segment_bytes)
        video = self.write(
            "Movie.mkv",
            build_mkv(
                tracks=[
                    track_entry(3, 17, codec="S_HDMV/PGS", language="jpn"),
                    track_entry(4, 17, codec="S_VOBSUB", language="chi"),
                    track_entry(5, 17, codec="S_DVBSUB", language="eng"),
                    track_entry(6, 17, codec="S_TEXT/USF", language="jpn"),
                ],
                clusters=[
                    cluster(1500, group(3, 250, compressed, 2000)),
                    cluster(3000, group(4, 0, b"rawvob", 500)),
                    cluster(4000, group(5, 0, b"rawdvb", 500)),
                    cluster(5000, group(6, 0, "usf-data", 500)),
                ],
            ),
        )
        report = subextract.extract_dir(self.root)
        self.assertEqual((report.extracted, report.skipped, report.failed), (1, 3, 0))
        sup = video.parent / "Movie.extractmx.jp.sup"
        self.assertTrue(sup.is_file())
        data = sup.read_bytes()
        self.assertTrue(data.startswith(b"PG"))
        # 一个块里的 5 个 PGS 段全部封装，时间戳 = 1750ms * 90
        self.assertEqual(len(data), len(segment_bytes) + 5 * 10)
        stamp = (1750 * 90).to_bytes(4, "big")
        first = data[:13]
        self.assertEqual(first[:2], b"PG")
        self.assertEqual(first[2:6], stamp)
        self.assertEqual(first[6:10], stamp)
        self.assertEqual(first[10], 0x16)
        self.assertEqual(int.from_bytes(first[11:13], "big"), 19)
        reasons = {s.codec: s.reason for s in report.streams if s.status == subextract.STATUS_SKIPPED}
        self.assertIn("VobSub", reasons["S_VOBSUB"])
        self.assertIn("DVB", reasons["S_DVBSUB"])
        self.assertIn("USF", reasons["S_TEXT/USF"])
        log = subextract.format_log(report)
        self.assertIn(str(sup), log)
        self.assertIn("成功 1 条，跳过 3 条，失败 0 条", log)


class TestAnomaliesAndScan(_Tmp):
    def test_no_subtitle_encrypted_malformed_and_truncated(self) -> None:
        # 无字幕的普通 MKV
        self.write(
            "nosub.mkv",
            build_mkv(tracks=[track_entry(2, 2, codec="A_AAC", language="jpn")]),
        )
        # 加密字幕轨 + 无内容的字幕轨 + 格式不完整的 ASS 块 + 损坏 PGS
        self.write(
            "encrypted.mkv",
            build_mkv(
                tracks=[
                    track_entry(3, 17, codec="S_TEXT/ASS", language="jpn", encrypted=True),
                    track_entry(4, 17, codec="S_TEXT/ASS", language="chi"),
                    track_entry(5, 17, codec="S_TEXT/ASS", language="eng"),
                    track_entry(6, 17, codec="S_HDMV/PGS", language="jpn"),
                ],
                clusters=[
                    cluster(
                        1000,
                        group(3, 0, ass_line("secret"), 500),
                        group(4, 0, "bad-block-without-commas", 500),
                        group(5, 0, "too,few,fields", 500),
                        group(6, 0, zlib.compress(b"\x99\x00\x01X"), 500),
                    )
                ],
            ),
        )
        # 完全不是 MKV
        self.write("broken.mkv", b"not a matroska file")
        report = subextract.extract_dir(self.root)
        self.assertEqual(report.files_scanned, 3)
        by_name = {Path(f.path).name: f for f in report.files}
        no_sub = by_name["nosub.mkv"]
        self.assertEqual(no_sub.streams[0].status, subextract.STATUS_SKIPPED)
        self.assertIn("没有内嵌字幕流", no_sub.streams[0].reason)
        enc = by_name["encrypted.mkv"]
        streams = {s.track_number: s for s in enc.streams}
        self.assertEqual(streams[3].status, subextract.STATUS_SKIPPED)
        self.assertIn("加密", streams[3].reason)
        self.assertIn("没有可提取", streams[4].reason)
        self.assertIn("没有可提取", streams[5].reason)
        self.assertEqual(streams[6].status, subextract.STATUS_FAILED)
        self.assertIn("PGS", streams[6].reason)
        broken = by_name["broken.mkv"]
        self.assertEqual(broken.streams[0].status, subextract.STATUS_FAILED)
        self.assertFalse(list(self.root.glob("*.extractmx.*")))
        self.assertEqual((report.extracted, report.skipped, report.failed), (0, 4, 2))
        log = subextract.format_log(report)
        self.assertIn("加密", log)
        self.assertIn("[失败]", log)
        self.assertIn("成功 0 条，跳过 4 条，失败 2 条", log)

    def test_recursive_case_insensitive_scan_and_missing_root(self) -> None:
        content = build_mkv(
            tracks=[track_entry(3, 17, codec="S_TEXT/UTF8", language="eng")],
            clusters=[cluster(0, group(3, 0, "Hi", 1000))],
        )
        upper = self.write("a.MKV", content)
        nested = self.write("sub/deep/b.Mkv", content)
        self.write("sub/c.txt", b"not video")
        self.write("other/d.mp4", b"mp4")
        report = subextract.extract_dir(self.root)
        self.assertEqual(report.files_scanned, 2)
        self.assertTrue((upper.parent / "a.extractmx.en.srt").is_file())
        self.assertTrue((nested.parent / "b.extractmx.en.srt").is_file())
        self.assertFalse((self.root / "c.extractmx.en.srt").exists())
        self.assertFalse((self.root / "d.extractmx.en.srt").exists())
        self.assertEqual(
            sorted(str(p.relative_to(self.root)) for p in report.outputs),
            ["a.extractmx.en.srt", r"sub\deep\b.extractmx.en.srt"],
        )

        missing = subextract.extract_dir(self.root / "nope")
        self.assertTrue(missing.missing_root)
        self.assertIn("目录不存在", missing.summary())
        self.assertEqual(subextract.log_entries(missing)[0][1], "error")

        empty = self.root / "empty"
        empty.mkdir()
        none = subextract.extract_dir(empty)
        self.assertEqual(none.files_scanned, 0)
        self.assertEqual(none.summary(), "没有找到 .mkv 文件")

    def test_mkv_marks_encrypted_track(self) -> None:
        video = self.write(
            "enc.mkv",
            build_mkv(
                tracks=[
                    track_entry(3, 17, codec="S_TEXT/ASS", language="jpn", encrypted=True),
                    track_entry(4, 17, codec="S_TEXT/ASS", language="jpn"),
                ]
            ),
        )
        info = mkv.read_info(video)
        self.assertTrue(info.ok, info.error)
        self.assertEqual([t.encrypted for t in info.subtitles], [True, False])
        self.assertIn("已加密", info.describe_tracks())


class TestToolChainAndCli(_Tmp):
    def test_tool_order_and_names(self) -> None:
        keys = [spec.key for spec in app_mod.TOOLS]
        self.assertEqual(
            keys,
            [
                "rename",
                "ainame",
                "split",
                "subcheck",
                "subextract",
                "anime",
                "library",
                "warehouse",
                "bookmarks",
            ],
        )
        spec = app_mod.find("subextract")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.name, "MKV内嵌字幕提取")
        self.assertTrue(spec.ready)
        self.assertIn("内嵌字幕", spec.summary)
        self.assertEqual(config_mod.Config().subextract_dir, "")

    def _fixture_file(self, root: Path, name: str = "[DB] Show [01].mkv") -> Path:
        data = build_mkv(
            tracks=[
                track_entry(
                    3, 17, codec="S_TEXT/ASS", language="jpn",
                    private=ASS_PRIVATE.encode("utf-8"),
                ),
                track_entry(4, 17, codec="S_TEXT/UTF8", language="chi"),
            ],
            clusters=[
                cluster(
                    1000,
                    group(3, 500, ass_line("你好"), 1000),
                    group(4, 500, "中文", 1000),
                )
            ],
        )
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def test_cli_text_log_and_json(self) -> None:
        first = self.root / "first"
        first.mkdir()
        video = self._fixture_file(first)
        lines: list[tuple[str, str]] = []
        code = cli_main.run(
            ["subextract", str(first)], out=lambda text, level="info": lines.append((text, level))
        )
        self.assertEqual(code, cli_main.EXIT_OK)
        joined = "\n".join(text for text, _level in lines)
        ass = video.parent / "[DB] Show [01].extractmx.jp.ass"
        srt = video.parent / "[DB] Show [01].extractmx.zh.srt"
        self.assertIn("[成功]", joined)
        self.assertIn(str(ass), joined)
        self.assertIn(str(srt), joined)
        self.assertIn("成功 2 条，跳过 0 条，失败 0 条", joined)
        self.assertTrue(ass.is_file() and srt.is_file())

        second = self.root / "second"
        second.mkdir()
        self._fixture_file(second)
        json_lines: list[tuple[str, str]] = []
        code = cli_main.run(
            ["subextract", str(second), "--json"],
            out=lambda text, level="info": json_lines.append((text, level)),
        )
        self.assertEqual(code, cli_main.EXIT_OK)
        self.assertEqual(len(json_lines), 1)
        payload = json.loads(json_lines[0][0])
        self.assertEqual(payload["counts"]["files"], 1)
        self.assertEqual(payload["counts"]["extracted"], 2)
        self.assertEqual(payload["counts"]["outputs"], 2)
        self.assertTrue(all(Path(path).is_file() for path in payload["outputs"]))
        self.assertEqual(payload["files"][0]["streams"][0]["status"], "extracted")
        self.assertEqual(payload["files"][0]["streams"][0]["lang_code"], "jp")

    def test_cli_missing_and_empty_dir_fail(self) -> None:
        lines: list[tuple[str, str]] = []
        code = cli_main.run(
            ["subextract", str(self.root / "nope")],
            out=lambda text, level="info": lines.append((text, level)),
        )
        self.assertEqual(code, cli_main.EXIT_FAILED)
        self.assertIn("目录不存在", "\n".join(text for text, _ in lines))
        lines.clear()
        empty = self.root / "empty"
        empty.mkdir()
        code = cli_main.run(
            ["subextract", str(empty)],
            out=lambda text, level="info": lines.append((text, level)),
        )
        self.assertEqual(code, cli_main.EXIT_FAILED)
        self.assertIn("没有找到 .mkv 文件", "\n".join(text for text, _ in lines))


class TestTypeSelection(_Tmp):
    def _mixed_video(self) -> Path:
        segment_bytes = pgs_segments([(0x16, bytes(range(19))), (0x80, b"")])
        return self.write(
            "Mixed.mkv",
            build_mkv(
                tracks=[
                    track_entry(
                        3, 17, codec="S_TEXT/ASS", language="jpn",
                        private=ASS_PRIVATE.encode("utf-8"),
                    ),
                    track_entry(4, 17, codec="S_TEXT/UTF8", language="eng"),
                    track_entry(5, 17, codec="S_HDMV/PGS", language="jpn"),
                    track_entry(6, 17, codec="S_VOBSUB", language="chi"),
                ],
                clusters=[
                    cluster(
                        1000,
                        group(3, 0, ass_line("JP"), 1000),
                        group(4, 0, "EN", 1000),
                        group(5, 0, zlib.compress(segment_bytes), 1000),
                        group(6, 0, b"vob", 1000),
                    )
                ],
            ),
        )

    def test_subtitle_category(self) -> None:
        self.assertEqual(subextract.subtitle_category("S_TEXT/ASS"), "text")
        self.assertEqual(subextract.subtitle_category("S_TEXT/USF"), "text")
        self.assertEqual(subextract.subtitle_category("S_HDMV/TEXTST"), "text")
        self.assertEqual(subextract.subtitle_category("S_KATE"), "text")
        self.assertEqual(subextract.subtitle_category("S_HDMV/PGS"), "graphic")
        self.assertEqual(subextract.subtitle_category("S_VOBSUB"), "graphic")
        self.assertEqual(subextract.subtitle_category("S_DVBSUB"), "graphic")
        self.assertEqual(subextract.subtitle_category("A_AAC"), "")

    def test_text_only_skips_graphics_without_outputs(self) -> None:
        self._mixed_video()
        report = subextract.extract_dir(
            self.root, include_text=True, include_graphic=False
        )
        self.assertEqual((report.extracted, report.skipped, report.failed), (2, 2, 0))
        self.assertEqual(
            sorted(path.name for path in report.outputs),
            ["Mixed.extractmx.en.srt", "Mixed.extractmx.jp.ass"],
        )
        self.assertFalse(list(self.root.glob("*.sup")))
        streams = {stream.track_number: stream for stream in report.streams}
        self.assertEqual(streams[3].status, subextract.STATUS_EXTRACTED)
        self.assertEqual(streams[4].status, subextract.STATUS_EXTRACTED)
        self.assertEqual(streams[5].status, subextract.STATUS_SKIPPED)
        self.assertEqual(streams[5].reason, subextract.REASON_GRAPHIC_UNSELECTED)
        self.assertEqual(streams[6].status, subextract.STATUS_SKIPPED)
        self.assertEqual(streams[6].reason, subextract.REASON_GRAPHIC_UNSELECTED)

    def test_graphic_only_skips_text_and_extracts_sup(self) -> None:
        self._mixed_video()
        report = subextract.extract_dir(
            self.root, include_text=False, include_graphic=True
        )
        self.assertEqual((report.extracted, report.skipped, report.failed), (1, 3, 0))
        self.assertEqual(
            sorted(path.name for path in report.outputs),
            ["Mixed.extractmx.jp.sup"],
        )
        streams = {stream.track_number: stream for stream in report.streams}
        self.assertEqual(streams[3].status, subextract.STATUS_SKIPPED)
        self.assertEqual(streams[3].reason, subextract.REASON_TEXT_UNSELECTED)
        self.assertEqual(streams[4].status, subextract.STATUS_SKIPPED)
        self.assertEqual(streams[4].reason, subextract.REASON_TEXT_UNSELECTED)
        self.assertEqual(streams[5].status, subextract.STATUS_EXTRACTED)
        self.assertEqual(streams[6].status, subextract.STATUS_SKIPPED)
        self.assertIn("VobSub", streams[6].reason)

    def test_none_selected_skips_every_stream(self) -> None:
        self._mixed_video()
        report = subextract.extract_dir(
            self.root, include_text=False, include_graphic=False
        )
        self.assertEqual((report.extracted, report.skipped, report.failed), (0, 4, 0))
        self.assertEqual(report.outputs, [])
        self.assertTrue(
            all(
                stream.reason
                in (
                    subextract.REASON_TEXT_UNSELECTED,
                    subextract.REASON_GRAPHIC_UNSELECTED,
                )
                for stream in report.streams
            )
        )

    def test_unselected_graphics_are_not_decoded(self) -> None:
        self.write(
            "BadPgs.mkv",
            build_mkv(
                tracks=[
                    track_entry(3, 17, codec="S_TEXT/UTF8", language="eng"),
                    track_entry(4, 17, codec="S_HDMV/PGS", language="jpn"),
                ],
                clusters=[
                    cluster(
                        1000,
                        group(3, 0, "Hi", 500),
                        group(4, 0, b"not-zlib-pgs", 500),
                    )
                ],
            ),
        )
        text_only = subextract.extract_dir(
            self.root, include_text=True, include_graphic=False
        )
        self.assertEqual(
            (text_only.extracted, text_only.skipped, text_only.failed), (1, 1, 0)
        )
        for output in text_only.outputs:
            output.unlink()
        with_graphics = subextract.extract_dir(
            self.root, include_text=True, include_graphic=True
        )
        self.assertEqual(
            (with_graphics.extracted, with_graphics.skipped, with_graphics.failed),
            (1, 0, 1),
        )


class TestConcurrencyAndControl(_Tmp):
    def _video(self, rel: str, track_no: int = 3, text: str = "Hi") -> Path:
        return self.write(
            rel,
            build_mkv(
                tracks=[track_entry(track_no, 17, codec="S_TEXT/UTF8", language="eng")],
                clusters=[cluster(0, group(track_no, 0, text, 1000))],
            ),
        )

    def test_parallel_extract_emits_progress_events_in_order(self) -> None:
        expected = [
            self._video(f"d{i}/ep{i}.mkv", text=f"Line {i}") for i in range(5)
        ]
        events: list[subextract.ExtractEvent] = []
        report = subextract.extract_dir(
            self.root, workers=3, on_event=lambda event: events.append(event)
        )
        self.assertFalse(report.cancelled)
        self.assertEqual(report.total_files, 5)
        self.assertEqual(report.files_scanned, 5)
        self.assertEqual(
            [item.path for item in report.files],
            subextract.scan_mkv_files(self.root),
        )
        self.assertEqual((report.extracted, report.skipped, report.failed), (5, 0, 0))
        stages = [event.stage for event in events]
        self.assertEqual(stages[0], subextract.EVENT_SCAN_START)
        self.assertEqual(stages[1], subextract.EVENT_SCAN_DONE)
        self.assertEqual(stages[-1], subextract.EVENT_DONE)
        scan_done = events[1]
        self.assertEqual(scan_done.total_files, 5)
        self.assertEqual(scan_done.files, subextract.scan_mkv_files(self.root))
        self.assertEqual(stages.count(subextract.EVENT_FILE_START), 5)
        self.assertEqual(stages.count(subextract.EVENT_FILE_DONE), 5)
        self.assertEqual(stages.count(subextract.EVENT_STREAM), 5)
        done = events[-1]
        self.assertEqual(
            (done.total_files, done.done_files, done.extracted, done.failed),
            (5, 5, 5, 0),
        )
        self.assertEqual({event.path for event in events if event.stage == subextract.EVENT_FILE_START}, set(expected))

    def test_cancel_stops_unprocessed_files_and_reports_partial(self) -> None:
        first = self._video("a.mkv", text="A")
        second = self._video("b.mkv", text="B")
        third = self._video("c.mkv", text="C")
        control = subextract.ExtractControl()
        events: list[subextract.ExtractEvent] = []

        def on_event(event: subextract.ExtractEvent) -> None:
            events.append(event)
            if event.stage == subextract.EVENT_FILE_DONE:
                control.cancel()

        report = subextract.extract_dir(
            self.root, workers=1, control=control, on_event=on_event
        )
        self.assertTrue(report.cancelled)
        self.assertEqual(report.total_files, 3)
        self.assertEqual([item.path for item in report.files], [first])
        self.assertEqual((report.extracted, report.skipped, report.failed), (1, 0, 0))
        self.assertIn("已取消：完成 1/3 个 MKV，成功 1 条，跳过 0 条，失败 0 条", report.summary())
        self.assertEqual(
            [event.stage for event in events].count(subextract.EVENT_FILE_START), 1
        )
        self.assertTrue((first.parent / "a.extractmx.en.srt").is_file())
        self.assertFalse((second.parent / "b.extractmx.en.srt").exists())
        self.assertFalse((third.parent / "c.extractmx.en.srt").exists())
        self.assertTrue(
            any(text.startswith("已取消") for text, _level in subextract.log_entries(report))
        )
        self.assertEqual(report.to_dict()["cancelled"], True)
        self.assertEqual(report.to_dict()["total_files"], 3)

    def test_control_pause_resume_cancel_checkpoint(self) -> None:
        self.assertGreaterEqual(subextract.resolve_workers(None), 2)
        self.assertEqual(subextract.resolve_workers(0), 1)
        self.assertEqual(subextract.resolve_workers("bad"), 1)
        self.assertEqual(subextract.resolve_workers(16), 16)

        control = subextract.ExtractControl()
        self.assertTrue(control.pause())
        self.assertTrue(control.paused)
        self.assertFalse(control.pause())
        started = threading.Event()
        outcome: list[str] = []

        def worker() -> None:
            started.set()
            try:
                control.checkpoint()
                outcome.append("passed")
            except subextract.ExtractionCancelled:
                outcome.append("cancelled")

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self.assertTrue(started.wait(1.0))
        time.sleep(0.15)
        self.assertEqual(outcome, [])  # 暂停时阻塞在检查点
        self.assertTrue(control.resume())
        self.assertFalse(control.paused)
        thread.join(1.0)
        self.assertEqual(outcome, ["passed"])

        control.cancel()
        self.assertTrue(control.cancelled)
        self.assertFalse(control.paused)
        with self.assertRaises(subextract.ExtractionCancelled):
            control.checkpoint()

        # 暂停中的线程被取消时立即退出
        paused2 = subextract.ExtractControl()
        paused2.pause()
        outcome2: list[str] = []
        started2 = threading.Event()

        def worker2() -> None:
            started2.set()
            try:
                paused2.checkpoint()
                outcome2.append("passed")
            except subextract.ExtractionCancelled:
                outcome2.append("cancelled")

        thread2 = threading.Thread(target=worker2, daemon=True)
        thread2.start()
        self.assertTrue(started2.wait(1.0))
        time.sleep(0.12)
        self.assertEqual(outcome2, [])
        paused2.cancel()
        thread2.join(1.0)
        self.assertEqual(outcome2, ["cancelled"])


if __name__ == "__main__":
    unittest.main()
