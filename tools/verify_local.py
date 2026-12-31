"""Run offline regressions and startup checks in private test profiles on Windows."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PYTHON = [sys.executable, "-I", "-B", "-X", "utf8"]
CASES = [
    "tools/test_consumer_launcher.py",
    "tools/test_windows_bootstrap.py",
    "tools/test_continuation.py",
    "tools/test_continuation_vision.py",
    "tools/test_lobby_nav.py",
    "tools/test_navigation_progress.py",
    "tools/test_navigation_roi.py",
    "tools/test_dynamic_table.py",
    "tools/test_theme_status.py",
    "tools/test_hud_doctor.py",
    "tools/test_hud_services.py",
    "tools/test_model_selection.py",
    "tools/test_runtime_recovery.py",
    "tools/test_hud_round_sync.py",
    "tools/test_round_receipts.py",
    "tools/test_mortal_prewarm.py",
    "tools/test_epsilon_deploy.py",
    "tools/test_service_launch.py",
    "tools/test_study_integrity.py",
    "consumer-runtime/backend/test_majsoul_proto.py",
    "relay/test/test_relay.py",
]


def main():
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize < 2**32:
        sys.exit("请使用 Windows x64 的 Python 3.12 和 packages.json 对应的依赖")
    commands = [(ROOT, [test]) for test in CASES] + [
        (ROOT, ["relay/relay.py", "--self-test"]),
        (ROOT, ["study/study.py", "self-test"]),
        (ROOT / "consumer-runtime", ["../desktop/src-tauri/src/hud_boot.py", "--check"]),
        (ROOT, ["tools/pack.py", "--check"]),
    ]
    failures = []
    for cwd, args in commands:
        print(">>>", *args, flush=True)
        with tempfile.TemporaryDirectory(prefix="mahjongtech-") as d:
            home = Path(d)
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("RIICHI_", "MT_", "MAHJONGTECH_"))
                   and k not in ("PYTHONPATH", "PYTHONHOME", "MORTAL_URL", "HUD_PANEL_DIST")}
            env.update(MAHJONGTECH_HOME=d, RIICHI_PROFILE="test", RIICHI_AUTO_HUD="0",
                       RIICHI_MODELS=str(home / "models"), MODELS_DIR=str(home / "models"),
                       REPLAYS_DIR=str(home / "replays"), STUDY_DATA=str(home / "study"),
                       RELAY_DATA=str(home / "relay"), TMP=d, TEMP=d)
            try:
                test = subprocess.run(PYTHON + args, env=env, cwd=cwd, timeout=240)
                if test.returncode:
                    failures.append(args[0])
            except subprocess.TimeoutExpired:
                failures.append(args[0] + " (timeout)")
    if failures:
        sys.exit("未通过\n" + "\n".join(failures))
    print(f"通过 {len(CASES)} 组离线测试及 {len(commands)-len(CASES)} 项启动与资源检查")


if __name__ == "__main__":
    main()
