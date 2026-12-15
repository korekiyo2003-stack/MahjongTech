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
KINDS = {".py", ".json", ".pyd", ".txt", ""}
# 这些名字属于实时对局辅助、遥测或账号存档，出现了就不打包。
FOREIGN = ("exec_bridge", "telemetry", "akagi", "majsoul2mjai", "playwright", "mortal_integration", "/account/", "mhmp.yaml")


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
    plain = io.BytesIO()
    with zipfile.ZipFile(plain, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, p in files:
            info = zipfile.ZipInfo(name)  # 固定时间，内容没变时打出来的包也不变
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, p.read_bytes())
    version = json.loads((ROOT / "desktop/package.json").read_text(encoding="utf-8"))["version"]
    secret = json.loads(SECRETS.read_text())["PACK_SECRET"]
    key = hmac.new(secret.encode(), f"pack:{version}".encode(), hashlib.sha256).digest()
    nonce = os.urandom(12)
    OUT.write_bytes(nonce + AESGCM(key).encrypt(nonce, plain.getvalue(), None))
    print(len(files), "个文件", round(OUT.stat().st_size / 1048576, 2), "MB")


main()
