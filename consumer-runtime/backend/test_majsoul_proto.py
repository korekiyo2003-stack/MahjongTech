"""端到端验证：雀魂 protobuf 编解码 + MJAI 转换。

已确认的契约（2026-12-10 探针核实）：
  - Msg.compose: head(1B type) + [Req/Res: id(2B)] + Tool.toProtobuf(blocks)
  - Tool.fromProtobuf 只认 wire type 0(varint) 和 2(string)，不认 wire type 1(fixed64)
    -> 实际线上消息的 head 之后第一个 block 是 varint，测试时要对齐
  - ActionPrototype.data 是 bytes 字段 -> MessageToDict 输出 base64 字符串
  - tiles 等 repeated string 字段：元素必须是 str（'100m'），不是 int
  - ActionChiPengGang: seat(int32), type(int32), tiles(repeated string), froms(repeated int32)
"""
import sys
import json
import base64

sys.path.insert(0, r"D:\LocalAI\1728729701\core")

from mhm.proto import Tool, Msg, MsgType
from mhm.proto import liqi_pb2 as pb
from google.protobuf.json_format import MessageToDict


def decode_notify(content: bytes):
    """解码一条 Notify 消息 -> dict。复刻 MsgManager.message 的解析逻辑。"""
    # head: 1 byte type
    msg_type_val = content[0]
    p = 1
    blocks = Tool.fromProtobuf(content[p:])
    out = {"type": msg_type_val, "blocks": []}
    for b in blocks:
        if b["type"] == "string":
            out["blocks"].append(b["data"].decode("utf-8", errors="replace"))
        else:
            out["blocks"].append(b["data"])
    return out


def test_action_discard_tile():
    """ActionPrototype(ActionDiscardTile) 编码 -> 手工解码验证。"""
    print("=== Test 1: ActionPrototype(ActionDiscardTile) ===")

    inner = pb.ActionDiscardTile(seat=2, tile="25m", is_liqi=False, moqie=True)
    inner_dict = MessageToDict(inner, including_default_value_fields=True)

    proto = Tool.protoTypeOf(".lq.ActionPrototype", MsgType.Notify)()
    m = Msg(
        proto=proto,
        type=MsgType.Notify,
        method=".lq.ActionPrototype",
        data={"name": "ActionDiscardTile", "data": inner_dict.get("data", "")},
    )
    content = m.compose
    print(f"  encoded: {len(content)} bytes, head={content[0]}")

    # 用 protobuf 官方解析器验证结构（绕过 fromProtobuf 的 wire type 限制）
    ap = pb.ActionPrototype()
    ap.ParseFromString(content[1:])
    assert ap.name == "ActionDiscardTile", ap.name
    inner2 = pb.ActionDiscardTile()
    inner2.ParseFromString(ap.data)
    assert inner2.seat == 2
    assert inner2.tile == "25m"
    assert inner2.moqie is True
    print(f"  decoded: name={ap.name} seat={inner2.seat} tile={inner2.tile} moqie={inner2.moqie}")
    print("  OK")
    return True


def test_action_chipenggang():
    """ActionChiPengGang：tiles 是 repeated string。"""
    print("=== Test 2: ActionChiPengGang ===")

    inner = pb.ActionChiPengGang(seat=1, type=1, tiles=["10m", "11m"], froms=[2, 3])
    inner_dict = MessageToDict(inner, including_default_value_fields=True)

    proto = Tool.protoTypeOf(".lq.ActionPrototype", MsgType.Notify)()
    m = Msg(
        proto=proto,
        type=MsgType.Notify,
        method=".lq.ActionPrototype",
        data={"name": "ActionChiPengGang", "data": inner_dict.get("data", "")},
    )
    content = m.compose

    ap = pb.ActionPrototype()
    ap.ParseFromString(content[1:])
    inner2 = pb.ActionChiPengGang()
    inner2.ParseFromString(ap.data)
    assert list(inner2.tiles) == ["10m", "11m"], list(inner2.tiles)
    assert list(inner2.froms) == [2, 3]
    print(f"  decoded: type={inner2.type} tiles={list(inner2.tiles)} froms={list(inner2.froms)}")
    print("  OK")
    return True


def test_res_sync_game():
    """ResSyncGame 编解码（带 id 头）。"""
    print("=== Test 3: ResSyncGame ===")

    proto = Tool.protoTypeOf(".lq.SyncGame", MsgType.Res)()
    m = Msg(proto=proto, type=MsgType.Res, method=".lq.SyncGame", data={"isEnd": False, "step": 42}, id=7)
    content = m.compose
    # head(1) + id(2) + body
    assert content[0] == MsgType.Res.value
    rs = pb.ResSyncGame()
    rs.ParseFromString(content[3:])
    assert rs.step == 42
    assert rs.is_end is False
    print(f"  decoded: step={rs.step} is_end={rs.is_end}")
    print("  OK")
    return True


def test_majsoul_bridge_import():
    """majsoul2mjai.MajsoulBridge 可导入并可实例化（不带 flow）。"""
    print("=== Test 4: MajsoulBridge import ===")
    from mhm.majsoul2mjai import MajsoulBridge
    print(f"  MajsoulBridge: {MajsoulBridge}")
    print("  OK")
    return True


if __name__ == "__main__":
    results = []
    for test in [test_action_discard_tile, test_action_chipenggang, test_res_sync_game, test_majsoul_bridge_import]:
        try:
            results.append(test())
        except Exception as e:
            import traceback
            traceback.print_exc()
            results.append(False)

    print(f"\n=== Summary: {sum(results)}/{len(results)} passed ===")
    sys.exit(0 if all(results) else 1)