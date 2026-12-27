"""内置播放器的外挂字幕测试：同名查找、ASS/SSA/SRT/VTT 解析、按时间取词。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from minxi.core import player


class PlayerSubtitleTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_find_same_name_subtitles_ordering_and_scope(self) -> None:
        video = self.root / "[Group] Show - 01.mkv"
        video.write_bytes(b"")
        expected = [
            "[Group] Show - 01.sc.ass",
            "[Group] Show - 01.ass",
            "[Group] Show - 01.srt",
            "[Group] Show - 01.sup",
            "[Group] Show - 01.tc.ass",
            "[Group] Show - 01.ja.srt",
        ]
        for name in reversed(expected):
            self._write(name, "")
        # 不同集、不同目录、不支持的格式都不该被挂上
        self._write("[Group] Show - 02.ass", "")
        self._write("Subs/[Group] Show - 01.ass", "")
        self._write("[Group] Show - 01.sub", "")
        self._write("other.mkv", "")

        found = player.find_subtitles(video)
        self.assertEqual([path.name for path in found], expected)
        self.assertTrue(all(path.parent == self.root for path in found))

    def test_find_subtitles_missing_dir_is_empty(self) -> None:
        self.assertEqual(player.find_subtitles(self.root / "nope" / "a.mp4"), [])

    def test_ass_track_timing_and_text_cleanup(self) -> None:
        path = self._write(
            "ep.ass",
            """[Script Info]
Title: demo

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Comment: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,注释不该显示
Dialogue: 0,0:00:01.00,0:00:03.50,Default,,0,0,0,,{\\an8}你好，\\N世界
Dialogue: 0,0:00:02.00,0:00:04.00,Default,,0,0,0,,顶部歌词{\\pos(10,20)}
Dialogue: 0,0:00:05.10,0:00:06.00,Default,,0,0,0,,第三句
""",
        )
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        self.assertEqual(track.kind, "ass")
        self.assertEqual(track.cue_count, 3)
        self.assertEqual(track.cues[0].start_ms, 1000)
        self.assertEqual(track.cues[0].end_ms, 3500)
        self.assertEqual(track.cues[0].text, "你好，\n世界")
        self.assertEqual(track.cues[1].text, "顶部歌词")

        self.assertEqual(track.text_at(500), "")
        self.assertEqual(track.text_at(1000), "你好，\n世界")
        self.assertEqual(track.text_at(2000), "你好，\n世界\n顶部歌词")
        self.assertEqual(track.text_at(3600), "顶部歌词")
        self.assertEqual(track.text_at(4100), "")
        self.assertEqual(track.text_at(5100), "第三句")

    def test_ass_vector_drawings_are_not_shown_as_text(self) -> None:
        path = self._write(
            "effects.ass",
            r"""[Script Info]
Title: effects

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 1,0:00:01.00,0:00:03.00,opcn-box,,0,0,0,,{\an7\pos(112,643)\p1\fscx431}m 0 0 l 100 0 l 100 100 l 0 100{\p0}正常字幕
Dialogue: 1,0:00:01.00,0:00:03.00,opcn-box,,0,0,0,,{\p1}m 0 0 l 100 0 l 100 100 l 0 100
Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\clip(m 0 0 l 100 0 l 100 100 l 0 100)}真正的台词
""",
        )
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        self.assertEqual([cue.text for cue in track.cues], ["正常字幕", "真正的台词"])
        self.assertEqual(track.text_at(2000), "正常字幕\n真正的台词")

    def test_ass_positioned_karaoke_chars_merge_into_lyric_rows(self) -> None:
        path = self._write(
            "karaoke.ass",
            r"""[Script Info]
Title: karaoke

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 2,0:00:01.00,0:00:04.00,opjp-furigana,,0,0,0,,{\an5\pos(310,651)}き
Dialogue: 2,0:00:01.00,0:00:04.00,opjp,,0,0,0,,{\an5\pos(172,678)}キ
Dialogue: 2,0:00:01.00,0:00:04.00,opjp,,0,0,0,,{\an5\pos(138,678)}ド
Dialogue: 2,0:00:01.00,0:00:04.00,opjp,,0,0,0,,{\an5\pos(207,678)}ド
Dialogue: 1,0:00:01.00,0:00:04.00,opcn,,0,0,0,,{\an5\pos(755,40)}鹿
Dialogue: 1,0:00:01.00,0:00:04.00,opcn,,0,0,0,,{\an5\pos(721,40)}小
Dialogue: 1,0:00:01.00,0:00:04.00,opcn,,0,0,0,,{\an5\pos(721,40)}小
Dialogue: 1,0:00:01.00,0:00:04.00,opcn,,0,0,0,,{\an5\pos(790,40)}乱
Dialogue: 1,0:00:01.00,0:00:04.00,opcn-box,,0,0,0,,{\an5\pos(721,44)\p1\fscx34\fscy40}m 0 0 l 100 0 l 100 100 l 0 100 l 0 0
""",
        )
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        self.assertEqual(track.cue_count, 7)
        self.assertTrue(all("m 0 0" not in cue.text for cue in track.cues))
        # 同一行逐字按 x 拼回整句，纵向按 y 排序（上行中文、下行日文），注音样式跳过
        self.assertEqual(track.text_at(2000), "小鹿乱\nドキド")

    def test_ass_banner_effect_scrolls_at_top_not_bottom(self) -> None:
        path = self._write(
            "banner.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: STAFF,黑体,30,&H00FFFFFF,&HF0000000,&H00040404,&H00000000,-1,0,0,0,100,100,0,0,1,1,0,8,45,45,15,134

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:10.00,STAFF,,0,0,0,Banner;15;0;50,本片字幕由字幕组制作
""",
        )
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        self.assertEqual((track.play_res_x, track.play_res_y), (1280, 720))
        cue = track.cues[0]
        self.assertIsNotNone(cue.banner)
        assert cue.banner is not None
        self.assertEqual(cue.banner.delay_ms, 15.0)
        self.assertFalse(cue.banner.left_to_right)
        self.assertEqual(cue.banner.fade_width, 50.0)
        self.assertEqual(track.frame_at(500).layers, ())

        frame = track.frame_at(2000)
        self.assertTrue(frame.animated)
        self.assertEqual(frame.plain_text, "")  # 不再混进底部普通字幕
        self.assertEqual(len(frame.layers), 1)
        layer = frame.layers[0]
        self.assertEqual(layer.kind, "banner")
        self.assertEqual(layer.text, "本片字幕由字幕组制作")
        self.assertEqual(layer.elapsed_ms, 1000)
        self.assertLess(layer.y, 100.0)  # 顶部
        self.assertEqual(layer.style.size, 30.0)
        self.assertEqual(layer.align, 7)
        self.assertEqual(layer.banner_delay, 15.0)

        left_to_right = self._write(
            "banner-ltr.ass",
            """[Script Info]
PlayResX: 1280
PlayResY: 720
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:10.00,Default,,0,0,0,Banner;20;1;0,从左到右
""",
        )
        ltr = player.load_track(left_to_right)
        self.assertTrue(ltr.ok, ltr.error)
        self.assertTrue(ltr.cues[0].banner is not None and ltr.cues[0].banner.left_to_right)
        self.assertEqual(ltr.cues[0].banner.delay_ms, 20.0)

    def test_ass_move_fade_alpha_and_scale_animation(self) -> None:
        path = self._write(
            "motion.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: OPCN,方正大标宋_GBK,41,&H00FFFFFF,&H000000FF,&H00000000,&H00454545,0,0,0,0,100,100,0,0,1,0,4,3,20,20,20,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 1,0:00:01.00,0:00:02.00,OPCN,,0,0,0,,{\move(100,600,200,600)\fscx120\t(,\fscx100)\alpha&HC8&\fad(200,0)}在
""",
        )
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        cue = track.cues[0]
        self.assertEqual(cue.move, (100.0, 600.0, 200.0, 600.0, 0, 1000))
        self.assertEqual((cue.fscx, cue.fscy), (120.0, 100.0))
        self.assertEqual((cue.alpha, cue.fad_in_ms, cue.fad_out_ms), (200, 200, 0))
        self.assertEqual(len(cue.transforms), 1)
        self.assertEqual(track.frame_at(1000).layers[0].opacity, 0.0)

        mid = track.frame_at(1500)
        self.assertTrue(mid.animated)
        layer = mid.layers[0]
        self.assertAlmostEqual(layer.x, 150.0, places=3)
        self.assertAlmostEqual(layer.y, 600.0, places=3)
        self.assertAlmostEqual(layer.scale_x, 1.1, places=3)
        self.assertAlmostEqual(layer.opacity, (1.0 - 200 / 255.0), places=3)
        self.assertEqual(layer.align, 3)
        self.assertEqual(layer.style.primary_color, "#FFFFFF")
        self.assertEqual(track.frame_at(2000).layers, ())

    def test_ass_unpositioned_fade_stays_bottom_center(self) -> None:
        path = self._write(
            "fade.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,黑体,39,&H00FFFFFF,&HF0000000,&H000000FF,&H00000000,-1,0,0,0,100,100,0,0,1,1.5,0,2,45,45,15,134

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\fad(200,200)}淡入淡出
""",
        )
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        start = track.frame_at(1000)
        self.assertTrue(start.animated)
        layer = start.layers[0]
        self.assertEqual((layer.x, layer.y, layer.align), (640.0, 705.0, 2))
        self.assertAlmostEqual(layer.opacity, 0.0, places=3)
        mid = track.frame_at(1500)
        self.assertAlmostEqual(mid.layers[0].opacity, 1.0, places=3)

    def test_ass_static_position_keeps_alignment_without_animation(self) -> None:
        path = self._write(
            "pos.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,黑体,39,&H00FFFFFF,&HF0000000,&H000000FF,&H00000000,-1,0,0,0,100,100,0,0,1,1.5,0,2,45,45,15,134
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\an8\pos(640,20)}顶部说明
Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,普通底部字幕
""",
        )
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        frame = track.frame_at(2000)
        self.assertFalse(frame.animated)
        self.assertEqual(frame.plain_text, "普通底部字幕")
        self.assertEqual(len(frame.layers), 1)
        layer = frame.layers[0]
        self.assertEqual((layer.kind, layer.text, layer.x, layer.y, layer.align), ("text", "顶部说明", 640.0, 20.0, 8))

    def test_ass_events_after_extradata_still_parsed(self) -> None:
        # 导出的 ASS 若把 [Aegisub Extradata] 放在 Format 与 Dialogue 之间，事件仍要能读
        path = self._write(
            "extra.ass",
            """[Script Info]
Title: demo

[V4+ Styles]
Format: Name, Fontname
Style: Default,Arial

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Comment: 0,0:00:00.00,0:00:00.00,Default,,0,0,0,,说明

[Aegisub Extradata]
Data: 1,abc

Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,第一句
Dialogue: 0,0:00:04.00,0:00:05.00,Default,,0,0,0,,第二句
""",
        )
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        self.assertEqual(track.cue_count, 2)
        self.assertEqual(track.text_at(2000), "第一句")
        self.assertEqual(track.text_at(4500), "第二句")

    def test_srt_and_vtt_tracks(self) -> None:
        srt = self._write(
            "ep.srt",
            "1\n00:00:01,000 --> 00:00:02,000\n<i>Hello</i> &amp; world\n\n"
            "2\n00:00:02,500 --> 00:00:03,000\nSecond\n",
        )
        srt_track = player.load_track(srt)
        self.assertTrue(srt_track.ok, srt_track.error)
        self.assertEqual(srt_track.kind, "srt")
        self.assertEqual(srt_track.text_at(1200), "Hello & world")
        self.assertEqual(srt_track.text_at(2600), "Second")

        vtt = self._write(
            "ep.vtt",
            "WEBVTT\n\n00:00.000 --> 00:01.500 align:start\n<v Speaker>第一行</v>\n\n"
            "00:00:02.000 --> 00:00:04.000\n<00:00:02.500><c.yellow>第二行</c>\n",
        )
        vtt_track = player.load_track(vtt)
        self.assertTrue(vtt_track.ok, vtt_track.error)
        self.assertEqual(vtt_track.kind, "vtt")
        self.assertEqual(vtt_track.text_at(700), "第一行")
        self.assertEqual(vtt_track.text_at(2000), "第二行")

    def test_broken_or_unsupported_subtitle_reports_error(self) -> None:
        missing = player.load_track(self.root / "ghost.ass")
        self.assertFalse(missing.ok)
        self.assertIn("字幕解析失败", missing.error)

        unsupported = player.load_track(self._write("ep.sub", "x"))
        self.assertFalse(unsupported.ok)
        self.assertIn("不支持", unsupported.error)

        empty = player.load_track(self._write("empty.srt", "1\n00:00:01,000 --> 00:00:02,000\n\n"))
        self.assertFalse(empty.ok)
        self.assertIn("没有可显示", empty.error)
        self.assertEqual(empty.text_at(1000), "")

    def test_format_ms(self) -> None:
        self.assertEqual(player.format_ms(-5), "00:00")
        self.assertEqual(player.format_ms(65_000), "01:05")
        self.assertEqual(player.format_ms(3_665_000), "1:01:05")

    # ------------------------------------------------------------------ SUP / PGS

    @staticmethod
    def _sup_packet(pts_ms: int, seg_type: int, payload: bytes) -> bytes:
        pts = int(round(pts_ms * 90))
        return (
            b"PG"
            + pts.to_bytes(4, "big")
            + pts.to_bytes(4, "big")
            + bytes((seg_type,))
            + len(payload).to_bytes(2, "big")
            + payload
        )

    def _sup_pcs(
        self,
        pts_ms: int,
        *,
        state: int = 0x80,
        palette_id: int = 0,
        objects: list[tuple[int, int, int]] | None = None,
        width: int = 1920,
        height: int = 1080,
    ) -> bytes:
        refs = objects or []
        payload = (
            width.to_bytes(2, "big")
            + height.to_bytes(2, "big")
            + bytes((0x10,))
            + (0).to_bytes(2, "big")
            + bytes((state, 0, palette_id, len(refs)))
        )
        for oid, x, y in refs:
            payload += (
                oid.to_bytes(2, "big")
                + b"\x00"
                + b"\x00"
                + x.to_bytes(2, "big")
                + y.to_bytes(2, "big")
            )
        return self._sup_packet(pts_ms, 0x16, payload)

    def _sup_wds(self, pts_ms: int, width: int = 1920, height: int = 1080) -> bytes:
        payload = b"\x01" + b"\x00" + (0).to_bytes(2, "big") * 2 + (
            width.to_bytes(2, "big") + height.to_bytes(2, "big")
        )
        return self._sup_packet(pts_ms, 0x17, payload)

    def _sup_pds(self, pts_ms: int, entries: list[tuple[int, int, int, int, int]]) -> bytes:
        payload = b"\x00\x00" + b"".join(bytes(entry) for entry in entries)
        return self._sup_packet(pts_ms, 0x14, payload)

    def _sup_ods_first(
        self, pts_ms: int, oid: int, width: int, height: int, rle: bytes, total_rle: int
    ) -> bytes:
        payload = (
            oid.to_bytes(2, "big")
            + b"\x00\x80"
            + (total_rle + 4).to_bytes(3, "big")
            + width.to_bytes(2, "big")
            + height.to_bytes(2, "big")
            + rle
        )
        return self._sup_packet(pts_ms, 0x15, payload)

    def _sup_ods_cont(self, pts_ms: int, oid: int, rle: bytes) -> bytes:
        payload = oid.to_bytes(2, "big") + b"\x00\x40" + rle
        return self._sup_packet(pts_ms, 0x15, payload)

    def test_sup_pgs_parse_and_decode_white_bitmap(self) -> None:
        entries = [
            (0, 16, 128, 128, 0),  # 透明
            (1, 235, 128, 128, 255),  # 白色
        ]
        rle = bytes((1,)) * 16  # 4×4 全部索引 1
        data = (
            self._sup_pcs(1000, objects=[(1, 10, 20)])
            + self._sup_wds(1000)
            + self._sup_pds(1000, entries)
            + self._sup_ods_first(1000, 1, 4, 4, rle, len(rle))
            + self._sup_packet(1000, 0x80, b"")
            + self._sup_pcs(3000, state=0x00, objects=[], palette_id=0)
            + self._sup_wds(3000)
            + self._sup_packet(3000, 0x80, b"")
        )
        path = self.root / "Movie.extractmx.en.sup"
        path.write_bytes(data)
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        self.assertEqual(track.kind, "sup")
        self.assertTrue(track.has_images)
        self.assertEqual(track.cue_count, 1)
        self.assertEqual(track.text_at(1000), "")
        cue = track.image_at(1000)
        self.assertIsNotNone(cue)
        assert cue is not None
        self.assertEqual((cue.start_ms, cue.end_ms), (1000, 3000))
        self.assertEqual((cue.x, cue.y, cue.width, cue.height), (10, 20, 4, 4))
        self.assertEqual((cue.video_width, cue.video_height), (1920, 1080))
        self.assertIsNone(track.image_at(999))
        self.assertIsNone(track.image_at(3000))
        rgba = player.decode_image_cue(cue)
        self.assertEqual(len(rgba), 4 * 4 * 4)
        self.assertEqual(rgba[:4], bytes((255, 255, 255, 255)))
        self.assertEqual(rgba[-4:], bytes((255, 255, 255, 255)))

    def test_sup_rle_eol_after_full_row_does_not_insert_blank_row(self) -> None:
        # 行刚写满 width 就遇到 EOL 时，不应再补一整行空像素
        data = bytes((1,)) * 4 + b"\x00\x00" + bytes((2, 2)) + b"\x00\x00"
        self.assertEqual(
            player._decode_rle(data, 4, 2),
            bytes((1, 1, 1, 1, 2, 2, 0, 0)),
        )

    def test_sup_fragmented_ods_and_broken_file(self) -> None:
        entries = [(1, 235, 128, 128, 255)]
        rle = bytes((1,)) * 16
        pt = 500
        data = (
            self._sup_pcs(pt, objects=[(1, 0, 0)])
            + self._sup_wds(pt)
            + self._sup_pds(pt, entries)
            + self._sup_ods_first(pt, 1, 4, 4, rle[:8], len(rle))
            + self._sup_ods_cont(pt, 1, rle[8:])
            + self._sup_packet(pt, 0x80, b"")
            + self._sup_pcs(1500, state=0x00, objects=[], palette_id=0)
            + self._sup_packet(1500, 0x80, b"")
        )
        path = self.root / "frag.sup"
        path.write_bytes(data)
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        cue = track.image_at(600)
        self.assertIsNotNone(cue)
        assert cue is not None
        self.assertEqual((cue.start_ms, cue.end_ms), (500, 1500))
        self.assertEqual(len(player.decode_image_cue(cue)), 64)

        empty = self.root / "empty.sup"
        empty.write_bytes(b"")
        self.assertFalse(player.load_track(empty).ok)
        self.assertIn("字幕解析失败", player.load_track(empty).error)
        broken = self.root / "broken.sup"
        broken.write_bytes(b"XX" * 10)
        failed = player.load_track(broken)
        self.assertFalse(failed.ok)
        self.assertIn("字幕解析失败", failed.error)


if __name__ == "__main__":
    unittest.main()
