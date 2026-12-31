"""Desktop Epsilon opt-in and integrity regression tests, no JVM or network."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_model_selection
from backend import live_engine_router as engines


class EpsilonDeployment(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.enterContext(patch.object(engines, "_MODELS_ROOT", self.root))
        self.enterContext(patch.object(engines, "_ENGINES_DIR", self.root / "_engines"))
        self.router = engines.LiveEngineRouter(persist_active=False)
        self.addCleanup(self.router.shutdown)
        self.folder = self.root / "sample"
        self.folder.mkdir()
        self.marker = self.folder / "hud-enabled.json"
        self.meta = dict(file="epsilon-prism-v760.zip", players=4, id="sample",
                         sha256="d1c269fbbd4153ec4840fe3950cbd62fd14874bbdd263ebd377c7ae38cc48239")
        (self.folder / self.meta["file"]).write_bytes(b"invalid")

    def options(self):
        return [x for x in self.router.list_live_models() if x["family"] == "epsilon"]

    def test_marker_appears_without_restarting(self):
        self.assertEqual(self.options(), [])
        self.marker.write_text(json.dumps(self.meta))
        self.assertFalse(self.options()[0]["runnable"])
        runtime = self.root / "_runtime"
        jdk = runtime / "jdk-21.0.13.1+2/bin"
        jdk.mkdir(parents=True)
        for path in (jdk/"java.exe", jdk/"javac.exe", runtime/"epsilon-prism-4p-v760.jar"):
            path.touch()
        self.assertTrue(self.options()[0]["runnable"])
        before = self.router.active_model_id
        with self.assertRaisesRegex(ValueError, "校验失败"):
            self.router.set_live_model("epsilon-prism-4p-v760", warmup=True)
        self.assertEqual(self.router.active_model_id, before)

    def test_untrusted_marker_ignored(self):
        for change in (dict(file="../other.zip"), dict(players=3), dict(sha256="xx")):
            self.marker.write_text(json.dumps({**self.meta, **change}))
            self.assertEqual(self.options(), [])

    def test_3p_epsilon_marker_supported(self):
        f3 = self.root / "sanma"
        f3.mkdir()
        meta3 = dict(file="epsilon-prism-3p-u3-v413.zip", players=3, id="sanma",
                     sha256="63094459e10727f0d214e89a298462bc5bc4eda01610d59d6bdf915f09a95952")
        (f3 / meta3["file"]).write_bytes(b"invalid-3p")
        (f3 / "hud-enabled.json").write_text(json.dumps(meta3))
        opt = [x for x in self.options() if x["id"] == "epsilon-prism-3p-u3-v413"]
        self.assertEqual(len(opt), 1)
        self.assertEqual(opt[0]["players"], 3)
        self.assertFalse(opt[0]["runnable"])
        self.assertFalse(self.router.supports_players(3))
        runtime = self.root / "_runtime"
        jdk = runtime / "jdk-21.0.13.1+2/bin"
        jdk.mkdir(parents=True, exist_ok=True)
        for path in (jdk / "java.exe", jdk / "javac.exe", runtime / "epsilon-prism-3p-u3-v413.jar"):
            path.touch()
        opt = [x for x in self.options() if x["id"] == "epsilon-prism-3p-u3-v413"]
        self.assertTrue(opt[0]["runnable"])
        self.assertTrue(self.router.supports_players(3))
        with self.assertRaisesRegex(ValueError, "校验失败"):
            self.router.set_live_model("epsilon-prism-3p-u3-v413", warmup=True)

    def test_non_ascii_runtime_uses_ascii_alias_and_preserves_target_on_cleanup(self):
        import os
        study_dir = str(Path(__file__).resolve().parents[1] / "study")
        if study_dir not in sys.path:
            sys.path.insert(0, study_dir)
        import epsilon_desktop

        cn_runtime = self.root / "中文 路径" / "_runtime"
        cn_runtime.mkdir(parents=True)
        sentinel = cn_runtime / "keep.txt"
        sentinel.write_text("safe", encoding="utf-8")
        with tempfile.TemporaryDirectory(prefix="prism-", dir=epsilon_desktop._ascii_temp_base()) as work:
            work_path = Path(work)
            resolved, link = epsilon_desktop._ensure_ascii_runtime(cn_runtime, work_path)
            self.assertTrue(str(resolved).isascii(), str(resolved))
            self.assertTrue((resolved / "keep.txt").is_file())
            if link is not None:
                os.rmdir(link)
                self.assertFalse(link.exists())
        self.assertTrue(sentinel.is_file())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "safe")


if __name__ == "__main__":
    unittest.main()
