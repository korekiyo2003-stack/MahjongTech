from __future__ import annotations

import base64
import inspect
import logging
import struct
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Literal

from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.message import Message
try:
    from google.protobuf.unknown_fields import UnknownFieldSet as _UnknownFieldSet
except ImportError:  # pragma: no cover
    _UnknownFieldSet = None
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


def encode_varint_fields(fields_map: dict[int, int]) -> bytes:
    """Encode a flat protobuf message of uint32/int32 varint fields (e.g. MainCharacterUpdate)."""
    out = bytearray()
    for field_num in sorted(fields_map):
        val = int(fields_map[field_num])
        if val < 0:
            val &= (1 << 64) - 1
        out.extend(Tool.toVarint((int(field_num) << 3) | 0))
        out.extend(Tool.toVarint(val))
    return bytes(out)


def _encode_unknown_entry(field_number: int, wire_type: int, data) -> bytes:
    tag = Tool.toVarint((int(field_number) << 3) | int(wire_type))
    if wire_type == 0:  # varint
        v = int(data)
        if v < 0:
            v &= (1 << 64) - 1
        return tag + Tool.toVarint(v)
    if wire_type == 1:  # fixed64
        raw = bytes(data) if isinstance(data, (bytes, bytearray)) else struct.pack("<Q", int(data))
        return tag + raw
    if wire_type == 2:  # length-delimited
        raw = bytes(data)
        return tag + Tool.toVarint(len(raw)) + raw
    if wire_type == 5:  # fixed32
        raw = bytes(data) if isinstance(data, (bytes, bytearray)) else struct.pack("<I", int(data))
        return tag + raw
    return b""


def _iter_unknown_fields(proto_obj: Message):
    if _UnknownFieldSet is not None:
        try:
            return _UnknownFieldSet(proto_obj)
        except Exception:
            pass
    try:
        return proto_obj.UnknownFields()
    except Exception:
        return ()


def _encode_unknown_fields(proto_obj: Message, exclude_numbers: set[int] | None = None) -> bytes:
    """Serialize all unknown fields on proto_obj back to wire bytes, optionally omitting specific field numbers."""
    unk = _iter_unknown_fields(proto_obj)
    if not unk:
        return b""
    out = bytearray()
    for item in unk:
        fnum = int(item.field_number)
        if exclude_numbers and fnum in exclude_numbers:
            continue
        out.extend(_encode_unknown_entry(fnum, int(item.wire_type), item.data))
    return bytes(out)


def _submsg_identity(sub: Message, idx: int) -> tuple[str, int]:
    for attr in ("account_id", "charid", "id", "slot", "index"):
        if hasattr(sub, attr):
            try:
                val = int(getattr(sub, attr))
                if val:
                    return (attr, val)
            except Exception:
                pass
    return ("_idx", idx)


def _snapshot_unknown_tree(proto_obj: Message) -> dict:
    """Recursively snapshot unknown fields on proto_obj and all nested submessages before ParseDict clears them."""
    snap: dict = {"_raw": _encode_unknown_fields(proto_obj), "fields": {}, "repeated": {}}
    try:
        present = proto_obj.ListFields()
    except Exception:
        return snap
    for fd, val in present:
        if fd.type != fd.TYPE_MESSAGE:
            continue
        if fd.label == fd.LABEL_REPEATED:
            # Map fields also have LABEL_REPEATED + TYPE_MESSAGE; skip map entries
            if fd.message_type and fd.message_type.GetOptions().map_entry:
                continue
            entries: list[tuple[tuple[str, int], dict]] = []
            for idx, item in enumerate(val):
                child = _snapshot_unknown_tree(item)
                if child["_raw"] or child["fields"] or child["repeated"]:
                    entries.append((_submsg_identity(item, idx), child))
            if entries:
                snap["repeated"][fd.name] = entries
        else:
            child = _snapshot_unknown_tree(val)
            if child["_raw"] or child["fields"] or child["repeated"]:
                snap["fields"][fd.name] = child
    return snap


def _apply_unknown_overrides(
    proto_obj: Message,
    path: tuple[str, ...],
    overrides: dict[tuple[str, ...], dict[int, bytes | None]],
) -> set[int]:
    """Merge length-delimited/raw field overrides for the current message path; returns overridden field numbers."""
    ov = overrides.get(path)
    if not ov:
        return set()
    overridden: set[int] = set()
    extra = bytearray()
    for fnum, raw_payload in ov.items():
        overridden.add(int(fnum))
        if raw_payload is None:
            continue
        extra.extend(_encode_unknown_entry(int(fnum), 2, raw_payload))
    if extra:
        proto_obj.MergeFromString(bytes(extra))
    return overridden


def _restore_unknown_tree(
    proto_obj: Message,
    snap: dict | None,
    overrides: dict[tuple[str, ...], dict[int, bytes | None]] | None = None,
    path: tuple[str, ...] = (),
) -> None:
    """Restore snapshotted unknown fields onto proto_obj after ParseDict, applying any explicit overrides."""
    overrides = overrides or {}
    overridden = _apply_unknown_overrides(proto_obj, path, overrides)
    if snap:
        raw = snap.get("_raw") or b""
        if raw:
            if overridden:
                # Re-filter snapshotted unknown bytes to exclude overridden field numbers
                tmp = proto_obj.__class__()
                tmp.MergeFromString(raw)
                filtered = _encode_unknown_fields(tmp, exclude_numbers=overridden)
                if filtered:
                    proto_obj.MergeFromString(filtered)
            else:
                proto_obj.MergeFromString(raw)
        for fname, child_snap in (snap.get("fields") or {}).items():
            try:
                if proto_obj.HasField(fname):
                    _restore_unknown_tree(getattr(proto_obj, fname), child_snap, overrides, path + (fname,))
            except Exception:
                pass
        for fname, entries in (snap.get("repeated") or {}).items():
            try:
                rep = getattr(proto_obj, fname)
            except Exception:
                continue
            by_key = {k: v for k, v in entries}
            for idx, item in enumerate(rep):
                ident = _submsg_identity(item, idx)
                child_snap = by_key.get(ident) or by_key.get(("_idx", idx))
                if child_snap:
                    _restore_unknown_tree(item, child_snap, overrides, path + (fname,))
    # Also apply overrides targeting nested singular submessages that had no prior unknown fields
    for ov_path in list(overrides.keys()):
        if len(ov_path) == len(path) + 1 and ov_path[: len(path)] == path:
            fname = ov_path[-1]
            if snap and fname in (snap.get("fields") or {}):
                continue
            try:
                sub = getattr(proto_obj, fname)
                if isinstance(sub, Message):
                    _restore_unknown_tree(sub, None, overrides, ov_path)
            except Exception:
                pass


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
    unknown_overrides: dict[tuple[str, ...], dict[int, bytes | None]] = field(default_factory=dict)

    def _resolve_submsg(self, path: tuple[str, ...]) -> Message | None:
        obj = self.proto
        if obj is None:
            return None
        for part in path:
            try:
                if not obj.HasField(part):
                    return None
                obj = getattr(obj, part)
            except Exception:
                return None
        return obj

    def get_unknown_field(self, path: tuple[str, ...], field_number: int) -> bytes | None:
        sub = self._resolve_submsg(path)
        if sub is None:
            return None
        try:
            for item in _iter_unknown_fields(sub):
                if int(item.field_number) == int(field_number):
                    return bytes(item.data) if isinstance(item.data, (bytes, bytearray)) else Tool.toVarint(int(item.data))
        except Exception:
            return None
        return None

    def set_unknown_field(self, path: tuple[str, ...], field_number: int, payload: bytes | None) -> None:
        self.unknown_overrides.setdefault(tuple(path), {})[int(field_number)] = payload

    @property
    def compose(self):
        if self.proto is None:
            raise ValueError(f"Cannot compose schema-less Msg: {self.method}")
        head = self.type.value.to_bytes(length=1, byteorder="little")
        unknown_snap = _snapshot_unknown_tree(self.proto)
        proto_obj = ParseDict(js_dict=self.data, message=self.proto.__class__())
        _restore_unknown_tree(proto_obj, unknown_snap, self.unknown_overrides)
        self.proto = proto_obj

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
            (MsgType.Res, ".lq.Lobby.fastLogin"),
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

    def notify(
        self,
        method: str,
        data: dict,
        unknown_overrides: dict[tuple[str, ...], dict[int, bytes | None]] | None = None,
    ):
        oto = Tool.protoTypeOf(method, MsgType.Notify)

        content = Msg(
            proto=oto(),
            type=MsgType.Notify,
            method=method,
            data=data,
            unknown_overrides=unknown_overrides or {},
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
        if method_name == ".lq.Lobby.fastLogin" and msg_type == MsgType.Res:
            return getattr(pb, "ResLogin", None)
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