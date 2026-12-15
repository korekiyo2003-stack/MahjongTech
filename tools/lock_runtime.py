"""生成消费端运行环境的固定清单：desktop/src-tauri/runtime/packages.json。

只在要升级依赖时运行：python tools/lock_runtime.py
清单里每个文件都有地址、大小和 SHA-256，消费端下载后逐个核对，不一致就换源重下。
"""
import json
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "desktop/src-tauri/runtime/packages.json"
PYTHON = {
    "file": "python-3.12.10-embed-amd64.zip",
    "urls": ["https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip",
             "https://mirrors.huaweicloud.com/python/3.12.10/python-3.12.10-embed-amd64.zip",
             "https://registry.npmmirror.com/-/binary/python/3.12.10/python-3.12.10-embed-amd64.zip"],
}
# urwid（终端界面）用不到；pyperclip 的旧版没有安装包，随皮肤中继一起放在 relay/vendor。
SKIP = ("urwid", "pyperclip")
# onnxruntime 的转换工具才用到，推理用不到。
UNUSED = {"sympy", "mpmath", "coloredlogs", "humanfriendly", "pyreadline3"}
RELAY = ["requests==2.32.2", "protobuf==4.25.1", "loguru==0.7.2", "PyYAML==6.0.2", "rich==13.7.0"]
REVIEW = ["numpy<2.3", "onnxruntime<1.24", "requests==2.32.2", "protobuf==4.25.1", "msvc-runtime"]


def resolve(*args):
    with tempfile.TemporaryDirectory() as d:
        report = Path(d) / "r.json"
        subprocess.run([sys.executable, "-m", "pip", "install", "--dry-run", "--ignore-installed", "--only-binary=:all:",
                        "--platform", "win_amd64", "--python-version", "3.12", "--implementation", "cp",
                        "--target", str(Path(d) / "x"), "--quiet", "--report", str(report), *args], check=True)
        return json.loads(report.read_text("utf-8"))["install"]


def entry(item):
    info = item["download_info"]
    url = info["url"]
    with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=60) as r:
        size = int(r.headers["Content-Length"])
    return {"name": item["metadata"]["name"], "version": item["metadata"]["version"], "file": url.rsplit("/", 1)[1],
            "path": url.split("files.pythonhosted.org/", 1)[1], "bytes": size, "sha256": info["archive_info"]["hashes"]["sha256"]}


def main():
    proxy = resolve("--no-deps", "mitmproxy==10.1.6")
    wants = [r.split(";")[0].strip() for r in proxy[0]["metadata"]["requires_dist"]
             if "extra ==" not in r and "linux" not in r and "python_version <" not in r and not r.startswith(SKIP)]
    sets = {"relay": proxy + resolve(*wants, *RELAY), "review": resolve(*REVIEW)}
    files, groups = {}, {}
    for name, items in sets.items():
        groups[name] = []
        for item in items:
            if item["metadata"]["name"].lower() in UNUSED:
                continue
            e = entry(item)
            old = files.get(e["name"].lower())
            if old and old["version"] != e["version"]:
                raise SystemExit(f"{e['name']} 两组版本不同：{old['version']} / {e['version']}")
            files[e["name"].lower()] = e
            groups[name].append(e["file"])
    import hashlib
    with urllib.request.urlopen(PYTHON["urls"][0], timeout=120) as r:
        raw = r.read()
    PYTHON.update(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"python": PYTHON, "groups": groups, "files": sorted(files.values(), key=lambda e: e["file"].lower())},
                              ensure_ascii=False, indent=1), "utf-8")
    for g, names in groups.items():
        print(g, len(names), "个", round(sum(f["bytes"] for f in files.values() if f["file"] in names) / 1048576, 1), "MB")


main()
