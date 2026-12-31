"""Executed by the desktop with consumer-runtime as the working directory."""
import os
from pathlib import Path
import sys


def main():
    root = Path.cwd()
    sys.path[:0] = [str(root), str(root / "vendor")]
    check = "--check" in sys.argv[1:]
    if check:
        os.environ["RIICHI_PROFILE"] = "test"
        os.environ["RIICHI_AUTO_HUD"] = "0"
    from backend import server
    from backend.service_health import hud_assets_ready

    if not hud_assets_ready(root / "dist-hud"):
        raise RuntimeError("HUD 页面或资源损坏，请修复安装")
    if not check:
        import uvicorn
        uvicorn.run(server.app, host="127.0.0.1", port=server.PORT, log_level="warning")


if __name__ == "__main__":
    main()
