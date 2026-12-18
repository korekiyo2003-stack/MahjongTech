"""把 relay 和 study 打包、加密成 desktop/src-tauri/runtime/app.bin，编进程序里。build.ps1 会自动调用。

密钥由 PACK_SECRET 和版本号算出来，程序里没有；登录成功时由云端发给消费端，只放在内存里。
"""
import hashlib
import hmac
import io
import json
import os
import sys
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "desktop/src-tauri/runtime/app.bin"
SECRETS = Path.home() / ".mahjongtech/login-service.json"
KINDS = {".py", ".json", ".pyd", ".txt", ".yaml", ".yml", ".html", ".js", ".css", ".svg", ".png", ""}
# 这些名字属于开发端独占模块或个人账号存档，出现了就不打包。
FOREIGN = ("exec_bridge", "akagi", "majsoul2mjai", "playwright", "mortal_integration", "/account/", "mhmp.yaml")
CONSUMER_PACK_ALLOW = (
    "consumer-runtime/backend/",
    "consumer-runtime/vendor/",
    "consumer-runtime/dist-hud/",
    "consumer-runtime/config.yaml",
    "consumer-runtime/monitor_config.json",
    "consumer-runtime/coord_offsets.json",
)


sys.stdout.reconfigure(encoding="utf-8")


def main():
    files = []
    for top in ("relay", "study"):
        for p in sorted((ROOT / top).rglob("*")):
            name = p.relative_to(ROOT).as_posix()
            if p.is_dir() or "/test/" in name or "__pycache__" in name or ".bak-" in p.name:
                continue
            if any(bad in name for bad in FOREIGN) or p.suffix not in KINDS:
                sys.exit(f"不该打包的文件：{name}")
            files.append((name, p))
    # P0-02: 同时打包 consumer-runtime（HUD 后端 + 自包含 vendor 模块 + dist-hud 页面），单文件消费端也能完整运行悬浮窗
    cr = ROOT / "consumer-runtime"
    if cr.exists():
        for p in sorted(cr.rglob("*")):
            if p.is_dir() or "__pycache__" in p.parts or ".bak-" in p.name or p.name.startswith("test_"):
                continue
            name = p.relative_to(ROOT).as_posix()
            if not any(name == a or name.startswith(a) for a in CONSUMER_PACK_ALLOW):
                continue
            if p.suffix not in KINDS:
                continue
            files.append((name, p))
    # 硬门禁：严禁任何开发者本机绝对路径被打进消费端 app.bin（防止别人电脑出现找不到作者目录）
    import re
    dev_path_re = re.compile(r"(D:[\\/]AImajon|D:[\\/]LocalAI|D:[\\/]Programs|C:[\\/]Users[\\/]PUYU)", re.IGNORECASE)
    for name, p in files:
        if p.suffix in {".py", ".yaml", ".yml", ".json"}:
            for ln, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                s = line.strip()
                if s.startswith("#"):
                    continue
                if dev_path_re.search(s):
                    sys.exit(f"禁止打包开发者本机绝对路径：{name}:{ln} -> {s[:120]}")

    plain = io.BytesIO()
    with zipfile.ZipFile(plain, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, p in files:
            info = zipfile.ZipInfo(name)  # 固定时间，内容没变时打出来的包也不变
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, p.read_bytes())
    version = json.loads((ROOT / "desktop/package.json").read_text(encoding="utf-8"))["version"]
    secret = os.environ.get("MT_PACK_SECRET", "").strip()
    if not secret:
        if not SECRETS.is_file():
            sys.exit("缺少脚本打包密钥：请设置环境变量 MT_PACK_SECRET，或运行 node cloud\\deploy.mjs keys 生成本机私钥文件")
        secret = json.loads(SECRETS.read_text(encoding="utf-8"))["PACK_SECRET"]
    key = hmac.new(secret.encode(), f"pack:{version}".encode(), hashlib.sha256).digest()
    nonce = os.urandom(12)
    OUT.write_bytes(nonce + AESGCM(key).encrypt(nonce, plain.getvalue(), None))
    print(len(files), "个文件", round(OUT.stat().st_size / 1048576, 2), "MB")


main()
