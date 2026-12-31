"""把 relay 和 study 打包、加密成 desktop/src-tauri/runtime/app-<版本>.bin，编进程序里。build.ps1 会自动调用。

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


def hud_fingerprint():
    desktop = ROOT / "desktop"
    sources = [desktop / name for name in ("hud.config.mjs", "package-lock.json", "tsconfig.json", "hud/tsconfig.json")]
    sources.extend(p for p in (desktop / "hud/src").rglob("*") if p.is_file() and p.suffix in {".ts",".tsx",".css",".html"})
    dist = ROOT / "consumer-runtime/dist-hud"
    index = dist / "index.html"
    import re
    outputs = [index] + [dist / name for name in re.findall(r'/hud/(assets/[\w.-]+)', index.read_text("utf-8"))]
    return {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for p in sorted(set(sources + outputs))}


def source_version():
    import re
    import tomllib
    desktop = ROOT / "desktop"
    version = json.loads((desktop / "package.json").read_text("utf-8"))["version"]
    npm = json.loads((desktop / "package-lock.json").read_text("utf-8"))
    cargo = tomllib.loads((desktop / "src-tauri/Cargo.toml").read_text("utf-8"))["package"]
    packages = tomllib.loads((desktop / "src-tauri/Cargo.lock").read_text("utf-8"))["package"]
    versions = [pkg["version"] for pkg in packages if pkg["name"] == cargo["name"]]
    if (not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or len(version) > 16
            or versions != [version] or not npm["version"] == npm["packages"][""]["version"] == cargo["version"] == version):
        sys.exit("桌面端和锁文件的版本号必须一致，版本号不能超过 16 字节")
    return version


def main():
    if "--check-version" in sys.argv:
        print(source_version())
        return
    stamp = ROOT / "consumer-runtime/dist-hud/hud-build.json"
    if "--check-key" in sys.argv:
        if not os.environ.get("MT_PACK_SECRET", "").strip() and not (
                SECRETS.is_file() and json.loads(SECRETS.read_text("utf-8")).get("PACK_SECRET", "").strip()):
            sys.exit("缺少脚本打包密钥，请由发行方提供 MT_PACK_SECRET")
        return
    if "--stamp-hud" in sys.argv:
        stamp.write_text(json.dumps(hud_fingerprint(), indent=2) + "\n", encoding="utf-8")
        return
    if not stamp.exists() or json.loads(stamp.read_text("utf-8")) != hud_fingerprint():
        sys.exit("HUD 源码或页面已变化，请先在 desktop 运行 npm run build:hud")
    defaults = json.loads((ROOT / "consumer-runtime/monitor_config.json").read_text("utf-8-sig"))
    if type(defaults.get("auto_next_max_games")) is not int or defaults["auto_next_max_games"] != 0 or defaults.get("auto_next_enabled") is not False:
        sys.exit("发布模板必须默认不限局数且不自动开始续局")
    if not all((ROOT / name).is_dir() for name in ("relay", "study")):
        sys.exit("缺少 relay 或 study")
    launcher = ROOT.parent / "RIICHI-CONSUMER-APP/backend/service_commands.py"
    if launcher.is_file() and launcher.read_text("utf-8-sig") != (ROOT / "consumer-runtime/backend/service_commands.py").read_text("utf-8-sig"):
        sys.exit("开发端与消费端启动参数定义不一致，请同步 service_commands.py")
    files = []
    for top in ("relay", "study"):
        for p in sorted((ROOT / top).rglob("*")):
            name = p.relative_to(ROOT).as_posix()
            if name.startswith(("relay/vendor/pyperclip/", "relay/vendor/pyperclip-1.8.2.dist-info/")):
                continue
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
    dev_path_re = re.compile(r"[a-z]:[\\/]+(?:(?:AImajon|LocalAI|Programs)|Users[\\/]+[^\\/\s]+)", re.IGNORECASE)
    for name, p in files:
        if p.suffix in {".py", ".yaml", ".yml", ".json"}:
            for ln, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                s = line.strip()
                if s.startswith("#"):
                    continue
                if dev_path_re.search(s):
                    sys.exit(f"禁止打包开发者本机绝对路径：{name}:{ln}")

    contents = dict(files)
    required = {"consumer-runtime/backend/"+name+".py" for name in
                ("server","monitor","majsoul_adapter","hud_router","live_engine_router","hud_config","continuation","control_panel","service_health","hud_prefs","service_commands","managed_services")}
    index = "consumer-runtime/dist-hud/index.html"
    required.update((index, "consumer-runtime/dist-hud/hud-build.json", "consumer-runtime/monitor_config.json", "consumer-runtime/config.yaml", "consumer-runtime/vendor/mhm_bridge/convert.py",
                     "consumer-runtime/vendor/mhm_bridge/majsoul2mjai.py",
                     "consumer-runtime/vendor/mortal_integration/mortal_client.py"))
    if index in contents:
        links = re.findall(r'/hud/(assets/[a-zA-Z0-9_.-]+)',contents[index].read_text("utf-8"))
        if not all(any(asset.endswith(ext) for asset in links) for ext in (".css",".js")):
            sys.exit("HUD 入口缺少 JS 或 CSS")
        required.update("consumer-runtime/dist-hud/"+asset for asset in links)
    if required - contents.keys():
        sys.exit("HUD 组件缺失: "+", ".join(sorted(required - contents.keys())))
    # Do not ship obsolete frontend bundles left from a prior build.
    files = [(name, p) for name,p in files if not name.startswith("consumer-runtime/dist-hud/assets/index-") or name in required]
    for name,p in files:
        if name.endswith(".py"):
            compile(p.read_bytes(), name, "exec")
    plain = io.BytesIO()
    with zipfile.ZipFile(plain, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        manifest = {}
        for name, p in files:
            info = zipfile.ZipInfo(name)  # 固定时间，内容没变时打出来的包也不变
            info.compress_type = zipfile.ZIP_DEFLATED
            blob = p.read_bytes()
            z.writestr(info, blob)
            if name in required or name.startswith("consumer-runtime/backend/") and name.endswith(".py"):
                manifest[name] = hashlib.sha256(blob).hexdigest()
        z.writestr(zipfile.ZipInfo("hud-files.json"), json.dumps(manifest,sort_keys=True))
    if "--check" in sys.argv:
        print("HUD package verified",len(manifest),"files")
        return
    version = source_version()
    output = Path(os.environ.get("MT_PACK_PATH") or ROOT / f"desktop/src-tauri/runtime/app-{version}.bin")
    if "--test-pack" in sys.argv:
        if not os.environ.get("MT_PACK_PATH") or output.exists():
            sys.exit("测试封包必须使用全新的临时路径")
        secret = os.urandom(32).hex()
    else:
        secret = os.environ.get("MT_PACK_SECRET", "").strip()
    if not secret:
        if not SECRETS.is_file():
            sys.exit("缺少脚本打包密钥：请设置环境变量 MT_PACK_SECRET，或运行 node cloud\\deploy.mjs keys 生成本机私钥文件")
        secret = json.loads(SECRETS.read_text(encoding="utf-8"))["PACK_SECRET"]
    key = hmac.new(secret.encode(), f"pack:{version}".encode(), hashlib.sha256).digest()
    nonce = os.urandom(12)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(nonce + AESGCM(key).encrypt(nonce, plain.getvalue(), None))
    print(len(files), "个文件", round(output.stat().st_size / 1048576, 2), "MB")


main()
