/** Shared snapshot parser reused by both /hud/ (HudApp) and RiichiDesk App. */

export const WIND_ZH: Record<string, string> = {
  E: "东",
  S: "南",
  W: "西",
  N: "北",
  "1z": "东",
  "2z": "南",
  "3z": "西",
  "4z": "北",
};

export const SEAT_WIND = ["东", "南", "西", "北"];

export function formatTile(t?: string | null): string {
  if (!t) return "-";
  const map: Record<string, string> = {
    E: "东",
    S: "南",
    W: "西",
    N: "北",
    P: "白",
    F: "发",
    C: "中",
    "5mr": "赤5m",
    "5pr": "赤5p",
    "5sr": "赤5s",
  };
  return map[t] ?? t;
}

export function formatAction(act?: string | null): string {
  if (!act) return "-";
  const base = act.split(":")[0];
  if (act.startsWith("discard:")) {
    const tile = act.split(":")[1];
    return `切 ${formatTile(tile)}`;
  }
  const precise:Record<string,string>={chi_low:"吃 · 低位",chi_mid:"吃 · 中位",chi_high:"吃 · 高位",daiminkan:"大明杠",ankan:"暗杠",kakan:"加杠",ron:"荣和",tsumo:"自摸",reach:"立直"};
  if (precise[base]) return precise[base];
  if (base === "riichi") return "立直";
  if (base === "pass") return "跳过";
  if (base === "pon") return "碰";
  if (base === "kan" || base === "ankan" || base === "kakan" || base === "daiminkan") return "杠";
  if (base === "hora" || base === "ron" || base === "tsumo") return "和牌";
  if (base === "nukidora" || base === "kita" || base === "nuki") return "拔北";
  if (base === "ryukyoku" || base === "kyushu_kyuhai") return "流局";
  if (base.startsWith("chi")) return "吃";
  return act;
}

export interface ParsedSafeTile {
  tile: string;
  deal_in_prob: number;
  safety_score: number;
  in_hand: boolean;
}

export interface ParsedDefenseEntry {
  rank: number;
  tile: string;
  action: string;
  deal_in_prob: number;
  safety_score: number;
}

export interface ParsedRankedOption {
  rank: number;
  action: string;
  tile?: string | null;
  q_raw: number;
  q_norm: number;
  probability: number;
  expected_value: number;
  ukeire_after?: number | null;
  deal_in_risk: number;
}

export interface ParsedEfficiencyItem {
  tile: string;
  shanten_after: number;
  ukeire: number;
  efficiency_score: number;
}

export interface ParsedMeldItem {
  kind: string;
  pai?: string | null;
  consumed: string[];
  target?: number | null;
}

export interface ParsedHudState {
  seq: number;
  telemetrySource: "live_relay" | "local_env";
  roundWindZh: string;
  kyokuNum: number;
  honba: number;
  kyotaku: number;
  oya: number;
  remainingText: string;
  remainingWall: number | null;
  turn: number | null;
  doraList: string[];
  scores: number[];
  ranks: number[];
  focusSeat: number;
  riichiDeclared: boolean[];
  done: boolean;
  gameIndex: number | null;
  stepCount: number | null;
  dataSourceActive: string | null;
  dataSourceLabel: string | null;
  activePreset: string | null;
  release: string | null;
  releaseVerified: boolean | null;
  mortalAvailable: boolean | null;
  mortalMode: string | null;
  shanten: number;
  shantenText: string;
  ukeireCount: number;
  ukeireTiles: string[];
  bestAction: string | null;
  bestActionLabel: string;
  qRaw: number;
  qNorm: number;
  probability: number;
  expectedUtility: number;
  recommendedDealInRisk: number;
  maxOpponentTenpai: number;
  tableDangerLevel: number;
  seatTenpaiEntries: Array<[string, number]>;
  safeTiles: ParsedSafeTile[];
  defenseRanking: ParsedDefenseEntry[];
  actionScoresEntries: Array<[string, { q_raw: number; q_norm: number; probability: number }]>;
  efficiencyList: ParsedEfficiencyItem[];
  rankedOptions: ParsedRankedOption[];
  heroHand: string[];
  heroTsumohai: string | null;
  heroMelds: ParsedMeldItem[];
  discards: string[][];
  melds: ParsedMeldItem[][];
  kyokuActive: boolean | null;
}

export function parseHudSnapshot(raw: any): ParsedHudState | null {
  if (!raw || typeof raw !== "object") return null;

  const pending = Boolean(raw.hud_link?.round_sync_pending);
  const remote = pending || raw.telemetry_source === "live_relay" || Boolean(raw.live_table);
  const observation = remote ? undefined : raw.observation;
  const liveTable = !pending && raw.live_table && typeof raw.live_table === "object" ? raw.live_table : null;
  const pub = observation?.public_table && typeof observation.public_table === "object" ? observation.public_table : null;
  const focusSeat = Number(raw.focus_seat ?? observation?.seat ?? 0);

  const roundWindRaw = String(liveTable?.bakaze ?? pub?.round_wind ?? "E");
  const roundWindZh = WIND_ZH[roundWindRaw] ?? roundWindRaw;
  const kyokuNum = Number(liveTable?.kyoku ?? pub?.kyoku ?? 1);
  const honba = Number(liveTable?.honba ?? pub?.honba ?? 0);
  const kyotaku = Number(liveTable?.kyotaku ?? pub?.kyotaku ?? 0);
  const oya = Number(liveTable?.oya ?? pub?.oya ?? 0);
  const remainingWall = typeof pub?.remaining_wall === "number" ? pub.remaining_wall : null;
  const turn = typeof pub?.turn === "number" ? pub.turn : (typeof liveTable?.hero_junme === "number" ? liveTable.hero_junme : null);

  const remainingText =
    remainingWall !== null
      ? `余 ${remainingWall} 枚`
      : typeof liveTable?.hero_junme === "number"
        ? `${liveTable.hero_junme} 巡`
        : "-";

  const doraList: string[] = Array.isArray(liveTable?.dora_markers)
    ? liveTable.dora_markers
    : Array.isArray(pub?.dora_indicators)
      ? pub.dora_indicators
      : [];

  const scoreSource = remote ? liveTable?.scores : raw.scores;
  const scores: number[] = Array.isArray(scoreSource) ? scoreSource.map((n: unknown) => Number(n ?? 0)) : remote ? [] : [25000, 25000, 25000, 25000];
  const ranks: number[] = Array.isArray(raw.ranks) ? raw.ranks.map((n: unknown) => Number(n ?? 0)) : [];
  const riichiDeclared: boolean[] = Array.isArray(pub?.riichi_declared) ? pub.riichi_declared : [];

  const risk = !pending && raw.risk_analysis && typeof raw.risk_analysis === "object" ? raw.risk_analysis : null;
  const decision = !pending && raw.decision_analysis && typeof raw.decision_analysis === "object" ? raw.decision_analysis : null;

  const shanten = Number(risk?.shanten ?? observation?.own_hand?.shanten ?? 8);
  const shantenText = shanten <= 0 ? "听牌 (0向听)" : `${shanten} 向听`;
  const ukeireCount = Number(risk?.effective_ukeire?.count ?? decision?.tile_efficiency?.current_ukeire ?? 0);
  const ukeireTiles: string[] = Array.isArray(risk?.effective_ukeire?.tiles)
    ? risk.effective_ukeire.tiles
    : Array.isArray(decision?.tile_efficiency?.effective_tiles)
      ? decision.tile_efficiency.effective_tiles
      : [];

  const seatTenpaiEntries: Array<[string, number]> = Object.entries(risk?.tenpai_by_seat ?? {})
    .filter(([seat]) => Number(seat) !== focusSeat)
    .map(([seat, prob]) => [seat, Number(prob ?? 0)]);

  const safeTiles: ParsedSafeTile[] = Array.isArray(risk?.safe_tiles) ? risk.safe_tiles : [];
  const defenseRanking: ParsedDefenseEntry[] = Array.isArray(risk?.defense_ranking) ? risk.defense_ranking : [];
  const ev = decision?.expected_value;
  const bestAction: string | null = decision?.best_action ?? ev?.best_action ?? null;

  const actionScoresEntries = Object.entries(decision?.action_scores ?? {})
    .map(([act, sc]: [string, any]) => [act, { q_raw: Number(sc?.q_raw ?? 0), q_norm: Number(sc?.q_norm ?? 0), probability: Number(sc?.probability ?? 0) }] as [string, { q_raw: number; q_norm: number; probability: number }])
    .sort(([a,x],[b,y])=> {
      if (a===b) return 0;
      if (a===bestAction || b===bestAction) return a===bestAction ? -1 : 1;
      const rank=(key:string)=>decision?.ranked_options?.find((o:ParsedRankedOption)=>o.action===key)?.rank ?? 999;
      return rank(a)-rank(b) || y.q_raw-x.q_raw;
    });

  const efficiencyList: ParsedEfficiencyItem[] = Array.isArray(decision?.tile_efficiency?.candidates) ? decision.tile_efficiency.candidates : [];
  const rankedOptions: ParsedRankedOption[] = Array.isArray(decision?.ranked_options) ? [...decision.ranked_options].sort((a,b)=>Number(b.action===bestAction)-Number(a.action===bestAction)||a.rank-b.rank) : [];

  const ds = raw.data_source && typeof raw.data_source === "object" ? raw.data_source : {};
  const telemetrySource: "live_relay" | "local_env" = remote ? "live_relay" : "local_env";

  const normMelds = (arr: unknown): ParsedMeldItem[] =>
    Array.isArray(arr)
      ? arr
          .filter((m): m is Record<string, unknown> => Boolean(m && typeof m === "object"))
          .map((m) => ({
            kind: String(m.kind ?? m.type ?? "meld"),
            pai: typeof m.pai === "string" ? m.pai : typeof m.tile === "string" ? m.tile : null,
            consumed: Array.isArray(m.consumed) ? m.consumed.map((x) => String(x)) : [],
            target: typeof m.target === "number" ? m.target : null,
          }))
      : [];

  const heroHand: string[] = Array.isArray(liveTable?.hero_hand)
    ? liveTable.hero_hand.map((x: unknown) => String(x))
    : Array.isArray(observation?.own_hand?.tiles)
      ? observation.own_hand.tiles.map((x: unknown) => String(x))
      : [];
  const heroTsumohai: string | null =
    typeof liveTable?.hero_tsumohai === "string"
      ? liveTable.hero_tsumohai
      : typeof observation?.own_hand?.drawn_tile === "string"
        ? observation.own_hand.drawn_tile
        : null;
  const heroMelds: ParsedMeldItem[] = Array.isArray(liveTable?.hero_melds)
    ? normMelds(liveTable.hero_melds)
    : normMelds(observation?.own_hand?.melds);
  const rawDiscards = Array.isArray(liveTable?.discards)
    ? liveTable.discards
    : Array.isArray(pub?.discards)
      ? pub.discards
      : [];
  const discards: string[][] = [0, 1, 2, 3].map((idx) =>
    Array.isArray(rawDiscards[idx]) ? rawDiscards[idx].map((x: unknown) => String(x)) : []
  );
  const rawMelds = Array.isArray(liveTable?.melds)
    ? liveTable.melds
    : Array.isArray(pub?.melds)
      ? pub.melds
      : [];
  const melds: ParsedMeldItem[][] = [0, 1, 2, 3].map((idx) => normMelds(rawMelds[idx]));
  const kyokuActive: boolean | null =
    typeof liveTable?.kyoku_active === "boolean" ? liveTable.kyoku_active : null;

  return {
    seq: Number(raw.seq ?? 0),
    telemetrySource,
    roundWindZh,
    kyokuNum,
    honba,
    kyotaku,
    oya,
    remainingText,
    remainingWall,
    turn,
    doraList,
    scores,
    ranks,
    focusSeat,
    riichiDeclared,
    done: Boolean(raw.done),
    gameIndex: typeof raw.game_index === "number" ? raw.game_index : null,
    stepCount: typeof raw.step_count === "number" ? raw.step_count : null,
    dataSourceActive: ds.active ?? null,
    dataSourceLabel: telemetrySource === "live_relay" ? (pending ? "等待手牌同步" : "实时中继") : (ds.label ?? ds.active ?? null),
    activePreset: raw.active_preset ?? null,
    release: raw.release?.loaded_id ?? null,
    releaseVerified: raw.release?.verified ?? null,
    mortalAvailable: raw.mortal_status?.available ?? null,
    mortalMode: raw.mortal_status?.mode ?? null,
    shanten,
    shantenText,
    ukeireCount,
    ukeireTiles,
    bestAction,
    bestActionLabel: formatAction(bestAction),
    qRaw: Number(ev?.q_raw ?? 0),
    qNorm: Number(ev?.q_norm ?? 0),
    probability: Number(ev?.probability ?? 0),
    expectedUtility: Number(ev?.expected_utility ?? 0),
    recommendedDealInRisk: Number(ev?.deal_in_risk ?? risk?.table_danger_level ?? 0),
    maxOpponentTenpai: Number(risk?.max_opponent_tenpai ?? 0),
    tableDangerLevel: Number(risk?.table_danger_level ?? 0),
    seatTenpaiEntries,
    safeTiles,
    defenseRanking,
    actionScoresEntries,
    efficiencyList,
    rankedOptions,
    heroHand,
    heroTsumohai,
    heroMelds,
    discards,
    melds,
    kyokuActive,
  };
}
