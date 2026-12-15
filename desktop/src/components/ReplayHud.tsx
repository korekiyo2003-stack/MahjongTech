// HUD 回放：一步一步放一份打完的牌谱，用 HUD 皮肤库里选好的样子显示。
import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { setHud, useHud } from "../hud";
import { parseEvents, tableAt, type Ev } from "../table";
import type { Review } from "../types";
import { btn } from "../ui";
import { Hud } from "./Hud";
import { Seg } from "./Parts";
import { Spinner } from "./Spinner";

export function ReplayHud({ file, seat, review, start }: { file: string; seat: number; review: Review | null; start: number | null }) {
  const { pace } = useHud();
  const [events, setEvents] = useState<Ev[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [at, setAt] = useState(start ?? 0);
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    let alive = true;
    api.reviewRead(file).then(
      (t) => {
        if (!alive) return;
        try {
          setEvents(parseEvents(t));
        } catch {
          setErr("这份牌谱读不出来");
        }
      },
      (e) => alive && setErr(String(e)),
    );
    return () => {
      alive = false;
    };
  }, [file]);

  const last = (events?.length ?? 1) - 1;
  const rounds = useMemo(() => events?.flatMap((e, i) => (e.type === "start_kyoku" ? [i] : [])) ?? [], [events]);
  const first = rounds[0] ?? 0;
  const pos = Math.max(first, Math.min(last, at));
  const misses = useMemo(() => review?.decisions.filter((d) => !d.match).map((d) => d.event_index) ?? [], [review]);
  const table = useMemo(() => (events ? tableAt(events, pos) : null), [events, pos]);
  const decision = review?.decisions.find((d) => d.event_index === pos) ?? null;
  const roundNo = rounds.findLastIndex((i) => i <= pos);
  const round = rounds[roundNo] ?? 0;
  const roundEnd = (rounds[roundNo + 1] ?? last + 1) - 1;

  const go = useCallback((to: number) => setAt(Math.max(first, Math.min(last, to))), [first, last]);
  useEffect(() => {
    if (!playing) return;
    if (pos >= last) return setPlaying(false);
    const t = setTimeout(() => go(pos + 1), pace);
    return () => clearTimeout(t);
  }, [playing, pos, last, pace, go]);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement).closest("input,select,textarea,button")) return;
      if (e.key === "ArrowLeft") go(pos - 1);
      else if (e.key === "ArrowRight") go(pos + 1);
      else if (e.key === " ") setPlaying((p) => !p);
      else return;
      e.preventDefault();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [pos, go]);

  if (err) return <p className="rounded-2xl border-l-2 border-red-400 bg-red-400/8 px-5 py-3 text-sm text-red-200">{err}</p>;
  if (!events || !table)
    return (
      <p className="flex items-center gap-2 p-5 text-sm text-ink-3">
        <Spinner />
        读取牌谱…
      </p>
    );
  const names = events.find((e) => e.type === "start_game")?.names;
  const nextMiss = misses.find((i) => i > pos);
  const prevMiss = misses.findLast((i) => i < pos);
  const b = `${btn.base} ${btn.secondary} !px-3`;

  return (
    <div className="flex flex-col gap-4">
      <Hud table={table} seat={seat} decision={decision} names={names} ready={!!review} />
      <div className="card-edge sticky bottom-0 z-10 flex flex-col gap-3 rounded-2xl px-5 py-3.5">
        <input type="range" aria-label="这一局放到哪里" min={round} max={roundEnd} value={pos} onChange={(e) => go(Number(e.target.value))} className="w-full accent-[var(--color-accent)]" />
        <div className="flex flex-wrap items-center gap-2">
          <button className={b} disabled={pos <= first} onClick={() => go(pos > round ? round : rounds[roundNo - 1])}>
            上一局
          </button>
          <button className={b} disabled={pos <= first} onClick={() => go(pos - 1)} title="左方向键">
            上一步
          </button>
          <button className={`${btn.base} ${btn.primary} w-20`} disabled={pos >= last} onClick={() => setPlaying((p) => !p)} title="空格键">
            {playing ? "暂停" : "播放"}
          </button>
          <button className={b} disabled={pos >= last} onClick={() => go(pos + 1)} title="右方向键">
            下一步
          </button>
          <button className={b} disabled={roundNo >= rounds.length - 1} onClick={() => go(rounds[roundNo + 1])}>
            下一局
          </button>
          {review && (
            <span className="ml-3 flex items-center gap-2">
              <button className={b} disabled={prevMiss == null} onClick={() => go(prevMiss ?? pos)}>
                上一处不同
              </button>
              <button className={b} disabled={nextMiss == null} onClick={() => go(nextMiss ?? pos)}>
                下一处不同
              </button>
            </span>
          )}
          <span className="ml-auto flex items-center gap-2 text-xs text-ink-3">
            速度
            <Seg label="播放速度" value={pace} onChange={(v) => setHud({ pace: v })} items={[[1500, "慢"], [900, "中"], [400, "快"]]} />
          </span>
        </div>
      </div>
    </div>
  );
}
