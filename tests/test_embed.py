"""内嵌字幕提取（MKV 文本字幕 / PGS 图形字幕 + player 统一时间轴）。"""

from __future__ import annotations

import tempfile
import unittest
import zlib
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


def pgs_block(track_no: int, rel_ms: int, payload: bytes) -> bytes:
    """PGS 块：载荷是二进制（zlib 压缩的 PGS 段序列），不是文本。"""
    return (
        fx.vint(track_no)
        + int(rel_ms).to_bytes(2, "big", signed=True)
        + b"\x00"
        + payload
    )


def pgs_segment(seg_type: int, payload: bytes) -> bytes:
    """一个 PGS 段：类型(1) + 长度(2) + 数据。"""
    return bytes((seg_type,)) + len(payload).to_bytes(2, "big") + payload


def pgs_display_set() -> bytes:
    """一个完整的 PGS 显示集：PCS + PDS + ODS + END（4×4 白色位图）。"""
    # PCS：1920×1080，state=0x80（epoch start），palette 0，引用 1 个对象
    pcs = (
        (1920).to_bytes(2, "big")
        + (1080).to_bytes(2, "big")
        + b"\x10"
        + (0).to_bytes(2, "big")
        + bytes((0x80, 0, 0, 1))
        + (1).to_bytes(2, "big")  # object id
        + b"\x00\x00"  # flags
        + (10).to_bytes(2, "big")  # x
        + (20).to_bytes(2, "big")  # y
    )
    # PDS：索引 0 透明、索引 1 白色
    pds = b"\x00\x00" + bytes((0, 16, 128, 128, 0)) + bytes((1, 235, 128, 128, 255))
    rle = bytes((1,)) * 16  # 4×4 全部索引 1
    ods = (
        (1).to_bytes(2, "big")
        + b"\x00\x80"
        + (len(rle) + 4).to_bytes(3, "big")
        + (4).to_bytes(2, "big")
        + (4).to_bytes(2, "big")
        + rle
    )
    return (
        pgs_segment(0x16, pcs)
        + pgs_segment(0x14, pds)
        + pgs_segment(0x15, ods)
        + pgs_segment(0x80, b"")
    )


def build_pgs_video() -> bytes:
    """构造一条内嵌 PGS 轨：一个显示集（zlib 压缩）+ 一个清屏显示集。"""
    tracks = fx.elem(
        fx.ID_TRACKS,
        track_entry(7, 17, codec="S_HDMV/PGS", language="jpn", name="PGS字幕", default=True),
    )
    cluster = fx.elem(
        fx.ID_CLUSTER,
        b"".join(
            [
                fx.elem(ID_TIME_CODE, fx.uint(1000)),
                fx.elem(
                    ID_SIMPLE_BLOCK,
                    pgs_block(7, 500, zlib.compress(pgs_display_set())),
                ),
                # 1500ms 后的清屏显示集：PCS 无对象引用 + END
                fx.elem(
                    ID_SIMPLE_BLOCK,
                    pgs_block(
                        7,
                        3500,
                        zlib.compress(
                            pgs_segment(
                                0x16,
                                (1920).to_bytes(2, "big")
                                + (1080).to_bytes(2, "big")
                                + b"\x10"
                                + (0).to_bytes(2, "big")
                                + bytes((0x00, 0, 0, 0)),
                            )
                            + pgs_segment(0x80, b"")
                        ),
                    ),
                ),
            ]
        ),
    )
    body = tracks + cluster
    segment = fx.elem(fx.ID_SEGMENT, body)
    header = fx.elem(fx.ID_EBML_HEADER, fx.elem(b"\x42\x82", fx.text("matroska")))
    return header + segment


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

    def test_raw_extraction_reads_ass_srt_and_pgs_blocks(self) -> None:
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
        self.assertEqual(pgs.kind, "pgs")
        self.assertTrue(pgs.ok)  # 图形块不再报错，交给 player 解码
        self.assertEqual(len(pgs.image_blocks), 1)
        self.assertEqual(pgs.image_blocks[0][0], 1500)
        self.assertEqual(pgs.image_blocks[0][2], b"binary")

    def test_player_converts_to_ordered_tracks_and_cues(self) -> None:
        tracks = player.read_embedded_subtitles(self.video)
        self.assertEqual([t.track_number for t in tracks if t.ok], [3, 5, 4])
        self.assertEqual([t.display_name for t in tracks if t.ok], ["内嵌 #3 SC", "内嵌 #5 简体", "内嵌 #4 TC"])
        # PGS 块是无效载荷（"binary"），player 解码后没有可显示画面
        self.assertEqual(tracks[-1].error, "内嵌 PGS 字幕里没有可显示的画面。")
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

    def test_embedded_pgs_decodes_into_image_cues(self) -> None:
        """真实 PGS 显示集：embed 收块 → player 解 ImageCue → 位图解码。"""
        pgs_video = self.root / "[Group] PGS [01].mkv"
        pgs_video.write_bytes(build_pgs_video())

        raws = {r.number: r for r in embed.read_subtitles(pgs_video)}
        self.assertEqual(set(raws), {7})
        pgs = raws[7]
        self.assertEqual(pgs.kind, "pgs")
        self.assertTrue(pgs.ok)
        self.assertEqual(len(pgs.image_blocks), 2)
        self.assertEqual(pgs.image_blocks[0][0], 1500)

        tracks = player.read_embedded_subtitles(pgs_video)
        self.assertEqual(len(tracks), 1)
        track = tracks[0]
        self.assertTrue(track.ok, track.error)
        self.assertEqual(track.kind, "pgs")
        self.assertTrue(track.embedded)
        self.assertTrue(track.has_images)
        self.assertEqual(track.display_name, "内嵌 #7 PGS字幕")
        self.assertEqual(track.cue_count, 1)

        cue = track.image_at(1500)
        self.assertIsNotNone(cue)
        assert cue is not None
        self.assertEqual((cue.start_ms, cue.end_ms), (1500, 4500))
        self.assertEqual((cue.x, cue.y, cue.width, cue.height), (10, 20, 4, 4))
        self.assertEqual((cue.video_width, cue.video_height), (1920, 1080))
        self.assertIsNotNone(track.image_at(4499))  # 结束时间点是开区间
        self.assertIsNone(track.image_at(4500))  # 清屏后不再显示

        rgba = player.decode_image_cue(cue)
        self.assertEqual(len(rgba), 4 * 4 * 4)
        self.assertEqual(rgba[:4], bytes((255, 255, 255, 255)))
        self.assertEqual(rgba[-4:], bytes((255, 255, 255, 255)))

    def test_missing_or_broken_or_non_mkv_returns_empty(self) -> None:
        self.assertEqual(embed.read_subtitles(self.root / "nope.mkv"), [])
        broken = self.root / "broken.mkv"
        broken.write_bytes(b"not a video")
        self.assertEqual(embed.read_subtitles(broken), [])
        self.assertEqual(embed.read_subtitles(self.root / "x.mp4"), [])
        self.assertEqual(player.read_embedded_subtitles(broken), [])

    def test_cancel_stops_embedded_scan_early(self) -> None:
        """后台扫内嵌字幕时，取消回调应立即终止（切集 / 关闭不空耗磁盘）。"""
        self.assertEqual(
            embed.read_subtitles(self.video, should_cancel=lambda: True), []
        )
        checks = 0

        def cancel_after_first_check() -> bool:
            nonlocal checks
            checks += 1
            return checks > 1

        self.assertEqual(
            player.read_embedded_subtitles(
                self.video, should_cancel=cancel_after_first_check
            ),
            [],
        )
        self.assertGreaterEqual(checks, 2)


if __name__ == "__main__":
    unittest.main()
