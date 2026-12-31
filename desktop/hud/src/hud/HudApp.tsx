import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { IconError, IconRunning } from "../components/Icons";
import { type Toast } from "../components/Toasts";
import type { ExecutionChannelInfo } from "../types";
import { SEAT_WIND, formatAction, formatTile, parseHudSnapshot } from "./hudParser";
import {
  DESIGN_THEMES,
  HUD_STYLE_PRESETS,
  applyHudThemeToDocument,
  resolveHudSkinConfig,
} from "./hudThemes";
import type {
  HudLaunchConfig,
  HudPreferences,
  HudSkinMode,
  HudSnapshot,
  HudStartupMode,
  HudStyleId,
  HudWatchConfig,
  HudWindowLayout,
} from "./types";

const DEFAULT_LAUNCH: HudLaunchConfig = {
  startup_mode: "clickable",
  close_behavior: "hide",
  dock_preset: "auto",
  auto_open_with_services: true,
};

const DEFAULT_WATCH: HudWatchConfig = {
  show_scores_bar: true,
  show_dora: true,
  show_hand: true,
  show_rivers: true,
  show_shanten: true,
  show_tenpai_risk: true,
  show_defense: true,
  show_action_scores: true,
  show_efficiency: true,
  show_ev_ranking: true,
  show_controls: true,
  show_auto_next: true,
  show_anomalies: true,
};

const DEFAULT_PREFS: HudPreferences = {
  schema: 2,
  hud_style: "classic",
  window_layout: 1,
  skin_mode: "follow_console",
  sync_design_library: true,
  opacity: 0.92,
  always_on_top: true,
  default_click_through: false,
  compact_mode: false,
  show_table_panel: true,
  launch: DEFAULT_LAUNCH,
  watch: DEFAULT_WATCH,
};

function readInitialPane(): "all" | "risk" | "decision" | "table" {
  if (typeof window === "undefined") return "all";
  const p = new URLSearchParams(window.location.search).get("pane");
  if (p === "risk" || p === "decision" || p === "table") return p;
  return "all";
}

function ProgressRow({
  label,
  valueText,
  pct,
  barClass,
  subText,
}: {
  label: string;
  valueText: string;
  pct: number;
  barClass: string;
  subText?: string;
}) {
  const widthPct = Math.max(2, Math.min(100, Math.round(pct)));
  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-center justify-between gap-2 text-[11px] leading-tight">
        <span className="truncate font-medium text-ink">
          {label}
          {subText ? <span className="ml-1 text-[10px] font-normal text-ink-3">{subText}</span> : null}
        </span>
        <span className="shrink-0 font-mono text-[11px] tabular-nums text-ink-2">{valueText}</span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-canvas/85 ring-1 ring-white/5">
        <div className={`h-full rounded-full transition-all duration-200 ${barClass}`} style={{ width: `${widthPct}%` }} />
      </div>
    </div>
  );
}

export function HudApp() {
  const [snap, commitSnap] = useState<HudSnapshot | null>(null);
  const setSnap = useCallback((next: HudSnapshot) => {
    commitSnap(prev => {
      if (!prev) return next;
      const boot = (next.hud_boot ?? 0) - (prev.hud_boot ?? 0);
      if (boot) return boot > 0 ? next : prev;
      const revision = (next.hud_revision ?? next.seq) - (prev.hud_revision ?? prev.seq);
      if (revision) return revision > 0 ? next : prev;
      return (next.server_ts_ms ?? 0) >= (prev.server_ts_ms ?? 0) ? next : prev;
    });
  }, []);
  const [showReceipts, setShowReceipts] = useState(false);
  const [metric,setMetric]=useState<"prob"|"ev"|"risk">("prob");
  const [channel, setChannel] = useState<ExecutionChannelInfo | null>(null);
  const [sseState, setSseState] = useState<"connecting" | "open" | "closed">("connecting");
  const [busyControl, setBusyControl] = useState(false);
  const [guardBusy, setGuardBusy] = useState(false);
  const guardStopped = snap?.guard?.emergency_stopped === true;
  const [toasts, setToasts] = useState<Toast[]>([]);

  // 悬浮窗状态 & 多窗分屏（1/2/3 HUD）
  const [paneMode, setPaneMode] = useState<"all" | "risk" | "decision" | "table">(readInitialPane);
  const [prefs, setPrefs] = useState<HudPreferences>(DEFAULT_PREFS);
  const [bgImageUrl, setBgImageUrl] = useState<string | null>(null);
  const lastPrefsUpdatedRef = useRef<number>(0);
  const lastSyncedStartupModeRef = useRef<string | null>(null);

  const [alwaysOnTop, setAlwaysOnTop] = useState(true);
  const [opacity, setOpacity] = useState(0.92);
  const [clickThrough, setClickThrough] = useState(false);
  const [minimized, setMinimized] = useState(false);
  const [hiddenPreview, setHiddenPreview] = useState(false);
  const interactiveHoverRef = useRef(false);
  const interactivePingRef = useRef<number | null>(null);
  const draggingRef = useRef(false);

  const [limitDraft, setLimitDraft] = useState("");
  const [autoNextDrawerOpen, setAutoNextDrawerOpen] = useState(false);
  const [styleDrawerOpen, setStyleDrawerOpen] = useState(false);
  const [autoNextBusy, setAutoNextBusy] = useState(false);
  const [probingVision, setProbingVision] = useState(false);

  // 实时决策与引擎/策略切换
  const [decidingNow, setDecidingNow] = useState(false);
  const [togglingExecMode, setTogglingExecMode] = useState(false);
  const [switchingStrategy, setSwitchingStrategy] = useState(false);
  const [switchingModel, setSwitchingModel] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
  const [sseEpoch, setSseEpoch] = useState(0);
  const [decideError, setDecideError] = useState<string | null>(null);
  const [instantDecision, setInstantDecision] = useState<{
    best_action: string;
    shanten: number | null;
    ukeire: number | null;
    ev: number | null;
    q_raw: number | null;
    latency_ms: number | null;
    executed?: boolean;
  } | null>(null);

  const pushToast = useCallback((text: string, variant: "error" | "success" = "error") => {
    const id = Date.now() + Math.floor(Math.random() * 1000);
    setToasts((prev) => [...prev.slice(-2), { id, text, variant }]);
    setTimeout(() => setToasts((prev) => prev.filter((x) => x.id !== id)), 4500);
  }, []);

  const fetchChannel = useCallback(async () => {
    try {
      const r = await fetch("/api/channel");
      if (r.ok) {
        setChannel((await r.json()) as ExecutionChannelInfo);
      }
    } catch {
      /* ignore transient fetch failures */
    }
  }, []);

  const fetchFullPrefs = useCallback(async () => {
    try {
      const r = await fetch("/api/hud/preferences");
      if (!r.ok) return;
      const body = (await r.json()) as { ok?: boolean; preferences?: HudPreferences };
      if (body?.preferences) {
        setPrefs(body.preferences);
        const { skin } = resolveHudSkinConfig(body.preferences);
        const img = skin?.bgImage ?? body.preferences.design?.bgImage;
        setBgImageUrl(typeof img === "string" && img.startsWith("data:") ? img : null);
      }
    } catch {
      /* ignore */
    }
  }, []);

  useEffect(() => {
    let alive = true;
    let reconnectTimer: number | null = null;
    let lastPush = Date.now();
    let polling = false;
    const fetchState = () => {
      if (polling) return;
      polling = true;
      return fetch("/api/state", {cache: "no-store", signal: AbortSignal.timeout(3500)})
        .then((r) => (r.ok ? r.json() : null))
        .then((data) => {
          if (alive && data) setSnap(data as HudSnapshot);
        })
        .catch(() => {})
        .finally(() => { polling = false; });
    };

    void fetchState();
    void fetchChannel();
    void fetchFullPrefs();
    const chTimer = setInterval(() => {
      void fetchChannel();
      if (es.readyState === EventSource.OPEN && Date.now() - lastPush > 14000) {
        setSseState("connecting");
        es.close();
        setSseEpoch(n => n + 1);
      } else if (es.readyState !== EventSource.OPEN) {
        void fetchState();
      }
    }, 4000);

    const es = new EventSource("/api/state/stream");
    es.onopen = () => {
      if (!alive) return;
      lastPush = Date.now();
      setSseState("connecting");
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      void fetchState();
      void fetchChannel();
      void fetchFullPrefs();
    };
    es.onerror = () => {
      if (!alive) return;
      const closed = es.readyState === EventSource.CLOSED;
      setSseState(closed ? "closed" : "connecting");
      if (reconnectTimer === null) {
        reconnectTimer = window.setTimeout(() => {
          reconnectTimer = null;
          if (alive && es.readyState !== EventSource.OPEN) {
            setSseEpoch((n) => n + 1);
          }
        }, closed ? 2500 : 6000);
      }
    };
    const handleState = (ev: MessageEvent<string>) => {
      try {
        const parsedSnap = JSON.parse(ev.data) as HudSnapshot;
        if (alive && parsedSnap.hud_link) { lastPush = Date.now(); setSseState("open"); setSnap(parsedSnap); }
      } catch {
        /* ignore malformed chunk */
      }
    };
    es.addEventListener("state", handleState as EventListener);
    es.onmessage = handleState;

    const handleOnline = () => {
      if (alive) setSseEpoch((n) => n + 1);
    };
    window.addEventListener("online", handleOnline);

    if (window.hudOverlay?.getState) {
      window.hudOverlay
        .getState()
        .then((s) => {
          if (!alive) return;
          setAlwaysOnTop(s.alwaysOnTop);
          setOpacity(s.opacity);
          setClickThrough(s.clickThrough);
          if (typeof s.minimized === "boolean") setMinimized(s.minimized);
          if (typeof s.hidden === "boolean") setHiddenPreview(s.hidden);
          if (s.pane === "risk" || s.pane === "decision" || s.pane === "table" || s.pane === "all") {
            setPaneMode(s.pane);
          }
        })
        .catch(() => {});
    }

    const unsubOverlay = window.hudOverlay?.onStateChange?.((s) => {
      if (!alive) return;
      setAlwaysOnTop(s.alwaysOnTop);
      setOpacity(s.opacity);
      setClickThrough(s.clickThrough);
      if (typeof s.minimized === "boolean") setMinimized(s.minimized);
      if (typeof s.hidden === "boolean") setHiddenPreview(s.hidden);
      if (s.pane === "risk" || s.pane === "decision" || s.pane === "table" || s.pane === "all") {
        setPaneMode(s.pane);
      }
    });

    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.altKey && ev.shiftKey && ev.key.toLowerCase() === "o") {
        setHiddenPreview((prev) => !prev);
      }
    };
    window.addEventListener("keydown", onKeyDown);

    return () => {
      alive = false;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      clearInterval(chTimer);
      es.close();
      unsubOverlay?.();
      window.removeEventListener("online", handleOnline);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [fetchChannel, fetchFullPrefs, sseEpoch]);

  // 同步后端设计库、独立 HUD 皮肤、启动与监视项配置（含多窗布局联动）
  useEffect(() => {
    const incoming = snap?.hud_preferences;
    if (!incoming) return;
    const rev = Number(incoming.updated_ms ?? 0);
    setPrefs((prev) => {
      const merged: HudPreferences = {
        ...prev,
        ...incoming,
        design: { ...(prev.design || {}), ...(incoming.design || {}) },
        hud_skin: { ...(prev.hud_skin || {}), ...(incoming.hud_skin || {}) },
        launch: { ...DEFAULT_LAUNCH, ...(prev.launch || {}), ...(incoming.launch || {}) },
        watch: { ...DEFAULT_WATCH, ...(prev.watch || {}), ...(incoming.watch || {}) },
      };
      return merged;
    });
    const { skin } = resolveHudSkinConfig(incoming);
    if (skin?.hasBgImage && rev > lastPrefsUpdatedRef.current) {
      void fetchFullPrefs();
    } else if (!skin?.hasBgImage && !skin?.bgImage) {
      setBgImageUrl(null);
    }
    if (rev > lastPrefsUpdatedRef.current) {
      lastPrefsUpdatedRef.current = rev;
      if (window.hudOverlay?.setWindowLayout && incoming.window_layout) {
        window.hudOverlay.getState?.().then((st) => {
          if (st.windowLayout && st.windowLayout !== incoming.window_layout) {
            void window.hudOverlay?.setWindowLayout?.(incoming.window_layout);
          }
        }).catch(() => {});
      }
      if (typeof incoming.opacity === "number") {
        setOpacity(incoming.opacity);
        void window.hudOverlay?.setOpacity?.(incoming.opacity);
      }
      if (typeof incoming.always_on_top === "boolean") {
        setAlwaysOnTop(incoming.always_on_top);
        void window.hudOverlay?.setAlwaysOnTop?.(incoming.always_on_top);
      }
      const nextStartup = incoming.launch?.startup_mode;
      if (nextStartup && nextStartup !== lastSyncedStartupModeRef.current) {
        lastSyncedStartupModeRef.current = nextStartup;
        setClickThrough(nextStartup !== "clickable");
        if (window.hudOverlay?.setStartupMode) {
          void window.hudOverlay.setStartupMode(nextStartup);
        } else {
          void window.hudOverlay?.setIgnoreMouseEvents?.(nextStartup !== "clickable");
        }
      }
    }
  }, [snap?.hud_preferences, fetchFullPrefs]);

  // 将设计库主题、质感、圆角、牌面注入文档根节点
  useEffect(() => {
    applyHudThemeToDocument(prefs, prefs.design);
  }, [prefs]);

  useEffect(() => {
    const overlay = window.hudOverlay;
    if (!overlay?.setInteractiveZoneHover) return;

    const INTERACTIVE_SEL = "button, select, input, a, label, .hud-drag, [data-interactive='true']";

    const stopPing = () => {
      if (interactivePingRef.current !== null) {
        window.clearInterval(interactivePingRef.current);
        interactivePingRef.current = null;
      }
    };

    const setHoverState = (next: boolean) => {
      if (next) {
        if (!interactiveHoverRef.current) {
          interactiveHoverRef.current = true;
          overlay.setInteractiveZoneHover?.(true);
        }
        if (interactivePingRef.current === null) {
          interactivePingRef.current = window.setInterval(() => {
            if (interactiveHoverRef.current) {
              overlay.setInteractiveZoneHover?.(true);
            }
          }, 180);
        }
      } else {
        stopPing();
        if (interactiveHoverRef.current) {
          interactiveHoverRef.current = false;
          overlay.setInteractiveZoneHover?.(false);
        }
      }
    };

    const handleMove = (ev: MouseEvent) => {
      const target = ev.target;
      const isInteractive = target instanceof Element && Boolean(target.closest(INTERACTIVE_SEL));
      setHoverState(isInteractive);
    };

    const handleLeave = () => setHoverState(false);
    const handleBlur = () => {
      if (document.activeElement instanceof HTMLSelectElement) return;
      setHoverState(false);
    };
    const stopNativeDrag = () => {
      if (draggingRef.current) {
        draggingRef.current = false;
        overlay.endDrag?.();
      }
    };

    document.addEventListener("mousemove", handleMove, true);
    document.addEventListener("mouseleave", handleLeave);
    window.addEventListener("blur", handleBlur);
    window.addEventListener("pointerup", stopNativeDrag);
    window.addEventListener("pointercancel", stopNativeDrag);

    return () => {
      stopPing();
      stopNativeDrag();
      document.removeEventListener("mousemove", handleMove, true);
      document.removeEventListener("mouseleave", handleLeave);
      window.removeEventListener("blur", handleBlur);
      window.removeEventListener("pointerup", stopNativeDrag);
      window.removeEventListener("pointercancel", stopNativeDrag);
      if (interactiveHoverRef.current) {
        interactiveHoverRef.current = false;
        overlay.setInteractiveZoneHover?.(false);
      }
    };
  }, []);

  const syncInteractiveRects = useCallback(() => {
    const overlay = window.hudOverlay;
    if (!overlay?.setInteractiveRects) return;
    const nodes = document.querySelectorAll("[data-hud-interactive='true']");
    const rects: Array<{ x: number; y: number; w: number; h: number }> = [];
    nodes.forEach((node) => {
      const r = node.getBoundingClientRect();
      if (r.width >= 4 && r.height >= 4) {
        rects.push({
          x: Math.round(r.left),
          y: Math.round(r.top),
          w: Math.round(r.width),
          h: Math.round(r.height),
        });
      }
    });
    overlay.setInteractiveRects(rects);
  }, []);

  useEffect(() => {
    if (!window.hudOverlay?.setInteractiveRects) return;
    const raf = window.requestAnimationFrame(() => syncInteractiveRects());
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => syncInteractiveRects()) : null;
    if (ro) {
      document.querySelectorAll("[data-hud-interactive='true']").forEach((el) => ro.observe(el));
    }
    const onWinResize = () => syncInteractiveRects();
    window.addEventListener("resize", onWinResize);
    return () => {
      window.cancelAnimationFrame(raf);
      ro?.disconnect();
      window.removeEventListener("resize", onWinResize);
    };
  }, [
    syncInteractiveRects,
    minimized,
    hiddenPreview,
    autoNextDrawerOpen,
    styleDrawerOpen,
    paneMode,
    prefs.hud_style,
    prefs.window_layout,
    prefs.skin_mode,
    prefs.watch,
    snap?.monitor?.auto_next?.active,
    snap?.anomalies?.has_anomaly,
    instantDecision,
  ]);

  const patchHudPrefs = async (patch: Record<string, unknown>, okToast?: string) => {
    try {
      const res = await fetch("/api/hud/preferences", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      const body = (await res.json()) as { ok?: boolean; preferences?: HudPreferences };
      if (!res.ok || !body?.preferences) throw new Error("HUD HTTP "+res.status);
      if (body.preferences) {
        lastPrefsUpdatedRef.current = Number(body.preferences.updated_ms ?? Date.now());
        setPrefs(body.preferences);
        if (okToast) pushToast(okToast, "success");
      }
    } catch (err) {
      pushToast(`更新 HUD 外观失败：${err instanceof Error ? err.message : String(err)}`, "error");
    }
  };

  const handleSetWindowLayout = async (nextLayout: HudWindowLayout) => {
    await patchHudPrefs({ window_layout: nextLayout, window_count: nextLayout }, `已切换为 ${nextLayout} 窗 HUD 布局`);
    if (window.hudOverlay?.setWindowLayout) {
      await window.hudOverlay.setWindowLayout(nextLayout);
    } else {
      setPaneMode(nextLayout === 1 ? "all" : paneMode);
    }
  };

  const handleTakeover = async () => {
    setBusyControl(true);
    try {
      const res = await fetch("/api/control/takeover", { method: "POST" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const next = (await res.json()) as HudSnapshot;
      setSnap(next);
      pushToast("已执行人工接管（脚本下次动作将收到 409）", "success");
    } catch (err) {
      pushToast(`接管失败：${err instanceof Error ? err.message : String(err)}`, "error");
    } finally {
      setBusyControl(false);
    }
  };

  const handleHandback = async () => {
    setBusyControl(true);
    try {
      const res = await fetch("/api/hud/handback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const body = (await res.json()) as { ok: boolean; restored: boolean };
      if (body.restored) {
        pushToast("已交还控制权给脚本，托管恢复", "success");
      } else {
        pushToast("无可恢复的脚本租约", "error");
      }
    } catch (err) {
      pushToast(`交还失败：${err instanceof Error ? err.message : String(err)}`, "error");
    } finally {
      setBusyControl(false);
    }
  };

  const toggleTopmost = async () => {
    const next = !alwaysOnTop;
    setAlwaysOnTop(next);
    if (window.hudOverlay?.setAlwaysOnTop) {
      await window.hudOverlay.setAlwaysOnTop(next);
    }
  };

  const changeOpacity = async (val: number) => {
    const clamped = Math.max(0.25, Math.min(1, Number(val.toFixed(2))));
    setOpacity(clamped);
    if (window.hudOverlay?.setOpacity) {
      await window.hudOverlay.setOpacity(clamped);
    }
  };

  const toggleClickThrough = async () => {
    const next = !clickThrough;
    setClickThrough(next);
    if (window.hudOverlay?.setIgnoreMouseEvents) {
      await window.hudOverlay.setIgnoreMouseEvents(next);
    }
    pushToast(next ? "鼠标穿透已开启（Ctrl/按钮悬停仍可操作，Alt+Shift+H 解除）" : "鼠标穿透已关闭（可直接点击与拖拽）", "success");
  };

  const handleMinimizeHud = async (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    e.preventDefault();
    setMinimized(true);
    if (window.hudOverlay?.setMinimized) {
      await window.hudOverlay.setMinimized(true);
    }
  };

  const handleRestoreHud = async (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    e.preventDefault();
    setMinimized(false);
    setHiddenPreview(false);
    if (window.hudOverlay?.setMinimized) {
      await window.hudOverlay.setMinimized(false);
    }
    if (window.hudOverlay?.showWindow) {
      await window.hudOverlay.showWindow();
    }
  };

  const handleCloseHud = async (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    e.preventDefault();
    const closeBehavior = prefs.launch?.close_behavior ?? "hide";
    if ((e.shiftKey || closeBehavior === "quit") && window.hudOverlay?.quitApp) {
      await window.hudOverlay.quitApp();
      return;
    }
    if (closeBehavior === "minimize") {
      await handleMinimizeHud(e);
      return;
    }
    if (window.hudOverlay?.hideWindow) {
      await window.hudOverlay.hideWindow();
    } else {
      setHiddenPreview(true);
    }
    pushToast("HUD 已隐藏（Alt+Shift+O 唤回，Shift+点击 × 可彻底退出）", "success");
  };

  const handleDecideNow = async (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    if (decidingNow) return;
    setDecidingNow(true);
    setDecideError(null);
    try {
      const res = await fetch("/api/monitor/run-round", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = (await res.json()) as {
        ok?: boolean;
        error?: string;
        detail?: string;
        elapsed_ms?: number;
        recommendation?: {
          best_action?: string;
          shanten?: number | null;
          ukeire?: number | null;
          ev?: number | null;
          q_raw?: number | null;
          pipeline_latency_ms?: number | null;
          executed?: boolean;
        };
        decisions?: Array<{
          best_action?: string;
          shanten?: number | null;
          ukeire?: number | null;
          ev?: number | null;
          q_raw?: number | null;
          pipeline_latency_ms?: number | null;
          executed?: boolean;
        }>;
      };
      if (!res.ok || data.ok === false) {
        throw new Error(data.error ?? data.detail ?? `HTTP ${res.status}`);
      }
      const rec = data.recommendation ?? data.decisions?.[0];
      if (!rec?.best_action) throw new Error("未返回有效决策结果");
      setInstantDecision({
        best_action: rec.best_action,
        shanten: rec.shanten ?? null,
        ukeire: rec.ukeire ?? null,
        ev: rec.ev ?? null,
        q_raw: rec.q_raw ?? null,
        latency_ms: rec.pipeline_latency_ms ?? data.elapsed_ms ?? null,
        executed: rec.executed,
      });
      fetch("/api/state")
        .then((sr) => (sr.ok ? sr.json() : null))
        .then((next) => { if (next) setSnap(next as HudSnapshot); })
        .catch(() => {});
      pushToast(`决策完成：推荐 ${formatAction(rec.best_action)}`, "success");
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setDecideError(msg);
      pushToast(`立即决策失败：${msg}`, "error");
    } finally {
      setDecidingNow(false);
    }
  };

  const handleToggleAutoExecute = async (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    if (togglingExecMode || guardStopped || guardBusy) return;
    const nextEnable = execMode !== "real";
    setTogglingExecMode(true);
    try {
      const res = await fetch("/api/monitor/autopilot-toggle", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: nextEnable }),
      });
      const body = (await res.json()) as { execution_mode?: string; detail?: string };
      if (!res.ok || ("ok" in body && body.ok === false)) throw new Error(body.detail ?? `HTTP ${res.status}`);
      const stRes = await fetch("/api/state");
      if (stRes.ok) setSnap((await stRes.json()) as HudSnapshot);
      pushToast(
        body.execution_mode === "real" ? "全自动打牌已开启 (Real 自主执行)" : "全自动打牌已关闭 (仅分析建议)",
        "success",
      );
    } catch (err) {
      pushToast(`切换全自动失败：${err instanceof Error ? err.message : String(err)}`, "error");
    } finally {
      setTogglingExecMode(false);
    }
  };

  const strategyLabels: Record<string, string> = {
    mortal_raw: "模型原始推荐",
    lucky_flow: "高分候选随机",
    evade_throw: "低分候选随机",
    balanced: "均衡", aggressive: "进攻优先", defensive: "防守优先",
  };

  const handleSwitchStrategy = async (nextStrategy: string) => {
    if (switchingStrategy || !nextStrategy) return;
    setSwitchingStrategy(true);
    try {
      const res = await fetch("/api/monitor/strategy", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ strategy: nextStrategy }),
      });
      const body = (await res.json()) as { strategy?: string; detail?: string };
      if (!res.ok || ("ok" in body && body.ok === false)) throw new Error(body.detail ?? `HTTP ${res.status}`);
      const stRes = await fetch("/api/state");
      if (stRes.ok) setSnap((await stRes.json()) as HudSnapshot);
      const active = body.strategy ?? nextStrategy;
      pushToast(`策略已切换为：${strategyLabels[active] ?? active}`, "success");
    } catch (err) {
      pushToast(`切换策略失败：${err instanceof Error ? err.message : String(err)}`, "error");
    } finally {
      setSwitchingStrategy(false);
    }
  };

  const handleSwitchLiveModel = async (nextModelId: string) => {
    if (switchingModel || !nextModelId) return;
    setSwitchingModel(true);
    try {
      const res = await fetch("/api/models/live", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model_id: nextModelId, warmup: true }),
      });
      const body = (await res.json()) as { ok?: boolean; live_engine?: string; detail?: string };
      if (!res.ok || !body.ok || body.live_engine !== nextModelId) {
        throw new Error(body.detail ?? "服务未确认模型切换");
      }
      const stRes = await fetch("/api/state", { cache: "no-store" });
      if (!stRes.ok) throw new Error("无法核对模型状态");
      const current = (await stRes.json()) as HudSnapshot;
      setSnap(current);
      if (current.live_model?.id !== nextModelId) throw new Error("模型选择已发生变化");
      const picked = availableModels.find((m) => m.id === nextModelId)?.name ?? nextModelId;
      pushToast(`实时决策模型已切换为：${picked}`, "success");
    } catch (err) {
      pushToast(`切换实时模型失败：${err instanceof Error ? err.message : String(err)}`, "error");
    } finally {
      setSwitchingModel(false);
    }
  };

  const handleEmergencyStop = async (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    if (guardBusy) return;
    if (guardStopped && !window.confirm("确认解除急停？解除后保持只读，自动操作需要手动开启。")) return;
    setGuardBusy(true);
    try {
      const res = await fetch(guardStopped ? "/api/guard/clear" : "/api/guard/stop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(guardStopped ? { confirm: true } : {}),
      });
      const body = await res.json();
      if (!res.ok) throw new Error(body.detail ?? body.message ?? 'HTTP ' + res.status);
      setSnap(body as HudSnapshot);
      pushToast(guardStopped ? "已解除急停，保持只读" : "已急停，自动操作已关闭", "success");
    } catch (err) {
      pushToast('无法确认急停状态，请重试。' + (err instanceof Error ? err.message : String(err)), "error");
    } finally {
      setGuardBusy(false);
    }
  };

  const handleRecoverNow = async (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    if (busyControl || guardStopped || guardBusy || execMode !== "real") return;
    setBusyControl(true);
    try {
      const res = await fetch("/api/monitor/recover", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: "hud_manual_recover", click_dialog: true, redecide: true }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const stRes = await fetch("/api/state");
      if (stRes.ok) setSnap((await stRes.json()) as HudSnapshot);
      pushToast("已执行防挂机确认与连接接手恢复", "success");
    } catch (err) {
      pushToast(`恢复失败：${err instanceof Error ? err.message : String(err)}`, "error");
    } finally {
      setBusyControl(false);
    }
  };

  const queueSeq = useRef(0);
  const queuePending = useRef("");
  const [stopping,setStopping] = useState(false);
  const [queueNotice,setQueueNotice] = useState("");
  type QueueState=NonNullable<NonNullable<HudSnapshot["monitor"]>["auto_next"]>;
  const applyQueue = useCallback((state?:QueueState)=>{
    if (!state) return;
    commitSnap(prev => prev?.monitor ? {...prev,monitor:{...prev.monitor,auto_next:state}} : prev);
  },[]);
  const queueActive=Boolean(snap?.monitor?.auto_next?.active);
  const queuePhase=snap?.monitor?.auto_next?.phase ?? "idle";
  useEffect(()=>{
    if(!autoNextBusy && (queuePhase==="aborted" || queuePhase==="idle" || queuePhase==="error" || queuePhase==="in_game")){
      setQueueNotice("");
    }
  },[queuePhase,autoNextBusy]);
  useEffect(()=>{
    if (!autoNextDrawerOpen && !queueActive && !autoNextBusy && !stopping) return;
    let alive=true, reading=false;
    const refresh=async()=>{
      if(reading) return;
      reading=true;
      const seq=queueSeq.current;
      try {
        const r=await fetch("/api/monitor/auto-next",{cache:"no-store",signal:AbortSignal.timeout(3000)});
        if(r.ok){
          const body=await r.json();
          if(alive && seq===queueSeq.current) applyQueue(body.auto_next);
        }
      } catch { /* retry on the next poll */ }
      finally { reading=false; }
    };
    void refresh();
    const id=setInterval(refresh,queueActive?750:1800);
    return ()=>{alive=false;clearInterval(id);};
  },[autoNextDrawerOpen,queueActive,autoNextBusy,stopping,applyQueue]);

  const queueCommand=async(op:"config"|"start"|"stop"|"vision-probe",payload:Record<string,unknown>,success="配置已保存")=>{
    if(queuePending.current && (op!=="stop" || queuePending.current==="stop")) return;
    const seq=++queueSeq.current;
    queuePending.current=op;
    setAutoNextBusy(true);
    setStopping(op==="stop");
    setProbingVision(op==="vision-probe");
    setQueueNotice({config:"正在保存",start:"正在启动识别",stop:"正在停止续局", "vision-probe":"正在识别画面"}[op]);
    try{
      const r=await fetch("/api/monitor/auto-next/"+op,{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify(payload),signal:AbortSignal.timeout(12000)});
      const body=await r.json().catch(()=>null);
      if(seq!==queueSeq.current) return;
      applyQueue(body?.auto_next);
      if(!r.ok || !body?.ok){
        const reason=body?.detail || body?.reason || body?.error || "HTTP "+r.status;
        const labels:Record<string,string>={cancel_pending:"请再次中止并核对游戏排队状态",stopping:"上一任务正在退出，请稍后再启动",window_unavailable:"未能获取游戏窗口",max_games_reached:"已达到续局上限",game_active:"对局进行中，请开启终局续局"};
        throw new Error(labels[reason] || String(reason));
      }
      let warning=false;
      if(op==="start") success=body.already_running?"续局已在运行":"已启动，等待识别结果";
      if(op==="stop"){
        warning=["sent","unconfirmed"].includes(body.queue_cancel);
        success=body.queue_cancel==="match_started"?"已停止续局，本局已匹配成功":warning?"续局已停止，游戏内取消排队尚未确认":body.queue_cancel==="confirmed"?"已停止续局并确认退出排队":"已停止续局";
      }
      if(op==="vision-probe"){
        warning=body.vision?.screen==="unknown" || !body.vision;
        success=warning?"未识别当前画面，请检查窗口遮挡":"识别结果 "+body.vision.screen+" · "+Math.round(body.vision.confidence*100)+"%";
      }
      setQueueNotice(success);
      if (!autoNextDrawerOpen) pushToast(success,warning?"error":"success");
    }catch(err){
      if(seq!==queueSeq.current)return;
      const message=err instanceof DOMException && err.name==="TimeoutError"?"请求超时，请核对当前状态":err instanceof Error?err.message:String(err);
      setQueueNotice(message);pushToast(message,"error");
    }finally{
      if(seq===queueSeq.current){
        queueSeq.current++;
        queuePending.current="";
        setAutoNextBusy(false);setProbingVision(false);setStopping(false);
      }
    }
  };
  const patchAutoNextConfig=(patch:Record<string,unknown>,toast?:string)=>queueCommand("config",patch,toast);
  const handleStartAutoNext=(e:React.MouseEvent)=>{e.stopPropagation();return queueCommand("start",{trigger:"manual_lobby",enable:true,async_run:true});};
  const handleAbortAutoNext=(e:React.MouseEvent)=>{e.stopPropagation();return queueCommand("stop",{reason:"hud_manual_abort",click_cancel:true,disable_config:true});};
  const handleProbeVision=(e:React.MouseEvent)=>{e.stopPropagation();return queueCommand("vision-probe",{});};

  const handleReconnectHud = async (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    if (e.shiftKey) {
      window.location.reload();
      return;
    }
    if (reconnecting) return;
    setReconnecting(true);
    setSseState("connecting");
    setSseEpoch(n => n + 1);
    try {
      const res = await fetch("/api/monitor/reconnect", {
        method: "POST", cache: "no-store", signal: AbortSignal.timeout(6000),
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ recover_turn: false, resume_auto_next: false, click_dialog: false, restore_real: false }),
      });
      if (!res.ok) throw new Error("HTTP " + res.status);
      const body = await res.json() as {ok: boolean; mortal_ok: boolean; snapshot?: HudSnapshot};
      if (!body.ok || !body.snapshot?.hud_link) throw new Error("服务未返回最新状态");
      setSnap(body.snapshot);
      void fetchChannel();
      const connection = body.snapshot.hud_link;
      const why = connection.model_issue || (!body.mortal_ok ? "模型不可用" :
        ({no_window:"等待雀魂窗口", no_proxy:"等待中继", no_heartbeat:"等待心跳",
          syncing:"已连接，等待牌局同步", idle:"已连接，等待开局", waiting:"已连接，等待牌桌事件", live:"已刷新牌桌"})[connection.state]);
      const ok = !connection.model_issue && body.mortal_ok && ["idle","live","waiting"].includes(connection.state);
      pushToast(why, ok ? "success" : "error");
    } catch {
      pushToast("暂时无法刷新，正在自动重连", "error");
    } finally {
      setReconnecting(false);
    }
  };

  const link = snap?.hud_link;
  const label = sseState !== "open" ? "重连" : link?.state === "live" && link.round_sync_pending ? "同步中" : link?.state === "live" && link.model_issue ? "模型异常" : link ? ({
    no_window: "等窗口", no_proxy: "中继离线", no_heartbeat: "等心跳",
    syncing: "同步中", idle: "等开局", waiting: "等事件", live: "实时"
  })[link.state] : "同步中";
  const linkTip = link?.model_issue || (link?.event_age_s == null ? label : label + " · 距上次牌桌事件 " + link.event_age_s + " 秒");
  const waitingRound = Boolean(link?.round_sync_pending || (snap?.telemetry_source === "live_relay" && !snap.live_table));
  const usable = label === "实时" && !link?.model_issue && !waitingRound;
  const parsed = parseHudSnapshot(usable || !snap ? snap : {
    ...snap, decision_analysis: undefined, risk_analysis: undefined,
    decision: undefined, observation: undefined,
  });
  const roundWindZh = parsed?.roundWindZh ?? "东";
  const kyokuNum = parsed?.kyokuNum ?? 1;
  const honba = parsed?.honba ?? 0;
  const kyotaku = parsed?.kyotaku ?? 0;
  const oya = parsed?.oya ?? 0;
  const remainingText = parsed?.remainingText ?? "-";
  const doraList = parsed?.doraList ?? [];
  const scores = parsed?.scores ?? [25000, 25000, 25000, 25000];
  const seatCount = scores.length === 3 ? 3 : 4;
  const focusSeat = parsed?.focusSeat ?? 0;

  const shanten = parsed?.shanten ?? 8;
  const ukeireCount = parsed?.ukeireCount ?? 0;
  const ukeireTiles = parsed?.ukeireTiles ?? [];
  const seatTenpaiEntries = parsed?.seatTenpaiEntries ?? [];
  const safeTiles = (parsed?.safeTiles ?? []).slice(0, 5);
  const defenseRanking = (parsed?.defenseRanking ?? []).slice(0, 4);

  const actionScoresEntries = (parsed?.actionScoresEntries ?? []).slice(0, 4);
  const efficiencyList = (parsed?.efficiencyList ?? []).slice(0, 4);
  const rankedOptions = (parsed?.rankedOptions ?? []).slice(0, 5);
  const heroHand = parsed?.heroHand ?? [];
  const heroTsumohai = parsed?.heroTsumohai ?? null;
  const heroMelds = parsed?.heroMelds ?? [];
  const discardsBySeat = parsed?.discards ?? [[], [], [], []];
  const meldsBySeat = parsed?.melds ?? [[], [], [], []];
  const ev = usable ? snap?.decision_analysis?.expected_value : undefined;
  const risk = usable ? snap?.risk_analysis : undefined;
  const decision = usable ? snap?.decision_analysis : undefined;

  const ctrl = snap?.control;
  const ctrlOwner = ctrl?.owner ?? "human";
  const monitorStatus = snap?.monitor;
  const execMode = monitorStatus?.execution_mode ?? "simulation";
  const activeStrategy = monitorStatus?.strategy ?? "mortal_raw";
  const availableStrategies = monitorStatus?.available_strategies?.length
    ? monitorStatus.available_strategies
    : ["mortal_raw", "lucky_flow", "evade_throw"];

  const liveModelInfo = snap?.live_model ?? monitorStatus?.live_model;
  const activeModelId = liveModelInfo?.id ?? "";
  const perf = liveModelInfo?.performance;
  const modelTip = [
    liveModelInfo?.last_engine && `最近响应 · ${liveModelInfo.last_engine}`,
    perf?.samples && `最近 ${perf.samples} 次推理 P95 · ${perf.p95_ms} ms`,
    perf?.calls && `本次选择共 ${perf.calls} 次 · 失败 ${perf.failures} · 备用 ${perf.fallbacks} · 丢弃 ${perf.discarded}`,
  ].filter(Boolean).join("\n");
  // A deployment may complete while the table is idle and no event is pushed.
  useEffect(() => {
    const refresh = () => {
      fetch("/api/state", { cache: "no-store" })
        .then(res => res.ok ? res.json() : null)
        .then(next => { if (next?.live_model) setSnap(next); })
        .catch(() => pushToast("无法刷新模型列表，请检查 HUD 连接", "error"));
    };
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [setSnap, pushToast]);
  const availableModels = useMemo(() => {
    const raw = liveModelInfo?.available_models;
    if (Array.isArray(raw) && raw.length > 0) return raw;
    return [];
  }, [liveModelInfo]);
  const activeModelName = availableModels.find((m) => m.id === activeModelId)?.name ?? liveModelInfo?.name ?? activeModelId;

  const lastDelay = monitorStatus?.last_delay ?? null;
  const history = monitorStatus?.input_feedback ?? [];
  const latest = history[history.length-1];
  const uncertainButton = (reason?: string | null) => /claim_missing_or_ambiguous|multiple_action_glyphs/.test(reason ?? "");
  const receiptReason = (text: string) => {
    if (uncertainButton(text)) return "未能唯一确认操作按钮，本次未点击";
    if (/receipt_timeout_before_probe|deadline:deadline:probes=0/.test(text)) return "未收到牌桌回执，复核前已超时";
    if (text.includes("return_dialog_active")) return "返回对话框遮挡了牌桌";
    if (text.includes("Context changed")) return "牌局已变化，旧操作已取消";
    if (text === "awaiting_table") return "等待牌桌回执";
    if (text === "no_request_prompt_still_active") return "未收到操作请求，提示仍在";
    return text;
  };
  const statusText: Record<string,string> = {planning:"计算中",observed:"已观测",superseded:"局面变化",confirmed:"已确认",sent:"待回执",retrying:"重新定位",rejected:"未执行",unconfirmed:"待核实",skipped:"已跳过",mismatch:"与预期不符"};
  const liveAction = !usable ? null : decision?.best_action ?? (snap?.telemetry_source==="live_relay" ? null : instantDecision?.best_action);
  const autoNext = monitorStatus?.auto_next ?? null;
  const tableTheme = autoNext?.table_theme;
  const palette: Record<string, [string, string]> = {
    red: ["红", "#ef6866"], orange: ["橙", "#f79546"], yellow: ["黄", "#f5ce57"],
    green: ["绿", "#46bf83"], cyan: ["青", "#39bac8"], blue: ["蓝", "#5598ed"],
    purple: ["紫", "#a481eb"], pink: ["粉", "#f28fb1"], neutral: ["灰白", "#a4abb6"],
  };
  const tableTone = tableTheme && Object.hasOwn(palette, tableTheme.color)
    ? palette[tableTheme.color] : null;
  const autoNextEnabled = Boolean(autoNext?.enabled);
  const autoNextActive = Boolean(autoNext?.active);
  const autoNextPhase = autoNext?.phase ?? "idle";
  const autoNextTier = autoNext?.tier ?? "auto_highest";
  const autoNextPlayers = autoNext?.players ?? "4p";
  const autoNextRoundMode = autoNext?.round_mode ?? "south";
  const autoNextDecisions = autoNext?.tier_decisions ?? {};
  const tierLabelsShort: Record<string, string> = {
    auto_highest: "自动最高",
    king: "王座",
    jade: "玉",
    gold: "金",
    silver: "银",
    copper: "铜",
  };
  const phaseLabelMap: Record<string, string> = {
    in_game:"局内待命", confirming_queue:"确认排队", cancelled:"已取消",
    idle: autoNextEnabled ? "待命" : "关闭",
    settling: "结算点击",
    navigating: "进入大厅",
    selecting_tier: "选择段位",
    selecting_mode: "选择局制",
    matching: "匹配队列中",
    matched_starting: "已开局",
    aborted: ({
      emergency_stop:guardStopped ? "已急停" : "急停后未重启",config_disabled:"已关闭",human_takeover:"已接管",
      manual_abort:"手动中止",hud_manual_abort:"手动中止",
    } as Record<string,string>)[autoNext?.abort_reason ?? ""] ?? "已暂停",
    error: "异常停机",
    max_games_reached: "已达上限",
  };
  const anomalyState = snap?.anomalies ?? monitorStatus?.anomalies;
  const activeAnomalies = anomalyState?.active ?? [];
  const hasAnomaly = Boolean(anomalyState?.has_anomaly ?? activeAnomalies.length > 0);
  const hudStyle = prefs.hud_style || "classic";
  const currentWindowLayout = (prefs.window_layout === 2 || prefs.window_layout === 3 ? prefs.window_layout : 1) as HudWindowLayout;

  const dragHandlers = {
    onPointerDown: (e: React.PointerEvent<HTMLElement>) => {
      if (e.button !== 0) return;
      const target = e.target as Element | null;
      if (target?.closest("button, select, input, a, label, .hud-no-drag")) return;
      e.preventDefault();
      draggingRef.current = true;
      window.hudOverlay?.startDrag?.();
    },
    onPointerUp: () => {
      if (draggingRef.current) {
        draggingRef.current = false;
        window.hudOverlay?.endDrag?.();
      }
    },
    onPointerCancel: () => {
      if (draggingRef.current) {
        draggingRef.current = false;
        window.hudOverlay?.endDrag?.();
      }
    },
  };

  if (hiddenPreview && !window.hudOverlay) {
    return (
      <div className="flex h-full w-full items-start justify-end p-2" data-testid="hud-hidden-container">
        <button
          type="button"
          data-hud-interactive="true"
          onClick={(e) => void handleRestoreHud(e)}
          data-testid="hud-show-hidden-btn"
          className="hud-no-drag inline-flex items-center gap-1.5 rounded-full bg-canvas/95 px-3 py-1.5 text-xs font-medium text-sky-200 ring-1 ring-sky-400/45 shadow-lg hover:bg-sky-500/20"
          title="恢复显示 HUD (Alt+Shift+O)"
        >
          恢复 HUD (Alt+Shift+O)
        </button>
      </div>
    );
  }

  if (minimized) {
    return (
      <div
        className="flex h-full w-full items-start justify-end p-1 select-none"
        data-testid="hud-minimized-pill"
        data-interactive="true"
      >
        <button
          type="button"
          data-hud-interactive="true"
          onClick={(e) => void handleRestoreHud(e)}
          data-testid="hud-restore-btn"
          title="点击展开完整 HUD 面板"
          className="hud-no-drag inline-flex items-center gap-2 rounded-full bg-canvas/95 px-3 py-1.5 text-xs font-semibold text-ink shadow-xl ring-1 ring-sky-400/50 backdrop-blur-md transition-transform hover:scale-[1.02] hover:ring-sky-300"
        >
          <span className={`size-2 rounded-full ${execMode === "real" ? "bg-emerald-400" : "bg-sky-400"}`} />
          <span>{paneMode === "risk" ? "风险" : paneMode === "table" ? "牌桌" : "HUD"}</span>
          {label !== "实时" ? <span title={linkTip} className="text-amber-300">{label}</span> : liveAction ? (
            <span className="rounded bg-sky-500/20 px-1.5 py-0.5 font-mono text-[10px] text-sky-200">
              {formatAction(liveAction)}
            </span>
          ) : null}
        </button>
      </div>
    );
  }

  const watch: HudWatchConfig = { ...DEFAULT_WATCH, ...(prefs.watch || {}) };
  const activeSkinMeta = resolveHudSkinConfig(prefs);

  const renderRiskSection = (extraClass = "") => {
    const anyRisk = watch.show_shanten || watch.show_tenpai_risk || watch.show_defense;
    return (
      <section
        className={`hud-card flex min-h-0 flex-col gap-2 overflow-y-auto rounded-xl bg-surface/88 p-2.5 ring-1 ring-amber-400/25 ${extraClass}`}
        data-testid="hud-risk-panel"
      >
        <div className="flex items-center justify-between border-b border-amber-400/15 pb-1.5">
          <h2 className="text-xs font-semibold text-amber-300">风险分析</h2>
          <span className="rounded bg-amber-400/15 px-1.5 py-0.5 font-mono text-[10px] tabular-nums text-amber-200">
            危险 {Math.round((risk?.table_danger_level ?? 0) * 100)}%
          </span>
        </div>

        {!anyRisk && (
          <div className="rounded-lg bg-inset/70 p-2 text-[10.5px] text-ink-3 ring-1 ring-line-soft">
            风险模块已按你的 HUD 监视配置隐藏，可在「外观」或控制台 HUD 皮肤库恢复。
          </div>
        )}

        {watch.show_shanten && (
          <div className="rounded-lg bg-inset/90 p-2 ring-1 ring-amber-400/15">
            <div className="flex items-center justify-between text-[11px]">
              <span className="font-medium text-amber-200/90">听牌估计</span>
              <span className="font-mono font-semibold tabular-nums text-amber-300" data-testid="hud-shanten">
                {shanten <= 0 ? "听牌 (0向听)" : `${shanten} 向听`}
              </span>
            </div>
            <div className="mt-1 flex items-center justify-between text-[10px] text-ink-3">
              <span>有效进张</span>
              <span className="font-mono tabular-nums text-amber-200">{ukeireCount} 枚</span>
            </div>
            <div className="mt-1 flex flex-wrap gap-1">
              {ukeireTiles.slice(0, 8).map((t) => (
                <span key={t} className="rounded bg-amber-400/12 px-1 py-0.2 font-mono text-[10px] text-amber-200">
                  {formatTile(t)}
                </span>
              ))}
              {ukeireTiles.length === 0 && <span className="text-[10px] text-ink-4">暂无进张数据</span>}
            </div>
          </div>
        )}

        {watch.show_tenpai_risk && (
          <div className="flex flex-col gap-1.5 rounded-lg bg-inset/90 p-2 ring-1 ring-amber-400/15">
            <div className="text-[11px] font-medium text-amber-200/90">待牌风险 · 他家听牌率</div>
            {seatTenpaiEntries.length > 0 ? (
              seatTenpaiEntries.map(([seatKey, prob]) => {
                const sIdx = Number(seatKey);
                return (
                  <ProgressRow
                    key={seatKey}
                    label={`座 ${SEAT_WIND[(sIdx - oya + 4) % 4] ?? seatKey}`}
                    valueText={`${Math.round(prob * 100)}%`}
                    pct={prob * 100}
                    barClass={prob >= 0.5 ? "bg-red-400" : "bg-amber-400"}
                  />
                );
              })
            ) : (
              <ProgressRow
                label="综合放铳威慑"
                valueText={`${Math.round((risk?.max_opponent_tenpai ?? 0) * 100)}%`}
                pct={(risk?.max_opponent_tenpai ?? 0) * 100}
                barClass="bg-amber-400"
              />
            )}
          </div>
        )}

        {watch.show_defense && (
          <>
            <div className="flex flex-col gap-1.5 rounded-lg bg-inset/90 p-2 ring-1 ring-amber-400/15">
              <div className="text-[11px] font-medium text-amber-200/90">安全牌（放铳率升序）</div>
              {safeTiles.length > 0 ? (
                safeTiles.map((item) => (
                  <ProgressRow
                    key={item.tile}
                    label={formatTile(item.tile)}
                    subText={item.in_hand ? "手" : undefined}
                    valueText={`铳 ${(item.deal_in_prob * 100).toFixed(1)}%`}
                    pct={item.safety_score * 100}
                    barClass="bg-amber-400/85"
                  />
                ))
              ) : (
                <span className="text-[10px] text-ink-4">等待安全牌分析…</span>
              )}
            </div>

            <div className="flex flex-col gap-1.5 rounded-lg bg-inset/90 p-2 ring-1 ring-amber-400/15">
              <div className="text-[11px] font-medium text-amber-200/90">防守排序</div>
              {defenseRanking.length > 0 ? (
                defenseRanking.map((d) => (
                  <ProgressRow
                    key={d.action}
                    label={`#${d.rank} ${formatTile(d.tile)}`}
                    valueText={`安 ${(d.safety_score * 100).toFixed(0)}%`}
                    pct={d.safety_score * 100}
                    barClass="bg-orange-400"
                  />
                ))
              ) : (
                <span className="text-[10px] text-ink-4">暂无防守排序</span>
              )}
            </div>
          </>
        )}
      </section>
    );
  };

  const renderDecisionSection = (extraClass = "") => {
    const anyDecision = watch.show_action_scores || watch.show_efficiency || watch.show_ev_ranking;
    const scoreMode=metric==="prob"&&!watch.show_action_scores?"ev":metric==="ev"&&!watch.show_ev_ranking?"prob":metric;
    const options=rankedOptions.length ? rankedOptions : actionScoresEntries.map(([action,sc])=>({action,...sc,expected_value:sc.q_norm*100,deal_in_risk:decision?.action_scores?.[action]?.deal_in_risk}));
    return (
      <section
        className={`hud-card flex min-h-0 flex-col gap-2 overflow-y-auto rounded-xl bg-surface/88 p-2.5 ring-1 ring-sky-400/25 ${extraClass}`}
        data-testid="hud-decision-panel"
      >
        <div className="flex items-center justify-between border-b border-sky-400/15 pb-1.5">
          <h2 className="text-xs font-semibold text-sky-300">决策分析</h2>
          <span className="rounded bg-sky-400/15 px-1.5 py-0.5 font-mono text-[10px] text-sky-200" data-testid="hud-best-action">
            {formatAction(decision?.best_action)}
          </span>
        </div>

        {!anyDecision && (
          <div className="rounded-lg bg-inset/70 p-2 text-[10.5px] text-ink-3 ring-1 ring-line-soft">
            决策卡片已按你的 HUD 监视配置隐藏，仅保留顶栏推荐动作。
          </div>
        )}

        {watch.show_action_scores && (
          <>
            <div className="flex flex-col gap-1.5 rounded-lg bg-inset/90 p-2 ring-1 ring-sky-400/15">
              <div className="flex items-center justify-between text-[11px]">
                <span className="font-medium text-sky-200/90">收益效用 (EV)</span>
                <span className="font-mono tabular-nums text-sky-300">
                  Q {(ev?.q_raw ?? 0).toFixed(2)} · 效用 {(ev?.expected_utility ?? 0).toFixed(1)}
                </span>
              </div>
              <ProgressRow
                label="模型概率"
                valueText={`${Math.round((ev?.probability ?? 0) * 100)}%`}
                pct={(ev?.probability ?? 0) * 100}
                barClass="bg-sky-400"
              />
            </div>

          </>
        )}
        {(watch.show_action_scores || watch.show_ev_ranking) && (
          <div className="candidate-list">
            <div className="candidate-tabs">
              <span>策略排序</span>
              {(["prob","ev","risk"] as const).filter(k=>k==="risk" || (k==="prob"?watch.show_action_scores:watch.show_ev_ranking)).map(k=>
                <button type="button" key={k} aria-pressed={scoreMode===k} onClick={()=>setMetric(k)}>{{prob:"概率",ev:"EV",risk:"风险"}[k]}</button>)}
            </div>
            {options.length===0 && <span className="text-ink-3 text-xs">等待下一次决策</span>}
            {options.map((opt,i)=>{
              const value=scoreMode==="risk"?opt.deal_in_risk:scoreMode==="ev"?opt.q_norm:opt.probability;
              return <div key={opt.action} data-selected={opt.action===decision?.best_action} title={"Q "+opt.q_raw.toFixed(3)}>
                <ProgressRow label={`#${i+1}  ${formatAction(opt.action)}`}
                  valueText={value==null?"—":scoreMode==="ev"?((opt.expected_value??value*100).toFixed(1)):(value*100).toFixed(1)+"%"}
                  pct={(value??0)*100} barClass={scoreMode==="risk"?"bg-amber-400":"bg-sky-400"}/>
              </div>
            })}
            {decision?.overridden_by_strategy && decision?.mortal_best_action && <div className="text-[11px] text-amber-200">模型首选 {formatAction(decision.mortal_best_action)} · 策略已改选</div>}
          </div>
        )}

        {watch.show_efficiency && (
          <div className="flex flex-col gap-1.5 rounded-lg bg-inset/90 p-2 ring-1 ring-sky-400/15">
            <div className="text-[11px] font-medium text-sky-200/90">牌效率</div>
            {efficiencyList.length > 0 ? (
              efficiencyList.map((ef) => (
                <ProgressRow
                  key={ef.tile}
                  label={`切 ${formatTile(ef.tile)}`}
                  subText={`${ef.shanten_after}向听`}
                  valueText={`${ef.ukeire} 枚`}
                  pct={ef.efficiency_score * 100}
                  barClass="bg-indigo-400"
                />
              ))
            ) : (
              <span className="text-[10px] text-ink-4">当前无可分析切牌</span>
            )}
          </div>
        )}

      </section>
    );
  };

  const renderTableSection = (compact = false) => {
    if (!watch.show_hand && !watch.show_rivers) {
      if (paneMode === "table") {
        return (
          <section
            className="hud-card flex shrink-0 items-center justify-between rounded-xl bg-surface/88 p-2.5 text-[11px] text-ink-3 ring-1 ring-line-soft"
            data-testid="hud-live-table-panel"
          >
            牌桌手牌与牌河监视已在配置中关闭
          </section>
        );
      }
      return null;
    }
    return (
      <section
        className={`hud-card flex shrink-0 flex-col gap-1.5 rounded-xl bg-surface/88 p-2 ring-1 ring-line-soft ${compact ? "" : ""}`}
        data-testid="hud-live-table-panel"
      >
        {watch.show_hand && (
          <div className="flex flex-wrap items-center justify-between gap-1 text-[11px]" data-testid="hud-hero-hand">
            <div className="flex flex-wrap items-center gap-1">
              <span className="font-semibold text-ink-2">手牌</span>
              {heroHand.length > 0 ? (
                heroHand.map((tile, idx) => {
                  const isDrawn = Boolean(heroTsumohai && idx === heroHand.length - 1 && tile === heroTsumohai);
                  return (
                    <span
                      key={`${tile}-${idx}`}
                      className={`hud-tile-chip rounded px-1 py-0.5 font-mono text-[10px] leading-none ring-1 ${
                        isDrawn
                          ? "bg-amber-400/20 font-semibold text-amber-200 ring-amber-400/50"
                          : "text-ink ring-line-soft"
                      }`}
                    >
                      {formatTile(tile)}
                    </span>
                  );
                })
              ) : (
                <span className="text-[10px] text-ink-4">等待手牌同步…</span>
              )}
            </div>
            {heroMelds.length > 0 && (
              <div className="flex items-center gap-1" data-testid="hud-hero-melds">
                <span className="text-[10px] text-amber-300">副露</span>
                {heroMelds.map((m, idx) => (
                  <span key={idx} className="rounded bg-amber-500/15 px-1 py-0.5 font-mono text-[10px] text-amber-200 ring-1 ring-amber-400/30">
                    {m.kind}:{formatTile(m.pai ?? m.consumed[0])}
                  </span>
                ))}
              </div>
            )}
          </div>
        )}

        {watch.show_rivers && (
          <div className={`grid gap-1 text-[10px] ${seatCount === 3 ? "grid-cols-3" : "grid-cols-2"}`} data-testid="hud-rivers-panel">
            {Array.from({ length: seatCount }, (_, seatIdx) => {
              const relWind = SEAT_WIND[(seatIdx - oya + seatCount) % seatCount] ?? String(seatIdx);
              const river = discardsBySeat[seatIdx] ?? [];
              const sm = meldsBySeat[seatIdx] ?? [];
              const isHero = seatIdx === focusSeat;
              return (
                <div
                  key={seatIdx}
                  className={`flex items-center gap-1 truncate rounded-md px-1.5 py-0.5 ring-1 ${
                    isHero ? "bg-accent/12 ring-accent/35" : "bg-inset/80 ring-line-soft"
                  }`}
                >
                  <span className="shrink-0 font-semibold text-ink-2">
                    {relWind}
                    {isHero ? "*" : ""}
                  </span>
                  <span className="truncate font-mono text-ink-3">
                    {river.length > 0 ? river.slice(-7).map((t) => formatTile(t)).join(" ") : "-"}
                  </span>
                  {sm.length > 0 && (
                    <span className="ml-auto shrink-0 rounded bg-amber-500/15 px-1 text-[9px] text-amber-200">
                      鸣{sm.length}
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>
    );
  };

  const renderControlsAndModelBar = () => {
    if (!watch.show_controls && !guardStopped && execMode !== "real") return null;
    return (
    <section
      data-hud-interactive="true"
      className="hud-no-drag hud-card flex flex-col gap-1.5 rounded-xl bg-surface/92 px-3 py-2 ring-1 ring-sky-400/25"
      data-testid="hud-decision-controls"
    >
      <div className="flex items-center justify-between gap-1.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={guardBusy}
            onClick={(e) => void handleEmergencyStop(e)}
            data-testid="hud-emergency-stop"
            className="rounded-lg bg-rose-600 px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-rose-500 disabled:opacity-60"
            title={guardStopped ? "解除后保持只读" : "立即停止所有自动操作及待执行输入"}
          >
            {guardStopped ? "解除急停" : "急停"}
          </button>
          <button
            type="button"
            disabled={decidingNow}
            onClick={(e) => void handleDecideNow(e)}
            data-testid="hud-decide-now-btn"
            className="inline-flex items-center gap-1 rounded-lg bg-sky-500/25 px-2.5 py-1.5 text-xs font-semibold text-sky-100 ring-1 ring-sky-400/50 transition-colors hover:bg-sky-500/35 disabled:cursor-wait disabled:opacity-50"
          >
            {decidingNow ? (
              <>
                <IconRunning className="size-3.5 animate-spin text-sky-300" />
                决策中…
              </>
            ) : (
              "立即决策"
            )}
          </button>

          <button
            type="button"
            role="switch"
            aria-checked={execMode === "real"}
            disabled={togglingExecMode || guardStopped || guardBusy}
            onClick={(e) => void handleToggleAutoExecute(e)}
            data-testid="hud-auto-exec-toggle"
            className={`inline-flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-[11px] font-medium ring-1 transition-colors disabled:opacity-50 ${
              execMode === "real"
                ? "bg-emerald-500/20 text-emerald-200 ring-emerald-400/45 hover:bg-emerald-500/30"
                : "bg-inset text-ink-3 ring-line-soft hover:text-ink"
            }`}
            title="一键启停全自动打牌 (自主决策+动画等待+点击验证+防挂机恢复)"
          >
            <span className={`size-2 rounded-full ${execMode === "real" ? "bg-emerald-400" : "bg-ink-4"}`} />
            {execMode === "real" ? "全自动: 开" : "全自动: 关"}
          </button>

          {watch.show_auto_next && (
            <>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  setStyleDrawerOpen(false);
                  setAutoNextDrawerOpen((prev) => !prev);
                }}
                data-testid="hud-autoqueue-toggle-drawer"
                className={`inline-flex items-center gap-1 rounded-lg px-2 py-1.5 text-[11px] font-medium ring-1 transition-colors ${
                  autoNextActive
                    ? "bg-indigo-500/25 text-indigo-100 ring-indigo-400/55"
                    : autoNextEnabled
                      ? "bg-sky-500/18 text-sky-200 ring-sky-400/40"
                      : "bg-inset text-ink-2 ring-line-soft hover:text-ink"
                }`}
                title="配置自动连续匹配下一把、半庄/东风与段位场准入降级"
              >
                <span
                  className={`size-2 rounded-full ${
                    autoNextActive ? "animate-pulse bg-indigo-300" : autoNextEnabled ? "bg-emerald-400" : "bg-ink-4"
                  }`}
                />
                续局·{autoNext?.cancel_pending ? "待确认退出" : (phaseLabelMap[autoNextPhase] ?? autoNextPhase)}
              </button>

              {(autoNextActive || autoNextEnabled || autoNext?.cancel_pending || autoNextPhase === "matching") && (
                <button
                  type="button"
                  disabled={stopping}
                  onClick={(e) => void handleAbortAutoNext(e)}
                  data-testid="hud-autoqueue-abort-quick"
                  className="inline-flex items-center gap-1 rounded-lg bg-rose-500/28 px-2 py-1.5 text-[11px] font-semibold text-rose-100 ring-1 ring-rose-400/55 transition-colors hover:bg-rose-500/40 disabled:opacity-50"
                  title="立即人为中止自动连续匹配"
                >
                  {autoNext?.cancel_pending ? "重试取消" : "中止匹配"}
                </button>
              )}
            </>
          )}

          <button
            type="button"
            disabled={busyControl || guardStopped || guardBusy || execMode !== "real"}
            onClick={(e) => void handleRecoverNow(e)}
            data-testid="hud-recover-btn"
            className="rounded-lg bg-amber-500/18 px-2 py-1.5 text-[11px] font-medium text-amber-200 ring-1 ring-amber-400/35 transition-colors hover:bg-amber-500/30 disabled:opacity-40"
            title="防挂机点'是'确认并补救接手当前牌局"
          >
            防挂机
          </button>
        </div>

        {instantDecision && !waitingRound && snap?.telemetry_source!=="live_relay" && sseState === "open" && !link?.model_issue && (
          <div className="flex items-center gap-2 font-mono text-[11px] tabular-nums" data-testid="hud-instant-decision-card">
            <span className="rounded bg-sky-500/20 px-1.5 py-0.5 font-semibold text-sky-200">
              {formatAction(instantDecision.best_action)}
            </span>
            <span className="text-amber-300">
              {instantDecision.shanten != null
                ? instantDecision.shanten <= 0
                  ? "听牌"
                  : `${instantDecision.shanten}向听`
                : `${shanten <= 0 ? "听牌" : `${shanten}向听`}`}
            </span>
            <span className="text-emerald-300">
              EV {instantDecision.ev != null ? instantDecision.ev.toFixed(1) : (ev?.expected_utility ?? 0).toFixed(1)}
            </span>
          </div>
        )}
      </div>

      {/* 升级后的图4双选择器：实时模型 (Console 同步) + 战术策略 + 延迟徽章 */}
      <div className="flex flex-wrap items-center justify-between gap-1.5 border-t border-line-soft/60 pt-1.5">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
          <div className="flex min-w-0 items-center gap-1">
            <span className="shrink-0 text-[10px] text-ink-3">模型</span>
            <select
              value={activeModelId}
              title={[activeModelName, link?.model_issue, modelTip].filter(Boolean).join("\n")} disabled={switchingModel || switchingStrategy || !availableModels.length}
              onClick={(e) => e.stopPropagation()}
              onMouseDown={(e) => {
                e.stopPropagation();
                window.hudOverlay?.setNativePopupOpen?.(true);
              }}
              onFocus={() => window.hudOverlay?.setNativePopupOpen?.(true)}
              onBlur={() => window.hudOverlay?.setNativePopupOpen?.(false)}
              onChange={(e) => {
                window.hudOverlay?.setNativePopupOpen?.(false);
                void handleSwitchLiveModel(e.target.value);
              }}
              data-testid="hud-model-select"
              aria-label="切换实时模型"
              className="hud-no-drag h-6 max-w-[148px] truncate rounded-md bg-inset px-1.5 text-[10.5px] font-medium text-ink ring-1 ring-line-soft transition-colors hover:ring-accent/55 focus:outline-none focus:ring-accent disabled:opacity-50"
            >
              {!availableModels.some(m => m.id === activeModelId) && (
                <option value={activeModelId} disabled>{activeModelName || "正在读取模型"}</option>
              )}
              {availableModels.map((m) => (
                <option key={m.id} value={m.id} disabled={m.runnable === false} className="bg-[#181c28] text-slate-100">
                  {m.name}{m.family === "unknown" ? "" : " (" + m.players + "P)"}{m.runnable === false ? (m.family === "epsilon" ? " · 请在免费模型修复部署" : " · 暂不可用") : ""}
                </option>
              ))}
            </select>
          </div>

          <div className="flex min-w-0 items-center gap-1">
            <span className="shrink-0 text-[10px] text-ink-3">策略</span>
            <select
              value={activeStrategy}
              title={strategyLabels[activeStrategy] ?? activeStrategy} disabled={switchingStrategy || switchingModel}
              onClick={(e) => e.stopPropagation()}
              onMouseDown={(e) => {
                e.stopPropagation();
                window.hudOverlay?.setNativePopupOpen?.(true);
              }}
              onFocus={() => window.hudOverlay?.setNativePopupOpen?.(true)}
              onBlur={() => window.hudOverlay?.setNativePopupOpen?.(false)}
              onChange={(e) => {
                window.hudOverlay?.setNativePopupOpen?.(false);
                void handleSwitchStrategy(e.target.value);
              }}
              data-testid="hud-strategy-select"
              aria-label="切换决策策略"
              className="hud-no-drag h-6 max-w-[125px] truncate rounded-md bg-inset px-1.5 text-[10.5px] font-medium text-ink ring-1 ring-line-soft transition-colors hover:ring-sky-400/45 focus:outline-none focus:ring-sky-400/60 disabled:opacity-50"
            >
              {availableStrategies.map((st) => (
                <option key={st} value={st} className="bg-[#181c28] text-slate-100">
                  {strategyLabels[st] ?? st}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div
          className="flex shrink-0 items-center gap-1 font-mono text-[10px] tabular-nums text-ink-3"
          data-testid="hud-delay-badge"
        >
          <span
            className={`rounded px-1.5 py-0.5 ring-1 ${
              lastDelay?.kind === "long_think"
                ? "bg-amber-500/15 text-amber-200 ring-amber-400/35"
                : "bg-inset text-ink-2 ring-line-soft"
            }`}
          >
            {lastDelay?.effective_delay_sec != null
              ? `${lastDelay.effective_delay_sec.toFixed(1)}s`
              : "0.0s"}
          </span>
        </div>
      </div>

      <button type="button" className="receipt-line" aria-expanded={showReceipts} onClick={()=>setShowReceipts(x=>!x)}>
        <span>操作回执</span><strong data-result={latest?.result}>{latest ? formatAction(latest.action)+" · "+(uncertainButton(latest.reason) ? "按钮未确认" : statusText[latest.status] ?? latest.status) : "等待操作"}</strong>
        <span>{showReceipts?"收起 −":"记录 ＋"}</span>
      </button>
      {showReceipts && <div className="receipt-log" role="log">
        {history.length===0 && <span>本次连接暂无操作记录</span>}
        {history.slice(-6).reverse().map((r,i)=><div key={i} title={receiptReason(r.reason ?? "")}>
          <time>{r.timestamp_ms?new Date(r.timestamp_ms).toLocaleTimeString("zh-CN",{hour12:false}):"—"}</time>
          <b>{formatAction(r.action)}</b><span data-result={r.result}>{uncertainButton(r.reason) ? "按钮未确认" : statusText[r.status]??r.status}</span>
        </div>)}
      </div>}
      {decideError && (
        <div
          className="flex items-center gap-1.5 rounded-lg bg-red-500/15 px-2 py-1 text-[11px] text-red-200 ring-1 ring-red-400/35"
          data-testid="hud-decide-error"
        >
          <IconError className="size-3.5 shrink-0 text-red-300" />
          <span className="truncate">{decideError}</span>
        </div>
      )}
    </section>
    );
  };

  const renderFooter = () => (
    <footer
      data-hud-interactive="true"
      className="hud-no-drag hud-card flex items-center justify-between gap-2 rounded-xl bg-surface/92 px-3 py-1.5 ring-1 ring-line-soft"
    >
      <div className="flex min-w-0 flex-col">
        <div className="flex items-center gap-1.5 text-xs">
          <span
            className={`size-2 rounded-full ${
              ctrlOwner === "script" ? "bg-emerald-400" : ctrlOwner === "autopilot" ? "bg-sky-400" : "bg-amber-400"
            }`}
          />
          <span className="truncate font-medium text-ink" data-testid="hud-control-owner">
            {execMode === "real"
              ? (waitingRound ? "全自动待命 · 等待本家牌局同步" : `自动执行 · ${activeModelName}`)
              : ctrlOwner === "script"
                ? `脚本 (${ctrl?.holder ?? "script"})`
                : ctrlOwner === "autopilot"
                  ? "AutoPilot"
                  : `人工观察 · ${activeModelName}`}
          </span>
        </div>
        <span className="truncate text-[10px] text-ink-3">
          {ctrl?.last_revoked
            ? `上次撤销: ${ctrl.last_revoked.client_id} (${ctrl.last_revoked.reason})`
            : `状态 #${snap?.seq ?? 0} · ${strategyLabels[activeStrategy] ?? activeStrategy}`}
        </span>
      </div>

      <div className="flex shrink-0 items-center gap-1.5">
        {ctrlOwner === "human" && ctrl?.last_revoked && (
          <button
            type="button"
            disabled={busyControl}
            onClick={handleHandback}
            data-testid="hud-handback-btn"
            className="rounded-lg bg-sky-500/20 px-2.5 py-1 text-xs font-medium text-sky-200 ring-1 ring-sky-400/40 hover:bg-sky-500/30 disabled:opacity-40"
          >
            交还控制
          </button>
        )}
        <button
          type="button"
          disabled={busyControl}
          onClick={handleTakeover}
          data-testid="hud-takeover-btn"
          className="inline-flex items-center gap-1 rounded-lg bg-amber-500/25 px-2.5 py-1 text-xs font-semibold text-amber-200 ring-1 ring-amber-400/50 transition-colors hover:bg-amber-500/35 disabled:opacity-40"
        >
          <IconError className="size-3.5 text-amber-300" />
          接管
        </button>
      </div>
    </footer>
  );

  const renderMainBody = (): ReactNode => {
    if (paneMode === "risk") {
      return <main className="flex min-h-0 flex-1 flex-col overflow-hidden">{renderRiskSection("flex-1")}</main>;
    }
    if (paneMode === "decision") {
      return (
        <>
          <main className="flex min-h-0 flex-1 flex-col overflow-hidden">{renderDecisionSection("flex-1")}</main>
          {renderControlsAndModelBar()}
          {renderFooter()}
        </>
      );
    }
    if (paneMode === "table") {
      return renderTableSection(true);
    }

    // 1-HUD 完整窗：根据 hudStyle 选择经典/战术/玄墨/极简/玻璃布局
    if (hudStyle === "minimal") {
      return (
        <>
          <div className="hud-card flex items-center justify-between gap-2 rounded-xl bg-surface/92 px-3 py-2 ring-1 ring-accent/40">
            <div className="min-w-0">
              <div className="text-[10px] text-ink-3">{activeModelName} · {shanten <= 0 ? "听牌" : `${shanten}向听`} · 危 {Math.round((risk?.table_danger_level ?? 0) * 100)}%</div>
              <div className="font-mono text-base font-bold text-sky-300" data-testid="hud-best-action">
                {formatAction(liveAction)}
              </div>
            </div>
            <div className="flex flex-col items-end font-mono text-[11px] tabular-nums text-ink-2">
              <span>Q {(ev?.q_raw ?? 0).toFixed(2)}</span>
              <span className="text-[10px] text-emerald-300">进张 {ukeireCount} 枚</span>
            </div>
          </div>
          {renderTableSection(true)}
          {/* Minimal 保持隐藏但仍保留 data-testid 结构或紧凑视图 */}
          <div className="grid min-h-0 flex-1 grid-cols-2 gap-2 overflow-hidden">
            {renderRiskSection()}
            {renderDecisionSection()}
          </div>
          {renderControlsAndModelBar()}
          {renderFooter()}
        </>
      );
    }

    if (hudStyle === "cyber") {
      return (
        <>
          <div className="hud-card flex items-center justify-between gap-3 rounded-xl bg-gradient-to-r from-surface/95 to-raised/90 px-3 py-2 ring-1 ring-accent-2/45">
            <div className="flex items-center gap-2.5">
              <span className="rounded-lg bg-accent/25 px-2.5 py-1 font-mono text-sm font-bold text-accent-soft ring-1 ring-accent/50">
                {formatAction(liveAction)}
              </span>
              <div className="flex flex-col">
                <span className="text-[11px] font-semibold text-ink">{activeModelName}</span>
                <span className="font-mono text-[10px] text-ink-3">
                  EV {(ev?.expected_utility ?? 0).toFixed(1)} · 概率 {Math.round((ev?.probability ?? 0) * 100)}%
                </span>
              </div>
            </div>
            <div className="text-right font-mono text-[11px]">
              <div className="text-amber-300">{shanten <= 0 ? "听牌" : `${shanten} 向听`}</div>
              <div className="text-[10px] text-rose-300">放铳险 {Math.round((risk?.table_danger_level ?? 0) * 100)}%</div>
            </div>
          </div>
          {renderTableSection()}
          <main className="grid min-h-0 flex-1 grid-cols-2 gap-2.5 overflow-hidden">
            {renderRiskSection()}
            {renderDecisionSection()}
          </main>
          {renderControlsAndModelBar()}
          {renderFooter()}
        </>
      );
    }

    // classic (原版保留) & ink & glass_pro: 经典左右双栏结构
    return (
      <>
        {renderTableSection()}
        <main className="grid min-h-0 flex-1 grid-cols-2 gap-2.5 overflow-hidden">
          {renderRiskSection()}
          {renderDecisionSection()}
        </main>
        {renderControlsAndModelBar()}
        {renderFooter()}
      </>
    );
  };

  return (
    <div
      className="hud-shell-surface relative mx-auto flex h-full w-full flex-col gap-2 overflow-hidden p-2.5 text-ink ring-1 ring-line backdrop-blur-md select-none"
      style={!window.hudOverlay ? { opacity } : undefined}
      data-testid="hud-root"
    >
      {/* 自定义皮肤/设计库壁纸层 */}
      {bgImageUrl && (
        <div
          aria-hidden
          className="pointer-events-none absolute inset-0 -z-10 bg-cover bg-center"
          style={{
            backgroundImage: `url(${bgImageUrl})`,
            filter: `blur(${Number(activeSkinMeta.skin?.bgBlur ?? 6)}px)`,
            opacity: Math.max(0.08, 1 - Number(activeSkinMeta.skin?.bgDim ?? 0.72)),
          }}
        />
      )}

      {/* 顶栏：拖拽把手 + 局况 + 通道状态 + 多窗切换 + 风格工作台 + 窗口控制 */}
      <header
        data-hud-interactive="true"
        onDoubleClick={() => void window.hudOverlay?.setMinimized?.(true)}
        {...dragHandlers}
        className="hud-drag hud-card flex flex-col gap-1.5 rounded-xl bg-surface/90 p-2 ring-1 ring-line-soft"
        title="按住拖动窗口，双击折叠"
      >
        <div className="flex items-center justify-between gap-1.5">
          <div className="flex min-w-0 items-center gap-1.5">
            <span className="cursor-grab rounded bg-inset px-1 py-0.5 font-mono text-[10px] text-ink-3 ring-1 ring-line-soft" title="拖拽移动窗口">
              ⋮⋮
            </span>
            <span className="inline-flex shrink-0 items-center gap-1 rounded-md bg-accent/20 px-1.5 py-0.5 text-[11px] font-semibold text-accent-soft ring-1 ring-accent/35">
              {waitingRound ? "等待牌局同步" : `${roundWindZh}风 · ${roundWindZh}${kyokuNum}局`}
            </span>
            <span className="truncate font-mono text-[10.5px] tabular-nums text-ink-2">
              {waitingRound ? "—" : `${honba}本 · ${remainingText}`}
            </span>
          </div>

          <div className="flex shrink-0 items-center gap-1 text-[10px]">
            <span
              className={`inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 ring-1 ${
                label === "实时"
                  ? "bg-emerald-400/12 text-emerald-300 ring-emerald-400/25"
                  : "bg-amber-400/12 text-amber-300 ring-amber-400/25"
              }`}
              title={linkTip}
              data-testid="hud-sse-badge"
            >
              <IconRunning className="size-2.5" />
              {label}
            </span>
            <span
              className={`rounded-full px-1.5 py-0.5 font-medium ring-1 ${
                execMode === "real" ? "bg-sky-400/15 text-sky-200 ring-sky-400/35" : "bg-raised text-ink-2 ring-line"
              }`}
              data-testid="hud-exec-mode-badge"
            >
              {execMode === "real" ? "Real" : "Sim"}
            </span>
            {hasAnomaly && (
              <span
                className="inline-flex items-center gap-1 rounded-full bg-red-500/20 px-1.5 py-0.5 font-semibold text-red-200 ring-1 ring-red-400/45"
                data-testid="hud-anomaly-badge"
                title={activeAnomalies.map((a) => `[${a.code}] ${a.message}`).join(" | ")}
              >
                <IconError className="size-2.5" />
                {activeAnomalies.length || 1}
              </span>
            )}
            <span
              className="hidden rounded-full bg-raised px-1.5 py-0.5 font-medium text-ink-2 ring-1 ring-line sm:inline-block"
              data-testid="hud-channel-badge"
              title={channel?.notice}
            >
              {channel?.channel_label ?? "Win32"}
            </span>

            <div className="hud-no-drag ml-1 flex items-center gap-1 border-l border-white/15 pl-1" data-testid="hud-window-controls">
              <button
                type="button"
                onMouseDown={(e) => e.stopPropagation()}
                onClick={(e) => void handleMinimizeHud(e)}
                data-testid="hud-minimize-btn"
                title="折叠为浮标"
                aria-label="缩小 HUD"
                className="inline-flex size-5 items-center justify-center rounded bg-inset/95 text-xs font-bold text-ink-2 ring-1 ring-line-soft transition-colors hover:bg-sky-500/20 hover:text-sky-200"
              >
                —
              </button>
              <button
                type="button"
                onMouseDown={(e) => e.stopPropagation()}
                onClick={(e) => void handleCloseHud(e)}
                data-testid="hud-close-btn"
                title="隐藏 HUD (Alt+Shift+O 唤回 · Shift+点击彻底退出进程)"
                aria-label="隐藏或退出 HUD"
                className="inline-flex size-5 items-center justify-center rounded bg-inset/95 text-xs font-bold text-ink-2 ring-1 ring-line-soft transition-colors hover:bg-red-500/25 hover:text-red-200"
              >
                ×
              </button>
            </div>
          </div>
        </div>

        {/* 各座分数 */}
        {paneMode !== "decision" && watch.show_scores_bar && scores.length > 0 && (
          <div className={`grid gap-1.5 ${seatCount === 3 ? "grid-cols-3" : "grid-cols-4"}`}>
            {scores.slice(0, seatCount).map((sc, seatIdx) => {
              const relWind = SEAT_WIND[(seatIdx - oya + seatCount) % seatCount];
              const isHero = seatIdx === focusSeat;
              return (
                <div
                  key={seatIdx}
                  className={`flex items-center justify-between rounded-lg px-2 py-0.5 text-[11px] ring-1 ${
                    isHero ? "bg-accent/18 text-ink ring-accent/45" : "bg-inset/90 text-ink-2 ring-line-soft"
                  }`}
                >
                  <span className="font-medium">
                    {relWind}
                    {isHero ? "*" : ""}
                  </span>
                  <span className="font-mono tabular-nums">{sc}</span>
                </div>
              );
            })}
          </div>
        )}

        {/* 工具条：宝牌 + 多窗布局 [1][2][3] + 样式预览 + 置顶/透明/穿透/重连 */}
        <div className="flex flex-wrap items-center justify-between gap-1.5 text-[10px] text-ink-3">
          {watch.show_dora ? (
            <div className="flex items-center gap-1">
              <span>宝:</span>
              <span className="font-mono text-ink-2">{doraList.length ? doraList.map((d) => formatTile(d)).join(" ") : "-"}</span>
              {kyotaku > 0 && <span className="ml-1 text-amber-300">供{kyotaku}</span>}
            </div>
          ) : (
            <div className="flex items-center gap-1 text-ink-4">
              <span>{activeSkinMeta.skinMode === "custom" ? "独立皮肤" : "跟随设计库"}</span>
            </div>
          )}

          <div className="hud-no-drag flex flex-wrap items-center gap-1">
            <div className="flex items-center overflow-hidden rounded bg-inset ring-1 ring-line-soft" title="切换 1/2/3 HUD 多窗拆分">
              {([1, 2, 3] as HudWindowLayout[]).map((n) => (
                <button
                  key={n}
                  type="button"
                  onClick={() => void handleSetWindowLayout(n)}
                  data-testid={`hud-layout-${n}-btn`}
                  className={`px-1.5 py-0.5 font-mono transition-colors ${
                    currentWindowLayout === n ? "bg-accent/30 text-accent-soft font-semibold" : "text-ink-3 hover:text-ink"
                  }`}
                >
                  {n}窗
                </button>
              ))}
            </div>

            <button
              type="button"
              onClick={() => {
                setAutoNextDrawerOpen(false);
                setStyleDrawerOpen((v) => !v);
              }}
              data-testid="hud-style-drawer-btn"
              className={`rounded px-1.5 py-0.5 ring-1 transition-colors ${
                styleDrawerOpen ? "bg-accent/25 text-accent-soft ring-accent/45" : "bg-inset text-ink-2 ring-line-soft hover:text-ink"
              }`}
              title="切换 HUD 视觉风格、设计库主题与交互习惯"
            >
              外观
            </button>

            <button
              type="button"
              onClick={toggleTopmost}
              data-testid="hud-topmost-btn"
              className={`rounded px-1.5 py-0.5 ring-1 transition-colors ${
                alwaysOnTop ? "bg-accent/25 text-accent-soft ring-accent/40" : "bg-inset text-ink-3 ring-line-soft hover:text-ink"
              }`}
              title="切换置顶 (Ctrl+Shift+T)"
            >
              置顶
            </button>

            <label className="inline-flex items-center gap-1 rounded bg-inset px-1.5 py-0.5 ring-1 ring-line-soft">
              <span>透</span>
              <input
                type="range"
                min={0.3}
                max={1}
                step={0.05}
                value={opacity}
                onChange={(e) => void changeOpacity(Number(e.target.value))}
                className="h-1 w-9 accent-accent"
                aria-label="窗口透明度"
              />
            </label>

            <button
              type="button"
              onClick={toggleClickThrough}
              data-testid="hud-clickthrough-btn"
              className={`rounded px-1.5 py-0.5 ring-1 transition-colors ${
                clickThrough ? "bg-amber-400/20 text-amber-200 ring-amber-400/40" : "bg-emerald-500/15 text-emerald-200 ring-emerald-400/35"
              }`}
              title="切换可交互/鼠标穿透 (Alt+Shift+H)"
            >
              {clickThrough ? "已穿透" : "可点击"}
            </button>

            <button
              type="button"
              disabled={reconnecting}
              onClick={(e) => void handleReconnectHud(e)}
              data-testid="hud-reconnect-btn"
              className="inline-flex items-center gap-1 rounded bg-sky-500/20 px-1.5 py-0.5 font-medium text-sky-200 ring-1 ring-sky-400/40 transition-colors hover:bg-sky-500/30 disabled:opacity-50"
              title="刷新窗口和牌桌连接，不重启服务（Shift+点击仅重载页面）"
            >
              {reconnecting ? "…" : "重连"}
            </button>
          </div>
        </div>

        {liveModelInfo?.config_warning && (
          <div role="status" className="text-[11px] text-amber-300">{liveModelInfo.config_warning}</div>
        )}
        {!link?.model_issue && liveModelInfo?.fallback && (
          <div role="status" title={modelTip} className="truncate text-[11px] text-amber-300">
            最近使用备用引擎 · {liveModelInfo.last_engine}
          </div>
        )}
        {(link?.model_issue || liveModelInfo?.warning) && (
          <div role="status" data-testid="hud-model-warning" className="text-[11px] text-amber-300">
            {link?.model_issue || liveModelInfo?.warning}
          </div>
        )}
        {hasAnomaly && watch.show_anomalies && (
          <div
            className="flex flex-col gap-1 rounded-lg bg-red-500/12 px-2 py-1 text-[10px] text-red-200 ring-1 ring-red-400/35"
            data-testid="hud-anomaly-banner"
          >
            {activeAnomalies.slice(0, 2).map((item, idx) => (
              <div key={item.id ?? `${item.code}-${idx}`} className="flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1 truncate font-medium">
                  <IconError className="size-3 shrink-0 text-red-300" />
                  <span className="truncate">{receiptReason(item.message ?? "")}</span>
                </span>
                <span className="shrink-0 rounded bg-red-500/20 px-1 py-0.2 font-mono text-[9px] text-red-100">{item.code}</span>
              </div>
            ))}
          </div>
        )}
      </header>

      {/* 主体内容区（随 1/2/3 HUD 窗与设计样式动态变化） */}
      {renderMainBody()}

      {/* HUD 内置样式/多窗/设计库同步预览工作台 */}
      {styleDrawerOpen && (
        <aside
          data-hud-interactive="true"
          data-testid="hud-style-drawer"
          className="hud-no-drag absolute inset-x-2.5 top-[86px] z-50 flex max-h-[540px] flex-col gap-2.5 overflow-y-auto rounded-2xl bg-canvas/97 p-3 text-ink shadow-[0_18px_48px_-10px_rgb(0_0_0/0.92)] ring-1 ring-accent/45 backdrop-blur-xl"
        >
          <div className="flex items-center justify-between border-b border-line-soft pb-2">
            <div>
              <h3 className="text-xs font-semibold text-ink">HUD 视觉模板 · 状态预览 · 多窗</h3>
              <p className="text-[10px] text-ink-3">支持经典双栏、赛博战术、和风玄墨、极简、毛玻璃 + 设计库实时换肤</p>
            </div>
            <button
              type="button"
              onClick={() => setStyleDrawerOpen(false)}
              className="rounded-lg bg-inset px-2 py-1 text-xs text-ink-3 ring-1 ring-line-soft hover:text-ink"
            >
              ×
            </button>
          </div>

          <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
            {HUD_STYLE_PRESETS.map((st) => {
              const on = hudStyle === st.id;
              return (
                <button
                  key={st.id}
                  type="button"
                  data-testid={`hud-style-opt-${st.id}`}
                  onClick={() => void patchHudPrefs({ hud_style: st.id as HudStyleId }, `HUD 风格已切换：${st.name}`)}
                  className={`flex flex-col gap-1 rounded-xl p-2 text-left ring-1 transition-all ${
                    on ? "bg-accent/20 ring-2 ring-accent" : "bg-surface/80 ring-line-soft hover:ring-ink-3"
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="text-[11px] font-semibold text-ink">{st.name}</span>
                    <span className="rounded bg-inset px-1 font-mono text-[9px] text-accent-soft">{st.badge}</span>
                  </div>
                  <p className="text-[9.5px] leading-3.5 text-ink-3">{st.desc}</p>
                </button>
              );
            })}
          </div>

          <div className="flex flex-col gap-1.5 border-t border-line-soft pt-2">
            <div className="flex items-center justify-between text-[10.5px]">
              <span className="font-medium text-ink-2">皮肤来源 & 配色主题</span>
              <div className="flex items-center overflow-hidden rounded-md bg-inset ring-1 ring-line-soft">
                {(
                  [
                    { id: "follow_console", label: "跟随控制台设计库" },
                    { id: "custom", label: "HUD 独立皮肤" },
                  ] as Array<{ id: HudSkinMode; label: string }>
                ).map((mode) => (
                  <button
                    key={mode.id}
                    type="button"
                    data-testid={`hud-skin-mode-${mode.id}`}
                    onClick={() =>
                      void patchHudPrefs(
                        {
                          skin_mode: mode.id,
                          sync_design_library: mode.id === "follow_console",
                        },
                        `皮肤模式已切换：${mode.label}`,
                      )
                    }
                    className={`px-2 py-0.5 text-[10px] transition-colors ${
                      activeSkinMeta.skinMode === mode.id
                        ? "bg-accent/25 font-semibold text-ink"
                        : "text-ink-3 hover:text-ink"
                    }`}
                  >
                    {mode.label}
                  </button>
                ))}
              </div>
            </div>
            <div className="flex flex-wrap gap-1">
              {Object.entries(DESIGN_THEMES).map(([id, t]) => {
                const activeTheme = (activeSkinMeta.skin?.theme || "riichi") === id;
                return (
                  <button
                    key={id}
                    type="button"
                    onClick={() => {
                      if (activeSkinMeta.skinMode === "custom") {
                        void patchHudPrefs({
                          skin_mode: "custom",
                          sync_design_library: false,
                          hud_skin: { ...(prefs.hud_skin || prefs.design || {}), theme: id },
                        });
                      } else {
                        void patchHudPrefs({
                          skin_mode: "follow_console",
                          sync_design_library: true,
                          design: { ...(prefs.design || {}), theme: id },
                        });
                      }
                    }}
                    className={`inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[10px] ring-1 ${
                      activeTheme ? "bg-accent/25 text-ink ring-accent" : "bg-inset text-ink-3 ring-line-soft hover:text-ink"
                    }`}
                  >
                    <span className="size-2 rounded-full" style={{ background: t.colors.accent }} />
                    {t.name}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="flex flex-col gap-1.5 border-t border-line-soft pt-2">
            <div className="flex items-center justify-between text-[10.5px]">
              <span className="font-medium text-ink-2">启动穿透模式 & 关闭行为</span>
              <span className="text-[10px] text-ink-3">即时写入配置</span>
            </div>
            <div className="grid grid-cols-3 gap-1 text-[10px]">
              {(
                [
                  { id: "clickable", label: "直接可点" },
                  { id: "smart_hover", label: "智能防误触" },
                  { id: "passthrough", label: "全程穿透" },
                ] as Array<{ id: HudStartupMode; label: string }>
              ).map((m) => {
                const activeMode = (prefs.launch?.startup_mode || "clickable") === m.id;
                return (
                  <button
                    key={m.id}
                    type="button"
                    onClick={() => {
                      lastSyncedStartupModeRef.current = m.id;
                      setClickThrough(m.id !== "clickable");
                      if (window.hudOverlay?.setStartupMode) {
                        void window.hudOverlay.setStartupMode(m.id);
                      } else {
                        void window.hudOverlay?.setIgnoreMouseEvents?.(m.id !== "clickable");
                      }
                      void patchHudPrefs(
                        {
                          default_click_through: m.id !== "clickable",
                          launch: { ...DEFAULT_LAUNCH, ...(prefs.launch || {}), startup_mode: m.id },
                        },
                        `启动穿透已设为：${m.label}`,
                      );
                    }}
                    className={`rounded-md px-1.5 py-1 ring-1 ${
                      activeMode ? "bg-accent/25 font-semibold text-ink ring-accent" : "bg-inset text-ink-3 ring-line-soft hover:text-ink"
                    }`}
                  >
                    {m.label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="flex flex-col gap-1.5 border-t border-line-soft pt-2">
            <div className="flex items-center justify-between text-[10.5px]">
              <span className="font-medium text-ink-2">实时监视内容开关</span>
              <span className="text-[10px] text-ink-3">按需隐藏模块以减小遮挡</span>
            </div>
            <div className="grid grid-cols-3 gap-1 text-[10px]">
              {(
                [
                  ["show_scores_bar", "各家点数"],
                  ["show_dora", "宝牌/供托"],
                  ["show_hand", "手牌/副露"],
                  ["show_rivers", "四家牌河"],
                  ["show_shanten", "向听进张"],
                  ["show_tenpai_risk", "他家听牌率"],
                  ["show_defense", "安全/防守"],
                  ["show_action_scores", "EV与评分"],
                  ["show_efficiency", "切牌效率"],
                  ["show_ev_ranking", "策略排序"],
                  ["show_controls", "底栏操控条"],
                  ["show_auto_next", "续局按钮"],
                  ["show_anomalies", "异常横幅"],
                ] as Array<[keyof HudWatchConfig, string]>
              ).map(([key, label]) => {
                const enabled = watch[key] !== false;
                return (
                  <label
                    key={key}
                    className={`flex cursor-pointer items-center gap-1 rounded-md px-1.5 py-0.5 ring-1 ${
                      enabled ? "bg-accent/15 text-ink ring-accent/35" : "bg-inset text-ink-3 ring-line-soft"
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={enabled}
                      onChange={(e) =>
                        void patchHudPrefs({
                          watch: { ...watch, [key]: e.target.checked },
                        })
                      }
                      className="accent-accent"
                    />
                    <span className="truncate">{label}</span>
                  </label>
                );
              })}
            </div>
          </div>

          <div className="grid grid-cols-2 gap-1.5 border-t border-line-soft pt-2 text-[10.5px]">
            <button
              type="button"
              onClick={() => void window.hudOverlay?.resetBounds?.()}
              className="rounded-lg bg-inset px-2 py-1.5 text-ink-2 ring-1 ring-line-soft hover:text-ink"
            >
              重置各窗口默认停靠位置
            </button>
            <button
              type="button"
              onClick={() => void window.hudOverlay?.quitApp?.()}
              className="rounded-lg bg-rose-500/20 px-2 py-1.5 font-medium text-rose-200 ring-1 ring-rose-400/40 hover:bg-rose-500/35"
            >
              彻底退出 HUD 进程
            </button>
          </div>
        </aside>
      )}

      {/* 全自动续局配置面板（保持既有功能完整） */}
      {autoNextDrawerOpen && (
        <aside
          data-hud-interactive="true"
          data-testid="hud-autoqueue-drawer"
          className="hud-no-drag absolute inset-x-3 bottom-[82px] z-40 flex max-h-[430px] flex-col gap-2.5 overflow-y-auto rounded-2xl bg-canvas/96 p-3 text-ink shadow-[0_18px_42px_-12px_rgb(0_0_0/0.9)] ring-1 ring-indigo-400/40 backdrop-blur-xl"
        >
          <div className="flex items-center justify-between gap-2 border-b border-white/10 pb-2">
            <div className="flex items-center gap-2">
              <span className="text-xs font-semibold text-indigo-100">全自动段位续局</span>
              <span className="rounded-full bg-indigo-500/20 px-2 py-0.5 text-[10px] font-medium text-indigo-200 ring-1 ring-indigo-400/35">
                {autoNextPlayers === "3p" ? "三人" : "四人"} · {autoNextRoundMode === "east" ? "东风" : "半庄"}
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={autoNextBusy || guardStopped || guardBusy || execMode !== "real"}
                onClick={(e) => {
                  e.stopPropagation();
                  void patchAutoNextConfig(
                    { enabled: !autoNextEnabled },
                    !autoNextEnabled ? "全自动续局已开启（终局后自动匹配）" : "全自动续局已关闭",
                  );
                }}
                data-testid="hud-autoqueue-enable-btn"
                className={`rounded-lg px-2 py-1 text-[11px] font-semibold ring-1 transition-colors ${
                  autoNextEnabled
                    ? "bg-emerald-500/25 text-emerald-200 ring-emerald-400/45"
                    : "bg-inset text-ink-2 ring-line-soft hover:text-ink"
                }`}
              >
                {autoNextEnabled ? "终局续局: 开" : "终局续局: 关"}
              </button>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  setAutoNextDrawerOpen(false);
                }}
                aria-label="收起续局面板"
                className="inline-flex size-6 items-center justify-center rounded-lg bg-inset text-xs text-ink-3 ring-1 ring-line-soft hover:text-ink"
              >
                ×
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-[11px]" data-testid="hud-quota">
            <span className="mr-auto text-ink-2" aria-live="polite">
              {autoNext?.max_games == null ? "正在读取局数" : autoNext.max_games === 0
                ? "永续 · 不限局数" : `已开 ${autoNext.games_started ?? 0} / ${autoNext.max_games} 局`}
            </span>
            <button type="button" className="rounded-lg bg-inset px-2 py-1 ring-1 ring-line-soft disabled:opacity-50"
              disabled={autoNextBusy || !autoNext?.max_games}
              onClick={() => { setLimitDraft(""); void patchAutoNextConfig({max_games:0}, "已设为永续"); }}>
              设为永续
            </button>
            <input type="number" min="1" step="1" aria-label="本次运行累计局数上限"
              className="w-16 rounded-lg bg-inset px-1 py-1 text-ink" placeholder="总局数"
              value={limitDraft} onChange={e => setLimitDraft(e.target.value)} />
            <button type="button" className="rounded-lg bg-inset px-2 py-1 ring-1 ring-line-soft disabled:opacity-50"
              disabled={autoNextBusy || autoNext?.max_games == null || !Number.isSafeInteger(Number(limitDraft)) || Number(limitDraft)<1}
              onClick={() => { void patchAutoNextConfig({max_games:Number(limitDraft)}, "已更新累计局数上限"); setLimitDraft(""); }}>
              限局
            </button>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div className="flex flex-col gap-1">
              <span className="text-[10px] text-ink-3">对局人数</span>
              <div className="grid grid-cols-2 gap-1 rounded-lg bg-inset p-1 ring-1 ring-line-soft">
                {(["4p", "3p"] as const).map((pl) => (
                  <button
                    key={pl}
                    type="button"
                    disabled={autoNextBusy}
                    onClick={(e) => {
                      e.stopPropagation();
                      void patchAutoNextConfig({ players: pl });
                    }}
                    className={`rounded-md py-1 text-[11px] font-medium transition-colors ${
                      autoNextPlayers === pl ? "bg-sky-500/30 text-sky-100 ring-1 ring-sky-400/50" : "text-ink-3 hover:text-ink"
                    }`}
                  >
                    {pl === "4p" ? "四人麻将" : "三人麻将"}
                  </button>
                ))}
              </div>
            </div>

            <div className="flex flex-col gap-1">
              <span className="text-[10px] text-ink-3">局制选择</span>
              <div className="grid grid-cols-2 gap-1 rounded-lg bg-inset p-1 ring-1 ring-line-soft">
                {(
                  [
                    ["south", "半庄(东南)"],
                    ["east", "东风(一风)"],
                  ] as const
                ).map(([rm, lbl]) => (
                  <button
                    key={rm}
                    type="button"
                    disabled={autoNextBusy}
                    onClick={(e) => {
                      e.stopPropagation();
                      void patchAutoNextConfig({ round_mode: rm });
                    }}
                    className={`rounded-md py-1 text-[11px] font-medium transition-colors ${
                      autoNextRoundMode === rm ? "bg-indigo-500/35 text-indigo-100 ring-1 ring-indigo-400/50" : "text-ink-3 hover:text-ink"
                    }`}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div className="flex flex-col gap-1">
            <div className="flex items-center justify-between text-[10px] text-ink-3">
              <span>段位场准入判定</span>
              <span className="font-mono text-sky-200">
                目标: {autoNext?.tier_label ?? tierLabelsShort[autoNext?.active_tier ?? autoNextTier] ?? autoNextTier}
              </span>
            </div>
            <div className="grid grid-cols-3 gap-1">
              {(["auto_highest", "king", "jade", "gold", "silver", "copper"] as const).map((tierKey) => {
                const dec = tierKey === "auto_highest" ? "Yes" : autoNextDecisions[tierKey] ?? "Yes";
                const isSelected = autoNextTier === tierKey;
                const isBlocked = dec === "No";
                return (
                  <button
                    key={tierKey}
                    type="button"
                    disabled={autoNextBusy}
                    onClick={(e) => {
                      e.stopPropagation();
                      void patchAutoNextConfig({ tier: tierKey });
                    }}
                    className={`flex items-center justify-between rounded-lg px-2 py-1 text-[11px] font-medium ring-1 transition-colors ${
                      isSelected
                        ? "bg-indigo-500/30 text-indigo-100 ring-indigo-400/55"
                        : isBlocked
                          ? "bg-inset/50 text-ink-4 ring-line-soft/60"
                          : "bg-inset text-ink-2 ring-line-soft hover:text-ink"
                    }`}
                  >
                    <span>{tierLabelsShort[tierKey]}</span>
                    {tierKey !== "auto_highest" && (
                      <span
                        className={`rounded px-1 font-mono text-[9px] ${
                          isBlocked ? "bg-rose-500/20 text-rose-300" : "bg-emerald-500/20 text-emerald-300"
                        }`}
                      >
                        {dec}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-inset/90 px-2.5 py-1.5 text-[10px] text-ink-2 ring-1 ring-line-soft">
            <span>
              画面 {autoNext?.last_screen ?? "待探测"}
              {autoNext?.last_confidence ? ` (${Math.round(autoNext.last_confidence * 100)}%)` : ""}
            </span>
            <span className="font-mono tabular-nums text-ink-3">
              开局 {autoNext?.games_started ?? 0} · 终局 {autoNext?.games_finished ?? 0}
            </span>
            {tableTheme && (
              <span data-testid="hud-table-color" className="flex w-full flex-wrap items-center gap-1 text-[12px] text-ink">
                {tableTone && <span aria-hidden="true" className="size-2 rounded-full" style={{backgroundColor: tableTone[1]}} />}
                {tableTone ? <span>桌布偏{tableTone[0]} · 颜色置信度 {Math.round(tableTheme.confidence * 100)}%</span>
                           : <span>桌布颜色待确认</span>}
                {tableTheme.adapted && <span className="text-ink-2">· 已补偿亮度</span>}
              </span>
            )}
          </div>

          <div role="status" className="text-[12px] text-ink">{autoNext?.cancel_pending ? "待确认退出" : (phaseLabelMap[autoNextPhase] ?? autoNextPhase)} · {autoNext?.cancel_pending ? "取消排队未确认，可再次中止" : autoNextActive && !autoNextBusy ? "正在监测游戏窗口" : queueNotice || (autoNextPhase === "aborted" ? "等待重新开启" : autoNext?.last_action || "等待操作")}</div>
          {autoNext?.last_error?.message && (
            <div
              className="flex items-start gap-1.5 rounded-lg bg-rose-500/15 px-2.5 py-1.5 text-[10px] text-rose-200 ring-1 ring-rose-400/35"
              data-testid="hud-autoqueue-error"
            >
              <IconError className="mt-0.5 size-3 shrink-0 text-rose-300" />
              <div className="min-w-0 flex-1 break-words">
                <div className="font-semibold">
                  [{autoNext.last_error.code ?? "error"}] {autoNext.last_error.message}
                </div>
              </div>
            </div>
          )}

          <div className="flex items-center justify-between gap-1.5 pt-0.5">
            <button
              type="button"
              disabled={autoNextBusy}
              onClick={(e) => void handleProbeVision(e)}
              data-testid="hud-autoqueue-probe-btn"
              className="rounded-lg bg-inset px-2.5 py-1.5 text-[11px] font-medium text-ink-2 ring-1 ring-line-soft hover:text-ink disabled:opacity-50"
            >
              {probingVision ? "探测中…" : "画面探测"}
            </button>
            <button
              type="button"
              disabled={guardStopped || guardBusy || execMode !== "real" || autoNextBusy || autoNextActive}
              onClick={(e) => void handleStartAutoNext(e)}
              data-testid="hud-autoqueue-start-btn"
              className="flex-1 rounded-lg bg-sky-500/25 px-3 py-1.5 text-[11px] font-semibold text-sky-100 ring-1 ring-sky-400/50 hover:bg-sky-500/35 disabled:opacity-50"
            >
              {autoNext?.cancel_pending ? "复核退出状态后重新匹配" : "立即自动识别并匹配下一把"}
            </button>
            <button
              type="button"
              disabled={stopping}
              onClick={(e) => void handleAbortAutoNext(e)}
              data-testid="hud-autoqueue-stop-btn"
              className="rounded-lg bg-rose-500/30 px-3 py-1.5 text-[11px] font-semibold text-rose-100 ring-1 ring-rose-400/55 hover:bg-rose-500/45 disabled:opacity-50"
            >
              人为中止续局
            </button>
          </div>
        </aside>
      )}

      {toasts.slice(-1).map(t=><div key={t.id} role="status" className="pointer-events-none fixed inset-x-4 top-20 z-50 rounded-xl bg-raised/95 px-3 py-2 text-center text-xs font-medium text-ink shadow-lg ring-1" style={{borderLeft:t.variant==="error"?"3px solid #fb7185":"3px solid #34d399"}}>{t.text}</div>)}
    </div>
  );
}
