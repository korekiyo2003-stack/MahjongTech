from collections import defaultdict
from typing import Literal

from google.protobuf.json_format import MessageToDict
from google.protobuf.message import Message

from .proto import config_pb2, sheets_pb2

SheetNames = Literal[
    "item_definition_loading_image",
    "item_definition_character",
    "item_definition_title",
    "item_definition_skin",
    "item_definition_item",
    "item_definition_view",
    "character_emoji",
    "chest_preview",
]


def _item_chs_name(row: dict) -> str:
    if isinstance(row.get("name"), dict):
        return row["name"].get("chs", "") or ""
    return row.get("name_chs", "") or ""


def _is_deprecated_or_test(row: dict, require_icon: bool = False) -> bool:
    name = _item_chs_name(row)
    if any(k in name for k in ("已过期", "已過期", "测试用", "測試用")):
        return True
    if require_icon and not (row.get("icon") or "").strip():
        return True
    return False


class ResourceManager:
    RENAME_SCROLL = 302013
    VIEW_CATEGORY = 5
    LIMITED_TITLE_CATEGORY = 7
    ILLUSTRATION_CATEGORY = 8

    def __init__(self, lqbin: bytes | None, version: str, no_cheering_emotes: bool) -> None:
        self.no_cheering_emotes = no_cheering_emotes
        self.sheets_table: dict[SheetNames, list] = defaultdict(list)
        self.version = version

        if lqbin is None:
            return

        config_table = config_pb2.ConfigTables()
        config_table.ParseFromString(lqbin)

        for data in config_table.datas:
            klass_words = f"{data.table}_{data.sheet}".split("_")
            klass_key = "_".join(klass_words)

            if klass_key in SheetNames.__args__:
                klass_name = "".join(n.capitalize() for n in klass_words)
                klass: Message = getattr(sheets_pb2, klass_name)

                for buffer in data.data:
                    message: Message = klass()
                    message.ParseFromString(buffer)

                    message_dict = MessageToDict(
                        message,
                        including_default_value_fields=True,
                        preserving_proto_field_name=True,
                    )

                    self.sheets_table[klass_key].append(message_dict)

    @classmethod
    def from_tables(
        cls, tables: dict[str, list], version: str, no_cheering_emotes: bool
    ) -> "ResourceManager":
        instance = cls(None, version, no_cheering_emotes)
        for key, rows in tables.items():
            instance.sheets_table[key] = rows
        return instance

    def build(self):
        self.skin_map = defaultdict(list)
        seen_skins: set[int] = set()
        self.skin_rows: list[int] = []
        for row in self.sheets_table["item_definition_skin"]:
            sid = int(row["id"])
            cid = int(row.get("character_id") or 0)
            self.skin_map[cid].append(sid)
            if sid not in seen_skins:
                seen_skins.add(sid)
                self.skin_rows.append(sid)

        self.extra_emoji_map = defaultdict(list)
        for row in self.sheets_table["character_emoji"]:
            self.extra_emoji_map[int(row["charid"])].append(int(row["sub_id"]))
        if self.no_cheering_emotes:
            exclude = set(range(13, 19))
            for emotes in self.extra_emoji_map.values():
                emotes[:] = sorted(set(emotes) - exclude)
        else:
            for emotes in self.extra_emoji_map.values():
                emotes[:] = sorted(set(emotes))

        self.character_map = {
            int(m["id"]): {
                "charid": int(m["id"]),
                "skin": int(m["init_skin"]),
                "extra_emoji": list(self.extra_emoji_map.get(int(m["id"]), [])),
                "level": 5,
                "exp": 1,
                "is_upgraded": True,
                "rewarded_level": [],
                "views": [],
            }
            for m in self.sheets_table["item_definition_character"]
        }
        self.character_rows = list(self.character_map.values())

        seen_items: set[int] = set()
        self.item_rows: list[int] = []
        blocked_item_ids: set[int] = set()

        def add_item(item_id: int):
            if item_id and item_id not in seen_items and item_id not in blocked_item_ids:
                seen_items.add(item_id)
                self.item_rows.append(item_id)

        add_item(ResourceManager.RENAME_SCROLL)
        for row in self.sheets_table["item_definition_item"]:
            cat = row.get("category")
            item_id = int(row["id"])
            if cat in (
                ResourceManager.VIEW_CATEGORY,
                ResourceManager.LIMITED_TITLE_CATEGORY,
                ResourceManager.ILLUSTRATION_CATEGORY,
            ):
                if _is_deprecated_or_test(row, require_icon=True):
                    blocked_item_ids.add(item_id)
                    continue
                add_item(item_id)
        for row in self.sheets_table["item_definition_loading_image"]:
            for unlock_id in row.get("unlock_items") or []:
                if unlock_id:
                    add_item(int(unlock_id))
        self.bag_rows = [{"item_id": m, "stack": 1} for m in self.item_rows]

        self.chest_map = defaultdict(lambda: defaultdict(list))
        for row in self.sheets_table["chest_preview"]:
            self.chest_map[row["chest_id"]][row["type"]].append(row["item_id"])

        self.title_rows = [
            int(m["id"])
            for m in self.sheets_table["item_definition_title"]
            if not _is_deprecated_or_test(m, require_icon=False)
        ]
        return self
