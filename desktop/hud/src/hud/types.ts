export interface RankedOption {
  rank: number;
  action: string;
  tile?: string | null;
  q_raw: number;
  q_norm: number;
  probability: number;
  adjusted_score: number;
  expected_value: number;
  tile_efficiency?: number | null;
  shanten_after?: number | null;
  ukeire_after?: number | null;
  deal_in_risk: number;
}

export interface TileEfficiencyItem {
  tile: string;
  shanten_after: number;
  ukeire: number;
  effective_tiles: string[];
  efficiency_score: number;
}

export interface DecisionAnalysis {
  best_action?: string | null;
  mortal_best_action?: string | null;
  overridden_by_strategy?: boolean;
  action_scores: Record<
    string,
    {
      q_raw: number;
      q_norm: number;
      probability: number;
      adjusted_score: number;
      expected_value: number;
      deal_in_risk: number;
    }
  >;
  tile_efficiency: {
    shanten: number;
    current_ukeire: number;
    best_tile?: string | null;
    effective_tiles: string[];
    candidates: TileEfficiencyItem[];
  };
  expected_value: {
    best_action?: string | null;
    mortal_best_action?: string | null;
    overridden_by_strategy?: boolean;
    q_raw: number;
    q_norm: number;
    probability: number;
    expected_utility: number;
    deal_in_risk: number;
  };
  ranked_options: RankedOption[];
}

export interface SafeTileEntry {
  tile: string;
  base_tile?: string;
  deal_in_prob: number;
  safety_score: number;
  in_hand: boolean;
  q_norm?: number;
}

export interface DefenseEntry {
  rank: number;
  tile: string;
  action: string;
  deal_in_prob: number;
  safety_score: number;
  q_raw: number;
  q_norm: number;
  probability: number;
}

export interface RiskAnalysis {
  shanten: number;
  effective_ukeire: {
    count: number;
    tiles: string[];
    by_discard?: Record<string, unknown>;
  };
  safe_tiles: SafeTileEntry[];
  defense_ranking: DefenseEntry[];
  tenpai_by_seat: Record<string, number>;
  max_opponent_tenpai: number;
  table_danger_level: number;
}

export interface ControlState {
  owner: "script" | "autopilot" | "human";
  holder: string | null;
  label: string;
  since_ms: number | null;
  expires_ms: number | null;
  ttl_sec: number;
  last_revoked?: { client_id: string; reason: string; ts_ms: number } | null;
}

export interface MonitorAnomalyEntry {
  id?: string;
  code: string;
  severity: "warning" | "error" | string;
  message: string;
  active?: boolean;
  timestamp_ms?: number;
}

export interface MonitorAnomalyState {
  has_anomaly?: boolean;
  active?: MonitorAnomalyEntry[];
  recent?: MonitorAnomalyEntry[];
  counts?: Record<string, number>;
}

export interface HudDelaySample {
  delay_sec?: number;
  effective_delay_sec?: number;
  kind?: "normal" | "long_think" | string;
  kyoku_key?: string;
  timestamp?: number;
  cap_sec?: number | null;
}

export interface HudAutoNextErrorItem {
  code?: string;
  severity?: string;
  message?: string;
  timestamp_ms?: number;
  timestamp?: string;
}

export interface HudAutoNextState {
  cancel_pending?: boolean;
  enabled?: boolean;
  active?: boolean;
  tier?: "auto_highest" | "copper" | "silver" | "gold" | "jade" | "king" | string;
  players?: "4p" | "3p" | string;
  round_mode?: "east" | "south" | string;
  max_games?: number;
  settle_wait_sec?: number;
  phase?: string;
  active_tier?: string | null;
  tier_label?: string | null;
  eligible_tiers?: string[];
  tier_decisions?: Record<string, "Yes" | "No" | string>;
  downgraded?: boolean;
  downgrade_reason?: string | null;
  hero_level_id?: number | null;
  hero_level3_id?: number | null;
  hero_primary_level?: number | null;
  games_started?: number;
  games_finished?: number;
  last_screen?: string | null;
  last_confidence?: number;
  table_theme?: {
    color: string;
    confidence: number;
    brightness: number;
    samples: number;
    adapted: boolean;
  } | null;
  last_action?: string | null;
  last_error?: HudAutoNextErrorItem | null;
  abort_reason?: string | null;
  runtime_blocked_tiers?: string[];
  recent_errors?: HudAutoNextErrorItem[];
  error_log_path?: string;
}

export interface HudModelOption {
  id: string;
  name: string;
  family: "mortal" | "epsilon" | "unknown";
  players: number;
  runnable?: boolean;
  installed?: boolean;
  role?: string;
  version?: string;
  imported?: boolean;
}

export interface HudLiveModelInfo {
  id: string;
  name: string;
  family: "mortal" | "epsilon" | "unknown";
  players: number;
  available_models?: HudModelOption[];
  revision?: number;
  last_engine?: string | null;
  fallback?: string | null;
  config_warning?: string | null;
  performance?: { calls: number; failures: number; fallbacks: number; discarded: number; samples: number; p95_ms: number | null };
  warning?: string | null;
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

export interface HudDesignConfig {
  theme?: string;
  effect?: string;
  intensity?: number;
  panel?: "terminal" | "glass" | "solid" | string;
  radius?: "round" | "sharp" | string;
  bgImage?: string | null;
  hasBgImage?: boolean;
  bgDim?: number;
  bgBlur?: number;
  accent?: string | null;
  scale?: number;
  motion?: string;
  mono?: string;
  sans?: string;
  tile?: "ivory" | "celadon" | "vermilion" | "ink" | string;
}

export interface HudPreferences {
  schema?: number;
  hud_style: HudStyleId;
  window_layout: HudWindowLayout;
  skin_mode?: HudSkinMode;
  sync_design_library: boolean;
  opacity: number;
  always_on_top: boolean;
  default_click_through: boolean;
  compact_mode: boolean;
  show_table_panel: boolean;
  design?: HudDesignConfig;
  hud_skin?: HudDesignConfig;
  launch?: HudLaunchConfig;
  watch?: HudWatchConfig;
  updated_ms?: number;
}

export interface HudMonitorStatus {
  action_epoch?: number;
  retry_limit?: number;
  input_feedback?: Array<{action:string;status:string;result:string;reason:string;timestamp_ms:number}>;
  execution_mode?: "simulation" | "real";
  strategy?: string;
  available_strategies?: string[];
  live_model?: HudLiveModelInfo;
  last_delay?: HudDelaySample | null;
  auto_next?: HudAutoNextState | null;
  metrics?: {
    total_decisions?: number;
    avg_decision_latency_ms?: number;
    click_success_rate?: number | null;
    mortal_timeouts?: number;
    click_queue_fallbacks?: number;
  };
  anomalies?: MonitorAnomalyState;
}

export interface HudSnapshot {
  hud_link?: {
    round_sync_pending?: boolean;
    model_issue?: string | null;
    state: "no_window" | "no_proxy" | "no_heartbeat" | "syncing" | "idle" | "waiting" | "live";
    event_age_s: number | null;
  };
  hud_boot?: number;
  hud_revision?: number;
  server_ts_ms?: number;
  seq: number;
  event?: string;
  telemetry_source?: "live_relay" | "local_env";
  focus_seat: number;
  scores: number[];
  to_act: boolean;
  done: boolean;
  control: ControlState;
  guard?: { emergency_stopped: boolean; stop_reason?: string };
  observation?: {
    public_table?: {
      round_wind?: string;
      kyoku?: number;
      honba?: number;
      kyotaku?: number;
      oya?: number;
      turn?: number;
      remaining_wall?: number;
      dora_indicators?: string[];
    };
    own_hand?: {
      shanten?: number;
      waits?: string[];
    };
  } | null;
  live_table?: {
    hero_seat?: number;
    bakaze?: string;
    kyoku?: number;
    honba?: number;
    kyotaku?: number;
    oya?: number;
    scores?: number[];
    dora_markers?: string[];
    hero_hand?: string[];
    hero_tsumohai?: string | null;
    hero_melds?: Array<{ kind: string; pai?: string | null; consumed?: string[]; target?: number | null }>;
    discards?: string[][];
    melds?: Array<Array<{ kind: string; pai?: string | null; consumed?: string[]; target?: number | null }>>;
    hero_junme?: number;
    kyoku_active?: boolean;
    last_event_type?: string | null;
    last_event?: { type?: string; pai?: string; actor?: number } | null;
  } | null;
  decision_analysis?: DecisionAnalysis;
  risk_analysis?: RiskAnalysis;
  live_model?: HudLiveModelInfo;
  hud_preferences?: HudPreferences;
  monitor?: HudMonitorStatus;
  anomalies?: MonitorAnomalyState;
}

export interface OverlayBridgeState {
  alwaysOnTop: boolean;
  opacity: number;
  clickThrough: boolean;
  startupMode?: HudStartupMode;
  minimized?: boolean;
  hidden?: boolean;
  windowLayout?: HudWindowLayout;
  pane?: string;
}

export interface HudInteractiveRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface OverlayBridge {
  setAlwaysOnTop?: (enabled: boolean) => Promise<boolean>;
  setOpacity?: (value: number) => Promise<number>;
  setIgnoreMouseEvents?: (ignore: boolean) => Promise<boolean>;
  setStartupMode?: (mode: HudStartupMode) => Promise<HudStartupMode>;
  setInteractiveZoneHover?: (hovering: boolean) => void;
  setInteractiveRects?: (rects: HudInteractiveRect[]) => void;
  startDrag?: () => void;
  endDrag?: () => void;
  setNativePopupOpen?: (open: boolean) => void;
  setMinimized?: (minimized: boolean) => Promise<boolean>;
  hideWindow?: () => Promise<boolean>;
  showWindow?: () => Promise<boolean>;
  quitApp?: () => Promise<boolean>;
  setWindowLayout?: (layout: HudWindowLayout) => Promise<HudWindowLayout>;
  resetBounds?: () => Promise<boolean>;
  onStateChange?: (cb: (state: OverlayBridgeState) => void) => () => void;
  getState?: () => Promise<OverlayBridgeState>;
}

declare global {
  interface Window {
    hudOverlay?: OverlayBridge;
  }
}
