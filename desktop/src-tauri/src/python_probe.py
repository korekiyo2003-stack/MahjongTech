"""Run with -I -B -X utf8. Only inspect the candidate; never install packages."""
import importlib
import importlib.util
import json
from pathlib import Path
import struct
import sys
import sysconfig


def dependency_issues(pins, requirements):
    # Only validate the product graph. Unrelated tools in an external venv
    # must not trigger a rebuild. Embedded Python has no pip executable.
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    locked = {canonicalize_name(name): (name, version) for name, version in pins.items()}
    pending = [(name, "") for name in pins]
    seen, issues = set(), set()
    while pending:
        name, extra = pending.pop()
        if (name, extra) in seen:
            continue
        seen.add((name, extra))
        try:
            for raw in requirements(name) or ():
                req = Requirement(raw)
                if req.marker and not req.marker.evaluate({"extra": extra}):
                    continue
                target = locked.get(canonicalize_name(req.name))
                expected = f"{req.name}{req.specifier}"
                if target is None:
                    issues.add(f"{name} 需要 {expected}（锁文件未包含）")
                elif not req.specifier.contains(target[1], prereleases=True):
                    issues.add(f"{name} 需要 {expected}（已装 {target[1]}）")
                else:
                    pending.extend((target[0], option) for option in req.extras)
        except Exception as exc:
            issues.add(f"{name} 依赖信息无法读取（{type(exc).__name__}）")
    return sorted(issues)


def inspect(required):
    result = {
        "exists": True,
        "executable": sys.executable,
        "base_executable": getattr(sys, "_base_executable", sys.executable),
        "venv": sys.prefix != sys.base_prefix,
        "version": ".".join(map(str, sys.version_info[:3])),
        "arch": str(8 * struct.calcsize("P")) + "bit",
        "prefix": sys.prefix,
        "modules": {},
    }
    if (sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 12)
            or result["arch"] != "64bit" or sysconfig.get_platform() != "win-amd64"):
        return dict(result, error="需要 Windows x64 的 CPython 3.12")

    from importlib.metadata import PackageNotFoundError, requires, version

    missing = []
    for name, expected in required.items():
        try:
            actual = version(name)
        except PackageNotFoundError:
            actual = None
        if actual != expected:
            actual_note = f"（已装 {actual}）" if actual else ""
            missing.append(f"{name}=={expected}{actual_note}")
    if not missing:
        try:
            conflicts = dependency_issues(required, requires)
        except Exception as exc:
            conflicts = [f"依赖元数据校验失败（{type(exc).__name__}）"]
        if conflicts:
            return dict(result, error=f"{len(conflicts)} 项依赖关系异常，{conflicts[0]}",
                        missing_count=len(conflicts), missing=conflicts,
                        pins_verified=False, dependency_conflict=True)
    if missing:
        result.update(error=f"{len(missing)} 项依赖缺失或版本不匹配", missing_count=len(missing),
                      missing=missing, pins_verified=False)
        if "--partial" not in sys.argv:
            return result
    result["pins_verified"] = not missing

    # Import the actual entry module before login as well. Its dependencies
    # must now be supplied by the lock, without help from relay/vendor.
    for name in (
        "mitmproxy", "mitmproxy.http", "mitmproxy.options", "mitmproxy.certs",
        "mitmproxy.tls", "mitmproxy.tools.dump", "mitmproxy_rs", "mitmproxy_windows", "google.protobuf",
        "yaml", "loguru", "requests", "numpy", "onnxruntime", "fastapi",
        "uvicorn", "pydantic", "starlette", "httpx", "opentelemetry", "opentelemetry.trace",
        "riichienv", "psutil", "websockets", "PIL", "PIL.Image", "scipy", "scipy.special",
    ):
        try:
            module = importlib.import_module(name)
            result["modules"][name] = str(getattr(module, "__version__", "ok"))
        except Exception as exc:
            result["modules"][name] = f"ERR:{type(exc).__name__}"
            result.setdefault("error", f"无法加载 {name} ({type(exc).__name__})")
    if "mitmproxy" in sys.modules and importlib.util.find_spec("mitmproxy.tools.dump") is None:
        result.setdefault("error", "缺少 mitmproxy.tools.dump")
    if "mitmproxy_windows" in sys.modules:
        directory = Path(sys.modules["mitmproxy_windows"].__file__).parent
        for asset in ("windows-redirector.exe", "WinDivert.dll", "WinDivert64.sys"):
            if not (directory / asset).is_file():
                result.setdefault("error", f"缺少客户端中继组件 {asset}")
    if "numpy" not in sys.modules or "onnxruntime" not in sys.modules:
        return result
    import numpy as np
    import onnxruntime as ort

    a = np.array([[1, 2], [3, 4]], dtype=np.float32)
    result["numpy_op_ok"] = float((a @ a).sum()) == 54.0
    result["onnx_providers"] = ort.get_available_providers()
    if not result["numpy_op_ok"] or "CPUExecutionProvider" not in result["onnx_providers"]:
        result["error"] = "CPU 推理或矩阵计算自检失败"
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(inspect(json.loads(sys.argv[1])), ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"exists": True, "error": type(exc).__name__}))
