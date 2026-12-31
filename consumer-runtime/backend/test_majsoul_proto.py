"""Offline checks for the protobuf and MJAI bridge shipped with the consumer."""
import base64
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("relay", "relay/vendor", "consumer-runtime/vendor")]
from mhm.proto import Tool, Msg, MsgType, liqi_pb2 as pb
from mhm_bridge.majsoul2mjai import MajsoulBridge


class ConsumerProtocol(unittest.TestCase):
    def assert_action_roundtrip(self, inner):
        method = ".lq.ActionPrototype"
        name = inner.DESCRIPTOR.name
        data = base64.b64encode(inner.SerializeToString()).decode("ascii")
        msg = Msg(proto=Tool.protoTypeOf(method, MsgType.Notify)(), type=MsgType.Notify,
                  method=method, data={"name": name, "data": data})
        packet = msg.compose
        self.assertEqual(packet[0], MsgType.Notify.value)
        label, body = Tool._extract_blocks(Tool.fromProtobuf(packet[1:]))
        self.assertEqual(label.decode(), method)
        action = pb.ActionPrototype.FromString(body)
        self.assertEqual(action.name, name)
        self.assertEqual(type(inner).FromString(action.data), inner)

    def test_action_discard_tile(self):
        self.assert_action_roundtrip(pb.ActionDiscardTile(seat=2, tile="5m", moqie=True))

    def test_action_chipenggang(self):
        self.assert_action_roundtrip(pb.ActionChiPengGang(seat=1, type=1, tiles=["1m", "1m"], froms=[2, 1]))

    def test_res_sync_game(self):
        method = ".lq.FastTest.syncGame"
        tool = Tool()
        for kind, data in ((MsgType.Req, {}), (MsgType.Res, {"is_end": False, "step": 42})):
            packet = Msg(proto=Tool.protoTypeOf(method, kind)(), type=kind, method=method, id=7, data=data).compose
            msg = tool.parse("test", packet)
            self.assertEqual((msg.type, msg.method, msg.id), (kind, method, 7))
        self.assertEqual(msg.data["step"], 42)
        self.assertFalse(msg.data["is_end"])

    def test_majsoul_bridge(self):
        bridge = MajsoulBridge(use_internal_bot=False)
        method = ".lq.FastTest.authGame"
        bridge.feed_events(dict(type=MsgType.Req, method=method, data={"account_id": 456}))
        events = bridge.feed_events(dict(type=MsgType.Res, method=method, data={"seat_list": [123, 456, 789, 234]}))
        self.assertEqual(events, [{"type": "start_game", "id": 1}])


if __name__ == "__main__":
    unittest.main()
