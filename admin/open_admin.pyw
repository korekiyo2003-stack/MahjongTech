"""用本机的管理密钥向登录服务要一个只能用一次的链接。MahjongAdmin.exe 会调用它。

  --link    输出 {"url": …} 或 {"error": …}
  --tweets  代抓推特
  不带参数  用 Edge 打开管理后端，窗口程序坏了时备用

代抓推特：把雀魂官方推特的最新内容交给登录服务，推特常常拒绝云端机房，家里的网络一般没事。
密钥在 C:\\Users\\<你>\\.mahjongtech\\login-service.json，不会写进链接或网页。
"""
import ctypes
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRIVATE = Path.home() / ".mahjongtech"


def fail(text):
    if "--link" in sys.argv:
        print(json.dumps({"error": text}))
        sys.exit(0)
    ctypes.windll.user32.MessageBoxW(0, text, "管理后端", 0x10)
    sys.exit(1)


def call(host, key, op, args, wait):
    request = urllib.request.Request(
        f"https://{host}/admin/api/{op}", json.dumps(args).encode(),
        {"Content-Type": "application/json", "Authorization": "Bearer " + key, "User-Agent": "MahjongTech-Admin"})
    with urllib.request.urlopen(request, timeout=wait) as reply:
        return json.load(reply)


def push_tweets(host, key):
    """失败就算了，下次打开再试；云端自己也会定时尝试。"""
    for source, name in (("x-jp", "MahjongSoul_JP"), ("x-en", "MahjongSoul_EN")):
        try:
            page = urllib.request.Request(
                f"https://syndication.twitter.com/srv/timeline-profile/screen-name/{name}",
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/140.0 Safari/537.36"})
            with urllib.request.urlopen(page, timeout=20) as reply:
                html = reply.read(4_000_000).decode("utf-8", "replace")
            call(host, key, "tweets", {"source": source, "html": html}, 120)
        except (OSError, ValueError):
            pass


def one_time_link(key):
    hosts = (ROOT / "desktop/src-tauri/src/login_hosts.txt").read_text("utf-8").split()
    problem = ""
    for host in hosts:
        try:
            return host, f"https://{host}/admin#{call(host, key, 'code', {}, 15)['code']}"
        except urllib.error.HTTPError as e:
            problem = "管理密钥不对，请重新运行 cloud\\deploy.ps1。" if e.code == 401 else f"登录服务返回错误 {e.code}，请稍后再试。"
        except (OSError, ValueError, KeyError) as e:
            problem = f"连不上登录服务，请检查网络。\n\n{e}"
    fail(problem)


def main():
    try:
        key = json.loads((PRIVATE / "login-service.json").read_text("utf-8"))["ADMIN_KEY"]
    except (OSError, ValueError, KeyError):
        fail(f"找不到管理密钥：\n{PRIVATE / 'login-service.json'}")
    if "--tweets" in sys.argv:
        for host in (ROOT / "desktop/src-tauri/src/login_hosts.txt").read_text("utf-8").split():
            push_tweets(host, key)
        return
    host, link = one_time_link(key)
    if "--link" in sys.argv:
        print(json.dumps({"url": link}))
        return
    for base in ("ProgramFiles(x86)", "ProgramFiles"):
        edge = Path(os.environ.get(base, "")) / "Microsoft/Edge/Application/msedge.exe"
        if edge.is_file():
            subprocess.Popen([str(edge), f"--app={link}", f"--user-data-dir={PRIVATE / 'browser'}",
                              "--window-size=1120,860", "--no-first-run", "--no-default-browser-check", *sys.argv[1:]])
            break
    else:
        os.startfile(link)
    push_tweets(host, key)


main()
