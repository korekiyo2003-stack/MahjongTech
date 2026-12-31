import { useEffect, useRef, useState } from "react";
import type { ChainState, Settings, StartupRecord, Status, StepId } from "../types";
import { STEP_META, btn, formatMs } from "../ui";
import { Spinner } from "./Spinner";

/** 超过这个时间还没起来就标红 */
export const SLOW_MS = 10_000;
const STORE_KEY = "mahjongtech.startup";

function loadRecords(): Partial<Record<StepId, StartupRecord>> {
  try {
    return JSON.parse(localStorage.getItem(STORE_KEY) || "{}");
  } catch {
    return {};
  }
}

/** 编排记录里每一环的开始时间：编排开始 + 前面各环的用时（只读 chain，不改任何逻辑） */
export function stepTimings(chain: ChainState, now: number) {
  const out = new Map<StepId, { state: string; elapsed: number | null; detail: string }>();
  let t = chain.started_ms;
  for (const s of chain.steps) {
    if (s.state === "running") {
      out.set(s.id, { state: s.state, elapsed: Math.max(0, now - t), detail: s.detail });
    } else if (s.state === "ok" || s.state === "failed") {
      out.set(s.id, { state: s.state, elapsed: s.ms, detail: s.detail });
    } else {
      out.set(s.id, { state: s.state, elapsed: null, detail: s.detail });
    }
    if (s.ms != null) t += s.ms;
  }
  return out;
}

interface Props {
  chain: ChainState;
  status: Status | null;
  settings: Settings;
  ids: StepId[];
  now: number;
  /** 改端口 */
  onPort: (port: number) => void;
}

export function StartupTimes({ chain, status, settings, ids, now, onPort }: Props) {
  const [records, setRecords] = useState(loadRecords);

  // 全部启动 / 单独启动结束后，把每一环的用时记下来（下次打开 App 也能看到）
  useEffect(() => {
    if (chain.running || !chain.finished_ms || !(chain.op === "up" || chain.op === "start")) return;
    setRecords((prev) => {
      const next = { ...prev };
      let changed = false;
      for (const s of chain.steps) {
        if ((s.state === "ok" || s.state === "failed") && s.ms != null) {
          const at = chain.finished_ms!;
          if (prev[s.id]?.at === at) continue;
          next[s.id] = { ms: s.ms, ok: s.state === "ok", at, op: chain.op, detail: s.detail };
          changed = true;
        }
      }
      if (!changed) return prev;
      localStorage.setItem(STORE_KEY, JSON.stringify(next));
      return next;
    });
  }, [chain.running, chain.finished_ms, chain.op, chain.steps]);

  const starting = chain.op === "up" || chain.op === "start";
  const live = starting ? stepTimings(chain, now) : new Map();
  const totalLive = starting && chain.steps.length ? (chain.finished_ms ?? now) - chain.started_ms : null;
  const slowCount = ids.filter((id) => {
    const l = live.get(id);
    return l?.state === "running" && (l.elapsed ?? 0) > SLOW_MS;
  }).length;
  const [hx, setHx] = useState<number | null>(null);
  const [mode, setMode] = useState<"waterfall" | "log">(() => (localStorage.getItem("mahjongtech.timeline") === "log" ? "log" : "waterfall"));
  const pickMode = (m: "waterfall" | "log") => {
    setMode(m);
    localStorage.setItem("mahjongtech.timeline", m);
  };
  const track = useRef<HTMLDivElement>(null);

  const rows = ids.map((id) => {
    const meta = STEP_META[id];
    const l = live.get(id);
    const rec = records[id];
    const runningNow = l?.state === "running";
    const slow = runningNow && (l!.elapsed ?? 0) > SLOW_MS;
    const failed = l?.state === "failed" || (!l && rec && !rec.ok);
    const ms: number | null = l?.elapsed ?? (l?.state === "pending" || l?.state === "skipped" ? null : rec?.ms ?? null);

    let text: string;
    let tone = "text-ink-2";
    if (runningNow) {
      text = slow ? `启动中 ${formatMs(ms)} · 超过 ${SLOW_MS / 1000} 秒还没起来` : `启动中 ${formatMs(ms)}`;
      tone = slow ? "text-red-300" : "text-accent-soft";
    } else if (l?.state === "pending") {
      text = "等待前一环";
      tone = "text-ink-4";
    } else if (l?.state === "skipped") {
      text = "没有执行（前面失败）";
      tone = "text-ink-4";
    } else if (failed) {
      text = `失败 · ${formatMs(ms)}`;
      tone = "text-red-300";
    } else if (ms != null) {
      text = ms > SLOW_MS ? `${formatMs(ms)} · 偏慢` : formatMs(ms);
      tone = ms > SLOW_MS ? "text-amber-300" : "text-emerald-300";
    } else {
      text = "还没有启动记录";
      tone = "text-ink-4";
    }
    return { id, meta, l, rec, runningNow, slow, failed, ms, text, tone };
  });

  // 每一环在时间轴上的起点：有本轮编排就用真实起点，否则按启动顺序把各环的历史记录首尾相接
  const starts = new Map<StepId, number>();
  if (starting && chain.steps.length) {
    let t = 0;
    for (const s of chain.steps) {
      starts.set(s.id, t);
      t += s.ms ?? (s.state === "running" ? (live.get(s.id)?.elapsed ?? 0) : 0);
    }
  } else {
    let t = 0;
    for (const r of rows) {
      starts.set(r.id, t);
      t += r.ms ?? 0;
    }
  }
  const lastStart = Math.max(0, ...rows.map((r) => starts.get(r.id) ?? 0));
  const end = Math.max(0, ...rows.map((r) => (starts.get(r.id) ?? 0) + (r.ms ?? 0)));
  const scale = Math.max(SLOW_MS * 1.5, lastStart + SLOW_MS, end) * 1.04;
  const step = [500, 1000, 2000, 5000, 10000, 20000, 30000, 60000].find((s) => scale / s <= 8) ?? 120000;
  // 对数轴：各环从 0 对齐，比较时长；毫秒级的环也看得见
  const logMax = Math.max(SLOW_MS * 1.5, ...rows.map((r) => r.ms ?? 0)) * 1.2;
  const isLog = mode === "log";
  const pos = (ms: number) => (isLog ? Math.log10(Math.max(1, ms)) / Math.log10(logMax) : ms / scale);
  const ticks = isLog
    ? [1, 10, 100, 1000, 10000, 100000].filter((t) => t <= logMax)
    : Array.from({ length: Math.floor(scale / step) + 1 }, (_, k) => k * step);
  const tickText = (t: number) => (t === 0 ? "0" : isLog ? (t < 1000 ? `${t}ms` : `${t / 1000}s`) : `${t / 1000}s`);
  const pctOf = (ms: number) => `${pos(ms) * 100}%`;
  const at = (f: number) => (isLog ? 10 ** (f * Math.log10(logMax)) : f * scale);

  const histTotal = rows.reduce((a, r) => a + (r.rec?.ms ?? 0), 0);
  const gaugeMs = totalLive ?? (histTotal || null);
  const gaugeLabel =
    starting && chain.running && totalLive != null
      ? "本轮已用"
      : starting && totalLive != null
        ? "上一轮共"
        : histTotal
          ? "历史记录合计"
          : "还没有启动记录";
  const withMs = rows.filter((r) => r.ms != null && r.ms > 0);
  const sumMs = withMs.reduce((a, r) => a + (r.ms ?? 0), 0);

  return (
    <section className="card-edge relative overflow-hidden rounded-2xl" data-status={slowCount ? "error" : undefined}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-5 pt-4">
        <h2 className="term-title">启动耗时</h2>
        <div className="flex rounded-lg bg-inset p-0.5 ring-1 ring-line" role="radiogroup" aria-label="时间轴">
          {(
            [
              ["waterfall", "瀑布"],
              ["log", "对数轴"],
            ] as const
          ).map(([m, label]) => (
            <button
              key={m}
              role="radio"
              aria-checked={mode === m}
              onClick={() => pickMode(m)}
              className={`rounded-md px-2.5 py-0.5 text-xs transition-colors ${mode === m ? "bg-accent text-white shadow" : "text-ink-3 hover:bg-raised hover:text-ink"}`}
            >
              {label}
            </button>
          ))}
        </div>
        <span className="ml-auto text-xs text-ink-4">
          {starting && chain.running && totalLive != null
            ? `本轮已用 ${formatMs(totalLive)}`
            : starting && totalLive != null
              ? `上一轮共 ${formatMs(totalLive)}`
              : `超过 ${SLOW_MS / 1000} 秒还没起来的标红`}
        </span>
      </div>

      <div className="@container">
      <div className="grid grid-cols-1 gap-6 px-5 pt-3 pb-4 @4xl:grid-cols-[14.5rem_minmax(0,1fr)]">
        {/* ------------------------------------------------ 仪表盘（窄时横排在时间轴上方） */}
        <div className="flex flex-row items-center gap-6 @4xl:flex-col @4xl:gap-0">
          <div className="flex w-52 shrink-0 flex-col items-center @4xl:w-full">
            <Gauge ms={gaugeMs} running={chain.running && starting} />
            <p className="-mt-1 text-xs text-ink-3">{gaugeLabel}</p>
          </div>
          {sumMs > 0 && (
            <div className="min-w-0 flex-1 @4xl:mt-3 @4xl:w-full">
              <div className="flex h-2 w-full overflow-hidden rounded-full bg-line/60">
                {withMs.map((r) => (
                  <span
                    key={r.id}
                    className="grow-w h-full first:rounded-l-full last:rounded-r-full"
                    style={{ width: `${((r.ms ?? 0) / sumMs) * 100}%`, background: r.failed || r.slow ? "#f87171" : HUE[r.id], minWidth: 3 }}
                    title={`${r.meta.name} ${formatMs(r.ms)}`}
                  />
                ))}
              </div>
              <div className="mt-2 flex flex-wrap justify-center gap-x-3 gap-y-1">
                {withMs.map((r) => (
                  <span key={r.id} className="flex items-center gap-1 font-mono text-[11px] text-ink-3">
                    <i className="size-2 rounded-sm" style={{ background: HUE[r.id] }} />
                    {r.meta.name} {Math.round(((r.ms ?? 0) / sumMs) * 100)}%
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* ------------------------------------------------ 瀑布时间轴 */}
        <div
          className="relative min-w-0 select-none"
          onPointerMove={(e) => {
            const r = track.current?.getBoundingClientRect();
            if (!r) return;
            const f = (e.clientX - r.left) / r.width;
            setHx(f >= 0 && f <= 1 ? f : null);
          }}
          onPointerLeave={() => setHx(null)}
        >
          <div className="grid grid-cols-[7rem_minmax(0,1fr)_9.5rem] gap-x-3">
            <span />
            <div className="relative h-5">
              {ticks.map((t) => (
                <span key={t} className="absolute -translate-x-1/2 font-mono text-[10px] whitespace-nowrap text-ink-4" style={{ left: pctOf(t) }}>
                  {tickText(t)}
                </span>
              ))}
            </div>
            <span />
          </div>

          <div className="relative">
            {/* 刻度线和鼠标十字线铺在时间轴那一列上 */}
            <div ref={track} className="pointer-events-none absolute inset-y-0 right-[10.25rem] left-[7.75rem]">
              {ticks.map((t) => (
                <span key={t} className="absolute inset-y-0 w-px bg-line/45" style={{ left: pctOf(t) }} />
              ))}
              {isLog && (
                <span className="absolute inset-y-0 border-l border-dashed border-red-400/70" style={{ left: pctOf(SLOW_MS) }}>
                  <span className="absolute -top-0.5 left-1 font-mono text-[9.5px] whitespace-nowrap text-red-300/90">10 s</span>
                </span>
              )}
              {hx != null && (
                <span className="absolute inset-y-0 w-px bg-accent-soft/70" style={{ left: `${hx * 100}%` }}>
                  <span className="absolute -top-5 left-1/2 -translate-x-1/2 rounded bg-accent px-1.5 font-mono text-[10px] leading-4 whitespace-nowrap text-white shadow-lg">
                    {formatMs(Math.round(at(hx)))}
                  </span>
                </span>
              )}
            </div>

            <ul className="flex flex-col gap-1.5">
              {rows.map((r, k) => {
                const st = isLog ? 0 : (starts.get(r.id) ?? 0);
                const bad = r.slow || r.failed;
                const color = bad ? "#f87171" : HUE[r.id];
                return (
                  <li
                    key={r.id}
                    className={`rise group grid grid-cols-[7rem_minmax(0,1fr)_9.5rem] items-center gap-x-3 rounded-lg px-0 py-1 transition-colors hover:bg-white/[0.03] ${
                      r.slow ? "bg-red-400/6" : ""
                    }`}
                    style={{ ["--i" as string]: k }}
                    title={r.l?.detail || r.rec?.detail || undefined}
                  >
                    <span className="flex min-w-0 items-center gap-2 pl-2">
                      <i className="size-2 shrink-0 rounded-full" style={{ background: color, boxShadow: `0 0 8px ${color}` }} />
                      <span className="truncate text-sm font-semibold text-ink">{r.meta.name}</span>
                    </span>
                    <div className="relative h-6">
                      {/* 这一环的 10 秒预算：虚线框，条在框里说明没超时（对数轴改成整列一条红虚线） */}
                      {!isLog && (
                        <span
                          className="absolute inset-y-0.5 rounded-md border border-dashed border-ink-4/35 transition-colors group-hover:border-ink-4/70"
                          style={{ left: pctOf(st), width: pctOf(SLOW_MS) }}
                        />
                      )}
                      {r.ms != null ? (
                        <span
                          className={`grow-w absolute inset-y-1 overflow-hidden rounded-[5px] ${r.runningNow ? "stripes" : ""}`}
                          style={{
                            left: pctOf(st),
                            width: `max(4px, ${(pos(st + r.ms) - pos(st)) * 100}%)`,
                            background: `linear-gradient(180deg, color-mix(in srgb, ${color} 100%, white 18%), ${color})`,
                            boxShadow: `0 0 14px -2px ${color}, inset 0 1px 0 rgb(255 255 255 / 0.25)`,
                          }}
                        />
                      ) : (
                        <span className="absolute inset-y-[11px] h-px border-t border-dashed border-ink-4/50" style={{ left: pctOf(st), width: isLog ? "100%" : pctOf(SLOW_MS) }} />
                      )}
                      {r.runningNow && r.ms != null && (
                        <span
                          className="absolute top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full"
                          style={{ left: pctOf(st + r.ms), background: color, boxShadow: `0 0 0 4px color-mix(in srgb, ${color} 30%, transparent), 0 0 16px ${color}` }}
                        />
                      )}
                    </div>
                    <span className={`flex min-w-0 items-center justify-end gap-1.5 pr-2 text-right text-xs tabular-nums ${r.tone}`}>
                      {r.runningNow && <Spinner className="size-3" />}
                      <span className="truncate">{r.text}</span>
                    </span>
                  </li>
                );
              })}
            </ul>
          </div>
        </div>
      </div>

      </div>

      <PortBar status={status} settings={settings} busy={chain.running} onPort={onPort} />
    </section>
  );
}

/** 端口：现在被谁用着，能不能换 */
function PortBar({ status, settings, busy, onPort }: { status: Status | null; settings: Settings; busy: boolean; onPort: (port: number) => void }) {
  const [text, setText] = useState(String(settings.port));
  useEffect(() => setText(String(settings.port)), [settings.port]);
  // Windows 可拒绝读取监听进程，缺少 owner 时仍以当前端口的实际绑定检查为准。
  const port = status?.services.find((s) => s.id === "port" && s.port === settings.port);
  const o = status?.owner?.port === settings.port ? status.owner : null;
  const bad = o ? !o.ours : !!port && port.status !== "running";
  const pending = !o && !port;
  const n = Number(text);
  const valid = Number.isInteger(n) && n >= 1024 && n <= 65535;
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-line-soft bg-black/10 px-5 py-3 text-sm">
      <span className={`size-2 shrink-0 rounded-full ${pending ? "bg-ink-3" : bad ? "bg-red-400" : "bg-emerald-400"}`} />
      <span className={`min-w-0 ${bad ? "text-red-300" : "text-ink-2"}`}>
        {!o
          ? port?.message ? `端口 ${port.message}` : "正在检查端口…"
          : o.ours
            ? `端口 ${o.port} 由皮肤中继使用（pid ${o.pid}）`
            : `端口 ${o.port} 被 ${o.name}（pid ${o.pid}）占用，启动时会自动换一个并保存`}
      </span>
      <form
        className="ml-auto flex items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid && n !== settings.port) onPort(n);
        }}
      >
        <label className="flex items-center gap-2 text-xs text-ink-3">
          中继端口
          <input
            value={text}
            inputMode="numeric"
            maxLength={5}
            onChange={(e) => setText(e.target.value.replace(/\D/g, ""))}
            className={`w-20 rounded-lg bg-inset px-2.5 py-1 font-mono text-sm text-ink ring-1 outline-none focus:ring-accent/60 ${valid ? "ring-line-soft" : "ring-red-400/50"}`}
          />
        </label>
        <button className={`${btn.base} ${btn.secondary} !py-1`} disabled={busy || !valid || n === settings.port} title={valid ? undefined : "1024 到 65535"}>
          保存
        </button>
      </form>
    </div>
  );
}

/** 每一环在图上的颜色 */
const HUE: Record<StepId, string> = {
  env: "var(--color-accent)",
  cert: "#2dd4bf",
  port: "#f472b6",
  relay: "var(--color-accent-2)",
  game: "#c084fc",
};

/** 速度表：240° 弧，10 秒以后是红区，指针指向总用时 */
function Gauge({ ms, running }: { ms: number | null; running: boolean }) {
  const sec = (ms ?? 0) / 1000;
  const max = Math.max(15, Math.ceil((sec + 0.01) / 5) * 5);
  const A0 = 150;
  const SWEEP = 240;
  const cx = 110;
  const cy = 104;
  const R = 84;
  const ang = (v: number) => ((A0 + (SWEEP * Math.min(v, max)) / max) * Math.PI) / 180;
  const pt = (v: number, r: number) => [cx + r * Math.cos(ang(v)), cy + r * Math.sin(ang(v))] as const;
  const arc = (a: number, b: number, r: number) => {
    const [x0, y0] = pt(a, r);
    const [x1, y1] = pt(b, r);
    const large = ((b - a) / max) * SWEEP > 180 ? 1 : 0;
    return `M ${x0} ${y0} A ${r} ${r} 0 ${large} 1 ${x1} ${y1}`;
  };
  const slow = sec > SLOW_MS / 1000;
  const needle = A0 + (SWEEP * Math.min(sec, max)) / max;

  return (
    <svg viewBox="0 0 220 170" className="w-full max-w-[14rem]" aria-label={ms != null ? `总用时 ${formatMs(ms)}` : "没有记录"}>
      <defs>
        <linearGradient id="gauge-fill" x1="0" x2="1" y1="0" y2="0">
          <stop offset="0" stopColor="var(--color-accent)" />
          <stop offset="1" stopColor="var(--color-accent-2)" />
        </linearGradient>
        <filter id="gauge-glow" x="-30%" y="-30%" width="160%" height="160%">
          <feGaussianBlur stdDeviation="3" />
        </filter>
      </defs>
      <path d={arc(0, max, R)} stroke="var(--color-line)" strokeWidth="10" fill="none" strokeLinecap="round" />
      <path d={arc(SLOW_MS / 1000, max, R)} stroke="rgb(248 113 113 / 0.35)" strokeWidth="10" fill="none" strokeLinecap="round" />
      {sec > 0 && (
        <>
          <path d={arc(0, sec, R)} stroke={slow ? "#f87171" : "url(#gauge-fill)"} strokeWidth="10" fill="none" strokeLinecap="round" filter="url(#gauge-glow)" opacity="0.6" />
          <path d={arc(0, sec, R)} stroke={slow ? "#f87171" : "url(#gauge-fill)"} strokeWidth="10" fill="none" strokeLinecap="round" />
        </>
      )}
      {Array.from({ length: max + 1 }, (_, v) => {
        const major = v % 5 === 0;
        const [x0, y0] = pt(v, R - 12);
        const [x1, y1] = pt(v, R - (major ? 21 : 16));
        const [tx, ty] = pt(v, R - 31);
        return (
          <g key={v}>
            <line x1={x0} y1={y0} x2={x1} y2={y1} stroke={v >= SLOW_MS / 1000 ? "rgb(248 113 113 / 0.7)" : "var(--color-ink-4)"} strokeWidth={major ? 1.6 : 1} />
            {major && (
              <text x={tx} y={ty + 3} textAnchor="middle" className="fill-ink-4 font-mono" fontSize="9">
                {v}
              </text>
            )}
          </g>
        );
      })}
      <g transform={`translate(${cx} ${cy})`}>
        <g className="needle" style={{ transform: `rotate(${needle}deg)`, transformBox: "fill-box", transformOrigin: "8px 0px" }}>
          <line x1="-8" y1="0" x2={R - 18} y2="0" stroke={slow ? "#fca5a5" : "var(--color-accent-soft)"} strokeWidth="2.2" strokeLinecap="round" />
        </g>
        <circle r="6" fill="var(--color-surface)" stroke={slow ? "#f87171" : "var(--color-accent-soft)"} strokeWidth="2" />
        {running && <circle r="10" fill="none" stroke="var(--color-accent-soft)" strokeOpacity="0.5" className="breathe-halo" style={{ transformBox: "fill-box", transformOrigin: "center" }} />}
      </g>
      <text x={cx} y={cy + 40} textAnchor="middle" className={slow ? "fill-red-300" : "fill-ink"} fontSize="30" fontWeight="650" style={{ fontVariantNumeric: "tabular-nums" }}>
        {ms != null ? (ms < 1000 ? ms : (ms / 1000).toFixed(1)) : "—"}
        <tspan fontSize="13" className="fill-ink-3" dx="3">
          {ms != null ? (ms < 1000 ? "ms" : "s") : ""}
        </tspan>
      </text>
    </svg>
  );
}
