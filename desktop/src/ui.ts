import type { StepId, SvcStatus } from "./types";

export const STEP_META: Record<StepId, { name: string; role: string }> = {
  env: { name: "运行环境", role: "Python 沙盒和组件" },
  cert: { name: "本机证书", role: "让雀魂信任本机中继" },
  port: { name: "端口", role: "被占用时自动换一个" },
  relay: { name: "皮肤中继", role: "换皮肤、收录打完的牌谱" },
  game: { name: "雀魂", role: "Steam 客户端或网页版" },
};
export const STEP_ORDER: StepId[] = ["env", "cert", "port", "relay", "game"];

export type ViewStatus = SvcStatus | "warn";

/** glow：状态灯的静态光晕（box-shadow 不做动画，动画只动外圈的 transform/opacity） */
export const statusStyle: Record<ViewStatus, { label: string; text: string; tile: string; dot: string; glow: string }> = {
  running: {
    label: "运行中",
    text: "text-emerald-300",
    tile: "bg-emerald-400/12 text-emerald-300 ring-emerald-400/25 shadow-[0_0_18px_-6px_rgb(52_211_153/0.55)]",
    dot: "bg-emerald-400",
    glow: "shadow-[0_0_8px_1px_rgb(52_211_153/0.65)]",
  },
  stopped: { label: "已停止", text: "text-ink-2", tile: "bg-ink-3/12 text-ink-2 ring-ink-3/25", dot: "bg-ink-3", glow: "" },
  error: {
    label: "异常",
    text: "text-red-300",
    tile: "bg-red-400/12 text-red-300 ring-red-400/30 shadow-[0_0_18px_-6px_rgb(248_113_113/0.5)]",
    dot: "bg-red-400",
    glow: "shadow-[0_0_8px_1px_rgb(248_113_113/0.6)]",
  },
  warn: {
    label: "注意",
    text: "text-amber-300",
    tile: "bg-amber-400/12 text-amber-300 ring-amber-400/30 shadow-[0_0_18px_-6px_rgb(251_191_36/0.5)]",
    dot: "bg-amber-400",
    glow: "shadow-[0_0_8px_1px_rgb(251_191_36/0.55)]",
  },
};

export const btn = {
  base:
    "relative inline-flex items-center justify-center gap-1.5 rounded-lg px-3.5 py-1.5 text-sm font-medium transition-[background-color,box-shadow,transform,opacity] duration-150 select-none active:translate-y-px disabled:cursor-not-allowed disabled:opacity-40 disabled:active:translate-y-0 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-hi aria-busy:cursor-progress aria-busy:opacity-80 cursor-pointer",
  primary:
    "bg-accent text-white shadow-[0_1px_0_rgb(255_255_255/0.12)_inset,0_6px_16px_-8px_color-mix(in_srgb,var(--color-accent)_80%,transparent)] hover:bg-accent-hi disabled:shadow-none",
  secondary: "bg-raised text-ink ring-1 ring-line hover:bg-[color-mix(in_srgb,var(--color-raised)_88%,var(--color-ink))] hover:ring-ink-4/60",
  ghost: "text-ink-3 hover:text-ink hover:bg-raised",
  danger: "bg-red-500/85 text-white hover:bg-red-500 shadow-[0_6px_16px_-8px_rgb(239_68_68/0.8)]",
};

export function formatUptime(ms: number) {
  const s = Math.max(0, Math.floor(ms / 1000));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d) return `${d}天 ${h}时`;
  if (h) return `${h}时 ${m}分`;
  if (m) return `${m}分 ${s % 60}秒`;
  return `${s}秒`;
}

export function formatTime(input: string | number) {
  const d = new Date(input);
  if (Number.isNaN(d.getTime())) return "—";
  const sameDay = d.toDateString() === new Date().toDateString();
  return d.toLocaleString("zh-CN", {
    hour12: false,
    ...(sameDay ? {} : { month: "2-digit", day: "2-digit" }),
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function formatMs(ms: number | null | undefined) {
  if (ms == null) return "";
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

export function formatSize(b: number) {
  return b >= 1 << 20 ? `${(b / (1 << 20)).toFixed(1)} MB` : b >= 1024 ? `${Math.round(b / 1024)} KB` : `${b} B`;
}
