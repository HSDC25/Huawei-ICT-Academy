"""真·隐形水印：DWT-DCT 盲水印（图片）。

为什么不用图案
--------------
之前"隐形水印"是整幅平铺的 45° 细斜线。8-bit 图上只有两个选择：
opacity < 3% 时 `+0.37` 个灰阶被整数舍入抹掉，浅色平坦区实际**没有水印**；
opacity ≥ 3% 才会留下 2 个灰阶的差，而规则条纹此时已经能被看出来。
也就是说图案水印做不到"既看不见又测得出"（2026-11-21 实测）。

这里改为在 DWT-DCT 变换域里嵌入：把标识写成 bit，量化 LL 子带的块 DCT 中频系数，
再逆变换回去。改动散布成细微噪点（平均 ~3 个灰阶、无规则条纹），肉眼不可辨，
但知道算法与口令就能完整提取；重量化后仍能存活（实测 JPEG q70 可提取）。

载荷与口令
----------
- 载荷：≤10 字节的 UTF-8 文案（中文约 3 个字；默认取水印文案，没有则用 "yanlian"）
  + CRC8 校验位，定长 12 字节。校验位用来区分"真有水印"和"噪声碰巧像文本"。
  超长会按字节安全截断并在结果 warnings 里说清实际嵌了什么，不静默改文案。
- 口令：固定常量（解码方必须一致）。注意这不是加密，只是避免随手能读。

限制
----
- 仅 8-bit 图片。16-bit / HDR 源不处理（降位深得不偿失，返回错误让上层提示）。
- 小图（< 640×360）能嵌入、PNG 往返正常，但被 JPEG 重压缩后可能取不回。
- 视频不做：逐帧 DWT 在无 GPU 的 8 核机器上太慢，H.264 量化也会削弱系数。
"""
from __future__ import annotations

import os
from pathlib import Path

import cv2
import numpy as np
from blind_watermark import WaterMark

# 口令：编码/解码必须一致，换值会让历史产物无法提取
PASSWORD_IMG = 20261121
PASSWORD_WM = 20261121

# 单张图的像素上限：4096² 约 41s（本机），再大就明显拖慢交互
MAX_PIXELS = int(os.getenv("BLIND_WM_MAX_PIXELS", "20000000"))

MAX_PAYLOAD_BYTES = 12
# 12 字节的分配：[0..9] 文案（≤10 字节），[10] CRC8，[11] 保留 0。
# 校验位是"到底加没加"的判据：无水印的图也能读出 12 字节噪声，其中约 37% 的字节
# 本身就是可打印 ASCII——不加校验，实测 6 张干净图里有 2 张被误判成"有水印"。
TEXT_MAX_BYTES = MAX_PAYLOAD_BYTES - 2
CRC_INDEX = MAX_PAYLOAD_BYTES - 2
# 校验位被重压缩翻掉、但正文还读得出来时的兜底门槛（≥4 字节的可打印前缀，
# 靠巧合出现的概率足够低）
TRUST_PREFIX_BYTES = 4

# 小图能嵌进去、但扛不住重压缩：320x180 实测 PNG 往返正常，一旦过一遍 JPEG
# 就开始错位（bits 被量化抹掉）；640x360 以上 q:v 8 仍能完整取回。
# 这里只在低于阈值时给个提示，不阻止——用户仍拿到"无损保存可提取"的产物。
MIN_ROBUST_PIXELS = 230_400  # 640×360


def _to_bits(raw: bytes) -> list[int]:
    bits: list[int] = []
    for byte in raw:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)
    return bits


def _to_bytes(bits, total: int) -> bytes:
    values = [int(v) for v in np.array(bits).ravel()]
    out = bytearray()
    for start in range(0, total * 8, 8):
        byte = 0
        for bit in values[start:start + 8]:
            byte = (byte << 1) | bit
        out.append(byte)
    return bytes(out)


def _fit_text(text: str) -> str:
    """按**字节**截到 TEXT_MAX_BYTES，且不切断多字节字符。

    按字符截会切碎 UTF-8（"靠谱的"正好 9 字节，第 4 个汉字被腰斩），提取端
    decode 出替换符，验证脚本就会把"有水印"误判成"无水印"。
    """
    raw = text.encode("utf-8")
    if len(raw) <= TEXT_MAX_BYTES:
        return text
    return raw[:TEXT_MAX_BYTES].decode("utf-8", errors="ignore")


def _crc8(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def _encode_payload(text: str) -> bytes:
    """载荷定长 12 字节：文案 + 补 0 + CRC8 + 保留 0。

    长度对不上会让 bits 的散布方式整体改变（实测按 8 字节提取一段 7 字节的产物
    得到的是乱码而不是"前 7 字节正确"），所以定长是必须的，不是偷懒。
    """
    body = _fit_text(text).encode("utf-8")
    head = body + b"\x00" * (TEXT_MAX_BYTES - len(body))
    return head + bytes([_crc8(head)]) + b"\x00"


def _decode_payload(raw: bytes) -> dict:
    """解出文案，并给出"校验位是否通过 / 后面是不是零填充"。

    正文取**最长的可打印 UTF-8 前缀**，不依赖结尾的 0：重压缩会把填充位翻掉，
    靠 `split(b"\\x00")` 会把好数据一起判死。`padded` 用来做兜底判据——真载荷后面
    一定是零填充，噪声后面基本不是。
    """
    body = raw[:TEXT_MAX_BYTES]
    verified = len(raw) == MAX_PAYLOAD_BYTES and _crc8(body) == raw[CRC_INDEX]
    for end in range(len(body), 0, -1):
        try:
            text = body[:end].decode("utf-8")
        except UnicodeDecodeError:
            continue
        if text.isprintable():
            padded = end == len(body) or body[end] == 0
            return {"payload": text, "verified": verified, "padded": padded}
    return {"payload": "", "verified": False, "padded": False}


def _read_bgr(path: Path) -> tuple[np.ndarray, np.ndarray | None] | tuple[None, None]:
    """读成 BGR + 可选 alpha。盲水印算法只吃 8-bit 三通道。"""
    raw = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if raw is None:
        return None, None
    if raw.dtype != np.uint8:
        return None, None  # 16-bit 等深位深交给上层报错
    if raw.ndim == 2:
        return cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR), None
    if raw.shape[2] == 4:
        return raw[:, :, :3].copy(), raw[:, :, 3].copy()
    return raw, None


def embed(src: Path, out: Path, payload: str = "") -> dict:
    """把 payload 嵌进 src，写到 out（保持原始尺寸与扩展名）。"""
    requested = (payload or "").strip() or "yanlian"
    text = _fit_text(requested)
    bgr, alpha = _read_bgr(src)
    if bgr is None:
        return {"error": "盲水印只支持 8-bit 图片（16-bit/HDR 源已跳过）"}
    height, width = bgr.shape[:2]
    if width * height > MAX_PIXELS:
        return {"error": f"图片过大（{width}×{height}），已跳过隐形水印"}

    # 库只接受文件路径：先写无损 PNG 作为载体，再按目标扩展名落盘
    tmp = out.with_name(out.stem + ".bw_src.png")
    try:
        cv2.imwrite(str(tmp), bgr)
        bwm = WaterMark(password_wm=PASSWORD_WM, password_img=PASSWORD_IMG)
        bwm.read_img(str(tmp))
        bwm.read_wm(_to_bits(_encode_payload(text)), mode="bit")
        bwm.embed(str(out))
        if not out.exists():
            return {"error": "盲水印嵌入失败"}
        if alpha is not None:
            # 贴回 alpha（PNG 才需要；JPEG 没有 alpha 通道）
            back = cv2.imread(str(out), cv2.IMREAD_UNCHANGED)
            if back is not None and back.shape[2] == 3:
                cv2.imwrite(str(out), np.dstack([back, alpha]))
        warnings: list[str] = []
        if text != requested:
            # 不静默改文案：告诉用户实际嵌进去的是什么
            warnings.append(
                f"隐形水印载荷上限 {TEXT_MAX_BYTES} 字节（中文约 3 字），"
                f"实际嵌入：{text}"
            )
        if width * height < MIN_ROBUST_PIXELS:
            warnings.append("图片较小，重压缩（社交平台转发等）后可能无法提取水印。")
        return {
            "ok": True, "mode": "dwt-dct", "payload": text,
            "width": width, "height": height, "warnings": warnings,
        }
    except Exception as exc:  # noqa: BLE001 - 库内部异常种类多，统一降级成错误文案
        return {"error": f"盲水印嵌入失败：{type(exc).__name__}: {exc}"}
    finally:
        tmp.unlink(missing_ok=True)


def extract(path: Path) -> dict:
    """从整幅图里读回载荷（定长 12 字节）。

    无水印的图也能"读"出 12 字节噪声——用返回的 `verified`（CRC8 是否对得上）
    判别，别只看 payload 非空。
    """
    try:
        bwm = WaterMark(password_wm=PASSWORD_WM, password_img=PASSWORD_IMG)
        bits = bwm.extract(str(path), wm_shape=MAX_PAYLOAD_BYTES * 8, mode="bit")
        raw = _to_bytes(bits, MAX_PAYLOAD_BYTES)
        decoded = _decode_payload(raw)
        return {"ok": True, "payload": decoded["payload"],
                "verified": decoded["verified"], "padded": decoded["padded"],
                "raw": raw}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"提取失败：{type(exc).__name__}: {exc}"}


def looks_like_text(path: Path) -> dict:
    """判别"这张图有没有本项目的盲水印"。

    两档：
      - verified=True             → 确定有（CRC8 对得上，误判概率 1/256 量级）
      - 校验位被压坏但正文≥4字节  → 疑似有（verified 仍为 False，调用方自行降级表述）
      - 其余                      → 没有
    """
    got = extract(path)
    if "error" in got:
        return got
    payload = got["payload"]
    trusted = got["verified"] or (
        got["padded"] and len(payload.encode("utf-8")) >= TRUST_PREFIX_BYTES
    )
    return {"ok": bool(trusted), "verified": got["verified"],
            "payload": payload, "raw": got["raw"]}
