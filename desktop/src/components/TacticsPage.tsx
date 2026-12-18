import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { ChainState, GameTactics, RuntimeState, Settings, Status, TacticalStats } from "../types";
import { btn, formatTime } from "../ui";
import { CaptureReadyBar } from "./CaptureReadyBar";
import { IconRefresh } from "./Icons";
import { Empty, Kpi, PageHead, Panel, Seg } from "./Parts";
import { Spinner } from "./Spinner";

const pc = (x: number | null, digits = 1) => (x == null || !Number.isFinite(x) ? "—" : `${(x * 100).toFixed(digits)}%`);
const ratio = (a: number, b: number) => (b ? a / b : null);
const SUMS = ["kyoku", "win", "tsumo", "ron", "dealin", "riichi", "riichi_win", "call_kyoku", "call_win", "draw", "draw_tenpai", "draw_known",
  "win_points", "dealin_points", "win_junme", "oya_kyoku", "oya_win"] as const;

/** 把选中的几份牌谱加起来 */
function sum(games: GameTactics[]) {
  const t = Object.fromEntries(SUMS.map((k) => [k, games.reduce((a, g) => a + g[k], 0)])) as Record<(typeof SUMS)[number], number>;
  const ranks = games.filter((g) => g.complete && g.rank).map((g) => g.rank!);
  return { ...t, games: games.length, ranked_games: ranks.length, rank_dist: [1, 2, 3, 4].map((r) => ranks.filter((x) => x === r).length) };
}

// ================================================================= 战术统计
/** 雷达图各轴的参考区间（用于归一化到 0–1；反向指标越低越好） */
const RADAR: { key: string; label: string; lo: number; hi: number; inv?: boolean; fmt: (v: number) => string }[] = [
  { key: "win", label: "和了率", lo: 0.15, hi: 0.35, fmt: (v) => pc(v) },
  { key: "dealin", label: "放铳率(反)", lo: 0.06, hi: 0.18, inv: true, fmt: (v) => pc(v) },
  { key: "riichi", label: "立直率", lo: 0.1, hi: 0.3, fmt: (v) => pc(v) },
  { key: "call", label: "副露率", lo: 0.15, hi: 0.45, fmt: (v) => pc(v) },
  { key: "points", label: "平均打点", lo: 4500, hi: 8500, fmt: (v) => Math.round(v).toString() },
  { key: "speed", label: "速度(反巡目)", lo: 9, hi: 14, inv: true, fmt: (v) => v.toFixed(1) },
];

function Radar({ vals }: { vals: Record<string, number | null> }) {
  const cx = 130;
  const cy = 120;
  const R = 88;
  const n = RADAR.length;
  const pt = (k: number, r: number) => {
    const a = -Math.PI / 2 + (k * 2 * Math.PI) / n;
    return [cx + r * Math.cos(a), cy + r * Math.sin(a)] as const;
  };
  const norm = RADAR.map((ax) => {
    const v = vals[ax.key];
    if (v == null) return 0;
    const f = (v - ax.lo) / (ax.hi - ax.lo);
    return Math.max(0.04, Math.min(1, ax.inv ? 1 - f : f));
  });
  return (
    <svg viewBox="0 0 260 240" className="mx-auto w-full max-w-[19rem]">
      {[0.25, 0.5, 0.75, 1].map((f) => (
        <polygon key={f} points={RADAR.map((_, k) => pt(k, R * f).join(",")).join(" ")} fill="none" stroke="var(--color-line)" strokeDasharray={f < 1 ? "2 3" : undefined} />
      ))}
      {RADAR.map((ax, k) => {
        const [x, y] = pt(k, R);
        const [tx, ty] = pt(k, R + 18);
        const v = vals[ax.key];
        return (
          <g key={ax.key}>
            <line x1={cx} y1={cy} x2={x} y2={y} stroke="var(--color-line)" />
            <text x={tx} y={ty} textAnchor="middle" fontSize="10" className="fill-ink-3">
              {ax.label}
            </text>
            <text x={tx} y={ty + 11} textAnchor="middle" fontSize="9" className="fill-ink-4 font-mono">
              {v == null ? "—" : ax.fmt(v)}
            </text>
          </g>
        );
      })}
      <polygon
        points={norm.map((f, k) => pt(k, R * f).join(",")).join(" ")}
        fill="color-mix(in srgb, var(--color-accent) 28%, transparent)"
        stroke="var(--color-accent-soft)"
        strokeWidth="1.8"
        style={{ filter: "drop-shadow(0 0 8px color-mix(in srgb, var(--color-accent) 60%, transparent))" }}
      />
      {norm.map((f, k) => {
        const [x, y] = pt(k, R * f);
        return <circle key={k} cx={x} cy={y} r="3" fill="var(--color-accent-2)" />;
      })}
    </svg>
  );
}

export function TacticsPage({
  settings,
  status,
  runtime,
  chain,
  onPrepareCapture,
  onOpenEnv,
  onToast,
}: {
  settings: Settings;
  status: Status;
  runtime: RuntimeState;
  chain: ChainState;
  onPrepareCapture: () => Promise<void>;
  onOpenEnv: () => void;
  onToast: (text: string, kind?: "error" | "info") => void;
}) {
  const [seat, setSeat] = useState(0);
  const [from, setFrom] = useState<"all" | "" | "imported">("all");
  const [data, setData] = useState<TacticalStats | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    setBusy(true);
    setErr(null);
    api.reviewStats(seat).then(setData, (e) => setErr(String(e))).finally(() => setBusy(false));
  }, [seat]);
  useEffect(load, [load]);

  const games = useMemo(() => data?.games.filter((g) => from === "all" || g.folder === from) ?? [], [data, from]);
  const t = useMemo(() => (data ? sum(games) : null), [data, games]);
  const v = useMemo(() => {
    if (!t) return null;
    return {
      win: ratio(t.win, t.kyoku),
      dealin: ratio(t.dealin, t.kyoku),
      riichi: ratio(t.riichi, t.kyoku),
      call: ratio(t.call_kyoku, t.kyoku),
      points: ratio(t.win_points, t.win),
      speed: ratio(t.win_junme, t.win),
    };
  }, [t]);
  const avgRank = t && t.ranked_games ? t.rank_dist.reduce((a, c, k) => a + c * (k + 1), 0) / t.ranked_games : null;

  return (
    <div className="flex flex-col gap-5 pb-6">
      <PageHead path="study" cmd="stats" title="战术统计" note="只统计已经打完的牌谱。自动收录的按你自己的座位算，导入的按右边选的座位算。">
        <Seg label="牌谱来源" value={from} onChange={setFrom} items={[["all", "全部"], ["", "自动收录"], ["imported", "导入"]]} />
        <span className="text-xs text-ink-4">导入的看</span>
        <Seg label="导入牌谱的座位" value={seat} onChange={setSeat} disabled={busy} items={[[0, "东起"], [1, "南起"], [2, "西起"], [3, "北起"]]} />
        <button className={`${btn.base} ${btn.ghost} px-2`} onClick={load} title="重新统计" disabled={busy}>
          {busy ? <Spinner /> : <IconRefresh className="size-4" />}
        </button>
      </PageHead>

      <CaptureReadyBar
        mode="tactics"
        settings={settings}
        status={status}
        runtime={runtime}
        chain={chain}
        onPrepareCapture={onPrepareCapture}
        onOpenEnv={onOpenEnv}
        onRefresh={load}
        onToast={onToast}
      />

      {err && <p className="rounded-2xl border-l-2 border-red-400 bg-red-400/8 px-5 py-3 text-sm text-red-200 selectable">{err}</p>}
      {!data && !err && <Empty>{busy ? "读取牌谱…" : "—"}</Empty>}
      {data && t && t.kyoku === 0 && <Empty>还没有可以统计的四人牌谱。开启皮肤中继和「收录牌谱」后，在雀魂里点开一份已结束的普通四人牌谱即可收录（三人麻将暂不支持），也可以在「牌谱复盘」里手动导入。</Empty>}

      {data && t && v && t.kyoku > 0 && (
        <>
          <div className="@container">
            <div className="grid grid-cols-2 gap-4 @2xl:grid-cols-3 @5xl:grid-cols-6">
              <Kpi i={0} label="和了率" value={pc(v.win)} sub={`${t.win} / ${t.kyoku} 局`} tone="text-emerald-300" hint="和了局数 / 总局数" />
              <Kpi i={1} label="放铳率" value={pc(v.dealin)} sub={`${t.dealin} / ${t.kyoku} 局`} tone="text-red-300" hint="放铳局数 / 总局数" />
              <Kpi i={2} label="立直率" value={pc(v.riichi)} sub={`立直和了率 ${pc(ratio(t.riichi_win, t.riichi))}`} hint="立直局数 / 总局数" />
              <Kpi i={3} label="副露率" value={pc(v.call)} sub={`副露和了率 ${pc(ratio(t.call_win, t.call_kyoku))}`} hint="有吃碰明杠的局数 / 总局数" />
              <Kpi i={4} label="平均顺位" value={avgRank ? avgRank.toFixed(2) : "—"} sub={`${t.ranked_games} 个完整对局`} tone="glow-num" hint="只计打到终局的牌谱" />
              <Kpi i={5} label="收支比" value={t.dealin_points ? (t.win_points / t.dealin_points).toFixed(2) : "—"} sub="和了得点 / 放铳失点" />
            </div>
          </div>

          <div className="@container">
            <div className="grid grid-cols-1 gap-5 @4xl:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)]">
              <Panel title="战术画像" note="按参考区间画，区间见术语与教学">
                <Radar vals={v} />
              </Panel>
              <Panel title="明细指标">
                <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm @lg:grid-cols-3">
                  {(
                    [
                      ["自摸率", pc(ratio(t.tsumo, t.win)), "自摸 / 和了"],
                      ["平均和了打点", v.points ? Math.round(v.points).toString() : "—", "和了得点 / 和了次数"],
                      ["平均放铳打点", t.dealin ? Math.round(t.dealin_points / t.dealin).toString() : "—", "放铳失点 / 放铳次数"],
                      ["平均和了巡目", v.speed ? v.speed.toFixed(2) : "—", "和了时自家摸牌次数"],
                      ["流局听牌率", pc(ratio(t.draw_tenpai, t.draw_known)), `荒牌流局 ${t.draw_known} 次（全员同状态不计）`],
                      ["亲家和了率", pc(ratio(t.oya_win, t.oya_kyoku)), `${t.oya_kyoku} 个亲局`],
                      ["流局率", pc(ratio(t.draw, t.kyoku)), "流局 / 总局数"],
                      ["荣和率", pc(ratio(t.ron, t.win)), "荣和 / 和了"],
                      ["局数", String(t.kyoku), `${t.games} 份牌谱`],
                    ] as [string, string, string][]
                  ).map(([k, val, hint]) => (
                    <div key={k} className="rounded-lg px-2 py-1.5 transition-colors hover:bg-white/[0.03]" title={hint}>
                      <dt className="text-[11px] text-ink-4">{k}</dt>
                      <dd className="font-mono text-base tabular-nums text-ink">{val}</dd>
                    </div>
                  ))}
                </dl>
                <div className="mt-4">
                  <p className="mb-1.5 text-[11px] text-ink-4">顺位分布</p>
                  <div className="flex h-6 overflow-hidden rounded-lg ring-1 ring-line">
                    {t.rank_dist.map((c, k) => (
                      <span
                        key={k}
                        className="grow-w grid place-items-center overflow-hidden font-mono text-[11px] whitespace-nowrap text-black/75"
                        style={{ width: `${t.ranked_games ? (c / t.ranked_games) * 100 : 0}%`, background: ["#34d399", "#7dd3fc", "#fbbf24", "#f87171"][k] }}
                        title={`${k + 1} 位 ${c} 次 · ${pc(ratio(c, t.ranked_games))}`}
                      >
                        {t.ranked_games && c / t.ranked_games >= 0.12 ? `${k + 1}位 ${pc(ratio(c, t.ranked_games), 0)}` : c > 0 ? `${k + 1}` : ""}
                      </span>
                    ))}
                  </div>
                </div>
              </Panel>
            </div>
          </div>

          <section className="term rise">
            <div className="term-bar">
              <span className="term-dots" aria-hidden>
                <i />
                <i />
                <i />
              </span>
              <span className="font-sans text-[14px] font-semibold text-ink">逐份牌谱</span>
              <span className="text-ink-4">{games.length} 份</span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-left font-mono text-[10.5px] tracking-wider text-ink-4 uppercase">
                  <tr>
                    {["牌谱", "时间", "局", "和了", "放铳", "立直", "副露", "终局点", "顺位"].map((h, k) => (
                      <th key={h} className={`py-2 font-normal ${k === 0 ? "px-5" : "px-2"} ${k > 1 ? "text-right" : ""}`}>
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {games.map((g) => (
                    <tr key={g.path} className="border-t border-line-soft transition-colors hover:bg-accent/8">
                      <td className="max-w-[18rem] truncate px-5 py-1.5 text-ink-2" title={g.path}>
                        {g.name.replace(/(\.[0-9a-f]{8})?\.jsonl?$/, "")}
                      </td>
                      <td className="px-2 py-1.5 font-mono text-[12px] whitespace-nowrap text-ink-4">{formatTime(g.mtime_ms)}</td>
                      {[g.kyoku, g.win, g.dealin, g.riichi, g.call_kyoku].map((x, k) => (
                        <td key={k} className={`px-2 py-1.5 text-right font-mono text-[12.5px] tabular-nums ${k === 1 && x ? "text-emerald-300" : k === 2 && x ? "text-red-300" : "text-ink-2"}`}>
                          {x}
                        </td>
                      ))}
                      <td className="px-2 py-1.5 text-right font-mono text-[12.5px] tabular-nums text-ink">{g.final_score ?? "—"}</td>
                      <td className="px-5 py-1.5 text-right">
                        {g.rank ? (
                          <span className="inline-grid size-5 place-items-center rounded-md font-mono text-[11px] font-semibold text-black/80" style={{ background: ["#34d399", "#7dd3fc", "#fbbf24", "#f87171"][g.rank - 1] }}>
                            {g.rank}
                          </span>
                        ) : (
                          "—"
                        )}
                        {!g.complete && <span className="ml-1 text-[10px] text-ink-4" title="没有打到终局，不计入顺位分布">未完</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
