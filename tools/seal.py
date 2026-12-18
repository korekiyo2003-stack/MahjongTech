"""给编好的消费端程序签名，签名接在文件末尾。消费端更新时只认签过名的程序。build.ps1 会自动调用。

用法：python seal.py <编译结果> <成品> <版本号>
"""
import base64
import hashlib
import json
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

src, out, version = sys.argv[1:]
body = Path(src).read_bytes()
text = f"mahjongtech-app\n{version}\n{hashlib.sha256(body).hexdigest()}"
pkcs8_b64 = os.environ.get("MT_SIGNING_PKCS8", "").strip()
if not pkcs8_b64:
    secrets_path = Path.home() / ".mahjongtech/login-service.json"
    if not secrets_path.is_file():
        sys.exit("缺少发布签名私钥：请设置环境变量 MT_SIGNING_PKCS8，或运行 node cloud\\deploy.mjs keys 生成本机测试私钥")
    pkcs8_b64 = json.loads(secrets_path.read_text(encoding="utf-8"))["SIGNING_PKCS8"]
key = serialization.load_der_private_key(base64.b64decode(pkcs8_b64), None)
r, s = decode_dss_signature(key.sign(text.encode(), ec.ECDSA(hashes.SHA256())))
tail = b"MTSEAL1\0" + version.encode().ljust(16, b"\0") + r.to_bytes(32, "big") + s.to_bytes(32, "big")
Path(out).write_bytes(body + tail)
