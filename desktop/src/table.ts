// 从 MJAI 牌谱还原牌桌：给定放到第几个事件，算出那一刻四家的手牌、副露、牌河和点数。
export interface Ev {
  type: string;
  actor?: number;
  target?: number;
  pai?: string;
  consumed?: string[];
  tsumogiri?: boolean;
  bakaze?: string;
  kyoku?: number;
  honba?: number;
  kyotaku?: number;
  oya?: number;
  scores?: number[];
  tehais?: string[][];
  dora_marker?: string;
  deltas?: number[];
  names?: string[];
}
export interface Meld {
  kind: "chi" | "pon" | "daiminkan" | "ankan" | "kakan";
  tiles: string[];
  from: number;
}
export interface River {
  t: string;
  /** 摸切 */
  quick: boolean;
  riichi: boolean;
  /** 被别家鸣走 */
  taken: boolean;
}
export interface Seat {
  hand: string[];
  drawn: string | null;
  melds: Meld[];
  river: River[];
  riichi: boolean;
}
export interface Table {
  label: string;
  honba: number;
  sticks: number;
  oya: number;
  scores: number[];
  dora: string[];
  left: number;
  seats: Seat[];
  /** 这一步发生了什么 */
  now: { actor: number | null; text: string };
}

export const WINDS = ["东", "南", "西", "北"];
const HONOR = "ESWNPFC";
const rank = (t: string) => (t.length === 1 ? 300 + HONOR.indexOf(t) : "mps".indexOf(t[1]) * 100 + Number(t[0]) * 10 + (t.endsWith("r") ? 1 : 0));
const sorted = (h: string[]) => [...h].sort((a, b) => rank(a) - rank(b));

export function parseEvents(text: string): Ev[] {
  const body = text.replace(/^﻿/, "").trim();
  return body.startsWith("[") ? JSON.parse(body) : body.split("\n").filter((l) => l.trim()).map((l) => JSON.parse(l));
}

function take(hand: string[], t: string) {
  const i = hand.indexOf(t);
  hand.splice(i >= 0 ? i : hand.indexOf("?"), i >= 0 || hand.includes("?") ? 1 : 0);
}

export function tableAt(events: Ev[], at: number): Table | null {
  let from = Math.min(at, events.length - 1);
  while (from >= 0 && events[from].type !== "start_kyoku") from--;
  if (from < 0) return null;
  const s = events[from];
  const tb: Table = {
    label: `${WINDS["ESWN".indexOf(s.bakaze ?? "E")]}${s.kyoku} 局`,
    honba: s.honba ?? 0,
    sticks: s.kyotaku ?? 0,
    oya: s.oya ?? 0,
    scores: [...(s.scores ?? [25000, 25000, 25000, 25000])],
    dora: s.dora_marker ? [s.dora_marker] : [],
    left: 70,
    seats: (s.tehais ?? [[], [], [], []]).map((h) => ({ hand: sorted(h), drawn: null, melds: [], river: [], riichi: false })),
    now: { actor: null, text: "配牌" },
  };
  const declaring = new Set<number>();
  for (let i = from + 1; i <= at && i < events.length; i++) {
    const e = events[i];
    const a = e.actor ?? 0;
    const p = tb.seats[a];
    tb.now = { actor: e.actor ?? null, text: "" };
    /** 摸到的牌单独放着，下一次动作时才并进手牌 */
    const settle = () => {
      if (p.drawn) p.hand = sorted([...p.hand, p.drawn]);
      p.drawn = null;
    };
    const gains = () => e.deltas?.forEach((d, k) => (tb.scores[k] += d));
    switch (e.type) {
      case "tsumo":
        p.drawn = e.pai ?? "?";
        tb.left--;
        tb.now.text = "摸牌";
        break;
      case "dahai":
        settle();
        take(p.hand, e.pai!);
        p.river.push({ t: e.pai!, quick: !!e.tsumogiri, riichi: declaring.delete(a), taken: false });
        tb.now.text = "打牌";
        break;
      case "reach":
        declaring.add(a);
        tb.now.text = "立直";
        break;
      case "reach_accepted":
        p.riichi = true;
        tb.scores[a] -= 1000;
        tb.sticks++;
        tb.now.text = "立直成立";
        break;
      case "chi":
      case "pon":
      case "daiminkan": {
        e.consumed?.forEach((t) => take(p.hand, t));
        const last = tb.seats[e.target ?? 0].river.at(-1);
        if (last) last.taken = true;
        p.melds.push({ kind: e.type, tiles: [e.pai!, ...sorted(e.consumed ?? [])], from: e.target ?? 0 });
        tb.now.text = e.type === "chi" ? "吃" : e.type === "pon" ? "碰" : "杠";
        break;
      }
      case "ankan":
        settle();
        e.consumed?.forEach((t) => take(p.hand, t));
        p.melds.push({ kind: "ankan", tiles: e.consumed ?? [], from: a });
        tb.now.text = "暗杠";
        break;
      case "kakan": {
        settle();
        take(p.hand, e.pai!);
        const same = (t: string) => t.replace("r", "");
        const m = p.melds.find((x) => x.kind === "pon" && same(x.tiles[0]) === same(e.pai!));
        if (m) {
          m.kind = "kakan";
          m.tiles = [...m.tiles, e.pai!];
        }
        tb.now.text = "加杠";
        break;
      }
      case "dora":
        if (e.dora_marker) tb.dora.push(e.dora_marker);
        tb.now.text = "翻宝牌";
        break;
      case "hora":
        gains();
        tb.now.text = e.actor === e.target ? "自摸" : "荣和";
        break;
      case "ryukyoku":
        gains();
        tb.now.text = "流局";
        break;
      default:
        tb.now.text = e.type === "end_game" ? "对局结束" : "本局结束";
    }
  }
  return tb;
}
