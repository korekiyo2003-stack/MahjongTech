"""Verify an existing desktop update without reading any signing secrets."""
from hashlib import sha256
from pathlib import Path
import json
import re
import sys

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature


def inspect(path: Path):
    public = (Path(__file__).resolve().parents[1] / "desktop/src-tauri/src/login_key.bin").read_bytes()
    if len(public) != 72 or public[:8] != b"ECS1\x20\0\0\0":
        raise ValueError("invalid issuer key")
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b"\x04" + public[8:])
    if not 1_000_000 <= path.stat().st_size < 100_000_000:
        raise ValueError("unexpected size")
    data = path.read_bytes()
    body, tail = data[:-88], data[-88:]
    version = tail[8:24].rstrip(b"\0").decode("ascii")
    if (not body.startswith(b"MZ") or not re.fullmatch(r"\d+\.\d+\.\d+", version)
            or tail[:8] != b"MTSEAL1\0"):
        raise ValueError("invalid release metadata")
    sig = encode_dss_signature(int.from_bytes(tail[-64:-32], "big"), int.from_bytes(tail[-32:], "big"))
    payload = f"mahjongtech-app\n{version}\n{sha256(body).hexdigest()}".encode("ascii")
    key.verify(sig, payload, ec.ECDSA(hashes.SHA256()))
    return dict(version=version, sha256=sha256(data).hexdigest(), size=len(data))


if __name__ == "__main__":
    print(json.dumps(inspect(Path(sys.argv[1]))))
