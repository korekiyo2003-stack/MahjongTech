"""给编好的消费端程序签名，签名接在文件末尾。消费端更新时只认签过名的程序。build.ps1 会自动调用。

用法：python seal.py <编译结果> <成品> <版本号>
"""
import base64
import hashlib
import json
import sys
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

src, out, version = sys.argv[1:]
body = Path(src).read_bytes()
text = f"mahjongtech-app\n{version}\n{hashlib.sha256(body).hexdigest()}"
own = json.loads((Path.home() / ".mahjongtech/login-service.json").read_text())
key = serialization.load_der_private_key(base64.b64decode(own["SIGNING_PKCS8"]), None)
r, s = decode_dss_signature(key.sign(text.encode(), ec.ECDSA(hashes.SHA256())))
tail = b"MTSEAL1\0" + version.encode().ljust(16, b"\0") + r.to_bytes(32, "big") + s.to_bytes(32, "big")
Path(out).write_bytes(body + tail)
