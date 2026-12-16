import copy
import json
import logging
import os
import random
from pathlib import Path

try:
    from loguru import logger
except ImportError:  # pragma: no cover
    logger = logging.getLogger("mhm.hook.skins")

from mhm.config import CONFIG_PATH, config

# 男性角色兜底名单：缓存表缺 sex 字段时使用（MajsoulData character.json sex==2，2026-12-11）
MALE_FALLBACK = frozenset({
    200011, 200012, 200013, 200014, 200022, 200023, 200025, 200027, 200030, 200031,
    200039, 200045, 200047, 200049, 200050, 200051, 200054, 200056, 200060, 200070,
    200072, 200075, 200078, 200082, 200085, 200090, 200092, 200096, 200097, 20000111,
    20000113, 20000114, 20000115, 20000116, 20000118, 20000122, 20000130,
})
# 可在运行中改的开关：mhmp.yaml / skin-flags.json 修改后下一条相关消息即生效，不必重启中继
LIVE_FLAGS = ("hide_male", "hide_female", "random_star_char", "random_all_char", "collect_replays")
_flags_mtime = 0.0


def sync_live_flags() -> None:
    global _flags_mtime
    try:
        mtime = CONFIG_PATH.stat().st_mtime
    except OSError:
        return
    if mtime == _flags_mtime:
        return
    _flags_mtime = mtime
    try:
        raw_text = CONFIG_PATH.read_text(encoding="utf-8")
        try:
            parsed = json.loads(raw_text) or {}
        except ValueError:
            import yaml

            parsed = yaml.safe_load(raw_text) or {}
        base = parsed.get("base") or {}
    except Exception as e:  # 写到一半读到半个文件时，下次 mtime 变了再读
        logger.warning(f"[Skins] config reload failed ({CONFIG_PATH.name}): {e}")
        _flags_mtime = 0.0
        return
    for key in LIVE_FLAGS:
        if key in base and hasattr(config.base, key) and getattr(config.base, key) != bool(base[key]):
            setattr(config.base, key, bool(base[key]))
            logger.info(f"[Skins] live flag {key}={bool(base[key])}")
from mhm.hook import Hook
from mhm.proto import MsgManager, MsgType, encode_varint_fields
from mhm.resource import ResourceManager


def _notify_account_update(
    mger: MsgManager,
    data: dict,
    *,
    main_character: tuple[int, int] | None = None,
) -> None:
    """Emit .lq.NotifyAccountUpdate, attaching 4.x AccountUpdate.main_character (field 18) when supported."""
    if main_character and main_character[0] > 0 and main_character[1] > 0:
        overrides = {
            ("update",): {
                18: encode_varint_fields({1: int(main_character[0]), 2: int(main_character[1])}),
            }
        }
        try:
            mger.notify(
                method=".lq.NotifyAccountUpdate",
                data=data,
                unknown_overrides=overrides,
            )
            return
        except TypeError:
            pass
    mger.notify(method=".lq.NotifyAccountUpdate", data=data)


class KinHook(Hook):
    def __init__(self, resger: ResourceManager, account_dir: Path | None = None) -> None:  # noqa: C901
        super().__init__()

        self.path = Path(account_dir) if account_dir is not None else (Path(__file__).resolve().parents[2] / "account")
        self.path.mkdir(parents=True, exist_ok=True)
        self.resger = resger
        logger.info(
            f"[Skins] KinHook initialized: skins={len(resger.skin_rows)}, "
            f"characters={len(resger.character_rows)}, titles={len(resger.title_rows)}, "
            f"account_dir={self.path}"
        )

        self.mapSkin: dict[int, Skin] = {}
        self.mapGame: dict[str, dict] = {}
        self.gamePick: dict[str, tuple[dict, int]] = {}

        sexes = {
            int(r.get("id") or 0): int(r.get("sex") or 0)
            for r in resger.sheets_table.get("item_definition_character", [])
        }
        self.male_chars = frozenset(c for c, x in sexes.items() if x == 2) or MALE_FALLBACK
        self.female_chars = frozenset(c for c in sexes if c) - self.male_chars
        self.skin_to_char: dict[int, int] = {
            int(r.get("id") or 0): int(r.get("character_id") or 0)
            for r in resger.sheets_table.get("item_definition_skin", [])
            if int(r.get("id") or 0) and int(r.get("character_id") or 0)
        }
        self.male_skins = frozenset(
            sid for sid, cid in self.skin_to_char.items() if cid in self.male_chars
        )
        self.female_skins = frozenset(
            sid for sid, cid in self.skin_to_char.items() if cid in self.female_chars
        )
        logger.info(
            f"[Skins] gender filter ready: male_chars={len(self.male_chars)}, "
            f"female_chars={len(self.female_chars)}, male_skins={len(self.male_skins)}"
        )

        # Response

        @self.bind(MsgType.Res, ".lq.Lobby.login")
        @self.bind(MsgType.Res, ".lq.Lobby.emailLogin")
        @self.bind(MsgType.Res, ".lq.Lobby.oauth2Login")  # login
        @self.bind(MsgType.Res, ".lq.Lobby.fastLogin")
        def _(mger: MsgManager):
            account = mger.data.get("account")
            if not isinstance(account, dict):
                return
            skin = Skin(self.path, mger, resger, member_id=mger.member, account=account)
            self.mapSkin[mger.member] = skin
            exclude = () if skin.loading_image else ("loading_image",)
            skin.update_player(account, *exclude, force_account_fields=True)
            mger.amend()
            logger.info(
                f"[Skins] Login skin profile applied: member={mger.member}, "
                f"main_char={skin.main_character_id}, avatar={skin.avatar_id}, title={skin.title}"
            )

        @self.bind(MsgType.Res, ".lq.Lobby.joinRoom")
        @self.bind(MsgType.Res, ".lq.Lobby.fetchRoom")
        @self.bind(MsgType.Res, ".lq.Lobby.createRoom")  # room
        def _(mger: MsgManager):
            # 在加入、获取、创建房间时强制注入己方头衔、立绘、角色与装扮，防止回到原皮
            room = mger.data.get("room")
            if not isinstance(room, dict):
                return True
            changed = False
            for person in room.get("persons") or []:
                if isinstance(person, dict) and (mSkin := self._ensure_skin_for_member(person.get("account_id"))):
                    mSkin.update_player(person, "loading_image", force_player_view=True)
                    changed = True
            if changed:
                mger.amend()

        @self.bind(MsgType.Res, ".lq.Lobby.fetchInfo")
        def _(mger: MsgManager):
            # 替换信息（按 item_id 去重合并背包，避免重复条目）
            if mSkin := self._ensure_skin_for_member(mger.member):
                bag_info = mger.data.get("bag_info") or {}
                bag = bag_info.get("bag") or {}
                if isinstance(bag.get("items"), list):
                    bag_items = bag["items"]
                    existing_ids = {item["item_id"] for item in bag_items}
                    bag_items.extend(
                        row for row in resger.bag_rows if row["item_id"] not in existing_ids
                    )
                if isinstance(mger.data.get("title_list"), dict):
                    mger.data["title_list"]["title_list"] = resger.title_rows
                mger.data["all_common_views"] = copy.deepcopy(mSkin.commonviews)
                mger.data["character_info"] = copy.deepcopy(self.charinfo_view(mSkin))
                mger.amend()
                logger.info(
                    f"[Skins] fetchInfo patched for member={mger.member}: "
                    f"chars={len(mSkin.characterinfo.get('characters', []))}, "
                    f"skins={len(mSkin.characterinfo.get('skins', []))}"
                )

        @self.bind(MsgType.Res, ".lq.Lobby.fetchBagInfo")
        def _(mger: MsgManager):
            # 添加物品（按 item_id 去重合并）
            if self._ensure_skin_for_member(mger.member):
                bag_items = mger.data["bag"]["items"]
                existing_ids = {item["item_id"] for item in bag_items}
                bag_items.extend(
                    row for row in resger.bag_rows if row["item_id"] not in existing_ids
                )
                mger.amend()

        @self.bind(MsgType.Res, ".lq.Lobby.fetchTitleList")
        def _(mger: MsgManager):
            # 添加头衔
            if self._ensure_skin_for_member(mger.member):
                mger.data["title_list"] = resger.title_rows
                mger.amend()

        @self.bind(MsgType.Res, ".lq.Lobby.fetchAllCommonViews")
        def _(mger: MsgManager):
            # 装扮本地数据替换
            if mSkin := self._ensure_skin_for_member(mger.member):
                mger.data = copy.deepcopy(mSkin.commonviews)
                mger.amend()

        @self.bind(MsgType.Res, ".lq.Lobby.fetchCharacterInfo")
        def _(mger: MsgManager):
            # 全角色数据替换
            if mSkin := self._ensure_skin_for_member(mger.member):
                mger.data = copy.deepcopy(self.charinfo_view(mSkin))
                mger.amend()

        @self.bind(MsgType.Res, ".lq.Lobby.fetchAccountInfo")
        def _(mger: MsgManager):
            # 个人主页/状态面板：强制同步本地角色立绘(含动态皮肤)、头像框、头衔与房间展示，不上传服务器
            acc = mger.data.get("account")
            if not isinstance(acc, dict):
                return
            acc_id = acc.get("account_id") or mger.member
            if mSkin := self._ensure_skin_for_member(acc_id, acc):
                exclude = () if mSkin.loading_image else ("loading_image",)
                mSkin.update_player(acc, *exclude, force_account_fields=True)
                room = mger.data.get("room")
                if isinstance(room, dict) and isinstance(room.get("persons"), list):
                    for person in room["persons"]:
                        if pSkin := self._ensure_skin_for_member(person.get("account_id")):
                            pSkin.update_player(person, "loading_image", force_player_view=True)
                mger.amend()
                logger.info(
                    f"[Skins] Profile accountInfo patched locally: member={acc_id}, "
                    f"avatar_id={acc.get('avatar_id')}, frame={acc.get('avatar_frame')}, title={acc.get('title')}"
                )

        @self.bind(MsgType.Res, ".lq.Lobby.fetchAccountCharacterInfo")
        def _(mger: MsgManager):
            if mSkin := self._ensure_skin_for_member(mger.member):
                mger.data["unlock_list"] = [
                    int(c["charid"])
                    for c in self.charinfo_view(mSkin).get("characters", [])
                    if c.get("charid") is not None
                ]
                mger.amend()

        @self.bind(MsgType.Res, ".lq.Lobby.fetchMultiAccountBrief")
        def _(mger: MsgManager):
            players = mger.data.get("players")
            if not isinstance(players, list):
                return
            changed = False
            for player in players:
                if isinstance(player, dict) and (pSkin := self._ensure_skin_for_member(player.get("account_id"))):
                    pSkin.update_player(player, "loading_image", force_account_fields=True)
                    changed = True
            if changed:
                mger.amend()

        @self.bind(MsgType.Res, ".lq.Lobby.fetchCommonViews")
        def _(mger: MsgManager):
            if mSkin := self._ensure_skin_for_member(mger.member):
                mger.data["views"] = copy.deepcopy(mSkin.slots)
                mger.amend()

        @self.bind(MsgType.Res, ".lq.Lobby.fetchCommonView")
        def _(mger: MsgManager):
            # ResCommonView.slots 使用嵌套 Slot{slot, value}，不能直接塞 ViewSlot{slot, item_id, ...}
            if mSkin := self._ensure_skin_for_member(mger.member):
                mger.data["slots"] = [
                    {"slot": int(s["slot"]), "value": int(s["item_id"])}
                    for s in mSkin.views
                    if int(s.get("item_id") or 0) > 0
                ]
                mger.amend()

        @self.bind(MsgType.Res, ".lq.FastTest.authGame")
        def _(mger: MsgManager):
            # 进入对局时
            sync_live_flags()
            if mSkin := self._ensure_skin_for_member(mger.member):
                if "seat_list" not in mger.data or "players" not in mger.data:
                    return
                mSkin.seat_list = mger.data["seat_list"]
                if mger.member in mSkin.seat_list:
                    mSkin.local_seat = mSkin.seat_list.index(mger.member)

                guuid = mSkin.game_uuid or ""
                if guuid and (mGame := self.mapGame.get(guuid)):
                    mger.data["players"] = mGame
                else:
                    exclude = (
                        self.male_chars
                        if config.base.hide_male
                        else (self.female_chars if config.base.hide_female else frozenset())
                    )
                    for player in mger.data["players"]:
                        if pSkin := self._ensure_skin_for_member(player.get("account_id")):
                            # 替换对局头像，角色、头衔
                            pSkin.update_player(player, force_player_view=True)
                            if config.base.random_star_char and pSkin is mSkin:
                                nChar, nSkin = mSkin.random_star_character_and_skin(exclude)
                                player["character"], player["avatar_id"] = dict(nChar), nSkin
                                if guuid:
                                    self.gamePick[guuid] = (dict(nChar), nSkin)
                                logger.info(f"[Skins] random star pick: char={nChar.get('charid')}, skin={nSkin}")
                        else:
                            # 其他玩家报菜名，对机器人无效
                            if isinstance(player.get("character"), dict):
                                player["character"].update(
                                    {"level": 5, "exp": 1, "is_upgraded": True}
                                )
                    if guuid:
                        if len(self.mapGame) >= 32:
                            self.mapGame.pop(next(iter(self.mapGame)), None)
                        if len(self.gamePick) >= 32:
                            self.gamePick.pop(next(iter(self.gamePick)), None)
                        self.mapGame[guuid] = mger.data["players"]
                mger.amend()
                logger.info(
                    f"[Skins] authGame skins applied: member={mger.member}, "
                    f"game_uuid={guuid}, players={len(mger.data.get('players', []))}, "
                    f"main_char={mSkin.main_character_id}, avatar={mSkin.avatar_id}, "
                    f"random_star_char={bool(config.base.random_star_char)}"
                )

        @self.bind(MsgType.Res, ".lq.FastTest.syncGame")
        def _(mger: MsgManager):
            if mSkin := self._ensure_skin_for_member(mger.member):
                snap = (mger.data.get("game_restore") or {}).get("snapshot") or {}
                players = snap.get("players")
                if isinstance(players, list) and players:
                    seat_list = [p.get("account_id", 0) for p in players]
                    mSkin.seat_list = seat_list
                    if mger.member in seat_list:
                        mSkin.local_seat = seat_list.index(mger.member)
                    pick = self.gamePick.get(mSkin.game_uuid or "")
                    for p in players:
                        if pSkin := self._ensure_skin_for_member(p.get("account_id")):
                            pSkin.update_player(p, force_player_view=True)
                            if pick and pSkin is mSkin:
                                p["character"], p["avatar_id"] = pick
                    mger.amend()

        # Request

        @self.bind(MsgType.Req, ".lq.FastTest.authGame")
        def _(mger: MsgManager):
            # 记录当前对局 UUID
            if mSkin := self._ensure_skin_for_member(mger.member):
                mSkin.game_uuid = mger.data["game_uuid"]

        @self.bind(MsgType.Req, ".lq.FastTest.broadcastInGame")
        def _(mger: MsgManager):
            # 本地自娱自乐表情/广播：所有表情均仅向自己客户端回放 NotifyGameBroadcast，绝不上传服务器
            raw_content = str(mger.data.get("content") or "{}")
            try:
                content_obj = json.loads(raw_content)
            except Exception:
                content_obj = None
            mSkin = self._ensure_skin_for_member(mger.member)
            if not mSkin:
                return
            # 拦截全部表情(含0~8默认及9+扩展/角色专属)与快捷广播，禁止上传服务器
            is_local_broadcast = isinstance(content_obj, dict) or raw_content.strip().startswith("{")
            if is_local_broadcast:
                seat = (
                    mSkin.seat_list.index(mger.member)
                    if (isinstance(mSkin.seat_list, list) and mger.member in mSkin.seat_list)
                    else int(getattr(mSkin, "local_seat", 0) or 0)
                )
                mger.notify(
                    method=".lq.NotifyGameBroadcast",
                    data={"seat": seat, "content": raw_content},
                )
                mger.respond()
                logger.info(
                    f"[Skins] Local-only broadcastInGame (dropped upstream): member={mger.member}, seat={seat}, content={raw_content[:80]}"
                )

        @self.bind(MsgType.Req, ".lq.Lobby.changeMainCharacter")
        def _(mger: MsgManager):
            # 与原版 MHM 保持一致：修改主角色仅本地落盘并直接返回 ResCommon，不额外注入 NotifyAccountUpdate
            # （额外提前推送 NotifyAccountUpdate 会导致客户端大厅角色立绘与主页语音播报错位）
            char_id = int(mger.data.get("character_id") or 0)
            if mSkin := self._ensure_skin_for_member(mger.member):
                if char_id:
                    mSkin.main_character_id = char_id
                    character = self._ensure_character_entry(mSkin, char_id)
                    if isinstance(character, dict):
                        character["level"] = 5
                        character["is_upgraded"] = True
                    mSkin.save()
            mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.changeCharacterSkin")
        def _(mger: MsgManager):
            # 修改角色皮肤时本地即时同步并推送动态立绘状态，绝不上传服务器（避免未拥有角色触发 2201）
            char_id = int(mger.data.get("character_id") or 0)
            req_skin = int(mger.data.get("skin") or 0)
            if mSkin := self._ensure_skin_for_member(mger.member):
                if char_id:
                    character = self._ensure_character_entry(mSkin, char_id, req_skin or None)
                    if isinstance(character, dict):
                        if req_skin:
                            character["skin"] = req_skin
                            if req_skin not in mSkin.characterinfo.setdefault("skins", []):
                                mSkin.characterinfo["skins"].append(req_skin)
                        character["level"] = 5
                        character["is_upgraded"] = True
                        mSkin.save()
                        mc_sync = (
                            (char_id, int(character.get("skin") or req_skin or 0))
                            if int(char_id) == int(mSkin.main_character_id)
                            else None
                        )
                        _notify_account_update(
                            mger,
                            {"update": {"character": {"characters": [character]}}},
                            main_character=mc_sync,
                        )
            mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.changeCharacterView")
        def _(mger: MsgManager):
            # 角色专属装扮/特效槽位本地保存并刷新，绝不上传服务器（避免 2201）；item_id<=0 表示卸下该槽位
            if mSkin := self._ensure_skin_for_member(mger.member):
                char_id = int(mger.data.get("character_id") or 0)
                slot_id = int(mger.data.get("slot") or 0)
                item_id = int(mger.data.get("item_id") or 0)
                character = self._ensure_character_entry(mSkin, char_id) if char_id else None
                if isinstance(character, dict):
                    views = list(character.get("views") or [])
                    if item_id <= 0:
                        views = [entry for entry in views if int(entry.get("slot", -1)) != slot_id]
                    else:
                        updated = False
                        for entry in views:
                            if int(entry.get("slot", -1)) == slot_id:
                                entry["item_id"] = item_id
                                entry["type"] = 0
                                entry["item_id_list"] = []
                                updated = True
                                break
                        if not updated:
                            views.append({"slot": slot_id, "item_id": item_id, "type": 0, "item_id_list": []})
                    character["views"] = views
                    character["level"] = 5
                    character["is_upgraded"] = True
                    mSkin.save()
                    _notify_account_update(
                        mger,
                        {"update": {"character": {"characters": [character]}}},
                    )
            mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.changeCommonView")
        def _(mger: MsgManager):
            # 装扮单项槽位切换本地保存，不上传服务器；value==0 表示卸下该槽位装扮
            if mSkin := self._ensure_skin_for_member(mger.member):
                slot_id = int(mger.data.get("slot") or 0)
                value = int(mger.data.get("value") or 0)
                preset = mSkin._preset(mSkin.use)
                slots = preset.setdefault("values", [])
                if value <= 0:
                    preset["values"] = [
                        entry for entry in slots if int(entry.get("slot", -1)) != slot_id
                    ]
                else:
                    updated = False
                    for entry in slots:
                        if int(entry.get("slot", -1)) == slot_id:
                            entry["item_id"] = value
                            entry["type"] = 0
                            entry["item_id_list"] = []
                            updated = True
                            break
                    if not updated:
                        slots.append({"slot": slot_id, "item_id": value, "type": 0, "item_id_list": []})
                mSkin.save()
                mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.changeAvatar")
        def _(mger: MsgManager):
            # 通过头像入口切换皮肤时本地保存，绝不上传服务器
            avatar_id = int(mger.data.get("avatar_id") or 0)
            if avatar_id and (mSkin := self._ensure_skin_for_member(mger.member)):
                char_id = self.skin_to_char.get(avatar_id) or mSkin.main_character_id
                if char_id:
                    mSkin.main_character_id = char_id
                    character = self._ensure_character_entry(mSkin, char_id, avatar_id)
                    if isinstance(character, dict):
                        character["skin"] = avatar_id
                        if avatar_id not in mSkin.characterinfo.setdefault("skins", []):
                            mSkin.characterinfo["skins"].append(avatar_id)
                        character["level"] = 5
                        character["is_upgraded"] = True
                        mSkin.save()
                        _notify_account_update(
                            mger,
                            {"update": {"character": {"characters": [character]}}},
                            main_character=(int(char_id), int(avatar_id)),
                        )
            mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.updateCharacterSort")
        def _(mger: MsgManager):
            # 修改星标角色时
            if mSkin := self._ensure_skin_for_member(mger.member):
                mSkin.characterinfo["character_sort"] = mger.data["sort"]
                mSkin.save()
                mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.useTitle")
        def _(mger: MsgManager):
            # 选择头衔时
            if mSkin := self._ensure_skin_for_member(mger.member):
                mSkin.title = mger.data["title"]
                mSkin.save()
                mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.modifyNickname")
        def _(mger: MsgManager):
            # 修改昵称时
            if mSkin := self._ensure_skin_for_member(mger.member):
                mSkin.nickname = mger.data["nickname"]
                mSkin.save()
                mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.setLoadingImage")
        def _(mger: MsgManager):
            # 选择加载图时
            if mSkin := self._ensure_skin_for_member(mger.member):
                mSkin.loading_image = mger.data["images"]
                mSkin.save()
                mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.useCommonView")
        def _(mger: MsgManager):
            # 选择装扮预设时安全校验下标范围
            if mSkin := self._ensure_skin_for_member(mger.member):
                idx = max(0, int(mger.data.get("index") or 0))
                mSkin._preset(idx)
                mSkin.use = idx
                mSkin.save()
                mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.saveCommonViews")
        def _(mger: MsgManager):
            # 修改装扮时（桌布、背景、牌背、牌面、BGM、头像框等）安全写入并同步启用槽位
            if mSkin := self._ensure_skin_for_member(mger.member):
                sIndex = max(0, int(mger.data.get("save_index") or 0))
                preset = mSkin._preset(sIndex)
                raw_views = mger.data.get("views")
                preset["values"] = copy.deepcopy(raw_views) if isinstance(raw_views, list) else []
                if mger.data.get("is_use"):
                    mSkin.use = sIndex
                mSkin.save()
                mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.setHiddenCharacter")
        def _(mger: MsgManager):
            # 隐藏角色时
            if mSkin := self._ensure_skin_for_member(mger.member):
                mSkin.characterinfo["hidden_characters"] = mger.data["chara_list"]
                mSkin.save()
                mger.respond({"hidden_characters": mger.data["chara_list"]})

        @self.bind(MsgType.Req, ".lq.Lobby.addFinishedEnding")
        def _(mger: MsgManager):
            # 屏蔽传记完成请求
            if self._ensure_skin_for_member(mger.member):
                mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.receiveEndingReward")
        def _(mger: MsgManager):
            # 屏蔽传记奖励请求
            if self._ensure_skin_for_member(mger.member):
                mger.respond()

        @self.bind(MsgType.Req, ".lq.Lobby.receiveCharacterRewards")
        def _(mger: MsgManager):
            # 屏蔽角色奖励请求
            if self._ensure_skin_for_member(mger.member):
                mger.respond()

        # Notify

        @self.bind(MsgType.Notify, ".lq.NotifyRoomPlayerUpdate")
        def _(mger: MsgManager):
            # 房间中添加、更新、进出玩家时，同时修补 player_list 与 update_list，防止服务器原皮覆盖
            changed = False
            for key in ("player_list", "update_list"):
                for player in mger.data.get(key) or []:
                    if isinstance(player, dict) and (mSkin := self._ensure_skin_for_member(player.get("account_id"))):
                        mSkin.update_player(player, "loading_image", force_account_fields=True)
                        changed = True
            if changed:
                mger.amend()

        @self.bind(MsgType.Notify, ".lq.NotifyAccountUpdate")
        def _(mger: MsgManager):
            # 防止服务器推送的原始未契约/默认角色数据及 4.x main_character(field 18) 覆盖本地皮肤、主页特效与语音
            update = mger.data.get("update")
            if not isinstance(update, dict):
                return
            mSkin = self._ensure_skin_for_member(mger.member)
            if not mSkin:
                return
            changed = False
            char_upd = update.get("character")
            if isinstance(char_upd, dict):
                chars = char_upd.get("characters")
                if isinstance(chars, list) and chars:
                    patched = []
                    for ch in chars:
                        cid = ch.get("charid") if isinstance(ch, dict) else None
                        local_ch = mSkin.character_of(cid) if cid is not None else None
                        patched.append(dict(local_ch) if isinstance(local_ch, dict) else ch)
                    char_upd["characters"] = patched
                    changed = True
                if isinstance(char_upd.get("skins"), list) and char_upd["skins"]:
                    char_upd["skins"] = list(self.charinfo_view(mSkin).get("skins", []))
                    changed = True
            # Majsoul 4.x AccountUpdate.main_character (field 18): {1: character_id, 2: skin_id}
            msg_obj = getattr(mger, "m", None)
            if msg_obj is not None and hasattr(msg_obj, "get_unknown_field"):
                raw_mc = msg_obj.get_unknown_field(("update",), 18)
                if raw_mc is not None:
                    msg_obj.set_unknown_field(
                        ("update",),
                        18,
                        encode_varint_fields({1: int(mSkin.main_character_id), 2: int(mSkin.avatar_id)}),
                    )
                    changed = True
                    logger.info(
                        f"[Skins] NotifyAccountUpdate main_character overridden locally: "
                        f"member={mger.member}, char={mSkin.main_character_id}, skin={mSkin.avatar_id}"
                    )
            if changed:
                mger.amend()

        @self.bind(MsgType.Notify, ".lq.NotifyGameFinishReward")
        @self.bind(MsgType.Notify, ".lq.NotifyGameFinishRewardV2")
        def _(mger: MsgManager):
            # 终局结算时，不播放羁绊动画
            if self._ensure_skin_for_member(mger.member):
                mger.data["main_character"] = {"exp": 1, "add": 0, "level": 5}
                mger.amend()


    def charinfo_view(self, mSkin: "Skin") -> dict:
        """hide_male 或 hide_female 打开时返回去掉那些角色和皮肤的副本；存档本身不改，主角色保留。"""
        sync_live_flags()
        info = mSkin.characterinfo
        if config.base.hide_male:
            gone, gone_skins = self.male_chars, self.male_skins
        elif config.base.hide_female:
            gone = self.female_chars
            gone_skins = frozenset(int(s) for c in gone for s in self.resger.skin_map.get(c) or ())
        else:
            return info
        main = int(info.get("main_character_id") or 0)
        main_skin = int((mSkin.character or {}).get("skin") or 0)
        view = dict(info)
        view["characters"] = [
            c for c in info.get("characters", [])
            if int(c.get("charid") or 0) == main or int(c.get("charid") or 0) not in gone
        ]
        view["skins"] = [s for s in info.get("skins", []) if s == main_skin or int(s) not in gone_skins]
        view["character_sort"] = [c for c in info.get("character_sort", []) if int(c) not in gone]
        return view

    def _ensure_character_entry(
        self, mSkin: "Skin", char_id: int, skin_id: int | None = None
    ) -> dict | None:
        character = mSkin.character_of(char_id)
        if isinstance(character, dict):
            return character
        init_skin = skin_id or 0
        if not init_skin:
            skins = self.resger.skin_map.get(char_id) or []
            init_skin = int(skins[0]) if skins else 0
        entry = {
            "charid": int(char_id),
            "level": 5,
            "exp": 0,
            "skin": int(init_skin),
            "is_upgraded": True,
            "extra_emoji": self.resger.extra_emoji_map.get(int(char_id), []),
            "views": [],
            "rewarded_level": [1, 2, 3, 4, 5],
        }
        mSkin.characterinfo.setdefault("characters", []).append(entry)
        return entry

    def _ensure_skin_for_member(
        self, member_id: int | None, account: dict | None = None
    ) -> "Skin | None":
        if not member_id:
            if len(self.mapSkin) == 1:
                return next(iter(self.mapSkin.values()))
            if self.mapSkin:
                return list(self.mapSkin.values())[-1]
            candidates = sorted(
                (p for p in self.path.glob("*.json") if p.stem.isdigit()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if candidates:
                member_id = int(candidates[0].stem)
            else:
                return None
        mid = int(member_id)
        if mid in self.mapSkin:
            return self.mapSkin[mid]
        acc_file = self.path / f"{mid}.json"
        if acc_file.exists():
            skin = Skin(self.path, None, self.resger, member_id=mid, account=account)
            self.mapSkin[mid] = skin
            return skin
        return None


class Skin:
    @property
    def use(self) -> int:
        return self.commonviews["use"]

    @use.setter
    def use(self, value: int):
        self.commonviews["use"] = value

    @property
    def main_character_id(self) -> int:
        return self.characterinfo["main_character_id"]

    @main_character_id.setter
    def main_character_id(self, value: int):
        self.characterinfo["main_character_id"] = value

    def _preset(self, index: int) -> dict:
        if not isinstance(self.commonviews, dict):
            self.commonviews = {"views": [{"values": [], "index": i} for i in range(10)], "use": 0}
        views = self.commonviews.setdefault("views", [])
        idx = max(0, int(index))
        while len(views) <= idx:
            views.append({"values": [], "index": len(views)})
        if not isinstance(views[idx], dict):
            views[idx] = {"values": [], "index": idx}
        views[idx].setdefault("index", idx)
        views[idx].setdefault("values", [])
        return views[idx]

    @property
    def slots(self) -> list[dict]:
        return self._preset(self.use).get("values", [])

    @property
    def views(self) -> list[dict]:
        resolved: list[dict] = []
        for slot in self.slots:
            if not isinstance(slot, dict):
                continue
            pool = [int(i) for i in (slot.get("item_id_list") or []) if int(i or 0) > 0]
            if slot.get("type") and pool:
                chosen = random.choice(pool)
            else:
                chosen = int(slot.get("item_id") or 0)
            if chosen <= 0:
                continue
            resolved.append(
                {
                    "type": 0,
                    "slot": int(slot.get("slot") or 0),
                    "item_id_list": [],
                    "item_id": chosen,
                }
            )
        return resolved

    @property
    def avatar_frame(self) -> int:
        for slot in self.views:
            if int(slot.get("slot", -1)) == 5:
                return int(slot.get("item_id") or 0)
        return 0

    @property
    def character(self) -> dict:
        found = self.character_of(self.main_character_id)
        if found is not None:
            return found
        chars = self.characterinfo.get("characters") or []
        return chars[0] if chars else {"charid": 200001, "skin": 400101, "level": 5, "exp": 1, "is_upgraded": True}

    def random_star_character_and_skin(self, exclude: frozenset = frozenset()) -> tuple[dict, int]:
        """从星标角色里随机抽一个（跳过 exclude，如男性角色）；random_all_char 打开时从全部角色里抽。没有可抽的就用主角色。"""
        if config.base.random_all_char:
            everyone = self.characterinfo.get("characters") or []
        else:
            everyone = [self.character_of(i) for i in self.characterinfo.get("character_sort") or []]
        pool = [
            c for c in everyone
            if c is not None and int(c.get("charid") or 0) not in exclude
        ]
        character = dict(random.choice(pool) if pool else self.character)
        return character, character.get("skin")

    @property
    def avatar_id(self) -> int:
        return self.character["skin"]

    def __init__(
        self,
        root: Path,
        mger: MsgManager | None,
        resger: ResourceManager,
        *,
        member_id: int | None = None,
        account: dict | None = None,
    ) -> None:
        eff_member = member_id if member_id is not None else (mger.member if mger else 0)
        self.path = root / f"{eff_member}.json"

        # base attributes
        self.keys = ["title", "nickname", "loading_image"]
        self.title: int = 0
        self.nickname: str = ""
        self.loading_image: list = []

        # temp attributes
        self.seat_list: list | None = None
        self.local_seat: int = 0
        self.game_uuid: str | None = None

        init_account = account if isinstance(account, dict) else (mger.data.get("account") if mger else None)
        if isinstance(init_account, dict):
            self.update_self(init_account)

        if os.path.exists(self.path):
            self.load(resger)
        else:
            self.init(resger)

    def character_of(self, charid: int) -> dict | None:
        for character in self.characterinfo["characters"]:
            if int(charid) == int(character.get("charid", -1)):
                return character
        return None

    def update_self(self, player: dict):
        for key in player:
            if key in self.keys:
                setattr(self, key, player[key])

    def effective_views_for(self, character: dict | None = None) -> list[dict]:
        """合并全局装扮预设与当前角色专属装扮槽位（角色槽位优先生效）。"""
        merged: dict[int, dict] = {}
        for slot in self.views:
            merged[int(slot["slot"])] = dict(slot)
        ch = character if isinstance(character, dict) else self.character
        for cv in (ch or {}).get("views") or []:
            if not isinstance(cv, dict):
                continue
            item_id = int(cv.get("item_id") or 0)
            if item_id <= 0:
                continue
            slot_id = int(cv.get("slot") or 0)
            merged[slot_id] = {
                "type": 0,
                "slot": slot_id,
                "item_id_list": [],
                "item_id": item_id,
            }
        return [merged[k] for k in sorted(merged)]

    def update_player(
        self,
        player: dict,
        *exclude: str,
        force_account_fields: bool = False,
        force_player_view: bool = False,
    ):
        for key in list(player.keys()):
            if key not in exclude and hasattr(self, key):
                val = getattr(self, key)
                if key == "nickname" and not val:
                    continue
                if key == "character" and isinstance(val, dict):
                    val = dict(val)
                player[key] = val
        if force_account_fields or force_player_view:
            for key in ("title", "nickname", "avatar_id", "avatar_frame"):
                if key not in exclude and hasattr(self, key):
                    val = getattr(self, key)
                    if key == "nickname" and not val:
                        continue
                    if val is not None:
                        player[key] = val
        if force_player_view:
            if "character" not in exclude and self.character is not None:
                player["character"] = dict(self.character)
            if "views" not in exclude:
                player["views"] = self.effective_views_for(self.character)

    def save(self):
        with open(self.path, "w", encoding="utf-8") as f:
            data = {
                "base": {k: getattr(self, k) for k in self.keys},
                "commonviews": self.commonviews,
                "characterinfo": self.characterinfo,
            }

            json.dump(data, f, ensure_ascii=False)

    def load(self, resger: ResourceManager):
        with open(self.path, encoding="utf-8") as f:
            data: dict = json.load(f)

            base = data.get("base", data.get("account"))
            self.commonviews = data.get("commonviews")
            self.characterinfo = data.get("characterinfo", data.get("characters"))

            for key in self.keys:
                setattr(self, key, base[key])

            self.update_characterinfo(resger)
            self.clean_commonviews(resger)
            self.save()

    def clean_commonviews(self, resger: ResourceManager):
        """移除装扮预设中残留的已过期/无图标废弃道具 ID。"""
        valid_items = set(resger.item_rows)
        for view in (self.commonviews or {}).get("views", []):
            cleaned = []
            for slot in view.get("values", []):
                if slot.get("type"):
                    ids = [i for i in slot.get("item_id_list", []) if i in valid_items]
                    if ids:
                        slot["item_id_list"] = ids
                        cleaned.append(slot)
                else:
                    if slot.get("item_id") in valid_items:
                        cleaned.append(slot)
            view["values"] = cleaned

    def init(self, resger: ResourceManager):
        # commonviews
        self.commonviews = {
            "views": [{"values": [], "index": i} for i in range(0, 10)],
            "use": 0,
        }

        # characterinfo
        self.characterinfo = {
            "characters": resger.character_rows,
            "skins": resger.skin_rows,
            "main_character_id": 200001,
            "send_gift_limit": 2,
            "character_sort": [],
            "finished_endings": [],
            "hidden_characters": [],
            "rewarded_endings": [],
            "send_gift_count": 0,
        }

        # save
        self.save()

    def update_characterinfo(self, resger: ResourceManager):
        characters: list[dict] = self.characterinfo["characters"]

        now_charid_set = {m["charid"] for m in characters}
        res_charid_set = {m["charid"] for m in resger.character_rows}

        if remove_chars := set(now_charid_set - res_charid_set):
            characters[:] = [m for m in characters if m["charid"] not in remove_chars]

        for m in characters:
            m["extra_emoji"] = resger.extra_emoji_map.get(m["charid"], [])
            m["level"] = 5
            m["exp"] = max(1, int(m.get("exp") or 1))
            m["is_upgraded"] = True
            if isinstance(m.get("views"), list) and m["views"]:
                valid_items = set(resger.item_rows)
                m["views"] = [v for v in m["views"] if int(v.get("item_id") or 0) in valid_items]

        if extend_chars := sorted(res_charid_set - now_charid_set):
            characters.extend([resger.character_map[c] for c in extend_chars])

        self.characterinfo["skins"] = resger.skin_rows