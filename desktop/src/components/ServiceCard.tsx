import type { ReactNode } from "react";
import { spot } from "../design";
import type { ServiceRow, StepId } from "../types";
import { STEP_META, btn, formatTime, formatUptime, statusStyle } from "../ui";
import { IconLog, IconPlay, IconSquare, StatusIcon } from "./Icons";
import { Spinner } from "./Spinner";

interface Props {
  id: StepId;
  row: ServiceRow | undefined;
  busy: "start" | "stop" | null;
  locked: boolean;
  selected: boolean;
  now: number;
  onToggleLog: () => void;
  onAction: (action: "start" | "stop") => void;
  /** 证书、环境和端口没有「停止」，这里放各自的处理入口 */
  extra?: { label: string; title?: string; run: () => void };
}

export function ServiceCard({ id, row, busy, locked, selected, now, onToggleLog, onAction, extra }: Props) {
  const meta = STEP_META[id];
  const vs = row?.status ?? "stopped";
  const st = statusStyle[vs];
  const live = id === "relay" || id === "game";
  const word = live ? st.label : vs === "running" ? "正常" : vs === "error" ? "异常" : id === "port" ? "被占用" : "未安装";
  const label = busy ? (busy === "start" ? "处理中…" : "停止中…") : row ? word : "检查中…";
  const running = row?.status === "running";
  const started = row?.started_ms ?? NaN;
  const hasLog = id === "env" || id === "relay";

  return (
    <article
      className={`card-edge spot group relative overflow-hidden rounded-2xl transition-[box-shadow,transform] duration-300 ${
        hasLog
          ? "lift cursor-pointer hover:shadow-[0_1px_0_rgb(255_255_255/0.05)_inset,0_0_0_1px_color-mix(in_srgb,var(--color-accent)_35%,transparent),0_22px_40px_-18px_rgb(0_0_0/0.9)]"
          : ""
      } ${selected ? "outline-2 outline-offset-2 outline-accent-hi" : ""}`}
      data-status={row ? vs : undefined}
      aria-busy={!!busy}
      onClick={hasLog ? onToggleLog : undefined}
      onPointerMove={spot}
      title={hasLog ? (selected ? "收起日志" : "点开日志") : undefined}
    >
      <div className="card-glow pointer-events-none absolute inset-0" />
      {/* 顶边一条状态色细线 */}
      <span aria-hidden className={`pointer-events-none absolute inset-x-0 top-0 h-[2px] opacity-70 ${busy ? "bg-accent-soft" : st.dot}`} />
      <div className="relative flex h-full flex-col gap-3 p-4">
        <header className="flex items-start gap-3">
          <div
            className={`grid size-10 shrink-0 place-items-center rounded-xl ring-1 ring-inset transition-[background-color,box-shadow,color,transform] duration-300 group-hover:scale-105 ${st.tile}`}
            role="img"
            aria-label={label}
          >
            {busy ? <Spinner className="size-5" /> : <StatusIcon status={vs} className="size-5" />}
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex items-baseline justify-between gap-2">
              <h3 className="truncate text-[15px] font-semibold text-ink">{meta.name}</h3>
              {row?.port && (
                <span className="shrink-0 rounded-md bg-inset px-1.5 py-0.5 font-mono text-xs text-ink-3 ring-1 ring-line-soft">:{row.port}</span>
              )}
            </div>
            <p className="truncate text-xs text-ink-3">{meta.role}</p>
          </div>
        </header>

        <div className={`flex items-center gap-2.5 text-sm font-medium ${busy ? "text-accent-soft" : st.text}`}>
          {/* 状态灯：运行中慢呼吸，启停中快闪，其余静止 */}
          <span className="relative flex size-2.5 shrink-0">
            {busy ? (
              <span className="busy-halo absolute inset-0 rounded-full bg-accent-soft" />
            ) : (
              running &&
              vs === "running" && <span className={`breathe-halo absolute inset-0 rounded-full ${st.dot}`} />
            )}
            <span
              className={`relative inline-flex size-2.5 rounded-full ${
                busy ? "bg-accent-soft shadow-[0_0_8px_1px_rgb(165_168_251/0.6)]" : `${st.dot} ${st.glow}`
              } ${!busy && running && vs === "running" ? "breathe-core" : ""}`}
            />
          </span>
          <span className="font-mono text-[12px] tracking-wider uppercase">{label}</span>
          {!busy && running && !Number.isNaN(started) && (
            <span className="truncate font-normal text-ink-3">· {formatUptime(now - started)}</span>
          )}
          <Pulse state={busy ? "busy" : vs} />
        </div>

        <div className="flex min-h-[4.1rem] flex-col gap-1.5 rounded-xl bg-black/15 px-3 py-2.5 ring-1 ring-line-soft">
          {live && row?.pid ? (
            <>
              <Kv k="PID">{row.pid}</Kv>
              <Kv k="启动时间">{row.started_ms ? formatTime(row.started_ms) : "—"}</Kv>
              {id === "relay" && <p className="text-[12.5px] leading-5 text-ink-2">{row.message}</p>}
            </>
          ) : (
            <p className={`text-[12.5px] leading-5 ${vs === "error" ? "text-red-200/90" : "text-ink-2"}`}>{row?.message ?? "—"}</p>
          )}
        </div>

        <div className="mt-auto flex gap-2" onClick={(e) => e.stopPropagation()}>
          {extra ? (
            <button className={`${btn.base} ${vs === "running" ? btn.secondary : btn.primary} flex-1`} disabled={locked} onClick={extra.run} title={extra.title}>
              {extra.label}
            </button>
          ) : (
            <button className={`${btn.base} ${btn.primary} flex-1`} disabled={locked || running} aria-busy={busy === "start"} onClick={() => onAction("start")}>
              {busy === "start" ? <Spinner /> : <IconPlay />}
              {row?.status === "error" ? "重新启动" : id === "game" ? "打开" : "启动"}
            </button>
          )}
          {id === "relay" && (
            <button className={`${btn.base} ${btn.secondary} flex-1`} disabled={locked || row?.status === "stopped"} aria-busy={busy === "stop"} onClick={() => onAction("stop")}>
              {busy === "stop" ? <Spinner /> : <IconSquare className="size-3" />}
              停止
            </button>
          )}
          {hasLog && (
            <button
              className={`${btn.base} ${btn.ghost} px-2.5 ${selected ? "bg-raised text-ink" : ""}`}
              onClick={onToggleLog}
              title={selected ? "收起日志" : "日志"}
              aria-pressed={selected}
            >
              <IconLog />
            </button>
          )}
        </div>
      </div>
    </article>
  );
}

/** 键值行：标签 ……… 值，终端里常见的点线对齐 */
function Kv({ k, children }: { k: string; children: ReactNode }) {
  return (
    <div className="flex items-baseline gap-2 text-[12.5px]">
      <span className="shrink-0 text-ink-3">{k}</span>
      <span aria-hidden className="min-w-4 flex-1 -translate-y-[3px] border-b border-dotted border-line" />
      <span className="truncate font-mono tabular-nums text-ink-2">{children}</span>
    </div>
  );
}

/** 状态行右侧的小心电图：运行中一跳一跳，停了是平线，异常是乱线（只是装饰） */
function Pulse({ state }: { state: string }) {
  const tone =
    state === "running" ? "stroke-emerald-400" : state === "error" ? "stroke-red-400" : state === "warn" ? "stroke-amber-400" : state === "busy" ? "stroke-accent-soft" : "stroke-ink-4";
  const d =
    state === "running" || state === "busy"
      ? "M0 9 H14 L17 3 L21 15 L24 6 L26 9 H44 L47 4 L50 13 L52 9 H60"
      : state === "error" || state === "warn"
        ? "M0 9 L6 7 L9 12 L14 5 L19 13 L25 6 L31 11 L38 4 L44 12 L50 7 L60 9"
        : "M0 9 H60";
  const live = state === "running" || state === "busy";
  return (
    <svg viewBox="0 0 60 18" className="ml-auto h-6 w-20 shrink-0 overflow-visible" aria-hidden>
      {/* 底迹：整条波形淡显；前景：一段亮的扫描段沿波形移动（示波器余辉） */}
      <path d={d} className={tone} strokeWidth="1.2" fill="none" strokeLinecap="round" strokeLinejoin="round" opacity={live ? 0.28 : 0.7} />
      {live && (
        <path
          d={d}
          className={`${tone} ecg`}
          strokeWidth="2"
          fill="none"
          strokeLinecap="round"
          strokeLinejoin="round"
          style={{ filter: "drop-shadow(0 0 3px currentColor)", color: state === "busy" ? "var(--color-accent-soft)" : "#34d399" }}
        />
      )}
    </svg>
  );
}

export function ServiceCardSkeleton() {
  return (
    <div className="card-edge rounded-2xl" aria-hidden>
      <div className="flex flex-col gap-3 p-4">
        <div className="flex items-start gap-3">
          <div className="skeleton size-10 shrink-0 rounded-xl" />
          <div className="flex flex-1 flex-col gap-2 pt-1">
            <div className="skeleton h-4 w-24" />
            <div className="skeleton h-3 w-36" />
          </div>
        </div>
        <div className="skeleton h-4 w-28" />
        <div className="skeleton h-14 w-full rounded-xl" />
        <div className="flex gap-2">
          <div className="skeleton h-8 flex-1 rounded-lg" />
          <div className="skeleton h-8 flex-1 rounded-lg" />
        </div>
      </div>
    </div>
  );
}
