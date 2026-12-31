export type ServiceId = "mortal" | "research" | "relay";

export type ServiceStatus = "running" | "stopped" | "error";

export interface ServiceInfo {
  id: ServiceId;
  name: string;
  /** 一句话说明，例如“推理引擎” */
  role: string;
  port: number;
  status: ServiceStatus;
  pid: number | null;
  /** ISO 时间，未运行时为 null */
  startedAt: string | null;
  /** 异常时的说明 */
  message?: string;
  /** Mortal 在 WSL 里的 PID（pid 是 Windows 侧监听端口的进程） */
  wslPid?: number | null;
  /** 状态脚本测得的健康接口耗时（ms），没有 HTTP 健康接口的服务为 null */
  latencyMs?: number | null;
}

/** 中继皮肤显示开关（mhmp.yaml base 段，中继热加载） */
export interface SkinFlags {
  hide_male: boolean;
  random_star_char: boolean;
  male_count: number;
  star_total: number;
  star_female: number;
  relay_running: boolean;
}

/** human = 真人模式（中继只加载皮肤）；auto = 自动模式（中继接 Mortal 自动出牌） */
export type RelayMode = "human" | "auto";

export type LogLevel = "DEBUG" | "INFO" | "WARNING" | "ERROR";

export interface LogEntry {
  id: number;
  ts: string;
  service: ServiceId;
  level: LogLevel;
  message: string;
}

export type ServiceAction = "start" | "stop";

export interface HumanizeConfig {
  enable_idle_pause: boolean;
  idle_min_ms: number;
  idle_max_ms: number;
  think_jitter_ratio: number;
  between_games_delay_ms: number;
  between_games_jitter_ms: number;
}

export type ExecutionChannelType = "cdp" | "win32_sandbox" | "queue";

export interface ExecutionChannelInfo {
  channel_type: ExecutionChannelType;
  channel_label: string;
  target_layer: string;
  executor_mode: string;
  os_input: boolean;
  has_playwright_session: boolean;
  core_data_exists: boolean;
  data_dir?: string;
  notice: string;
}
