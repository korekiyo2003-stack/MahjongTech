"""麻将科技消费端的皮肤中继。只改自己电脑上看到的角色、皮肤和装扮；
对局中不读牌、不给建议、不代替操作。打开已经结束的牌谱时，存一份到本机供复盘。

桌面程序这样启动它：python relay.py --port 7878 --mode client
--mode client  自动接管雀魂客户端的连接，Windows 会请求一次管理员权限
--mode web     只开本地代理端口，网页版自己在浏览器里填代理
标准输出里以 @@ 开头的行是给桌面程序看的状态，其余是日志。
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))  # Use the verified runtime, not legacy vendored pyperclip.
for stream in (sys.stdout, sys.stderr):
    stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

from loguru import logger  # noqa: E402

logger.remove()
logger.add(sys.stdout, level="INFO", format="{time:HH:mm:ss} | {level:<7} | {message}", colorize=False)

import mhm  # noqa: E402
import records  # noqa: E402
from mhm import addons  # noqa: E402
from mhm.config import DATA, config, load_resource  # noqa: E402
from mhm.hook import skins  # noqa: E402
from mhm.hook.telemetry import ConsumerTelemetryHook  # noqa: E402
from mhm.proto import MsgType  # noqa: E402

mhm.console.quiet = True
CLIENT = "Jantama_MahjongSoul.exe"


def tell(event, **more):
    print("@@" + json.dumps({"event": event, **more}, ensure_ascii=False), flush=True)


def ConsumerSkins(resger):
    """直接使用与开发端完全一致的 KinHook，仅将账号存档目录指向消费端数据目录。"""
    return skins.KinHook(resger, account_dir=DATA / "account")


class Link(addons.WebSocketAddon):
    """告诉桌面程序雀魂连上了没有；原代码为别的功能留存的消息副本用不到，随手清掉。"""

    def websocket_start(self, flow):
        super().websocket_start(flow)
        tell("link", count=len(addons.get_activated_flows()))

    def websocket_end(self, flow):
        super().websocket_end(flow)
        tell("link", count=len(addons.get_activated_flows()))

    def websocket_message(self, flow):
        # Observer frames use a different wire format. Forward untouched and
        # never feed spectator events into the player's match history.
        if (flow.request.path or "").partition("?")[0].rstrip("/") == "/ob":
            return
        super().websocket_message(flow)
        with addons._queue_lock:
            addons.messages_dict.pop(flow.id, None)
        m = self.manager.msgs[-1] if self.manager.msgs else None
        if m and m.type == MsgType.Res and m.method in (".lq.Lobby.login", ".lq.Lobby.oauth2Login", ".lq.Lobby.emailLogin"):
            tell("login")
        elif m and m.type == MsgType.Res and m.method == ".lq.FastTest.authGame":
            tell("game")
        elif m and m.type == MsgType.Res and m.method == ".lq.Lobby.fetchGameRecord" and m.proto is not None:
            skins.sync_live_flags()
            if config.base.collect_replays:
                records.save(m.proto, self.manager.member, os.environ.get("REPLAYS_DIR") or DATA / "replays", tell)
        self.manager.msgs.clear()


async def serve(args):
    from mitmproxy.options import Options
    from mitmproxy.tools.dump import DumpMaster

    modes = [f"upstream:{args.upstream}@{args.port}" if args.upstream else f"regular@{args.port}"]
    if args.mode == "client":
        modes.insert(0, "local:" + CLIENT)
    # 网页版窗口里，浏览器自己的后台请求和第三方登录页原样放行，不解密
    skip = [r"(^|\.)(microsoft|microsoftonline|msn|bing|skype|live|office|msedge|google|googleapis|gstatic|facebook|twitter|x|apple)\.(com|net|cn)(:\d+)?$"] if args.mode == "web" else []
    master = DumpMaster(Options(http2=False, ignore_hosts=skip, listen_host="127.0.0.1", mode=modes, confdir=args.ca), with_termlog=False, with_dumper=False)
    hooks = [ConsumerSkins(RESOURCE), ConsumerTelemetryHook()]
    master.addons.add(Link(hooks))

    async def watch():
        server = master.addons.get("proxyserver")
        for _ in range(1200):
            await asyncio.sleep(0.1)
            all_up = list(server.servers)
            for s in all_up:
                if s.last_exception:
                    raise RuntimeError(f"{s.mode.full_spec}：{s.last_exception}")
            if len(all_up) == len(modes) and all(s.is_running for s in all_up):
                logger.info(f"皮肤中继已启动，端口 {args.port}")
                tell("ready", port=args.port, mode=args.mode)
                return
        raise RuntimeError("启动超时。如果弹出过管理员权限窗口，请选「是」后重试。")

    watcher = asyncio.create_task(watch())
    runner = asyncio.create_task(master.run())
    done, _ = await asyncio.wait({watcher, runner}, return_when=asyncio.FIRST_COMPLETED)
    if watcher in done and watcher.exception():
        master.shutdown()
        raise watcher.exception()
    await runner


def make_ca(folder):
    """生成只属于这台电脑的证书。spki.txt 是公钥的指纹，网页版的专用浏览器窗口靠它只认这一份证书。"""
    import base64
    import hashlib

    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from cryptography.x509 import load_pem_x509_certificate
    from mitmproxy.certs import CertStore

    ca = CertStore.from_store(folder, "mitmproxy", 2048).default_ca
    key = load_pem_x509_certificate(ca.to_pem()).public_key()
    mark = hashlib.sha256(key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).digest()
    (Path(folder) / "spki.txt").write_text(base64.b64encode(mark).decode(), encoding="ascii")


def update_tables():
    """从公开的雀魂数据仓库拿最新的角色和皮肤列表。"""
    import requests

    spec = {
        "item_definition_character": ("item_definition/character", lambda r: {"id": r["id"], "init_skin": r["init_skin"], "sex": r.get("sex", 0)}),
        "item_definition_skin": ("item_definition/skin", lambda r: {"id": r["id"], "character_id": r.get("character_id", 0)}),
        "item_definition_title": ("item_definition/title", lambda r: {"id": r["id"], "name_chs": name(r)}),
        "item_definition_item": ("item_definition/item", lambda r: {"id": r["id"], "category": r.get("category"), "icon": r.get("icon") or "", "name_chs": name(r)}),
        "item_definition_view": ("item_definition/view", lambda r: {"id": r["id"]}),
        "item_definition_loading_image": ("item_definition/loading_image", lambda r: {"id": r["id"], "unlock_items": [x for x in r.get("unlock_items") or [] if x]}),
        "character_emoji": ("character/emoji", lambda r: {"charid": r["charid"], "sub_id": r["sub_id"]}),
    }

    def name(r):
        v = r.get("name")
        return (v.get("chs") or "") if isinstance(v, dict) else (r.get("name_chs") or "")

    last = None
    for base in ("https://raw.githubusercontent.com/Avenshy/MajsoulData/main/data", "https://cdn.jsdelivr.net/gh/Avenshy/MajsoulData@main/data"):
        try:
            def get(path):
                r = requests.get(f"{base}/{path}", timeout=25, headers={"User-Agent": "MahjongTech-Consumer"})
                r.raise_for_status()
                return r.json()

            version = str(get("meta.json").get("product_version", "?"))
            tables = {k: [slim(r) for r in get(f"tables/{p}.json")] for k, (p, slim) in spec.items()}
            if len(tables["item_definition_skin"]) < 300:
                raise ValueError("数据不完整")
            part = DATA / "majsoul_tables.json.part"
            part.write_text(json.dumps({"version": version, "tables": tables}, ensure_ascii=False), "utf-8")
            os.replace(part, DATA / "majsoul_tables.json")
            print(json.dumps({"version": version, "characters": len(tables["item_definition_character"]), "skins": len(tables["item_definition_skin"])}))
            return
        except (OSError, ValueError, KeyError) as e:
            last = e
    raise SystemExit(f"下载失败：{last}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7878)
    ap.add_argument("--mode", choices=["client", "web"], default="client")
    ap.add_argument("--upstream", default="", help="网页版经过的系统代理，例如 http://127.0.0.1:7890")
    ap.add_argument("--ca", default=str(DATA / "ca"))
    ap.add_argument("--make-ca", action="store_true")
    ap.add_argument("--update-tables", action="store_true")
    ap.add_argument("--self-test", action="store_true", help="只检查依赖和数据能不能正常载入")
    args = ap.parse_args()
    if args.make_ca:
        make_ca(args.ca)
    elif args.update_tables:
        update_tables()
    else:
        RESOURCE = load_resource()
        logger.info(f"已载入 {len(RESOURCE.character_rows)} 个角色、{len(RESOURCE.skin_rows)} 套皮肤")
        if args.self_test:
            import mitmproxy.tools.dump  # noqa: F401
            import mitmproxy_rs  # noqa: F401

            ConsumerSkins(RESOURCE)
            print(json.dumps({"ok": True, "version": RESOURCE.version, "characters": len(RESOURCE.character_rows), "skins": len(RESOURCE.skin_rows)}))
        else:
            try:
                asyncio.run(serve(args))
            except KeyboardInterrupt:
                pass
            except Exception as e:
                logger.error(str(e))
                tell("failed", reason=str(e)[:300])
                sys.exit(1)
