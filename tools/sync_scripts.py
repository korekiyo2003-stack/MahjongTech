"""从你自己的脚本仓库把皮肤部分和离线复盘同步到消费端。

用法：python tools/sync_scripts.py <皮肤仓库目录> [包含 riichi-app 和 RIICHI-MODELS 的目录]
只复制下面列出的文件。遥测、自动执行、模型接入和你的账号存档都不在清单里，也不会被带进来。
消费端自己的部分（relay/relay.py、relay/records.py、relay/mhm/config.py、study/study.py、study/onnx_engine.py）不会被覆盖。同步后重新运行 desktop/build.ps1。
"""
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = Path(sys.argv[1]).resolve() if len(sys.argv)>1 else None
WORK = Path(sys.argv[2]).resolve() if len(sys.argv)>2 else ROOT.parent
FILES = {
    "core/mhm/__init__.py": "mhm/__init__.py",
    "core/mhm/addons.py": "mhm/addons.py",
    "core/mhm/resource.py": "mhm/resource.py",
    "core/mhm/hook/__init__.py": "mhm/hook/__init__.py",
    "core/mhm/hook/skins.py": "mhm/hook/skins.py",
    "core/mhm/proto/__init__.py": "mhm/proto/__init__.py",
    "core/mhm/proto/config_pb2.py": "mhm/proto/config_pb2.py",
    "core/mhm/proto/liqi_pb2.py": "mhm/proto/liqi_pb2.py",
    "core/mhm/proto/sheets_pb2.py": "mhm/proto/sheets_pb2.py",
    "core/majsoul_tables.json": "majsoul_tables.json",
    "LICENSE": "LICENSE",
}
REVIEW = {
    WORK / r"riichi-app\chain\riichi_review.py": "study/riichi_review.py",
    WORK / r"RIICHI-MODELS\_engines\mortal_local.py": "study/mortal_local.py",
    WORK / r"RIICHI-MODELS\mortal\mortal-s42\release\runtime\mortal\libriichi.cp312-win_amd64.pyd": "study/libriichi.cp312-win_amd64.pyd",
    WORK / r"RIICHI-MODELS\mortal\mortal-s42\release\runtime\LICENSE": "study/LICENSE",
}
# 皮肤部分不该引用这些。出现了说明上游把别的功能写进了皮肤文件，先看清楚再同步。
FOREIGN = re.compile(r"exec_bridge|mortal|telemetry|libriichi|akagi|playwright|click_queue", re.I)


def main():
    if SOURCE is None:
        raise SystemExit("请指定皮肤仓库目录。未执行同步。")
    for path in REVIEW:
        if not path.is_file():
            raise SystemExit(f"缺少 {path}，未执行同步。")
    for src in FILES:
        path = SOURCE / src
        if not path.is_file():
            raise SystemExit(f"缺少 {path}")
        if path.suffix == ".py" and "_pb2" not in path.name and (hit := FOREIGN.search(path.read_text("utf-8"))):
            raise SystemExit(f"{src} 里出现了 {hit.group()}，没有同步。")
    for src, dst in FILES.items():
        to = ROOT / "relay" / dst
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SOURCE / src, to)
    for src, dst in REVIEW.items():
        (ROOT / dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, ROOT / dst)
    print("已同步", len(FILES) + len(REVIEW), "个文件")


if __name__ == "__main__":
    main()
