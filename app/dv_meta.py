"""Dolby Vision 容器元数据：给 ISO BMFF（MP4/MOV）补 dvvC 配置盒。

背景（2026-11-28）：x265 重编码后即使把 DV RPU 注入回码流，MP4/MOV 的
`dvvC`（Dolby Vision configuration record）仍会缺失，播放器就不会把它当杜比视界。
ffmpeg 只在解复用器提供 DOVI side data 时才写这个盒，重编码链路没有。

这里按 ISO/IEC 14496-15 的 Dolby Vision 配置记录布局，手工写入 24 字节
`dvvC` 盒（4 字节版本 + 1 字节 profile + 1 字节 level + 1 字节信号位 + 17 字节保留），
并同步更新 stsd / stbl / minf / mdia / trak / moov 的 box size。

只处理 32-bit box size（moov 不可能超过 4GB）；遇到 64-bit 或压缩 moov 直接放弃。
"""
from __future__ import annotations

from pathlib import Path

# 视频 sample entry：H.265 的四种写法
_SAMPLE_ENTRIES = {b"hvc1", b"hev1", b"dvhe", b"dvh1"}
# 需要向下遍历的容器盒
_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd"}


def build_dovi_config(profile: int, level: int, bl_compatibility_id: int) -> bytes:
    """生成 24 字节 DOVI 配置记录（不含 box 头）。

    字段是位打包的（与源片 dvvC 实测一致）：
      version_major 8 | version_minor 8 |
      profile 7 | level 6 | rpu 1 | el 1 | bl 1 | compat 4 | reserved 4 |
      reserved 128
    例：profile=8 / level=7 / compat=4（HLG 基础层）→ 01 00 10 3d 40。
    """
    packed = (
        ((profile & 0x7F) << 17)
        | ((level & 0x3F) << 11)
        | (1 << 10)          # rpu_present
        | (0 << 9)           # el_present
        | (1 << 8)           # bl_present
        | ((bl_compatibility_id & 0x0F) << 4)
    )
    return bytes([1, 0]) + packed.to_bytes(3, "big") + b"\x00" * 19


def _box(box_type: bytes, payload: bytes) -> bytes:
    return (len(payload) + 8).to_bytes(4, "big") + box_type + payload


def _iter_boxes(data: bytes, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        size = int.from_bytes(data[pos:pos + 4], "big")
        typ = data[pos + 4:pos + 8]
        header = 8
        if size == 1:
            if pos + 16 > end:
                return
            size = int.from_bytes(data[pos + 8:pos + 16], "big")
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            return
        yield pos, size, typ, header
        pos += size


def _rewrite(data: bytes, start: int, end: int, cfg: bytes, state: dict) -> bytes:
    """递归重建 [start,end) 内的盒子；在视频 sample entry 的 hvcC 之后插入 dvvC。"""
    out = bytearray()
    for pos, size, typ, header in _iter_boxes(data, start, end):
        body_start = pos + header
        body_end = pos + size

        if typ in _CONTAINERS or typ in _SAMPLE_ENTRIES:
            # stsd：8 字节 version/flags + entry_count；
            # VisualSampleEntry：6 reserved + 2 data_ref + 70 字节固定字段（含 32 字节 compressorname）。
            if typ == b"stsd":
                skip = 8
            elif typ in _SAMPLE_ENTRIES:
                skip = 78  # VisualSampleEntry 固定字段：6+2+16+4+8+4+2+32+2+2
            else:
                skip = 0
            child_start = body_start + skip
            children = _rewrite(data, child_start, body_end, cfg, state)
            inner = data[body_start:child_start] + children
            out += (len(inner) + header).to_bytes(4, "big") + typ + inner
            continue

        raw = data[pos:body_end]
        if typ == b"hvcC" and state["inserted"] == 0:
            out += raw
            out += _box(b"dvvC", cfg)
            state["inserted"] = 1
            continue
        out += raw
    return bytes(out)


def _shift_chunk_offsets(moov: bytes, delta: int) -> bytes:
    """moov 在 mdat 之前时，补盒会让 mdat 后移 delta，必须同步平移 stco/co64。"""
    out = bytearray(moov)

    def walk(start: int, stop: int) -> None:
        for pos, size, typ, header in _iter_boxes(moov, start, stop):
            if typ in (b"stco", b"co64"):
                payload = pos + header + 8  # version/flags(4) + entry_count(4)
                count = int.from_bytes(moov[pos + header + 4:pos + header + 8], "big")
                width = 4 if typ == b"stco" else 8
                for i in range(count):
                    off = payload + i * width
                    if off + width > pos + size:
                        break
                    val = int.from_bytes(out[off:off + width], "big") + delta
                    out[off:off + width] = val.to_bytes(width, "big")
            elif typ in (b"moov", b"trak", b"mdia", b"minf", b"stbl"):
                walk(pos + header, pos + size)

    walk(0, len(moov))
    return bytes(out)


def patch_mp4_dovi(path: Path, profile: int, level: int, bl_compatibility_id: int) -> bool:
    """给 MP4/MOV 补 dvvC；成功返回 True。已存在或结构不支持时返回 False。"""
    data = path.read_bytes()
    top = list(_iter_boxes(data, 0, len(data)))
    moov = next((b for b in top if b[2] == b"moov"), None)
    if moov is None:
        return False
    _, moov_size, _, moov_header = moov
    if moov_size > 0xFFFFFFFF:
        return False

    # 已有 dvvC 就不要重复插入
    if b"dvvC" in data[moov[0]:moov[0] + moov_size]:
        return False
    state = {"inserted": 0}
    cfg = build_dovi_config(profile, level, bl_compatibility_id)
    new_moov_body = _rewrite(data, moov[0] + moov_header, moov[0] + moov_size, cfg, state)
    if not state["inserted"]:
        return False

    new_moov = _box(b"moov", new_moov_body)
    delta = len(new_moov) - moov_size
    mdat = next((b for b in top if b[2] == b"mdat"), None)
    if delta and mdat is not None and moov[0] < mdat[0]:
        # moov 在 mdat 前（faststart）：平移所有 chunk offset
        shifted = _shift_chunk_offsets(new_moov, delta)
        new_moov = _box(b"moov", shifted[8:])
    out = bytearray()
    for pos, size, typ, _header in top:
        out += new_moov if typ == b"moov" else data[pos:pos + size]
    path.write_bytes(bytes(out))
    return True