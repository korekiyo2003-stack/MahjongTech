// 设计库：配色主题、面板质感、背景特效和背景图片。只存在 localStorage，不碰后端设置。
import { useSyncExternalStore, type PointerEvent as ReactPointerEvent } from "react";

import { HUD_THEMES, type ThemeColors } from "./themes";

/** 设计库里放出来的几套 */
const PICK = ["riichi", "tokyo-night", "rose-pine", "kanagawa", "synthwave", "github-dark"];
export const THEMES = HUD_THEMES.filter((t) => PICK.includes(t.id));

export type EffectId = "none" | "grid" | "aurora" | "sakura" | "stars" | "fireflies";

export const EFFECTS: { id: EffectId; name: string; note: string }[] = [
  { id: "none", name: "纯色", note: "没有背景" },
  { id: "grid", name: "点阵网格", note: "跟着鼠标亮起" },
  { id: "aurora", name: "极光", note: "缓慢飘动的光斑" },
  { id: "sakura", name: "樱花飘落", note: "花瓣和阵风" },
  { id: "stars", name: "星空", note: "星点和流星" },
  { id: "fireflies", name: "萤火", note: "慢慢游动的光点" },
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
  { id: "default", name: "默认", note: "靛蓝 · 点阵 · 终端", patch: { theme: "riichi", effect: "grid", panel: "terminal", radius: "round", intensity: 0.6, accent: null } },
  { id: "sakura-night", name: "夜樱", note: "Rosé Pine · 樱花 · 玻璃", patch: { theme: "rose-pine", effect: "sakura", panel: "glass", radius: "round", intensity: 0.6, accent: null } },
  { id: "ukiyoe", name: "浮世绘", note: "Kanagawa · 萤火 · 玻璃", patch: { theme: "kanagawa", effect: "fireflies", panel: "glass", radius: "round", intensity: 0.65, accent: null } },
  { id: "minimal", name: "极简", note: "GitHub Dark · 纯色 · 实体", patch: { theme: "github-dark", effect: "none", panel: "solid", radius: "round", intensity: 0.6, accent: null } },
  { id: "cyber", name: "霓虹", note: "Synthwave · 星空 · 玻璃", patch: { theme: "synthwave", effect: "stars", panel: "glass", radius: "sharp", intensity: 0.7, accent: null } },
  { id: "tokyo", name: "东京夜", note: "Tokyo Night · 极光 · 玻璃", patch: { theme: "tokyo-night", effect: "aurora", panel: "glass", radius: "round", intensity: 0.6, accent: null } },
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
const KEY = "mahjongtech.design";
let current: Design = load();
const listeners = new Set<() => void>();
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

const VAR: Record<keyof ThemeColors, string> = {
  canvas: "--color-canvas", surface: "--color-surface", raised: "--color-raised", inset: "--color-inset",
  line: "--color-line", lineSoft: "--color-line-soft", ink: "--color-ink", ink2: "--color-ink-2", ink3: "--color-ink-3",
  ink4: "--color-ink-4", accent: "--color-accent", accentHi: "--color-accent-hi", accentSoft: "--color-accent-soft",
  accent2: "--color-accent-2",
};

/** 主题色 + 自定义强调色合成后的最终色板 */
export function paletteOf(d: Design): ThemeColors {
  const c = THEMES.find((t) => t.id === d.theme)!.colors;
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

export function setDesign(patch: Partial<Design>) {
  current = { ...current, ...patch };
  try {
    localStorage.setItem(KEY, JSON.stringify(current));
  } catch {
    // 图片太大存不下时只在本次生效
  }
  applyDesign(current);
  listeners.forEach((f) => f());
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
