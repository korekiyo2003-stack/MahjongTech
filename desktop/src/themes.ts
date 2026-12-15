// 配色。HUD 皮肤库用全部，设计库只用其中几套（见 design.ts）。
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

export const HUD_THEMES: ThemePreset[] = [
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
