"""Offline UI regression tests. Build desktop/dist first, then run this script
with Python Playwright and a local Chrome or Edge installation. No Tauri,
credentials, user profile, live network, Python installs or real games are used.
"""
import argparse
import sys
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://desktop.test"

# Browser-only IPC fixture for the built desktop UI. The probe and process
# contracts are tested separately by Rust against real Python interpreters.
IPC = r"""
const callbacks = new Map(), subscriptions = new Map();
let sequence = 0, scanId = 0;
window.calls = [];
window.scans = [];
window.scenario = location.pathname.slice(1);
const bad = {
  none: {message: '未找到 CPython 3.12 x64。', missing: []},
  version: {message: '已检测到 Python 3.11.9（64bit），需要 Windows x64 的 CPython 3.12。', missing: []},
  partial: {message: '已检测到 Python 3.12.14（64bit），1 项依赖缺失或版本不匹配。',
            missing: ['numpy==2.2.6（已装 1.2.3）']},
  many: {message: '已检测到 Python 3.12.14（64bit），6 项依赖缺失或版本不匹配。',
         missing: ['numpy==2.2.6','fastapi','scipy','uvicorn','onnxruntime','psutil']}
};
const runtime = () => ({
  running:false, python_diagnosis:bad[window.scenario] || null,
  parts:['python','relay','review','hud','scripts'].map(id =>
    ({id, name:id, state:bad[window.scenario] ? 'missing' : 'ok', detail:'', about:''})),
  done:0, total:0, size:123456, source:'fixture', folder:'C:/test', free:2**32, default:true
});
const status = {services:['env','cert','port','relay','game'].map(id =>
    ({id,status:'stopped',message:'fixture'})),trusted:true,checked_ms:Date.now()};
const hud = {running:false, backend_running:false};
const catalog = ['review4','review3','other','file'].map((id,i)=>({
  id,title:id,updated:Date.now(),use:i===3?'file':'review',players:i===1?3:4,
  sha256:'a'.repeat(64),bytes:100,file:i===2?'test.pt':'test.onnx'
}));
function scan(deep) {
  const rt = runtime(), ready = !rt.python_diagnosis;
  window.scans.push(deep);
  const data = {
    scan_id:++scanId, checked_ms:Date.now(), elapsed_ms:5, deep, app_version:'test',
    summary:{required_ok:ready?5:0,required_total:5,error_count:ready?0:5,
      ready_to_launch:ready,root_causes:ready?[]:['python'],external_python:ready,
      download_bytes:ready?0:123456,install_bytes:1000000,relay_port:17001,hud_port:17002,
      python_diagnosis:rt.python_diagnosis, runtime_states:rt.parts.map(p=>p.state)},
    system:{home:'C:/test',gpu:{name:'CPU'},mem_total_mb:8192,mem_avail_mb:4096,free_mb:20000},
    items:rt.parts.map(({id,name})=>({id,name,status:ready?'ok':'error',required:true,
      action:'check',detail:rt.python_diagnosis?.message || 'ready'})),
    snapshots:[],hud_state:hud
  };
  if (window.scenario==='lookup') {
    data.items.push({id:'game',name:'客户端',status:'error',required:true,action:'fix_game',detail:'尚未找到'});
    Object.assign(data.summary,{required_total:6,ready_to_launch:false,error_count:1});
  }
  for (const [id,event] of subscriptions) {
    if (event==='env-center') callbacks.get(id)({event,payload:data});
  }
  return data;
}
window.__TAURI_EVENT_PLUGIN_INTERNALS__ = {unregisterListener:(_,id)=>subscriptions.delete(id)};
window.__TAURI_INTERNALS__ = {
  metadata:{currentWindow:{label:'main'}},
  transformCallback(fn){callbacks.set(++sequence,fn);return sequence;},
  async invoke(cmd,args={}){
    if (cmd==='plugin:event|listen') {subscriptions.set(args.handler,args.event);return args.handler;}
    if (cmd.startsWith('plugin:')) return false;
    window.calls.push([cmd,args.op]);
    switch(cmd) {
      case 'login': return {state:'in',reason:'',qq:'fixture',left:3600,beat:3600};
      case 'route': return {mode:'auto',active_label:'fixture'};
      case 'board': return window.scenario==='catalog'
        ? {board:{models:catalog,settings:{},news:[],notices:[],ads:[],at:Date.now()},offline:null}
        : {board:null,offline:'test'};
      case 'refresh': return status;
      case 'snapshot': return {version:'test',runtime:runtime(),models:window.scenario==='catalog'
        ? catalog.map(m=>({...m,path:'C:/models/'+m.id+'/'+m.file})) : [],status,
        chain:{steps:[],op:'',running:false},
        settings:{auto_up:!['lookup','catalog'].includes(window.scenario),
          web:!['trusted','lookup'].includes(window.scenario),launch_game:['trusted','lookup'].includes(window.scenario),
          game:'',mirror:'auto',port:17001,site:'fixture'}};
      case 'env_center_action':
        if (window.scenario==='lookup' && args.target==='game') throw Error('未找到客户端');
        throw Error('Unexpected action');
      case 'hud_state': return hud;
      case 'hud_prefs_load': return {preferences:{}};
      case 'recover': return {items:[],running:false};
      case 'environment': return runtime();
      case 'env_center_scan': return scan(args.deep);
      default: return null;
    }
  }
};
"""


def check_case(browser, dist, scenario):
    errors = []
    context = browser.new_context(offline=True, service_workers="block", viewport={"width": 1440, "height": 960})

    def serve(route):
        url = urlsplit(route.request.url)
        if url.netloc == "q1.qlogo.cn" and url.path == "/g":
            # The account avatar is optional. Exercise the offline fallback.
            return route.abort()
        asset = url.path[1:] if url.path.startswith("/assets/") else "index.html"
        path = (dist / asset).resolve()
        if url.netloc != "desktop.test" or not path.is_relative_to(dist) or not path.is_file():
            errors.append(f"unexpected request {url.netloc}{url.path}")
            route.abort()
        else:
            route.fulfill(path=path)

    try:
        context.route("**/*", serve)
        context.add_init_script(IPC)
        page = context.new_page()
        page.set_default_timeout(6000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{ORIGIN}/{scenario}")
        dialog = page.get_by_test_id("runtime-missing-dialog")
        launch = page.get_by_test_id("up")
        expect(launch).to_be_visible()
        if scenario == "trusted":
            expect(page.get_by_test_id("game-mode-dialog")).to_be_visible()
            assert not page.evaluate("calls.some(([cmd]) => cmd==='run')")
        elif scenario == "lookup":
            page.get_by_test_id("nav-env").click()
            page.get_by_test_id("env-item-game").get_by_role("button", name="自动查找").click()
            expect(page.get_by_test_id("game-page")).to_be_visible()
            assert not page.evaluate("calls.some(([cmd]) => cmd==='run')")
        elif scenario == "catalog":
            page.get_by_test_id("nav-models").click()
            expect(page.get_by_text("只供下载", exact=True)).to_have_count(3)
            expect(page.get_by_text("四人复盘模型", exact=True)).to_have_count(1)
            expect(page.get_by_role("button", name="去复盘", exact=True)).to_have_count(1)
        elif scenario == "ready":
            page.wait_for_function("calls.some(([cmd,op]) => cmd==='run' && op==='up')")
            expect(dialog).to_have_count(0)
        else:
            expect(dialog).to_be_visible()
            expect(dialog).to_contain_text({"none":"未找到 CPython", "version":"3.11.9",
                                            "partial":"numpy==2.2.6", "many":"另有 2 项"}[scenario])
            assert not page.evaluate("calls.some(([cmd]) => cmd==='run')")
            if scenario == "none":
                dialog.get_by_text("暂不处理").click()
                expect(dialog).to_have_count(0)
                launch.click()
                expect(dialog).to_be_visible()
            dialog.get_by_text("查看环境").click()
            diagnosis = page.get_by_test_id("python-diagnosis")
            expect(diagnosis).to_be_visible()
            if scenario == "many":
                diagnosis.locator("summary").click()
                expect(diagnosis.locator("li")).to_have_count(6)
                expect(diagnosis.get_by_text("psutil")).to_be_visible()
            # Same badges, different missing packages. A manual rescan must
            # refresh the details even before the environment is fully usable.
            page.evaluate("window.scenario='partial'")
            quick = page.get_by_role("button", name="快速检查", exact=True)
            quick.click()
            expect(diagnosis).to_contain_text("numpy==2.2.6（已装 1.2.3）")
            page.evaluate("window.scenario='ready'")
            if scenario == "version":
                page.get_by_role("button", name="一键检测全部环境", exact=True).click()
            else:
                quick.click()
            expect(diagnosis).to_have_count(0)
            expect(page.get_by_text("已复用本机 Python 3.12 x64，所需依赖已通过验证。")).to_be_visible()
            expect(page.get_by_text("基础组件正常", exact=True)).to_be_visible()
            if scenario == "version":
                page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                assert page.evaluate("scans.at(-1)"), page.evaluate("scans")
            assert not page.evaluate("calls.some(([cmd]) => cmd==='run')")
            launch.click()
            page.wait_for_function("calls.some(([cmd,op]) => cmd==='run' && op==='up')")
            expect(dialog).to_have_count(0)
        actions = page.evaluate("""calls.filter(([cmd,op]) =>
           cmd==='env_center_action' || (cmd==='environment' && op!=='check') ||
           (cmd==='recover' && op!=='last') || cmd==='open_hud')""")
        if scenario == "lookup":
            assert actions == [["env_center_action", "install_one"]], actions
        else:
            assert not actions, actions
        assert not errors, errors
        print(f"PASS {scenario}")
    except Exception:
        print("Browser errors:", errors)
        raise
    finally:
        context.close()


@contextmanager
def ui_browser(pw, channel):
    if channel == "msedge" and sys.platform == "win32":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from edge_test_browser import isolated_edge
        with isolated_edge(pw) as browser:
            yield browser
        return
    browser = pw.chromium.launch(channel=channel, headless=True,
        args=["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"])
    try:
        yield browser
    finally:
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=ROOT / "desktop/dist")
    parser.add_argument("--channel", default="chrome", choices=["chrome", "msedge"])
    args = parser.parse_args()
    with sync_playwright() as pw, ui_browser(pw, args.channel) as browser:
        for scenario in ("none", "version", "partial", "many", "ready", "trusted", "lookup", "catalog"):
            check_case(browser, args.dist.resolve(), scenario)
