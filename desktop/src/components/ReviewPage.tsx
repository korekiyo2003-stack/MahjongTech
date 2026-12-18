import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, on } from "../api";
import { spot } from "../design";
import type { ChainState, ReplayItem, ReplayList, Review, ReviewDecision, ReviewKyoku, RuntimeState, Settings, Status } from "../types";
import { btn, formatTime } from "../ui";
import { CaptureReadyBar } from "./CaptureReadyBar";
import { IconClose, IconFolder, IconPlay, IconRefresh } from "./Icons";
import { Seg } from "./Parts";
import { ReplayHud } from "./ReplayHud";
import { Spinner } from "./Spinner";

const HONOR: Record<string, string> = { E: "东", S: "南", W: "西", N: "北", P: "白", F: "发", C: "中" };
const SEAT_NAMES = ["东起", "南起", "西起", "北起"];

/** 牌面：字牌用繁体字形和传统配色，数牌是汉字数字 + 萬筒索 */
const HONOR_FACE: Record<string, { ch: string; c: string }> = {
  E: { ch: "東", c: "#1f2a44" },
  S: { ch: "南", c: "#1f2a44" },
  W: { ch: "西", c: "#1f2a44" },
  N: { ch: "北", c: "#1f2a44" },
  F: { ch: "發", c: "#15803d" },
  C: { ch: "中", c: "#dc2626" },
};
const NUM = ["", "一", "二", "三", "四", "五", "六", "七", "八", "九"];
const SUIT: Record<string, { ch: string; c: string }> = {
  m: { ch: "萬", c: "#b91c1c" },
  p: { ch: "筒", c: "#1d4ed8" },
  s: { ch: "索", c: "#15803d" },
};

function tileBase(t: string) {
  return t.endsWith("r") ? t.slice(0, -1) : t;
}

export function Tile({ t, mark }: { t: string; mark?: "actual" | "best" | "both" }) {
  const base = tileBase(t);
  const red = t.endsWith("r");
  const suit = base.length === 2 ? base[1] : "z";
  return (
    <span className="mj-tile" data-mark={mark} title={red ? `赤${base}` : base}>
      {mark === "actual" && <span className="mj-tag bg-red-400 text-red-950">实际</span>}
      {mark === "best" && <span className="mj-tag bg-emerald-400 text-emerald-950">首选</span>}
      {mark === "both" && <span className="mj-tag bg-emerald-400 text-emerald-950">一致</span>}
      {suit === "z" ? (
        base === "P" ? (
          <span className="haku" />
        ) : (
          <span className="h" style={{ color: HONOR_FACE[base]?.c }}>
            {HONOR_FACE[base]?.ch ?? HONOR[base] ?? base}
          </span>
        )
      ) : (
        <>
          <span className="n" style={{ color: red ? "#dc2626" : suit === "m" ? "#1f2433" : SUIT[suit]?.c }}>{NUM[Number(base[0])] || base[0]}</span>
          <span className="s" style={{ color: red ? "#dc2626" : SUIT[suit]?.c }}>
            {SUIT[suit]?.ch ?? suit}
          </span>
        </>
      )}
    </span>
  );
}

export function TileName({ t }: { t: string }) {
  const base = tileBase(t);
  const name = base.length === 2 ? `${base[0]}${base[1]}` : HONOR[base] ?? base;
  return <>{t.endsWith("r") ? `赤${name}` : name}</>;
}

export function actionText(a: string, label: string) {
  if (a.startsWith("discard:")) {
    return (
      <>
        打 <TileName t={a.slice(8)} />
      </>
    );
  }
  return <>{label}</>;
}

export function shantenText(n: number | null | undefined) {
  if (n == null) return "—";
  if (n < 0) return "和了形";
  if (n === 0) return "听牌";
  return `${n} 向听`;
}

export function pct(p: number | null | undefined) {
  if (p == null) return "—";
  return p >= 0.995 ? "100%" : p < 0.001 ? "<0.1%" : `${(p * 100).toFixed(p < 0.1 ? 1 : 0)}%`;
}

function situation(d: ReviewDecision) {
  if (d.kind === "call") return <>{d.from} 家打出 <TileName t={d.discard ?? "?"} />，能否鸣牌 / 荣和</>;
  if (d.trigger === "reach") return <>立直宣言后选打出的牌</>;
  if (d.trigger === "pon" || d.trigger === "chi") return <>鸣牌后打牌</>;
  return (
    <>
      摸 <TileName t={d.draw ?? "?"} />
    </>
  );
}

function marksFor(d: ReviewDecision) {
  const a = d.actual.startsWith("discard:") ? tileBase(d.actual.slice(8)) : null;
  const b = d.best.startsWith("discard:") ? tileBase(d.best.slice(8)) : null;
  const used = { a: false, b: false };
  return d.hand.map((t) => {
    const base = tileBase(t);
    const isA = a === base && !used.a;
    const isB = b === base && !used.b;
    if (isA) used.a = true;
    if (isB) used.b = true;
    return isA && isB ? "both" : isA ? "actual" : isB ? "best" : undefined;
  });
}

function DecisionCard({ d, rank, onPlay }: { d: ReviewDecision; rank?: number; onPlay: () => void }) {
  const marks = marksFor(d);
  return (
    <article
      onPointerMove={spot}
      className="spot lift group relative overflow-hidden rounded-2xl bg-inset/70 p-4 ring-1 ring-line-soft transition-[box-shadow] hover:shadow-[0_20px_40px_-20px_rgb(0_0_0/0.9)] hover:ring-accent/35"
    >
      {rank != null && (
        <span
          aria-hidden
          className="pointer-events-none absolute -top-2 right-3 font-mono text-[4.2rem] leading-none font-bold text-transparent opacity-60 transition-opacity select-none group-hover:opacity-100 [-webkit-text-stroke:1px_var(--color-ink-4)]"
        >
          {String(rank).padStart(2, "0")}
        </span>
      )}
      <header className="mb-1 flex flex-wrap items-baseline gap-x-3 gap-y-1 pr-16">
        {rank != null && <span className="rounded-md bg-red-400/15 px-1.5 py-0.5 font-mono text-xs font-semibold text-red-200 ring-1 ring-red-400/25">ΔQ #{rank}</span>}
        <span className="font-mono text-sm font-semibold text-ink">
          {d.kyoku} · 第 {d.junme} 巡
        </span>
        <span className="text-xs text-ink-3">{situation(d)}</span>
        <button className="relative text-xs text-accent-soft hover:underline" onClick={onPlay}>
          在 HUD 回放里看
        </button>
      </header>

      <div className="mb-3 flex flex-wrap gap-[3px] pt-5 pb-1">
        {d.hand.map((t, i) => (
          <Tile key={i} t={t} mark={marks[i]} />
        ))}
      </div>

      <div className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-stretch gap-2">
        <div className={`rounded-xl px-3 py-2 ring-1 ${d.match ? "bg-emerald-400/8 ring-emerald-400/25" : "bg-red-400/8 ring-red-400/25"}`}>
          <p className="text-[11px] text-ink-4">实际</p>
          <p className={`mt-0.5 text-sm font-semibold ${d.match ? "text-emerald-300" : "text-red-300"}`}>{actionText(d.actual, d.actual_label)}</p>
          <p className="font-mono text-[11px] tabular-nums text-ink-3">π = {pct(d.actual_prob)}</p>
        </div>
        <span className="self-center font-mono text-ink-4 transition-transform group-hover:translate-x-0.5">→</span>
        <div className="rounded-xl bg-emerald-400/8 px-3 py-2 ring-1 ring-emerald-400/25">
          <p className="text-[11px] text-ink-4">模型首选</p>
          <p className="mt-0.5 text-sm font-semibold text-emerald-300">{actionText(d.best, d.best_label)}</p>
          <p className="font-mono text-[11px] tabular-nums text-ink-3">π = {pct(d.best_prob)}</p>
        </div>
      </div>

      <div className="mt-2.5 flex flex-wrap items-center gap-1.5 text-[11px]">
        <span className="rounded-md bg-raised px-1.5 py-0.5 text-ink-2 ring-1 ring-line-soft">向听 {shantenText(d.shanten)}</span>
        {d.shanten_after_actual != null && (
          <span className="rounded-md bg-raised px-1.5 py-0.5 text-ink-2 ring-1 ring-line-soft">实际之后 {shantenText(d.shanten_after_actual)}</span>
        )}
        {d.shanten_after_best != null && (
          <span className="rounded-md bg-raised px-1.5 py-0.5 text-ink-2 ring-1 ring-line-soft">首选后 {shantenText(d.shanten_after_best)}</span>
        )}
        {d.q_loss != null && d.q_loss > 0 && <span className="ml-auto font-mono tabular-nums text-ink-3">ΔQ {d.q_loss.toFixed(3)}</span>}
      </div>

      <ul className="mt-3 space-y-1.5">
        {d.top.map((t) => (
          <li key={t.action} className="flex items-center gap-2 text-xs">
            <span className={`w-24 shrink-0 truncate ${t.action === d.actual ? "text-red-200" : "text-ink-2"}`}>{actionText(t.action, t.label)}</span>
            <span className="relative h-2 flex-1 overflow-hidden rounded-full bg-line/60">
              <span
                className="grow-w absolute inset-y-0 left-0 rounded-full"
                style={{
                  width: `${Math.max(1, t.prob * 100)}%`,
                  background:
                    t.action === d.best
                      ? "linear-gradient(90deg, #059669, #34d399)"
                      : t.action === d.actual
                        ? "linear-gradient(90deg, #b91c1c, #f87171)"
                        : "color-mix(in srgb, var(--color-ink-3) 60%, transparent)",
                }}
              />
            </span>
            <span className="w-12 shrink-0 text-right font-mono tabular-nums text-ink-3">{pct(t.prob)}</span>
          </li>
        ))}
      </ul>
    </article>
  );
}

function sizeText(n: number) {
  return n < 1024 ? `${n} B` : `${(n / 1024).toFixed(0)} KB`;
}

/** 自动收录的显示房间，导入的显示原文件名 */
function prettyName(it: ReplayItem) {
  return it.room || it.name.replace(/(\.[0-9a-f]{8})?\.jsonl?$/, "");
}

/** 列表左边的小牌：自动收录的显示自己的起家座位，导入的显示「譜」 */
function modeGlyph(it: ReplayItem) {
  return it.seat == null ? "譜" : "東南西北"[it.seat];
}
const seatName = (it: ReplayItem, i: number) => `${SEAT_NAMES[i]}${it.names?.[i] ? ` · ${it.names[i]}` : ""}${it.seat === i ? "（自己）" : ""}`;

/** 一致率圆环，打开时从 0 画到目标值 */
function Ring({ v }: { v: number | null }) {
  const [shown, setShown] = useState(0);
  useEffect(() => {
    const t = requestAnimationFrame(() => setShown(v ?? 0));
    return () => cancelAnimationFrame(t);
  }, [v]);
  const r = 30;
  const c = 2 * Math.PI * r;
  return (
    <svg viewBox="0 0 80 80" className="size-20 shrink-0 -rotate-90" aria-hidden>
      <defs>
        <linearGradient id="ring-grad" x1="0" x2="1" y1="0" y2="1">
          <stop offset="0" stopColor="var(--color-accent-2)" />
          <stop offset="1" stopColor="#34d399" />
        </linearGradient>
      </defs>
      <circle cx="40" cy="40" r={r} fill="none" stroke="var(--color-line)" strokeWidth="7" />
      <circle
        cx="40"
        cy="40"
        r={r}
        fill="none"
        stroke="url(#ring-grad)"
        strokeWidth="7"
        strokeLinecap="round"
        strokeDasharray={c}
        strokeDashoffset={c * (1 - shown)}
        className="ring-draw"
        style={{ filter: "drop-shadow(0 0 6px rgb(52 211 153 / 0.45))" }}
      />
    </svg>
  );
}

/** 决策时间线：每个决策点一根柱子，不一致的按 Q 差变高变红，按局分组 */
function DecisionStrip({ ds }: { ds: ReviewDecision[] }) {
  const maxQ = Math.max(0.05, ...ds.map((d) => d.q_loss ?? 0));
  const groups: { kyoku: string; items: ReviewDecision[] }[] = [];
  for (const d of ds) {
    const g = groups[groups.length - 1];
    if (g && g.kyoku === d.kyoku) g.items.push(d);
    else groups.push({ kyoku: d.kyoku, items: [d] });
  }
  return (
    <div className="flex h-24 items-stretch gap-1.5">
      {groups.map((g, gi) => (
        <div key={gi} className="flex min-w-0 flex-col" style={{ flex: `${g.items.reduce((a, d) => a + (d.match ? 1 : 3), 0)} 1 0` }}>
          <span className="truncate border-l border-line pl-1 font-mono text-[10px] leading-4 text-ink-4" title={g.kyoku}>
            {g.kyoku.replace(/局.*$/, "")}
          </span>
          <div className="flex flex-1 items-end gap-px border-l border-line pl-px">
            {g.items.map((d) => {
              const k = d.match ? 0 : Math.min(1, (d.q_loss ?? 0) / maxQ);
              return (
                <span
                  key={d.id}
                  className="min-w-px rounded-t-[2px] transition-[filter,transform] duration-150 hover:brightness-150 hover:[transform:scaleY(1.08)] origin-bottom"
                  style={{
                    flex: d.match ? "1 1 0" : "3 1 0",
                    height: d.match ? "6px" : `${10 + k * 62}px`,
                    background: d.match
                      ? "rgb(52 211 153 / 0.35)"
                      : `linear-gradient(180deg, color-mix(in srgb, #f87171 ${Math.round(40 + k * 60)}%, #fbbf24), color-mix(in srgb, #f87171 ${Math.round(k * 50)}%, #f59e0b))`,
                  }}
                  title={`${d.kyoku} · 第 ${d.junme} 巡 · ${d.match ? "与首选一致" : `实际 ${d.actual_label}，首选 ${d.best_label} · ΔQ ${(d.q_loss ?? 0).toFixed(3)}`}`}
                />
              );
            })}
          </div>
        </div>
      ))}
    </div>
  );
}

/** 每局收支：以 0 为中线的上下柱，下面写累计 */
function KyokuChart({ ks }: { ks: ReviewKyoku[] }) {
  const max = Math.max(1000, ...ks.map((k) => Math.abs(k.delta)));
  let acc = 0;
  return (
    <div className="flex gap-2 overflow-x-auto pb-1">
      {ks.map((k, i) => {
        acc += k.delta;
        const h = (Math.abs(k.delta) / max) * 40;
        const up = k.delta > 0;
        return (
          <div key={i} className="group flex min-w-[2.8rem] flex-1 flex-col items-center" title={`${k.kyoku} · ${k.result || "—"} · ${k.delta > 0 ? "+" : ""}${k.delta}`}>
            <div className="relative h-28 w-full rounded-lg transition-colors group-hover:bg-white/[0.03]">
              <span className="absolute inset-x-1 top-1/2 h-px bg-line" />
              {k.delta !== 0 && (
                <span
                  className="grow-w absolute left-1/2 w-5 -translate-x-1/2"
                  style={{
                    height: `${Math.max(2, h)}%`,
                    ...(up ? { bottom: "50%", borderRadius: "4px 4px 1px 1px" } : { top: "50%", borderRadius: "1px 1px 4px 4px" }),
                    background: up ? "linear-gradient(180deg, #6ee7b7, #059669)" : "linear-gradient(180deg, #dc2626, #fca5a5)",
                    boxShadow: up ? "0 0 14px -3px #34d399" : "0 0 14px -3px #f87171",
                  }}
                />
              )}
              <span
                className={`absolute left-1/2 -translate-x-1/2 font-mono text-[10px] tabular-nums ${up ? "text-emerald-300" : k.delta < 0 ? "text-red-300" : "text-ink-4"}`}
                style={up ? { bottom: `calc(50% + ${Math.max(2, h)}% + 2px)` } : { top: `calc(50% + ${Math.max(2, h)}% + 2px)` }}
              >
                {k.delta > 0 ? `+${k.delta}` : k.delta}
              </span>
            </div>
            <span className="mt-1 font-mono text-[11px] font-medium whitespace-nowrap text-ink-2">{k.kyoku.replace(/局\s*(\d+)\s*本场/, "-$1")}</span>
            <span className="max-w-full truncate text-[10px] text-ink-4">{k.result || "—"}</span>
            <span className={`font-mono text-[10px] tabular-nums ${acc > 0 ? "text-emerald-300/70" : acc < 0 ? "text-red-300/70" : "text-ink-4"}`}>
              Σ {acc > 0 ? "+" : ""}
              {acc}
            </span>
          </div>
        );
      })}
    </div>
  );
}

export function ReviewPage({
  onToast,
  onModels,
  visible,
  settings,
  status,
  runtime,
  chain,
  onPrepareCapture,
  onOpenEnv,
}: {
  onToast: (text: string, kind?: "error" | "info") => void;
  onModels: () => void;
  visible: boolean;
  settings: Settings;
  status: Status;
  runtime: RuntimeState;
  chain: ChainState;
  onPrepareCapture: () => Promise<void>;
  onOpenEnv: () => void;
}) {
  const [list, setList] = useState<ReplayList | null>(null);
  const [listErr, setListErr] = useState<string | null>(null);
  const [folder, setFolder] = useState<string>("");
  const [sel, setSel] = useState<ReplayItem | null>(null);
  const [seat, setSeat] = useState(0);
  const [review, setReview] = useState<Review | null>(null);
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [onlyMiss, setOnlyMiss] = useState(true);
  const [open, setOpen] = useState<number | null>(null);
  const [tab, setTab] = useState<"report" | "hud">("report");
  const [step, setStep] = useState<number | null>(null);
  const [drag, setDrag] = useState(false);
  const picked = useRef(0);

  const load = useCallback(() => {
    setListErr(null);
    return api.reviewList().then(
      (l) => {
        setList(l);
        // 默认看正式对局；那里没有牌谱就切到第一个有牌谱的目录
        setFolder((f) => (l.items.some((i) => i.folder === f) ? f : (l.items[0]?.folder ?? "")));
        return l;
      },
      (e) => {
        setListErr(String(e));
        return null;
      },
    );
  }, []);

  // 每次打开这一页都重读一次：可能刚打完一局，或者刚下载了模型
  useEffect(() => {
    if (visible) void load();
  }, [load, visible]);
  useEffect(() => on<{ done: number; total: number }>("review", (p) => setProgress({ done: p.done, total: p.total })), []);

  const folders = useMemo(() => {
    const m = new Map<string, string>();
    list?.items.forEach((i) => m.set(i.folder, i.folder_label));
    return [...m.entries()];
  }, [list]);
  const shown = list?.items.filter((i) => i.folder === folder) ?? [];

  const runFor = useCallback(
    async (item: ReplayItem, s: number, force = false) => {
      const turn = ++picked.current;
      setRunning(true);
      setErr(null);
      setProgress(null);
      setOpen(null);
      try {
        const r = await api.reviewRun(item.path, s, force);
        if (turn === picked.current) setReview(r);
        void load();
      } catch (e) {
        if (turn !== picked.current) return;
        setErr(String(e));
        setReview(null);
      } finally {
        if (turn === picked.current) {
          setRunning(false);
          setProgress(null);
        }
      }
    },
    [load],
  );

  const pick = (item: ReplayItem) => {
    if (running) return;
    const mine = item.seat ?? seat;
    setSel(item);
    setSeat(mine);
    setReview(null);
    setErr(null);
    setStep(null);
    // 分析过的直接读缓存
    if (item.reviewed_seats.includes(mine)) void runFor(item, mine);
  };

  const bring = async (texts?: [string, string][]) => {
    try {
      const r = await api.reviewImport(texts);
      if (r.bad.length) onToast(r.bad.join("；"));
      const l = await load();
      const item = l?.items.find((i) => i.path === r.added[0]);
      if (!item) return;
      if (r.added.length > 1) onToast(`导入了 ${r.added.length} 份牌谱`, "info");
      setFolder(item.folder);
      pick(item);
    } catch (e) {
      onToast(String(e));
    }
  };
  const dropped = async (files: File[]) => {
    const ok = files.filter((f) => /\.jsonl?$/i.test(f.name) && f.size <= 8 << 20);
    if (!ok.length) return onToast("请拖入 .jsonl 或 .json 牌谱文件，每份不超过 8 MB");
    await bring(await Promise.all(ok.map(async (f) => [f.name, await f.text()] as [string, string])));
  };
  const remove = async (item: ReplayItem) => {
    try {
      await api.reviewDrop(item.path);
      if (sel?.path === item.path) setSel(null);
      await load();
    } catch (e) {
      onToast(String(e));
    }
  };

  const play = (d: ReviewDecision) => {
    setStep(d.event_index);
    setTab("hud");
  };
  const decisions = review?.decisions ?? [];
  const worst = review ? review.worst.map((id) => decisions[id]).filter(Boolean) : [];
  const rows = onlyMiss ? decisions.filter((d) => !d.match) : decisions;

  return (
    <div
      className={`grid h-full min-h-0 grid-cols-[17rem_minmax(0,1fr)] gap-5 rounded-2xl 2xl:grid-cols-[20rem_minmax(0,1fr)] ${drag ? "outline-2 outline-offset-4 outline-accent outline-dashed" : ""}`}
      onDragOver={(e) => {
        e.preventDefault();
        setDrag(true);
      }}
      onDragLeave={(e) => e.currentTarget === e.target && setDrag(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDrag(false);
        void dropped([...e.dataTransfer.files]);
      }}
    >
      {/* ------------------------------------------------ 牌谱列表 */}
      <aside className="term flex min-h-0 flex-col">
        <div className="term-bar">
          <span className="term-dots" aria-hidden>
            <i />
            <i />
            <i />
          </span>
          <span className="font-sans text-ink-2">牌谱</span>
          <span className="text-ink-4">{shown.length} 份</span>
          <button className={`${btn.base} ${btn.ghost} ml-auto px-2 py-1`} onClick={() => load()} title="重新读取牌谱目录">
            <IconRefresh className="size-4" />
          </button>
          <button className={`${btn.base} ${btn.ghost} px-2 py-1`} onClick={() => void bring()} title="导入 MJAI 牌谱（.jsonl），也可以直接拖进来">
            <IconFolder />
          </button>
        </div>
        <div className="flex flex-wrap gap-1 border-b border-line-soft px-3 py-2.5">
          {folders.map(([k, label]) => (
            <button
              key={k}
              onClick={() => setFolder(k)}
              className={`rounded-full px-2.5 py-0.5 text-xs ring-1 transition-[background-color,color,box-shadow] duration-200 ${
                folder === k
                  ? "bg-accent/20 text-ink ring-accent/50 shadow-[0_0_12px_-4px_var(--color-accent)]"
                  : "text-ink-3 ring-line hover:bg-raised hover:text-ink"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <ul className="min-h-0 flex-1 overflow-y-auto p-2">
          {listErr && <li className="p-3 text-sm text-red-300">{listErr}</li>}
          {!list && !listErr && (
            <li className="p-3 text-sm text-ink-3">
              <Spinner className="mr-2 inline size-4" />
              读取牌谱目录…
            </li>
          )}
          {list && shown.length === 0 && <li className="p-3 text-sm leading-6 text-ink-3">还没有牌谱。开启皮肤中继和「收录牌谱」后，在雀魂游戏里点开一份已结束的普通四人牌谱即可收录（暂不支持三人麻将）；也可以点上方文件夹手动导入 MJAI 牌谱。</li>}
          {shown.map((it, k) => {
            const active = sel?.path === it.path;
            return (
              <li key={it.path} className="rise group/row relative" style={{ ["--i" as string]: Math.min(k, 12) }}>
                <button
                  onClick={() => pick(it)}
                  className={`group relative flex w-full items-center gap-3 overflow-hidden rounded-xl py-2 pr-3 pl-3 text-left transition-[background-color,transform] duration-200 ${
                    active ? "bg-accent/15 ring-1 ring-accent/40" : "hover:translate-x-0.5 hover:bg-raised/70"
                  }`}
                >
                  <span
                    aria-hidden
                    className={`absolute inset-y-2 left-0 w-[3px] rounded-r bg-linear-to-b from-accent-soft to-accent-2 transition-opacity ${active ? "opacity-100" : "opacity-0 group-hover:opacity-50"}`}
                  />
                  <span className="mj-tile !h-8 !w-6 shrink-0 scale-90">
                    <span className="h" style={{ color: modeGlyph(it) === "南" || modeGlyph(it) === "東" ? "#1f2a44" : "#b91c1c" }}>
                      {modeGlyph(it)}
                    </span>
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-2 text-sm text-ink">
                      <span className="truncate">{prettyName(it)}</span>
                      {it.reviewed_seats.length > 0 && (
                        <span className="shrink-0 rounded bg-emerald-400/12 px-1.5 text-[10px] text-emerald-300 ring-1 ring-emerald-400/25">已复盘</span>
                      )}
                    </span>
                    <span className="block font-mono text-[11px] text-ink-4">
                      {formatTime(it.mtime_ms)} · {sizeText(it.size)}
                    </span>
                  </span>
                </button>
                <button
                  className="absolute top-2 right-2 hidden rounded-md bg-raised p-1 text-ink-4 ring-1 ring-line group-hover/row:block hover:text-red-300"
                  title="删掉这份牌谱"
                  onClick={() => void remove(it)}
                >
                  <IconClose className="size-3" />
                </button>
              </li>
            );
          })}
        </ul>
        <p className="flex items-center gap-2 border-t border-line-soft px-4 py-2 text-[11.5px] leading-4 text-ink-4">
          <span className={`size-1.5 shrink-0 rounded-full ${list?.engine ? "bg-emerald-400 shadow-[0_0_6px_#34d399]" : "bg-amber-400"}`} />
          {list?.engine ? `复盘模型：${list.engine}，在本机运行` : list ? <span>还没有复盘模型。<button className="text-accent-soft hover:underline" onClick={onModels}>去「免费模型」下载</button></span> : "…"}
        </p>
      </aside>

      {/* ------------------------------------------------ 复盘结果 */}
      <section className="@container flex min-h-0 flex-col gap-4 overflow-y-auto pr-1">
        <CaptureReadyBar
          mode="review"
          settings={settings}
          status={status}
          runtime={runtime}
          chain={chain}
          engineName={list?.engine}
          onPrepareCapture={onPrepareCapture}
          onOpenEnv={onOpenEnv}
          onModels={onModels}
          onRefresh={() => void load()}
          onToast={onToast}
        />
        {!sel ? (
          <div className="card-edge relative grid min-h-[20rem] flex-1 place-items-center overflow-hidden rounded-2xl p-10 text-center">
            <div>
              <div className="mb-7 flex justify-center gap-4" aria-hidden>
                {[
                  ["東", "#1f2a44", "-8deg"],
                  ["中", "#dc2626", "4deg"],
                  ["發", "#15803d", "-3deg"],
                ].map(([ch, c, tilt], i) => (
                  <span key={ch} className="float" style={{ ["--i" as string]: i, ["--tilt" as string]: tilt }}>
                    <span className="mj-tile !h-[4.2rem] !w-12">
                      <span className="h !text-[1.9rem]" style={{ color: c }}>
                        {ch}
                      </span>
                    </span>
                  </span>
                ))}
              </div>
              <p className="text-lg font-semibold text-ink">选一局牌谱开始复盘</p>
              <p className="mt-2 max-w-md text-sm leading-6 text-ink-3">
                用本机的模型把每一手重算一遍，和你当时的选择对照，列出差得最多的几手。只看已经打完的牌谱，不连接进行中的对局。
              </p>
            </div>
          </div>
        ) : (
          <div className="flex flex-col gap-5">
            <div className="card-edge flex flex-wrap items-center gap-3 rounded-2xl px-5 py-3.5">
              <span className="mj-tile shrink-0">
                <span className="h" style={{ color: "#1f2a44" }}>
                  {modeGlyph(sel)}
                </span>
              </span>
              <div className="min-w-0">
                <h2 className="truncate text-[15px] font-semibold text-ink">{prettyName(sel)}</h2>
                <p className="truncate text-[11.5px] text-ink-4 selectable">{sel.names?.filter(Boolean).join(" · ") || sel.name}</p>
              </div>
              <span className="ml-auto">
                <Seg label="查看方式" value={tab} onChange={setTab} items={[["report", "复盘报告"], ["hud", "HUD 回放"]]} />
              </span>
              <label className="flex items-center gap-2 text-sm text-ink-3">
                复盘座位
                <select
                  className="cursor-pointer rounded-lg bg-inset px-2 py-1 text-sm text-ink ring-1 ring-line transition-shadow outline-none hover:ring-accent/40 focus:ring-accent/60"
                  value={seat}
                  disabled={running}
                  onChange={(e) => {
                    const s = Number(e.target.value);
                    setSeat(s);
                    setReview(null);
                    if (sel.reviewed_seats.includes(s)) runFor(sel, s);
                  }}
                >
                  {SEAT_NAMES.map((_, i) => (
                    <option key={i} value={i}>
                      {seatName(sel, i)}
                      {sel.reviewed_seats.includes(i) ? " ✓" : ""}
                    </option>
                  ))}
                </select>
              </label>
              {running ? (
                <button className={`${btn.base} ${btn.secondary}`} onClick={() => void api.reviewStop()}>
                  <Spinner />
                  取消
                </button>
              ) : (
                <button className={`${btn.base} ${btn.primary}`} disabled={!list?.engine} title={list?.engine ? undefined : "先到「免费模型」下载复盘模型"} onClick={() => void runFor(sel, seat, !!review)}>
                  <IconPlay />
                  {review ? "重新分析" : "开始复盘"}
                </button>
              )}
            </div>

            {running && (
              <div className="term px-5 py-4">
                <div className="mb-2 flex items-baseline gap-3">
                  <span className="font-mono text-2xl font-semibold tabular-nums text-accent-soft">
                    {progress && progress.total ? Math.round((progress.done / progress.total) * 100) : 0}%
                  </span>
                  <span className="text-sm text-ink-2">
                    正在逐手计算{progress ? ` · ${progress.done} / ${progress.total}` : "…"}
                  </span>
                </div>
                <div className="h-2 overflow-hidden rounded-full bg-line/70">
                  <div
                    className="stripes grow-w h-full rounded-full bg-linear-to-r from-accent to-accent-2"
                    style={{ width: `${(progress && progress.total ? progress.done / progress.total : 0.03) * 100}%` }}
                  />
                </div>
              </div>
            )}

            {err && (
              <p className="rounded-2xl border-l-2 border-red-400 bg-red-400/8 px-5 py-3 text-sm leading-6 text-red-200 ring-1 ring-red-400/20 selectable">{err}</p>
            )}

            {tab === "hud" && <ReplayHud key={sel.path} file={sel.path} seat={seat} review={running ? null : review} start={step} />}

            {tab === "report" && !review && !running && !err && (
              <p className="card-edge rounded-2xl px-5 py-8 text-center text-sm text-ink-3">{list?.engine ? "选好座位后点「开始复盘」。" : "下载复盘模型后就能分析；现在可以先切到「HUD 回放」看牌局。"}</p>
            )}

            {tab === "report" && review && !running && (
              <>
                <div className="grid grid-cols-2 gap-4 @4xl:grid-cols-[1.35fr_1fr_1fr_1fr]">
                  <div className="card-edge rise spot col-span-2 flex items-center gap-4 rounded-2xl px-4 py-3 @4xl:col-span-1" onPointerMove={spot}>
                    <Ring v={review.summary.match_rate} />
                    <div className="min-w-0">
                      <p className="text-xs text-ink-3">Top-1 一致率</p>
                      <p className="glow-num mt-0.5 text-3xl font-semibold tabular-nums">
                        {review.summary.match_rate != null ? `${(review.summary.match_rate * 100).toFixed(1)}%` : "—"}
                      </p>
                      <p className="text-xs text-ink-4">
                        {review.summary.matched} / {review.summary.decisions} 决策点
                      </p>
                    </div>
                  </div>
                  {[
                    ["打", "自家回合决策", String(review.summary.turn_decisions), "摸牌后 / 立直宣言 / 副露后", "text-accent-soft"],
                    ["鸣", "副露·荣和决策", String(review.summary.call_decisions), "他家打牌后", "text-sky-300"],
                    ["Δ", "偏离决策", String(review.summary.decisions - review.summary.matched), `ΣΔQ ${review.summary.total_q_loss.toFixed(3)}`, "text-red-300"],
                  ].map(([g, k, v, sub, tone], i) => (
                    <div key={k} className="card-edge rise spot lift rounded-2xl px-4 py-3" style={{ ["--i" as string]: i + 1 }} onPointerMove={spot}>
                      <p className="flex items-center gap-2 text-xs text-ink-3">
                        <span className={`grid size-5 place-items-center rounded-md bg-raised text-[11px] font-semibold ring-1 ring-line-soft ${tone}`}>{g}</span>
                        {k}
                      </p>
                      <p className="mt-1 text-2xl font-semibold tabular-nums text-ink">{v}</p>
                      <p className="text-xs text-ink-4">{sub}</p>
                    </div>
                  ))}
                </div>

                <div className="grid grid-cols-1 gap-4">
                  <div className="card-edge rise rounded-2xl px-5 py-4" style={{ ["--i" as string]: 2 }}>
                    <div className="mb-2 flex items-baseline gap-3">
                      <h3 className="term-title shrink-0">决策序列</h3>
                      <span className="truncate text-[11px] text-ink-4">柱子越高差得越多，绿色是和首选一致</span>
                    </div>
                    <DecisionStrip ds={decisions} />
                  </div>
                  <div className="card-edge rise rounded-2xl px-5 py-4" style={{ ["--i" as string]: 3 }}>
                    <div className="mb-2 flex items-baseline gap-3">
                      <h3 className="term-title">逐局点数变动</h3>
                      <span className="font-mono text-[11px] text-ink-4">Σ 是累计</span>
                    </div>
                    <KyokuChart ks={review.kyokus} />
                  </div>
                </div>

                <section>
                  <div className="mb-3 flex items-baseline justify-between gap-3">
                    <h3 className="term-title">ΔQ 最大的决策点</h3>
                    <span className="text-xs text-ink-4">
                      红 = 实际 · 绿 = 模型首选 · {review.engine}
                      {review.from_cache ? " · 读取缓存" : ` · 用时 ${(review.elapsed_ms / 1000).toFixed(1)} s`}
                    </span>
                  </div>
                  {worst.length === 0 ? (
                    <p className="card-edge rounded-2xl px-5 py-4 text-sm text-emerald-300">所有决策点均与首选一致（ΣΔQ = 0）。</p>
                  ) : (
                    <div className="grid grid-cols-[repeat(auto-fill,minmax(min(26rem,100%),1fr))] gap-4">
                      {worst.map((d, i) => (
                        <div key={d.id} className="rise" style={{ ["--i" as string]: i }}>
                          <DecisionCard d={d} rank={i + 1} onPlay={() => play(d)} />
                        </div>
                      ))}
                    </div>
                  )}
                </section>

                <section className="term">
                  <div className="term-bar">
                    <span className="term-dots" aria-hidden>
                      <i />
                      <i />
                      <i />
                    </span>
                    <span className="font-sans text-[14px] font-semibold text-ink">决策点明细</span>
                    <span className="text-ink-4">{rows.length} 手</span>
                    <label className="ml-auto flex cursor-pointer items-center gap-1.5 font-sans text-sm text-ink-3 hover:text-ink-2">
                      <input type="checkbox" className="accent-[var(--color-accent)]" checked={onlyMiss} onChange={(e) => setOnlyMiss(e.target.checked)} />
                      只看偏离
                    </label>
                  </div>
                  <table className="w-full text-sm">
                    <thead className="text-left font-mono text-[10.5px] tracking-wider text-ink-4 uppercase">
                      <tr>
                        <th className="px-5 py-2 font-normal">局 · 巡</th>
                        <th className="px-2 py-2 font-normal">情况</th>
                        <th className="px-2 py-2 font-normal">向听</th>
                        <th className="px-2 py-2 font-normal">实际</th>
                        <th className="px-2 py-2 font-normal">首选</th>
                        <th className="px-2 py-2 text-right font-normal">首选概率</th>
                        <th className="px-5 py-2 text-right font-normal">ΔQ</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((d) => (
                        <FragmentRow key={d.id} d={d} open={open === d.id} onToggle={() => setOpen(open === d.id ? null : d.id)} onPlay={() => play(d)} />
                      ))}
                      {rows.length === 0 && (
                        <tr>
                          <td colSpan={7} className="px-5 py-4 text-ink-3">
                            没有偏离决策。
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </section>
              </>
            )}
          </div>
        )}
      </section>
    </div>
  );
}

function FragmentRow({ d, open, onToggle, onPlay }: { d: ReviewDecision; open: boolean; onToggle: () => void; onPlay: () => void }) {
  return (
    <>
      <tr
        onClick={onToggle}
        className={`group cursor-pointer border-t border-line-soft transition-colors hover:bg-accent/8 ${open ? "bg-accent/10" : ""}`}
      >
        <td className={`border-l-2 px-5 py-1.5 font-mono text-[12.5px] whitespace-nowrap text-ink-2 ${d.match ? "border-transparent" : "border-red-400/70"}`}>
          <span className={`mr-2 inline-block text-ink-4 transition-transform ${open ? "rotate-90" : "group-hover:translate-x-0.5"}`}>›</span>
          {d.kyoku} · {d.junme}
        </td>
        <td className="px-2 py-1.5 text-xs whitespace-nowrap text-ink-3">{situation(d)}</td>
        <td className="px-2 py-1.5 text-xs whitespace-nowrap text-ink-3">{shantenText(d.shanten)}</td>
        <td className={`px-2 py-1.5 whitespace-nowrap ${d.match ? "text-ink-2" : "text-red-300"}`}>{actionText(d.actual, d.actual_label)}</td>
        <td className="px-2 py-1.5 whitespace-nowrap text-emerald-300">{actionText(d.best, d.best_label)}</td>
        <td className="px-2 py-1.5 text-right font-mono text-[12.5px] tabular-nums text-ink-3">{pct(d.best_prob)}</td>
        <td className="px-5 py-1.5 text-right font-mono text-[12.5px] tabular-nums text-ink-3">{d.q_loss ? d.q_loss.toFixed(3) : "—"}</td>
      </tr>
      {open && (
        <tr>
          <td colSpan={7} className="px-5 pb-4">
            <div className="pop-in">
              <DecisionCard d={d} onPlay={onPlay} />
            </div>
          </td>
        </tr>
      )}
    </>
  );
}
