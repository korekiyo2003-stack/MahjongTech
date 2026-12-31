"""在运行环境的沙盒里执行：python.exe relay/test/test_relay.py"""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

HOME = tempfile.mkdtemp()
os.environ["RELAY_DATA"] = HOME
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import relay  # noqa: E402

relay.RESOURCE = relay.load_resource()
FLAGS = Path(HOME) / "skin-flags.json"
stamp = [1_000_000_000]


def flags(**on):  # 和桌面程序一样，每次都写全部开关
    base = {k: bool(on.get(k)) for k in relay.skins.LIVE_FLAGS}
    FLAGS.write_text(json.dumps({"base": base}), "utf-8")
    stamp[0] += 10
    os.utime(FLAGS, (stamp[0], stamp[0]))


class Skins(unittest.TestCase):
    def setUp(self):
        self.hook = relay.ConsumerSkins(relay.RESOURCE)
        acc_file = self.hook.path / "1.json"
        if acc_file.exists():
            acc_file.unlink()
        self.skin = relay.skins.Skin(self.hook.path, None, relay.RESOURCE, member_id=1, account={"title": 0, "nickname": "t", "loading_image": []})
        self.men, self.women = self.hook.male_chars, self.hook.female_chars

    def seen(self):
        view = self.hook.charinfo_view(self.skin)
        return {c["charid"] for c in view["characters"]}, set(view["skins"])

    def _run_hook(self, hook, msg_type, method, data, member=1):
        amended = {"yes": False}
        responded = {"yes": False, "data": None}
        notified = []

        class FakeMger:
            def __init__(self):
                self.m = types.SimpleNamespace(type=msg_type, method=method, data=data, id=1, proto=object())
                self.member = member

            @property
            def data(self):
                return self.m.data

            @data.setter
            def data(self, v):
                self.m.data = v

            def amend(self):
                amended["yes"] = True

            def respond(self, payload=None):
                responded["yes"] = True
                responded["data"] = payload

            def notify(self, method, data):
                notified.append((method, data))

        mger = FakeMger()
        hook.apply(mger)
        return mger, amended["yes"], responded["yes"], notified

    def test_filters(self):
        self.assertTrue(len(self.men) > 30 and len(self.women) > 60)
        flags()
        everyone, wardrobe = self.seen()
        total_chars = len(self.hook.resger.character_rows)
        total_skins = len(self.hook.resger.skin_rows)
        self.assertGreaterEqual(total_chars, 131)
        self.assertGreaterEqual(total_skins, 539)
        self.assertEqual((len(everyone), len(wardrobe)), (total_chars, total_skins))
        flags(hide_male=True)
        chars, skins = self.seen()
        self.assertFalse(chars & self.men)
        self.assertTrue(self.women <= chars and len(skins) < total_skins)
        flags(hide_female=True)
        chars, _ = self.seen()
        self.assertEqual(chars & self.women, {200001})  # 当前使用的角色始终保留
        self.assertTrue(self.men <= chars)
        flags()
        self.assertEqual(len(self.seen()[0]), total_chars)

    def test_random_disabled_never_switches(self):
        self.skin.characterinfo["character_sort"] = [200011, 200002, 200003]
        self.skin.main_character_id = 20000114
        ch = self.skin.character_of(20000114)
        ch["skin"] = 40011402
        self.skin.save()
        self.hook.mapSkin[1] = self.skin
        flags(random_star_char=False, random_all_char=False)
        for i in range(20):
            self.skin.game_uuid = f"game-{i}"
            data = {
                "seat_list": [1],
                "players": [{"account_id": 1, "avatar_id": 400101, "nickname": "orig"}],
            }
            _, amended, _, _ = self._run_hook(self.hook, relay.MsgType.Res, ".lq.FastTest.authGame", data, member=1)
            self.assertTrue(amended)
            self.assertEqual(data["players"][0]["avatar_id"], 40011402)
            self.assertEqual(data["players"][0]["character"]["charid"], 20000114)
            self.assertEqual(data["players"][0]["character"]["skin"], 40011402)

    def test_random_enabled(self):
        self.skin.characterinfo["character_sort"] = [200011, 200002]
        self.skin.character_of(200002)["skin"] = 400206
        flags(random_star_char=True)
        self.hook.charinfo_view(self.skin)
        picks = [self.skin.random_star_character_and_skin(frozenset()) for _ in range(200)]
        self.assertEqual({c["charid"] for c, _ in picks}, {200011, 200002})
        # 保留角色当前已装备的皮肤，不再乱换服装
        for c, s in picks:
            if c["charid"] == 200002:
                self.assertEqual(s, 400206)
        flags(random_star_char=True, random_all_char=True, hide_male=True)
        self.hook.charinfo_view(self.skin)
        picks = {self.skin.random_star_character_and_skin(self.hook.male_chars)[0]["charid"] for _ in range(400)}
        self.assertFalse(picks & self.men)
        self.assertGreater(len(picks), 40)
        self.assertEqual(self.skin.character["skin"], 400101)  # 随机不改存档

    def test_room_and_reconnect_never_revert_to_default(self):
        flags()
        self.hook.mapSkin[1] = self.skin
        # 切换主角色并换皮肤（含 changeAvatar）
        _, _, resp, _ = self._run_hook(self.hook, relay.MsgType.Req, ".lq.Lobby.changeMainCharacter", {"character_id": 20000114}, member=1)
        self.assertTrue(resp)
        _, _, resp, _ = self._run_hook(self.hook, relay.MsgType.Req, ".lq.Lobby.changeCharacterSkin", {"character_id": 20000114, "skin": 40011402}, member=1)
        self.assertTrue(resp)

        # 模拟断线重连（内存 mapSkin 清空，仅磁盘有存档）
        self.hook.mapSkin.clear()

        # 1) createRoom：服务器返回原皮且省略 character 字段，必须强制注入完整角色视图
        room_data = {"room": {"room_id": 100, "persons": [{"account_id": 1, "avatar_id": 400101, "nickname": "orig"}]}}
        _, amended, _, _ = self._run_hook(self.hook, relay.MsgType.Res, ".lq.Lobby.createRoom", room_data, member=1)
        self.assertTrue(amended)
        p = room_data["room"]["persons"][0]
        self.assertEqual(p["avatar_id"], 40011402)
        self.assertEqual(p["character"]["charid"], 20000114)
        self.assertEqual(p["character"]["skin"], 40011402)

        # 2) NotifyRoomPlayerUpdate：update_list 与 player_list 均须替换为本地皮肤
        upd_data = {
            "update_list": [{"account_id": 1, "avatar_id": 400101, "nickname": "orig"}],
            "player_list": [{"account_id": 1, "avatar_id": 400101, "nickname": "orig"}],
        }
        _, amended, _, _ = self._run_hook(self.hook, relay.MsgType.Notify, ".lq.NotifyRoomPlayerUpdate", upd_data, member=1)
        self.assertTrue(amended)
        self.assertEqual(upd_data["update_list"][0]["avatar_id"], 40011402)
        self.assertEqual(upd_data["player_list"][0]["avatar_id"], 40011402)

        # 3) NotifyAccountUpdate：服务器下发原皮角色或缩水 skins，不覆盖本地皮肤
        acc_upd = {"update": {"character": {"characters": [{"charid": 20000114, "skin": 40011401}], "skins": [400101]}}}
        _, amended, _, _ = self._run_hook(self.hook, relay.MsgType.Notify, ".lq.NotifyAccountUpdate", acc_upd, member=1)
        self.assertTrue(amended)
        self.assertEqual(acc_upd["update"]["character"]["characters"][0]["skin"], 40011402)
        self.assertGreater(len(acc_upd["update"]["character"]["skins"]), 400)

        # 4) changeAvatar 本地拦截并生效，且 authGame 在 game_uuid=None 时不缓存旧玩家
        _, _, resp, _ = self._run_hook(self.hook, relay.MsgType.Req, ".lq.Lobby.changeAvatar", {"avatar_id": 404002}, member=1)
        self.assertTrue(resp)
        auth1 = {"seat_list": [1], "players": [{"account_id": 1, "avatar_id": 400101}]}
        self._run_hook(self.hook, relay.MsgType.Res, ".lq.FastTest.authGame", auth1, member=1)
        self.assertEqual(auth1["players"][0]["avatar_id"], 404002)
        _, _, _, _ = self._run_hook(self.hook, relay.MsgType.Req, ".lq.Lobby.changeAvatar", {"avatar_id": 40011402}, member=1)
        auth2 = {"seat_list": [1], "players": [{"account_id": 1, "avatar_id": 400101}]}
        self._run_hook(self.hook, relay.MsgType.Res, ".lq.FastTest.authGame", auth2, member=1)
        self.assertEqual(auth2["players"][0]["avatar_id"], 40011402)


class Records(unittest.TestCase):
    """把 MJAI 牌谱倒着写成雀魂的牌谱格式，再转回来，应该一模一样。REPLAY_SAMPLES 指定样本目录。"""

    def back(self, events):
        pb, recs = relay.records.pb, []
        t = lambda p: (str("ESWNPFC".index(p) + 1) + "z") if p in "ESWNPFC" else "0" + p[1] if p.endswith("r") else p
        add = lambda m: recs.append(pb.Wrapper(name=".lq." + type(m).__name__, data=m.SerializeToString()).SerializeToString())
        doras, i = [], 0
        while i < len(events):
            e = events[i]
            k = e["type"]
            nxt = events[i + 1] if i + 1 < len(events) else {}
            if k == "start_kyoku":
                doras = [t(e["dora_marker"])]
                hands = [[t(x) for x in h] for h in e["tehais"]]
                hands[e["oya"]].append(t(nxt["pai"]))
                add(pb.RecordNewRound(chang="ESWN".index(e["bakaze"]), ju=e["kyoku"] - 1, ben=e["honba"], liqibang=e["kyotaku"], doras=doras,
                                      scores=e["scores"], **{f"tiles{n}": h for n, h in enumerate(hands)}))
                i += 1
            elif k == "dora":
                doras.append(t(e["dora_marker"]))
                last = pb.Wrapper.FromString(recs.pop())
                m = getattr(pb, last.name[4:]).FromString(last.data)
                del m.doras[:]
                m.doras.extend(doras)
                add(m)
            elif k == "tsumo":
                add(pb.RecordDealTile(seat=e["actor"], tile=t(e["pai"])))
            elif k == "reach":
                e = nxt
                add(pb.RecordDiscardTile(seat=e["actor"], tile=t(e["pai"]), moqie=e["tsumogiri"], is_liqi=True))
                i += 1
            elif k == "dahai":
                add(pb.RecordDiscardTile(seat=e["actor"], tile=t(e["pai"]), moqie=e["tsumogiri"]))
            elif k in ("chi", "pon", "daiminkan"):
                add(pb.RecordChiPengGang(seat=e["actor"], type=("chi", "pon", "daiminkan").index(k), tiles=[t(x) for x in e["consumed"]] + [t(e["pai"])],
                                         froms=[e["actor"]] * len(e["consumed"]) + [e["target"]]))
            elif k in ("ankan", "kakan"):
                add(pb.RecordAnGangAddGang(seat=e["actor"], type=2 if k == "kakan" else 3, tiles=t(e.get("pai") or sorted(e["consumed"])[0])))
            elif k == "hora":
                wins = [e]
                while events[i + 1]["type"] == "hora":
                    i += 1
                    wins.append(events[i])
                add(pb.RecordHule(hules=[pb.HuleInfo(seat=w["actor"], zimo=w["actor"] == w["target"], li_doras=[t(x) for x in w.get("ura_markers") or []]) for w in wins],
                                  delta_scores=[sum(w["deltas"][s] for w in wins) for s in range(4)]))
            elif k == "ryukyoku":
                add(pb.RecordNoTile(scores=[pb.NoTileScoreInfo(delta_scores=e.get("deltas") or [0] * 4)]))
            i += 1
        body = pb.GameDetailRecords(records=recs)
        return pb.Wrapper(name=".lq.GameDetailRecords", data=body.SerializeToString()).SerializeToString()

    def test_round_trip(self):
        folder = os.environ.get("REPLAY_SAMPLES") or Path(__file__).parent / "fixtures"
        kinds, files = set(), sorted(Path(folder).glob("*.jsonl"))[:40]
        keep = lambda e: {k: v for k, v in e.items() if not (k == "pai" and e["type"] == "ankan") and k in ("type", "actor", "target", "pai", "bakaze", "kyoku", "honba", "kyotaku", "oya", "scores", "tehais", "dora_marker", "tsumogiri", "deltas")
                          } | ({"consumed": sorted(e["consumed"])} if "consumed" in e else {})
        for f in files:
            events = [json.loads(line) for line in f.read_text("utf-8").splitlines() if line.strip()]
            events = [e for e in events if e["type"] not in ("start_game", "end_game")]
            if any("?" in h for e in events if e["type"] == "start_kyoku" for h in e["tehais"]):
                continue  # 只记了自己手牌的样本，写不成完整牌谱
            got = relay.records.convert(self.back(events))
            start = next((e for e in events if e["type"] == "start_kyoku"), None)
            if start is None or len(start["scores"]) != 4:  # 没打完就断了的，和三人麻将
                self.assertIsNone(got)
                continue
            self.assertEqual((got[0]["type"], got[-1]["type"]), ("start_game", "end_game"))
            events = [{"type": "ryukyoku", "deltas": e.get("deltas") or [0] * 4} if e["type"] == "ryukyoku" else e for e in events]
            self.assertEqual([keep(e) for e in got[1:-1]], [keep(e) for e in events], f.name)
            kinds |= {e["type"] for e in events}
        self.assertIn("end_kyoku", kinds, "目录中没有可往返验证的完整四人牌谱")
        print(len(files), "份牌谱，", sorted(kinds))


class Boundary(unittest.TestCase):
    def test_observer_is_not_a_player_stream(self):
        for path in ("/ob", "/ob/?x=1", "/ob?x=1"):
            flow = types.SimpleNamespace(request=types.SimpleNamespace(path=path))
            relay.Link.websocket_message(None, flow)

    def test_skins_only(self):
        names = {m.split(".")[0] for m in sys.modules} | set(sys.modules)
        for bad in ("exec_bridge", "mortal_integration", "mhm.majsoul2mjai", "mhm.libriichi_helper"):
            self.assertNotIn(bad, names)
            self.assertFalse(list(ROOT.rglob(bad.split(".")[-1] + ".py")))
        self.assertFalse((ROOT / "account").exists() and any((ROOT / "account").iterdir()))

    def test_lobby_status_keeps_only_fields_used_by_the_monitor(self):
        from mhm.hook.telemetry import _telemetry_data, _FORWARD_METHODS, _EPHEMERAL_METHODS

        status = ".lq.Lobby.fetchCurrentMatchInfo"
        for source in ({"in_match": True}, {"matches": [{"game_uuid": "private"}]},
                       {"match_info": {"match_sid": "private"}}):
            self.assertEqual(_telemetry_data(status, source), {"in_match": True})
        for source in ({"matches": [{"uid": "private"}]}, {"match_info": {"token": "private"}},
                       {"matches": [{"mode": 2, "count": 1300}]}, {"in_match": "false"},
                       {"in_match": False, "match_info": {"uuid": "old"}}):
            self.assertEqual(_telemetry_data(status, source), {"in_match": False})
        self.assertEqual(_telemetry_data(status, {"matches": []}), {"in_match": False})
        self.assertEqual(_telemetry_data(".lq.Lobby.matchGame", {"error": {"code": "105", "message": "private"}}),
                         {"error": {"code": 105}})
        self.assertTrue(_telemetry_data(".lq.Lobby.cancelMatch", {"error": "private"}).get("error"))
        fast = ".lq.Lobby.fastLogin"
        self.assertIn(fast, _FORWARD_METHODS)
        self.assertIn(fast, _EPHEMERAL_METHODS)
        account = {"level": {"id": 10101}, "numerical": [{"id": "100002", "final": "8200"}],
                   "nickname": "private", "token": "private"}
        self.assertEqual(_telemetry_data(fast, {"account": account}),
                         {"level": {"id": 10101}, "gold": 8200})

    def test_telemetry_hook_forwards_match_and_heartbeat(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading
        import time
        import hmac
        import queue

        received = []
        ports = queue.Queue()
        proof_key = [b"unrelated"]
        challenged = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                nonce = self.path.split("=")[1]
                body = hmac.digest(proof_key[0], nonce.encode(), "sha256").hex().encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                challenged.set()

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
                received.append((self.path, body))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b'{"ok":true,"need_resync":false}')

            def log_message(self, *args):
                pass

        srv = HTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        hook = relay.ConsumerTelemetryHook(timeout_sec=1.5, control=types.SimpleNamespace(readline=ports.get),
                                           session_key="owned")
        try:
            mger = types.SimpleNamespace(
                m=types.SimpleNamespace(id=1, type=relay.MsgType.Res, method=".lq.FastTest.authGame"),
                member=17111680,
                data={"seat_list": [17111680], "token": "private", "players": []},
            )
            self.assertEqual(hook._port, 0)
            ports.put(str(port))
            hook.apply(mger)
            self.assertTrue(challenged.wait(3))
            self.assertFalse(received)
            proof_key[0] = b"owned"
            hook.apply(mger)
            deadline = time.time() + 4.0
            while time.time() < deadline and not any(p == "/api/monitor/ingest" for p, _ in received):
                time.sleep(0.05)
            paths = [p for p, _ in received]
            self.assertIn("/api/monitor/ingest", paths)
            ingested = [b for p, b in received if p == "/api/monitor/ingest"][0]
            self.assertEqual(ingested["method"], ".lq.FastTest.authGame")
            self.assertEqual(ingested["member"], 17111680)
            self.assertEqual(ingested["data"], {"seat_list": [17111680]})
            self.assertNotIn("private", str(hook._match_history_snapshot()))
            ports.put("0")
            deadline = time.time() + 1
            while hook._port and time.time() < deadline:
                time.sleep(.01)
            with self.assertRaises(ConnectionError):
                hook._post("heartbeat", {}, .2)
        finally:
            ports.put("")
            hook._stop.set()
            srv.shutdown()
            srv.server_close()


class SkinProtocolStressTest(unittest.TestCase):
    """50 轮全链路皮肤/装扮/语音/对局/结算/回主页 Protobuf 序列化压力测试。"""

    def test_full_skin_decoration_voice_stress_50_cycles(self):
        from mhm.hook.skins import KinHook
        from mhm.proto import Msg, MsgType, Tool, liqi_pb2 as pb

        class FakeMsgManager:
            def __init__(self, member: int):
                self.member = member
                self.m = None
                self.responded = []
                self.notified = []

            @property
            def data(self):
                return self.m.data

            @data.setter
            def data(self, v):
                self.m.data = v

            def amend(self):
                self.m.status = "ToMd"

            def respond(self, data=None):
                self.m.status = "Dp"
                oto = Tool.protoTypeOf(self.m.method, MsgType.Res)
                msg = Msg(proto=oto(), type=MsgType.Res, method=self.m.method, data=data or {}, id=self.m.id)
                _ = msg.compose
                self.responded.append((self.m.method, data or {}))

            def notify(self, method: str, data: dict):
                oto = Tool.protoTypeOf(method, MsgType.Notify)
                msg = Msg(proto=oto(), type=MsgType.Notify, method=method, data=data)
                _ = msg.compose
                self.notified.append((method, data))

            def dispatch(self, hook: KinHook, mtype: MsgType, method: str, data: dict, msg_id: int = 1):
                oto = Tool.protoTypeOf(method, mtype)
                self.m = Msg(proto=oto(), type=mtype, method=method, data=data, id=msg_id)
                hook.apply(self)
                if self.m.status == "ToMd":
                    raw = self.m.compose
                    assert len(raw) > 0, f"Empty compose for {method}"
                    self.m.status = "Md"
                return self.m

        with tempfile.TemporaryDirectory() as tmp:
            hook = KinHook(relay.load_resource(), account_dir=Path(tmp))
            mger = FakeMsgManager(member=17111680)

            # 1. 初次登录 + fetchInfo
            mger.dispatch(hook, MsgType.Res, ".lq.Lobby.oauth2Login", {
                "account_id": 17111680,
                "account": {"account_id": 17111680, "nickname": "TestUser", "avatar_id": 400101, "title": 0, "avatar_frame": 0},
            })
            res_info = mger.dispatch(hook, MsgType.Res, ".lq.Lobby.fetchInfo", {
                "bag_info": {"bag": {"items": []}},
                "title_list": {"title_list": []},
                "all_common_views": {"views": [], "use": 0},
                "character_info": {"characters": [], "skins": [], "main_character_id": 200001},
            })
            self.assertEqual(res_info.status, "Md")

            # 2. 切换主角色 20000114 与皮肤 40011402：验证 changeMainCharacter 不注入多余 NotifyAccountUpdate（防止大厅语音错位）
            mger.notified.clear()
            mger.dispatch(hook, MsgType.Req, ".lq.Lobby.changeMainCharacter", {"character_id": 20000114})
            self.assertEqual(len(mger.notified), 0, "changeMainCharacter must NOT inject NotifyAccountUpdate")
            mger.dispatch(hook, MsgType.Req, ".lq.Lobby.changeCharacterSkin", {"character_id": 20000114, "skin": 40011402})
            self.assertEqual(len(mger.notified), 1)
            self.assertEqual(mger.notified[0][0], ".lq.NotifyAccountUpdate")

            # 3. 连续 50 轮：桌布/大厅背景/立直棒/BGM/牌背/牌面/头像框/随机池/空随机池/卸下装扮/房间/对局/重连/结算/回主页全流程压测
            presets = [
                [
                    {"slot": 0, "item_id": 305018, "type": 0, "item_id_list": []},   # 立直棒
                    {"slot": 1, "item_id": 308031, "type": 0, "item_id_list": []},   # 和牌特效
                    {"slot": 2, "item_id": 308027, "type": 0, "item_id_list": []},   # 立直特效
                    {"slot": 4, "item_id": 30505004, "type": 0, "item_id_list": []}, # 立直 BGM
                    {"slot": 5, "item_id": 305552, "type": 0, "item_id_list": []},   # 头像框
                    {"slot": 6, "item_id": 305048, "type": 0, "item_id_list": []},   # 桌布
                    {"slot": 7, "item_id": 305722, "type": 0, "item_id_list": []},   # 牌背
                    {"slot": 8, "item_id": 307011, "type": 0, "item_id_list": []},   # 大厅背景
                    {"slot": 10, "item_id": 30590001, "type": 0, "item_id_list": []},# 鸣牌指示
                    {"slot": 13, "item_id": 30710001, "type": 0, "item_id_list": []},# 牌面
                ],
                [
                    {"slot": 5, "item_id": 0, "type": 1, "item_id_list": [305521, 305552]},  # 随机头像框
                    {"slot": 6, "item_id": 0, "type": 1, "item_id_list": [305048, 30580016]},# 随机桌布
                    {"slot": 8, "item_id": 0, "type": 1, "item_id_list": [307011, 30700005]},# 随机大厅背景
                    {"slot": 7, "item_id": 0, "type": 1, "item_id_list": []},                # 空随机列表边界测试
                ],
            ]

            for cycle in range(50):
                idx = cycle % 2
                mger.dispatch(hook, MsgType.Req, ".lq.Lobby.saveCommonViews", {
                    "save_index": idx, "views": presets[idx], "is_use": 1,
                })
                mger.dispatch(hook, MsgType.Req, ".lq.Lobby.useCommonView", {"index": idx})

                # 单独切换/卸下桌布与背景
                if cycle % 5 == 0:
                    mger.dispatch(hook, MsgType.Req, ".lq.Lobby.changeCommonView", {"slot": 6, "value": 0})
                    mger.dispatch(hook, MsgType.Req, ".lq.Lobby.changeCommonView", {"slot": 6, "value": 305048})

                # fetchCommonView 必须严格符合 ResCommonView.Slot{slot, value}（修复原 ParseDict 崩溃）
                res_cv = mger.dispatch(hook, MsgType.Res, ".lq.Lobby.fetchCommonView", {"slots": []})
                self.assertEqual(res_cv.status, "Md")
                for sl in res_cv.data["slots"]:
                    self.assertEqual(set(sl.keys()), {"slot", "value"})
                    self.assertGreater(sl["value"], 0)

                # fetchCommonViews & fetchAllCommonViews & fetchCharacterInfo 必须可正常 Protobuf 编解码
                mger.dispatch(hook, MsgType.Res, ".lq.Lobby.fetchCommonViews", {"views": []})
                mger.dispatch(hook, MsgType.Res, ".lq.Lobby.fetchAllCommonViews", {"views": [], "use": 0})
                res_ci = mger.dispatch(hook, MsgType.Res, ".lq.Lobby.fetchCharacterInfo", {})
                self.assertEqual(res_ci.data["main_character_id"], 20000114)

                # 进房 -> 房间刷新 -> 开局 -> 断线重连 -> 结算 -> 服务器推 Ichihime 更新 -> 回主页
                res_room = mger.dispatch(hook, MsgType.Res, ".lq.Lobby.createRoom", {
                    "room": {"room_id": 1000 + cycle, "persons": [{"account_id": 17111680, "avatar_id": 400101, "title": 0}]}
                })
                p0 = res_room.data["room"]["persons"][0]
                self.assertEqual(p0["avatar_id"], 40011402)
                self.assertEqual(p0["character"]["charid"], 20000114)
                self.assertIn(p0["avatar_frame"], (305521, 305552))
                self.assertTrue(any(v["slot"] == 6 and v["item_id"] in (305048, 30580016) for v in p0["views"]))
                self.assertTrue(any(v["slot"] == 8 and v["item_id"] in (307011, 30700005) for v in p0["views"]))

                mger.dispatch(hook, MsgType.Notify, ".lq.NotifyRoomPlayerUpdate", {
                    "update_list": [{"account_id": 17111680, "avatar_id": 400101, "title": 0, "avatar_frame": 0}],
                    "player_list": [{"account_id": 17111680, "avatar_id": 400101, "title": 0, "avatar_frame": 0}],
                })
                guuid = f"stress-game-{cycle}"
                mger.dispatch(hook, MsgType.Req, ".lq.FastTest.authGame", {"game_uuid": guuid})
                res_ag = mger.dispatch(hook, MsgType.Res, ".lq.FastTest.authGame", {
                    "seat_list": [17111680],
                    "players": [{"account_id": 17111680, "avatar_id": 400101, "character": {"charid": 200001, "skin": 400101}, "views": []}],
                })
                self.assertEqual(res_ag.data["players"][0]["character"]["charid"], 20000114)
                self.assertEqual(res_ag.data["players"][0]["avatar_id"], 40011402)

                mger.dispatch(hook, MsgType.Notify, ".lq.NotifyGameFinishRewardV2", {
                    "main_character": {"exp": 500, "add": 50, "level": 1},
                })
                mger.dispatch(hook, MsgType.Notify, ".lq.NotifyAccountUpdate", {
                    "update": {"character": {"characters": [{"charid": 200001, "level": 1, "exp": 50, "skin": 400101, "is_upgraded": False}]}},
                })
                res_acc = mger.dispatch(hook, MsgType.Res, ".lq.Lobby.fetchAccountInfo", {
                    "account": {"account_id": 17111680, "avatar_id": 400101, "avatar_frame": 0, "title": 0},
                })
                self.assertEqual(res_acc.data["account"]["avatar_id"], 40011402)
                self.assertIn(res_acc.data["account"]["avatar_frame"], (305521, 305552))
                self.assertEqual(hook.mapSkin[17111680].main_character_id, 20000114)
                self.assertEqual(hook.mapSkin[17111680].avatar_id, 40011402)

    def test_4052_unknown_fields_and_main_character_override(self):
        from mhm.hook.skins import KinHook
        from mhm.proto import (
            Msg,
            MsgType,
            Tool,
            _iter_unknown_fields,
            _msg_to_dict,
            encode_varint_fields,
            liqi_pb2 as pb,
        )

        # 1) Unknown 4.x fields on Account (e.g. field 38 faith) survive ParseDict amend
        acc_raw = (
            Tool.toVarint((1 << 3) | 0) + Tool.toVarint(17111680)
            + Tool.toVarint((13 << 3) | 0) + Tool.toVarint(400101)
            + Tool.toVarint((38 << 3) | 0) + Tool.toVarint(98765)
        )
        login_raw = (
            Tool.toVarint((2 << 3) | 0) + Tool.toVarint(17111680)
            + Tool.toVarint((3 << 3) | 2) + Tool.toVarint(len(acc_raw)) + acc_raw
        )
        p_login = pb.ResLogin.FromString(login_raw)
        m = Msg(proto=p_login, type=MsgType.Res, method=".lq.Lobby.oauth2Login", data=_msg_to_dict(p_login), id=10)
        m.data["account"]["avatar_id"] = 40011402
        res_bytes = [b["data"] for b in Tool.fromProtobuf(m.compose[3:]) if b["id"] == 2][0]
        p_check = pb.ResLogin.FromString(res_bytes)
        self.assertEqual(p_check.account.avatar_id, 40011402)
        unk = {u.field_number: u.data for u in _iter_unknown_fields(p_check.account)}
        self.assertEqual(unk.get(38), 98765)

        # 2) Server NotifyAccountUpdate field 18 (main_character) is cleanly overridden to local char/skin
        res = relay.load_resource()
        with tempfile.TemporaryDirectory() as td:
            hook = KinHook(res, account_dir=Path(td))
            class _M:
                def __init__(self):
                    self.member = 17111680
                    self.m = None
                    self.amended = False
                @property
                def data(self): return self.m.data
                @data.setter
                def data(self, v): self.m.data = v
                def amend(self): self.amended = True
                def respond(self, d=None): pass
                def notify(self, method, data, unknown_overrides=None): pass

            mg = _M()
            mg.m = Msg(proto=pb.ResLogin(), type=MsgType.Res, method=".lq.Lobby.fastLogin",
                       data={"account_id": 17111680, "account": {"account_id": 17111680, "avatar_id": 400101}})
            hook.apply(mg)
            self.assertTrue(mg.amended)
            skin = hook.mapSkin[17111680]
            skin.main_character_id = 20000114
            skin.character_of(20000114)["skin"] = 40011402
            skin.save()

            mc_bytes = encode_varint_fields({1: 200001, 2: 400101})
            upd_bytes = Tool.toVarint((18 << 3) | 2) + Tool.toVarint(len(mc_bytes)) + mc_bytes
            na_bytes = Tool.toVarint((1 << 3) | 2) + Tool.toVarint(len(upd_bytes)) + upd_bytes
            p_na = pb.NotifyAccountUpdate.FromString(na_bytes)
            mg.amended = False
            mg.m = Msg(proto=p_na, type=MsgType.Notify, method=".lq.NotifyAccountUpdate", data=_msg_to_dict(p_na))
            hook.apply(mg)
            self.assertTrue(mg.amended)
            na_inner = [b["data"] for b in Tool.fromProtobuf(mg.m.compose[1:]) if b["id"] == 2][0]
            p_na2 = pb.NotifyAccountUpdate.FromString(na_inner)
            unk18 = [u.data for u in _iter_unknown_fields(p_na2.update) if u.field_number == 18]
            self.assertEqual(len(unk18), 1)
            mc_parsed = {b["id"]: b["data"] for b in Tool.fromProtobuf(unk18[0])}
            self.assertEqual(mc_parsed, {1: 20000114, 2: 40011402})


unittest.main(verbosity=1)
