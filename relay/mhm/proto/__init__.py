from __future__ import annotations

import base64
import inspect
import logging
import struct
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.message import Message
try:
    from loguru import logger
except ImportError:  # pragma: no cover - fallback when imported outside 1728729701 venv
    logger = logging.getLogger("mhm.proto")
try:
    from mitmproxy import ctx, http, websocket
except ImportError:  # pragma: no cover - fallback when imported outside mitmproxy venv
    ctx = None  # type: ignore[assignment]
    http = None  # type: ignore[assignment]
    websocket = None  # type: ignore[assignment]

from . import liqi_pb2 as pb

_MESSAGE_TO_DICT_PARAMS = inspect.signature(MessageToDict).parameters
_DEFAULT_FIELDS_KWARG = (
    {"including_default_value_fields": True}
    if "including_default_value_fields" in _MESSAGE_TO_DICT_PARAMS
    else {"always_print_fields_with_no_presence": True}
)


def _msg_to_dict(proto_obj: Message) -> dict:
    return MessageToDict(
        proto_obj,
        preserving_proto_field_name=True,
        **_DEFAULT_FIELDS_KWARG,
    )


class MsgType(Enum):
    """Game websocket message type"""

    Notify = 1
    Req = 2
    Res = 3


@dataclass
class Msg:
    """Game websocket message struct"""

    proto: Message | None
    type: MsgType

    method: str
    data: dict

    id: int = 0
    # Status: "Original", "Droped", "Modified", "To Modified"
    status: Literal["Og", "Dp", "Md", "ToMd"] = "Og"

    @property
    def compose(self):
        if self.proto is None:
            raise ValueError(f"Cannot compose schema-less Msg: {self.method}")
        head = self.type.value.to_bytes(length=1, byteorder="little")
        proto_obj = ParseDict(js_dict=self.data, message=self.proto)

        data_0 = b"" if self.type == MsgType.Res else self.method.encode()
        data_1 = proto_obj.SerializePartialToString()

        msg_block = [
            {"id": 1, "type": "string", "data": data_0},
            {"id": 2, "type": "string", "data": data_1},
        ]

        if self.type == MsgType.Notify:
            return head + Tool.toProtobuf(msg_block)
        else:
            return head + struct.pack("<H", self.id) + Tool.toProtobuf(msg_block)

    def isReq(self):
        return self.type == MsgType.Req

    def isRes(self):
        return self.type == MsgType.Res


class MsgManager:
    def __init__(self) -> None:
        self.msgs: deque[Msg] = deque(maxlen=2000)
        self.tool = Tool()
        self.flow = None

        self.lobby_flows: dict[int, http.HTTPFlow] = {}
        self.match_flows: dict[int, http.HTTPFlow] = {}

        self.account_ids: dict[http.HTTPFlow, int] = {}
        self.last_member: int | None = None

    def cleanup_flow(self, flow: http.HTTPFlow) -> None:
        self.account_ids.pop(flow, None)
        for mapping in (self.lobby_flows, self.match_flows):
            for acc_id in [k for k, v in mapping.items() if v is flow or getattr(v, "id", None) == flow.id]:
                mapping.pop(acc_id, None)
        self.tool.cleanup_flow(flow.id)

    @property
    def message(self) -> websocket.WebSocketMessage:
        return self.flow.websocket.messages[-1]

    @property
    def m(self) -> Msg:
        return self.msgs[-1]

    @property
    def data(self) -> dict:
        return self.m.data

    @data.setter
    def data(self, value):
        self.m.data = value

    @property
    def member(self) -> int | None:
        return self.account_ids.get(self.flow) or self.last_member

    @property
    def tag(self) -> str:
        if m := self.member:
            return str(m)
        return self.flow.id[:13]

    def parse(self, flow: http.HTTPFlow):
        ws_msg = flow.websocket.messages[-1]
        gm_msg = self.tool.parse(flow.id, ws_msg.content)

        self.msgs.append(gm_msg)
        self.flow = flow

        if (gm_msg.type, gm_msg.method) in [
            (MsgType.Res, ".lq.Lobby.login"),
            (MsgType.Res, ".lq.Lobby.emailLogin"),
            (MsgType.Res, ".lq.Lobby.oauth2Login"),
        ]:
            account_id = gm_msg.data.get("account_id")
            if account_id:
                self.lobby_flows[account_id] = flow
                self.account_ids[flow] = account_id
                self.last_member = int(account_id)

        elif (gm_msg.type, gm_msg.method) in [
            (MsgType.Res, ".lq.Lobby.fetchAccountInfo"),
        ]:
            acc = gm_msg.data.get("account") if isinstance(gm_msg.data, dict) else None
            account_id = acc.get("account_id") if isinstance(acc, dict) else None
            if account_id and flow not in self.account_ids:
                self.lobby_flows[account_id] = flow
                self.account_ids[flow] = account_id
                self.last_member = int(account_id)

        elif (gm_msg.type, gm_msg.method) in [
            (MsgType.Req, ".lq.FastTest.authGame"),
        ]:
            account_id = gm_msg.data.get("account_id")
            if account_id:
                self.match_flows[account_id] = flow
                self.account_ids[flow] = account_id
                self.last_member = int(account_id)

    def amend(self):
        self.m.status = "ToMd"

    def apply(self, func):
        if self.m.proto is None:
            return
        func(self)
        if self.m.status == "ToMd":
            self.message.content = self.m.compose
            self.m.status = "Md"

    def respond(self, data: dict = None):
        # drop request websocket message
        self.message.drop()
        self.m.status = "Dp"

        if not data:
            data = {}

        oto = Tool.protoTypeOf(self.m.method, MsgType.Res)

        content = Msg(
            proto=oto(), type=MsgType.Res, method=self.m.method, data=data, id=self.m.id
        ).compose

        # inject.websocket flow to_client message is_text
        ctx.master.commands.call(
            "inject.websocket", self.flow, True, content, False
        )  # to_client is always true for security reasons

    def notify(self, method: str, data: dict):
        oto = Tool.protoTypeOf(method, MsgType.Notify)

        content = Msg(
            proto=oto(), type=MsgType.Notify, method=method, data=data
        ).compose

        # inject.websocket flow to_client message is_text
        ctx.master.commands.call(
            "inject.websocket", self.flow, True, content, False
        )  # to_client is always true for security reasons

    def notify_flows(
        self, ids: list[int], flows: dict[int, http.HTTPFlow], method: str, data: dict
    ):
        oto = Tool.protoTypeOf(method, MsgType.Notify)

        content = Msg(
            proto=oto(), type=MsgType.Notify, method=method, data=data
        ).compose

        for id in ids:
            if id in flows:
                # inject.websocket flow to_client message is_text
                ctx.master.commands.call(
                    "inject.websocket", flows[id], True, content, False
                )  # to_client is always true for security reasons

    def notify_lobby(self, ids: list[int], method: str, data: dict = None):
        self.notify_flows(ids, self.lobby_flows, method, data)

    def notify_match(self, ids: list[int], method: str, data: dict = None):
        self.notify_flows(ids, self.match_flows, method, data)


class Tool:
    def __init__(self) -> None:
        self.mapResType = {}

    def cleanup_flow(self, flowid: str) -> None:
        stale_keys = [k for k in self.mapResType if k[0] == flowid]
        for k in stale_keys:
            self.mapResType.pop(k, None)

    @staticmethod
    def _extract_blocks(msg_block: list[dict]) -> tuple[bytes, bytes]:
        by_id = {b["id"]: b["data"] for b in msg_block if isinstance(b.get("data"), (bytes, bytearray))}
        b0 = bytes(by_id[1]) if 1 in by_id else (bytes(msg_block[0]["data"]) if len(msg_block) >= 1 and isinstance(msg_block[0].get("data"), (bytes, bytearray)) else b"")
        b1 = bytes(by_id[2]) if 2 in by_id else (bytes(msg_block[1]["data"]) if len(msg_block) >= 2 and isinstance(msg_block[1].get("data"), (bytes, bytearray)) else b"")
        return b0, b1

    def parse(self, flowid: str, content: bytes) -> Msg:
        if not content or content[0] not in (MsgType.Notify.value, MsgType.Req.value, MsgType.Res.value):
            return Msg(
                data={
                    "_raw_b64": base64.b64encode(content or b"").decode("ascii"),
                    "_schema_missing": True,
                },
                method="__raw__",
                proto=None,
                type=MsgType.Notify,
                id=0,
            )

        msg_type = MsgType(content[0])
        if msg_type == MsgType.Notify:
            msg_block = self.fromProtobuf(content[1:])
            b0, b1 = self._extract_blocks(msg_block)
            method_name = b0.decode("utf-8", errors="replace")
            prototype = self.tryProtoTypeOf(method_name, msg_type)
            if prototype is None:
                logger.debug(f"Missing Notify schema: {method_name}")
                return Msg(
                    data={
                        "_raw_b64": base64.b64encode(b1).decode("ascii"),
                        "_schema_missing": True,
                    },
                    method=method_name,
                    proto=None,
                    type=msg_type,
                    id=0,
                )
            proto_obj = prototype.FromString(b1)
            dict_obj = _msg_to_dict(proto_obj)
            if "data" in dict_obj and isinstance(dict_obj["data"], str) and dict_obj.get("name"):
                action_name = dict_obj["name"]
                action_cls = getattr(pb, action_name, None)
                if action_cls is not None:
                    B = base64.b64decode(dict_obj["data"])
                    action_proto_obj = action_cls.FromString(self.decode(B))
                    dict_obj["data"] = _msg_to_dict(action_proto_obj)
                else:
                    logger.debug(f"Missing ActionPrototype inner schema: {action_name}")
                    dict_obj["data"] = {
                        "_raw_b64": dict_obj["data"],
                        "_schema_missing": True,
                        "_action_name": action_name,
                    }
            msg_id = 0
        else:
            if len(content) < 3:
                return Msg(
                    data={
                        "_raw_b64": base64.b64encode(content).decode("ascii"),
                        "_schema_missing": True,
                    },
                    method="__truncated__",
                    proto=None,
                    type=msg_type,
                    id=0,
                )
            msg_id = struct.unpack("<H", content[1:3])[0]
            msg_block = self.fromProtobuf(content[3:])
            b0, b1 = self._extract_blocks(msg_block)
            if msg_type == MsgType.Req:
                method_name = b0.decode("utf-8", errors="replace")
                req_proto = self.tryProtoTypeOf(method_name, MsgType.Req)
                res_proto = self.tryProtoTypeOf(method_name, MsgType.Res)
                if (flowid, msg_id) in self.mapResType:
                    prev_method, _ = self.mapResType[(flowid, msg_id)]
                    logger.debug(
                        f"Overwriting pending mapResType ({flowid[:13]}, {msg_id}): {prev_method} -> {method_name}"
                    )
                # Always record (flowid, msg_id) even when schema is missing so matching Res won't AssertionError
                self.mapResType[(flowid, msg_id)] = (method_name, res_proto)
                if req_proto is None:
                    logger.debug(f"Missing Req schema: {method_name} (id={msg_id})")
                    return Msg(
                        data={
                            "_raw_b64": base64.b64encode(b1).decode("ascii"),
                            "_schema_missing": True,
                        },
                        method=method_name,
                        proto=None,
                        type=msg_type,
                        id=msg_id,
                    )
                proto_obj = req_proto.FromString(b1)
                dict_obj = _msg_to_dict(proto_obj)
            elif msg_type == MsgType.Res:
                entry = self.mapResType.pop((flowid, msg_id), None)
                if entry is None:
                    logger.debug(f"Missing mapResType for Res ({flowid[:13]}, {msg_id})")
                    return Msg(
                        data={
                            "_raw_b64": base64.b64encode(b1).decode("ascii"),
                            "_missing_req": True,
                            "_schema_missing": True,
                        },
                        method="__unknown_res__",
                        proto=None,
                        type=msg_type,
                        id=msg_id,
                    )
                method_name, prototype = entry
                if prototype is None:
                    logger.debug(f"Missing Res schema: {method_name} (id={msg_id})")
                    return Msg(
                        data={
                            "_raw_b64": base64.b64encode(b1).decode("ascii"),
                            "_schema_missing": True,
                        },
                        method=method_name,
                        proto=None,
                        type=msg_type,
                        id=msg_id,
                    )
                proto_obj = prototype.FromString(b1)
                dict_obj = _msg_to_dict(proto_obj)
                if "game_restore" in dict_obj and isinstance(dict_obj["game_restore"], dict):
                    for action in dict_obj["game_restore"].get("actions", []):
                        action_name = action.get("name", "")
                        action_cls = getattr(pb, action_name, None)
                        if action_cls is not None and isinstance(action.get("data"), str):
                            b64 = base64.b64decode(action["data"])
                            action_proto_obj = action_cls.FromString(b64)
                            action["data"] = _msg_to_dict(action_proto_obj)
                        elif action_cls is None:
                            action["data"] = {
                                "_raw_b64": action.get("data", ""),
                                "_schema_missing": True,
                                "_action_name": action_name,
                            }
        return Msg(
            data=dict_obj, method=method_name, proto=proto_obj, type=msg_type, id=msg_id
        )

    @staticmethod
    def tryProtoTypeOf(method_name: str, msg_type: MsgType) -> type[Message] | None:
        try:
            return Tool.protoTypeOf(method_name, msg_type)
        except (KeyError, AttributeError, ValueError):
            return None

    @staticmethod
    def protoTypeOf(method_name: str, msg_type: MsgType) -> type[Message]:
        if msg_type == MsgType.Notify:
            _, lq, message_name = method_name.split(".")
            return getattr(pb, message_name)
        else:
            _, lq, service, rpc = method_name.split(".")
            method_desc = pb.DESCRIPTOR.services_by_name[service].methods_by_name[rpc]

            if msg_type == MsgType.Req:
                return getattr(pb, method_desc.input_type.name)
            elif msg_type == MsgType.Res:
                return getattr(pb, method_desc.output_type.name)

    @classmethod
    def fromProtobuf(cls, buf) -> list[dict]:
        p = 0
        result = []
        n = len(buf)
        while p < n:
            block_begin = p
            block_type = buf[p] & 7
            block_id = buf[p] >> 3
            p += 1
            if block_type == 0:
                block_type = "varint"
                data, p = cls.parseVarint(buf, p)
            elif block_type == 1:
                block_type = "fixed64"
                data = buf[p : p + 8]
                p = min(n, p + 8)
            elif block_type == 2:
                block_type = "string"
                s_len, p = cls.parseVarint(buf, p)
                end = min(n, p + s_len)
                data = buf[p:end]
                p = end
            elif block_type == 5:
                block_type = "fixed32"
                data = buf[p : p + 4]
                p = min(n, p + 4)
            else:
                raise ValueError(f"unknown protobuf wire type {block_type} at offset {p}")
            result.append(
                {"id": block_id, "type": block_type, "data": data, "begin": block_begin}
            )
        return result

    @classmethod
    def toProtobuf(cls, data: list[dict]) -> bytes:
        result = b""
        for d in data:
            if d["type"] == "varint":
                result += ((d["id"] << 3) + 0).to_bytes(length=1, byteorder="little")
                result += cls.toVarint(d["data"])
            elif d["type"] == "string":
                result += ((d["id"] << 3) + 2).to_bytes(length=1, byteorder="little")
                result += cls.toVarint(len(d["data"]))
                result += d["data"]
            else:
                raise NotImplementedError
        return result

    @staticmethod
    def parseVarint(buf, p):
        data = 0
        base = 0
        while p < len(buf):
            data += (buf[p] & 127) << base
            base += 7
            p += 1
            if buf[p - 1] >> 7 == 0:
                break
        return (data, p)

    @staticmethod
    def toVarint(x: int) -> bytes:
        data = 0
        base = 0
        length = 0
        if x == 0:
            return b"\x00"
        while x > 0:
            length += 1
            data += (x & 127) << base
            x >>= 7
            if x > 0:
                data += 1 << (base + 7)
            base += 8
        return data.to_bytes(length, "little")

    @staticmethod
    def decode(data: bytes) -> bytes:
        keys = [0x84, 0x5E, 0x4E, 0x42, 0x39, 0xA2, 0x1F, 0x60, 0x1C]
        data = bytearray(data)
        for i in range(len(data)):
            u = (23 ^ len(data)) + 5 * i + keys[i % len(keys)] & 255
            data[i] ^= u
        return bytes(data)