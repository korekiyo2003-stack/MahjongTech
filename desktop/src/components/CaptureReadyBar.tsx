import { useState } from "react";
import type { ChainState, RuntimeState, Settings, Status } from "../types";
import { btn } from "../ui";
import { IconPlay } from "./Icons";
import { Spinner } from "./Spinner";

export interface CaptureBarProps {
  mode: "tactics" | "review";
  settings: Settings;
  status: Status;
  runtime: RuntimeState;
  chain: ChainState;
  engineName?: string | null;
  onPrepareCapture: () => Promise<void>;
  onOpenEnv: () => void;
  onModels?: () => void;
  onRefresh?: () => void;
  onToast: (text: string, kind?: "error" | "info") => void;
}

function Pill({ ok, warn, label, detail }: { ok: boolean; warn?: boolean; label: string; detail: string }) {
  const tone = ok
    ? "bg-emerald-400/12 text-emerald-300 ring-emerald-400/30"
    : warn
      ? "bg-amber-400/12 text-amber-200 ring-amber-400/30"
      : "bg-red-400/10 text-red-200 ring-red-400/25";
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs ring-1 ${tone}`} title={detail}>
      <span aria-hidden>{ok ? "✓" : warn ? "!" : "✕"}</span>
      <span className="font-medium">{label}</span>
      <span className="text-[11px] opacity-80">{detail}</span>
    </span>
  );
}

/** 研究分析（战术统计 / 牌谱复盘）共用的一键准备并开始收录环境状态条 */
export function CaptureReadyBar({
  mode,
  settings,
  status,
  runtime,
  chain,
  engineName,
  onPrepareCapture,
  onOpenEnv,
  onModels,
  onRefresh,
  onToast,
}: CaptureBarProps) {
  const [busy, setBusy] = useState(false);

  const envOk = runtime.parts.every((p) => p.state === "ok");
  const certOk = settings.web || status.trusted;
  const collectOk = settings.collect_replays;
  const relayRunning = status.services.find((s) => s.id === "relay")?.status === "running";
  const captureReady = envOk && certOk && collectOk && relayRunning;

  const working = busy || runtime.running || chain.running;
  const missingNames = runtime.parts.filter((p) => p.state !== "ok").map((p) => p.name);

  const handlePrepare = async () => {
    setBusy(true);
    try {
      await onPrepareCapture();
      onRefresh?.();
    } catch (e) {
      onToast(String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section
      className={`card-edge rounded-2xl px-4 py-3.5 transition-colors ${captureReady ? "bg-emerald-500/[0.04] ring-1 ring-emerald-400/20" : "bg-inset/75 ring-1 ring-accent/25"}`}
      data-testid={`capture-bar-${mode}`}
    >
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-sm font-semibold text-ink">
              {mode === "tactics" ? "数据收录与统计环境" : "数据收录与复盘环境"}
            </h2>
            <span
              className={`rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ${
                captureReady
                  ? "bg-emerald-400/15 text-emerald-300 ring-emerald-400/35"
                  : working
                    ? "bg-accent/15 text-accent-soft ring-accent/35"
                    : "bg-amber-400/15 text-amber-200 ring-amber-400/35"
              }`}
            >
              {captureReady ? "收录监听中" : working ? "正在准备环境…" : "尚未就绪"}
            </span>
          </div>
          <p className="mt-1 text-xs leading-5 text-ink-3">
            {captureReady
              ? status.game_needs_restart
                ? "中继正在运行：在雀魂里点开「已结束的普通四人牌谱」即可直接收录；若要连带记录本机实时对局，打完当前一局后通过软件重开雀魂。"
                : "环境、开关与中继均已就绪：打完一局后在雀魂里点开任意一份「已结束普通四人牌谱」即可自动收录（三人麻将暂不支持）。"
              : missingNames.length > 0
                ? `缺少或待部署组件：${missingNames.join("、")}。请到环境管理中心查看检测结果并选择安装。`
                : !collectOk
                  ? "「收录已结束的四人牌谱」开关尚未打开，点击右侧按钮将自动开启并启动中继监听。"
                  : "点击右侧按钮一键完成游玩方式确认、证书检查并启动中继，即可开始收录牌谱数据。"}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {mode === "review" && !engineName && onModels && (
            <button type="button" className={`${btn.base} ${btn.secondary} !py-1.5 text-xs`} onClick={onModels}>
              下载免费模型
            </button>
          )}
          <button type="button" className={`${btn.base} ${btn.ghost} !py-1.5 text-xs`} onClick={onOpenEnv}>
            环境管理中心
          </button>
          {captureReady ? (
            onRefresh && (
              <button type="button" className={`${btn.base} ${btn.secondary} !py-1.5 text-xs`} onClick={onRefresh} disabled={working}>
                刷新收录结果
              </button>
            )
          ) : (
            <button
              type="button"
              className={`${btn.base} ${btn.primary} !py-1.5 text-xs`}
              onClick={() => void handlePrepare()}
              disabled={working}
              data-testid={`prepare-capture-${mode}`}
            >
              {working ? <Spinner /> : <IconPlay />}
              {working ? "正在准备并启动…" : missingNames.length ? "查看缺失组件" : "开始收录"}
            </button>
          )}
        </div>
      </div>

      <div className="mt-2.5 flex flex-wrap gap-2">
        <Pill
          ok={envOk}
          warn={!envOk && missingNames.length < runtime.parts.length}
          label="运行环境"
          detail={envOk ? "Python / 中继 / ONNX 完整" : `待处理 ${missingNames.length} 项`}
        />
        <Pill ok={collectOk} warn={!collectOk} label="收录开关" detail={collectOk ? "已开启四人牌谱" : "未开启"} />
        <Pill ok={certOk} warn={!certOk} label="连接权限" detail={settings.web ? "网页版免装证书" : certOk ? "本机证书已信任" : "待安装证书"} />
        <Pill
          ok={relayRunning}
          warn={!relayRunning && envOk && collectOk}
          label="中继监听"
          detail={relayRunning ? (status.relay_connected ? `:${settings.port} 已接入雀魂` : `:${settings.port} 监听中`) : "未启动"}
        />
        {mode === "review" && (
          <Pill ok={!!engineName} warn={!engineName} label="复盘模型" detail={engineName ? engineName : "未下载（仅收录无需模型，AI分析需下载）"} />
        )}
      </div>
    </section>
  );
}
