import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import type { Board, HudPreferences, Installed, LogFile, MovePlan, RecoverState, ReplayList, Review, RuntimeState, Settings, Snapshot, Status, StepId, TacticalStats, UpdateState } from "./types";

export interface Session {
  /** in = 已登录；wait = 登录过，但暂时连不上、有效期也到了；out = 未登录 */
  state: "in" | "wait" | "out";
  reason: string;
  qq: string;
  beat: number;
  left: number;
}

export const api = {
  login: (op: "enter" | "resume" | "beat" | "leave", qq = "") => invoke<Session>("login", { op, qq }),
  board: (fresh: boolean) => invoke<{ board: Board | null; offline: string | null }>("board", { fresh }),
  picture: (sha: string) => invoke<string>("picture", { sha }),
  open: (target: string) => invoke<void>("open_link", { target }),
  snapshot: () => invoke<Snapshot>("snapshot"),
  refresh: () => invoke<Status>("refresh"),
  save: (change: Partial<Settings>) => invoke<Settings>("save", { change }),
  run: (op: "up" | "down" | "start" | "stop", step?: StepId) => invoke<void>("run", { op, step: step ?? null }),
  readLog: (service: string, lines: number) => invoke<{ files: LogFile[] }>("read_log", { service, lines }),
  environment: (op: "check" | "fix" | "all" | "stop" | "cert" | "uncert") => invoke<RuntimeState>("environment", { op }),
  place: (op: "pick" | "plan" | "move" | "forget", path = "") => invoke<MovePlan | null>("place", { op, path }),
  recover: (op: "run" | "last") => invoke<RecoverState>("recover", { op }),
  report: () => invoke<string>("recover", { op: "report" }),
  update: (op: "state" | "check" | "get" | "apply" | "install" | "file") => invoke<UpdateState | null>("update", { op }),
  updateTables: () => invoke<{ version: string; characters: number; skins: number }>("environment", { op: "tables" }),
  scanGame: () => invoke<{ path: string; from: "steam" | "local" }[]>("game", { op: "scan" }),
  pickGame: () => invoke<Settings | null>("game", { op: "pick" }),
  setGame: (path: string) => invoke<Settings>("game", { op: "set", path }),
  model: (op: "get" | "drop", id: string) => invoke<Installed[]>("model", { op, id }),
  reviewList: () => invoke<ReplayList>("replay", { op: "list" }),
  reviewStats: (seat: number) => invoke<TacticalStats>("replay", { op: "stats", seat }),
  reviewRun: (file: string, seat: number, force: boolean) => invoke<Review>("replay", { op: "analyze", file, seat, force }),
  reviewRead: (file: string) => invoke<string>("replay", { op: "read", file }),
  reviewStop: () => invoke<void>("replay", { op: "stop" }),
  reviewDrop: (file: string) => invoke<void>("replay", { op: "drop", file }),
  /** 不给 texts 就弹出选文件窗口 */
  reviewImport: (texts?: [string, string][]) => invoke<{ added: string[]; bad: string[] }>("replay", { op: "import", texts: texts ?? null }),
  leave: (how: "quit" | "minimize") => invoke<void>("leave", { how }),
  openHud: () => invoke<{ running: boolean; action: string }>("open_hud"),
  restartHud: () => invoke<{ running: boolean; action: string }>("restart_hud"),
  closeHud: () => invoke<boolean>("close_hud"),
  hudState: () => invoke<{ running: boolean; pids: number[]; backend_running?: boolean; mortal_running?: boolean }>("hud_state"),
  hudPreferences: () => invoke<{ ok: boolean; source?: string; preferences: HudPreferences }>("hud_prefs_load"),
  updateHudPreferences: (patch: Record<string, unknown>) =>
    invoke<{ ok: boolean; source?: string; preferences: HudPreferences }>("hud_prefs_save", { patch }),
};

/** 订阅后端事件，返回取消函数 */
export function on<T>(name: string, f: (payload: T) => void): () => void {
  const off = listen<T>(name, (e) => f(e.payload));
  return () => void off.then((x) => x());
}
