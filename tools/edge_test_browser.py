"""Run desktop UI tests in a disposable Edge profile on Windows."""
import os
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import psutil


@contextmanager
def isolated_edge(pw):
    edge = next((Path(os.environ[key]) / 'Microsoft/Edge/Application/msedge.exe'
                 for key in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA')
                 if key in os.environ and
                 (Path(os.environ[key]) / 'Microsoft/Edge/Application/msedge.exe').is_file()), None)
    if edge is None:
        raise FileNotFoundError('Microsoft Edge not installed')
    with tempfile.TemporaryDirectory(prefix='edge-') as temp:
        profile = Path(temp)
        print('Executable', edge, 'isolated profile', profile.name, flush=True)
        args = [str(edge), '--user-data-dir=' + temp, '--remote-debugging-address=127.0.0.1',
                '--remote-debugging-port=0', '--headless=new', '--enable-automation',
                '--no-first-run', '--no-default-browser-check', '--disable-background-networking',
                '--host-resolver-rules=MAP * ~NOTFOUND', 'about:blank']
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        browser = cdp = real = None
        verified = False
        try:
            # Edge can relaunch on Windows. Wait on the private directory, not the launcher's PID.
            active = profile / 'DevToolsActivePort'
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                try:
                    port, endpoint = active.read_text('utf-8').splitlines()[:2]
                    if port.isdecimal() and endpoint.startswith('/devtools/browser/'):
                        break
                except (OSError, ValueError):
                    pass
                time.sleep(.1)
            else:
                raise TimeoutError(f'Edge endpoint absent after 20 s. Launcher exit code {proc.poll()}')
            browser = pw.chromium.connect_over_cdp(f'ws://127.0.0.1:{port}{endpoint}', timeout=15000)
            cdp = browser.new_browser_cdp_session()
            flags = cdp.send('Browser.getBrowserCommandLine')['arguments']
            if '--user-data-dir=' + temp not in flags or '--no-sandbox' in flags:
                raise RuntimeError('Unexpected profile or sandbox settings')
            verified = True
            info = cdp.send('SystemInfo.getProcessInfo')['processInfo']
            real = psutil.Process(next(item['id'] for item in info if item['type'] == 'browser'))
            if not edge.samefile(real.exe()):
                raise RuntimeError('Unexpected browser executable')
            print(f'Edge {browser.version} launcher PID={proc.pid} browser PID={real.pid} '
                  f'launcher status={proc.poll()} profile verified sandbox enabled', flush=True)
            yield browser
        finally:
            if browser is not None:
                if verified and browser.is_connected():
                    cdp.send('Browser.close')
                browser.close()
            if real is not None:
                real.wait(timeout=15)
                print('Browser exited', not real.is_running(), flush=True)
            if proc.poll() is None and not verified:
                proc.terminate()
            print('Launcher exit code', proc.wait(timeout=15), flush=True)
    print('Profile removed', not profile.exists(), flush=True)
