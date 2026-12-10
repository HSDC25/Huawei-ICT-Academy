#!/usr/bin/env python3
"""从华为云凭据 vault 重建 app 的 OBS 临时凭证（幂等）。

写入两处：
  - /tmp/hw_creds.sh      app/obs.py refresh_obs_credentials 优先读取（须 0600）
  - <PROJ>/.env           OBS_AK/OBS_SK/OBS_TOKEN（重启后 fallback）

vault 路径固定 /root/.config/huaweicloud/credentials.json（跨重启持久）。
"""
import json
import os
import pathlib
import sys

VAULT = "/root/.config/huaweicloud/credentials.json"
# 项目绝对路径由环境注入，不硬编码沙箱实例路径；为空时只写 hw_creds.sh，不同步 .env
PROJ = (os.environ.get("BUKAOPU_PROJ") or "").strip()


def _load_creds():
    # 优先环境注入的 HW_*（平台刷新的最新 STS）；vault 文件可能停在旧快照，作兜底。
    eak = (os.environ.get("HW_ACCESS_KEY") or "").strip()
    esk = (os.environ.get("HW_SECRET_KEY") or "").strip()
    etk = (os.environ.get("HW_SECURITY_TOKEN") or "").strip()
    if eak and esk:
        return eak, esk, etk, "env"
    try:
        d = json.load(open(VAULT, encoding="utf-8"))
    except Exception as exc:  # vault 缺失/损坏：不阻断启动
        print(f"[sync_obs_creds] vault 读取失败: {exc}")
        return "", "", "", "none"
    return str(d.get("ak") or ""), str(d.get("sk") or ""), str(d.get("securityToken") or ""), "vault"


def main() -> int:
    ak, sk, tk, src = _load_creds()
    if not ak or not sk:
        print("[sync_obs_creds] 缺 ak/sk，跳过")
        return 0

    # 1) /tmp/hw_creds.sh（0600，原子替换）
    p = pathlib.Path("/tmp/hw_creds.sh")
    tmp = p.with_suffix(".sh.tmp")
    tmp.write_text(
        f"export HW_ACCESS_KEY='{ak}'\n"
        f"export HW_SECRET_KEY='{sk}'\n"
        f"export HW_SECURITY_TOKEN='{tk}'\n",
        encoding="utf-8",
    )
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)

    # 2) 项目 .env 的 OBS_AK/OBS_SK/OBS_TOKEN（未提供项目路径时跳过）
    if not PROJ:
        print("[sync_obs_creds] 未设置 BUKAOPU_PROJ，跳过 .env 同步（hw_creds.sh 已写入）")
        return 0
    env = pathlib.Path(PROJ) / ".env"
    if env.exists():
        lines = env.read_text(encoding="utf-8").splitlines()
        want = {"OBS_AK": ak, "OBS_SK": sk, "OBS_TOKEN": tk}
        out, seen = [], set()
        for ln in lines:
            k = ln.split("=", 1)[0]
            if k in want:
                out.append(f"{k}={want[k]}")
                seen.add(k)
            else:
                out.append(ln)
        for k, v in want.items():
            if k not in seen:
                out.append(f"{k}={v}")
        env.write_text("\n".join(out) + "\n", encoding="utf-8")

    print(f"[sync_obs_creds] 已写入 hw_creds.sh 并同步 .env, 源={src}, ak={ak[:8]}...")
    return 0


if __name__ == "__main__":
    sys.exit(main())
