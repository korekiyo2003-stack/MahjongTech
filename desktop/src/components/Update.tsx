// 软件更新：补丁由群主在管理后端发放，这里一键更新，或者分开下载和安装，也能用本机的文件。登录页也能用，版本太旧登不进去的人要靠它。
import { useEffect, useState } from "react";
import { api, on } from "../api";
import type { UpdateState } from "../types";
import { btn, formatSize } from "../ui";
import { Choice, Modal, Panel } from "./Parts";
import { Spinner } from "./Spinner";

type Say = (text: string, kind?: "error" | "info") => void;

export function useUpdate(say: Say) {
  const [state, setState] = useState<UpdateState | null>(null);
  const [doing, setDoing] = useState("");
  useEffect(() => {
    api.update("state").then(setState, () => {});
    return on<UpdateState>("update", setState);
  }, []);
  const act = async (op: "check" | "get" | "apply" | "install" | "file") => {
    setDoing(op);
    try {
      const s = await api.update(op);
      if (!s) return;
      setState(s);
      if (op === "check" && !s.newer) say("已经是最新版", "info");
    } catch (e) {
      say(String(e));
    } finally {
      setDoing("");
    }
  };
  return { state, doing, act };
}

const day = (ms: number) => new Date(ms).toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" });

function Body({ state, doing, act }: ReturnType<typeof useUpdate>) {
  if (!state) return <p className="text-sm text-ink-4">正在读取…</p>;
  const ready = state.ready === state.latest;
  const locked = state.busy || !!doing;
  const past = state.history.filter((h) => h.version !== state.latest || !state.newer);
  return (
    <div data-testid="update">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <p className="text-sm text-ink-2">
          现在 <span className="font-mono text-ink">{state.now}</span>
          {state.newer ? (
            <>
              <span className="mx-2 text-ink-4">→</span>新版 <span className="font-mono text-emerald-300">{state.latest}</span>
              <span className="ml-2 text-xs text-ink-4">{ready ? "已经下载好" : state.bytes ? formatSize(state.bytes) : ""}</span>
            </>
          ) : (
            <span className="ml-3 text-xs text-ink-4">已经是最新版</span>
          )}
        </p>
        <button className={`${btn.base} ${state.newer ? btn.ghost : btn.secondary} ml-auto`} disabled={locked} onClick={() => act("check")}>
          {doing === "check" && <Spinner />}
          检查更新
        </button>
      </div>
      {state.newer && state.notes && <p className="selectable mt-3 max-h-40 overflow-y-auto rounded-xl bg-inset/80 px-3 py-2 text-[13px] leading-6 whitespace-pre-wrap text-ink-2 ring-1 ring-line-soft">{state.notes}</p>}
      {state.newer && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <button className={`${btn.base} ${btn.primary}`} disabled={locked} onClick={() => act("install")} data-testid="update-go">
            {(state.busy || doing === "install" || doing === "apply") && <Spinner />}
            {state.busy ? "正在下载…" : doing === "install" || doing === "apply" ? "正在安装…" : "一键更新"}
          </button>
          <button className={`${btn.base} ${btn.secondary}`} disabled={locked} onClick={() => act(ready ? "apply" : "get")} data-testid="update-step">
            {ready ? "安装并重启" : "只下载，先不装"}
          </button>
          {state.relay && <span className="text-xs leading-5 text-amber-200">皮肤中继开着，更新会先停掉它，正在打的对局会断开重连一次</span>}
        </div>
      )}
      {state.busy && state.bytes ? (
        <div className="mt-3 flex items-center gap-3 text-xs text-ink-4">
          <div className="h-2 flex-1 overflow-hidden rounded-full bg-inset" role="progressbar" aria-valuenow={Math.round((state.done / state.bytes) * 100)}>
            <div className="h-full rounded-full bg-accent transition-[width]" style={{ width: `${(state.done / state.bytes) * 100}%` }} />
          </div>
          <span className="font-mono">{Math.round((state.done / state.bytes) * 100)}%</span>
        </div>
      ) : null}
      {state.error && !state.busy && <p className="mt-3 text-[13px] text-amber-200">上次更新没有成功：{state.error}</p>}
      {state.failed && state.failed === state.latest && state.newer && <p className="mt-3 text-[13px] leading-6 text-amber-200">{state.failed} 上次换上后没能打开，已经换回现在的版本。可以再试一次，或者告诉群主。</p>}
      {past.length > 0 && (
        <details className="mt-3 text-[13px]">
          <summary className="cursor-pointer text-ink-3 hover:text-ink">更新记录</summary>
          <ul className="mt-2 max-h-44 space-y-2 overflow-y-auto pr-2">
            {past.map((h) => (
              <li key={h.version} className="grid grid-cols-[4.5rem_1fr] gap-2 leading-6">
                <span className="font-mono text-ink-2">{h.version}<span className="block font-sans text-[11px] leading-4 text-ink-4">{day(h.at)}</span></span>
                <span className="selectable whitespace-pre-wrap text-ink-3">{h.notes || "没有写更新说明"}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
      <p className="mt-3 text-xs leading-5 text-ink-4">
        连不上更新服务时，向群主要补丁文件，再
        <button className="mx-1 text-ink-2 underline underline-offset-4 hover:text-ink" disabled={locked} onClick={() => act("file")}>
          选本机的文件安装
        </button>
        。更新不影响牌谱、模型和设置。
      </p>
    </div>
  );
}

export function UpdatePanel({ auto, onAuto, up }: { auto: boolean; onAuto: (v: boolean) => void; up: ReturnType<typeof useUpdate> }) {
  return (
    <Panel title="软件更新">
      <div className="-mx-1 mb-3">
        <Choice
          name="update"
          value={auto ? "auto" : "manual"}
          onChange={(v) => onAuto(v === "auto")}
          options={[
            ["auto", "自动更新", "有补丁就在后台下载好，下次打开软件时自动装上"],
            ["manual", "手动更新", "有补丁只提醒，什么时候下载、安装由你点"],
          ]}
        />
      </div>
      <Body {...up} />
    </Panel>
  );
}

const SKIP = "mahjong.update.skip";
/** 手动更新的人看到的提醒。中继开着时不弹，免得打断对局；同一版只提醒一次。 */
export function UpdatePrompt({ auto, up }: { auto: boolean; up: ReturnType<typeof useUpdate> }) {
  const { state } = up;
  const [closed, setClosed] = useState("");
  const version = state?.newer ? state.latest : "";
  if (!state || auto || !version || state.relay || closed === version || localStorage.getItem(SKIP) === version) return null;
  return (
    <Modal title="有新版" onClose={() => setClosed(version)}>
      <div className="p-6" data-testid="update-prompt">
        <h2 className="mb-4 text-base font-semibold text-ink">有新版 {version}</h2>
        <Body {...up} />
        <div className="mt-5 flex justify-end gap-2">
          <button className={`${btn.base} ${btn.ghost}`} onClick={() => { localStorage.setItem(SKIP, version); setClosed(version); }}>这一版不再提醒</button>
          <button className={`${btn.base} ${btn.secondary}`} onClick={() => setClosed(version)}>稍后</button>
        </div>
      </div>
    </Modal>
  );
}

/** 登录页上的更新窗口 */
export function UpdateDialog({ onClose }: { onClose: () => void }) {
  const [note, setNote] = useState("");
  const up = useUpdate((t) => setNote(t));
  return (
    <Modal title="软件更新" onClose={onClose}>
      <div className="p-6">
        <h2 className="mb-4 text-base font-semibold text-ink">软件更新</h2>
        <Body {...up} />
        {note && <p className="mt-3 text-sm text-ink-2" role="status">{note}</p>}
        <div className="mt-5 flex justify-end">
          <button className={`${btn.base} ${btn.ghost}`} onClick={onClose}>关闭</button>
        </div>
      </div>
    </Modal>
  );
}
