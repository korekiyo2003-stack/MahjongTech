import type { HudDesignConfig, HudPreferences, HudStyleId } from "./types";

export interface Palette {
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
  accent2: string;
}

export const DESIGN_THEMES: Record<string, { name: string; colors: Palette }> = {
  riichi: {
    name: "Riichi 靛蓝",
    colors: {
      canvas: "#1a1d29", surface: "#242837", raised: "#2c3143", inset: "#1e2130", line: "#323850", lineSoft: "#2a2f42",
      ink: "#e2e4ee", ink2: "#a9aec4", ink3: "#878da6", ink4: "#5c627b",
      accent: "#6366f1", accentHi: "#7c7ff5", accentSoft: "#a5a8fb", accent2: "#38bdf8",
    },
  },
  "tokyo-night": {
    name: "Tokyo Night",
    colors: {
      canvas: "#16161e", surface: "#1f2335", raised: "#292e42", inset: "#1a1b26", line: "#3b4261", lineSoft: "#292e42",
      ink: "#c0caf5", ink2: "#a9b1d6", ink3: "#737aa2", ink4: "#565f89",
      accent: "#7aa2f7", accentHi: "#89b4fa", accentSoft: "#b4c8fb", accent2: "#bb9af7",
    },
  },
  dracula: {
    name: "Dracula",
    colors: {
      canvas: "#21222c", surface: "#282a36", raised: "#343746", inset: "#1e1f29", line: "#44475a", lineSoft: "#363848",
      ink: "#f8f8f2", ink2: "#c9c9d6", ink3: "#8b8fb3", ink4: "#6272a4",
      accent: "#bd93f9", accentHi: "#caa6fa", accentSoft: "#dcc5fc", accent2: "#ff79c6",
    },
  },
  nord: {
    name: "Nord",
    colors: {
      canvas: "#272c36", surface: "#2e3440", raised: "#3b4252", inset: "#2a2f3a", line: "#4c566a", lineSoft: "#3b4252",
      ink: "#eceff4", ink2: "#d8dee9", ink3: "#9aa5b8", ink4: "#6b778d",
      accent: "#81a1c1", accentHi: "#88c0d0", accentSoft: "#a9cfdc", accent2: "#8fbcbb",
    },
  },
  catppuccin: {
    name: "Catppuccin Mocha",
    colors: {
      canvas: "#181825", surface: "#1e1e2e", raised: "#313244", inset: "#11111b", line: "#45475a", lineSoft: "#313244",
      ink: "#cdd6f4", ink2: "#bac2de", ink3: "#7f849c", ink4: "#6c7086",
      accent: "#cba6f7", accentHi: "#d5b8f9", accentSoft: "#e2cffb", accent2: "#89dceb",
    },
  },
  "rose-pine": {
    name: "Rosé Pine",
    colors: {
      canvas: "#191724", surface: "#1f1d2e", raised: "#26233a", inset: "#16141f", line: "#403d52", lineSoft: "#2a273f",
      ink: "#e0def4", ink2: "#c4c1dc", ink3: "#908caa", ink4: "#6e6a86",
      accent: "#c4a7e7", accentHi: "#d0b8ec", accentSoft: "#e0d0f3", accent2: "#ebbcba",
    },
  },
  gruvbox: {
    name: "Gruvbox",
    colors: {
      canvas: "#1d2021", surface: "#282828", raised: "#3c3836", inset: "#1d2021", line: "#504945", lineSoft: "#3c3836",
      ink: "#ebdbb2", ink2: "#d5c4a1", ink3: "#a89984", ink4: "#7c6f64",
      accent: "#fe8019", accentHi: "#fe9a4a", accentSoft: "#fabd2f", accent2: "#8ec07c",
    },
  },
  synthwave: {
    name: "Synthwave '84",
    colors: {
      canvas: "#1e1a2b", surface: "#262335", raised: "#34294f", inset: "#1a1626", line: "#495495", lineSoft: "#342e52",
      ink: "#f4eefa", ink2: "#d4c6ec", ink3: "#a08fc2", ink4: "#6d5f94",
      accent: "#ff7edb", accentHi: "#ff9ae3", accentSoft: "#ffc2ee", accent2: "#36f9f6",
    },
  },
  phosphor: {
    name: "磷光绿屏",
    colors: {
      canvas: "#070d09", surface: "#0d1610", raised: "#142219", inset: "#09110c", line: "#1f3a27", lineSoft: "#16291d",
      ink: "#c8fad3", ink2: "#8fe0a3", ink3: "#57a96c", ink4: "#3b7449",
      accent: "#33ff88", accentHi: "#66ffa6", accentSoft: "#a3ffc8", accent2: "#a3e635",
    },
  },
  amber: {
    name: "琥珀 CRT",
    colors: {
      canvas: "#110c06", surface: "#1a130a", raised: "#261c0f", inset: "#140e07", line: "#4a3517", lineSoft: "#33250f",
      ink: "#ffe2b0", ink2: "#f5c27a", ink3: "#b8894a", ink4: "#7d5d31",
      accent: "#ffb000", accentHi: "#ffc23d", accentSoft: "#ffd885", accent2: "#ff7a3d",
    },
  },
  solarized: {
    name: "Solarized Dark",
    colors: {
      canvas: "#00212b", surface: "#002b36", raised: "#073642", inset: "#00252f", line: "#174956", lineSoft: "#0a3a47",
      ink: "#eee8d5", ink2: "#b6bfbd", ink3: "#839496", ink4: "#5f777e",
      accent: "#268bd2", accentHi: "#3c9ade", accentSoft: "#8cc4ec", accent2: "#2aa198",
    },
  },
  monokai: {
    name: "Monokai",
    colors: {
      canvas: "#1e1f1a", surface: "#272822", raised: "#34352d", inset: "#21221c", line: "#49483e", lineSoft: "#3a3b32",
      ink: "#f8f8f2", ink2: "#cfcfc2", ink3: "#90908a", ink4: "#75715e",
      accent: "#f92672", accentHi: "#fa4a8a", accentSoft: "#fc94ba", accent2: "#a6e22e",
    },
  },
  "one-dark": {
    name: "One Dark",
    colors: {
      canvas: "#21252b", surface: "#282c34", raised: "#2f343e", inset: "#1e2227", line: "#3e4451", lineSoft: "#313640",
      ink: "#e6e9ef", ink2: "#abb2bf", ink3: "#7f848e", ink4: "#5c6370",
      accent: "#61afef", accentHi: "#78baf1", accentSoft: "#b0d7f7", accent2: "#c678dd",
    },
  },
  everforest: {
    name: "Everforest",
    colors: {
      canvas: "#232a2e", surface: "#2d353b", raised: "#343f44", inset: "#272e33", line: "#475258", lineSoft: "#3d484d",
      ink: "#d3c6aa", ink2: "#b9b29c", ink3: "#859289", ink4: "#6c7a73",
      accent: "#a7c080", accentHi: "#b5cb93", accentSoft: "#d3e0bd", accent2: "#e69875",
    },
  },
  kanagawa: {
    name: "Kanagawa",
    colors: {
      canvas: "#16161d", surface: "#1f1f28", raised: "#2a2a37", inset: "#191920", line: "#363646", lineSoft: "#2a2a37",
      ink: "#dcd7ba", ink2: "#c8c093", ink3: "#9a9682", ink4: "#727169",
      accent: "#7e9cd8", accentHi: "#91abde", accentSoft: "#bccbec", accent2: "#d27e99",
    },
  },
  "github-dark": {
    name: "GitHub Dark",
    colors: {
      canvas: "#010409", surface: "#0d1117", raised: "#161b22", inset: "#090c10", line: "#30363d", lineSoft: "#21262d",
      ink: "#e6edf3", ink2: "#c9d1d9", ink3: "#8b949e", ink4: "#6e7681",
      accent: "#2f81f7", accentHi: "#4493f8", accentSoft: "#79c0ff", accent2: "#3fb950",
    },
  },
  "ayu-mirage": {
    name: "Ayu Mirage",
    colors: {
      canvas: "#1a1f29", surface: "#1f2430", raised: "#2a3040", inset: "#1b202a", line: "#343b4d", lineSoft: "#2a3040",
      ink: "#e6e4dc", ink2: "#cccac2", ink3: "#8a9199", ink4: "#707a8c",
      accent: "#ffcc66", accentHi: "#ffd580", accentSoft: "#ffe3a8", accent2: "#73d0ff",
    },
  },
};

export const HUD_STYLE_PRESETS: Array<{
  id: HudStyleId;
  name: string;
  badge: string;
  desc: string;
  fallbackTheme: string;
}> = [
  { id: "classic", name: "经典双栏", badge: "ORIGINAL", desc: "保留原版双栏分析结构与牌河", fallbackTheme: "riichi" },
  { id: "cyber", name: "赛博战术舱", badge: "TACTICAL", desc: "突出推荐出牌主视窗与霓虹边框", fallbackTheme: "synthwave" },
  { id: "ink", name: "和风玄墨", badge: "WAFUU", desc: "浮世绘沉稳墨底、朱砂标牌与和纸质感", fallbackTheme: "kanagawa" },
  { id: "minimal", name: "极简轻浮窗", badge: "MINIMAL", desc: "最窄低遮挡，只留手牌、建议、风险与策略", fallbackTheme: "github-dark" },
  { id: "glass_pro", name: "毛玻璃透视", badge: "FROST", desc: "半透明磨砂景深，与牌桌融为一体", fallbackTheme: "tokyo-night" },
];

export const TILE_SKIN_COLORS: Record<string, { face: string; ink: string; edge: string; accent: string }> = {
  ivory: { face: "#f3efe4", ink: "#1f2937", edge: "#d6ceb9", accent: "#059669" },
  celadon: { face: "#ebf5f5", ink: "#134e4a", edge: "#99d5d2", accent: "#0f766e" },
  vermilion: { face: "#faf0ec", ink: "#451a12", edge: "#e2a999", accent: "#b91c1c" },
  ink: { face: "#262b38", ink: "#f1f5f9", edge: "#475569", accent: "#fbbf24" },
};

const MONO_STACKS: Record<string, string> = {
  "cascadia-mono": '"Cascadia Mono", Consolas, "Microsoft YaHei UI", monospace',
  "cascadia-code": '"Cascadia Code", "Cascadia Mono", Consolas, "Microsoft YaHei UI", monospace',
  consolas: 'Consolas, "Cascadia Mono", "Microsoft YaHei UI", monospace',
};

const SANS_STACKS: Record<string, string> = {
  segoe: '"Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif',
  yahei: '"Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", system-ui, sans-serif',
  dengxian: 'DengXian, "等线", "Segoe UI", "Microsoft YaHei UI", system-ui, sans-serif',
};

function mixHex(a: string, b: string, t: number): string {
  const parse = (h: string) => {
    const n = parseInt(h.replace("#", "").slice(0, 6), 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  };
  try {
    const x = parse(a);
    const y = parse(b);
    return (
      "#" +
      x
        .map((v, i) => Math.round(Math.max(0, Math.min(255, v + (y[i] - v) * t))).toString(16).padStart(2, "0"))
        .join("")
    );
  } catch {
    return a;
  }
}

export function resolveHudSkinConfig(
  prefs: HudPreferences,
  designOverride?: HudDesignConfig | null,
): { skinMode: "follow_console" | "custom"; skin: HudDesignConfig } {
  const skinMode: "follow_console" | "custom" =
    prefs.skin_mode === "custom" || (prefs.skin_mode == null && prefs.sync_design_library === false)
      ? "custom"
      : "follow_console";
  const skin =
    skinMode === "custom"
      ? (prefs.hud_skin || prefs.design || {})
      : (designOverride || prefs.design || {});
  return { skinMode, skin };
}

export function applyHudThemeToDocument(prefs: HudPreferences, designOverride?: HudDesignConfig | null) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  const hudStyle = prefs.hud_style || "classic";
  const { skinMode, skin: d } = resolveHudSkinConfig(prefs, designOverride);
  const useSkinTokens = skinMode === "follow_console" || Boolean(prefs.hud_skin);
  const preset = HUD_STYLE_PRESETS.find((s) => s.id === hudStyle) ?? HUD_STYLE_PRESETS[0];

  const themeKey = useSkinTokens && d.theme && DESIGN_THEMES[d.theme] ? d.theme : preset.fallbackTheme;
  const basePalette = (DESIGN_THEMES[themeKey] ?? DESIGN_THEMES.riichi).colors;
  const customAccent = useSkinTokens && d.accent && /^#[0-9a-f]{6}$/i.test(d.accent) ? d.accent : null;
  const p: Palette = customAccent
    ? {
        ...basePalette,
        accent: customAccent,
        accentHi: mixHex(customAccent, "#ffffff", 0.16),
        accentSoft: mixHex(customAccent, "#ffffff", 0.45),
      }
    : basePalette;

  root.style.setProperty("--color-canvas", p.canvas);
  root.style.setProperty("--color-surface", p.surface);
  root.style.setProperty("--color-raised", p.raised);
  root.style.setProperty("--color-inset", p.inset);
  root.style.setProperty("--color-line", p.line);
  root.style.setProperty("--color-line-soft", p.lineSoft);
  root.style.setProperty("--color-ink", p.ink);
  root.style.setProperty("--color-ink-2", p.ink2);
  root.style.setProperty("--color-ink-3", p.ink3);
  root.style.setProperty("--color-ink-4", p.ink4);
  root.style.setProperty("--color-accent", p.accent);
  root.style.setProperty("--color-accent-hi", p.accentHi);
  root.style.setProperty("--color-accent-soft", p.accentSoft);
  root.style.setProperty("--color-accent-2", p.accent2);

  if (useSkinTokens && d.mono && MONO_STACKS[d.mono]) {
    root.style.setProperty("--font-mono", MONO_STACKS[d.mono]);
  }
  if (useSkinTokens && d.sans && SANS_STACKS[d.sans]) {
    root.style.setProperty("--font-sans", SANS_STACKS[d.sans]);
  }

  const panel = useSkinTokens && d.panel ? d.panel : hudStyle === "glass_pro" || hudStyle === "cyber" ? "glass" : hudStyle === "ink" ? "solid" : "terminal";
  const radius = useSkinTokens && d.radius ? d.radius : "round";
  const tile = useSkinTokens && d.tile ? d.tile : hudStyle === "ink" ? "vermilion" : "ivory";
  const tileColors = TILE_SKIN_COLORS[tile] ?? TILE_SKIN_COLORS.ivory;

  root.style.setProperty("--tile-face", tileColors.face);
  root.style.setProperty("--tile-ink", tileColors.ink);
  root.style.setProperty("--tile-edge", tileColors.edge);
  root.style.setProperty("--tile-accent", tileColors.accent);
  root.style.setProperty("--hud-radius", radius === "sharp" ? "4px" : "16px");
  root.style.setProperty("--hud-card-radius", radius === "sharp" ? "3px" : "12px");

  root.dataset.hudStyle = hudStyle;
  root.dataset.skinMode = skinMode;
  root.dataset.panel = panel;
  root.dataset.radius = radius;
  root.dataset.tile = tile;
  root.dataset.theme = themeKey;
}
