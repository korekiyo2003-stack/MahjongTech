"""把雀魂里打开的牌谱存成 MJAI 格式，给离线复盘和统计用。

只处理 fetchGameRecord 的答复，也就是自己点开的、已经结束的对局。正在进行的对局不存、不看。
"""
import json
import threading
import time
from pathlib import Path

from mhm.proto import pb

HONOR = "ESWNPFC"
KNOWN = {"RecordNewRound", "RecordDealTile", "RecordDiscardTile", "RecordChiPengGang", "RecordAnGangAddGang", "RecordHule", "RecordNoTile", "RecordLiuJu"}


def tile(t):
    """0m → 5mr，1z → E"""
    n, s = t[0], t[1]
    return HONOR[int(n) - 1] if s == "z" else f"5{s}r" if n == "0" else n + s


def unwrap(raw):
    box = pb.Wrapper.FromString(raw)
    return box.name.split(".")[-1], getattr(pb, box.name.split(".")[-1]).FromString(box.data)


def actions(raw):
    """牌谱内容 → 每一步的 (名称, 内容)。新旧两种存法都认。"""
    _, detail = unwrap(raw)
    if detail.actions:
        return [unwrap(a.result) for a in detail.actions if a.result]
    return [unwrap(r) for r in detail.records]


class Writer:
    def __init__(self):
        self.out = []
        self.waiting = None  # 宣言立直但供托还没成立的人

    def put(self, kind, **more):
        self.out.append({"type": kind, **more})

    def settle(self):
        if self.waiting is not None:
            self.put("reach_accepted", actor=self.waiting)
            self.waiting = None

    def dora(self, marks):
        for d in list(marks)[self.doras:]:
            self.put("dora", dora_marker=tile(d))
            self.doras += 1

    def new_round(self, r):
        hands = [[tile(t) for t in getattr(r, f"tiles{i}")] for i in range(4)]
        marks = list(r.doras) or [r.dora]
        self.doras, self.pons, self.last, self.waiting = 1, {}, None, None
        self.put("start_kyoku", bakaze="ESWN"[r.chang], dora_marker=tile(marks[0]), kyoku=r.ju + 1, honba=r.ben, kyotaku=r.liqibang,
                 oya=r.ju, scores=list(r.scores), tehais=[h[:13] for h in hands])
        self.put("tsumo", actor=r.ju, pai=hands[r.ju][13])

    def step(self, name, r):
        if name == "RecordNewRound":
            self.new_round(r)
        elif name == "RecordDealTile":
            self.settle()
            self.dora(r.doras)
            self.put("tsumo", actor=r.seat, pai=tile(r.tile))
        elif name == "RecordDiscardTile":
            if r.is_liqi or r.is_wliqi:
                self.put("reach", actor=r.seat)
            self.last = (r.seat, tile(r.tile))
            self.put("dahai", actor=r.seat, pai=tile(r.tile), tsumogiri=bool(r.moqie))
            self.dora(r.doras)
            if r.is_liqi or r.is_wliqi:
                self.waiting = r.seat
        elif name == "RecordChiPengGang":
            self.settle()
            taken = next(i for i, f in enumerate(r.froms) if f != r.seat)
            used = [tile(t) for i, t in enumerate(r.tiles) if i != taken]
            kind = ("chi", "pon", "daiminkan")[r.type]
            self.put(kind, actor=r.seat, target=r.froms[taken], pai=tile(r.tiles[taken]), consumed=used)
            if kind == "pon":
                self.pons[r.seat, used[0][:2]] = used + [tile(r.tiles[taken])]
        elif name == "RecordAnGangAddGang":
            t = tile(r.tiles)
            if r.type == 2:
                self.last = (r.seat, t)
                self.put("kakan", actor=r.seat, pai=t, consumed=self.pons[r.seat, t[:2]])
            else:
                five = t[0] == "5" and t[1:2] in ("m", "p", "s")
                self.put("ankan", actor=r.seat, consumed=[t[:2] + "r"] + [t[:2]] * 3 if five else [t] * 4)
            self.dora(r.doras)
        elif name == "RecordHule":
            self.waiting = None  # 立直宣言牌被荣和，供托不成立
            deltas = [[0] * 4 for _ in r.hules]
            for d, h in zip(deltas[1:], r.hules[1:]):  # 一炮多响：后面每家只算自己那份，其余归第一家
                d[h.seat], d[self.last[0]] = r.delta_scores[h.seat], -r.delta_scores[h.seat]
            deltas[0] = [t - sum(d[i] for d in deltas[1:]) for i, t in enumerate(r.delta_scores)]
            for d, h in zip(deltas, r.hules):
                self.put("hora", actor=h.seat, target=h.seat if h.zimo else self.last[0], deltas=d,
                         ura_markers=[tile(t) for t in h.li_doras])
            self.put("end_kyoku")
        elif name in ("RecordNoTile", "RecordLiuJu"):
            self.settle()
            delta = [0] * 4
            for s in r.scores if name == "RecordNoTile" else ():
                delta = [a + b for a, b in zip(delta, list(s.delta_scores) or [0] * 4)]
            self.put("ryukyoku", deltas=delta)
            self.put("end_kyoku")


def convert(raw, head=None):
    """head 里有玩家昵称、座位和场次。三人麻将和特殊玩法返回 None。"""
    steps = actions(raw)
    first = next((r for n, r in steps if n == "RecordNewRound"), None)
    if first is None or len(first.scores) != 4 or any(n not in KNOWN for n, _ in steps):
        return None
    w = Writer()
    w.put("start_game", names=["", "", "", ""], **(head or {}))
    for name, r in steps:
        w.step(name, r)
    w.put("end_game")
    return w.out


ROOMS = {2: "铜之间", 3: "铜之间", 5: "银之间", 6: "银之间", 8: "金之间", 9: "金之间", 11: "玉之间", 12: "玉之间", 15: "王座之间", 16: "王座之间"}


def save(reply, member, folder, tell):
    """在后台线程里存，不耽误雀魂显示牌谱。"""
    def work():
        try:
            head = reply.head
            path = Path(folder) / f"{time.strftime('%Y%m%d-%H%M', time.localtime(head.end_time or head.start_time))}_{head.uuid[:13]}.jsonl"
            if not head.uuid or path.exists():
                return
            raw = reply.data
            if not raw and reply.data_url.startswith("https://"):
                import requests

                r = requests.get(reply.data_url, timeout=30)
                r.raise_for_status()
                raw = r.content
            names = [""] * 4
            seat = None
            for a in head.accounts:
                if a.seat < 4:
                    names[a.seat] = a.nickname
                    seat = a.seat if a.account_id == member else seat
            info = {"names": [n or "电脑" for n in names], "room": ROOMS.get(head.config.meta.mode_id, "")}
            if seat is not None:
                info["seat"] = seat
            events = convert(raw)
            if not events:
                return
            events[0].update(info)
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix(".part")
            part.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), "utf-8")
            part.replace(path)
            tell("record", name=path.name)
        except Exception as e:  # 存不了不能影响雀魂本身
            tell("record-failed", reason=f"{type(e).__name__}: {e}"[:200])

    threading.Thread(target=work, daemon=True).start()
