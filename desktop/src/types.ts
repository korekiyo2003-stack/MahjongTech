// 和 src-tauri 里各命令的返回值一一对应。
export type StepId = "env" | "cert" | "port" | "relay" | "game";
export type SvcStatus = "running" | "stopped" | "error";

export interface ServiceRow {
  id: StepId;
  status: SvcStatus;
  port: number | null;
  pid: number | null;
  started_ms: number | null;
  message: string;
  latency_ms: number | null;
}
export interface Status {
  services: ServiceRow[];
  /** 证书已经装进系统；网页版用不到 */
  trusted: boolean;
  /** 中继已收到真实雀魂连接（修复 P1-06：区分程序已打开与游戏已连接） */
  relay_connected?: boolean;
  /** 雀魂在中继之前已打开、尚未接入中继 */
  game_needs_restart?: boolean;
  /** 中继端口现在被谁占着；ours = 就是本程序的皮肤中继 */
  owner: { port: number; pid: number; name: string; ours: boolean } | null;
  checked_ms: number;
}

export type StepRunState = "pending" | "running" | "ok" | "failed" | "skipped";
export interface ChainStep {
  id: StepId;
  state: StepRunState;
  detail: string;
  ms: number | null;
}
export interface ChainState {
  op: "" | "up" | "down" | "start" | "stop";
  step: StepId | null;
  running: boolean;
  started_ms: number;
  finished_ms: number | null;
  ok: boolean | null;
  partial?: boolean;
  failed: StepId | null;
  steps: ChainStep[];
  error: string | null;
  hud_status?: string | null;
  hud_error?: string | null;
}
export interface StartupRecord {
  ms: number;
  ok: boolean;
  at: number;
  op: string;
  detail: string;
}
export interface LogFile {
  path: string;
  modified_ms: number | null;
  lines: string[];
}

export interface Settings {
  port: number;
  /** true = 用浏览器玩网页版；false = Steam 客户端 */
  web: boolean;
  mirror: "auto" | "official" | "cn";
  route: "auto" | "cn_a" | "cn_b" | "overseas";
  game: string;
  site: string;
  launch_game: boolean;
  auto_up: boolean;
  /** true = 自动下载新版，下次打开时换上 */
  auto_update: boolean;
  start_menu: boolean;
  exit: "ask" | "quit" | "minimize";
  hide_male: boolean;
  hide_female: boolean;
  random_star_char: boolean;
  random_all_char: boolean;
  collect_replays: boolean;
}

export interface RuntimePart {
  id: "python" | "relay" | "review" | "hud" | "scripts";
  name: string;
  about: string;
  state: "ok" | "missing" | "broken" | "working";
  detail: string;
}

export interface EnvCenterItem {
  id: string;
  tier: "A" | "B" | "C";
  category: "base" | "ai" | "hud" | "service";
  name: string;
  purpose: string;
  required: boolean;
  blocked_by?: string;
  status: "ok" | "error" | "warn" | "skip" | "working";
  level: string;
  installed_version: string;
  required_version: string;
  path: string;
  bytes: number;
  detail: string;
  error_code: string;
  action: string;
  checked_ms: number;
}

export interface EnvNoticeGroup {
  tier: "A" | "B" | "C";
  title: string;
  items: {
    id: string;
    name: string;
    version: string;
    platform: string;
    purpose: string;
    source: string;
    action: string;
  }[];
}

export interface EnvSnapshot {
  id: string;
  at: number;
  app_version: string;
  note: string;
  ready_to_launch: boolean;
  required_ok: number;
  required_total: number;
}

export interface EnvCenterScan {
  scan_id: number;
  checked_ms: number;
  elapsed_ms: number;
  deep: boolean;
  app_version: string;
  summary: {
    required_ok: number;
    required_total: number;
    error_count: number;
    warn_count: number;
    ready_to_launch: boolean;
    root_causes: string[];
    mode_label: string;
    external_python: boolean;
    python_diagnosis?: RuntimeState["python_diagnosis"];
    runtime_states?: RuntimePart["state"][];
    download_bytes: number;
    install_bytes: number;
    hud_port: number;
    relay_port: number;
  };
  notice: {
    app_version: string;
    platform: string;
    summary: string;
    groups: EnvNoticeGroup[];
  };
  system: {
    os_name: string;
    os_display: string;
    os_build: string;
    arch: string;
    cpu_cores: number;
    mem_total_mb: number;
    mem_avail_mb: number;
    home: string;
    free_mb: number;
    write_ok: boolean;
    non_ascii_or_space_path: boolean;
    webview2_version: string;
    gpu: { has_nvidia: boolean; name: string; driver: string; vram_total_mb: number; vram_free_mb: number; backend: string };
    system_pythons: string[];
  };
  items: EnvCenterItem[];
  snapshots: EnvSnapshot[];
  hud_state: {
    running: boolean;
    backend_running: boolean;
    backend_port?: number;
    window_mode?: string;
    port_conflict?: boolean;
    execution_mode?: "simulation" | "real" | null;
    estop?: boolean | null;
  };
}
export interface RuntimeState {
  running: boolean;
  parts: RuntimePart[];
  python_diagnosis?: { message: string; missing: string[] } | null;
  done: number;
  total: number;
  size: number;
  source: string;
  folder: string;
  /** 选过、现在找不到的安装位置 */
  lost: string | null;
  free: number | null;
  default: boolean;
  error: string | null;
}
export interface RecoverState {
  running: boolean;
  items: { id: string; name: string; state: "running" | "ok" | "fixed" | "ask" | "bad"; detail: string }[];
}
export interface MovePlan {
  to: string;
  from: string;
  bytes: number;
  free: number;
  /** 里面已经有一套，直接接着用 */
  adopt: boolean;
  removable: boolean;
}
export interface Installed {
  hud?: boolean;
  id: string;
  title: string;
  sha256: string;
  bytes: number;
  use: "review" | "file";
  players: number;
  path: string;
}
export interface Snapshot {
  settings: Settings;
  chain: ChainState;
  status: Status;
  runtime: RuntimeState;
  models: Installed[];
  version: string;
}

// ------------------------------------------------------------------ 公告、广告位、新闻、免费模型
export type Lang = "zh" | "ja" | "en";
export type Level = "info" | "update" | "warn";
export type NewsCat = "official" | "soul" | "match" | "mahjong";
/** 译文：[标题, 正文] */
export type Tr = Partial<Record<Lang, [string, string]>> | null;

export interface Post {
  id: string;
  at: number;
  updated: number;
  title: string;
  text: string;
  link: string;
  until: number;
  /** 图片的 sha256，用 picture 命令取 */
  image?: string;
  level?: Level;
  pin?: boolean;
  tr: Tr;
}
export interface ModelPost extends Post {
  urls: string[];
  sha256: string;
  bytes: number;
  file: string;
  version: string;
  players: number;
  license: string;
  use: "review" | "file";
}
export interface News {
  id: string;
  cat: NewsCat;
  tag: string;
  lang: Lang;
  title: string;
  summary: string;
  link: string;
  image: string;
  source: string;
  at: number;
  tr: Tr;
}
export interface UpdateState {
  now: string;
  latest: string;
  newer: boolean;
  notes: string | null;
  /** 发放过的版本，新的在前 */
  history: { version: string; notes: string; at: number }[];
  /** 皮肤中继开着，更新时会先停掉 */
  relay: boolean;
  bytes: number | null;
  /** 已经下载好、等着换上的版本 */
  ready: string | null;
  busy: boolean;
  done: number;
  /** 换上过但没打开成的版本 */
  failed: string;
  error: string;
  /** 站内一键升级向导当前阶段 */
  stage?: "" | "checking" | "downloading" | "verifying" | "stopping" | "installing" | "restarting" | "error";
  stage_detail?: string;
}

export interface Board {
  at: number;
  refreshed: number;
  settings: { contact?: string; adHint?: string; group?: string };
  notices: Post[];
  ads: Post[];
  models: ModelPost[];
  news: News[];
  /** 支持作者：群主没打开时是 null，旧的缓存里没有这一项 */
  support?: Support | null;
}
export interface Support {
  title: string;
  text: string;
  link: string;
  linkText: string;
  pics: { sha: string; label: string }[];
  updated: number;
}

// ------------------------------------------------------------------ 牌谱
export interface ReplayItem {
  path: string;
  name: string;
  folder: string;
  folder_label: string;
  size: number;
  mtime_ms: number;
  reviewed_seats: number[];
  seat?: number;
  room?: string;
  names?: string[];
}
export interface ReplayList {
  replays_dir: string;
  items: ReplayItem[];
  /** 复盘用的模型名；还没下载就是 null */
  engine: string | null;
  engine_id: string;
}
export interface ReviewTop {
  action: string;
  label: string;
  prob: number;
  q: number;
}

export interface ReviewDecision {
  id: number;
  kind: "turn" | "call";
  kyoku: string;
  junme: number;
  trigger: string;
  draw?: string | null;
  from?: number;
  discard?: string;
  actual: string;
  actual_label: string;
  best: string;
  best_label: string;
  match: boolean;
  best_prob: number;
  actual_prob: number | null;
  q_loss: number | null;
  hand: string[];
  shanten: number | null;
  shanten_after_actual: number | null;
  shanten_after_best: number | null;
  top: ReviewTop[];
  event_index: number;
  skipped_events: number;
}

export interface ReviewKyoku {
  kyoku: string;
  oya: number;
  delta: number;
  result: string;
}

export interface Review {
  version: number;
  file: string;
  file_name: string;
  seat: number;
  engine: string;
  analyzed_ms: number;
  elapsed_ms: number;
  event_count: number;
  kyokus: ReviewKyoku[];
  summary: {
    decisions: number;
    matched: number;
    match_rate: number | null;
    turn_decisions: number;
    call_decisions: number;
    total_q_loss: number;
    drift_events: number;
  };
  worst: number[];
  decisions: ReviewDecision[];
  from_cache: boolean;
}

/** riichi_review.py stats：一局牌谱里某个座位的战术计数 */
export interface GameTactics {
  name: string;
  path: string;
  folder: string;
  mtime_ms: number;
  complete: boolean;
  kyoku: number;
  win: number;
  tsumo: number;
  ron: number;
  dealin: number;
  riichi: number;
  riichi_win: number;
  call_kyoku: number;
  call_win: number;
  draw: number;
  draw_tenpai: number;
  draw_known: number;
  win_points: number;
  dealin_points: number;
  win_junme: number;
  oya_kyoku: number;
  oya_win: number;
  final_score: number | null;
  rank: number | null;
}

export type TacticsTotal = Omit<GameTactics, "name" | "path" | "folder" | "mtime_ms" | "complete" | "final_score" | "rank"> & {
  games: number;
  ranked_games: number;
  rank_dist: number[];
};

export interface TacticalStats {
  seat: number;
  folder: string | null;
  games: GameTactics[];
  total: TacticsTotal;
}

export type HudStyleId = "classic" | "cyber" | "ink" | "minimal" | "glass_pro";
export type HudWindowLayout = 1 | 2 | 3;
export type HudSkinMode = "follow_console" | "custom";
export type HudStartupMode = "clickable" | "smart_hover" | "passthrough";
export type HudCloseBehavior = "hide" | "minimize" | "quit";
export type HudDockPreset = "auto" | "right" | "split";

export interface HudLaunchConfig {
  startup_mode: HudStartupMode;
  close_behavior: HudCloseBehavior;
  dock_preset: HudDockPreset;
  auto_open_with_services: boolean;
}

export interface HudWatchConfig {
  show_scores_bar: boolean;
  show_dora: boolean;
  show_hand: boolean;
  show_rivers: boolean;
  show_shanten: boolean;
  show_tenpai_risk: boolean;
  show_defense: boolean;
  show_action_scores: boolean;
  show_efficiency: boolean;
  show_ev_ranking: boolean;
  show_controls: boolean;
  show_auto_next: boolean;
  show_anomalies: boolean;
}

export interface HudPreferences {
  schema?: number;
  hud_style: HudStyleId;
  window_layout: HudWindowLayout;
  skin_mode: HudSkinMode;
  sync_design_library: boolean;
  opacity: number;
  always_on_top: boolean;
  default_click_through: boolean;
  compact_mode: boolean;
  show_table_panel: boolean;
  design?: Record<string, unknown>;
  hud_skin?: Record<string, unknown>;
  launch?: HudLaunchConfig;
  watch?: HudWatchConfig;
  updated_ms?: number;
}
