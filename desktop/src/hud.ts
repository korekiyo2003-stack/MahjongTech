// HUD 皮肤库的设置：形态、布局、配色、牌面和显示哪些内容。只存在本机浏览器数据里。
import { useSyncExternalStore, type CSSProperties } from "react";
import { MONO_FONTS, SANS_FONTS, contrast, mixHex, useDesign, type MonoFont, type PanelStyle, type Radius, type SansFont, type TileSkin } from "./design";
import { HUD_THEMES } from "./themes";

export type HudStyleId = "classic" | "cyber" | "ink" | "minimal" | "glass_pro";
export type HudLayout = 1 | 2 | 3;
export type HudPart = "scores" | "dora" | "hand" | "others" | "rivers" | "shanten" | "advice" | "candidates";

export interface HudSkin {
  theme: string;
  panel: PanelStyle;
  radius: Radius;
  tile: TileSkin;
  mono: MonoFont;
  sans: SansFont;
}
export interface HudPrefs {
  style: HudStyleId;
  layout: HudLayout;
  /** true = 跟随「设计库」；false = 用下面这套独立皮肤 */
  follow: boolean;
  skin: HudSkin;
  opacity: number;
  show: Record<HudPart, boolean>;
  /** 自动播放时每一步停多少毫秒 */
  pace: number;
}

export const DEFAULT_HUD: HudPrefs = {
  style: "classic",
  layout: 3,
  follow: true,
  skin: { theme: "tokyo-night", panel: "glass", radius: "round", tile: "ivory", mono: "cascadia-mono", sans: "segoe" },
  opacity: 0.94,
  show: { scores: true, dora: true, hand: true, others: false, rivers: true, shanten: true, advice: true, candidates: true },
  pace: 900,
};

const KEY = "mahjongtech.hud";
function load(): HudPrefs {
  try {
    const r = JSON.parse(localStorage.getItem(KEY) || "{}");
    const d = { ...DEFAULT_HUD, ...r, skin: { ...DEFAULT_HUD.skin, ...r.skin }, show: { ...DEFAULT_HUD.show, ...r.show } } as HudPrefs;
    if (!HUD_THEMES.some((t) => t.id === d.skin.theme)) d.skin.theme = DEFAULT_HUD.skin.theme;
    if (![1, 2, 3].includes(d.layout)) d.layout = DEFAULT_HUD.layout;
    return d;
  } catch {
    return DEFAULT_HUD;
  }
}
let current = load();
const listeners = new Set<() => void>();

export type HudPatch = Partial<Omit<HudPrefs, "skin" | "show">> & { skin?: Partial<HudSkin>; show?: Partial<Record<HudPart, boolean>> };
export function setHud(p: HudPatch) {
  current = { ...current, ...p, skin: { ...current.skin, ...p.skin }, show: { ...current.show, ...p.show } };
  localStorage.setItem(KEY, JSON.stringify(current));
  listeners.forEach((f) => f());
}
export function useHud(): HudPrefs {
  return useSyncExternalStore(
    (f) => {
      listeners.add(f);
      return () => listeners.delete(f);
    },
    () => current,
  );
}

/** 最终生效的皮肤：样式变量和属性直接挂在 HUD 外壳上，不影响主界面 */
export function useHudSkin() {
  const prefs = useHud();
  const d = useDesign();
  const skin: HudSkin = prefs.follow ? { theme: d.theme, panel: d.panel, radius: d.radius, tile: d.tile, mono: d.mono, sans: d.sans } : prefs.skin;
  const theme = HUD_THEMES.find((t) => t.id === skin.theme) ?? HUD_THEMES[0];
  const accent = prefs.follow ? d.accent : null;
  const c = accent ? { ...theme.colors, accent, accentHi: mixHex(accent, "#ffffff", 0.16), accentSoft: mixHex(accent, "#ffffff", 0.48) } : theme.colors;
  return {
    prefs,
    skin,
    theme,
    attrs: { "data-hud": prefs.style, "data-hud-panel": skin.panel, "data-tile": skin.tile },
    style: {
      "--color-canvas": c.canvas,
      "--color-surface": c.surface,
      "--color-raised": c.raised,
      "--color-inset": c.inset,
      "--color-line": c.line,
      "--color-line-soft": c.lineSoft,
      "--color-ink": c.ink,
      "--color-ink-2": c.ink2,
      "--color-ink-3": c.ink3,
      "--color-ink-4": c.ink4,
      "--color-accent": c.accent,
      "--color-accent-hi": c.accentHi,
      "--color-accent-soft": c.accentSoft,
      "--color-accent-2": c.accent2,
      "--hud-alpha": `${Math.round(prefs.opacity * 100)}%`,
      "--hud-r": skin.radius === "sharp" ? "4px" : "16px",
      "--hud-rc": skin.radius === "sharp" ? "3px" : "11px",
      "--hud-on": contrast("#ffffff", c.accent) < 3 ? "#11131a" : "#ffffff",
      "--font-mono": MONO_FONTS.find((f) => f.id === skin.mono)!.stack,
      fontFamily: SANS_FONTS.find((f) => f.id === skin.sans)!.stack,
      color: c.ink,
    } as CSSProperties,
  };
}
