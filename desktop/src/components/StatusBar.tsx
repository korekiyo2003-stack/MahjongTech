// 底部状态栏：左边五项服务，右边中继情况和账号卡片。
import { useEffect, useRef, useState } from "react";
import type { ChainState, ServiceRow, StepId } from "../types";
import { STEP_META, formatTime, formatUptime } from "../ui";
import { IconDoor, IconFolder, IconGear } from "./Icons";
import { Spinner } from "./Spinner";

/** QQ 头像，由腾讯按 QQ 号公开提供；取不到就用号码末两位 */
export function Avatar({ qq, className = "size-7", big = false }: { qq: string; className?: string; big?: boolean }) {
  const [bad, setBad] = useState(false);
  useEffect(() => setBad(false), [qq]);
  return (
    <span className={`relative grid shrink-0 place-items-center overflow-hidden rounded-full bg-linear-to-br from-accent to-accent-2 font-mono font-semibold text-white ${className}`} aria-hidden>
      <span style={{ fontSize: big ? 20 : 11 }}>{qq.slice(-2)}</span>
      {qq && !bad && (
        <img src={`https://q1.qlogo.cn/g?b=qq&nk=${qq}&s=${big ? 140 : 100}`} alt="" referrerPolicy="no-referrer" draggable={false} onError={() => setBad(true)} className="absolute inset-0 size-full object-cover" />
      )}
    </span>
  );
}

const DOT: Record<string, string> = { running: "bg-emerald-400 shadow-[0_0_6px_#34d399]", stopped: "bg-ink-4", error: "bg-red-400 shadow-[0_0_6px_#f87171]" };

export function StatusBar({ ids, rows, chain, checked, now, qq, version, fresh, online, group, backendRunning, hudRunning, onSelect, onFolder, onLogout }: {
  ids: StepId[];
  rows: ServiceRow[];
  chain: ChainState;
  checked: number;
  now: number;
  qq: string;
  version: string;
  /** 有新版时的提示文字 */
  fresh: string;
  /** 登录服务连得上 */
  online: boolean;
  group: string;
  backendRunning?: boolean;
  hudRunning?: boolean;
  onSelect: (key: string) => void;
  onFolder: () => void;
  onLogout: () => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("pointerdown", away);
      document.removeEventListener("keydown", esc);
    };
  }, [open]);
  const relay = rows.find((r) => r.id === "relay");
  const step = chain.running ? chain.steps.find((s) => s.state === "running") : undefined;
  const act = (f: () => void) => () => {
    setOpen(false);
    f();
  };
  return (
    <footer className="relative z-30 flex h-11 shrink-0 items-center gap-1 border-t border-line-soft bg-canvas/85 px-3 text-xs whitespace-nowrap text-ink-3 backdrop-blur-md" data-testid="status-bar">
      {ids.map((id) => {
        const r = rows.find((x) => x.id === id);
        return (
          <button key={id} onClick={() => onSelect(id === "env" ? "env" : id === "game" ? "game" : id === "port" ? "service.ports" : "service.cards")} title={r?.message} className="flex items-center gap-1.5 rounded-md px-2 py-1 transition-colors hover:bg-raised hover:text-ink">
            <span className={`size-1.5 rounded-full ${DOT[r?.status ?? "stopped"]}`} />
            <span className="hidden lg:inline">{STEP_META[id].name}</span>
            {id === "port" && r?.port && <span className="font-mono text-ink-4">{r.port}</span>}
          </button>
        );
      })}
      <button onClick={() => onSelect("hud")} title={backendRunning ? "实时悬浮窗 (HUD) 后台服务运行中" : "实时悬浮窗 (HUD) 后台服务未启动（点全部启动或打开悬浮窗将自动拉起）"} className="flex items-center gap-1.5 rounded-md px-2 py-1 transition-colors hover:bg-raised hover:text-ink">
        <span className={`size-1.5 rounded-full ${DOT[backendRunning ? "running" : "stopped"]}`} />
        <span className="hidden lg:inline">悬浮窗服务</span>
      </button>
      <button onClick={() => onSelect("hud")} title={hudRunning ? "实时悬浮窗 (HUD) 已打开" : "实时悬浮窗 (HUD) 窗口未开启"} className="flex items-center gap-1.5 rounded-md px-2 py-1 transition-colors hover:bg-raised hover:text-ink">
        <span className={`size-1.5 rounded-full ${DOT[hudRunning ? "running" : "stopped"]}`} />
        <span className="hidden lg:inline">悬浮窗</span>
      </button>
      <span className="mx-1 h-4 w-px bg-line" />
      {step ? (
        <span className="flex min-w-0 items-center gap-1.5 text-accent-soft">
          <Spinner />
          <span className="truncate">{step.detail || STEP_META[step.id].name}</span>
        </span>
      ) : chain.error || chain.hud_error ? (
        <span className="min-w-0 truncate text-red-300" title={chain.hud_error || chain.error || ""}>{chain.hud_error || chain.error}</span>
      ) : (
        <span className="hidden min-w-0 truncate text-ink-4 xl:inline">上次检查 {formatTime(checked)}</span>
      )}

      <span className="ml-auto" />
      {relay?.status === "running" && relay.started_ms && (
        <span className="hidden items-center gap-2 px-2 font-mono md:flex" title={relay.message}>
          <span className="text-emerald-300">中继 {formatUptime(now - relay.started_ms)}</span>
          {relay.latency_ms != null && <span className="text-ink-4">{relay.latency_ms} ms</span>}
        </span>
      )}
      {fresh && (
        <button onClick={() => onSelect("start")} className="mr-1 rounded-full bg-emerald-400/12 px-2.5 py-1 text-emerald-300 ring-1 ring-emerald-400/30 transition-colors hover:bg-emerald-400/20" data-testid="update-chip">
          {fresh}
        </button>
      )}
      <div ref={box} className="relative">
        {open && (
          <div className="card-edge pop absolute right-0 bottom-[calc(100%+.6rem)] w-72 overflow-hidden rounded-2xl text-sm whitespace-normal shadow-[0_24px_60px_-20px_rgb(0_0_0/.8)]" role="dialog" aria-label="账号" data-testid="account-card">
            <div className="h-14 bg-linear-to-r from-accent/70 via-accent-2/50 to-accent/20" />
            <div className="-mt-8 px-4 pb-3">
              <Avatar qq={qq} big className="size-16 ring-4 ring-surface" />
              <p className="mt-2 flex items-center gap-2">
                <span className="font-mono text-base font-semibold text-ink selectable">{qq}</span>
                <span className={`ml-auto rounded-full px-2 py-0.5 text-[11px] ${online ? "bg-emerald-400/12 text-emerald-300" : "bg-amber-400/12 text-amber-300"}`}>{online ? "已登录" : "正在重连"}</span>
              </p>
              <p className="mt-0.5 text-xs text-ink-4">麻将科技 {version}</p>
              {group && <p className="mt-2 rounded-lg bg-inset/70 px-2.5 py-1.5 text-xs text-ink-2 selectable">用户群：{group}</p>}
            </div>
            <div className="grid border-t border-line-soft p-1.5">
              {[
                { icon: <IconFolder />, text: "打开安装位置", run: onFolder },
                { icon: <IconGear className="size-4" />, text: "安装位置和一键恢复", run: () => onSelect("env") },
                { icon: <IconDoor className="size-4" />, text: "退出登录", run: onLogout },
              ].map((x) => (
                <button key={x.text} onClick={act(x.run)} className="flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-[13px] text-ink-2 transition-colors hover:bg-raised hover:text-ink">
                  <span className="text-ink-3">{x.icon}</span>
                  {x.text}
                </button>
              ))}
            </div>
          </div>
        )}
        <button onClick={() => setOpen((v) => !v)} aria-expanded={open} data-testid="account" className={`flex items-center gap-2 rounded-full py-1 pr-3 pl-1 ring-1 transition-colors ${open ? "bg-raised ring-accent/60" : "bg-inset/70 ring-line-soft hover:bg-raised hover:ring-line"}`}>
          <span className="relative">
            <Avatar qq={qq} className="size-6.5" />
            <span className={`absolute -right-0.5 -bottom-0.5 size-2.5 rounded-full ring-2 ring-canvas ${online ? "bg-emerald-400" : "bg-amber-400"}`} />
          </span>
          <span className="font-mono text-[12.5px] text-ink">{qq}</span>
          <span className="rounded bg-raised px-1.5 font-mono text-[10.5px] text-ink-3">{version}</span>
        </button>
      </div>
    </footer>
  );
}
