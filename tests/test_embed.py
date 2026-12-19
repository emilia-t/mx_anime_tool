"""内嵌字幕提取（MKV 文本字幕 + player 统一时间轴）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from minxi.core import embed, mkv, player
from tests import fixture_mkv as fx

ID_TRACK_NUMBER = b"\xd7"
ID_TRACK_TYPE = b"\x83"
ID_CODEC_ID = b"\x86"
ID_TRACK_NAME = b"\x53\x6e"
ID_LANGUAGE = b"\x22\xb5\x9c"
ID_FLAG_DEFAULT = b"\x88"
ID_FLAG_FORCED = b"\x55\xaa"
ID_CODEC_PRIVATE = b"\x63\xa2"
ID_TIME_CODE = b"\xe7"
ID_SIMPLE_BLOCK = b"\xa3"
ID_BLOCK_GROUP = b"\xa0"
ID_BLOCK = b"\xa1"
ID_BLOCK_DURATION = b"\x9b"


def track_entry(
    number: int,
    track_type: int,
    *,
    codec: str,
    language: str = "",
    name: str = "",
    default: bool = False,
    forced: bool = False,
    private: bytes = b"",
) -> bytes:
    parts = [
        fx.elem(ID_TRACK_NUMBER, fx.uint(number)),
        fx.elem(ID_TRACK_TYPE, fx.uint(track_type)),
        fx.elem(ID_CODEC_ID, fx.text(codec)),
        fx.elem(ID_FLAG_DEFAULT, fx.uint(1 if default else 0)),
        fx.elem(ID_FLAG_FORCED, fx.uint(1 if forced else 0)),
    ]
    if name:
        parts.append(fx.elem(ID_TRACK_NAME, fx.text(name)))
    if language:
        parts.append(fx.elem(ID_LANGUAGE, fx.text(language)))
    if private:
        parts.append(fx.elem(ID_CODEC_PRIVATE, private))
    return fx.elem(fx.ID_TRACK_ENTRY, b"".join(parts))


def block(track_no: int, rel_ms: int, payload: str) -> bytes:
    return (
        fx.vint(track_no)
        + int(rel_ms).to_bytes(2, "big", signed=True)
        + b"\x00"
        + payload.encode("utf-8")
    )


def build_video() -> bytes:
    tracks = fx.elem(
        fx.ID_TRACKS,
        b"".join(
            [
                track_entry(1, 1, codec="V_MPEG4/ISO/AVC", default=True),
                track_entry(
                    3,
                    17,
                    codec="S_TEXT/ASS",
                    language="und",
                    name="SC",
                    default=True,
                    private=b"[Script Info]\nTitle: sc\n",
                ),
                track_entry(
                    4,
                    17,
                    codec="S_TEXT/ASS",
                    language="und",
                    name="TC",
                    default=False,
                ),
                track_entry(
                    5,
                    17,
                    codec="S_TEXT/UTF8",
                    language="chi",
                    name="简体",
                    default=False,
                ),
                track_entry(6, 17, codec="S_HDMV/PGS", language="chi", name="PGS字幕"),
            ]
        ),
    )
    cluster = fx.elem(
        fx.ID_CLUSTER,
        b"".join(
            [
                fx.elem(ID_TIME_CODE, fx.uint(1000)),
                # 轨道 3：ASS BlockGroup，带时长（起始 1000+500 = 1500ms）
                fx.elem(
                    ID_BLOCK_GROUP,
                    fx.elem(
                        ID_BLOCK,
                        block(3, 500, "1,0,*Default,NTP,0000,0000,0000,,{\\an8}你好，世界"),
                    )
                    + fx.elem(ID_BLOCK_DURATION, fx.uint(1200)),
                ),
                # 轨道 3：ASS SimpleBlock（无 BlockDuration，按下一段起点补结束时间）
                fx.elem(
                    ID_SIMPLE_BLOCK,
                    block(3, 2500, "2,0,*Default,NTP,0000,0000,0000,,第二句,带逗号"),
                ),
                # 轨道 3：ASS 定位逐字歌词
                fx.elem(
                    ID_BLOCK_GROUP,
                    fx.elem(
                        ID_BLOCK,
                        block(3, 5000, "3,0,*Default,NTP,0000,0000,0000,,{\\pos(100,200)}歌"),
                    )
                    + fx.elem(ID_BLOCK_DURATION, fx.uint(900)),
                ),
                fx.elem(
                    ID_BLOCK_GROUP,
                    fx.elem(
                        ID_BLOCK,
                        block(3, 5000, "4,0,*Default,NTP,0000,0000,0000,,{\\pos(140,200)}词"),
                    )
                    + fx.elem(ID_BLOCK_DURATION, fx.uint(900)),
                ),
                # 轨道 4：繁体
                fx.elem(
                    ID_BLOCK_GROUP,
                    fx.elem(ID_BLOCK, block(4, 500, "1,0,*Default,TC,0000,0000,0000,,你好，世界"))
                    + fx.elem(ID_BLOCK_DURATION, fx.uint(1200)),
                ),
                # 轨道 5：UTF8（SRT 文本）
                fx.elem(
                    ID_BLOCK_GROUP,
                    fx.elem(ID_BLOCK, block(5, 500, "内嵌 SRT 字幕"))
                    + fx.elem(ID_BLOCK_DURATION, fx.uint(2000)),
                ),
                # 轨道 6：图形字幕块（不解析正文）
                fx.elem(
                    ID_BLOCK_GROUP,
                    fx.elem(ID_BLOCK, block(6, 500, "binary"))
                    + fx.elem(ID_BLOCK_DURATION, fx.uint(1000)),
                ),
                # 空正文块应被忽略
                fx.elem(
                    ID_BLOCK_GROUP,
                    fx.elem(ID_BLOCK, block(3, 0, "9,0,*Default,NTP,0000,0000,0000,,"))
                    + fx.elem(ID_BLOCK_DURATION, fx.uint(0)),
                ),
            ]
        ),
    )
    body = tracks + cluster
    segment = fx.elem(fx.ID_SEGMENT, body)
    header = fx.elem(fx.ID_EBML_HEADER, fx.elem(b"\x42\x82", fx.text("matroska")))
    return header + segment


class TestEmbedMkv(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.video = self.root / "[Group] Test [01][ASSx2].mkv"
        self.video.write_bytes(build_video())

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_track_metadata_and_codec_private(self) -> None:
        info = mkv.read_info(self.video)
        subs = info.subtitles
        self.assertEqual([t.number for t in subs], [3, 4, 5, 6])
        self.assertEqual(subs[0].name, "SC")
        self.assertTrue(subs[0].default)
        self.assertIn(b"Title: sc", subs[0].codec_private)

    def test_raw_extraction_reads_ass_srt_and_marks_bitmap_error(self) -> None:
        tracks = {track.number: track for track in embed.read_subtitles(self.video)}
        self.assertEqual(set(tracks), {3, 4, 5, 6})
        sc = tracks[3]
        self.assertTrue(sc.ok)
        self.assertEqual(sc.kind, "ass")
        self.assertEqual(sc.name, "SC")
        self.assertEqual(len(sc.events), 4)  # 空正文块被跳过
        first = sc.events[0]
        self.assertEqual((first.start_ms, first.end_ms), (1500, 2700))
        self.assertEqual(first.text, "{\\an8}你好，世界")
        self.assertEqual(sc.events[1].text, "第二句,带逗号")
        # 没有 BlockDuration 的块按下一段起点补结束时间
        self.assertEqual((sc.events[1].start_ms, sc.events[1].end_ms), (3500, 6000))
        tc = tracks[4]
        self.assertTrue(tc.ok)
        self.assertEqual(tc.events[0].text, "你好，世界")
        srt = tracks[5]
        self.assertEqual(srt.kind, "srt")
        self.assertEqual(srt.events[0].text, "内嵌 SRT 字幕")
        self.assertEqual((srt.events[0].start_ms, srt.events[0].end_ms), (1500, 3500))
        pgs = tracks[6]
        self.assertFalse(pgs.ok)
        self.assertIn("PGS", pgs.error)

    def test_player_converts_to_ordered_tracks_and_cues(self) -> None:
        tracks = player.read_embedded_subtitles(self.video)
        self.assertEqual([t.track_number for t in tracks if t.ok], [3, 5, 4])
        self.assertEqual([t.display_name for t in tracks if t.ok], ["内嵌 #3 SC", "内嵌 #5 简体", "内嵌 #4 TC"])
        self.assertEqual(tracks[-1].error, "暂不支持显示该内嵌字幕编码（PGS）")
        sc = tracks[0]
        self.assertTrue(sc.embedded)
        self.assertEqual(sc.kind, "ass")
        self.assertEqual(sc.cue_count, 4)
        self.assertEqual(sc.text_at(1600), "你好，世界")
        self.assertEqual(sc.text_at(3200), "")  # 两句之间的空档
        self.assertEqual(sc.text_at(3600), "第二句,带逗号")
        self.assertEqual(sc.text_at(5500), "第二句,带逗号")
        # 同一时间两条带 \pos 的逐字歌词按 x 拼成一行
        self.assertEqual(sc.text_at(6200), "歌词")
        self.assertEqual(tracks[1].text_at(2000), "内嵌 SRT 字幕")
        self.assertEqual(tracks[2].text_at(1600), "你好，世界")

    def test_missing_or_broken_or_non_mkv_returns_empty(self) -> None:
        self.assertEqual(embed.read_subtitles(self.root / "nope.mkv"), [])
        broken = self.root / "broken.mkv"
        broken.write_bytes(b"not a video")
        self.assertEqual(embed.read_subtitles(broken), [])
        self.assertEqual(embed.read_subtitles(self.root / "x.mp4"), [])
        self.assertEqual(player.read_embedded_subtitles(broken), [])


if __name__ == "__main__":
    unittest.main()
