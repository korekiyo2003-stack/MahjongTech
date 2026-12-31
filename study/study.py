"""消费端的牌谱统计和离线复盘。只读已经结束的对局。

python study.py list | stats | strategy | analyze FILE [--seat N] [--force] | self-test
计算逻辑在 riichi_review.py 和 mortal_local.py（从控制台同步过来，不在这里改），这里只换掉目录和引擎的选择。
"""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import mortal_local  # noqa: E402
import onnx_engine  # noqa: E402
import riichi_review as rr  # noqa: E402

mortal_local.RUNTIME = HERE
rr.REPLAYS_DIR = Path(os.environ["REPLAYS_DIR"])
rr.IMPORT_DIR = rr.REPLAYS_DIR / "imported"
rr.CACHE_DIR = Path(os.environ["STUDY_DATA"])
rr.SUBFOLDER_LABEL = {"": "自动收录", "imported": "导入"}
rr.mortal_ok = lambda: None  # 消费端没有 8790 服务


def engine_id():
    m = onnx_engine.current()
    return m["id"] if m else "none"


def load(model_id):
    if model_id == "none":
        raise RuntimeError("还没有复盘模型。请到「免费模型」下载一个四人麻将的复盘模型。")
    engine = mortal_local.LocalEngine(model_id)
    engine.tag = onnx_engine.current()["title"]
    return engine


rr.review_engine = engine_id
rr.local_engine = load
_list = rr.list_replays


def list_replays():
    """导入目录就在牌谱目录里面，原函数会列两遍，这里去掉重复，并补上自己的座位。"""
    data = _list()
    seen, items = set(), []
    for it in data["items"]:
        if it["path"] in seen:
            continue
        seen.add(it["path"])
        # Keep broken files visible and deletable, even if the header is unreadable.
        items.append(it)
        try:
            with open(it["path"], encoding="utf-8-sig") as f:
                first = json.loads(f.readline())
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(first, dict) or first.get("type") != "start_game":
            continue
        seat, room, names = first.get("seat"), first.get("room"), first.get("names")
        if type(seat) is int and 0 <= seat < 4:
            it["seat"] = seat
        if isinstance(room, str):
            it["room"] = room
        if isinstance(names, list) and len(names) in (3, 4) and all(isinstance(n, str) for n in names):
            it["names"] = names
    m = onnx_engine.current()
    return {**data, "items": items, "engine": m and m["title"]}


rr.list_replays = list_replays
_game = rr.game_stats


def game_stats(evs, seat):
    """自动收录的牌谱记着自己的座位，按它统计；导入的没有，才用界面上选的座位。"""
    mine = next((e.get("seat") for e in evs if e.get("type") == "start_game"), None)
    return _game(evs, mine if mine in (0, 1, 2, 3) else seat)


rr.game_stats = game_stats


def self_test():
    import numpy
    import onnxruntime

    riichi = mortal_local._libriichi()
    state = riichi.state.PlayerState(0)
    state.update(json.dumps({"type": "start_game", "names": ["a", "b", "c", "d"]}))
    print(json.dumps({"ok": True, "numpy": numpy.__version__, "onnxruntime": onnxruntime.__version__}))


if __name__ == "__main__":
    if sys.argv[1:] == ["self-test"]:
        self_test()
    else:
        sys.exit(rr.main())
