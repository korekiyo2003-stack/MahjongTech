import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import type { LogFile } from "../types";
import { btn, formatTime } from "../ui";
import { IconArrowDown, IconClose, IconFolder } from "./Icons";

type Level = "ERROR" | "WARN" | "INFO" | "DEBUG";

function levelOf(line: string): Level {
  const m = line.match(/\|\s*(TRACE|DEBUG|INFO|SUCCESS|WARN|WARNING|ERROR|CRITICAL|FATAL)\s*\|/i);
  const tag = m?.[1]?.toUpperCase();
  if (tag === "ERROR" || tag === "CRITICAL" || tag === "FATAL") return "ERROR";
  if (tag === "WARN" || tag === "WARNING") return "WARN";
  if (tag === "DEBUG" || tag === "TRACE") return "DEBUG";
  if (/\bTraceback\b|\b[A-Z]\w+Error\b|\bException\b|\bfailed\b|失败/.test(line)) return "ERROR";
  if (/\bWARN(ING)?\b|警告/.test(line)) return "WARN";
  return "INFO";
}

const LEVEL_ROW: Record<Level, string> = {
  ERROR: "bg-red-400/[0.07] text-red-200 shadow-[inset_2px_0_0_rgb(248_113_113/0.9)]",
  WARN: "bg-yellow-400/[0.05] text-yellow-100/90 shadow-[inset_2px_0_0_rgb(250_204_21/0.7)]",
  INFO: "text-ink-2",
  DEBUG: "text-ink-4",
};

const fileName = (p: string) => p.split(/[\\/]/).pop() ?? p;

/** service：env 安装 / relay 中继 / study 复盘 / chain 启动记录 */
export function LogView({ service, name, onClose }: { service: string; name: string; onClose: () => void }) {
  const [files, setFiles] = useState<LogFile[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState(0);
  const [filter, setFilter] = useState("");
  const [follow, setFollow] = useState(true);
  const scroller = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setFiles(null);
    setActive(0);
    let alive = true;
    const load = async () => {
      try {
        const r = await api.readLog(service, 500);
        if (!alive) return;
        setFiles(r.files);
        setError(null);
      } catch (e) {
        if (alive) setError(String(e));
      }
    };
    load();
    const t = setInterval(load, 1500);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [service]);

  const file = files?.[Math.min(active, (files?.length ?? 1) - 1)];
  const lines = useMemo(() => {
    const all = (file?.lines ?? []).map((text, i) => ({ n: i + 1, text, level: levelOf(text) }));
    const q = filter.trim().toLowerCase();
    return q ? all.filter((l) => l.text.toLowerCase().includes(q)) : all;
  }, [file, filter]);

  useEffect(() => {
    if (follow && scroller.current) scroller.current.scrollTop = scroller.current.scrollHeight;
  }, [lines, follow]);

  const onScroll = () => {
    const el = scroller.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
    if (atBottom !== follow) setFollow(atBottom);
  };

  return (
    <section className="card-edge mt-4 flex h-[22rem] flex-col overflow-hidden rounded-2xl" aria-label={`${name} 日志`}>
      <header className="flex items-center gap-3 border-b border-line-soft px-4 py-2.5">
        <h3 className="text-sm font-semibold text-ink">{name} 日志</h3>
        <div className="flex min-w-0 flex-1 gap-1 overflow-x-auto">
          {files?.map((f, i) => (
            <button
              key={f.path}
              onClick={() => setActive(i)}
              title={f.path}
              className={`shrink-0 rounded-md px-2 py-0.5 font-mono text-xs ${
                i === active ? "bg-raised text-ink ring-1 ring-line" : "text-ink-3 hover:text-ink"
              }`}
            >
              {fileName(f.path)}
              {f.modified_ms && <span className="ml-1.5 text-ink-4">{formatTime(f.modified_ms)}</span>}
            </button>
          ))}
        </div>
        <input
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="筛选"
          className="w-36 rounded-md bg-inset px-2 py-1 text-xs text-ink ring-1 ring-line-soft outline-none placeholder:text-ink-4 focus:ring-accent/60"
        />
        {file && (
          <button className={`${btn.base} ${btn.ghost} px-2 py-1`} title="在资源管理器里显示" onClick={() => api.open(file.path)}>
            <IconFolder />
          </button>
        )}
        <button className={`${btn.base} ${btn.ghost} px-2 py-1`} title="收起" onClick={onClose}>
          <IconClose />
        </button>
      </header>

      <div ref={scroller} onScroll={onScroll} className="selectable relative flex-1 overflow-auto bg-inset/60 py-1.5 font-mono text-[12.5px] leading-[1.35rem]">
        {error && <p className="px-4 py-2 text-red-300">{error}</p>}
        {!files && !error && <p className="px-4 py-2 text-ink-3">读取中…</p>}
        {files && files.length === 0 && <p className="px-4 py-2 text-ink-3">还没有日志，启动过一次以后才会有。</p>}
        {lines.map((l) => (
          <div key={l.n} className={`flex gap-3 px-4 ${LEVEL_ROW[l.level]}`}>
            <span className="w-9 shrink-0 select-none text-right text-ink-4 tabular-nums">{l.n}</span>
            <span className="min-w-0 whitespace-pre-wrap break-all">{l.text}</span>
          </div>
        ))}
      </div>

      {!follow && (
        <div className="flex justify-end border-t border-line-soft px-3 py-1.5">
          <button className={`${btn.base} ${btn.ghost} py-1 text-xs`} onClick={() => setFollow(true)}>
            <IconArrowDown /> 回到最新
          </button>
        </div>
      )}
    </section>
  );
}
