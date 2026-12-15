// 公告、广告位和新闻的数据与语言。首页和侧栏卡片共用。
import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { api } from "./api";
import type { Board, Lang, Level, News, NewsCat, Post } from "./types";

// ------------------------------------------------------------------ 语言：只管公告和新闻的内容
const LANG_KEY = "mahjongtech.lang";
export const LANGS: [Lang, string][] = [["zh", "中文"], ["ja", "日本語"], ["en", "English"]];
const heard = new Set<() => void>();
const saved = localStorage.getItem(LANG_KEY);
let lang: Lang = saved === "ja" || saved === "en" ? saved : "zh";
export function setLang(v: Lang) {
  lang = v;
  localStorage.setItem(LANG_KEY, v);
  heard.forEach((f) => f());
}
export function useLang(): Lang {
  return useSyncExternalStore(
    (f) => {
      heard.add(f);
      return () => heard.delete(f);
    },
    () => lang,
  );
}

/** 按选的语言取标题和正文；没有译文就给原文，并说明是原文 */
export function newsText(n: News, to: Lang) {
  const t = n.lang === to ? undefined : n.tr?.[to];
  return { title: t?.[0] || n.title, text: t?.[1] || n.summary, original: !t, untranslated: !t && n.lang !== to };
}
/** 群主写的内容：中文就是原文，不经过翻译 */
export function postText(p: Post, to: Lang) {
  const t = to === "zh" ? undefined : p.tr?.[to];
  return { title: t?.[0] || p.title, text: t?.[1] || p.text };
}

export const CATS: { id: NewsCat; name: Record<Lang, string>; tone: string }[] = [
  { id: "official", name: { zh: "雀魂官方", ja: "雀魂公式", en: "Official" }, tone: "#f472b6" },
  { id: "soul", name: { zh: "雀魂新闻", ja: "雀魂ニュース", en: "Mahjong Soul" }, tone: "#38bdf8" },
  { id: "match", name: { zh: "比赛新闻", ja: "大会・リーグ", en: "Tournaments" }, tone: "#34d399" },
  { id: "mahjong", name: { zh: "麻将综合", ja: "麻雀全般", en: "Riichi" }, tone: "#a78bfa" },
];
const TAGS: Record<string, [string, string]> = {
  推特: ["X（Twitter）", "X (Twitter)"], 维护: ["メンテナンス", "Maintenance"], 活动: ["イベント", "Events"], 公告: ["お知らせ", "Notices"], 媒体: ["メディア", "Media"],
  封禁公示: ["処罰のお知らせ", "Bans"], 资讯: ["ニュース", "News"], 比赛: ["大会", "Contests"], "M 联赛": ["Mリーグ", "M.League"], 成绩: ["結果", "Results"],
};
export const tagName = (tag: string, to: Lang) => (to === "zh" ? tag : (TAGS[tag]?.[to === "ja" ? 0 : 1] ?? tag));
export const catOf = (c: NewsCat) => CATS.find((x) => x.id === c) ?? CATS[3];

export const LEVELS: Record<Level, { name: Record<Lang, string>; tone: string }> = {
  info: { name: { zh: "公告", ja: "お知らせ", en: "Notice" }, tone: "#818cf8" },
  update: { name: { zh: "更新", ja: "更新", en: "Update" }, tone: "#38bdf8" },
  warn: { name: { zh: "注意", ja: "注意", en: "Important" }, tone: "#fbbf24" },
};

export function ago(ms: number): string {
  const d = Date.now() - ms;
  if (d < 60_000) return "刚刚";
  if (d < 3_600_000) return `${Math.floor(d / 60_000)} 分钟前`;
  if (d < 86_400_000) return `${Math.floor(d / 3_600_000)} 小时前`;
  const t = new Date(ms);
  const day = `${t.getMonth() + 1} 月 ${t.getDate()} 日`;
  return t.getFullYear() === new Date().getFullYear() ? day : `${t.getFullYear()} 年 ${day}`;
}

// ------------------------------------------------------------------ 内容：先显示本机存的，再取新的，之后每 10 分钟取一次
export interface BoardState {
  board: Board | null;
  /** 取不到新内容的原因；能取到时是 null */
  offline: string | null;
  loading: boolean;
  reload: () => void;
}
export function useBoard(): BoardState {
  const [board, setBoard] = useState<Board | null>(null);
  const [offline, setOffline] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const reload = useCallback(() => {
    setLoading(true);
    api
      .board(true)
      .then(
        (r) => {
          setBoard(r.board);
          setOffline(r.offline);
        },
        (e) => setOffline(String(e)),
      )
      .finally(() => setLoading(false));
  }, []);
  useEffect(() => {
    api.board(false).then((r) => setBoard((b) => b ?? r.board), () => {});
    reload();
    const t = setInterval(reload, 10 * 60_000);
    window.addEventListener("online", reload);
    return () => {
      clearInterval(t);
      window.removeEventListener("online", reload);
    };
  }, [reload]);
  return { board, offline, loading, reload };
}

// ------------------------------------------------------------------ 公告有没有看过
const SEEN_KEY = "mahjongtech.seen";
export const stampOf = (p: Post) => `${p.id}:${p.updated}`;
export function seenPosts(): string[] {
  try {
    const v = JSON.parse(localStorage.getItem(SEEN_KEY) || "[]");
    return Array.isArray(v) ? v : [];
  } catch {
    return [];
  }
}
export const markSeen = (posts: Post[]) => localStorage.setItem(SEEN_KEY, JSON.stringify(posts.map(stampOf)));
