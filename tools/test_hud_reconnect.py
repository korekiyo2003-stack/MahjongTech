"""Run against a separate HUD test profile with 5s heartbeat and 3s event timeout."""
import argparse
import json
import os
import urllib.request
from playwright.sync_api import sync_playwright


def run(port, *, set_window=None):
    base = f"http://127.0.0.1:{port}"
    http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def api(path, data=None):
        req = urllib.request.Request(base + path, None if data is None else json.dumps(data).encode(),
                                     {"Content-Type":"application/json"})
        with http.open(req, timeout=12) as response:
            return json.load(response)

    h = api("/api/health")
    if h.get("profile") != "test" or h.get("execution_mode") != "simulation":
        raise RuntimeError("Requires an isolated test profile in simulation mode")
    report = api("/api/services/status?force=true")
    rows = {row["name"]: row for row in report["services"]}
    assert set(rows) == {"relay", "research", "mortal"}
    assert rows["relay"]["port"] == h["relay_port"]
    assert h["hud_assets_ok"]
    assert rows["relay"]["status"] == "running", rows
    assert rows["research"]["status"] == rows["mortal"]["status"] == "stopped", rows
    assert report["overall"] == "degraded"
    deploy = api("/api/deploy/status")
    assert deploy["overall"] == report["overall"]
    assert deploy["ports"][f"proxy_{h['relay_port']}"]
    assert not deploy["ports"][f"mortal_{rows['mortal']['port']}"]
    assert not deploy["ports"][f"monitor_{rows['research']['port']}"]
    assert api("/api/mode")["relay_running"]
    print("isolated status", report["overall"])
    before = api("/api/hud/preferences")["preferences"]
    saved = api("/api/hud/preferences", {"hud_style": "ink"})
    assert saved["ok"] and api("/api/hud/preferences")["preferences"]["hud_style"] == "ink"
    api("/api/hud/preferences", {"hud_style": before["hud_style"]})
    print("preferences PASS")
    hand = "2m 3m 4m 5p 6p 7p 2s 3s 4s 7s 8s E E".split()
    events = [
        dict(type="start_game", names=["A","B","C","D"]),
        dict(type="start_kyoku", bakaze="E", dora_marker="1m", kyoku=1, honba=0,
             kyotaku=0, oya=0, scores=[25000]*4, tehais=[hand] + [["?"]*13 for _ in range(3)]),
        dict(type="tsumo", actor=0, pai="1p"),
        dict(type="dahai", actor=0, pai="1p", tsumogiri=True)
    ]
    errors=[]
    with sync_playwright() as pw:
        # Prefer the standalone Playwright browser in CI, or a named local
        # channel when no separate browser installation has been requested.
        channel = os.getenv("HUD_TEST_BROWSER", "" if os.getenv("PLAYWRIGHT_BROWSERS_PATH") else "chrome")
        browser=pw.chromium.launch(channel=channel or None,headless=True,timeout=15000,
                                   args=["--disable-background-networking", "--no-first-run"])
        p=browser.new_page(viewport=dict(width=480,height=900))
        p.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/") else route.abort())
        p.on("pageerror",lambda e:errors.append(str(e)[:110]))
        streams=[]
        p.on('request',lambda r:streams.append(1) if r.url.endswith('/api/state/stream') else None)
        p.goto(base+'/hud/?pane=all',wait_until="domcontentloaded")
        el=lambda x:p.get_by_test_id('hud-'+x).first
        p.set_default_timeout(6500)
        def badge(text):
            p.get_by_test_id('hud-sse-badge').filter(has_text=text).wait_for()
            print(text)
        badge('等心跳')
        control = el("model-select")
        original = api("/state")["live_model"]["id"]
        models = [m["id"] for m in api("/state")["live_model"]["available_models"] if m["runnable"]]
        assert original in models and control.input_value() == original
        other = next((mid for mid in models if mid != original), None)
        if other:
            for mid in (other, original):
                with p.expect_response("**/api/models/live") as result:
                    control.select_option(value=mid)
                assert result.value.ok and result.value.json()["live_engine"] == mid
                p.wait_for_function("""mid => {
                    const select = document.querySelector('[data-testid="hud-model-select"]');
                    return select && !select.disabled && select.value === mid;
                }""", arg=mid)
                assert api("/state")["live_model"]["id"] == mid
                assert api("/api/models/zoo")["active"]["live"] == mid
                print("model switch", mid)
        el("autoqueue-toggle-drawer").click()
        quota = el("quota")
        quota.get_by_text("永续 · 不限局数").wait_for()
        quota.get_by_role("spinbutton").fill("1")
        quota.get_by_role("button", name="限局", exact=True).click()
        quota.get_by_text("已开 0 / 1 局").wait_for()
        quota.get_by_role("button", name="设为永续").click()
        quota.get_by_text("永续 · 不限局数").wait_for()
        state = api("/api/monitor/auto-next")["auto_next"]
        assert state["unlimited"] and not state["enabled"] and not state["active"]
        p.get_by_label("收起续局面板").click()
        print("quota PASS")
        # A separate, simulation-only API fixture exercises the new diagnostic row
        # without setting any real monitor state or introducing a click target.
        pattern = "**/api/monitor/auto-next"
        def pending_queue(route):
            route.fulfill(json={"auto_next": {**state, "phase":"aborted",
                          "abort_reason":"config_disabled", "cancel_pending":True}})
        p.route(pattern, pending_queue)
        try:
            el("autoqueue-toggle-drawer").click()
            el("autoqueue-start-btn").filter(has_text="复核退出状态后重新匹配").wait_for()
            el("autoqueue-abort-quick").filter(has_text="重试取消").wait_for()
            assert el("autoqueue-start-btn").is_disabled()  # test profile is read-only
            p.get_by_label("收起续局面板").click()
        finally:
            p.unroute(pattern, pending_queue)
        print("pending queue HUD PASS")
        for color, caption, flag in [("purple", "桌布偏紫", True), ("unknown", "桌布颜色待确认", False)]:
            theme = dict(color=color, confidence=.75, samples=12, brightness=82, adapted=flag)
            def send_color(route):
                route.fulfill(json={"auto_next": {**state, "table_theme": theme}})
            p.route(pattern, send_color)
            try:
                el("autoqueue-toggle-drawer").click()
                row = el("table-color").filter(has_text=caption)
                row.wait_for()
                text = row.inner_text()
                assert ("75%" in text) == (color != "unknown")
                assert ("已补偿亮度" in text) == flag
                assert row.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                p.get_by_label("收起续局面板").click()
            finally:
                p.unroute(pattern, send_color)
        print("table theme UI PASS")
        print(el('model-select').locator('option').all_inner_texts())
        def reconnect():
            before=api('/state')
            with p.expect_response('**/api/monitor/reconnect') as res:
                el('reconnect-btn').click()
            out=res.value.json()
            assert out['ok'] and not out['relay_restarted'] and not out['auto_next_resumed']
            after=api('/state')
            for key in ['hud_boot','hud_binding','live_table','guard']:
                assert before[key]==after[key],key
            assert before['live_model']['id']==after['live_model']['id']
            assert after['monitor']['execution_mode']=='simulation'
            assert after['monitor']['stats']['real_click_attempts']==0
            assert api('/api/health')['pid']==h['pid']
            print('reconnect',h['pid'],out['resync_requested'],len(streams))
        reconnect()
        api('/api/monitor/heartbeat',{'active':False})
        for e in events:
            api('/api/monitor/ingest',dict(mjai_event=e,seat=events[2]['actor'],allow_query=False,force_queue=True))
            if e["type"] == "start_game":
                # Auth and heartbeat alone must not expose practice tiles or advice.
                badge("同步中")
                pending = api("/state")
                assert pending["hud_link"]["round_sync_pending"]
                assert pending["telemetry_source"] == "live_relay"
                assert not pending["live_table"] and not pending["observation"]
                assert not pending["scores"] and not pending["decision_analysis"]
                el("hero-hand").get_by_text("等待手牌同步…").wait_for()
                assert not el("hero-hand").locator(".hud-tile-chip").count()
                assert not el("instant-decision-card").count()
                print("incomplete round isolation PASS")
            if e['type']!='start_game':
                badge('实时')
                p.wait_for_timeout(200)
                n=len(api('/state')['live_table']['hero_hand'])
                assert n==len(el('hero-hand').inner_text().splitlines())-1
                print('hand',n)
            if e['type']=='tsumo':
                reconnect()
                d=api('/api/monitor/run-round',{'execute':False,'force_queue':True})
                print('decision',d.get('ok'),d.get('source'))
                assert d.get('ok')
        badge('等心跳')
        # A reconnect during a live hand asks the relay to replay its buffered
        # round. A heartbeat alone is intentionally insufficient.
        ping = api('/api/monitor/heartbeat',{'active':True})
        assert ping["need_resync"], ping
        history = [
            dict(type=2, method=".lq.FastTest.authGame", data=dict(account_id=101)),
            dict(type=3, method=".lq.FastTest.authGame", data=dict(seat_list=[101, 102, 103, 104])),
            dict(type=1, method=".lq.ActionPrototype", data=dict(name="ActionNewRound",
                 data=dict(chang=0, ju=0, ben=0, liqibang=0, scores=[25000]*4, doras=["1m"],
                           tiles=["1z" if t == "E" else t for t in hand] + ["1p"]))),
            dict(type=1, method=".lq.ActionPrototype", data=dict(name="ActionDiscardTile",
                 data=dict(seat=0, tile="1p", moqie=True, is_liqi=False))),
        ]
        restored = api('/api/monitor/resync', dict(messages=history, force_queue=True, state_only=True))
        assert restored["ok"] and restored["kyoku_active"] and restored["replayed"] == len(history), restored
        assert sorted(api('/state')["live_table"]["hero_hand"]) == sorted(hand)
        badge("实时")
        el("hero-hand").locator(".hud-tile-chip").nth(len(hand) - 1).wait_for()
        assert el("hero-hand").locator(".hud-tile-chip").count() == len(hand)
        assert not api("/state")["hud_link"]["round_sync_pending"]
        print("replayed round UI PASS")
        p.wait_for_timeout(2000)
        assert not api('/api/monitor/heartbeat',{'active':True})["need_resync"]
        badge('等事件')
        reconnect()
        p.context.set_offline(True)
        p.wait_for_timeout(500)
        p.context.set_offline(False)
        p.wait_for_timeout(1200)
        assert len(streams)>=4
        if set_window is not None:
            before = api("/state")
            binding = before["hud_binding"]
            assert binding["hwnd"] == 4242 and before["live_table"]["hero_hand"]
            for pid, hwnd in [(4241, 4243), (None, None), (4244, 4243)]:
                set_window(pid, hwnd)
                # The watcher and explicit refresh may race. Only one may consume the change.
                result = api("/api/monitor/reconnect", {})
                assert result["ok"] and not result["relay_restarted"] and not result["auto_next_resumed"]
                after = api("/state")
                expected = dict(pid=pid, hwnd=hwnd, generation=binding["generation"] + 1)
                assert result["game_window"] == after["hud_binding"] == expected
                assert after["hud_boot"] == before["hud_boot"]
                assert after["live_model"]["id"] == original
                assert not (after.get("live_table") or {}).get("hero_hand")
                assert after["hud_link"]["state"] != "live"
                if not hwnd:
                    badge("等窗口")
                reconnect()
                binding = expected
            print("window replacement, close and handle reuse PASS")
        stats = api("/state")["monitor"]["stats"]
        assert stats["real_click_attempts"] == stats["auto_next_runs"] == 0
        stop = el("emergency-stop")
        with p.expect_response("**/api/guard/stop") as stopped:
            stop.click()
        assert stopped.value.ok and api("/api/health")["estop"]
        p.once("dialog", lambda dialog: dialog.accept())
        with p.expect_response("**/api/guard/clear") as cleared:
            stop.click()
        health = api("/api/health")
        assert cleared.value.ok and not health["estop"] and health["execution_mode"] == "simulation"
        print("Emergency stop and confirmed simulation-only reset PASS")
        assert not errors,errors
        print('PASS',len(streams))
        browser.close()

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--port", required=True, type=int)
    run(parser.parse_args().port)

