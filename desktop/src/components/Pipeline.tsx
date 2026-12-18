import { useEffect, useState, type ReactNode } from "react";
import type { ChainState, ServiceRow, Settings, StepId, StepRunState } from "../types";
import { STEP_META, STEP_ORDER, formatMs } from "../ui";
import { IconCheck, IconMinus, IconX } from "./Icons";
import { Spinner } from "./Spinner";
import { SLOW_MS, stepTimings } from "./StartupTimes";

/** 一环在链路图上的显示状态：有编排记录时用编排结果，否则用实时状态 */
type NodeState = StepRunState | "live-ok" | "live-off" | "live-bad" | "excluded";

const OP_TEXT: Record<string, string> = {
  up: "全部启动",
  down: "全部停止",
  start: "启动",
  stop: "停止",
};

function nodeStyle(s: NodeState) {
  switch (s) {
    case "ok":
    case "live-ok":
      return { ring: "ring-emerald-400/50 bg-emerald-400/15 text-emerald-300", text: "text-emerald-300" };
    case "failed":
    case "live-bad":
      return { ring: "ring-red-400/70 bg-red-400/20 text-red-200 shadow-[0_0_0_6px_rgb(248_113_113/0.12)]", text: "text-red-300" };
    case "running":
      return { ring: "ring-accent-soft/70 bg-accent/20 text-accent-soft shadow-[0_0_0_6px_color-mix(in_srgb,var(--color-accent)_15%,transparent)]", text: "text-accent-soft" };
    case "skipped":
    case "excluded":
      return { ring: "ring-line bg-inset text-ink-4 border border-dashed border-line", text: "text-ink-4" };
    default:
      return { ring: "ring-line bg-raised text-ink-3", text: "text-ink-3" };
  }
}

/** 终端日志里的状态标签，仿 systemd 开机日志 */
const TAG: Record<NodeState, { t: string; c: string }> = {
  ok: { t: "  OK  ", c: "text-emerald-300" },
  "live-ok": { t: "  OK  ", c: "text-emerald-300" },
  failed: { t: " FAIL ", c: "text-red-300" },
  "live-bad": { t: " FAIL ", c: "text-red-300" },
  running: { t: " .... ", c: "text-accent-soft" },
  pending: { t: " WAIT ", c: "text-ink-4" },
  skipped: { t: " SKIP ", c: "text-ink-4" },
  "live-off": { t: " OFF  ", c: "text-ink-3" },
  excluded: { t: "  --  ", c: "text-ink-4" },
};

function NodeIcon({ s }: { s: NodeState }) {
  if (s === "running") return <Spinner className="size-4" />;
  if (s === "ok" || s === "live-ok") return <IconCheck />;
  if (s === "failed" || s === "live-bad") return <IconX />;
  return <IconMinus />;
}

const LIVE_TEXT: Partial<Record<NodeState, string>> = {
  "live-ok": "运行中",
  "live-off": "未运行",
  "live-bad": "异常",
  excluded: "不自动打开",
};

interface Props {
  chain: ChainState;
  services: ServiceRow[] | null;
  settings: Settings;
  onRetry: () => void;
  /** 某一环失败时，最该去的地方 */
  onFix: (id: StepId) => void;
  onShowLog: (id: StepId) => void;
  /** 当前时间，用来显示正在启动那一环已经等了多久 */
  now?: number;
}

const BAR_LINGER_MS = 2500;

/** 卡片顶边的进度条：执行中显示，结束后停留一会儿再淡出。只读 chain 的状态，不参与任何逻辑。 */
function ProgressBar({ chain }: { chain: ChainState }) {
  const [visible, setVisible] = useState(chain.running);
  useEffect(() => {
    if (chain.running) {
      setVisible(true);
      return;
    }
    const left = chain.finished_ms ? BAR_LINGER_MS - (Date.now() - chain.finished_ms) : 0;
    if (left <= 0) {
      setVisible(false);
      return;
    }
    setVisible(true);
    const t = setTimeout(() => setVisible(false), left);
    return () => clearTimeout(t);
  }, [chain.running, chain.finished_ms]);

  const total = chain.steps.length;
  const finished = chain.steps.filter((s) => s.state === "ok" || s.state === "failed" || s.state === "skipped").length;
  const halfway = chain.steps.some((s) => s.state === "running") ? 0.5 : 0;
  const failedAt = chain.failed ? chain.steps.findIndex((s) => s.id === chain.failed) : -1;
  let frac = total ? (finished + halfway) / total : 0;
  if (!chain.running) frac = failedAt >= 0 ? (failedAt + 1) / Math.max(total, 1) : 1;
  frac = Math.max(chain.running ? 0.04 : 0, Math.min(1, frac));

  const tone = chain.running
    ? "bg-linear-to-r from-accent via-accent-hi to-sky-400"
    : chain.ok === false || chain.error
      ? "bg-red-400"
      : "bg-emerald-400";

  return (
    <div
      aria-hidden
      className="pointer-events-none absolute inset-x-0 top-0 h-[3px] overflow-hidden bg-white/[0.04] transition-opacity duration-500"
      style={{ opacity: visible ? 1 : 0 }}
    >
      {/* key：新一轮执行时重新挂载，进度不会从上一轮的 100% 倒着缩回来 */}
      <div key={chain.started_ms} className={`progress-fill absolute inset-0 ${tone}`} style={{ transform: `scaleX(${frac})` }} />
      {chain.running && <div className="progress-sheen absolute inset-y-0 left-0 w-1/4" />}
    </div>
  );
}

/** 连到中继端口要多久：本机 50 ms 以内正常，再往上多半是在忙或卡住 */
function Rtt({ row }: { row?: ServiceRow }) {
  const ms = row?.status === "running" ? row.latency_ms : null;
  if (ms == null) return null;
  const tone = ms < 50 ? "text-emerald-300/80" : ms < 300 ? "text-amber-300" : "text-red-300";
  const w = Math.min(100, Math.max(6, (Math.log10(Math.max(1, ms)) / 3) * 100));
  return (
    <span className="mt-1 flex items-center gap-1.5 font-mono text-[10.5px] text-ink-4" title="连到中继端口的耗时，每 3 秒测一次">
      RTT
      <span className="relative h-1 w-10 overflow-hidden rounded-full bg-line-soft">
        <span className={`absolute inset-y-0 left-0 rounded-full bg-current opacity-70 ${tone}`} style={{ width: `${w}%` }} />
      </span>
      <span className={tone}>{ms} ms</span>
    </span>
  );
}

export function Pipeline({ chain, services, settings, onRetry, onFix, onShowLog, now }: Props) {
  const timing = stepTimings(chain, now ?? Date.now());
  // 只有“全部启动”的记录画到链路上；单步操作和停止只在卡片和顶部提示里体现
  const showRun = chain.op === "up" && chain.steps.length > 0;
  const runSteps = new Map(chain.steps.map((s) => [s.id, s]));

  const nodes = STEP_ORDER.map((id) => {
    const run = showRun ? runSteps.get(id) : undefined;
    const live = services?.find((s) => s.id === id);
    let state: NodeState;
    let detail = "";
    if (run) {
      state = run.state;
      detail = run.detail || (run.state === "pending" ? "等待前一环" : "");
    } else if (id === "game" && !settings.launch_game && live?.status !== "running") {
      state = "excluded";
    } else {
      state = live?.status === "running" ? "live-ok" : live?.status === "error" ? "live-bad" : "live-off";
      detail = live?.message ?? "";
    }
    const elapsed = run?.state === "running" ? (timing.get(id)?.elapsed ?? null) : null;
    return { id, state, detail: detail || LIVE_TEXT[state] || "", ms: run?.ms ?? null, elapsed, slow: elapsed != null && elapsed > SLOW_MS };
  });

  const failed = showRun && chain.failed ? chain.steps.find((s) => s.id === chain.failed) : undefined;
  const runningStep = chain.steps.find((s) => s.state === "running");

  let headline: ReactNode;
  if (chain.running) {
    headline = (
      <span className="text-accent-soft">
        正在{OP_TEXT[chain.op] ?? "执行"}
        {runningStep && <> · {STEP_META[runningStep.id].name}</>}
      </span>
    );
  } else if (chain.op === "up" && chain.partial) {
    headline = (
      <span className="text-amber-200">
        基础服务已启动，但实时悬浮窗 (HUD) 未启动
      </span>
    );
  } else if (chain.op === "up" && chain.ok) {
    headline = (
      <span className="text-emerald-300">
        全部启动完成 · 用时 {formatMs((chain.finished_ms ?? 0) - chain.started_ms)}
      </span>
    );
  } else if (chain.op === "up" && chain.ok === false) {
    headline = (
      <span className="text-red-300">
        全部启动停在「{failed ? STEP_META[failed.id].name : "未知"}」这一环
      </span>
    );
  } else if (chain.op === "down" && chain.ok) {
    headline = (
      <span className="text-ink-2">
        全部停止完成 · 用时 {formatMs((chain.finished_ms ?? 0) - chain.started_ms)}
      </span>
    );
  } else if (chain.op === "down" && chain.ok === false) {
    const stuck = chain.steps.find((s) => s.id === chain.failed);
    headline = (
      <span className="text-red-300">全部停止时「{stuck ? STEP_META[stuck.id].name : "未知"}」没停下来</span>
    );
  } else if (chain.op && OP_TEXT[chain.op]) {
    headline = <span className="text-ink-3">实时状态 · 上次操作：{OP_TEXT[chain.op]}</span>;
  } else {
    headline = <span className="text-ink-3">实时状态</span>;
  }

  const cmd = chain.op ? `${chain.op}${chain.step ? ` ${chain.step}` : ""}${chain.op === "up" && settings.launch_game ? " --game" : ""}` : "status --watch";

  return (
    <section className="term" data-status={failed || chain.error ? "error" : undefined}>
      <ProgressBar chain={chain} />
      <div className="term-bar">
        <span className="term-dots" aria-hidden>
          <i />
          <i />
          <i />
        </span>
        <span>
          <span className="text-emerald-300/80">mahjong@desk</span>
          <span className="text-ink-4">:</span>
          <span className="text-accent-soft">~/chain</span>
          <span className="text-ink-4">$ </span>
          <span className="text-ink-2">{cmd}</span>
        </span>
        <span className="ml-auto min-w-0 truncate font-sans text-[13px]">{headline}</span>
      </div>

      <div className="px-6 pb-3 pt-5">
        <div className="mb-5 flex items-baseline gap-3">
          <h2 className="term-title">启动链路</h2>
          <span className="mono-label">pipeline · {nodes.length} stages</span>
        </div>

        <ol className="grid grid-cols-5">
          {nodes.map((n, i) => {
            // 正在启动但超过 10 秒：节点换成红色，图标仍是转圈
            const st = nodeStyle(n.slow ? "failed" : n.state);
            const tag = TAG[n.state];
            const prev = i > 0 ? nodes[i - 1] : null;
            const lineDone = prev && (prev.state === "ok" || prev.state === "live-ok");
            const lineActive = n.state === "running";
            return (
              <li key={n.id} className="group relative flex flex-col items-center px-2 text-center">
                {i > 0 && (
                  // 连线：底轨 + 填充层；前一环完成时填充层从左往右长满，执行中换成流动虚线
                  <span
                    aria-hidden
                    className="absolute top-[21px] right-[calc(50%+30px)] left-[calc(-50%+30px)] h-[2px] overflow-hidden rounded-full bg-line"
                  >
                    {lineActive ? (
                      <span className="flowing" />
                    ) : (
                      // 只在长满时做动画；新一轮开始时直接清零，不往回缩
                      <span
                        className="progress-fill absolute inset-0 rounded-full bg-linear-to-r from-emerald-400/40 to-emerald-300/80"
                        style={{ transform: `scaleX(${lineDone ? 1 : 0})`, transition: lineDone ? undefined : "none" }}
                      />
                    )}
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => n.id !== "game" && onShowLog(n.id)}
                  title={n.id === "game" ? STEP_META[n.id].name : `${STEP_META[n.id].name}：点开日志`}
                  className={`relative grid size-11 place-items-center rounded-xl ring-2 transition-[box-shadow,background-color,color,transform] duration-300 group-hover:-translate-y-0.5 group-hover:shadow-[0_0_0_6px_color-mix(in_srgb,var(--color-accent)_14%,transparent)] ${st.ring} ${
                    n.state === "ok" ? "node-pop" : ""
                  } ${n.id !== "game" ? "cursor-pointer" : "cursor-default"}`}
                >
                  <NodeIcon s={n.state} />
                  <span className="absolute -top-2 -right-2 rounded-md bg-inset px-1 font-mono text-[9.5px] leading-4 text-ink-4 ring-1 ring-line">
                    {String(i + 1).padStart(2, "0")}
                  </span>
                </button>
                <div className="mt-2.5 flex items-baseline gap-1.5">
                  <span className="text-sm font-semibold text-ink">{STEP_META[n.id].name}</span>
                  {n.id === "port" && <span className="font-mono text-xs text-ink-4">:{settings.port}</span>}
                </div>
                <p className={`mt-1 font-mono text-[11px] leading-4 ${n.slow ? "font-semibold text-red-300" : tag.c}`} title={n.detail}>
                  {tag.t.trim() === "...." ? "RUN" : tag.t.trim()}
                  {n.ms != null && (n.state === "ok" || n.state === "failed") && <span className="text-ink-4"> · {formatMs(n.ms)}</span>}
                  {n.elapsed != null && <> · {Math.floor(n.elapsed / 1000)} s{n.slow ? " > 10 s" : ""}</>}
                </p>
                <Rtt row={services?.find((s) => s.id === n.id)} />
              </li>
            );
          })}
        </ol>
      </div>

      {/* 终端日志：每一环一行，仿开机日志；点一行打开那个服务的日志 */}
      <div className="mx-3 mb-3 rounded-xl bg-black/20 py-2 ring-1 ring-line-soft">
        {nodes.map((n) => {
          const tag = TAG[n.state];
          return (
            <div
              key={n.id}
              className="log-line"
              data-click={n.id !== "game" ? "1" : undefined}
              onClick={() => n.id !== "game" && onShowLog(n.id)}
              title={n.id !== "game" ? `${STEP_META[n.id].name}：点开日志` : undefined}
            >
              <span className="whitespace-pre text-ink-4">
                [<span className={n.slow ? "text-red-300" : tag.c}>{n.slow ? " SLOW " : tag.t}</span>]
              </span>
              <span className="truncate text-ink">{STEP_META[n.id].name}</span>
              <span className="text-ink-4">{n.id === "port" ? `:${settings.port}` : ""}</span>
              <span className="text-right tabular-nums text-ink-3">
                {n.elapsed != null ? `${Math.floor(n.elapsed / 1000)} s` : n.ms != null ? formatMs(n.ms) : ""}
              </span>
              <span className={`truncate font-sans text-[12.5px] ${n.slow ? "text-red-300" : "text-ink-2"}`} title={n.detail}>
                {n.detail || "—"}
                {n.slow && "（超过 10 秒还没起来）"}
              </span>
            </div>
          );
        })}
        <div className="log-line">
          <span className="text-emerald-300/80">mahjong@desk</span>
          <span className="col-span-4 text-ink-4">
            ~$ {chain.running ? <span className="text-ink-3">{cmd} </span> : null}
            <span className="cursor-blink" aria-hidden />
          </span>
        </div>
      </div>

      {(failed || chain.error || chain.hud_error) && !chain.running && (
        <div className="mx-3 mb-3 flex items-start gap-3 rounded-xl border-l-2 border-red-400 bg-red-400/8 px-4 py-3 ring-1 ring-red-400/20">
          <div className="min-w-0 flex-1 text-sm leading-6 text-red-100/90">
            <span className="font-semibold text-red-200">
              {chain.partial ? "实时悬浮窗 (HUD) 未启动：" : failed ? `${STEP_META[failed.id].name} 未通过：` : "启动异常："}
            </span>
            <span className="selectable break-words">{chain.hud_error || failed?.detail || chain.error}</span>
            {failed && chain.steps.some((s) => s.state === "skipped") && (
              <span className="text-red-200/70">（后面的环节已暂停）</span>
            )}
          </div>
          <div className="flex shrink-0 gap-2">
            {failed && failed.id !== "relay" && (
              <button className="rounded-lg bg-amber-400/15 px-3 py-1.5 text-sm font-medium text-amber-200 ring-1 ring-amber-400/30 transition-colors hover:bg-amber-400/25" onClick={() => onFix(failed.id)}>
                去处理
              </button>
            )}
            {failed && failed.id !== "game" && (
              <button className="rounded-lg bg-raised px-3 py-1.5 text-sm text-ink ring-1 ring-line transition-colors hover:bg-line" onClick={() => onShowLog(failed.id)}>
                看日志
              </button>
            )}
            <button className="rounded-lg bg-red-400/15 px-3 py-1.5 text-sm font-medium text-red-200 ring-1 ring-red-400/30 transition-colors hover:bg-red-400/25" onClick={onRetry}>
              重试
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
