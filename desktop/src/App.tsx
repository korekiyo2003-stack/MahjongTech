import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, on } from "./api";
import { markSeen, seenPosts, stampOf, useBoard } from "./board";
import { Backdrop } from "./components/Backdrop";
import { DesignPage } from "./components/DesignPage";
import { SERVERS, ServerPicker } from "./components/GameServers";
import { GlossaryPage } from "./components/GlossaryPage";
import { BoardCard, HomePage } from "./components/HomePage";
import { HudStudioPage } from "./components/HudStudioPage";
import { IconHeart, IconPlay, IconPower, IconRefresh, IconSquare } from "./components/Icons";
import { LogView } from "./components/LogView";
import { ModelsPage, type Download } from "./components/ModelsPage";
import { Modal } from "./components/Parts";
import { Pipeline } from "./components/Pipeline";
import { ReviewPage } from "./components/ReviewPage";
import { ServiceCard } from "./components/ServiceCard";
import { EnvPage, GamePage, SkinPage, StartPage, type Say } from "./components/SettingsPages";
import { NAV_GROUPS, SideLink, Sidebar } from "./components/Sidebar";
import { UpdatePrompt, UpdateWizard, useUpdate } from "./components/Update";
import { Spinner } from "./components/Spinner";
import { StatusBar } from "./components/StatusBar";
import { SupportPage } from "./components/SupportPage";
import { StartGuide, type GuideStep } from "./components/StartGuide";
import { StartupTimes } from "./components/StartupTimes";
import { TacticsPage } from "./components/TacticsPage";
import { Toasts, type Toast } from "./components/Toasts";
import { Mark } from "./Login";
import { setDesign, type Design } from "./design";
import type { ChainState, RuntimeState, Settings, Snapshot, Status, StepId } from "./types";
import { STEP_META, STEP_ORDER, btn } from "./ui";

type Run = { op: "up" | "down" | "start" | "stop"; step?: StepId };
const needsCert = (r: Run) => r.op === "up" || (r.op === "start" && (r.step === "relay" || r.step === "cert"));

export function App({ qq, online, onLogout }: { qq: string; online: boolean; onLogout: () => void }) {
  const [snap, setSnap] = useState<Snapshot | null>(null);
  const [failed, setFailed] = useState("");
  const [nav, setNav] = useState("home");
  const [now, setNow] = useState(Date.now());
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [logFor, setLogFor] = useState<StepId | null>(null);
  const [showMissing, setShowMissing] = useState(false);
  const [askCert, setAskCert] = useState<Run | null>(null);
  const [webChoice, setWebChoice] = useState<string>("");
  const [askGameMode, setAskGameMode] = useState<Run | null>(null);
  const [closing, setClosing] = useState(false);
  const [remember, setRemember] = useState(false);
  const [download, setDownload] = useState<Download | null>(null);
  const [reviewed, setReviewed] = useState(false);
  const main = useRef<HTMLElement>(null);
  const toastId = useRef(0);
  const started = useRef(false);
  const board = useBoard();

  const toast = useCallback<Say>((text, kind = "error") => {
    const id = ++toastId.current;
    setToasts((t) => [...t.slice(-3), { id, kind, text }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), kind === "error" ? 9000 : 5000);
  }, []);
  useEffect(() => {
    const failed = () => toast("主题已在本地应用，HUD 未确认同步，请检查设置文件和服务状态");
    window.addEventListener("hud-design-save-failed", failed);
    return () => window.removeEventListener("hud-design-save-failed", failed);
  }, [toast]);
  const up = useUpdate(toast);
  const settingsRevision = useRef(0);
  const snapshotRequest = useRef(0);
  const put = useCallback(<K extends keyof Snapshot>(key: K, value: Snapshot[K]) => {
    if (key === "settings") settingsRevision.current++;
    setSnap((s) => s && { ...s, [key]: value });
  }, []);
  const refreshSnapshot = useCallback((silent: boolean) => {
    const request = ++snapshotRequest.current;
    const revision = settingsRevision.current;
    if (!silent) setFailed("");
    api.snapshot().then((next) => {
      if (request !== snapshotRequest.current) return;
      // A slow environment refresh can finish after the user saved a different server.
      const keepSettings = revision !== settingsRevision.current;
      setSnap((prev) => prev && keepSettings ? { ...next, settings: prev.settings } : next);
    }, (e) => {
      if (!silent && request === snapshotRequest.current) setFailed(String(e));
    });
  }, []);
  const load = useCallback(() => refreshSnapshot(false), [refreshSnapshot]);

  const [hudRunning, setHudRunning] = useState(false);
  const [backendRunning, setBackendRunning] = useState(false);
  const [hudBusy, setHudBusy] = useState(false);

  useEffect(() => {
    load();
    api.hudState().then((h) => {
      setHudRunning(!!h?.running);
      setBackendRunning(!!h?.backend_running);
    }, () => {});
    if (!localStorage.getItem("mahjongtech.design")) {
      api.hudPreferences().then((h) => {
        const saved = h?.preferences?.design;
        if (saved && typeof saved === "object" && Object.keys(saved).length > 0) {
          setDesign(saved as Partial<Design>, false);
        }
      }, () => {});
    }
    const t = setInterval(() => setNow(Date.now()), 1000);
    const offs = [
      on<ChainState>("chain", (c) => {
        put("chain", c);
        if (!c.running) refreshSnapshot(true);
      }),
      on<Status>("status", (s) => put("status", s)),
      on<RuntimeState>("runtime", (r) => put("runtime", r)),
      on<Download>("model", setDownload),
      on<{ running: boolean; backend_running?: boolean; backend_port?: number }>("hud-state", (h) => {
        setHudRunning(!!h?.running);
        if (typeof h?.backend_running === "boolean") setBackendRunning(h.backend_running);
      }),
      on<{ op: Run["op"]; step?: StepId }>("ask-cert", (r) => setAskCert(r ?? { op: "up" })),
      on<{ kind?: "error" | "info"; text: string }>("toast", (m) => m?.text && toast(m.text, m.kind ?? "info")),
      on<null>("closing", () => setClosing(true)),
    ];
    return () => {
      clearInterval(t);
      offs.forEach((f) => f());
    };
  }, [load, put, toast, refreshSnapshot]);

  // ---------------------------------------------------------------- 操作
  // 网页版只在专用窗口里认证书，不用装
  const trusted = !!snap && (snap.settings.web || snap.status.trusted);
  const checkRuntime = useCallback((state: RuntimeState) => {
    if (state.running) {
      toast("正在准备运行环境，请稍后再试", "info");
      return false;
    }
    const missing = !!state.python_diagnosis || state.parts.some((p) => p.id !== "scripts" && p.state !== "ok");
    setShowMissing(missing);
    return !missing;
  }, [toast]);
  const go = useCallback((r: Run) => void api.run(r.op, r.step).catch((e) => toast(String(e))), [toast]);
  const run = useCallback(
    (op: Run["op"], step?: StepId) => {
      const r = { op, step };
      if (snap && (op === "up" || (op === "start" && ["env", "relay", "cert"].includes(step ?? ""))) && !checkRuntime(snap.runtime)) return;
      // P1-05: 新手首次点「全部启动」还没找到客户端时，提供三个区服与本机客户端入口
      if (op === "up" && snap && !snap.settings.web && snap.settings.launch_game && !snap.settings.game) {
        setWebChoice("");
        setAskGameMode(r);
        return;
      }
      if (needsCert(r) && !trusted) setAskCert(r);
      else go(r);
    },
    [trusted, snap, go, checkRuntime],
  );
  const prepareCapture = useCallback(async () => {
    if (!snap) return;
    if (!checkRuntime(snap.runtime)) return;
    let cur = snap;
    if (!cur.settings.collect_replays) {
      const saved = await api.save({ collect_replays: true });
      cur = { ...cur, settings: saved };
      put("settings", saved);
      toast("已开启「收录已结束的四人牌谱」开关", "info");
    }
    const curTrusted = cur.settings.web || cur.status.trusted;
    const relayOn = cur.status.services.find((s) => s.id === "relay")?.status === "running";
    if (!relayOn) {
      const r: Run = { op: "up" };
      if (!cur.settings.web && cur.settings.launch_game && !cur.settings.game) {
        setWebChoice("");
        setAskGameMode(r);
        return;
      }
      if (!curTrusted) setAskCert(r);
      else go(r);
    } else {
      const st = await api.refresh();
      put("status", st);
      toast("数据收录环境已就绪，正在后台监听四人牌谱", "info");
    }
  }, [snap, put, go, toast, checkRuntime]);
  const save = useCallback(
    (change: Partial<Settings>) => {
      settingsRevision.current++;
      setSnap((s) => s && { ...s, settings: { ...s.settings, ...change } });
      api.save(change).then(
        (s) => put("settings", s),
        (e) => {
          toast(String(e));
          load();
        },
      );
    },
    [put, toast, load],
  );
  // 勾了「登录后自动全部启动」：证书装好了才自动走，没装的要用户自己点。同时检测是否刚完成站内一键升级。
  useEffect(() => {
    if (!snap || started.current) return;
    started.current = true;
    const prev = localStorage.getItem("mahjongtech.ver");
    localStorage.setItem("mahjongtech.ver", snap.version);
    if (prev && prev !== snap.version) {
      toast(`已自动升级至 麻将科技 v${snap.version}，全部牌谱、模型与设置已保留`, "info");
    }
    if (checkRuntime(snap.runtime) && snap.settings.auto_up && trusted && !snap.chain.running) run("up");
  }, [snap, trusted, run, toast, checkRuntime]);

  // ---------------------------------------------------------------- 切换页面
  // P1-06: 只有在皮肤中继收到真实雀魂连接后才标记首次使用完成，避免先开游戏就误打勾
  const relayConnected = !!snap?.status.relay_connected;
  const [used, setUsed] = useState(() => localStorage.getItem("mahjongtech.used") === "1");
  useEffect(() => {
    if (!relayConnected) return;
    localStorage.setItem("mahjongtech.used", "1");
    setUsed(true);
  }, [relayConnected]);
  const page = nav.startsWith("service.") ? "service" : nav;
  useEffect(() => {
    if (page === "review") setReviewed(true);
  }, [page]);
  const select = (key: string) => {
    setNav(key);
    if (!key.startsWith("service.")) return void main.current?.scrollTo({ top: 0 });
    // 服务管理是一整页，三个入口滚到各自的位置
    requestAnimationFrame(() => requestAnimationFrame(() => (key === "service.pipeline" ? main.current?.scrollTo({ top: 0, behavior: "smooth" }) : main.current?.querySelector(`[data-anchor="${key}"]`)?.scrollIntoView({ block: "start", behavior: "smooth" }))));
  };
  const showLog = (id: StepId) => {
    setLogFor((cur) => (cur === id ? null : id));
    select("service.cards");
  };

  // ---------------------------------------------------------------- 更新后第一次打开，说一声
  const version = snap?.version;
  useEffect(() => {
    if (!version) return;
    const last = localStorage.getItem("mahjongtech.version");
    localStorage.setItem("mahjongtech.version", version);
    if (last && last !== version) toast(`已更新到 ${version}`, "info");
  }, [version, toast]);

  // ---------------------------------------------------------------- 没看过的公告
  const [seen, setSeen] = useState(seenPosts);
  const notices = board.board?.notices;
  const support = board.board?.support ?? null;
  const unread = notices?.filter((p) => !seen.includes(stampOf(p))).length ?? 0;
  useEffect(() => {
    if (page !== "home" || !unread || !notices) return;
    const t = setTimeout(() => {
      markSeen(notices);
      setSeen(notices.map(stampOf));
    }, 4000);
    return () => clearTimeout(t);
  }, [page, unread, notices]);

  if (!snap)
    return (
      <div className="grid h-screen place-items-center text-sm text-ink-3">
        <Backdrop />
        {failed ? (
          <div className="text-center">
            <p className="text-red-200">{failed}</p>
            <button className={`${btn.base} ${btn.secondary} mt-4`} onClick={load}>
              重试
            </button>
          </div>
        ) : (
          <p className="flex items-center gap-2">
            <Spinner />
            正在打开…
          </p>
        )}
      </div>
    );

  const { settings, chain, status, runtime, models } = snap;
  const launchServer = SERVERS.find(item => item.site === (webChoice || settings.site)) ?? SERVERS[0];
  const row = (id: StepId) => status.services.find((s) => s.id === id);
  const ids = STEP_ORDER.filter((id) => id !== "game" || settings.launch_game);
  // 网页版开没开只能从中继的连接看出来，所以不算进正常数
  const counted = ids.filter((id) => id !== "game" || !settings.web);
  const good = counted.filter((id) => row(id)?.status === "running").length;
  const bad = status.services.some((s) => s.status === "error") || !!chain.partial || chain.ok === false;
  const badge = chain.running
    ? { text: chain.op === "down" || chain.op === "stop" ? "停止中" : "启动中", cls: "bg-accent/15 text-accent-soft ring-accent/40" }
    : chain.partial
      ? { text: "部分就绪（悬浮窗待修）", cls: "bg-amber-400/15 text-amber-200 ring-amber-400/35" }
      : { text: `${good}/${counted.length} 正常`, cls: good === counted.length ? "bg-emerald-400/12 text-emerald-300 ring-emerald-400/30" : bad ? "bg-red-400/12 text-red-300 ring-red-400/30" : "bg-raised text-ink-3 ring-line" };
  const busyFor = (id: StepId) => {
    const s = chain.running ? chain.steps.find((x) => x.id === id) : undefined;
    return s?.state === "running" ? (chain.op === "down" || chain.op === "stop" ? "stop" : "start") : null;
  };
  const fix = (id: StepId) => select(id === "env" ? "env" : id === "game" ? "game" : id === "port" ? "service.ports" : "service.cards");
  const dot = (cls: string, title: string) => <span className={`size-2 rounded-full ${cls}`} title={title} />;
  const marks: Record<string, ReactNode> = {
    "service.pipeline": chain.running && <Spinner />,
    "service.cards": bad && dot("bg-red-400", "有一项异常"),
    env: runtime.running ? <Spinner /> : runtime.parts.some((p) => p.state !== "ok") && dot("bg-amber-400", "有组件需要安装"),
    game: !settings.web && !settings.game && dot("bg-amber-400", "还没设置客户端位置"),
    models: download && <Spinner />,
  };
  const groups = NAV_GROUPS.map((g) => ({ ...g, items: g.items.map((it) => ({ ...it, badge: marks[it.key] || undefined })) }));

  const diagnosis = runtime.python_diagnosis;
  const missing = runtime.parts.filter((p) => p.id !== "scripts" && p.state !== "ok");
  const envOk = !diagnosis && runtime.parts.every((p) => p.state === "ok");
  const guide: GuideStep[] = [
    {
      title: "检查运行环境",
      text: runtime.running ? "正在安装组件，可以先看看新闻。" : envOk ? "已检测到兼容的运行环境。" : "已自动检测本机环境，查看缺失组件后可自行选择安装。",
      done: envOk,
      action: runtime.running ? "查看进度" : "查看检测结果",
      run: () => select("env"),
    },
    { title: "选择启动方式", text: !settings.launch_game ? "已选择手动打开游戏。" : settings.web ? "已选择网页版。" : "自动查找 Steam 客户端，也可以手动选择，或者改用网页版。", done: !settings.launch_game || settings.web || !!settings.game, action: "去设置", run: () => select("game") },
    { title: "全部启动", text: settings.launch_game ? "启动皮肤中继并打开雀魂。首次连接成功后会自动打勾。" : "启动皮肤中继后，请手动打开雀魂。首次连接成功后会自动打勾。", done: used, action: "全部启动", run: () => run("up") },
  ];

  const leave = (how: "quit" | "minimize") => {
    if (remember) save({ exit: how });
    setClosing(false);
    void api.leave(how);
  };

  return (
    <div className="flex h-screen flex-col">
      <Backdrop />
      <header data-tauri-drag-region className="flex items-center gap-4 border-b border-line-soft bg-canvas/70 py-3 pr-[9.75rem] pl-6 whitespace-nowrap backdrop-blur">
        <button className="flex shrink-0 items-center gap-2.5" onClick={() => select("home")} title="回到首页">
          <Mark />
          <span className="text-left">
            <h1 className="text-[15px] leading-5 font-semibold text-ink">Q群592911491</h1>
            <span className="block text-[11px] leading-4 text-ink-4">麻将科技 · 消费端</span>
          </span>
        </button>
        <button onClick={() => select("service.pipeline")} className={`shrink-0 rounded-full px-2.5 py-0.5 text-xs font-medium ring-1 transition-colors duration-300 ${badge.cls}`} title="查看服务状态">
          {badge.text}
        </button>
        <div data-tauri-drag-region className="ml-auto flex shrink-0 items-center gap-2">
          <label className="mr-1 hidden cursor-pointer items-center gap-1.5 text-sm text-ink-3 hover:text-ink-2 md:flex" title="全部启动时，皮肤中继启动之后接着打开雀魂">
            <input type="checkbox" className="accent-[var(--color-accent)]" checked={settings.launch_game} onChange={(e) => save({ launch_game: e.target.checked })} />
            打开雀魂
          </label>
          <button className={`${btn.base} ${btn.primary}`} disabled={chain.running} onClick={() => run("up")} data-testid="up">
            {chain.running && chain.op === "up" ? <Spinner /> : <IconPlay />}
            全部启动
          </button>
          <button className={`${btn.base} ${btn.secondary}`} disabled={chain.running} onClick={() => run("down")} data-testid="down">
            {chain.running && chain.op === "down" ? <Spinner /> : <IconSquare className="size-3" />}
            全部停止
          </button>
          <button
            className={`${btn.base} ${btn.secondary}`}
            disabled={hudBusy}
            onClick={() => {
              if (!hudRunning && !checkRuntime(runtime)) return;
              setHudBusy(true);
              const req = hudRunning ? api.closeHud().then(() => setHudRunning(false)) : api.openHud().then((r) => setHudRunning(!!r?.running));
              req.catch((e) => toast(String(e))).finally(() => setHudBusy(false));
            }}
            title={hudRunning ? "关闭实时悬浮窗 (HUD)" : "打开实时悬浮窗 (HUD)"}
            data-testid="hud-toggle"
          >
            {hudBusy ? <Spinner /> : <span className={`size-2 rounded-full ${hudRunning ? "bg-emerald-400" : "bg-ink-4"}`} />}
            {hudRunning ? "关闭悬浮窗" : "打开悬浮窗 (HUD)"}
          </button>
          <span className="mx-1 h-5 w-px bg-line" />
          <button className={`${btn.base} ${btn.ghost} px-2`} onClick={() => api.refresh().then((s) => put("status", s), (e) => toast(String(e)))} title="立即刷新状态">
            <IconRefresh className="size-4" />
          </button>
          <button className={`${btn.base} ${btn.ghost} px-2 hover:!text-red-300`} onClick={() => (row("relay")?.status === "running" && settings.exit === "ask" ? setClosing(true) : void api.leave(row("relay")?.status === "running" && settings.exit === "minimize" ? "minimize" : "quit"))} title="退出">
            <IconPower />
          </button>
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        <Sidebar groups={groups} active={nav} onSelect={select} top={<BoardCard state={board} unread={unread} active={page === "home"} onOpen={() => select("home")} />} bottom={<SideLink icon={<IconHeart />} label={support?.title || "支持作者"} active={page === "support"} onClick={() => select("support")} />} />
        <main ref={main} className={`min-w-0 flex-1 px-6 py-5 ${page === "review" ? "min-h-0" : "overflow-y-auto"}`}>
          {reviewed && (
            <div className={`mx-auto h-full max-w-[110rem] ${page === "review" ? "" : "hidden"}`}>
              <ReviewPage
                onToast={toast}
                onModels={() => select("models")}
                visible={page === "review"}
                settings={settings}
                status={status}
                runtime={runtime}
                chain={chain}
                onPrepareCapture={prepareCapture}
                onOpenEnv={() => select("env")}
              />
            </div>
          )}
          <div className={`mx-auto max-w-[110rem] ${page === "review" ? "hidden" : ""}`}>
            {page === "home" && (
              <HomePage
                state={board}
                guide={guide.some((g) => !g.done) && <StartGuide steps={guide} />}
                up={up}
                chain={chain}
                gameNeedsRestart={!!status.game_needs_restart}
                onRetry={() => run("up")}
                onOpenEnv={() => select("env")}
                onFixStep={(id) => fix(id)}
                onOpenHud={() => checkRuntime(runtime) && void api.openHud().then((r) => setHudRunning(!!r?.running)).catch((e) => toast(String(e)))}
                onReport={() => void api.report().then((p) => toast(`已导出脱敏诊断报告：${p}`, "info")).catch((e) => toast(String(e)))}
                onToast={toast}
              />
            )}
            {page === "service" && (
              <div className="flex flex-col gap-5 pb-6" data-testid="service-page">
                <div data-anchor="service.pipeline">
                  <Pipeline chain={chain} services={status.services} settings={settings} now={now} onRetry={() => run("up")} onFix={fix} onShowLog={showLog} />
                </div>
                <div data-anchor="service.ports" className="scroll-mt-5">
                  <StartupTimes chain={chain} status={status} settings={settings} ids={ids} now={now} onPort={(port) => save({ port })} />
                </div>
                <section data-anchor="service.cards" className="scroll-mt-5">
                  <div className="mb-3 flex items-baseline gap-3">
                    <h2 className="term-title">服务状态</h2>
                    <span className="ml-auto text-xs text-ink-4">运行环境和皮肤中继可以展开日志</span>
                  </div>
                  <div className="grid grid-cols-[repeat(auto-fill,minmax(15.5rem,1fr))] gap-4">
                    {STEP_ORDER.map((id) => (
                      <ServiceCard
                        key={id}
                        id={id}
                        row={row(id)}
                        busy={busyFor(id)}
                        locked={chain.running}
                        selected={logFor === id}
                        now={now}
                        onToggleLog={() => setLogFor((cur) => (cur === id ? null : id))}
                        onAction={(a) => run(a, id)}
                        extra={
                          id === "env" ? { label: "管理环境", title: "检查、安装和修复", run: () => select("env") }
                          : id === "port" ? { label: "修改端口", title: "换一个端口并保存", run: () => select("service.ports") }
                          : id === "cert" ? (trusted ? { label: "管理证书", title: "查看或移除", run: () => select("env") } : { label: "安装证书", title: "先看说明再安装", run: () => run("start", "cert") })
                          : undefined
                        }
                      />
                    ))}
                  </div>
                  {logFor && <LogView service={logFor} name={STEP_META[logFor].name} onClose={() => setLogFor(null)} />}
                </section>
              </div>
            )}
            {page === "game" && <GamePage settings={settings} row={row("game")} locked={chain.running} onSettings={(s) => put("settings", s)} onToast={toast} />}
            {page === "env" && <EnvPage onSync={load} runtime={runtime} settings={settings} trusted={status.trusted} locked={chain.running} onRuntime={(r) => { put("runtime", r); api.refresh().then((s) => put("status", s), () => {}); }} onSave={save} onCert={() => run("start", "cert")} onModels={() => select("models")} onGame={() => select("game")} onToast={toast} />}
            {page === "skin" && <SkinPage settings={settings} relay={row("relay")} onSave={save} onStart={() => run("start", "relay")} />}
            {page === "hud" && <HudStudioPage onToast={toast} onOpenDesign={() => select("design")} onOpenReview={() => select("review")} hudRunning={hudRunning} />}
            {page === "design" && <DesignPage onToast={toast} onOpenHudStudio={() => select("hud")} />}
            {page === "start" && <StartPage onSteam={()=>void load()} settings={settings} version={snap.version} qq={qq} up={up} onSave={save} onLogout={onLogout} />}
            {page === "tactics" && (
              <TacticsPage
                settings={settings}
                status={status}
                runtime={runtime}
                chain={chain}
                onPrepareCapture={prepareCapture}
                onOpenEnv={() => select("env")}
                onToast={toast}
              />
            )}
            {page === "models" && <ModelsPage state={board} installed={models} download={download} onInstalled={(m) => put("models", m)} onDownload={setDownload} onToast={toast} onReview={() => select("review")} />}
            {page === "glossary" && <GlossaryPage />}
            {page === "support" && <SupportPage support={support} onToast={toast} />}
          </div>
        </main>
      </div>

      <StatusBar
        ids={STEP_ORDER}
        rows={status.services}
        chain={chain}
        checked={status.checked_ms}
        now={now}
        qq={qq}
        version={snap.version}
        fresh={up.state?.newer ? (up.state.ready === up.state.latest ? `${up.state.latest} 已下载，点这里安装` : `有新版 ${up.state.latest}`) : ""}
        online={online}
        group={board.board?.settings.group ?? ""}
        backendRunning={backendRunning}
        hudRunning={hudRunning}
        onSelect={select}
        onFolder={() => void api.open(runtime.folder).catch((e) => toast(String(e)))}
        onLogout={onLogout}
      />

      {showMissing && !runtime.running && (diagnosis || missing.length > 0) && (
        <Modal title="需要补充运行环境" onClose={() => setShowMissing(false)}>
          <div className="flex flex-col gap-4" data-testid="runtime-missing-dialog">
            <h2 className="text-base font-semibold text-ink">{diagnosis?.message ?? "部分组件缺失或版本不兼容。"}</h2>
            {diagnosis ? diagnosis.missing.length > 0 && (
              <ul className="list-disc break-all pl-5 text-sm text-ink selectable">
                {diagnosis.missing.slice(0, 4).map((name) => <li key={name}>{name}</li>)}
                {diagnosis.missing.length > 4 && <li>另有 {diagnosis.missing.length - 4} 项，可在环境管理中心查看全部。</li>}
              </ul>
            ) : (
              <ul className="list-disc pl-5 text-sm text-ink">{missing.map((part) => <li key={part.id}>{part.name}</li>)}</ul>
            )}
            <p className="text-sm text-ink-2">可以准备好本机环境后重新检测，也可以在环境管理中心选择安装独立沙盒。现有 Python 保持不变。</p>
            <div className="flex justify-end gap-2">
              <button className={btn.base + " " + btn.secondary} onClick={() => setShowMissing(false)}>暂不处理</button>
              <button className={btn.base + " " + btn.primary} onClick={() => { setShowMissing(false); select("env"); }}>查看环境</button>
            </div>
          </div>
        </Modal>
      )}
      {askGameMode && (
        <Modal title="选择游玩方式" onClose={() => setAskGameMode(null)}>
          <div className="p-6" data-testid="game-mode-dialog">
            <h2 className="text-base font-semibold text-ink">还没找到雀魂客户端，要用哪种方式游玩？</h2>
            <p className="mt-2 text-sm leading-6 text-ink-2">选择账号所在区服，或在下方查找本机客户端。之后可以在「游戏与地址」中更改。</p>
            <div className="mt-4">
              <ServerPicker value={launchServer.site} onSelect={server => server && setWebChoice(server.site)} />
            </div>
            <div className="mt-4 grid gap-2.5">
              <button
                type="button"
                className={`${btn.base} ${btn.primary} w-full justify-start !px-4 !py-3 text-left`}
                onClick={() => {
                  const r = askGameMode;
                  setAskGameMode(null);
                  void api.save({ web: true, site: launchServer.site }).then((s) => {
                    put("settings", s);
                    go(r);
                  }, (e) => toast(String(e)));
                }}
              >
                <span>
                  <span className="block font-semibold">使用{launchServer.name}网页版</span>
                  <span className="block text-xs font-normal text-white/80">在独立浏览器中打开 {launchServer.site}</span>
                </span>
              </button>
              <button
                type="button"
                className={`${btn.base} ${btn.secondary} w-full justify-start !px-4 !py-3 text-left`}
                onClick={() => {
                  setAskGameMode(null);
                  select("game");
                }}
              >
                <span>
                  <span className="block font-semibold">我有 Steam / 本机雀魂客户端，去查找或选择路径</span>
                  <span className="block text-xs font-normal text-ink-3">支持全盘自动扫描或手动选中 Jantama_MahjongSoul.exe</span>
                </span>
              </button>
              <button
                type="button"
                className={`${btn.base} ${btn.ghost} w-full justify-start !px-4 !py-2.5 text-left`}
                onClick={() => {
                  const r = askGameMode;
                  setAskGameMode(null);
                  void api.save({ launch_game: false }).then((s) => {
                    put("settings", s);
                    if (trusted) go(r);
                    else setAskCert(r);
                  }, (e) => toast(String(e)));
                }}
              >
                <span>先只启动皮肤中继和悬浮窗（游戏我自己开）</span>
              </button>
            </div>
          </div>
        </Modal>
      )}
      {askCert && (
        <Modal title="安装本机证书" onClose={() => setAskCert(null)}>
          <div className="p-6" data-testid="cert-dialog">
            <h2 className="text-base font-semibold text-ink">需要先安装一份本机证书</h2>
            <p className="mt-3 text-sm leading-6 text-ink-2">皮肤中继要换皮肤，就得看到雀魂的加密连接。为此需要让 Windows 信任一份证书：</p>
            <ul className="mt-2 grid list-disc gap-1.5 pl-5 text-[13.5px] leading-6 text-ink-2">
              <li>证书在你的电脑上生成，每台电脑都不一样，私钥不会离开这台电脑。</li>
              <li>中继只处理雀魂的连接，其他网站和软件不经过它。</li>
              <li>装上以后，能读到本机私钥的程序就有可能冒充网站。所以不用时可以在「运行环境」里移除。</li>
            </ul>
            <p className="mt-3 text-sm leading-6 text-ink-3">点继续后，Windows 会问一次管理员许可。</p>
            <div className="mt-5 flex justify-end gap-2">
              <button className={`${btn.base} ${btn.ghost}`} onClick={() => setAskCert(null)}>
                取消
              </button>
              <button
                className={`${btn.base} ${btn.primary}`}
                onClick={() => {
                  go(askCert);
                  setAskCert(null);
                }}
              >
                同意并继续
              </button>
            </div>
          </div>
        </Modal>
      )}
      <UpdatePrompt auto={settings.auto_update} up={up} />
      <UpdateWizard up={up} />
      {closing && (
        <Modal title="退出麻将科技" onClose={() => setClosing(false)}>
          <div className="p-6">
            <h2 className="text-base font-semibold text-ink">皮肤中继还开着</h2>
            <p className="mt-2 text-sm leading-6 text-ink-3">退出会先停掉中继，正在打的对局会断开重连一次。最小化的话中继继续开着。</p>
            <label className="mt-4 flex items-center gap-2 text-sm text-ink-2">
              <input type="checkbox" className="accent-[var(--color-accent)]" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
              以后都这样，不再问
            </label>
            <div className="mt-5 flex justify-end gap-2">
              <button className={`${btn.base} ${btn.ghost}`} onClick={() => setClosing(false)}>
                取消
              </button>
              <button className={`${btn.base} ${btn.secondary}`} onClick={() => leave("minimize")}>
                最小化
              </button>
              <button className={`${btn.base} ${btn.danger}`} onClick={() => leave("quit")}>
                停止并退出
              </button>
            </div>
          </div>
        </Modal>
      )}
      <Toasts items={toasts} onDismiss={(id) => setToasts((t) => t.filter((x) => x.id !== id))} />
    </div>
  );
}
