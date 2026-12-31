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

if len(sys.argv) != 4 and sys.argv[1:] != ["--check"]:
    sys.exit("usage: seal.py --check | seal.py SOURCE DEST VERSION")
pkcs8_b64 = os.environ.get("MT_SIGNING_PKCS8", "").strip()
if not pkcs8_b64:
    secrets_path = Path.home() / ".mahjongtech/login-service.json"
    if not secrets_path.is_file():
        sys.exit("缺少发布签名私钥，请由发行方提供 MT_SIGNING_PKCS8")
    pkcs8_b64 = json.loads(secrets_path.read_text(encoding="utf-8"))["SIGNING_PKCS8"]
try:
    key = serialization.load_der_private_key(base64.b64decode(pkcs8_b64, validate=True), None)
except (ValueError, TypeError):
    sys.exit("签名私钥格式错误")
public = (Path(__file__).resolve().parents[1] / "desktop/src-tauri/src/login_key.bin").read_bytes()
if (not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1)
        or public[:8] != b"ECS1\x20\0\0\0"
        or key.public_key().public_bytes(serialization.Encoding.X962,
                                         serialization.PublicFormat.UncompressedPoint)[1:] != public[8:]):
    sys.exit("签名私钥与此项目的发行公钥不匹配")
if sys.argv[1:] == ["--check"]:
    sys.exit(0)

src, out, version = sys.argv[1:]
if not 1 <= len(version.encode("ascii")) <= 16:
    sys.exit("版本号必须能放入 16 字节的签名字段")
body = Path(src).read_bytes()
text = f"mahjongtech-app\n{version}\n{hashlib.sha256(body).hexdigest()}"

r, s = decode_dss_signature(key.sign(text.encode(), ec.ECDSA(hashes.SHA256())))
tail = b"MTSEAL1\0" + version.encode().ljust(16, b"\0") + r.to_bytes(32, "big") + s.to_bytes(32, "big")
Path(out).write_bytes(body + tail)
