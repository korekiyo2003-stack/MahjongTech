"""Command contract for the desktop service panel and source launcher."""
from pathlib import Path

HOST = "127.0.0.1"

# The panel holds the input pipe. Closing it stops this particular WSL worker,
# including when the Windows parent disappears. A standalone launcher detaches.
_SUPERVISED = """
import os, signal, sys, threading, uvicorn
def watch():
    if not os.read(0, 1):
        os.kill(os.getpid(), signal.SIGTERM)
threading.Thread(target=watch, daemon=True).start()
uvicorn.run('server:app', host='127.0.0.1', port=int(sys.argv[1]))
"""


def mortal_command(engine, distro, port, *, supervised=False):
    args = ["wsl.exe", "-d", distro, "--cd", str(engine), "--exec", "./.wsl_venv/bin/python"]
    if supervised:
        return args + ["-B", "-u", "-c", _SUPERVISED, str(port)]
    return args + ["-m", "uvicorn", "server:app", "--host", HOST, "--port", str(port)]


def monitor_command(core, python, port, mortal_url, replay=None):
    args = [str(python), "-B", "-X", "utf8", str(Path(core) / "service.py"),
            "--local-research", "--mode", "Replay", "--strategy", "mortal_raw",
            "--executor", "simulator", "--monitor-host", HOST, "--monitor-port", str(port),
            "--mortal-url", mortal_url.rstrip("/")]
    if replay:
        args.extend(["--replay", str(replay)])
    return args
