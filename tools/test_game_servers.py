"""Verify the built login links and a late scan result without opening any game."""
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_env_ui import IPC, ORIGIN, ROOT, ui_browser


SITES = {"cn": "https://game.maj-soul.com/1/", "jp": "https://game.mahjongsoul.com/",
         "global": "https://mahjongsoul.game.yo-star.com/"}


def verify(browser):
    dist = (ROOT / "desktop/dist").resolve()
    errors = []
    context = browser.new_context(offline=True, service_workers="block", viewport={"width": 1280, "height": 800})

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
        fixture = IPC.replace("case 'login':", """
      case 'open_link':
        window.links.push(args.target);
        if (window.fail) throw Error("Browser unavailable");
        return;
      case 'login':
        if (window.scenario === 'login') return {state:'out', reason:''};
""").replace("case 'env_center_scan': return scan(args.deep);", """
      case 'env_center_scan': {
        const snapshot = scan(args.deep);
        if (window.scenario !== 'lookup') return snapshot;
        return new Promise(resolve => {
          if (args.deep) window.deepDone = () => resolve(snapshot);
          else (window.quick ??= []).push(() => resolve(snapshot));
        });
      }
""")
        fixture = fixture.replace("case 'snapshot': return {version:", """
      case 'save':
        return {...window.initialSettings, ...args.change};
      case 'snapshot': {
        const result = {version:""").replace("site:'fixture'}};", """
          site:'https://game.mahjongsoul.com/'}};
        window.initialSettings = result.settings;
        if (!window.delayNext) return result;
        window.delayNext = false;
        return new Promise(resolve => {window.deliver = () => resolve(result);});
      }""")
        context.add_init_script("window.links=[];\n" + fixture + """\nwindow.changeRuntime = () => {
          const rt = runtime();
          rt.parts[0].state = "missing";
          for (const [id,event] of subscriptions) {
            if (event === 'runtime') callbacks.get(id)({event, payload:rt});
          }
        };""")
        page = context.new_page()
        page.set_default_timeout(9000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(ORIGIN + "/login")
        page.get_by_test_id("login-servers").locator("summary").click()
        for key in SITES:
            button = page.get_by_test_id("official-" + key)
            expect(button).to_be_visible()
            button.click()
            expect(button).to_be_enabled()
        assert page.evaluate("links") == list(SITES.values())
        print("PASS 3 official destinations")
        page.evaluate("window.fail=true")
        page.get_by_test_id("official-jp").click()
        expect(page.get_by_role("alert")).to_contain_text(SITES["jp"])
        page.evaluate("window.fail=false")
        page.get_by_test_id("official-cn").click()
        expect(page.get_by_role("alert")).to_have_count(0)
        assert page.evaluate("links.slice(-2)") == [SITES["jp"], SITES["cn"]]
        assert not page.evaluate("calls.some(([cmd])=>cmd==='run')")
        print("PASS open failure and retry")
        page.goto(ORIGIN + "/lookup")
        page.get_by_test_id("nav-env").click()
        page.wait_for_function("window.quick?.length===1")
        page.evaluate("changeRuntime()")
        page.wait_for_function("window.quick.length===2")
        check = page.get_by_role("button", name="一键检测全部环境", exact=True)
        expect(check).to_be_disabled()
        page.evaluate("quick[1]()")
        expect(check).to_be_enabled()
        check.click()
        page.wait_for_function("typeof window.deepDone==='function'")
        expect(check).to_be_disabled()
        page.evaluate("quick[0]()")
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        expect(check).to_be_disabled()
        page.evaluate("window.delayNext=true; deepDone()")
        expect(check).to_be_enabled()
        assert not errors, errors
        print("PASS stale quick scan cannot release deep scan")
        page.wait_for_function("typeof window.deliver === 'function'")
        page.get_by_test_id("nav-game").click()
        jp = page.get_by_test_id("server-jp")
        jp.click()
        expect(jp).to_have_attribute("aria-pressed","true")
        page.evaluate("deliver()")
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        expect(jp).to_have_attribute("aria-pressed","true")
        assert not errors, errors
        print("PASS delayed environment snapshot preserves saved server")
    finally:
        context.close()


if __name__ == "__main__":
    with sync_playwright() as pw, ui_browser(pw, "msedge") as browser:
        verify(browser)
