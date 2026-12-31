// 环境管理中心：环境总览、当前版本环境说明小公告、L0~L4 逐项红绿检测、单项/一键下载部署、自修复、桌面设置恢复与全绿启动验证。
import { useCallback, useEffect, useRef, useState } from "react";
import { api, on } from "../api";
import type { EnvCenterItem, EnvCenterScan, RuntimeState } from "../types";
import { btn, formatSize, formatTime } from "../ui";
import { IconCheck, IconFolder, IconPlay, IconRefresh, IconX } from "./Icons";
import { Spinner } from "./Spinner";

type Say = (text: string, kind?: "error" | "info") => void;

function StatusMark({ status }: { status: EnvCenterItem["status"] }) {
  if (status === "working") {
    return (
      <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-accent/15 text-accent-soft ring-1 ring-accent/40" title="进行中">
        <Spinner />
      </span>
    );
  }
  if (status === "ok") {
    return (
      <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-emerald-500/18 text-emerald-300 ring-1 ring-emerald-400/40" title="已通过检测">
        <IconCheck className="size-3.5" />
      </span>
    );
  }
  if (status === "error") {
    return (
      <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-red-500/18 text-red-300 ring-1 ring-red-400/45" title="缺失、损坏或不兼容">
        <IconX className="size-3.5" />
      </span>
    );
  }
  if (status === "warn") {
    return (
      <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-amber-500/18 font-mono text-xs font-bold text-amber-300 ring-1 ring-amber-400/45" title="存在警告或可选组件未安装">
        !
      </span>
    );
  }
  return (
    <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-raised font-mono text-xs text-ink-4 ring-1 ring-line" title="当前模式无需安装">
      —
    </span>
  );
}

const BADGE_META: Record<EnvCenterItem["status"], { label: string; cls: string }> = {
  ok: { label: "通过", cls: "bg-emerald-500/15 text-emerald-300 ring-emerald-400/30" },
  error: { label: "异常", cls: "bg-red-500/15 text-red-300 ring-red-400/35" },
  warn: { label: "警告", cls: "bg-amber-500/15 text-amber-200 ring-amber-400/35" },
  skip: { label: "未检测", cls: "bg-raised text-ink-4 ring-line" },
  working: { label: "处理中", cls: "bg-accent/15 text-accent-soft ring-accent/35" },
};

export function EnvCenter({
  runtime,
  locked,
  onCert,
  onModels,
  onGame,
  onSync,
  onToast,
}: {
  runtime: RuntimeState;
  locked: boolean;
  onCert: () => void;
  onModels: () => void;
  onGame: () => void;
  onSync: () => void;
  onToast: Say;
}) {
  const [scan, setScan] = useState<EnvCenterScan | null>(null);
  const [busy, setBusy] = useState("");
  const [repairError,setRepairError] = useState("");
  const [hud, setHud] = useState<EnvCenterScan["hud_state"] | null>(null);
  const [filter, setFilter] = useState<"all" | "error" | "base" | "ai" | "service">("all");
  const [noticeOpen, setNoticeOpen] = useState(true);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [launchFeedback, setLaunchFeedback] = useState<{ ok: boolean; message: string } | null>(null);
  const latestScanId = useRef(0);
  // A delayed quick scan must never release a newer scan's busy state.
  const requestId = useRef(0);
  const deepPending = useRef(false);
  const deepScanStatus = useRef<string | undefined>(undefined);
  const performingAction = useRef(false);

  const acceptScan = useCallback((next: EnvCenterScan) => {
    // P1-02: 按单调递增 scan_id 接收最新批次，旧任务迟到绝不覆盖新结果
    if (next.scan_id < latestScanId.current) return false;
    latestScanId.current = next.scan_id;
    deepScanStatus.current = next.deep ? next.summary.runtime_states?.join(",") : undefined;
    setScan(next);
    setHud(next.hud_state);
    return true;
  }, []);

  const doScan = useCallback(
    async (deep = false, showToast = false) => {
      if (deepPending.current) return;
      const request = ++requestId.current;
      deepPending.current = deep;
      setBusy(deep ? "deep_scan" : "scan");
      try {
        const res = await api.envCenterScan(deep);
        if (request !== requestId.current || !acceptScan(res)) return;
        if (showToast) {
          onSync();
          const { error_count, required_ok, required_total } = res.summary;
          if (res.summary.python_diagnosis) {
            onToast(res.summary.python_diagnosis.message, "error");
          } else if (res.summary.ready_to_launch && error_count === 0 && required_ok === required_total) {
            onToast(`检测完成（用时 ${res.elapsed_ms} ms）：${required_ok}/${required_total} 项必装环境全部绿色通过`, "info");
          } else {
            const pending = res.items.filter((item) => item.required && item.status !== "ok");
            onToast(pending.length ? `仍需处理 ${pending.map((item) => item.name).join("、")}，请查看各项详情` : "检测尚未全部通过，请查看逐项结果", "error");
          }
        }
      } catch (e) {
        if (request === requestId.current) onToast(String(e));
      } finally {
        if (request === requestId.current) {
          deepPending.current = false;
          setBusy("");
        }
      }
    },
    [acceptScan, onToast, onSync],
  );

  const runtimeStatus = runtime.parts.map((part) => part.state).join(",");
  useEffect(() => {
    // Updating the top-level runtime state after a deep scan must not erase
    // its import diagnostics by immediately launching a shallow scan.
    if (!runtime.running && !performingAction.current && deepScanStatus.current !== runtimeStatus) {
      void doScan(false, false);
    }
    return on<EnvCenterScan>("env-center", acceptScan);
  }, [doScan, acceptScan, runtime.running, runtimeStatus]);

  useEffect(() => on<EnvCenterScan["hud_state"]>("hud-state", setHud), []);

  const runAction = async (op: string, target?: string, okMsg?: string) => {
    if (performingAction.current || deepPending.current) return;
    ++requestId.current;
    performingAction.current = true;
    setRepairError("");
    setBusy(`${op}:${target ?? ""}`);
    setLaunchFeedback(null);
    try {
      const res = await api.envCenterAction(op, target);
      if (res && typeof (res as EnvCenterScan).scan_id === "number") {
        if (!acceptScan(res)) return;
        onSync();
        const single = (op === "install_one" || op === "reinstall_one") && target !== "uncert";
        const item = res.items.find((entry) => entry.id === target);
        if ((op === "install_missing" || op === "repair_all") && res.summary.python_diagnosis) {
          onToast(res.summary.python_diagnosis.message, "error");
        } else if ((op === "install_missing" || op === "repair_all") && !res.summary.ready_to_launch) {
          const missing = res.items.filter((item) => item.required && item.status !== "ok");
          onToast(missing.length ? `仍需处理 ${missing.map((item) => item.name).join("、")}，请查看各项详情` : "请重新检测后再启动", "error");
        } else if (single && item?.status !== "ok") {
          onToast(item?.detail || "尚未确认该组件可用，请重新检测", "error");
          if (target === "game") onGame();
        } else if (okMsg) {
          onToast(okMsg, "info");
        }
      } else {
        const anyRes = res as unknown as { path?: string };
        if (anyRes?.path) onToast(`诊断报告已导出（已脱敏）：${anyRes.path}`, "info");
      }
    } catch (e) {
      setRepairError(String(e));
      onToast(String(e),"error");
      if (target === "game") onGame();
      else await doScan(false, false);
    } finally {
      performingAction.current = false;
      setBusy("");
    }
  };

  const handleItemAction = (item: EnvCenterItem) => {
    if (item.action === "install_cert") return onCert();
    if (item.action === "uncert") return void runAction("install_one", "uncert", "已移除本机证书并停止中继");
    if (item.action === "open_models") return onModels();
    if (item.action === "fix_game") {
      return void runAction("install_one", "game", "已自动定位雀魂客户端");
    }
    if (item.action === "fix_port") return void runAction("install_one", "ports", "已自动切换到空闲端口");
    if (item.action === "install_python") return void runAction("install_one", "python", "Python 3.12.10 沙盒已安装并校验通过");
    if (item.action === "reinstall_python") return void runAction("reinstall_one", "python", "Python 3.12.10 沙盒已重新部署");
    if (item.action === "install_relay") return void runAction("install_one", "relay", "皮肤中继组件已安装通过");
    if (item.action === "reinstall_relay") return void runAction("reinstall_one", "relay", "皮肤中继组件已重装通过");
    if (item.action === "install_review") return void runAction("install_one", "review", "复盘与推理引擎已安装通过");
    if (item.action === "reinstall_review") return void runAction("reinstall_one", "review", "复盘与推理引擎已重装通过");
    if (item.action === "install_hud") return void runAction("install_one", "hud", "实时悬浮窗后端组件已安装通过");
    if (item.action === "reinstall_hud") return void runAction("reinstall_one", "hud", "实时悬浮窗后端组件已重装通过");
    if (item.action === "install_scripts") return void runAction("install_one", "scripts", "核心脚本与悬浮窗页面已重新解包");
    void doScan(true, true);
  };

  const handleNoticeAction = (act: string) => {
    if (act === "install_python") return void runAction("install_one", "python", "Python 3.12.10 已部署");
    if (act === "install_relay") return void runAction("install_one", "relay", "皮肤中继依赖已部署");
    if (act === "install_review") return void runAction("install_one", "review", "ONNX Runtime + NumPy 已部署");
    if (act === "install_hud") return void runAction("install_one", "hud", "FastAPI + Uvicorn + RiichiEnv 已部署");
    if (act === "install_cert") return onCert();
    if (act === "open_models") return onModels();
    if (act === "check_all") return void doScan(true, true);
  };

  const handleLaunchVerify = async () => {
    if (performingAction.current || deepPending.current) return;
    ++requestId.current;
    performingAction.current = true;
    setRepairError("");
    setBusy("launch");
    setLaunchFeedback(null);
    try {
      const res = await api.envCenterLaunch();
      if (res.scan) acceptScan(res.scan);
      onSync();
      setLaunchFeedback({ ok: res.ok, message: res.message });
      onToast(res.message, res.ok ? "info" : "error");
    } catch (e) {
      const msg = String(e);
      setLaunchFeedback({ ok: false, message: msg });
      onToast(msg);
    } finally {
      performingAction.current = false;
      setBusy("");
    }
  };

  const working = locked || runtime.running || !!busy;
  const pct = runtime.total ? Math.min(100, (runtime.done / runtime.total) * 100) : 0;
  const summary = scan?.summary;
  const diagnosis = summary?.python_diagnosis;
  const items = scan?.items ?? [];
  const mode = hud?.estop ? "已紧急停止"
    : hud?.execution_mode === "real" ? "实际执行模式（可自动操作）"
    : hud?.execution_mode === "simulation" ? "模拟模式（仅提示）"
    : "操作模式未确认";
  const runtimeMissing = items.some((it) => ["python", "relay", "review", "hud", "scripts"].includes(it.id) && it.status === "error");
  const shownItems = items.filter((it) => {
    if (filter === "all") return true;
    if (filter === "error") return it.status === "error" || it.status === "warn";
    if (filter === "service") return it.category === "service" || it.category === "hud";
    return it.category === filter;
  });

  return (
    <div className="flex flex-col gap-5" data-testid="env-center">
      {/* 1. 环境总览与全局操作栏 */}
      <section className="card-edge rounded-2xl p-5">
        <div className="flex flex-wrap items-start gap-4">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2.5">
              <h3 className="text-base font-semibold text-ink">环境管理中心</h3>
              {summary && (
                <span
                  className={`rounded-full px-2.5 py-0.5 text-xs font-medium ring-1 ${
                    summary.ready_to_launch
                      ? "bg-emerald-500/15 text-emerald-300 ring-emerald-400/35"
                      : "bg-red-500/15 text-red-300 ring-red-400/35"
                  }`}
                >
                  {summary.ready_to_launch
                    ? `全部必装通过 (${summary.required_ok}/${summary.required_total}) · 可以启动`
                    : `必装通过 ${summary.required_ok}/${summary.required_total} · ${summary.error_count ? summary.error_count + " 项异常" : "仍有待确认项"}`}
                </span>
              )}
              {summary && (
                <span className={`rounded-full bg-inset px-2.5 py-0.5 text-[11.5px] ring-1 ring-line-soft ${hud?.execution_mode === "real" && !hud.estop ? "text-amber-300" : "text-ink-3"}`}>
                  {mode}
                </span>
              )}
            </div>
            <p className="mt-1.5 text-xs leading-5 text-ink-3">
              {scan
                ? `当前软件 v${scan.app_version} · 最近检测 ${formatTime(scan.checked_ms)}（耗时 ${scan.elapsed_ms} ms） · 悬浮窗端口 ${summary?.hud_port} · 中继端口 ${summary?.relay_port}`
                : "正在检测本机运行环境、版本兼容性与服务状态…"}
            </p>
            {summary?.external_python && (
              <p className="mt-1 text-xs text-emerald-300">已复用本机 Python 3.12 x64，所需依赖已通过验证。</p>
            )}
            {summary && summary.download_bytes > 0 && (
              <p className="mt-1 text-xs text-ink-2">
                如选择独立沙盒，需下载 {formatSize(summary.download_bytes)}，安装至少需要 {Math.ceil(summary.install_bytes / 1048576)} MiB 可用空间。
              </p>
            )}
            {diagnosis && !runtime.running && (
              <div className="mt-2 rounded-lg border-l-2 border-red-400 bg-red-400/10 px-3 py-2 text-xs leading-5 text-red-200" data-testid="python-diagnosis">
                <p>{diagnosis.message}请点「一键维修异常环境」，自动修复独立环境，无需修改系统 Python 或 PATH。</p>
                {diagnosis.missing.length > 0 && (
                  <details className="mt-1" open={diagnosis.missing.length <= 4}>
                    <summary className="cursor-pointer">查看 {diagnosis.missing.length} 项缺失或版本不匹配的依赖</summary>
                    <ul className="selectable mt-1 max-h-44 list-disc overflow-y-auto break-all pl-5 font-mono">
                      {diagnosis.missing.map((spec) => <li key={spec}>{spec}</li>)}
                    </ul>
                  </details>
                )}
              </div>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {runtime.running ? (
              <button className={`${btn.base} ${btn.secondary}`} onClick={() => api.environment("stop").catch(() => {})}>
                取消下载
              </button>
            ) : (
              <>
                <button className={`${btn.base} ${btn.secondary}`} disabled={working} onClick={() => void doScan(true, true)}>
                  {busy === "deep_scan" || busy === "scan" ? <Spinner /> : <IconRefresh />}
                  一键检测全部环境
                </button>
                {runtimeMissing && (
                  <button
                    className={`${btn.base} ${btn.primary}`}
                    disabled={working}
                    onClick={() => void runAction("install_missing", undefined, "运行环境已通过检测")}
                  >
                    {busy.startsWith("install_missing") && <Spinner />}
                    {summary?.download_bytes ? "一键下载安装缺失环境" : "补齐运行环境"}
                  </button>
                )}
                <button
                  className={`${btn.base} ${btn.secondary}`}
                  disabled={working}
                  onClick={() => void runAction("repair_all", undefined, "必需环境复检通过，请检查下方可选项")}
                >
                  {busy.startsWith("repair_all") && <Spinner />}
                  一键维修异常环境
                </button>
                {repairError && <div role="alert" className="basis-full whitespace-pre-wrap break-words text-sm text-red-400">{repairError}<button className={btn.base} disabled={working} onClick={()=>void runAction("repair_all",undefined,"已重新检测")}>重试修复</button></div>}
                <button
                  className={`${btn.base} ${summary?.ready_to_launch ? "bg-emerald-500/85 text-white hover:bg-emerald-500 shadow-[0_8px_24px_-8px_rgba(16,185,129,0.7)]" : btn.secondary}`}
                  disabled={working}
                  onClick={() => void handleLaunchVerify()}
                  data-testid="env-launch-verify"
                >
                  {busy === "launch" ? <Spinner /> : <IconPlay />}
                  启动并验证
                </button>
              </>
            )}
          </div>
        </div>

        {/* 实时下载/部署进度条 */}
        {runtime.running && (
          <div className="mt-4 rounded-xl bg-inset/80 px-4 py-3 ring-1 ring-line-soft" role="status">
            <div className="flex items-baseline gap-3 text-sm">
              <span className="flex items-center gap-2 text-ink">
                <Spinner />
                {runtime.parts.find((p) => p.state === "working")?.detail || "正在准备与部署运行环境…"}
              </span>
              <span className="ml-auto font-mono text-xs text-ink-3">
                {formatSize(runtime.done)} / {formatSize(runtime.total)} ({Math.round(pct)}%)
              </span>
            </div>
            <div className="mt-2 h-2 overflow-hidden rounded-full bg-canvas">
              <div className="h-full rounded-full bg-gradient-to-r from-accent to-emerald-400 transition-[width] duration-300" style={{ width: `${pct}%` }} />
            </div>
          </div>
        )}

        {/* 全绿启动并验证结果反馈 */}
        {launchFeedback && (
          <div
            className={`mt-4 flex items-center gap-2.5 rounded-xl border px-4 py-2.5 text-sm ${
              launchFeedback.ok
                ? "border-emerald-400/35 bg-emerald-500/10 text-emerald-200"
                : "border-red-400/35 bg-red-500/10 text-red-200"
            }`}
            role="status"
          >
            {launchFeedback.ok ? <IconCheck className="size-4 shrink-0 text-emerald-300" /> : <IconX className="size-4 shrink-0 text-red-300" />}
            <span className="flex-1">{launchFeedback.message}</span>
          </div>
        )}
      </section>

      {/* 2. 当前版本环境说明小公告（A类必装 / B类可选 / C类仅开发） */}
      {scan?.notice && (
        <section className="card-edge rounded-2xl p-5" data-testid="env-version-notice">
          <div className="flex flex-wrap items-center gap-3">
            <span className="rounded-md bg-accent/18 px-2 py-0.5 text-xs font-semibold text-accent-soft ring-1 ring-accent/35">
              环境版本公告
            </span>
            <h3 className="text-sm font-semibold text-ink">
              当前版本 v{scan.notice.app_version} 所需编程软件与运行环境清单（{scan.notice.platform}）
            </h3>
            <button
              type="button"
              className={`${btn.base} ${btn.ghost} ml-auto !px-2.5 !py-1 !text-xs`}
              onClick={() => setNoticeOpen((v) => !v)}
            >
              {noticeOpen ? "收起公告" : "展开查看全部版本"}
            </button>
          </div>
          <p className="mt-2 text-xs leading-5 text-ink-3">{scan.notice.summary}</p>
          {noticeOpen && (
            <div className="mt-4 space-y-4">
              {scan.notice.groups.map((grp) => (
                <div key={grp.tier} className="rounded-xl bg-inset/60 p-3.5 ring-1 ring-line-soft">
                  <h4 className="mb-2.5 text-xs font-semibold text-ink-2">{grp.title}</h4>
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead>
                        <tr className="border-b border-line-soft text-ink-4">
                          <th className="py-1.5 pr-3 font-medium">环境 / 软件</th>
                          <th className="py-1.5 pr-3 font-medium">锁定版本</th>
                          <th className="py-1.5 pr-3 font-medium">适用平台与用途</th>
                          <th className="py-1.5 pr-3 font-medium">来源</th>
                          <th className="py-1.5 text-right font-medium">操作</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-line-soft/60">
                        {grp.items.map((row) => (
                          <tr key={row.id} className="text-ink-2">
                            <td className="py-2 pr-3 font-medium text-ink whitespace-nowrap">{row.name}</td>
                            <td className="py-2 pr-3 font-mono text-[11.5px] text-emerald-300 whitespace-nowrap">{row.version}</td>
                            <td className="py-2 pr-3 leading-5 text-ink-3">
                              <span className="text-ink-2">{row.purpose}</span>
                              <span className="ml-1.5 text-[11px] text-ink-4">({row.platform})</span>
                            </td>
                            <td className="py-2 pr-3 text-[11px] text-ink-4">{row.source}</td>
                            <td className="py-2 text-right whitespace-nowrap">
                              {row.action.startsWith("install_") && scan.items.some((it) => it.id === row.action.slice(8) && (it.status === "ok" || it.status === "skip")) ? (
                                <span className="text-[11px] text-emerald-300">无需安装</span>
                              ) : row.action === "none" ? (
                                <span className="text-[11px] text-ink-4">消费端无需安装</span>
                              ) : (
                                <button
                                  type="button"
                                  disabled={working}
                                  onClick={() => handleNoticeAction(row.action)}
                                  className="rounded-md bg-raised px-2.5 py-1 text-[11.5px] font-medium text-ink ring-1 ring-line hover:bg-accent/20 hover:text-accent-soft disabled:opacity-50"
                                >
                                  {row.action === "open_models"
                                    ? "前往下载"
                                    : row.action === "install_cert"
                                      ? "安装证书"
                                      : row.action === "check_all"
                                        ? "检测"
                                        : "下载并部署"}
                                </button>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {/* 3. 逐项环境状态与单项自修复列表（绿 ✓ / 红 ✕ / 黄 ! / 灰 —） */}
      <section className="card-edge rounded-2xl p-5">
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold text-ink">逐项检测与自行维修</h3>
          <div className="ml-auto flex flex-wrap gap-1.5">
            {(
              [
                ["all", `全部 (${items.length})`],
                ["error", `异常与警告 (${items.filter((i) => i.status === "error" || i.status === "warn").length})`],
                ["base", "基础运行"],
                ["ai", "AI 与计算"],
                ["service", "悬浮窗与服务"],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                onClick={() => setFilter(k)}
                className={`rounded-lg px-2.5 py-1 text-xs transition-colors ${
                  filter === k ? "bg-accent/20 font-medium text-ink ring-1 ring-accent/45" : "text-ink-3 hover:bg-raised"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className="space-y-2.5">
          {shownItems.map((it) => {
            const meta = BADGE_META[it.status];
            const isOpen = !!expanded[it.id];
            const needsInstall = it.status === "error" || it.status === "warn";
            const checkOnly = summary?.external_python && it.action.startsWith("reinstall_");
            const actionLabel =
              checkOnly ? "重测"
              : it.action === "open_models"
                ? "去下载模型"
                : it.action === "install_cert"
                  ? "安装证书"
                  : it.action === "uncert"
                    ? "移除证书"
                  : it.action === "fix_port"
                    ? "自动换端口"
                    : it.action === "fix_game"
                      ? "自动查找"
                      : it.action === "check"
                          ? "重测"
                          : needsInstall
                            ? "下载安装 / 修复"
                            : "重新部署";
            return (
              <article
                key={it.id}
                className={`rounded-xl border px-4 py-3 transition-colors ${
                  it.status === "error"
                    ? "border-red-400/35 bg-red-500/5"
                    : it.status === "warn"
                      ? "border-amber-400/30 bg-amber-500/5"
                      : "border-line-soft bg-inset/50"
                }`}
                data-testid={`env-item-${it.id}`}
              >
                <div className="flex flex-wrap items-start gap-3">
                  <StatusMark status={it.status} />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold text-ink">{it.name}</span>
                      <span className={`rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ${meta.cls}`}>{it.status === "skip" && !it.required && ["cert", "game"].includes(it.id) ? "无需" : meta.label}</span>
                      <span className="rounded bg-raised px-1.5 py-0.5 font-mono text-[10.5px] text-ink-4">{it.level}</span>
                      {it.required && <span className="text-[11px] text-ink-4">必装</span>}
                      {it.blocked_by && (
                        <span className="rounded bg-red-500/15 px-1.5 py-0.5 text-[11px] text-red-200">
                          受上游 {it.blocked_by} 阻塞
                        </span>
                      )}
                    </div>
                    <p className="mt-1 text-xs leading-5 text-ink-2">{it.detail}</p>
                    <p className="mt-1 flex flex-wrap gap-x-4 gap-y-0.5 text-[11.5px] text-ink-4">
                      <span>当前：<span className="font-mono text-ink-3">{it.installed_version}</span></span>
                      <span>要求：<span className="font-mono text-ink-3">{it.required_version}</span></span>
                      {it.bytes > 0 && <span>包大小：<span className="font-mono text-ink-3">{formatSize(it.bytes)}</span></span>}
                      {it.error_code && <span>错误码：<span className="font-mono text-red-300">{it.error_code}</span></span>}
                    </p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1.5">
                    <button
                      type="button"
                      className={`${btn.base} ${needsInstall ? btn.primary : btn.secondary} !px-3 !py-1.5 !text-xs`}
                      disabled={working}
                      onClick={() => checkOnly ? void doScan(true, true) : handleItemAction(it)}
                    >
                      {actionLabel}
                    </button>
                    <button
                      type="button"
                      className={`${btn.base} ${btn.ghost} !px-2 !py-1.5 !text-xs`}
                      onClick={() => setExpanded((e) => ({ ...e, [it.id]: !e[it.id] }))}
                    >
                      {isOpen ? "收起" : "详情"}
                    </button>
                  </div>
                </div>
                {isOpen && (
                  <div className="mt-2.5 rounded-lg bg-canvas/70 px-3 py-2 text-[11.5px] leading-5 text-ink-3 ring-1 ring-line-soft">
                    <p>用途：{it.purpose}</p>
                    <p className="selectable mt-0.5 break-all font-mono text-[11px] text-ink-4">路径 / 后端：{it.path || "—"}</p>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      </section>

      {/* 4. 硬件概览 + 桌面设置备份 + 脱敏诊断报告 */}
      {scan && (
        <div className="grid gap-4 lg:grid-cols-2">
          <section className="card-edge rounded-2xl p-5">
            <h3 className="text-sm font-semibold text-ink">本机硬件与隔离状态</h3>
            <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 text-xs">
              <div>
                <dt className="text-ink-4">操作系统</dt>
                <dd className="mt-0.5 font-mono text-ink-2">
                  {scan.system.os_name || "Windows"} {scan.system.os_display} ({scan.system.os_build})
                </dd>
              </div>
              <div>
                <dt className="text-ink-4">处理器与内存</dt>
                <dd className="mt-0.5 font-mono text-ink-2">
                  {scan.system.cpu_cores} 核 · 可用 {(scan.system.mem_avail_mb / 1024).toFixed(1)} / {(scan.system.mem_total_mb / 1024).toFixed(1)} GB
                </dd>
              </div>
              <div className="col-span-2">
                <dt className="text-ink-4">计算设备</dt>
                <dd className="mt-0.5 text-ink-2">{scan.system.gpu.name}</dd>
              </div>
              <div className="col-span-2">
                <dt className="text-ink-4">安装目录与磁盘空间</dt>
                <dd className="mt-0.5 flex items-center gap-2 font-mono text-[11.5px] text-ink-2">
                  <span className="truncate selectable">{scan.system.home}</span>
                  <span className="shrink-0 text-ink-4">（剩 {(scan.system.free_mb / 1024).toFixed(1)} GB）</span>
                  <button
                    type="button"
                    className="ml-auto inline-flex items-center gap-1 rounded bg-raised px-2 py-0.5 font-sans text-[11px] text-ink-2 hover:text-ink"
                    onClick={() => void api.open(scan.system.home).catch((e) => onToast(String(e)))}
                  >
                    <IconFolder className="size-3.5" />
                    打开目录
                  </button>
                </dd>
              </div>
            </dl>
          </section>

          <section className="card-edge rounded-2xl p-5">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-semibold text-ink">桌面设置备份与诊断报告</h3>
              <div className="ml-auto flex gap-1.5">
                <button
                  type="button"
                  className={`${btn.base} ${btn.secondary} !px-2.5 !py-1 !text-xs`}
                  disabled={working}
                  onClick={() => void runAction("save_snapshot", "手动保存桌面设置", "已备份当前桌面设置")}
                >
                  备份设置
                </button>
                <button
                  type="button"
                  className={`${btn.base} ${btn.secondary} !px-2.5 !py-1 !text-xs`}
                  disabled={working}
                  onClick={() => void runAction("report")}
                >
                  导出脱敏诊断报告
                </button>
              </div>
            </div>
            <p className="mt-2 text-xs leading-5 text-ink-3">恢复会覆盖当前桌面设置。应用、Python 和依赖包的版本保持不变。</p>
            {scan.snapshots.length === 0 ? (
              <p className="mt-3 text-xs leading-5 text-ink-4">
                暂无备份。可手动备份当前设置，安装、维修或启动验证成功后也会自动备份。
              </p>
            ) : (
              <ul className="mt-3 space-y-2">
                {scan.snapshots.slice(0, 4).map((sn) => (
                  <li key={sn.id} className="flex items-center gap-2 rounded-lg bg-inset/60 px-3 py-2 text-xs ring-1 ring-line-soft">
                    <span className="font-mono text-emerald-300">v{sn.app_version}</span>
                    <span className="min-w-0 flex-1 truncate text-ink-2">{sn.note}</span>
                    <span className="shrink-0 text-[11px] text-ink-4">{formatTime(sn.at)}</span>
                    <button
                      type="button"
                      disabled={working}
                      onClick={() => void runAction("restore_snapshot", sn.id, "已恢复桌面设置并核对保存结果")}
                      className="rounded bg-raised px-2 py-0.5 text-[11px] text-ink hover:bg-accent/20"
                    >
                      恢复设置
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
