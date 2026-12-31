"""Signed consumer adapter for Epsilon-Prism 4P (v760) and 3P (u3-v413) releases."""
import ctypes
import hashlib
import io
import json
import os
import queue
import runpy
import subprocess
import tempfile
import threading
import zipfile
from pathlib import Path

ZIP_SHA = "d1c269fbbd4153ec4840fe3950cbd62fd14874bbdd263ebd377c7ae38cc48239"
JAR_SHA = "d2e67af6946631890db3b088feb48cc5bf85f0ca8d29c1f680cdb6986893a34b"

SPECS = {
    "epsilon-prism-4p-v760": {
        "players": 4,
        "tag": "Epsilon-Prism v760 (Java/PRISM 4P)",
        "zip_sha": ZIP_SHA,
        "jar_name": "epsilon-prism-4p-v760.jar",
        "jar_sha": JAR_SHA,
        "bridge_module": "epsilon_bridge.py",
        "main_class": "Epsilon4pBridge",
        "default_snap": "epsilon-prism-v760",
    },
    "epsilon-prism-3p-u3-v413": {
        "players": 3,
        "tag": "Epsilon-Prism 3P u3-v413 (Java/PRISM 3P)",
        "zip_sha": "63094459e10727f0d214e89a298462bc5bc4eda01610d59d6bdf915f09a95952",
        "jar_name": "epsilon-prism-3p-u3-v413.jar",
        "jar_sha": "68d0ea67f380e57c6cb4b8c0e77362862a11ad4031a84d19c00c04fc537c0717",
        "bridge_module": "epsilon_bridge_3p.py",
        "main_class": "Epsilon3pBridge",
        "default_snap": "epsilon-prism-3p-u3-v413",
    },
}


def verified(path, digest):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Epsilon 文件校验失败，请重新部署 " + path.name)
    return raw


def _win_short_path(path: Path) -> str:
    s = str(path)
    if os.name != "nt" or s.isascii():
        return s
    try:
        buf = ctypes.create_unicode_buffer(4096)
        n = ctypes.windll.kernel32.GetShortPathNameW(s, buf, len(buf))
        if 0 < n < len(buf) and buf.value.isascii():
            return buf.value
    except Exception:
        pass
    return s


def _ascii_temp_base() -> str | None:
    """Return an ASCII-only writable temp root on Windows so OpenJDK/JNI never fail on Chinese usernames."""
    if os.name != "nt":
        return None
    default_tmp = tempfile.gettempdir()
    if default_tmp.isascii():
        return default_tmp
    short = _win_short_path(Path(default_tmp))
    if short.isascii():
        return short
    candidates = []
    for env_key in ("PUBLIC", "ProgramData"):
        val = os.environ.get(env_key)
        if val and val.isascii():
            candidates.append(Path(val) / "MahjongTech" / "tmp")
    sys_drive = os.environ.get("SystemDrive", "C:")
    if sys_drive.isascii():
        candidates.append(Path(f"{sys_drive}\\") / "ProgramData" / "MahjongTech" / "tmp")
    for base in candidates:
        try:
            base.mkdir(parents=True, exist_ok=True)
            probe = base / f".probe-{os.getpid()}"
            probe.write_bytes(b"ok")
            probe.unlink(missing_ok=True)
            return str(base)
        except OSError:
            continue
    return None


def _ensure_ascii_runtime(runtime: Path, work_dir: Path) -> tuple[Path, Path | None]:
    """Ensure OpenJDK & DJL cache paths are pure ASCII on Windows (8.3 short path or non-admin NTFS junction)."""
    if os.name != "nt" or str(runtime).isascii():
        return runtime, None
    short = _win_short_path(runtime)
    if short.isascii():
        return Path(short), None
    link = work_dir / "rt"
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(runtime.resolve())],
        capture_output=True,
        creationflags=flags,
        timeout=10,
    )
    if proc.returncode == 0 and link.is_dir():
        return link, link
    return runtime, None


def _find_snapshot_dir(folder: Path, default_name: str) -> Path:
    preferred = folder / default_name
    if (preferred / "m0" / "weights.bin").is_file():
        return preferred
    if (folder / "m0" / "weights.bin").is_file():
        return folder
    for child in sorted(folder.iterdir()):
        if child.is_dir() and (child / "m0" / "weights.bin").is_file():
            return child
    return preferred if preferred.is_dir() else folder


def pump(stdout, replies):
    with stdout:
        for line in stdout:
            try:
                item = json.loads(line)
                if isinstance(item, dict):
                    replies.put(item)
            except ValueError:
                continue
    replies.put(None)


class EpsilonLocalEngine:
    def __init__(self, root, archive, model_id="epsilon-prism-4p-v760"):
        spec = SPECS.get(model_id)
        if spec is None:
            raise ValueError(f"不支持的 Epsilon 模型：{model_id}")
        self.model_id = model_id
        self.players = spec["players"]
        self.tag = spec["tag"]
        self._spec = spec
        self._proc = None
        self._rt_link: Path | None = None
        self._lock = threading.Lock()
        self.temp = tempfile.TemporaryDirectory(prefix="prism-", dir=_ascii_temp_base())
        try:
            self.start(root, archive)
        except Exception:
            self.close()
            raise

    def start(self, root, archive):
        spec = self._spec
        folder = Path(self.temp.name)
        runtime_raw = Path(root) / "_runtime"
        runtime, self._rt_link = _ensure_ascii_runtime(runtime_raw, folder)
        jdk = runtime / "jdk-21.0.13.1+2" / "bin"
        verified(jdk / "java.exe", "780196e053dbbcedd94682aa755d6af037a8fe844ae7e687f4ec10c109cbbcd0")
        verified(jdk / "javac.exe", "a0d8a3d304a0ade5e74a0250b9976274f266763316231affa2eb74480cf4fb45")
        jar = folder / "engine.jar"
        jar.write_bytes(verified(runtime / spec["jar_name"], spec["jar_sha"]))
        with zipfile.ZipFile(io.BytesIO(verified(Path(archive), spec["zip_sha"]))) as z:
            z.extractall(folder)
        snap_dir = _find_snapshot_dir(folder, spec["default_snap"])
        main_class = spec["main_class"]
        source = folder / f"{main_class}.java"
        source.write_text(runpy.run_path(str(Path(__file__).with_name(spec["bridge_module"])))["SOURCE"], "utf8")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        subprocess.run(
            [jdk / "javac.exe", "-proc:none", "-encoding", "UTF-8", "-cp", jar, "-d", folder, source],
            check=True,
            capture_output=True,
            timeout=30,
            creationflags=flags,
        )
        self._proc = subprocess.Popen(
            [jdk / "java.exe", "-cp", str(folder) + os.pathsep + str(jar), main_class, snap_dir, self.model_id],
            cwd=folder,
            env={**os.environ, "DJL_CACHE_DIR": str(runtime / "djl"), "PYTORCH_FLAVOR": "cpu"},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )
        self.replies = queue.Queue()
        threading.Thread(target=pump, args=(self._proc.stdout, self.replies), daemon=True).start()
        if not self.read(90).get("ready"):
            raise RuntimeError("Epsilon 未就绪，请检查本地运行环境")

    def read(self, timeout):
        try:
            reply = self.replies.get(timeout=timeout)
        except queue.Empty:
            self.close()
            raise TimeoutError("Epsilon 响应超时") from None
        if reply is None or reply.get("error"):
            raise RuntimeError((reply or {}).get("error") or "Epsilon 已退出，请检查运行库")
        return reply

    def evaluate(self, seat, events, at_kan_select=False, timeout=15):
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                raise RuntimeError("Epsilon 进程已关闭")
            self._proc.stdin.write(
                json.dumps(dict(seat=seat, events=list(events), at_kan_select=at_kan_select)) + "\n"
            )
            self._proc.stdin.flush()
            return self.read(timeout)

    def close(self):
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        link, self._rt_link = self._rt_link, None
        if link is not None and link.exists():
            try:
                os.rmdir(link)
            except OSError:
                pass
        self.temp.cleanup()
