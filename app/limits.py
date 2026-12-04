"""前后端共享的上传/合成阈值——单一来源。

这些数字此前在两处各写一遍：前端 `static/js/main.js` 的模块级常量、
后端 `app/models.py` 的 pydantic 约束。改一处忘另一处就会出现"前端放过、
后端 422"或反之的错配。这里只放纯常量与读取函数，不 import 任何项目模块，
因此 `config.py` / `models.py` / `main.py` 都可以安全依赖它而不产生循环导入
（`config.py` 与 `models.py` 互不 import 是既有约束，见 models.py 顶部说明）。

前端通过 `/api/health` 的 `limits` 字段拿到同一份值，不再自己写死。
"""

from __future__ import annotations

import os


def _env_int(name: str, default: int, low: int, high: int) -> int:
    """读环境变量并夹到 [low, high]；非法值回落到 default。"""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(low, min(high, value))


# 单张图片体积上限（MB）。后端另有 settings.image_max_mb 走同名环境变量，
# 这里保持同一默认值与同一变量名，避免两套配置互相打架。
IMAGE_MAX_MB = _env_int("IMAGE_MAX_MB", 32, 1, 2048)

# 一次多图合成 GIF 的最多张数。
# 注意：pydantic 的 max_length 是类定义期求值的，所以这个常量必须在
# models.py 导入时就是最终值——不能用运行期再读的方式。
GIF_MAX_COUNT = _env_int("GIF_MAX_COUNT", 60, 1, 500)

# GIF 长边像素上限。
GIF_MAX_LENGTH = _env_int("GIF_MAX_LENGTH", 640, 64, 1920)

# GIF 长边下限（后端 pydantic ge 约束，前端不必关心）。
GIF_MIN_LENGTH = 64


def as_dict() -> dict[str, int]:
    """给 /api/health 用的下发体。"""
    return {
        "image_max_mb": IMAGE_MAX_MB,
        "gif_max_count": GIF_MAX_COUNT,
        "gif_max_length": GIF_MAX_LENGTH,
    }
