// 登录：只输 QQ 号。名单由群主在管理页添加、停用和删除。
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { App } from "./App";
import { api, type RouteInfo, type Session } from "./api";
import { Backdrop } from "./components/Backdrop";
import { RecoverDialog } from "./components/Recovery";
import { SteamClients } from "./components/SteamClients";
import { OfficialLinks } from "./components/GameServers";
import { FirstSetup } from "./components/FirstSetup";
import { UpdateDialog } from "./components/Update";
import { Spinner } from "./components/Spinner";
import icon from "./icon.png";
import { btn } from "./ui";

const closed: Session = { state: "out", reason: "", qq: "", beat: 0, left: 0 };
/** 断线后每 15 秒重连一次 */
const RETRY = 15;
const WHY: Record<string, string> = {
  unknown: "这个 QQ 号尚未开通。如果已在群里 @机器人 提交申请，请耐心等待群主审核通过后再登录（无需重复申请或重装）；还未申请请进群发 QQ 号。",
  disabled: "这个 QQ 号已被停用，请联系群主。",
  locked: "尝试次数过多，请 10 分钟后再试。",
  devices: "这个 QQ 号用过的电脑已经到上限，这台没有放行。请联系群主清空设备记录。",
  outdated: "这个版本太旧了，请点击「检查更新」升级后登录。",
  input: "请输入正确的 QQ 号，5 到 12 位纯数字。",
  offline: "网络连接异常：连不上登录服务器。请在下方切换「国内一 / 备用二 / 海外」线路后重试，无需重新申请。",
  tls: "安全连接失败：请检查电脑系统日期和时间是否准确，或切换下方连接线路后重试。",
  service: "登录服务暂时不可用，请切换下方线路稍后再试；若仍无法连接请联系群主。",
};
const why = (reason: string) => WHY[reason] ?? WHY.service;

export const GROUP = "592911491";
export function Mark({ className = "size-8" }: { className?: string }) {
  return <img src={icon} alt="" draggable={false} className={`${className} rounded-[26%]`} />;
}
/** 入群办法：群号能复制，进群后 @机器人 发 QQ 号申请 */
export function JoinGroup({ className = "" }: { className?: string }) {
  const [done, setDone] = useState(false);
  const copy = () => void navigator.clipboard.writeText(GROUP).then(() => { setDone(true); setTimeout(() => setDone(false), 2500); }, () => {});
  return (
    <div className={`flex items-center gap-3 rounded-xl bg-accent/10 px-3.5 py-2.5 text-left ring-1 ring-accent/25 ${className}`} data-testid="join-group">
      <p className="min-w-0 flex-1 text-xs leading-5 text-ink-3">
        <span className="selectable block text-sm font-medium text-ink">QQ 群 {GROUP}</span>
        @群主养的猪，发 QQ 号申请
      </p>
      <button type="button" className={`${btn.base} ${btn.secondary} shrink-0 !px-3 !py-1.5 !text-xs`} onClick={copy}>{done ? "已复制" : "复制群号"}</button>
    </div>
  );
}

export function Login() {
  const [setup, setSetup] = useState(false);
  const [fix, setFix] = useState(false);
  const [renew, setRenew] = useState(false);
  const [view, setView] = useState<Session>(closed);
  const [busy, setBusy] = useState(true);
  const [qq, setQq] = useState("");
  const [contact, setContact] = useState("");
  const [route, setRoute] = useState<RouteInfo | null>(null);
  const turn = useRef(0);
  const checked = useRef(0);
  const field = useRef<HTMLInputElement>(null);

  const send = useCallback(async (op: "enter" | "resume" | "beat" | "leave", number = "") => {
    const id = ++turn.current;
    checked.current = Date.now();
    setBusy(true);
    let next: Session;
    try {
      next = await api.login(op, number);
    } catch {
      next = { ...closed, reason: "service", qq: number };
    }
    if (id !== turn.current) return;
    setView(next);
    if (next.state === "out" && next.qq) setQq(next.qq);
    setBusy(false);
  }, []);

  // 打开软件时用上次的 QQ 号自动登录。
  useEffect(() => {
    const first = setTimeout(() => void send("resume"), 0);
    return () => clearTimeout(first);
  }, [send]);

  // 登录后定时续期；电脑睡眠醒来、切回窗口或网络恢复时马上补一次。
  useEffect(() => {
    if (view.state === "out") return;
    const pause = view.state === "wait" || view.reason ? RETRY : view.beat;
    const next = setTimeout(() => void send("beat"), pause * 1000);
    const lapse = view.state === "in" ? setTimeout(() => setView((v) => ({ ...v, state: "wait", reason: v.reason || "offline" })), view.left * 1000) : undefined;
    const wake = () => {
      if (!document.hidden && Date.now() - checked.current > pause * 1000) void send("beat");
    };
    const online = () => {
      if (view.reason || view.state === "wait") void send("beat");
    };
    document.addEventListener("visibilitychange", wake);
    window.addEventListener("focus", wake);
    window.addEventListener("online", online);
    return () => {
      clearTimeout(next);
      clearTimeout(lapse);
      document.removeEventListener("visibilitychange", wake);
      window.removeEventListener("focus", wake);
      window.removeEventListener("online", online);
    };
  }, [view, send]);

  useEffect(() => {
    if (view.state === "out" && !busy) field.current?.focus();
  }, [view.state, busy]);
  useEffect(() => {
    if (view.reason === "outdated") setRenew(true);
  }, [view]);
  // 没开通的人要知道找谁：联系方式由群主在管理页填。同时读取当前连接线路。
  useEffect(() => {
    if (view.state !== "out") return;
    api.route().then(setRoute, () => {});
    const show = (r: Awaited<ReturnType<typeof api.board>>) => setContact(r.board?.settings.contact || r.board?.settings.group || "");
    api.board(false).then(show, () => {});
    api.board(true).then(show, () => {});
  }, [view.state]);

  const switchRoute = async (mode: RouteInfo["mode"]) => {
    try {
      const next = await api.route(mode);
      setRoute(next);
      api.board(true).then((r) => setContact(r.board?.settings.contact || r.board?.settings.group || ""), () => {});
    } catch {}
  };

  if (view.state !== "out") {
    const waiting = view.state === "wait";
    // 断线时只盖住界面，不卸载，重新连上后没保存的内容还在。
    return (
      <>
        <div inert={waiting}>
          <App qq={view.qq} online={!view.reason} onLogout={() => void send("leave")} />
        </div>
        {waiting && (
          <div className="fade-in fixed inset-0 z-[60] grid place-items-center bg-black/65 p-4 backdrop-blur-sm">
            <div role="alertdialog" aria-label="连接已断开" className="card-edge w-[28rem] max-w-full rounded-2xl p-6">
              <h2 className="text-base font-semibold text-ink">连接已断开，正在自动重连</h2>
              <p className="mt-2 text-sm leading-6 text-ink-3">{why(view.reason || "offline")}</p>
              <div className="mt-5 flex justify-end gap-2">
                <button className={`${btn.base} ${btn.ghost}`} onClick={() => void send("leave")}>
                  退出登录
                </button>
                <button className={`${btn.base} ${btn.primary}`} autoFocus disabled={busy} onClick={() => void send("beat")}>
                  {busy ? "正在连接…" : "立即重试"}
                </button>
              </div>
            </div>
          </div>
        )}
      </>
    );
  }

  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!busy && !setup) void send("enter", qq);
  };
  return (
    <main className="grid min-h-screen place-items-center p-6" data-testid="login">
      <Backdrop />
      <div data-tauri-drag-region className="fixed inset-x-0 top-0 z-10 flex h-9 items-center pl-4 text-xs text-ink-4">
        <span className="pointer-events-none">Q群{GROUP}</span>
      </div>
      <section className="card-edge rise w-[25rem] max-w-full rounded-2xl px-8 pt-8 pb-7">
        <div className="flex flex-col items-center text-center">
          <Mark className="size-24 shadow-[0_18px_44px_-14px_var(--color-accent)] ring-1 ring-ink/10" />
          <div className="mt-4">
            <h1 className="text-xl leading-7 font-semibold text-ink">麻将科技</h1>
            <button type="button" data-testid="first-setup" disabled={busy} onClick={() => setSetup(true)}
              className="mt-2 rounded-lg bg-accent/15 px-3 py-1.5 text-sm font-medium text-ink hover:bg-accent/25">
              首次使用 · 检查并安装环境
            </button>
          </div>
        </div>
        <form onSubmit={submit} autoComplete="off" noValidate className="mt-6">
          <label className="block text-sm text-ink-2">
            QQ 号
            <input
              ref={field}
              name="qq"
              value={qq}
              disabled={busy}
              inputMode="numeric"
              maxLength={12}
              onChange={(e) => setQq(e.currentTarget.value.normalize("NFKC").replace(/\D/g, ""))}
              spellCheck={false}
              autoComplete="off"
              className="field mt-2 w-full !py-2.5 font-mono !text-base"
            />
          </label>
          {view.reason && !busy && (
            <p className="mt-3 rounded-lg border-l-2 border-amber-400 bg-amber-400/8 px-3 py-2 text-[13px] leading-5 text-amber-100" role="alert">
              {why(view.reason)}
            </p>
          )}
          <button className={`${btn.base} ${btn.primary} mt-5 w-full !py-2.5`} type="submit" disabled={busy || !qq}>
            {busy ? (
              <>
                <Spinner />
                正在登录…
              </>
            ) : (
              "登录"
            )}
          </button>
        </form>
        <JoinGroup className="mt-5" />
        <div className="mt-4 rounded-xl bg-inset/70 px-3 py-2 ring-1 ring-line-soft" data-testid="login-route">
          <div className="flex items-center justify-between text-[11.5px] text-ink-3">
            <span>软件登录线路</span>
            <span className="text-ink-4">{route?.active_label || (route?.region === "cn" ? "已识别：国内优先" : "自动择优")}</span>
          </div>
          <div className="mt-1.5 grid grid-cols-4 gap-1">
            {(
              [
                ["auto", "自动"],
                ["cn_a", "国内一"],
                ["cn_b", "备用二"],
                ["overseas", "海外"],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                disabled={busy}
                onClick={() => void switchRoute(k)}
                className={`rounded-lg py-1 text-xs transition-colors ${
                  (route?.mode ?? "auto") === k
                    ? "bg-accent/25 font-medium text-ink ring-1 ring-accent/50"
                    : "text-ink-3 hover:bg-raised/70 hover:text-ink"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        <div className="mt-3 px-1" data-testid="login-servers"><SteamClients compact /><details className="mt-2"><summary className="text-xs text-ink-2 cursor-pointer">网页版入口</summary><OfficialLinks /></details></div>
        {contact && contact !== GROUP && <p className="selectable mt-3 text-center text-xs leading-5 text-ink-3">联系：{contact}</p>}
        <div className="mt-3 flex justify-center gap-2 text-xs text-ink-3">
          <button type="button" className="rounded-md px-2 py-1 underline-offset-4 hover:text-ink hover:underline" onClick={() => setFix(true)}>
            一键恢复
          </button>
          <button type="button" className="rounded-md px-2 py-1 underline-offset-4 hover:text-ink hover:underline" onClick={() => setRenew(true)}>
            检查更新
          </button>
        </div>
      </section>
      {renew && <UpdateDialog onClose={() => setRenew(false)} />}
      {fix && <RecoverDialog onClose={() => setFix(false)} />}
      {setup && <FirstSetup onClose={() => setSetup(false)} />}
    </main>
  );
}
