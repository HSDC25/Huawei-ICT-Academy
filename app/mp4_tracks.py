"""MP4 数据轨搬运：把 FFmpeg 写不出来的轨道（`mett` 等）从源文件补回成品。

为什么需要这个模块
------------------
Android / 鸿蒙相机录制时会在 MP4 里带一条 `mett` 轨，载荷是
`com.android.camera.eisFrameVideo` 的逐帧防抖（EIS）元数据——本机实测一段
35.7 秒 / 1075 帧的视频，这条轨有 3.2 MB。FFmpeg **读**得出来
（`ffprobe` 显示 `codec_type=data, codec_tag=mett`），但 mp4 复用器**写不回去**：

    [mp4] Could not find tag for codec none in stream #2,
          codec not currently supported in container

`-tag:d mett`、`-strict -2`、`-movflags +use_metadata_tags` 全被拒；`-f mov`
能写，但会写成占位的 `stts` tag，再转回 mp4 依旧被拒。所以只要重编码
（加水印 / 转码 / 裁剪），这条轨必然丢。丢了不影响播放，但"原样保留"不成立，
也没法再做二次防抖。

做法
----
纯字节级搬运，不解码、不重编码：

1. 从源 moov 里挑出数据轨（stsd 样本条目类型是 `mett` / `mebx`）；
2. 按它的 stsz / stsc / stco 把样本读出来，拼成**一个 chunk**；
3. 重建 trak——只替换 stsc / stco，其余子盒（tkhd/mdhd/hdlr/stsd/stts）原样搬；
4. 新 trak 追加到成品 moov 末尾，moov 因此变长 `delta` 字节；
5. 成品原有 trak 的 stco / co64 偏移整体 `+delta`（mdat 被推后了）；
6. 样本数据作为新的 mdat 追加到文件尾部，新 trak 的 stco 指向它。

任何一步不符合预期就返回失败原因，**绝不改动成品**：先写临时文件，全部成功
才 `os.replace`。宁可少一条轨，也不能交出一个打不开的 mp4。
"""
from __future__ import annotations

import os
import struct
from pathlib import Path

# 只搬"数据轨"里确认过的样本条目类型。tmcd/text/字幕语义不同，
# 盲目搬来可能让播放器读到时间基准错乱的轨道，反而更糟。
_DATA_ENTRY_TYPES = (b"mett", b"mebx")

_U32_MAX = 0xFFFFFFFF

# 搬运要把整个成品的字节读进内存再做拼接（成品 + 源 = 峰值 2 倍体积）。
# 12 GB 的 ARM 机上并发 2 路转码，超过这个尺寸就跳过——丢一条元数据轨，
# 好过把进程 OOM 掉。手机拍的素材一般远小于 2 GB。
_MAX_COPY_BYTES = 2 * 1024 ** 3


class _BoxError(ValueError):
    """盒子结构不符合预期（截断、size 异常、缺少必需子盒）。"""


def _u32(b: bytes) -> int:
    return int.from_bytes(b, "big")


def _boxes(buf: bytes, start: int, end: int) -> list[dict]:
    """把 [start, end) 切成同级盒子列表。"""
    out: list[dict] = []
    pos = start
    while pos + 8 <= end:
        size = _u32(buf[pos:pos + 4])
        typ = bytes(buf[pos + 4:pos + 8])
        hdr = 8
        if size == 1:
            if pos + 16 > end:
                raise _BoxError(f"{typ!r} 的 64 位 size 越界")
            size = int.from_bytes(buf[pos + 8:pos + 16], "big")
            hdr = 16
        elif size == 0:
            size = end - pos  # 延伸到末尾，合法写法
        if size < hdr or pos + size > end:
            name = typ.decode("latin1") if all(32 <= c < 127 for c in typ) else f"0x{typ.hex()}"
            raise _BoxError(f"{name} 盒长度异常（{size} 字节，偏移 {pos}）")
        out.append({"type": typ, "start": pos, "hdr": hdr,
                    "payload": pos + hdr, "end": pos + size})
        pos += size
    return out


def _child(buf: bytes, box: dict, typ: bytes) -> dict | None:
    for b in _boxes(buf, box["payload"], box["end"]):
        if b["type"] == typ:
            return b
    return None


def _mkbox(typ: bytes, payload: bytes) -> bytes:
    """生成盒子；超过 4 GB 时自动用 64 位 largesize。"""
    size = len(payload) + 8
    if size <= _U32_MAX:
        return struct.pack(">I", size) + typ + payload
    return struct.pack(">I", 1) + typ + struct.pack(">Q", len(payload) + 16) + payload


def _stbl_of(buf: bytes, trak: dict) -> dict:
    mdia = _child(buf, trak, b"mdia")
    if mdia is None:
        raise _BoxError("trak 缺少 mdia")
    minf = _child(buf, mdia, b"minf")
    if minf is None:
        raise _BoxError("mdia 缺少 minf")
    stbl = _child(buf, minf, b"stbl")
    if stbl is None:
        raise _BoxError("minf 缺少 stbl")
    return stbl


def _sample_entry_type(buf: bytes, trak: dict) -> bytes:
    try:
        stbl = _stbl_of(buf, trak)
    except _BoxError:
        return b""
    stsd = _child(buf, stbl, b"stsd")
    if stsd is None:
        return b""
    entries = _boxes(buf, stsd["payload"] + 8, stsd["end"])  # 跳过 version/flags + entry_count
    return entries[0]["type"] if entries else b""


def _track_id(buf: bytes, trak: dict) -> int:
    tkhd = _child(buf, trak, b"tkhd")
    if tkhd is None:
        raise _BoxError("trak 缺少 tkhd")
    p = tkhd["payload"]
    off = p + (20 if buf[p] == 1 else 12)
    return _u32(buf[off:off + 4])


def _stsz_sizes(buf: bytes, stsz: dict) -> list[int]:
    p = stsz["payload"]
    sample_size = _u32(buf[p + 4:p + 8])
    count = _u32(buf[p + 8:p + 12])
    if sample_size:
        return [sample_size] * count
    if p + 12 + 4 * count > stsz["end"]:
        raise _BoxError("stsz 表长度不足")
    return [_u32(buf[p + 12 + 4 * i:p + 16 + 4 * i]) for i in range(count)]


def _stsc_entries(buf: bytes, stsc: dict) -> list[tuple[int, int]]:
    p = stsc["payload"]
    n = _u32(buf[p + 4:p + 8])
    if p + 8 + 12 * n > stsc["end"]:
        raise _BoxError("stsc 表长度不足")
    return [(_u32(buf[p + 8 + 12 * i:p + 12 + 12 * i]),
             _u32(buf[p + 12 + 12 * i:p + 16 + 12 * i])) for i in range(n)]


def _chunk_offsets(buf: bytes, stbl: dict) -> list[int]:
    stco = _child(buf, stbl, b"stco")
    if stco is not None:
        p = stco["payload"]
        n = _u32(buf[p + 4:p + 8])
        if p + 8 + 4 * n > stco["end"]:
            raise _BoxError("stco 表长度不足")
        return [_u32(buf[p + 8 + 4 * i:p + 12 + 4 * i]) for i in range(n)]
    co64 = _child(buf, stbl, b"co64")
    if co64 is not None:
        p = co64["payload"]
        n = _u32(buf[p + 4:p + 8])
        if p + 8 + 8 * n > co64["end"]:
            raise _BoxError("co64 表长度不足")
        return [int.from_bytes(buf[p + 8 + 8 * i:p + 16 + 8 * i], "big") for i in range(n)]
    raise _BoxError("stbl 里既没有 stco 也没有 co64")


def _read_samples(buf: bytes, stbl: dict) -> tuple[list[int], bytes]:
    """按 stsz/stsc/stco 把整轨样本按顺序读出来。"""
    stsz = _child(buf, stbl, b"stsz")
    stsc = _child(buf, stbl, b"stsc")
    if stsz is None or stsc is None:
        raise _BoxError("stbl 缺少 stsz/stsc")
    sizes = _stsz_sizes(buf, stsz)
    entries = _stsc_entries(buf, stsc)
    offsets = _chunk_offsets(buf, stbl)

    def per_chunk(chunk_idx: int) -> int:
        per = 0
        for first, count in entries:  # 按 first_chunk 升序
            if first <= chunk_idx:
                per = count
            else:
                break
        return per

    blob = bytearray()
    si = 0
    for ci, coff in enumerate(offsets, start=1):
        if si >= len(sizes):
            break
        pos = coff
        for _ in range(per_chunk(ci)):
            if si >= len(sizes):
                break
            n = sizes[si]
            if pos + n > len(buf):
                raise _BoxError("样本偏移越界（源文件被截断？）")
            blob += buf[pos:pos + n]
            pos += n
            si += 1
    if si != len(sizes):
        raise _BoxError(f"样本数不匹配：读到 {si}，stsz 声明 {len(sizes)}")
    if not blob:
        raise _BoxError("数据轨是空的")
    return sizes, bytes(blob)


def _rebuild_trak(buf: bytes, trak: dict, n_samples: int) -> tuple[bytes, int, int]:
    """重建 trak：stsc 改成"一个 chunk 装下全部样本"，stco 留占位。

    返回 (trak 字节, stco 目标位置在 trak payload 内的偏移, tkhd track_ID 在 trak payload 内的偏移)。
    """
    mdia = _child(buf, trak, b"mdia")
    minf = _child(buf, mdia, b"minf") if mdia else None
    stbl = _child(buf, minf, b"stbl") if minf else None
    tkhd = _child(buf, trak, b"tkhd")
    if not mdia or not minf or not stbl or not tkhd:
        raise _BoxError("trak 结构不完整")

    new_stsc = _mkbox(b"stsc", struct.pack(">IIIII", 0, 1, 1, n_samples, 1))
    # stco 载荷 = version/flags(4) + entry_count(4) + 一个 offset(4)；值先占位，装配后回填
    new_stco = _mkbox(b"stco", struct.pack(">III", 0, 1, 0))

    parts: list[bytes] = []
    stco_off_in_stbl = -1
    for b in _boxes(buf, stbl["payload"], stbl["end"]):
        if b["type"] == b"stsc":
            parts.append(new_stsc)
        elif b["type"] in (b"stco", b"co64"):
            stco_off_in_stbl = sum(len(x) for x in parts) + 16  # 盒头8 + version4 + count4
            parts.append(new_stco)
        else:
            parts.append(buf[b["start"]:b["end"]])
    if stco_off_in_stbl < 0:
        raise _BoxError("stbl 里没有 stco/co64 可替换")

    new_stbl = _mkbox(b"stbl", b"".join(parts))
    pre_minf = buf[minf["payload"]:stbl["start"]]
    new_minf = _mkbox(b"minf", pre_minf + new_stbl + buf[stbl["end"]:minf["end"]])
    pre_mdia = buf[mdia["payload"]:minf["start"]]
    new_mdia = _mkbox(b"mdia", pre_mdia + new_minf + buf[minf["end"]:mdia["end"]])
    pre_trak = buf[trak["payload"]:mdia["start"]]
    new_trak = _mkbox(b"trak", pre_trak + new_mdia + buf[mdia["end"]:trak["end"]])

    # 偏移要穿过三层容器头：trak(8) + mdia(8) + minf(8) + stbl(8)，
    # 漏掉任何一层都会把 stco 写到别的字段上（第一次写错就是漏了 pre_mdia 与 stbl 头，
    # 结果 stco 停在占位的 0，播放器从文件头开始读样本）。
    stco_off = (len(pre_trak) + 8 + len(pre_mdia) + 8 + len(pre_minf) + 8 + stco_off_in_stbl)
    pre_tkhd = buf[trak["payload"]:tkhd["start"]]
    id_off = len(pre_tkhd) + 8 + (20 if buf[tkhd["payload"]] == 1 else 12)
    return new_trak, stco_off, id_off


def _chunk_offset_fields(buf: bytes, moov: dict) -> list[tuple[int, int, bool]]:
    """列出 moov 里所有 stco/co64 条目的绝对位置（用于整体平移）。"""
    out: list[tuple[int, int, bool]] = []
    for trak in _boxes(buf, moov["payload"], moov["end"]):
        if trak["type"] != b"trak":
            continue
        try:
            stbl = _stbl_of(buf, trak)
        except _BoxError:
            continue
        for typ, width, is64 in ((b"stco", 4, False), (b"co64", 8, True)):
            box = _child(buf, stbl, typ)
            if box is None:
                continue
            n = _u32(buf[box["payload"] + 4:box["payload"] + 8])
            base = box["payload"] + 8
            for i in range(n):
                out.append((base + width * i, width, is64))
    return out


def _patch(out: bytearray, pos: int, value: int, width: int) -> None:
    if pos < 0 or pos + width > len(out):
        raise _BoxError(f"回填位置越界：{pos}")
    if width == 4:
        if value > _U32_MAX:
            raise _BoxError(f"偏移 {value} 超出 32 位")
        out[pos:pos + 4] = struct.pack(">I", value)
    else:
        out[pos:pos + 8] = struct.pack(">Q", value)


def preserve_data_tracks(src: Path, dst: Path) -> dict:
    """把 src 里的数据轨（mett/mebx）搬进 dst。

    返回 {"tracks": 搬运条数, "reason": 失败原因或 None}。
    失败时 dst 保持原样（先写临时文件，成功才替换）。
    """
    # 只处理 MP4/MOV：MKV/WebM 是 EBML，按 MP4 盒解析必然报"size 异常"。
    # 之前把 MKV 输出也送进来，才出现了 `b'\xaf@71' size 异常` 这种二进制乱码提示。
    if Path(dst).suffix.lower() not in (".mp4", ".mov", ".m4v"):
        return {"tracks": 0, "reason": None}
    try:
        if max(Path(src).stat().st_size, Path(dst).stat().st_size) > _MAX_COPY_BYTES:
            return {"tracks": 0,
                    "reason": "数据轨未保留：文件超过 2 GB，跳过字节级搬运以免占满内存"}
        src_buf = Path(src).read_bytes()
        dst_buf = Path(dst).read_bytes()
    except OSError as exc:
        return {"tracks": 0, "reason": f"数据轨未保留：读取文件失败 ({exc})"}

    try:
        src_top = _boxes(src_buf, 0, len(src_buf))
        dst_top = _boxes(dst_buf, 0, len(dst_buf))
        src_moov = next((b for b in src_top if b["type"] == b"moov"), None)
        dst_moov = next((b for b in dst_top if b["type"] == b"moov"), None)
        if src_moov is None or dst_moov is None:
            return {"tracks": 0, "reason": None}

        src_traks = [b for b in _boxes(src_buf, src_moov["payload"], src_moov["end"])
                     if b["type"] == b"trak"]
        dst_traks = [b for b in _boxes(dst_buf, dst_moov["payload"], dst_moov["end"])
                     if b["type"] == b"trak"]
        dst_types = {_sample_entry_type(dst_buf, t) for t in dst_traks}
        targets = [t for t in src_traks
                   if _sample_entry_type(src_buf, t) in _DATA_ENTRY_TYPES
                   and _sample_entry_type(src_buf, t) not in dst_types]
        if not targets:
            return {"tracks": 0, "reason": None}

        trak = targets[0]
        dst_ids = set()
        for t in dst_traks:
            try:
                dst_ids.add(_track_id(dst_buf, t))
            except _BoxError:
                pass

        sizes, blob = _read_samples(src_buf, _stbl_of(src_buf, trak))
        new_trak, stco_off, id_off = _rebuild_trak(src_buf, trak, len(sizes))

        old_id = _track_id(src_buf, trak)
        new_id = old_id if old_id not in dst_ids else max(dst_ids | {0}) + 1

        delta = len(new_trak)
        dst_mdats = [b for b in dst_top if b["type"] == b"mdat"]
        moov_before_mdat = bool(dst_mdats) and dst_moov["start"] < dst_mdats[0]["start"]
        shift = delta if moov_before_mdat else 0

        old_payload_len = dst_moov["end"] - dst_moov["payload"]
        out = bytearray()
        out += dst_buf[:dst_moov["start"]]
        out += _mkbox(b"moov", dst_buf[dst_moov["payload"]:dst_moov["end"]] + new_trak)
        out += dst_buf[dst_moov["end"]:]

        # 1) 原有 chunk 偏移整体平移（moov 在 mdat 之前时 mdat 被推后）
        for pos, width, _is64 in _chunk_offset_fields(dst_buf, dst_moov):
            cur = int.from_bytes(out[pos:pos + width], "big")
            _patch(out, pos, cur + shift, width)

        # 2) 回填新 trak 的 stco：指向即将追加的 mdat 载荷
        new_trak_payload_abs = dst_moov["start"] + 8 + old_payload_len + 8
        mdat_start = len(out)
        mdat_hdr = 8 if len(blob) + 8 <= _U32_MAX else 16
        _patch(out, new_trak_payload_abs + stco_off, mdat_start + mdat_hdr, 4)

        # 3) track_id 撞号时换号，并同步 mvhd 的 next_track_ID
        if new_id != old_id:
            _patch(out, new_trak_payload_abs + id_off, new_id, 4)
            mvhd = _child(dst_buf, dst_moov, b"mvhd")
            if mvhd is not None:
                next_id_pos = dst_moov["start"] + 8 + (mvhd["end"] - 4 - dst_moov["payload"])
                _patch(out, next_id_pos, new_id + 1, 4)

        out += _mkbox(b"mdat", blob)

        tmp = Path(str(dst) + ".datatrack.tmp")
        tmp.write_bytes(bytes(out))
        os.replace(tmp, dst)
        result = {"tracks": 1, "reason": None}
        if len(targets) > 1:
            result["reason"] = (f"源里有 {len(targets)} 条数据轨，本次只搬了第一条"
                                f"（{_sample_entry_type(src_buf, trak).decode(errors='replace')}）")
        return result
    except _BoxError as exc:
        return {"tracks": 0, "reason": f"数据轨未保留：{exc}"}
    except Exception as exc:  # noqa: BLE001 - 搬运失败绝不能连累主流程
        return {"tracks": 0, "reason": f"数据轨未保留：{exc!r}"}
