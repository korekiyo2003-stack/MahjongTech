// 设计库：配色主题、面板质感、背景特效和背景图片。保留本地副本，通过桌面端同步到 HUD。
import { invoke } from "@tauri-apps/api/core";
import { useSyncExternalStore, type PointerEvent as ReactPointerEvent } from "react";

export interface ThemeColors {
  canvas: string;
  surface: string;
  raised: string;
  inset: string;
  line: string;
  lineSoft: string;
  ink: string;
  ink2: string;
  ink3: string;
  ink4: string;
  accent: string;
  accentHi: string;
  accentSoft: string;
  /** 第二强调色：渐变的另一端、图表的第二个系列 */
  accent2: string;
}

export interface ThemePreset {
  id: string;
  name: string;
  /** 一句话说明它的气质 */
  note: string;
  /** 灵感来源（主题官网或仓库），点开在浏览器里看 */
  source?: { label: string; url: string };
  colors: ThemeColors;
}

export const THEMES: ThemePreset[] = [
  {
    id: "riichi",
    name: "Riichi 靛蓝",
    note: "冷灰底 · 靛蓝 / 天蓝双强调",
    colors: {
      canvas: "#1a1d29", surface: "#242837", raised: "#2c3143", inset: "#1e2130", line: "#323850", lineSoft: "#2a2f42",
      ink: "#e2e4ee", ink2: "#a9aec4", ink3: "#878da6", ink4: "#5c627b",
      accent: "#6366f1", accentHi: "#7c7ff5", accentSoft: "#a5a8fb", accent2: "#38bdf8",
    },
  },
  {
    id: "tokyo-night",
    name: "Tokyo Night",
    note: "storm 变体 · 蓝 / 紫双强调",
    source: { label: "folke/tokyonight.nvim", url: "https://github.com/folke/tokyonight.nvim" },
    colors: {
      canvas: "#16161e", surface: "#1f2335", raised: "#292e42", inset: "#1a1b26", line: "#3b4261", lineSoft: "#292e42",
      ink: "#c0caf5", ink2: "#a9b1d6", ink3: "#737aa2", ink4: "#565f89",
      accent: "#7aa2f7", accentHi: "#89b4fa", accentSoft: "#b4c8fb", accent2: "#bb9af7",
    },
  },
  {
    id: "dracula",
    name: "Dracula",
    note: "官方色板 · 紫 / 粉双强调",
    source: { label: "draculatheme.com", url: "https://draculatheme.com" },
    colors: {
      canvas: "#21222c", surface: "#282a36", raised: "#343746", inset: "#1e1f29", line: "#44475a", lineSoft: "#363848",
      ink: "#f8f8f2", ink2: "#c9c9d6", ink3: "#8b8fb3", ink4: "#6272a4",
      accent: "#bd93f9", accentHi: "#caa6fa", accentSoft: "#dcc5fc", accent2: "#ff79c6",
    },
  },
  {
    id: "nord",
    name: "Nord",
    note: "Polar Night + Frost · 低饱和",
    source: { label: "nordtheme.com", url: "https://www.nordtheme.com" },
    colors: {
      canvas: "#272c36", surface: "#2e3440", raised: "#3b4252", inset: "#2a2f3a", line: "#4c566a", lineSoft: "#3b4252",
      ink: "#eceff4", ink2: "#d8dee9", ink3: "#9aa5b8", ink4: "#6b778d",
      accent: "#81a1c1", accentHi: "#88c0d0", accentSoft: "#a9cfdc", accent2: "#8fbcbb",
    },
  },
  {
    id: "catppuccin",
    name: "Catppuccin Mocha",
    note: "Mocha 层级 · mauve / sky",
    source: { label: "catppuccin.com", url: "https://catppuccin.com" },
    colors: {
      canvas: "#181825", surface: "#1e1e2e", raised: "#313244", inset: "#11111b", line: "#45475a", lineSoft: "#313244",
      ink: "#cdd6f4", ink2: "#bac2de", ink3: "#7f849c", ink4: "#6c7086",
      accent: "#cba6f7", accentHi: "#d5b8f9", accentSoft: "#e2cffb", accent2: "#89dceb",
    },
  },
  {
    id: "rose-pine",
    name: "Rosé Pine",
    note: "main 变体 · iris / rose",
    source: { label: "rosepinetheme.com", url: "https://rosepinetheme.com" },
    colors: {
      canvas: "#191724", surface: "#1f1d2e", raised: "#26233a", inset: "#16141f", line: "#403d52", lineSoft: "#2a273f",
      ink: "#e0def4", ink2: "#c4c1dc", ink3: "#908caa", ink4: "#6e6a86",
      accent: "#c4a7e7", accentHi: "#d0b8ec", accentSoft: "#e0d0f3", accent2: "#ebbcba",
    },
  },
  {
    id: "gruvbox",
    name: "Gruvbox",
    note: "dark hard · orange / aqua 暖色",
    source: { label: "morhetz/gruvbox", url: "https://github.com/morhetz/gruvbox" },
    colors: {
      canvas: "#1d2021", surface: "#282828", raised: "#3c3836", inset: "#1d2021", line: "#504945", lineSoft: "#3c3836",
      ink: "#ebdbb2", ink2: "#d5c4a1", ink3: "#a89984", ink4: "#7c6f64",
      accent: "#fe8019", accentHi: "#fe9a4a", accentSoft: "#fabd2f", accent2: "#8ec07c",
    },
  },
  {
    id: "synthwave",
    name: "Synthwave '84",
    note: "高饱和霓虹 · 粉 / 青互补",
    source: { label: "robb0wen/synthwave-vscode", url: "https://github.com/robb0wen/synthwave-vscode" },
    colors: {
      canvas: "#1e1a2b", surface: "#262335", raised: "#34294f", inset: "#1a1626", line: "#495495", lineSoft: "#342e52",
      ink: "#f4eefa", ink2: "#d4c6ec", ink3: "#a08fc2", ink4: "#6d5f94",
      accent: "#ff7edb", accentHi: "#ff9ae3", accentSoft: "#ffc2ee", accent2: "#36f9f6",
    },
  },
  {
    id: "phosphor",
    name: "磷光绿屏",
    note: "单色 P1 荧光粉 · 峰值约 525 nm",
    colors: {
      canvas: "#070d09", surface: "#0d1610", raised: "#142219", inset: "#09110c", line: "#1f3a27", lineSoft: "#16291d",
      ink: "#c8fad3", ink2: "#8fe0a3", ink3: "#57a96c", ink4: "#3b7449",
      accent: "#33ff88", accentHi: "#66ffa6", accentSoft: "#a3ffc8", accent2: "#a3e635",
    },
  },
  {
    id: "amber",
    name: "琥珀 CRT",
    note: "单色 P3 荧光粉 · 峰值约 602 nm",
    colors: {
      canvas: "#110c06", surface: "#1a130a", raised: "#261c0f", inset: "#140e07", line: "#4a3517", lineSoft: "#33250f",
      ink: "#ffe2b0", ink2: "#f5c27a", ink3: "#b8894a", ink4: "#7d5d31",
      accent: "#ffb000", accentHi: "#ffc23d", accentSoft: "#ffd885", accent2: "#ff7a3d",
    },
  },
  {
    id: "solarized",
    name: "Solarized Dark",
    note: "基于 CIELAB 明度设计的 16 色",
    source: { label: "ethanschoonover.com/solarized", url: "https://ethanschoonover.com/solarized/" },
    colors: {
      canvas: "#00212b", surface: "#002b36", raised: "#073642", inset: "#00252f", line: "#174956", lineSoft: "#0a3a47",
      ink: "#eee8d5", ink2: "#b6bfbd", ink3: "#839496", ink4: "#5f777e",
      accent: "#268bd2", accentHi: "#3c9ade", accentSoft: "#8cc4ec", accent2: "#2aa198",
    },
  },
  {
    id: "monokai",
    name: "Monokai",
    note: "经典语法高亮 · 粉 / 绿高饱和",
    source: { label: "monokai.pro", url: "https://monokai.pro" },
    colors: {
      canvas: "#1e1f1a", surface: "#272822", raised: "#34352d", inset: "#21221c", line: "#49483e", lineSoft: "#3a3b32",
      ink: "#f8f8f2", ink2: "#cfcfc2", ink3: "#90908a", ink4: "#75715e",
      accent: "#f92672", accentHi: "#fa4a8a", accentSoft: "#fc94ba", accent2: "#a6e22e",
    },
  },
  {
    id: "one-dark",
    name: "One Dark",
    note: "Atom 默认 · 蓝 / 紫",
    source: { label: "joshdick/onedark.vim", url: "https://github.com/joshdick/onedark.vim" },
    colors: {
      canvas: "#21252b", surface: "#282c34", raised: "#2f343e", inset: "#1e2227", line: "#3e4451", lineSoft: "#313640",
      ink: "#e6e9ef", ink2: "#abb2bf", ink3: "#7f848e", ink4: "#5c6370",
      accent: "#61afef", accentHi: "#78baf1", accentSoft: "#b0d7f7", accent2: "#c678dd",
    },
  },
  {
    id: "everforest",
    name: "Everforest",
    note: "medium 对比 · 低饱和暖绿",
    source: { label: "sainnhe/everforest", url: "https://github.com/sainnhe/everforest" },
    colors: {
      canvas: "#232a2e", surface: "#2d353b", raised: "#343f44", inset: "#272e33", line: "#475258", lineSoft: "#3d484d",
      ink: "#d3c6aa", ink2: "#b9b29c", ink3: "#859289", ink4: "#6c7a73",
      accent: "#a7c080", accentHi: "#b5cb93", accentSoft: "#d3e0bd", accent2: "#e69875",
    },
  },
  {
    id: "kanagawa",
    name: "Kanagawa",
    note: "wave 变体 · 取色自浮世绘",
    source: { label: "rebelot/kanagawa.nvim", url: "https://github.com/rebelot/kanagawa.nvim" },
    colors: {
      canvas: "#16161d", surface: "#1f1f28", raised: "#2a2a37", inset: "#191920", line: "#363646", lineSoft: "#2a2a37",
      ink: "#dcd7ba", ink2: "#c8c093", ink3: "#9a9682", ink4: "#727169",
      accent: "#7e9cd8", accentHi: "#91abde", accentSoft: "#bccbec", accent2: "#d27e99",
    },
  },
  {
    id: "github-dark",
    name: "GitHub Dark",
    note: "Primer 色板 · 蓝 / 绿",
    source: { label: "primer/github-vscode-theme", url: "https://github.com/primer/github-vscode-theme" },
    colors: {
      canvas: "#010409", surface: "#0d1117", raised: "#161b22", inset: "#090c10", line: "#30363d", lineSoft: "#21262d",
      ink: "#e6edf3", ink2: "#c9d1d9", ink3: "#8b949e", ink4: "#6e7681",
      accent: "#2f81f7", accentHi: "#4493f8", accentSoft: "#79c0ff", accent2: "#3fb950",
    },
  },
  {
    id: "ayu-mirage",
    name: "Ayu Mirage",
    note: "mirage 变体 · 暖黄 / 冰蓝",
    source: { label: "ayu-theme/ayu-colors", url: "https://github.com/ayu-theme/ayu-colors" },
    colors: {
      canvas: "#1a1f29", surface: "#1f2430", raised: "#2a3040", inset: "#1b202a", line: "#343b4d", lineSoft: "#2a3040",
      ink: "#e6e4dc", ink2: "#cccac2", ink3: "#8a9199", ink4: "#707a8c",
      accent: "#ffcc66", accentHi: "#ffd580", accentSoft: "#ffe3a8", accent2: "#73d0ff",
    },
  },
];

/** 更多灵感：主题合集网站 */
export const GALLERIES = [
  { label: "Windows Terminal Themes", note: "终端配色合集 · 可导出 JSON", url: "https://windowsterminalthemes.dev" },
  { label: "Gogh", note: "终端配色合集 · 色板对比", url: "https://gogh-co.github.io/Gogh/" },
];

export type EffectId =
  | "none" | "grid" | "scan" | "aurora" | "rain" | "sakura" | "stars" | "led" | "particles" | "fireflies" | "scope" | "radar";

export const EFFECTS: { id: EffectId; name: string; note: string; local?: boolean; interactive?: boolean }[] = [
  { id: "none", name: "纯色", note: "无背景层" },
  { id: "grid", name: "点阵网格", note: "CSS 点阵 · 指针跟随径向遮罩", interactive: true },
  { id: "scan", name: "CRT 扫描线", note: "扫描线 + 暗角 + 扫描带" },
  { id: "aurora", name: "极光", note: "3 个高斯模糊光斑 · 20–28 s 漂移" },
  { id: "rain", name: "代码雨", note: "Canvas 2D · 字符列 + 拖尾衰减", local: true },
  { id: "sakura", name: "樱花飘落", note: "Canvas 2D · 贝塞尔花瓣 + 阵风场", local: true },
  { id: "stars", name: "星空", note: "Canvas 2D · 视差层 + 流星" },
  { id: "led", name: "二进制 LED", note: "Canvas 2D · 点阵位流滚动", local: true },
  { id: "particles", name: "粒子网络", note: "邻近连线 r<120 px · 指针斥力", interactive: true },
  { id: "fireflies", name: "萤火", note: "随机游走 · 加色混合辉光" },
  { id: "scope", name: "示波器", note: "李萨如图形 · 荧光余辉" },
  { id: "radar", name: "雷达扫描", note: "旋转扫描扇区 · 回波余辉" },
];

export type PanelStyle = "terminal" | "glass" | "solid";
export type Radius = "round" | "sharp";
export type Motion = "full" | "reduced" | "off";
export type TileSkin = "ivory" | "celadon" | "vermilion" | "ink";

export const MONO_FONTS = [
  { id: "cascadia-mono", name: "Cascadia Mono", stack: '"Cascadia Mono", Consolas, "Microsoft YaHei UI", monospace' },
  { id: "cascadia-code", name: "Cascadia Code", stack: '"Cascadia Code", "Cascadia Mono", Consolas, "Microsoft YaHei UI", monospace' },
  { id: "consolas", name: "Consolas", stack: 'Consolas, "Cascadia Mono", "Microsoft YaHei UI", monospace' },
] as const;
export const SANS_FONTS = [
  { id: "segoe", name: "Segoe UI + 微软雅黑", stack: '"Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif' },
  { id: "yahei", name: "微软雅黑", stack: '"Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", system-ui, sans-serif' },
  { id: "dengxian", name: "等线", stack: 'DengXian, "等线", "Segoe UI", "Microsoft YaHei UI", system-ui, sans-serif' },
] as const;
export type MonoFont = (typeof MONO_FONTS)[number]["id"];
export type SansFont = (typeof SANS_FONTS)[number]["id"];

export const TILE_SKINS: { id: TileSkin; name: string; note: string; back: string }[] = [
  { id: "ivory", name: "象牙", note: "米白面 · 绿背", back: "#6f8f6a" },
  { id: "celadon", name: "青瓷", note: "冷白面 · 青背", back: "#2c7a7b" },
  { id: "vermilion", name: "朱漆", note: "米白面 · 朱背", back: "#b4432f" },
  { id: "ink", name: "墨", note: "灰白面 · 墨背", back: "#1f2937" },
];

export interface Design {
  theme: string;
  effect: EffectId;
  /** 特效强度 0.2 – 1 */
  intensity: number;
  panel: PanelStyle;
  radius: Radius;
  /** 本地背景图（压缩后的 data URL） */
  bgImage: string | null;
  /** 背景图上盖的底色遮罩 0 – 0.95 */
  bgDim: number;
  bgBlur: number;
  /** 自定义强调色，null = 用主题自带的 */
  accent: string | null;
  /** 界面缩放（WebView 缩放系数）0.85 – 1.25 */
  scale: number;
  motion: Motion;
  mono: MonoFont;
  sans: SansFont;
  tile: TileSkin;
}

export const DEFAULT_DESIGN: Design = {
  theme: "riichi",
  effect: "grid",
  intensity: 0.6,
  panel: "terminal",
  radius: "round",
  bgImage: null,
  bgDim: 0.72,
  bgBlur: 6,
  accent: null,
  scale: 1,
  motion: "full",
  mono: "cascadia-mono",
  sans: "segoe",
  tile: "ivory",
};

/** 场景预设：一次换掉配色、特效、面板和圆角，不动背景图、缩放和字体 */
export const SCENES: { id: string; name: string; note: string; patch: Partial<Design> }[] = [
  { id: "default", name: "默认", note: "riichi · grid · terminal", patch: { theme: "riichi", effect: "grid", panel: "terminal", radius: "round", intensity: 0.6, accent: null } },
  { id: "crt", name: "CRT 复古", note: "amber · scan · sharp", patch: { theme: "amber", effect: "scan", panel: "terminal", radius: "sharp", intensity: 0.75, accent: null } },
  { id: "sakura-night", name: "夜樱", note: "rosé pine · sakura · glass", patch: { theme: "rose-pine", effect: "sakura", panel: "glass", radius: "round", intensity: 0.6, accent: null } },
  { id: "cyber", name: "赛博", note: "synthwave · particles · glass", patch: { theme: "synthwave", effect: "particles", panel: "glass", radius: "sharp", intensity: 0.7, accent: null } },
  { id: "radar", name: "雷达站", note: "phosphor · radar · terminal", patch: { theme: "phosphor", effect: "radar", panel: "terminal", radius: "sharp", intensity: 0.7, accent: null } },
  { id: "ukiyoe", name: "浮世绘", note: "kanagawa · fireflies · glass", patch: { theme: "kanagawa", effect: "fireflies", panel: "glass", radius: "round", intensity: 0.65, accent: null } },
  { id: "lab", name: "示波实验室", note: "solarized · scope · terminal", patch: { theme: "solarized", effect: "scope", panel: "terminal", radius: "sharp", intensity: 0.6, accent: null } },
  { id: "minimal", name: "极简", note: "github dark · none · solid", patch: { theme: "github-dark", effect: "none", panel: "solid", radius: "round", intensity: 0.6, accent: null } },
];

// ---------------------------------------------------------------- 颜色计算
export function hexRgb(hex: string): [number, number, number] {
  const n = parseInt(hex.replace("#", "").slice(0, 6), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}
const toHex = (c: number[]) => "#" + c.map((x) => Math.round(Math.max(0, Math.min(255, x))).toString(16).padStart(2, "0")).join("");
/** 线性插值 a→b，t = 0..1 */
export function mixHex(a: string, b: string, t: number) {
  const x = hexRgb(a);
  const y = hexRgb(b);
  return toHex(x.map((v, i) => v + (y[i] - v) * t));
}
/** WCAG 2.x 相对亮度 */
export function luminance(hex: string) {
  const [r, g, b] = hexRgb(hex).map((v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
/** WCAG 对比度 (L1 + 0.05) / (L2 + 0.05) */
export function contrast(a: string, b: string) {
  const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}
export function wcagGrade(r: number) {
  return r >= 7 ? "AAA" : r >= 4.5 ? "AA" : r >= 3 ? "AA-L" : "fail";
}
/** HSL 色相（度） */
export function hue(hex: string) {
  const [r, g, b] = hexRgb(hex).map((v) => v / 255);
  const mx = Math.max(r, g, b);
  const mn = Math.min(r, g, b);
  const d = mx - mn;
  if (!d) return 0;
  const h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return Math.round((h * 60 + 360) % 360);
}

const KEY = "mahjongtech.design";
let current: Design = load();
const listeners = new Set<() => void>();
let syncTimer: number | null = null;

export function syncDesignToConsumer(d: Design = current) {
  if (typeof window === "undefined") return;
  if (syncTimer !== null) window.clearTimeout(syncTimer);
  syncTimer = window.setTimeout(() => {
    syncTimer = null;
    const save = async () => {
      if ("__TAURI_INTERNALS__" in window) {
        await invoke("hud_prefs_save", { patch: { design: d } });
        return;
      }
      const health = await fetch("/api/health").then(r => r.json());
      if (health?.service !== "riichi-consumer-app" || health.status !== "ok") return;
      const response = await fetch("/api/hud/preferences", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ design: d }),
      });
      if (!response.ok || !(await response.json()).ok) throw new Error("HUD save failed");
    };
    save().catch(() => window.dispatchEvent(new Event("hud-design-save-failed")));
  }, 140);
}

function load(): Design {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) || "{}");
    const d = { ...DEFAULT_DESIGN, ...raw } as Design;
    if (!THEMES.some((t) => t.id === d.theme)) d.theme = DEFAULT_DESIGN.theme;
    if (!EFFECTS.some((e) => e.id === d.effect)) d.effect = DEFAULT_DESIGN.effect;
    if (!MONO_FONTS.some((f) => f.id === d.mono)) d.mono = DEFAULT_DESIGN.mono;
    if (!SANS_FONTS.some((f) => f.id === d.sans)) d.sans = DEFAULT_DESIGN.sans;
    if (!TILE_SKINS.some((t) => t.id === d.tile)) d.tile = DEFAULT_DESIGN.tile;
    if (!["full", "reduced", "off"].includes(d.motion)) d.motion = DEFAULT_DESIGN.motion;
    if (d.accent && !/^#[0-9a-f]{6}$/i.test(d.accent)) d.accent = null;
    d.scale = Math.min(1.25, Math.max(0.85, Number(d.scale) || 1));
    return d;
  } catch {
    return { ...DEFAULT_DESIGN };
  }
}

export function themeById(id: string) {
  return THEMES.find((t) => t.id === id) ?? THEMES[0];
}

const VAR: Record<keyof ThemeColors, string> = {
  canvas: "--color-canvas", surface: "--color-surface", raised: "--color-raised", inset: "--color-inset",
  line: "--color-line", lineSoft: "--color-line-soft", ink: "--color-ink", ink2: "--color-ink-2", ink3: "--color-ink-3",
  ink4: "--color-ink-4", accent: "--color-accent", accentHi: "--color-accent-hi", accentSoft: "--color-accent-soft",
  accent2: "--color-accent-2",
};

/** 主题色 + 自定义强调色合成后的最终色板 */
export function paletteOf(d: Design): ThemeColors {
  const c = themeById(d.theme).colors;
  if (!d.accent) return c;
  return { ...c, accent: d.accent, accentHi: mixHex(d.accent, "#ffffff", 0.16), accentSoft: mixHex(d.accent, "#ffffff", 0.48) };
}

let zoomed = 1;
function applyZoom(scale: number) {
  if (Math.abs(scale - zoomed) < 0.001) return;
  zoomed = scale;
  import("@tauri-apps/api/webview")
    .then(({ getCurrentWebview }) => getCurrentWebview().setZoom(scale))
    .catch(() => {
      zoomed = 1;
    });
}

export function applyDesign(d: Design = current) {
  const root = document.documentElement;
  const c = paletteOf(d);
  for (const k of Object.keys(VAR) as (keyof ThemeColors)[]) root.style.setProperty(VAR[k], c[k]);
  root.style.setProperty("--font-mono", MONO_FONTS.find((f) => f.id === d.mono)!.stack);
  root.style.setProperty("--font-sans", SANS_FONTS.find((f) => f.id === d.sans)!.stack);
  root.dataset.theme = d.theme;
  root.dataset.panel = d.panel;
  root.dataset.radius = d.radius;
  root.dataset.bg = d.bgImage ? "image" : d.effect;
  root.dataset.motion = d.motion;
  root.dataset.tile = d.tile;
  // 亮色强调（琥珀、浅绿、暖黄）上白字对比度不到 3:1，改用深色字
  root.dataset.onAccent = contrast("#ffffff", c.accent) < 3 ? "dark" : "light";
  applyZoom(d.scale);
}

export function setDesign(patch: Partial<Design>, syncHud = true) {
  current = { ...current, ...patch };
  try {
    localStorage.setItem(KEY, JSON.stringify(current));
  } catch {
    // 图片太大存不下时只在本次生效
  }
  applyDesign(current);
  listeners.forEach((f) => f());
  if (syncHud) syncDesignToConsumer(current);
}

export function useDesign(): Design {
  return useSyncExternalStore(
    (f) => {
      listeners.add(f);
      return () => listeners.delete(f);
    },
    () => current,
  );
}

/** 卡片上的鼠标聚光：把指针位置写进 CSS 变量，.spot::before 用它画光斑 */
export function spot(e: ReactPointerEvent<HTMLElement>) {
  const el = e.currentTarget;
  const r = el.getBoundingClientRect();
  el.style.setProperty("--mx", `${e.clientX - r.left}px`);
  el.style.setProperty("--my", `${e.clientY - r.top}px`);
}

/** 把本地图片压到最长边 1920、JPEG，存得进 localStorage */
export function shrinkImage(file: File, maxSide = 1920): Promise<string> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      const k = Math.min(1, maxSide / Math.max(img.width, img.height));
      const cv = document.createElement("canvas");
      cv.width = Math.round(img.width * k);
      cv.height = Math.round(img.height * k);
      cv.getContext("2d")!.drawImage(img, 0, 0, cv.width, cv.height);
      URL.revokeObjectURL(url);
      resolve(cv.toDataURL("image/jpeg", 0.82));
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error("读不了这张图片"));
    };
    img.src = url;
  });
}

applyDesign(current);
