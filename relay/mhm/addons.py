import base64
import json
import logging
import threading
from . import console
from .config import config
from .hook import Hook
from .proto import Msg, MsgManager, MsgType
from urllib.parse import urlparse, parse_qs
from loguru import logger
from mitmproxy import http, tls


class _MitmLogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord):
        if record.levelno >= logging.WARNING:
            logger.warning(f"[mitmproxy] {record.getMessage()}")


_mitm_logger = logging.getLogger("mitmproxy")
if not any(isinstance(h, _MitmLogHandler) for h in _mitm_logger.handlers):
    _mitm_logger.addHandler(_MitmLogHandler())

_queue_lock = threading.RLock()
activated_flows = []
messages_dict = dict() # flow.id -> list[Msg]
message_idx = dict() # flow.id -> int
_addon_stats = {
    "frames_total": 0,
    "frames_parsed": 0,
    "frames_schema_missing": 0,
    "frames_unknown_res": 0,
    "frames_parse_error": 0,
}

def get_messages(flow_id):
    with _queue_lock:
        try:
            idx = message_idx[flow_id]
        except KeyError:
            message_idx[flow_id] = 0
            idx = 0
        if (flow_id not in activated_flows) or (flow_id not in messages_dict) or (len(messages_dict[flow_id])==0) or (idx>=len(messages_dict[flow_id])):
            return None
        msg = messages_dict[flow_id][idx]
        message_idx[flow_id] = idx + 1
        return msg

def get_activated_flows():
    with _queue_lock:
        return list(activated_flows)

def get_addon_stats():
    with _queue_lock:
        return {
            **_addon_stats,
            "active_flows": len(activated_flows),
            "queued_by_flow": {
                fid: max(0, len(messages_dict.get(fid, [])) - message_idx.get(fid, 0))
                for fid in activated_flows
            },
        }

def log(debug: bool, mger: MsgManager):
    match mger.m.status:
        case "Md" | "ToMd":
            head = "red"
        case "Dp":
            head = "green4"
        case "Og":
            head = "grey85"

    console.log(
        " ".join(
            [
                f"[{head}]{mger.m.status}[/{head}]",
                f"[grey50]{mger.tag}[/grey50]",
                f"[cyan2]{mger.m.type.name}[/cyan2]",
                f"[gold1]{mger.m.method}[/gold1]",
                f"[cyan3]{mger.m.id}[/cyan3]",
            ]
        )
    )

    if debug:
        console.log(f"-->> {mger.m.data}")

class WebSocketAddon:
    def __init__(self, hooks: list[Hook]):
        self.hooks = hooks
        self.debug = config.base.debug
        self.manager = MsgManager()

    def request(self, flow: http.HTTPFlow):
        req_path = (flow.request.path or "").split("?", 1)[0]
        if (
            flow.request.host in ("127.0.0.1", "localhost", "::1", "")
            and req_path in ("/api/health", "/health", "/")
        ):
            hook_names = [h.__class__.__name__ for h in self.hooks]
            body = json.dumps(
                {
                    "ok": True,
                    "status": "ok",
                    "service": "mahjongtech-relay",
                    "port": flow.request.port,
                    "hooks": hook_names,
                    "active_flows": len(get_activated_flows()),
                },
                ensure_ascii=False,
            )
            flow.response = http.Response.make(
                200,
                body.encode("utf-8"),
                {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"},
            )
            return
        parsed_url = urlparse(flow.request.url)
        if parsed_url.hostname == "majsoul-hk-client.cn-hongkong.log.aliyuncs.com":
            qs = parse_qs(parsed_url.query)
            try:
                content = json.loads(qs["content"][0])
                if content["type"] == "re_err":
                    flow.kill()
            except (KeyError, IndexError, TypeError, ValueError):
                return

    def tls_failed_client(self, data: tls.TlsData):
        sni = getattr(data.context.client, "sni", None)
        addr = getattr(data.context.server, "address", None)
        logger.warning(f"TLS client handshake failed: sni={sni}, server={addr}, err={data.conn.error}")

    def tls_failed_server(self, data: tls.TlsData):
        addr = getattr(data.context.server, "address", None)
        logger.warning(f"TLS server handshake failed: server={addr}, err={data.conn.error}")

    def error(self, flow: http.HTTPFlow):
        logger.warning(f"HTTP flow error: {flow.request.pretty_url} -> {flow.error}")

    def websocket_start(self, flow: http.HTTPFlow):
        console.log(" ".join(["[i][green]Connected", flow.id[:13]]))
        logger.info(f"WebSocket connected: {flow.id[:13]} {flow.request.pretty_url}")
        with _queue_lock:
            if flow.id not in activated_flows:
                activated_flows.append(flow.id)
            messages_dict.setdefault(flow.id, [])

    def websocket_end(self, flow: http.HTTPFlow):
        console.log(" ".join(["[i][blue]Disconnected", flow.id[:13]]))
        logger.info(f"WebSocket disconnected: {flow.id[:13]}")
        with _queue_lock:
            if flow.id in activated_flows:
                activated_flows.remove(flow.id)
            messages_dict.pop(flow.id, None)
            message_idx.pop(flow.id, None)
        self.manager.cleanup_flow(flow)

    def websocket_message(self, flow: http.HTTPFlow):
        # make type checker happy
        assert flow.websocket is not None
        if not flow.websocket.messages:
            return
        ws_msg = flow.websocket.messages[-1]
        if not ws_msg.content:
            return

        _addon_stats["frames_total"] += 1
        parsed_ok = False
        try:
            self.manager.parse(flow)
            parsed_ok = True
            _addon_stats["frames_parsed"] += 1
            if self.manager.m.proto is None:
                if self.manager.m.data.get("_missing_req"):
                    _addon_stats["frames_unknown_res"] += 1
                else:
                    _addon_stats["frames_schema_missing"] += 1
        except Exception as e:
            _addon_stats["frames_parse_error"] += 1
            raw_bytes = ws_msg.content if isinstance(ws_msg.content, (bytes, bytearray)) else str(ws_msg.content).encode("utf-8", errors="replace")
            logger.warning(
                f"Parse fallback @ {flow.id[:13]}: {type(e).__name__}: {e} (len={len(raw_bytes)}, head={raw_bytes[:16].hex()})"
            )
            fallback_msg = Msg(
                proto=None,
                type=MsgType.Notify,
                method="__parse_error__",
                data={
                    "error": f"{type(e).__name__}: {e}",
                    "flow_id": flow.id,
                    "_raw_b64": base64.b64encode(raw_bytes).decode("ascii"),
                    "_schema_missing": True,
                    "_parse_error": True,
                },
                id=0,
            )
            self.manager.msgs.append(fallback_msg)
            self.manager.flow = flow

        with _queue_lock:
            if flow.id not in activated_flows:
                activated_flows.append(flow.id)
            if flow.id not in messages_dict:
                messages_dict[flow.id] = []
            messages_dict[flow.id].append(self.manager.m)

        _member_optional = self.manager.m.method in (
            ".lq.Lobby.changeMainCharacter",
            ".lq.Lobby.changeCharacterSkin",
            ".lq.Lobby.changeCharacterView",
            ".lq.Lobby.changeCommonView",
            ".lq.Lobby.changeAvatar",
            ".lq.Lobby.updateCharacterSort",
            ".lq.Lobby.useTitle",
            ".lq.Lobby.modifyNickname",
            ".lq.Lobby.setLoadingImage",
            ".lq.Lobby.useCommonView",
            ".lq.Lobby.saveCommonViews",
            ".lq.Lobby.setHiddenCharacter",
            ".lq.Lobby.fetchInfo",
            ".lq.Lobby.fetchCharacterInfo",
            ".lq.Lobby.fetchAllCommonViews",
            ".lq.Lobby.fetchCommonView",
            ".lq.Lobby.fetchCommonViews",
            ".lq.Lobby.fetchAccountInfo",
            ".lq.Lobby.fetchAccountCharacterInfo",
            ".lq.Lobby.fetchMultiAccountBrief",
            ".lq.Lobby.fetchBagInfo",
            ".lq.Lobby.fetchTitleList",
            ".lq.Lobby.createRoom",
            ".lq.Lobby.joinRoom",
            ".lq.Lobby.fetchRoom",
            ".lq.NotifyRoomPlayerUpdate",
            ".lq.NotifyAccountUpdate",
            ".lq.NotifyGameFinishReward",
            ".lq.NotifyGameFinishRewardV2",
            ".lq.ActionPrototype",
            ".lq.NotifyGameEndResult",
            ".lq.NotifyGameTerminate",
        ) or str(self.manager.m.method or "").startswith(".lq.FastTest.")

        if parsed_ok and self.manager.m.proto is not None and (self.manager.member or _member_optional):
            for hook in self.hooks:
                try:
                    self.manager.apply(hook.apply)
                except Exception:
                    logger.exception(f"Hook {hook.__class__.__name__} failed on {self.manager.m.method}")
                    console.print_exception()
            if self.manager.m.status in ("Md", "Dp"):
                logger.info(f"[{self.manager.m.status}] {self.manager.m.type.name} {self.manager.m.method}")

        if parsed_ok and self.manager.m.proto is not None:
            log(self.debug, self.manager)
        elif self.debug:
            log(self.debug, self.manager)