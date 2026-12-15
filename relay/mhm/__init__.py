import os

from google.protobuf import __version__
try:
    from rich.console import Console
except ImportError:  # pragma: no cover - fallback when imported outside 1728729701 venv
    import traceback

    class Console:  # type: ignore[no-redef]
        def log(self, *args, **kwargs):
            print(*args)

        def print_exception(self, *args, **kwargs):
            traceback.print_exc()

if __version__.split(".") > ["3", "18", "0"]:
    os.environ["PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION"] = "python"

console = Console()