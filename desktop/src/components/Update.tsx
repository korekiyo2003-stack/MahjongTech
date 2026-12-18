// 软件更新：补丁由群主在管理后端发放，这里一键更新，或者分开下载和安装，也能用本机的文件。登录页也能用，版本太旧登不进去的人要靠它。
import { useEffect, useState } from "react";
import { api, on } from "../api";
import icon from "../icon.png";
import type { UpdateState } from "../types";
import { btn, formatSize } from "../ui";
import { Choice, Modal, Panel } from "./Parts";
import { Spinner } from "./Spinner";

type Say = (text: string, kind?: "error" | "info") => void;

export function useUpdate(say: Say) {
  const [state, setState] = useState<UpdateState | null>(null);
  const [doing, setDoing] = useState("");
  const [checkError, setCheckError] = useState("");
  const [wizardOpen, setWizardOpen] = useState(false);
  const [wizardError, setWizardError] = useState("");
  useEffect(() => {
    api.update("state").then(setState, () => {});
    return on<UpdateState>("update", setState);
  }, []);
  const act = async (op: "check" | "get" | "apply" | "install" | "file") => {
    setDoing(op);
    if (op === "check") setCheckError("");
    if (op === "install" || op === "apply") {
      setWizardOpen(true);
      setWizardError("");
    }
    try {
      const s = await api.update(op);
      if (!s) return;
      setState(s);
      if (op === "check") {
        setCheckError("");
        if (!s.newer) say("已经是最新版", "info");
      }
    } catch (e) {
      const msg = String(e);
      if (op === "check") setCheckError(msg);
      if (op === "install" || op === "apply") setWizardError(msg);
      say(msg);
    } finally {
      setDoing("");
    }
  };
  const closeWizard = () => {
    if (doing === "install" || doing === "apply") return;
    setWizardOpen(false);
    setWizardError("");
  };
  return { state, doing, checkError, act, wizardOpen, wizardError, closeWizard };
}

const day = (ms: number) => new Date(ms).toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" });

function Body({ state, doing, checkError, act }: ReturnType<typeof useUpdate>) {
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
          ) : checkError ? (
            <span className="ml-3 text-xs text-amber-200">暂未连上更新服务</span>
          ) : !state.latest ? (
            <span className="ml-3 text-xs text-ink-4">尚未检查更新</span>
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
          <button className={`${btn.base} ${btn.primary}`} disabled={doing === "install" || doing === "apply"} onClick={() => act("install")} data-testid="update-go">
            {(state.busy || doing === "install" || doing === "apply") && <Spinner />}
            {doing === "install" || doing === "apply"
              ? (state.busy && state.bytes ? `正在下载 ${Math.round((state.done / state.bytes) * 100)}%…` : "正在升级并重启…")
              : ready
                ? "立即安装并重启"
                : "站内一键升级"}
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

const SETUP_STEPS = [
  { key: "checking", title: "检查版本与加速线路", desc: "优先选用国内直连或海外最快镜像" },
  { key: "downloading", title: "下载新版安装包", desc: "支持断点续传与多路自动切换" },
  { key: "verifying", title: "校验完整性与数字签名", desc: "双重核验 SHA-256 与官方 ECDSA 签名" },
  { key: "installing", title: "安全停服并替换主程序", desc: "完整保留牌谱、模型、皮肤与账号设置" },
  { key: "restarting", title: "自动启动新版本", desc: "90 秒内异常自动回滚旧版，不会变砖" },
] as const;

function stepIndexOf(stage: string, ready: boolean): number {
  switch (stage) {
    case "checking":
      return 0;
    case "downloading":
      return 1;
    case "verifying":
      return 2;
    case "stopping":
    case "installing":
      return 3;
    case "restarting":
      return 4;
    default:
      return ready ? 3 : 0;
  }
}

function overallPercent(state: UpdateState | null, idx: number, dlRatio: number): number {
  const st = state?.stage || "";
  if (st === "restarting") return 100;
  if (st === "installing") return 92;
  if (st === "stopping") return 84;
  if (st === "verifying") return 76;
  if (st === "downloading") return Math.round(12 + dlRatio * 60);
  if (st === "checking") return 8;
  return idx >= 3 ? 85 : 10;
}

/** 像标准 Setup 安装程序一样的可视化全自动升级进度向导 */
export function UpdateWizard({ up }: { up: ReturnType<typeof useUpdate> }) {
  const { state, doing, act, wizardOpen, wizardError, closeWizard } = up;
  if (!wizardOpen) return null;
  const active = doing === "install" || doing === "apply";
  const failed = !active && (!!wizardError || state?.stage === "error");
  const errText = wizardError || state?.error || state?.stage_detail || "";
  const ready = !!state && state.ready === state.latest;
  const stage = state?.stage || (active ? (ready ? "installing" : "downloading") : "");
  const curIdx = stepIndexOf(stage, ready);
  const dlRatio = state?.bytes ? Math.min(1, Math.max(0, state.done / state.bytes)) : 0;
  const pct = failed ? Math.max(10, overallPercent(state, curIdx, dlRatio)) : overallPercent(state, curIdx, dlRatio);

  return (
    <Modal title="麻将科技 · 全自动升级向导" onClose={active ? () => {} : closeWizard}>
      <div className="p-6" data-testid="update-wizard">
        <div className="flex items-center gap-3.5">
          <img src={icon} alt="" draggable={false} className="size-12 rounded-[26%] shadow-md ring-1 ring-ink/10" />
          <div className="min-w-0 flex-1">
            <h2 className="text-base font-semibold text-ink">
              {failed ? "升级未完成" : stage === "restarting" ? "升级完成，正在启动新版" : "正在全自动升级麻将科技"}
            </h2>
            <p className="mt-0.5 flex items-center gap-2 text-xs text-ink-3">
              <span className="font-mono text-ink-2">v{state?.now ?? "—"}</span>
              <span>→</span>
              <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-emerald-300">v{state?.latest ?? "新版"}</span>
              {state?.bytes ? <span className="text-ink-4">· {formatSize(state.bytes)}</span> : null}
            </p>
          </div>
          <span className="font-mono text-lg font-semibold text-accent">{pct}%</span>
        </div>

        {/* Setup 风格主进度条 */}
        <div className="mt-4">
          <div className="h-2.5 w-full overflow-hidden rounded-full bg-inset ring-1 ring-line-soft" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
            <div
              className={`h-full rounded-full transition-[width] duration-300 ${failed ? "bg-amber-400" : stage === "restarting" ? "bg-emerald-400" : "bg-gradient-to-r from-accent to-emerald-400"}`}
              style={{ width: `${pct}%` }}
            />
          </div>
          <div className="mt-1.5 flex items-center justify-between text-xs text-ink-3">
            <span className="truncate">{failed ? "请查看下方提示" : state?.stage_detail || "正在准备升级环境…"}</span>
            {stage === "downloading" && state?.bytes ? (
              <span className="shrink-0 font-mono text-ink-2">
                {formatSize(state.done)} / {formatSize(state.bytes)}
              </span>
            ) : null}
          </div>
        </div>

        {/* 5 步 Setup 清单 */}
        <ol className="mt-4 space-y-2 rounded-xl bg-inset/70 p-3.5 ring-1 ring-line-soft">
          {SETUP_STEPS.map((s, i) => {
            const done = !failed && (stage === "restarting" ? i <= 4 : i < curIdx);
            const current = !failed && i === curIdx && stage !== "restarting";
            const isFailStep = failed && i === curIdx;
            return (
              <li key={s.key} className="flex items-start gap-2.5 text-[13px]">
                <span className="mt-0.5 flex size-4 shrink-0 items-center justify-center">
                  {done ? (
                    <span className="flex size-4 items-center justify-center rounded-full bg-emerald-500/20 text-[11px] font-bold text-emerald-300">✓</span>
                  ) : isFailStep ? (
                    <span className="flex size-4 items-center justify-center rounded-full bg-amber-500/20 text-[11px] font-bold text-amber-300">!</span>
                  ) : current ? (
                    <Spinner />
                  ) : (
                    <span className="size-2 rounded-full bg-line" />
                  )}
                </span>
                <span className="min-w-0 flex-1">
                  <span className={`block font-medium ${done ? "text-emerald-200" : current ? "text-ink" : isFailStep ? "text-amber-200" : "text-ink-4"}`}>
                    {s.title}
                  </span>
                  <span className="block text-[11.5px] leading-4 text-ink-4">{s.desc}</span>
                </span>
              </li>
            );
          })}
        </ol>

        {failed && (
          <div className="mt-4 rounded-xl border border-amber-400/30 bg-amber-400/10 px-3.5 py-2.5 text-xs leading-5 text-amber-100" role="alert">
            {errText || "升级过程遇到网络或写入异常，旧版本未受影响。"}
          </div>
        )}

        <div className="mt-5 flex items-center justify-between gap-2">
          <span className="text-[11.5px] text-ink-4">
            {failed ? "旧版程序和本地数据完好无损" : "全自动安装中，完成后将自动重启打开新版…"}
          </span>
          {failed && (
            <div className="flex gap-2">
              <button className={`${btn.base} ${btn.ghost}`} onClick={closeWizard}>
                关闭
              </button>
              <button className={`${btn.base} ${btn.primary}`} onClick={() => void act("install")}>
                重新升级
              </button>
            </div>
          )}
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
    <>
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
      <UpdateWizard up={up} />
    </>
  );
}
