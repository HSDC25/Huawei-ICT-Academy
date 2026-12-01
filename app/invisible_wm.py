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

只嵌亮度
--------
库的 embed() 对 Y/U/V 三个通道都嵌。色度分辨率低，平坦色块上一点扰动就是肉眼
可见的彩色斑块 —— 用户反馈"隐形水印把背景弄花了"（2026-11-24）。现在 embed()
之后把色度换回原图，只保留嵌入后的 Y：最大像素差 16 → 6、平均差 2.3 → 1.4，
PNG 往返与 JPEG q70 仍能完整提取（提取端对 3 通道 × 全部重复块求平均，
U/V 的随机响应被平均掉，Y 的信号留下）。

载荷与口令
----------
- 载荷：≤10 字节的 UTF-8 文案（中文约 3 个字；默认取水印文案，没有则用 "bukaopu"）
  + CRC8 校验位，定长 12 字节。校验位用来区分"真有水印"和"噪声碰巧像文本"。
  超长会按字节安全截断并在结果 warnings 里说清实际嵌了什么，不静默改文案。
- 口令：固定常量（解码方必须一致）。注意这不是加密，只是避免随手能读。

限制
----
- 仅 8-bit 图片。16-bit / HDR 源不处理（降位深得不偿失，返回错误让上层提示）。
- 小图（< 1600×900）能嵌入、PNG 往返正常，但被 JPEG 重压缩后可能取不回。
- 视频不做：逐帧 DWT 在无 GPU 的 8 核机器上太慢，H.264 量化也会削弱系数。
"""
from __future__ import annotations

import contextlib
import threading
import os
from pathlib import Path

import cv2
import numpy as np
from blind_watermark import WaterMark
from .logging_utils import get_logger

_log = get_logger(__name__)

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

# 抗重压缩的下限按嵌法分两档（两档都能嵌，低于阈值只告警、不阻止出图）：
#   只嵌亮度（护画质）：投票数 = 1 通道 × 重复块，实测 640×360 与 1280×720 过
#     JPEG q70 都取不回，1600×900 起 q80/q70/q60 全过（testsrc2 是最坏的合成图，
#     真实照片余量更大；4096² 实测 q60 仍 verified）。
#   三通道全嵌（抗压缩）：投票数 = 3 通道 × 重复块，640×360 过 q70 仍可提取。
MIN_ROBUST_PIXELS = 1_440_000  # 护画质档：1600×900
MIN_ROBUST_PIXELS_ALL_CHANNELS = 230_400  # 抗压缩档：640×360


_CV2_PATCH_LOCK = threading.RLock()


@contextlib.contextmanager
def _unicode_safe_cv2():
    """让 cv2 认中文路径（Windows）。

    `cv2.imread` / `cv2.imwrite` 走的是 ANSI 路径，遇到 `图片多重水印_20261123_220630.png`
    直接返回 None / 静默失败，而 blind-watermark 库内部硬编码了这两个函数。
    这里在调用期间换成 imdecode / imencode + numpy 落盘，ASCII 与中文路径都能用，
    退出时还原，不污染进程里其它调用方。
    """
    # P2 / S2-14：blind-watermark 内部硬编码调用 cv2.imread/imwrite，只能整体替换。
    # 旧实现不加锁：两个转码线程同时进入时，保存的"原函数"可能是对方刚装的 wrapper，
    # 退出顺序不同会把 wrapper 留成全局实现，造成跨请求污染甚至递归。
    # 现在同进程同一时刻只允许一个线程处在 patched 状态（隐形水印本就是 CPU 重活，串行可接受）。
    with _CV2_PATCH_LOCK:
        orig_read, orig_write = cv2.imread, cv2.imwrite

        def _imread(filename, flags=cv2.IMREAD_COLOR):
            try:
                buf = np.fromfile(str(filename), dtype=np.uint8)
            except OSError:
                return None
            if buf.size == 0:
                return None
            return cv2.imdecode(buf, flags)

        def _imwrite(filename, img, params=None):
            ext = os.path.splitext(str(filename))[1] or ".png"
            ok, buf = cv2.imencode(ext, img, params or [])
            if not ok:
                return False
            buf.tofile(str(filename))
            return True

        cv2.imread, cv2.imwrite = _imread, _imwrite
        try:
            yield
        finally:
            cv2.imread, cv2.imwrite = orig_read, orig_write


def _read_raw(path: Path) -> np.ndarray | None:
    """按字节读图（中文路径安全），失败返回 None。"""
    try:
        buf = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return None
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_UNCHANGED)


def _write_raw(path: Path, img: np.ndarray, *, png_level: int = 6, jpeg_quality: int = 95) -> bool:
    """按字节写图（中文路径安全）。

    PNG 显式给压缩级别：cv2.imwrite 默认 PNG level 1，盲水印又让全图熵升高，
    4096² 的图会从 7.7 MB 涨到 22 MB；level 6 能把这部分体积收回来。
    """
    ext = (os.path.splitext(str(path))[1] or ".png").lower()
    if ext == ".png":
        params = [cv2.IMWRITE_PNG_COMPRESSION, int(png_level)]
    elif ext in (".jpg", ".jpeg"):
        params = [cv2.IMWRITE_JPEG_QUALITY, int(jpeg_quality)]
    elif ext == ".webp":
        params = [cv2.IMWRITE_WEBP_QUALITY, int(jpeg_quality)]
    else:
        params = []
    ok, buf = cv2.imencode(ext, img, params)
    if not ok:
        return False
    buf.tofile(str(path))
    return True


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
    raw = _read_raw(path)
    if raw is None:
        return None, None
    if raw.dtype != np.uint8:
        return None, None  # 16-bit 等深位深交给上层报错
    if raw.ndim == 2:
        return cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR), None
    if raw.shape[2] == 4:
        return raw[:, :, :3].copy(), raw[:, :, 3].copy()
    return raw, None


def _quantize(embedded: np.ndarray) -> np.ndarray:
    """库返回 float32（已 clip 到 0..255），落盘前显式四舍五入成 uint8。

    直接 imencode 一个 float32 数组会走 "fallbacked to CV_8U" 的隐式截断，
    少 0.5 个灰阶的取整误差，在平坦区能看出来是一条条淡痕。
    """
    return np.rint(np.clip(embedded, 0.0, 255.0)).astype(np.uint8)


def _keep_luma(embedded: np.ndarray, orig_bgr: np.ndarray) -> np.ndarray:
    """只保留嵌入后的亮度，色度回填原图。

    blind-watermark 的 embed() 对 Y/U/V **三个通道都做** DWT-DCT 嵌入。色度通道
    分辨率低、平坦色块上一点扰动就会变成肉眼可见的彩色斑块 —— 用户在纯色背景上
    看到"隐形水印把背景弄花了"就是这个原因（2026-11-24）。

    实现上**不能**走 "BGR→YUV→换成原图 UV→YUV→BGR"：cv2 的 8-bit 色度是
    带偏移量（128）的整数存储，饱和色（纯红/纯蓝）在来回转换里会被裁掉几十个
    灰阶 —— 实测 testsrc2 上 PSNR 从 39.6 dB 掉到 26.9 dB，比不加还糟。

    这里的做法是"亮度差等量加到三通道"：delta = Y(嵌入) - Y(原图)，然后
    `原图 + delta`。三通道同加一个量 ⇒ 通道间差值（也就是色度）完全不变，
    只有亮度被按嵌入结果改写；delta 本身只有几个灰阶，最大像素差从 16 降到 6。
    """
    y_weights = np.array([0.114, 0.587, 0.299], dtype=np.float32)  # BGR 顺序
    y_emb = np.clip(embedded, 0.0, 255.0).astype(np.float32) @ y_weights
    orig = orig_bgr.astype(np.float32)
    delta = y_emb - (orig @ y_weights)
    return np.rint(np.clip(orig + delta[:, :, None], 0.0, 255.0)).astype(np.uint8)


def embed(src: Path, out: Path, payload: str = "", robust: bool = False) -> dict:
    """把 payload 嵌进 src，写到 out（保持原始尺寸与扩展名）。

    两档由 `robust` 决定，产物与文案都要让用户看得懂差别：
      - `robust=False`（**护画质**，默认）：只保留嵌入后的亮度、色度回填原图。
        最大像素差 ~7、PSNR ~46 dB，画面基本无损；代价是投票数只剩 1/3，
        抗重压缩下限抬到 1600×900。
      - `robust=True`（**抗压缩**）：库里原样的三通道（Y/U/V）全嵌。投票数 ×3，
        640×360 过 JPEG q70 仍可提取；代价是色度被改，纯色/渐变背景上能看到
        细碎的彩色斑块（这就是用户说的"隐形水印影响画面"）。
    """
    requested = (payload or "").strip() or "bukaopu"
    text = _fit_text(requested)
    bgr, alpha = _read_bgr(src)
    if bgr is None:
        return {"error": "盲水印只支持 8-bit 图片 (16-bit/HDR 源已跳过)"}
    height, width = bgr.shape[:2]
    if width * height > MAX_PIXELS:
        return {"error": f"图片过大 ({width}×{height})，已跳过隐形水印"}

    # 载体 PNG 交给库读，落盘自己来：库的 embed(filename) 用 cv2.imwrite 默认参数
    # （PNG level 1），中文路径还要另做兼容，体积也压不住。
    tmp = out.with_name(out.stem + ".bw_src.png")
    try:
        with _unicode_safe_cv2():
            if not _write_raw(tmp, bgr):
                return {"error": "盲水印嵌入失败：载体 PNG 写入失败"}
            bwm = WaterMark(password_wm=PASSWORD_WM, password_img=PASSWORD_IMG)
            bwm.read_img(str(tmp))
            bwm.read_wm(_to_bits(_encode_payload(text)), mode="bit")
            embedded = bwm.embed()  # 不落盘，只拿数组
        # 抗压缩档保留库的原样输出（三通道都嵌了），护画质档把色度换回原图
        embedded = _quantize(embedded) if robust else _keep_luma(embedded, bgr)
        if alpha is not None and embedded.ndim == 3 and embedded.shape[2] == 3 and out.suffix.lower() != ".jpg":
            # 贴回 alpha（PNG/WebP 才需要；JPEG 没有 alpha 通道）
            embedded = np.dstack([embedded, alpha])
        if not _write_raw(out, embedded):
            return {"error": "盲水印嵌入失败：产物写入失败"}
        warnings: list[str] = []
        if text != requested:
            # 不静默改文案：告诉用户实际嵌进去的是什么
            warnings.append(
                f"隐形水印载荷上限 {TEXT_MAX_BYTES} 字节 (中文约 3 字)，"
                f"实际嵌入：{text}"
            )
        threshold = MIN_ROBUST_PIXELS_ALL_CHANNELS if robust else MIN_ROBUST_PIXELS
        if width * height < threshold:
            # 直接把建议尺寸写进告警：用户看到"1600×900"才知道该换多大的图，
            # 写"像素数不足"等于没说。
            hint = "640×360" if robust else "1600×900"
            flavor = "抗压缩档" if robust else "护画质档"
            warnings.append(
                f"图片较小 ({width}×{height})，{flavor}建议不小于 {hint}，"
                "否则重压缩 (社交平台转发等) 后可能无法提取水印。"
            )
        return {
            "ok": True, "mode": "dwt-dct" + ("-robust" if robust else ""),
            "robust": robust, "payload": text,
            "width": width, "height": height, "warnings": warnings,
        }
    except Exception as exc:  # noqa: BLE001 - 库内部异常种类多，统一降级成错误文案
        return {"error": f"盲水印嵌入失败：{type(exc).__name__}: {exc}"}
    finally:
        tmp.unlink(missing_ok=True)


def _extract_luma_only(img_bgr: np.ndarray) -> list[int]:
    """只从 Y 通道投票，返回 0/1 位串。

    库的 `extract()` 对 3 个通道 × 全部重复块求平均。现在的产物只有 Y 被嵌入，
    U/V 是原图的响应（等于噪声）——把它们一起平均会把有效分离度稀释到约 1/3，
    640×360 过一遍 JPEG q70 就取不回来了（实测）。

    这里走库的同一套内部流程，只是把 `extract_raw()` 的三行结果**只留 Y 那一行**
    再交给 `extract_avg()` 平均：分块索引、口令打乱、kmeans 二值化全部沿用原库，
    所以老产物（三通道全嵌）从 Y 里同样读得回来，不存在历史不兼容。

    `extract_raw` / `extract_avg` / `extract_decrypt` 是 0.4.x 的稳定实现，调用方
    仍需兜住异常：升级到不兼容版本时 `extract()` 会回落到库的公开 `extract()`。
    """
    from blind_watermark import bwm_core as _core_mod

    bwm = WaterMark(password_wm=PASSWORD_WM, password_img=PASSWORD_IMG)
    core = bwm.bwm_core
    # 两个 wm_size 都要设：core 的那个给 extract_avg 用，WaterMark 的那个给
    # extract_decrypt 用（后者是独立字段，`extract()` 里也是各设一次）。
    # 只设 core 的会得到 "shape (96,) could not be broadcast to shape (0,)"。
    bwm.wm_size = MAX_PAYLOAD_BYTES * 8
    core.wm_size = MAX_PAYLOAD_BYTES * 8
    block_bit = core.extract_raw(img=img_bgr)  # (3, block_num)
    wm_avg = core.extract_avg(block_bit[:1, :])  # 只用 Y 行
    wm = _core_mod.one_dim_kmeans(wm_avg)  # 与库 str 分支一致的二值化
    wm = bwm.extract_decrypt(wm_avg=wm)
    return [int(v) for v in np.array(wm).ravel()]


def _extract_bits(path: Path) -> dict[str, list[int] | None]:
    """两种投票方式各解一次位串：`luma`（只 Y）与 `all3`（Y+U+V）。

    产物有两档（护画质只嵌 Y、抗压缩三通道全嵌），提取端不该要求用户记得是哪档：
    先按 luma 解，CRC 不过再按 all3 解，谁 verified 用谁。
    两档都过不了时优先返回 all3 —— 它多两路投票，噪声里凑出"像文本"的前缀的概率
    更低，正好对上 `looks_like_text()` 的误报判据。
    """
    bits: dict[str, list[int] | None] = {"luma": None, "all3": None}
    try:
        raw_img = _read_raw(path)
        if raw_img is not None:
            if raw_img.ndim == 3 and raw_img.shape[2] == 4:
                raw_img = raw_img[:, :, :3]
            if raw_img.ndim == 2:
                raw_img = cv2.cvtColor(raw_img, cv2.COLOR_GRAY2BGR)
            if raw_img.dtype == np.uint8:
                bits["luma"] = _extract_luma_only(np.ascontiguousarray(raw_img))
    except Exception as exc:  # noqa: BLE001 - 内部实现变动时静默跳过
        _log.info(f"[Watermark] luma-only extract failed, fallback to lib: {exc!r}")
    try:
        bwm = WaterMark(password_wm=PASSWORD_WM, password_img=PASSWORD_IMG)
        with _unicode_safe_cv2():
            got = bwm.extract(str(path), wm_shape=MAX_PAYLOAD_BYTES * 8, mode="bit")
        bits["all3"] = [int(v) for v in np.array(got).ravel()]
    except Exception as exc:  # noqa: BLE001
        _log.info(f"[Watermark] lib extract failed: {exc!r}")
    return bits


def extract(path: Path) -> dict:
    """从整幅图里读回载荷（定长 12 字节）。

    无水印的图也能"读"出 12 字节噪声——用返回的 `verified`（CRC8 是否对得上）
    判别，别只看 payload 非空。
    """
    try:
        bits_map = _extract_bits(path)
        results: list[dict] = []
        for name in ("all3", "luma"):  # 同为 verified 时优先 all3（投票多、误报低）
            bits = bits_map.get(name)
            if not bits:
                continue
            raw = _to_bytes(bits, MAX_PAYLOAD_BYTES)
            decoded = _decode_payload(raw)
            cand = {"ok": True, "payload": decoded["payload"],
                    "verified": decoded["verified"], "padded": decoded["padded"],
                    "raw": raw, "votes": name}
            if decoded["verified"]:
                return cand
            results.append(cand)
        if results:
            return results[0]
        return {"error": "提取失败：两种投票方式都没解出位串"}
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
