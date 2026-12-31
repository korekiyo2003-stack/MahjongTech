"""Manage only local dependency workers created by this process."""
import json
import os
from pathlib import Path
import subprocess
import threading
import time
import psutil
from urllib.parse import urlsplit

from backend.service_commands import HOST, monitor_command, mortal_command
from backend.service_health import probe


class ServiceError(RuntimeError):
    pass


def settings(home, defaults):
    path = Path(home) / "services.local.json"
    try:
        local = json.loads(path.read_text("utf-8-sig")) if path.exists() else {}
        if not isinstance(local, dict) or not isinstance(defaults, dict):
            raise ValueError("expected an object")
        values = {**defaults, **local}
        def get(key, default=""):
            return os.environ.get("RIICHI_" + key.upper()) or values.get(key, default)
        engine = Path(home) / get("engine", "services/mortal_engine")
        core = Path(home) / get("research_core", "services/research/core")
        python = Path(home) / get("relay_python", str(core / "venv/Scripts/python.exe"))
        timeout = float(get("timeout", 90))
        distro = get("distro", "Ubuntu-24.04")
        if not 1 <= timeout <= 300 or not isinstance(distro, str) or not distro.strip():
            raise ValueError("invalid timeout or distro")
        return engine, core, python, distro, timeout
    except (OSError, TypeError, ValueError) as exc:
        raise ServiceError(f"无法读取服务启动配置 {path.name}：{exc}") from exc


class ManagedServices:
    def __init__(self, home, service, defaults):
        self.home = Path(home)
        self.log_dir = self.home / "logs"
        self.defaults = defaults
        self.url = service["mortal_url"].rstrip("/")
        self.monitor = service["monitor_port"]
        self.endpoints = {"mortal": self.url + "/health",
                          "research": f"http://{HOST}:{self.monitor}/api/health"}
        self.children = {}
        self.lock = threading.RLock()
        self.model_url = None

    def _refresh_url(self):
        url = self.model_url().rstrip("/") if self.model_url else self.url
        if url == self.url:
            return
        if any(child.poll() is None for child in self.children.values()):
            raise ServiceError("模型地址已变更，旧服务仍在运行，未启动重复进程")
        self.url = url
        self.endpoints["mortal"] = url + "/health"

    def preflight(self, name="research", *, offline=False):
        """Inspect the whole requested chain before starting any child process."""
        if name not in self.endpoints:
            raise ServiceError("未知服务")
        with self.lock:
            self._refresh_url()
            names = ("mortal", "research") if name == "research" else ("mortal",)
            rows = []
            for item in names:
                status = "unchecked" if offline else self._status(item)
                row = dict(name=item, status=status, ok=True)
                try:
                    if status not in ("running", "stopped", "unchecked"):
                        raise ServiceError(f"{item} 健康检查未通过，保留现有进程")
                    if status != "running":
                        child = self.children.get(item)
                        if child is not None and child.poll() is None:
                            raise ServiceError(f"{item} 正在启动或尚未恢复，未重复启动")
                        self._plan(item)
                except ServiceError as exc:
                    row.update(ok=False, message=str(exc))
                rows.append(row)
            return dict(ok=all(row["ok"] for row in rows), services=rows)

    def _plan(self, name):
        engine, core, python, distro, timeout = settings(self.home, self.defaults)
        if name == "mortal":
            target = urlsplit(self.url)
            if target.hostname not in (HOST, "localhost") or target.scheme != "http" or target.path:
                raise ServiceError("外部 Mortal 服务未就绪，未启动本地替代进程")
            needed = [engine / "server.py", engine / ".wsl_venv/pyvenv.cfg"]
            command = mortal_command(engine, distro, target.port or 80, supervised=True)
            cwd, log = engine, "mortal_sidecar.log"
        else:
            needed = [core / "service.py", core / "mortal_integration/monitor_server.py", python]
            replay = self.home / "replays/demo_hanchan_seed42.jsonl"
            command = monitor_command(core, python, self.monitor, self.url, replay if replay.is_file() else None)
            cwd, log = core, "local_research_service.log"
        missing = next((p for p in needed if not p.is_file()), None)
        if missing:
            raise ServiceError(f"{name} 缺少 {missing}，请检查 services.local.json 或 RIICHI 环境变量")
        return command, cwd, self.log_dir / log, timeout

    def _status(self, name, timeout=2.8):
        return probe(name, self.endpoints[name], timeout=timeout)["status"]

    def start(self, name):
        with self.lock:
            report = self.preflight(name)
            if not report["ok"]:
                raise ServiceError("；".join(row["message"] for row in report["services"] if not row["ok"]))
            status = report["services"][-1]["status"]
            if name == "research":
                self.start("mortal")
                if self.model_url and self.model_url().rstrip("/") != self.url:
                    raise ServiceError("启动期间模型地址变化，等待重新自检")
                status = self._status(name)
            if status == "running":
                return
            if status != "stopped":
                raise ServiceError(f"{name} 健康检查未通过，保留现有进程")
            previous = self.children.get(name)
            if previous and previous.poll() is None:
                raise ServiceError(f"{name} 正在启动或尚未恢复，未重复启动")
            args, cwd, log, timeout = self._plan(name)
            try:
                self.log_dir.mkdir(exist_ok=True, parents=True)
                with log.open("ab") as output:
                    child = subprocess.Popen(args, cwd=cwd, stdin=subprocess.PIPE,
                        stdout=output, stderr=subprocess.STDOUT,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        env={**os.environ, "PYTHONIOENCODING":"utf-8", "MORTAL_URL":self.url})
            except OSError as exc:
                raise ServiceError(f"{name} 无法启动：{exc}") from exc
            self.children[name] = child
            deadline = time.monotonic() + timeout
            try:
                while child.poll() is None and time.monotonic() < deadline:
                    if self._status(name, .75) == "running" and child.poll() is None:
                        return
                    time.sleep(.2)
                reason = "启动超时" if child.returncode is None else f"退出码 {child.returncode}"
                raise ServiceError(f"{name} {reason}，日志 {log}")
            except Exception:
                self._stop_child(name)
                raise

    def _stop_child(self, name):
        child = self.children.get(name)
        if not child:
            return
        try:
            if child.stdin:
                child.stdin.close()
            if child.poll() is None and name == "research":
                # Windows venv launchers can have a nested interpreter.
                try:
                    descendants = psutil.Process(child.pid).children(recursive=True)
                except psutil.NoSuchProcess:
                    descendants = []
                for proc in descendants:
                    try:
                        proc.terminate()
                    except psutil.NoSuchProcess:
                        pass
                child.terminate()
            child.wait(timeout=8)
            # WSL loopback forwarding can briefly outlive the Linux process.
            deadline = time.monotonic() + 8
            while self._status(name) != "stopped":
                if time.monotonic() >= deadline:
                    raise ServiceError(f"{name} 进程已退出，但端口尚未释放")
                time.sleep(.25)
        except (OSError, subprocess.TimeoutExpired, psutil.Error) as exc:
            raise ServiceError(f"{name} 未能确认退出：{exc}") from exc
        finally:
            if child.poll() is not None:
                self.children.pop(name, None)

    def stop(self, name):
        with self.lock:
            if name in self.children and self.children[name].poll() is not None:
                self.children.pop(name)
            if name not in self.children:
                if self._status(name) != "stopped":
                    raise ServiceError(f"{name} 由其他启动器管理，未停止外部进程")
                return
            if name == "mortal" and self._status("research") != "stopped":
                raise ServiceError("无法确认 Monitor 已停止，保留 Mortal")
            self._stop_child(name)

    def close(self):
        with self.lock:
            try:
                self._stop_child("research")
            finally:
                self._stop_child("mortal")
