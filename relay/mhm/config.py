"""消费端的中继设置：开关由桌面程序写进一个 JSON 文件，改了马上生效，不用重启。

文件内容：{"base": {"hide_male": false, "hide_female": false, "random_star_char": true, "random_all_char": false}}
JSON 也是合法的 YAML，skins.py 里的热更新代码可以直接读。
"""
import json
import os
from dataclasses import dataclass, fields
from pathlib import Path
from types import SimpleNamespace

from .resource import ResourceManager

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("RELAY_DATA") or ROOT / "data")
CONFIG_PATH = DATA / "skin-flags.json"
TABLES = "majsoul_tables.json"


@dataclass
class Base:
    skins: bool = True
    debug: bool = False
    random_star_char: bool = False
    random_all_char: bool = False
    hide_male: bool = False
    hide_female: bool = False
    collect_replays: bool = True
    no_cheering_emotes: bool = True


def _read() -> Base:
    try:
        raw = json.loads(CONFIG_PATH.read_text("utf-8")).get("base") or {}
    except (OSError, ValueError, AttributeError):
        raw = {}
    return Base(**{f.name: bool(raw[f.name]) for f in fields(Base) if f.name in raw})


def load_resource() -> ResourceManager:
    """下载过新的角色与皮肤数据就用新的，读不了时用程序自带的。"""
    for path in (DATA / TABLES, ROOT / TABLES):
        try:
            cached = json.loads(path.read_text("utf-8"))
            if cached["tables"]["item_definition_skin"]:
                return ResourceManager.from_tables(cached["tables"], cached.get("version", "?"), config.base.no_cheering_emotes).build()
        except (OSError, ValueError, KeyError, TypeError):
            continue
    raise SystemExit("角色与皮肤数据损坏，请在「环境检查」里点修复。")


DATA.mkdir(parents=True, exist_ok=True)
config = SimpleNamespace(base=_read())
