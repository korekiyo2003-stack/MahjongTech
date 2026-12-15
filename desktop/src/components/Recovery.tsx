// 一键恢复和安装位置。一键恢复在登录页也能用：登不进去的人也要能修。
import { useEffect, useState } from "react";
import { api, on } from "../api";
import type { MovePlan, RecoverState, RuntimeState } from "../types";
import { btn, formatSize } from "../ui";
import { IconCheck, IconFolder, IconInfo, IconMinus, IconX } from "./Icons";
import { Modal, Panel } from "./Parts";
import type { Say } from "./SettingsPages";
import { Spinner } from "./Spinner";

const LOOK = {
  running: { text: "检查中", cls: "text-accent-soft", icon: <Spinner /> },
  ok: { text: "正常", cls: "text-emerald-300", icon: <IconCheck className="size-4 text-emerald-300" /> },
  fixed: { text: "已修好", cls: "text-sky-300", icon: <IconCheck className="size-4 text-sky-300" /> },
  ask: { text: "需要你处理", cls: "text-amber-300", icon: <IconInfo className="size-4 text-amber-300" /> },
  bad: { text: "没修好", cls: "text-red-300", icon: <IconX className="size-4 text-red-300" /> },
};
const PLAN = ["残留进程", "安装位置", "设置和存档", "网络和时间", "运行环境", "本机证书", "端口", "雀魂"];

export function RecoverList({ state }: { state: RecoverState }) {
  return (
    <ul className="grid gap-1" data-testid="recover-list">
      {PLAN.map((name, i) => {
        const it = state.items[i];
        const look = it ? LOOK[it.state] : null;
        return (
          <li key={name} className={`flex items-start gap-3 rounded-xl px-3 py-2 ${it && (it.state === "ask" || it.state === "bad") ? "bg-inset/80 ring-1 ring-line-soft" : ""}`}>
            <span className="mt-0.5 grid size-4 place-items-center">{look?.icon ?? <IconMinus className="size-4 text-ink-4" />}</span>
            <span className={`w-20 shrink-0 text-sm ${it ? "text-ink" : "text-ink-4"}`}>{name}</span>
            <span className="min-w-0 flex-1 text-[13px] leading-5 break-words text-ink-3 selectable">{it?.detail}</span>
            {look && <span className={`shrink-0 text-xs leading-5 ${look.cls}`}>{look.text}</span>}
          </li>
        );
      })}
    </ul>
  );
}

export function useRecover(say: Say) {
  const [state, setState] = useState<RecoverState>({ running: false, items: [] });
  useEffect(() => {
    api.recover("last").then(setState, () => {});
    return on<RecoverState>("repair", setState);
  }, []);
  const run = async () => {
    setState({ running: true, items: [] });
    try {
      const r = await api.recover("run");
      setState(r);
      const left = r.items.filter((i) => i.state === "ask" || i.state === "bad").length;
      say(left ? `检查完了，还有 ${left} 项需要你处理` : "检查完了，全部正常", left ? "error" : "info");
    } catch (e) {
      say(String(e));
      api.recover("last").then(setState, () => {});
    }
  };
  const report = () => api.report().then(() => say("诊断文件已生成，里面没有完整的 QQ 号，可以直接发给群主", "info"), (e) => say(String(e)));
  return { state, run, report };
}

export function RecoverPanel({ locked, onToast, onDone }: { locked: boolean; onToast: Say; onDone: () => void }) {
  const { state, run, report } = useRecover(onToast);
  return (
    <Panel title="一键恢复" note="不会动牌谱、模型和皮肤存档">
      <div className="flex flex-wrap items-center gap-2">
        <button className={`${btn.base} ${btn.primary}`} disabled={locked || state.running} onClick={() => void run().then(onDone)} data-testid="recover">
          {state.running && <Spinner />}
          {state.running ? "正在恢复…" : "一键恢复"}
        </button>
        <button className={`${btn.base} ${btn.ghost}`} disabled={state.running} onClick={report} title="把系统信息和最近的日志存成一个文件，方便群主帮忙看">
          生成诊断文件
        </button>
        <span className="text-xs leading-5 text-ink-4">打不开、连不上、皮肤不生效时先点这个。会逐项检查，能修的直接修好。</span>
      </div>
      {(state.running || state.items.length > 0) && <div className="mt-3"><RecoverList state={state} /></div>}
    </Panel>
  );
}

/** 登录页上的恢复窗口 */
export function RecoverDialog({ onClose }: { onClose: () => void }) {
  const [note, setNote] = useState("");
  const { state, run, report } = useRecover((t) => setNote(t));
  return (
    <Modal title="一键恢复" onClose={() => !state.running && onClose()} wide>
      <div className="min-h-0 overflow-y-auto p-6">
        <h2 className="text-base font-semibold text-ink">一键恢复</h2>
        <p className="mt-1 mb-4 text-sm leading-6 text-ink-3">逐项检查，能修的直接修好。不会动牌谱、模型和皮肤存档。</p>
        <RecoverList state={state} />
        {note && <p className="mt-3 text-sm text-ink-2" role="status">{note}</p>}
        <div className="mt-5 flex justify-end gap-2">
          <button className={`${btn.base} ${btn.ghost}`} disabled={state.running} onClick={onClose}>关闭</button>
          <button className={`${btn.base} ${btn.secondary}`} disabled={state.running} onClick={report}>生成诊断文件</button>
          <button className={`${btn.base} ${btn.primary}`} disabled={state.running} onClick={() => void run()}>
            {state.running && <Spinner />}
            {state.running ? "正在恢复…" : "开始恢复"}
          </button>
        </div>
      </div>
    </Modal>
  );
}

export function PlacePanel({ runtime, locked, onToast }: { runtime: RuntimeState; locked: boolean; onToast: Say }) {
  const [plan, setPlan] = useState<MovePlan | null>(null);
  const [path, setPath] = useState("");
  const [busy, setBusy] = useState("");
  const [move, setMove] = useState({ done: 0, total: 0 });
  useEffect(() => on<{ done: number; total: number }>("move", setMove), []);
  const ask = async (op: "pick" | "plan") => {
    setBusy(op);
    try {
      setPlan(await api.place(op, path));
    } catch (e) {
      onToast(String(e));
    } finally {
      setBusy("");
    }
  };
  const go = async (op: "move" | "forget") => {
    setBusy(op);
    try {
      await api.place(op, plan?.to ?? "");
    } catch (e) {
      onToast(String(e));
      setBusy("");
      setPlan(null);
    }
  };
  return (
    <Panel title="安装位置" note={runtime.free ? `这个盘还剩 ${(runtime.free / 1e9).toFixed(1)} GB` : undefined}>
      {runtime.lost && (
        <p className="mb-3 rounded-xl border-l-2 border-amber-400 bg-amber-400/8 px-3 py-2 text-[13px] leading-6 text-amber-100">
          找不到原来的位置 {runtime.lost}，现在临时用默认位置。在移动硬盘上的话，插好后重新打开软件。
          <button className="ml-2 underline underline-offset-4" disabled={!!busy} onClick={() => go("forget")}>改回默认位置</button>
        </p>
      )}
      <p className="rounded-lg bg-inset/80 px-3 py-2 font-mono text-[13px] break-all text-ink ring-1 ring-line-soft selectable" data-testid="home-path">{runtime.folder}</p>
      <div className="mt-3 flex flex-wrap gap-2">
        <button className={`${btn.base} ${btn.secondary}`} disabled={locked || !!busy} onClick={() => ask("pick")}>
          {busy === "pick" ? <Spinner /> : <IconFolder />}
          换个位置…
        </button>
        <button className={`${btn.base} ${btn.ghost}`} onClick={() => api.open(runtime.folder).catch((e) => onToast(String(e)))}>打开文件夹</button>
      </div>
      <form className="mt-2 flex gap-2" onSubmit={(e) => (e.preventDefault(), path.trim() && void ask("plan"))}>
        <input value={path} onChange={(e) => setPath(e.target.value)} placeholder="也可以直接填，例如 D:\麻将科技" aria-label="新的安装位置" spellCheck={false} className="field min-w-0 flex-1 font-mono !text-[13px]" data-testid="place-path" />
        <button className={`${btn.base} ${btn.ghost}`} disabled={locked || !!busy || !path.trim()}>使用</button>
      </form>
      <p className="mt-2 text-xs leading-5 text-ink-4">运行环境、模型、牌谱和设置都在这个文件夹里，会整个搬过去。重装系统后，选回原来的文件夹就能接着用。</p>
      {plan && (
        <Modal title="换安装位置" onClose={() => busy !== "move" && setPlan(null)}>
          <div className="p-6" data-testid="move-dialog">
            <h2 className="text-base font-semibold text-ink">{plan.adopt ? "使用这个文件夹里已有的内容" : "搬到新位置"}</h2>
            <p className="mt-3 rounded-lg bg-inset px-3 py-2 font-mono text-[13px] break-all text-ink">{plan.to}</p>
            <p className="mt-3 text-sm leading-6 text-ink-3">
              {plan.adopt ? "这里已经有一套麻将科技，会直接用它。现在这个位置的牌谱和模型不会合并过去，原样留在原处。" : `要复制 ${formatSize(plan.bytes)}，核对无误后软件自动重新打开，再清掉旧文件夹。皮肤中继会先停止。`}
              {plan.removable && " 这是移动硬盘，拔掉以后软件会找不到内容。"}
            </p>
            {busy === "move" && (
              <div className="mt-4 h-2 overflow-hidden rounded-full bg-inset" role="progressbar">
                <div className="h-full rounded-full bg-accent transition-[width]" style={{ width: `${move.total ? (move.done / move.total) * 100 : 5}%` }} />
              </div>
            )}
            <div className="mt-5 flex justify-end gap-2">
              <button className={`${btn.base} ${btn.ghost}`} disabled={busy === "move"} onClick={() => setPlan(null)}>取消</button>
              <button className={`${btn.base} ${btn.primary}`} disabled={busy === "move"} onClick={() => go("move")}>
                {busy === "move" ? <Spinner /> : null}
                {busy === "move" ? "正在搬…" : plan.adopt ? "使用并重新打开" : "搬过去并重新打开"}
              </button>
            </div>
          </div>
        </Modal>
      )}
    </Panel>
  );
}
