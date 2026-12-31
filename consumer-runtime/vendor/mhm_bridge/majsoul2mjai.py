import json
import logging
import time
import base64
try:
    from mhm.mjai.player import MjaiPlayerClient
except ImportError:
    class MjaiPlayerClient:  # type: ignore[no-redef]
        """消费端轻量占位实现：外置模型路由（use_internal_bot=False）不依赖内置 bot。"""
        def delete_bot(self) -> None:
            return None

        def launch_bot(self, *args, **kwargs) -> None:
            return None

        def restart_bot(self, *args, **kwargs) -> None:
            return None

        def react(self, *args, **kwargs) -> str:
            return '{"type":"none"}'
from mhm.proto import MsgType
from .convert import MS_TILE_2_MJAI_TILE, MJAI_TILE_2_MS_TILE
from functools import cmp_to_key
from mhm.proto import liqi_pb2 as pb
try:
    from loguru import logger
except ImportError:  # pragma: no cover
    logger = logging.getLogger("mhm.majsoul2mjai")

class Operation:
    NoEffect = 0
    Discard = 1
    Chi = 2
    Peng = 3
    AnGang = 4
    MingGang = 5
    JiaGang = 6
    Liqi = 7
    Zimo = 8
    Hu = 9
    LiuJu = 10

class OperationChiPengGang:
    Chi = 0
    Peng = 1
    Gang = 2

class OperationAnGangAddGang:
    AnGang = 3
    AddGang = 2


class MajsoulBridge:
    def __init__(self, use_internal_bot: bool = True) -> None:
        self.use_internal_bot = use_internal_bot
        self.mjai_client = MjaiPlayerClient()
        self._reset_state()

    def _reset_state(self) -> None:
        self.accountId = 0
        self.seat = 0
        self.mjai_message = []
        self._emitted_events: list[dict] = []
        self._sync_depth = 0
        self.lastDiscard = None
        self.reach = False
        self.accept_reach = None
        self.operation = {}
        self.AllReady = False
        self.temp = {}
        self.doras = []
        self.my_tehais = ["?"] * 13
        self.my_tsumohai = "?"
        self.syncing = False
        self.is_3p = False
        if not self.use_internal_bot:
            self.mjai_client.delete_bot()
    
    def parse_syncGame(self, syncGame):
        assert syncGame['method'] == '.lq.FastTest.syncGame' or syncGame['method'] == '.lq.FastTest.enterGame'
        msgs = []
        if 'game_restore' in syncGame['data']:
            logger.info(f"game_restore:{syncGame['data']['game_restore']}")
            for action in syncGame['data']['game_restore']['actions']:
                msgs.append(self.parse_syncGameActions(action))
        return msgs
    
    def parse_syncGameActions(self, dict_obj):
        msg_id = -1
        result = {'id': msg_id, 'type': MsgType.Notify,
                    'method': '.lq.ActionPrototype', 'data': dict_obj}
        return result
    
    def feed_events(self, parse_msg: dict) -> list[dict]:
        """Translate a parsed Majsoul protocol message into incoming MJAI events without forcing internal bot inference."""
        self._emitted_events = []
        self.input(parse_msg)
        if not self.use_internal_bot and self.mjai_message:
            self._emitted_events.extend(self.mjai_message)
            self.mjai_message = []
        events = list(self._emitted_events)
        self._emitted_events = []
        return events

    def input(self, parse_msg: dict) -> dict | None:
        if not isinstance(parse_msg, dict):
            return None
        data = parse_msg.get('data')
        if not isinstance(data, dict) or data.get('_schema_missing') or data.get('_missing_req'):
            return None
        method = parse_msg.get('method', '')
        # TODO SyncGame
        if method == '.lq.FastTest.syncGame' or method == '.lq.FastTest.enterGame':
            self.syncing = True
            self._sync_depth += 1
            try:
                syncGame_msgs = self.parse_syncGame(parse_msg)
                reacts = []
                for msg in syncGame_msgs:
                    reacts.append(self.input(msg))
                if len(reacts)>=1:
                    # list中最后一组数据  
                    return reacts[-1]
                else:
                    return None
            finally:
                self._sync_depth = max(0, self._sync_depth - 1)
                self.syncing = self._sync_depth > 0
                
        # ready
        if method == '.lq.FastTest.fetchGamePlayerState' and parse_msg['type'] == MsgType.Res:
            # if parse_msg['data']['stateList'] == ['READY', 'READY', 'READY', 'READY']:
            self.AllReady = True
            return None
        # start_game
        if method == '.lq.FastTest.authGame' and parse_msg['type'] == MsgType.Req:
            self._reset_state()
            self.accountId = parse_msg['data']['account_id']
        if method == '.lq.FastTest.authGame' and parse_msg['type'] == MsgType.Res:
            self.is_3p = len(parse_msg['data']['seat_list']) == 3

            seatList = parse_msg['data']['seat_list']
            self.seat = seatList.index(self.accountId)
            start_ev = {
                'type': 'start_game',
                'id': self.seat
            }
            self.mjai_message.append(start_ev)
            self._emitted_events.append(start_ev)
            if self.use_internal_bot:
                self.mjai_client.launch_bot(self.seat, self.is_3p)
                self.react(self.mjai_client)
            else:
                self.mjai_message = []
            return None
        if method == '.lq.ActionPrototype':
            if not isinstance(parse_msg['data'].get('data'), dict) or parse_msg['data']['data'].get('_schema_missing'):
                self.operation = {}
                return None
            # Clear stale operation from previous ActionPrototype before processing current message
            self.operation = {}
            # start_kyoku
            if parse_msg['data']['name'] == 'ActionNewRound':
                self.AllReady = False
                bakaze = ['E', 'S', 'W', 'N'][parse_msg['data']['data']['chang']]
                dora_marker = MS_TILE_2_MJAI_TILE[parse_msg['data']['data']['doras'][0]]
                self.doras = [dora_marker]
                honba = parse_msg['data']['data']['ben']
                oya = parse_msg['data']['data']['ju']
                kyoku = oya + 1
                kyotaku = parse_msg['data']['data']['liqibang']
                scores = parse_msg['data']['data']['scores']
                if self.is_3p:
                    scores = scores + [0]
                tehais = [['?']*13 for _ in range(4)]
                my_tehais = ['?']*13
                for hai in range(13):
                    my_tehais[hai] = MS_TILE_2_MJAI_TILE[parse_msg['data']['data']['tiles'][hai]]
                self.my_tehais = my_tehais
                self.my_tsumohai = "?"
                self.my_tehais = sorted(self.my_tehais, key=cmp_to_key(compare_pai))
                if   len(parse_msg['data']['data']['tiles']) == 13:
                    tehais[self.seat] = my_tehais
                    self.mjai_message.append(
                        {
                            'type': 'start_kyoku',
                            'bakaze': bakaze,
                            'dora_marker': dora_marker,
                            'honba': honba,
                            'kyoku': kyoku,
                            'kyotaku': kyotaku,
                            'oya': oya,
                            'scores': scores,
                            'tehais': tehais
                        }
                    )
                elif len(parse_msg['data']['data']['tiles']) == 14:
                    tehais[self.seat] = my_tehais
                    self.mjai_message.append(
                        {
                            'type': 'start_kyoku',
                            'bakaze': bakaze,
                            'dora_marker': dora_marker,
                            'honba': honba,
                            'kyoku': kyoku,
                            'kyotaku': kyotaku,
                            'oya': oya,
                            'scores': scores,
                            'tehais': tehais
                        }
                    )
                    self.my_tsumohai = MS_TILE_2_MJAI_TILE[parse_msg['data']['data']['tiles'][13]]
                    self.mjai_message.append(
                        {
                            'type': 'tsumo',
                            'actor': self.seat,
                            'pai': MS_TILE_2_MJAI_TILE[parse_msg['data']['data']['tiles'][13]]
                        }
                    )
                else:
                    raise

            if self.accept_reach is not None:
                self.mjai_message.append(self.accept_reach)
                self.accept_reach = None

            # According to mjai.app, in the case of an ankan, the dora event comes first, followed by the tsumo event.
            if 'data' in parse_msg['data']:
                if 'doras' in parse_msg['data']['data']:
                    if len(parse_msg['data']['data']['doras']) > len(self.doras):
                        self.mjai_message.append(
                            {
                                'type': 'dora',
                                'dora_marker': MS_TILE_2_MJAI_TILE[parse_msg['data']['data']['doras'][-1]]
                            }
                        )
                        self.doras = parse_msg['data']['data']['doras']
                
            # tsumo
            if parse_msg['data']['name'] == 'ActionDealTile':
                actor = parse_msg['data']['data']['seat']
                if parse_msg['data']['data']['tile'] == '':
                    pai = '?'
                else:
                    pai = MS_TILE_2_MJAI_TILE[parse_msg['data']['data']['tile']]
                    self.my_tsumohai = pai
                self.mjai_message.append(
                    {
                        'type': 'tsumo',
                        'actor': actor,
                        'pai': pai
                    }
                )
            # dahai
            if parse_msg['data']['name'] == 'ActionDiscardTile':
                actor = parse_msg['data']['data']['seat']
                self.lastDiscard = actor
                pai = MS_TILE_2_MJAI_TILE[parse_msg['data']['data']['tile']]
                tsumogiri = parse_msg['data']['data']['moqie']
                if parse_msg['data']['data']['is_liqi']:
                    if parse_msg['data']['data']['seat'] == self.seat and self.use_internal_bot:
                        pass
                    else:
                        self.mjai_message.append(
                            {
                                'type': 'reach',
                                'actor': actor
                            }
                        )
                self.mjai_message.append(
                    {
                        'type': 'dahai',
                        'actor': actor,
                        'pai': pai,
                        'tsumogiri': tsumogiri
                    }
                )
                if parse_msg['data']['data']['is_liqi']:
                    self.accept_reach = {
                                            'type': 'reach_accepted',
                                            'actor': actor
                                        }
                if actor == self.seat:
                    if self.my_tsumohai != "?":
                        self.my_tehais.append(self.my_tsumohai)
                        self.my_tsumohai = "?"
                    else:
                        self.my_tehais.append("?")
                    if pai in self.my_tehais:
                        self.my_tehais.remove(pai)
                    self.my_tehais = sorted(self.my_tehais, key=cmp_to_key(compare_pai))
            # Reach
            if parse_msg['data']['name'] == 'ActionReach':
                # TODO
                pass
            # ChiPonKan
            if parse_msg['data']['name'] == 'ActionChiPengGang':
                actor = parse_msg['data']['data']['seat']
                target = actor
                consumed = []
                pai = ''
                for idx, seat in enumerate(parse_msg['data']['data']['froms']):
                    if seat != actor:
                        target = seat
                        pai = MS_TILE_2_MJAI_TILE[parse_msg['data']['data']['tiles'][idx]]
                    else:
                        consumed.append(MS_TILE_2_MJAI_TILE[parse_msg['data']['data']['tiles'][idx]])
                assert target != actor
                assert len(consumed) != 0
                assert pai != ''
                match parse_msg['data']['data']['type']:
                    case OperationChiPengGang.Chi:
                        assert len(consumed) == 2
                        self.mjai_message.append(
                            {
                                'type': 'chi',
                                'actor': actor,
                                'target': target,
                                'pai': pai,
                                'consumed': consumed
                            }
                        )
                        pass
                    case OperationChiPengGang.Peng:
                        assert len(consumed) == 2
                        self.mjai_message.append(
                            {
                                'type': 'pon',
                                'actor': actor,
                                'target': target,
                                'pai': pai,
                                'consumed': consumed
                            }
                        )
                    case OperationChiPengGang.Gang:
                        assert len(consumed) == 3
                        self.mjai_message.append(
                            {
                                'type': 'daiminkan',
                                'actor': actor,
                                'target': target,
                                'pai': pai,
                                'consumed': consumed
                            }
                        )
                        pass
                    case _:
                        raise
                if actor == self.seat:
                    for pai in consumed:
                        if pai in self.my_tehais:
                            self.my_tehais.remove(pai)
                        elif "?" in self.my_tehais:
                            self.my_tehais.remove("?")
                        self.my_tehais.append("?")
                    self.my_tehais = sorted(self.my_tehais, key=cmp_to_key(compare_pai))
            # AnkanKakan
            if parse_msg['data']['name'] == 'ActionAnGangAddGang':
                actor = parse_msg['data']['data']['seat']
                match parse_msg['data']['data']['type']:
                    case OperationAnGangAddGang.AnGang:
                        pai = MS_TILE_2_MJAI_TILE[parse_msg['data']['data']['tiles']]
                        consumed = [pai.replace("r", "")]*4
                        if pai[0] == '5' and pai[1] != 'z':
                            consumed[0] += 'r'
                        self.mjai_message.append(
                            {
                                'type': 'ankan',
                                'actor': actor,
                                'consumed': consumed
                            }
                        )
                        if actor == self.seat:
                            if self.my_tsumohai != "?":
                                self.my_tehais.append(self.my_tsumohai)
                                self.my_tsumohai = "?"
                            else:
                                self.my_tehais.append("?")  
                            for pai in consumed:
                                self.my_tehais.remove(pai)
                                self.my_tehais.append("?")
                            self.my_tehais.remove("?")
                            self.my_tehais = sorted(self.my_tehais, key=cmp_to_key(compare_pai))
                    case OperationAnGangAddGang.AddGang:
                        pai = MS_TILE_2_MJAI_TILE[parse_msg['data']['data']['tiles']]
                        consumed = [pai.replace("r", "")] * 3
                        if pai[0] == "5" and not pai.endswith("r"):
                            consumed[0] = consumed[0] + "r"
                        self.mjai_message.append(
                            {
                                'type': 'kakan',
                                'actor': actor,
                                'pai': pai,
                                'consumed': consumed
                            }
                        )
                        if actor == self.seat:
                            if self.my_tsumohai != "?":
                                self.my_tehais.append(self.my_tsumohai)
                                self.my_tsumohai = "?"
                            else:
                                self.my_tehais.append("?")
                            self.my_tehais.remove(pai)
                            self.my_tehais = sorted(self.my_tehais, key=cmp_to_key(compare_pai))
            # baBei
            if parse_msg['data']['name'] == 'ActionBaBei':
                actor = parse_msg['data']['data']['seat']
                self.mjai_message.append(
                    {
                        'type': 'nukidora',
                        'actor': actor,
                        'pai': 'N'
                    }
                )
                if actor == self.seat:
                    if self.my_tsumohai != "?":
                        self.my_tehais.append(self.my_tsumohai)
                        self.my_tsumohai = "?"
                    else:
                        self.my_tehais.append("?")
                    self.my_tehais.remove("N")
                    self.my_tehais = sorted(self.my_tehais, key=cmp_to_key(compare_pai))

            # hora
            if parse_msg['data']['name'] == 'ActionHule':
                self.mjai_message = []
                end_ev = {'type': 'end_kyoku'}
                self.mjai_message.append(end_ev)
                self._emitted_events.append(end_ev)
                self.my_tehais = ["?"]*13
                self.my_tsumohai = "?"
                if self.use_internal_bot:
                    self.react(self.mjai_client)
                else:
                    self.mjai_message = []
                return None
            # notile
            if parse_msg['data']['name'] == 'ActionNoTile':
                self.mjai_message = []
                end_ev = {'type': 'end_kyoku'}
                self.mjai_message.append(end_ev)
                self._emitted_events.append(end_ev)
                self.my_tehais = ["?"]*13
                self.my_tsumohai = "?"
                if self.use_internal_bot:
                    self.react(self.mjai_client)
                else:
                    self.mjai_message = []
                return None
            # ryukyoku
            if parse_msg['data']['name'] == 'ActionLiuJu':
                self.mjai_message = []
                end_ev = {'type': 'end_kyoku'}
                self.mjai_message.append(end_ev)
                self._emitted_events.append(end_ev)
                self.my_tehais = ["?"]*13
                self.my_tsumohai = "?"
                if self.use_internal_bot:
                    self.react(self.mjai_client)
                else:
                    self.mjai_message = []
                return None
            
            if 'data' in parse_msg['data']:
                if 'operation' in parse_msg['data']['data']:
                    self.operation = parse_msg['data']['data']['operation']
                    if self.use_internal_bot:
                        self._emitted_events.extend(self.mjai_message)
                        return self.react(self.mjai_client)
            if not self.use_internal_bot and self.mjai_message:
                self._emitted_events.extend(self.mjai_message)
                self.mjai_message = []
        # end_game
        if parse_msg['method'] == '.lq.NotifyGameEndResult' or parse_msg['method'] == '.lq.NotifyGameTerminate':
            end_game_ev = {'type': 'end_game'}
            self.mjai_message.append(end_game_ev)
            self._emitted_events.append(end_game_ev)
            self.my_tehais = ["?"]*13
            self.my_tsumohai = "?"
            if self.use_internal_bot:
                self.react(self.mjai_client)
                self.mjai_client.restart_bot(self.seat)
            else:
                self.mjai_message = []
            return None
        return None

    def react(self, mjai_client: MjaiPlayerClient, overwrite: str|None=None) -> dict:
        if overwrite is not None:
            # print(f"<- {overwrite}")
            out = mjai_client.react(str(overwrite).replace("\'", "\"").replace("True", "true").replace("False", "false"))
        else:
            # print(f"<- {self.mjai_message}")
            out = mjai_client.react(str(self.mjai_message).replace("\'", "\"").replace("True", "true").replace("False", "false"))
        self.mjai_message = []
        json_out = json.loads(out)
        if json_out["type"] == "reach":
            self.reach = True
            reach = [{
                'type': 'reach',
                'actor': self.seat
            }]
            out = mjai_client.react(str(reach).replace("\'", "\""))
            json_out = json.loads(out)
        return json_out    

def compare_pai(pai1: str, pai2: str):
    # Smallest
    # 1m~4m, 5mr, 5m~9m,
    # 1p~4p, 5pr, 5p~9p,
    # 1s~4s, 5sr, 5s~9s,
    # E, S, W, N, P, F, C, ?
    # Biggest
    pai_order = [
        '1m', '2m', '3m', '4m', '5mr', '5m', '6m', '7m', '8m', '9m',
        '1p', '2p', '3p', '4p', '5pr', '5p', '6p', '7p', '8p', '9p',
        '1s', '2s', '3s', '4s', '5sr', '5s', '6s', '7s', '8s', '9s',
        'E', 'S', 'W', 'N', 'P', 'F', 'C', '?'
    ]
    idx1 = pai_order.index(pai1)
    idx2 = pai_order.index(pai2)
    if idx1 > idx2:
        return 1  
    elif idx1 == idx2:
        return 0
    else:
        return -1
