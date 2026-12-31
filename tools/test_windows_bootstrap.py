"""Offline Windows source-entry tests. Never start the game, a release or a network service."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHELLS = [exe for name in ("powershell.exe", "pwsh.exe") if (exe := shutil.which(name))]


@unittest.skipUnless(os.name == "nt" and SHELLS, "requires Windows PowerShell")
class Bootstrap(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="麻将 科技 测试 ")
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        for item in (
            "desktop/build.ps1", "desktop/package.json", "desktop/package-lock.json",
            "desktop/src-tauri/runtime/packages.json", "consumer-runtime/backend/service_health.py",
            "consumer-runtime/scripts/deploy_consumer_env.py", "consumer-runtime/scripts/python-tools.ps1",
            "consumer-runtime/scripts/start_consumer.ps1",
        ):
            target = self.project / item
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / item, target)
        self.home = self.project / "没有运行记录"
        self.env = {k: v for k, v in os.environ.items() if k in (
            "OS", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "PATHEXT", "COMSPEC", "TMP", "TEMP")}
        self.env.update(PATH=os.path.join(os.environ["SystemRoot"], "System32"),
                        USERPROFILE=str(self.project), CARGO_HOME=str(self.project / "cargo"),
                        MAHJONGTECH_HOME=str(self.home), RUSTUP_AUTO_INSTALL="unchanged")

    def run_shell(self, shell, body):
        # Simulate a clean registry without changing the user's real registry.
        wrapper = self.project / "test.ps1"
        wrapper.write_text(r"""
Set-Location -LiteralPath $PSScriptRoot
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
function Get-Item {
    param($LiteralPath)
    if ($LiteralPath -notmatch '^HK(CU|LM):') { Microsoft.PowerShell.Management\Get-Item -LiteralPath $LiteralPath }
}
function Get-ItemProperty { return $null }
""" + body, encoding="utf-8-sig")
        # Apply the local-script policy only to this isolated child. Group Policy still takes precedence.
        result = subprocess.run([shell, "-NoLogo", "-NoProfile", "-NonInteractive",
                                 "-ExecutionPolicy", "RemoteSigned", "-File", str(wrapper)],
                                cwd=self.project, env=self.env, encoding="utf-8", errors="replace",
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
        self.assertFalse(self.home.exists(), result.stdout)
        return result

    def test_clean_build_lists_missing_tools_and_restores_session(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                result = self.run_shell(shell, r"""
$old = $env:Path
$dir = (Get-Location).Path
try { & .\desktop\build.ps1 -CheckOnly } catch { Write-Output $_.Exception.Message }
if ($old -ne $env:Path -or $dir -ne (Get-Location).Path -or $env:RUSTUP_AUTO_INSTALL -ne 'unchanged') { exit 3 }
""")
                self.assertEqual(result.returncode, 0, result.stdout)
                for text in ("CPython 3.12", "Node.js", "npm.cmd --prefix desktop ci", "Rust stable", "Windows SDK"):
                    self.assertIn(text, result.stdout)

    def test_clean_hud_does_not_require_build_tools(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                result = self.run_shell(shell, r"""
& .\consumer-runtime\scripts\start_consumer.ps1 -CheckOnly
exit $LASTEXITCODE
""")
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn("CPython 3.12", result.stdout)
                self.assertNotIn("Rust stable", result.stdout)
                self.assertNotIn("Node.js", result.stdout)

    @unittest.skipUnless(sys.version_info[:2] == (3, 12), "requires Python 3.12")
    def test_bare_venv_reports_missing_packages(self):
        subprocess.run([sys.executable, "-I", "-B", "-m", "venv", "--without-pip", str(self.project / ".venv")],
                       check=True, timeout=30)
        for shell in SHELLS:
            with self.subTest(shell=shell):
                result = self.run_shell(shell, r"""
& .\consumer-runtime\scripts\start_consumer.ps1 -CheckOnly
exit $LASTEXITCODE
""")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("python_missing", result.stdout)
                self.assertIn("==", result.stdout)
                self.assertIn("MAHJONGTECH_PYTHON", result.stdout)
                result = self.run_shell(shell, r"""
try { & .\desktop\build.ps1 -CheckOnly } catch { Write-Output $_.Exception.Message }
""")
                self.assertIn("pip install cryptography", result.stdout)

    def test_old_release_is_not_selected(self):
        manifest = json.loads((self.project / "desktop/package.json").read_text("utf-8"))
        for version in ["0.0.1", manifest["version"]]:
            folder = self.project / "release" / f"消费端 {version}"
            folder.mkdir(parents=True)
            (folder / "麻将科技.exe").write_bytes(b"not a PE")
        for shell in SHELLS:
            with self.subTest(shell=shell):
                result = self.run_shell(shell, r"""
. .\consumer-runtime\scripts\python-tools.ps1
if (Find-ConsumerDesktop $PSScriptRoot) { exit 4 }
Write-Output 'ok'
""")
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertEqual(result.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
