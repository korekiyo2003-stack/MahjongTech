"""Resolve all three consumers together on Windows x64 CPython 3.12.

Default rebuild uses the committed versions. --upgrade resolves a new set.
Each wheel is verified against the official PyPI digest before publication.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.request
from urllib.parse import urlsplit

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name as key

OUT = Path(__file__).resolve().parents[1] / "desktop/src-tauri/runtime/packages.json"
ROOTS = {
    "relay": "mitmproxy==12.3.2 requests protobuf loguru PyYAML==6.0.3 rich==13.7.0 packaging",
    "review": "numpy<2.3 onnxruntime<1.24 requests protobuf msvc-runtime packaging",
    "hud": "fastapi starlette uvicorn pydantic psutil riichienv httpx PyYAML==6.0.3 requests "
           "numpy<2.3 onnxruntime<1.24 msvc-runtime loguru opentelemetry-api websockets pillow scipy packaging",
}


def resolve(lock, folder, upgrade):
    pins = folder / "constraints.txt"
    report = folder / "pip.json"
    pins.write_text("".join(f"{w['name']}=={w['version']}\n" for w in lock["files"]), encoding="ascii")
    args = [sys.executable, "-I", "-X", "utf8", "-m", "pip", "install", "--dry-run",
            "--ignore-installed", "--only-binary=:all:", "--index-url", "https://pypi.org/simple",
            "--report", str(report)]
    if not upgrade:
        args.extend(["--constraint", str(pins)])
    subprocess.run(args + sorted(set(" ".join(ROOTS.values()).split())), check=True)
    return report


def build(report, wheels, lock):
    data = json.loads(report.read_text("utf-8"))
    env = data["environment"]
    if (env["sys_platform"], env["python_version"], env["platform_machine"].lower()) != ("win32", "3.12", "amd64"):
        raise ValueError("Use Windows x64 CPython 3.12")
    by_name = {key(i["metadata"]["name"]): i for i in data["install"]}
    entries, groups = {}, {}
    for group, roots in ROOTS.items():
        queue = [(Requirement(s), "") for s in roots.split()]
        seen, names = set(), set()
        while queue:
            req, extra = queue.pop()
            if req.marker and not req.marker.evaluate({"extra": extra}):
                continue
            name = key(req.name)
            item = by_name[name]
            m = item["metadata"]
            if m["version"] not in req.specifier or req.url:
                raise ValueError(f"Unsatisfied requirement {req}")
            names.add(name)
            for sub in {""} | req.extras:
                if (name, sub) in seen:
                    continue
                seen.add((name, sub))
                queue.extend((Requirement(r), sub) for r in m.get("requires_dist", []))
        groups[group] = sorted(names)
    active = set().union(*groups.values())
    if active != set(by_name):
        raise ValueError(f"Unexpected packages: {set(by_name) - active}")
    for name in sorted(active):
        item = by_name[name]
        m, info = item["metadata"], item["download_info"]
        u = urlsplit(info["url"])
        if u.scheme != "https" or u.hostname != "files.pythonhosted.org" or not u.path.startswith("/packages/") or not u.path.endswith(".whl"):
            raise ValueError(f"Unexpected wheel for {name}")
        file = u.path.rsplit("/", 1)[1]
        digest = info["archive_info"]["hashes"]["sha256"]
        if wheels:
            blob = (wheels / file).read_bytes()
        else:
            with urllib.request.urlopen(info["url"], timeout=120) as r:
                blob = r.read()
        if hashlib.sha256(blob).hexdigest() != digest:
            raise ValueError(f"Digest mismatch: {file}")
        entries[name] = dict(name=m["name"], version=m["version"], file=file, path=u.path[1:],
                             bytes=len(blob), sha256=digest)
    return dict(python=lock["python"], groups={g: [entries[n]["file"] for n in names]
                for g, names in groups.items()}, files=sorted(entries.values(), key=lambda e: e["file"].lower()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upgrade", action="store_true")
    ap.add_argument("--report", type=Path)
    ap.add_argument("--wheels", type=Path)
    ap.add_argument("--check", action="store_true")
    opt = ap.parse_args()
    lock = json.loads(OUT.read_text("utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        result = build(opt.report or resolve(lock, Path(tmp), opt.upgrade), opt.wheels, lock)
    if opt.check:
        if result != lock:
            raise SystemExit("Lock differs from resolver report")
    else:
        stage = OUT.with_suffix(".new")
        stage.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
        stage.replace(OUT)
    print(len(result["files"]), {k: len(v) for k, v in result["groups"].items()})


if __name__ == "__main__":
    main()

