// 首页：群主公告和广告位、麻将新闻两个轮播，下面是分好类的新闻。点任何一条看详情。
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api } from "../api";
import { CATS, LANGS, LEVELS, ago, catOf, newsText, postText, setLang, tagName, useLang, type BoardState } from "../board";
import { spot } from "../design";
import type { Board, ChainState, Lang, News, NewsCat, Post, StepId } from "../types";
import { STEP_META, btn } from "../ui";
import { IconClose, IconExternal, IconRefresh } from "./Icons";
import { Modal, Seg } from "./Parts";
import { Spinner } from "./Spinner";
import type { useUpdate } from "./Update";

type Open = { kind: "post"; p: Post; ad: boolean } | { kind: "news"; n: News };

// ------------------------------------------------------------------ 图片
const pics = new Map<string, Promise<string>>();
/** 公告配图由后端取回并核对；新闻配图直接用原网站的地址，取不到就不显示 */
export function Pic({ sha, url, className = "" }: { sha?: string; url?: string; className?: string }) {
  const [src, setSrc] = useState(url || "");
  useEffect(() => {
    setSrc(url || "");
    if (!sha) return;
    let alive = true;
    if (!pics.has(sha)) pics.set(sha, api.picture(sha));
    pics.get(sha)!.then((s) => alive && setSrc(s), () => pics.delete(sha));
    return () => {
      alive = false;
    };
  }, [sha, url]);
  return src ? <img src={src} alt="" referrerPolicy="no-referrer" loading="lazy" draggable={false} onError={() => setSrc("")} className={className} /> : null;
}

// ------------------------------------------------------------------ 轮播
interface Slide {
  key: string;
  tone: string;
  label: string;
  title: string;
  text: string;
  meta?: string;
  sha?: string;
  url?: string;
  ad?: boolean;
  onOpen: () => void;
}
function Carousel({ title, slides, every }: { title: string; slides: Slide[]; every: number }) {
  const [i, setI] = useState(0);
  const [hold, setHold] = useState(false);
  const n = slides.length;
  const k = n ? i % n : 0;
  const s = slides[k];
  if (!s) return <div className="skeleton h-[17.5rem] rounded-2xl" aria-label={title} />;
  const go = (d: number) => setI((k + d + n) % n);
  return (
    <section
      className="banner-stage group relative isolate h-[17.5rem] overflow-hidden rounded-2xl"
      style={{ ["--tone" as string]: s.tone }}
      role="region"
      aria-roledescription="轮播"
      aria-label={title}
      onMouseEnter={() => setHold(true)}
      onMouseLeave={() => setHold(false)}
      onFocus={() => setHold(true)}
      onBlur={() => setHold(false)}
      onKeyDown={(e) => (e.key === "ArrowLeft" ? go(-1) : e.key === "ArrowRight" ? go(1) : undefined)}
    >
      {slides.map((x, j) => (
        <div key={x.key} className={`absolute inset-0 transition-opacity duration-700 ease-out ${j === k ? "opacity-100" : "pointer-events-none opacity-0"}`} aria-hidden>
          <div className="absolute inset-0" style={{ background: `radial-gradient(90% 130% at 0% 0%, color-mix(in srgb, ${x.tone} 38%, transparent), transparent 62%), radial-gradient(70% 110% at 100% 100%, color-mix(in srgb, var(--color-accent-2) 20%, transparent), transparent 60%), var(--color-surface)` }} />
          <Pic sha={x.sha} url={x.url} className="absolute inset-0 size-full object-cover" />
          {(x.sha || x.url) && <div className="banner-shade absolute inset-0" />}
        </div>
      ))}

      {/* 顶上：栏目名 + 圆点 */}
      <div className="absolute inset-x-4 top-3 z-10 flex items-center gap-3">
        <span className="rounded-lg bg-black/45 px-2.5 py-1 text-[13px] font-semibold text-white backdrop-blur-sm">{title}</span>
        {n > 1 && (
          <span className="ml-auto flex items-center gap-1.5 rounded-full bg-black/40 px-2.5 py-1.5 backdrop-blur-sm">
            {slides.map((x, j) => (
              <button key={x.key} onClick={() => setI(j)} aria-label={`第 ${j + 1} 条`} aria-current={j === k} className={`h-2 rounded-full transition-all duration-300 ${j === k ? "w-5 bg-white" : "w-2 bg-white/45 hover:bg-white/80"}`} />
            ))}
          </span>
        )}
      </div>

      <button key={s.key} onClick={s.onOpen} className="banner-text absolute inset-0 flex flex-col justify-end gap-2 p-5 pb-6 text-left outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-inset">
        <span className="flex items-center gap-2 text-[12px]">
          <span className="rounded-full px-2 py-0.5 font-medium" style={{ color: s.tone, background: `color-mix(in srgb, ${s.tone} 20%, rgb(10 12 20 / .6))` }}>
            {s.label}
          </span>
          {s.meta && <span className="text-white/75">{s.meta}</span>}
          {s.ad && <span className="rounded bg-black/45 px-1.5 text-[10.5px] text-white/75">广告</span>}
        </span>
        <span className="line-clamp-2 max-w-[34rem] text-[clamp(1.1rem,1.7vw,1.45rem)] leading-snug font-semibold text-white">{s.title}</span>
        {s.text && <span className="line-clamp-2 max-w-[34rem] text-[13.5px] leading-6 text-white/85">{s.text}</span>}
      </button>

      {n > 1 && (
        <>
          <button onClick={() => go(-1)} className="banner-nav left-3" aria-label="上一条">
            <svg viewBox="0 0 20 20" className="size-4" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden><path d="M12.5 4.5 7 10l5.5 5.5" /></svg>
          </button>
          <button onClick={() => go(1)} className="banner-nav right-3" aria-label="下一条">
            <svg viewBox="0 0 20 20" className="size-4" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden><path d="M7.5 4.5 13 10l-5.5 5.5" /></svg>
          </button>
          <span className="absolute inset-x-0 bottom-0 h-[3px] bg-white/15" aria-hidden>
            <span key={`${k}-${i}`} className="banner-prog block h-full bg-white/75" style={{ animationDuration: `${every}s`, animationPlayState: hold ? "paused" : "running" }} onAnimationEnd={() => go(1)} />
          </span>
        </>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ 新闻卡片
/** 没有配图的新闻用一个字当封面 */
const GLYPH: Record<string, string> = { official: "雀", soul: "魂", match: "勝", mahjong: "牌" };
function NewsCard({ n, lang, i, onOpen }: { n: News; lang: Lang; i: number; onOpen: () => void }) {
  const c = catOf(n.cat);
  const t = newsText(n, lang);
  return (
    <button
      onClick={onOpen}
      onPointerMove={spot}
      className="card-edge spot lift rise group flex flex-col overflow-hidden rounded-2xl text-left outline-none focus-visible:outline-2 focus-visible:outline-accent-hi"
      style={{ ["--i" as string]: Math.min(i, 10) }}
    >
      <span className="relative block aspect-[16/8] w-full overflow-hidden" style={{ background: `linear-gradient(135deg, color-mix(in srgb, ${c.tone} 26%, var(--color-inset)), var(--color-inset) 70%)` }}>
        <span aria-hidden className="absolute right-4 bottom-1 font-serif text-[3.4rem] leading-none font-bold" style={{ color: `color-mix(in srgb, ${c.tone} 34%, transparent)` }}>
          {GLYPH[n.cat] ?? "牌"}
        </span>
        <Pic url={n.image} className="absolute inset-0 size-full object-cover transition-transform duration-500 group-hover:scale-[1.04]" />
        <span className="absolute top-2 left-2 rounded-md px-1.5 py-0.5 text-[11px] font-medium backdrop-blur-sm" style={{ color: c.tone, background: "rgb(10 12 20 / .72)" }}>
          {tagName(n.tag, lang)}
        </span>
      </span>
      <span className="flex flex-1 flex-col gap-1.5 px-4 pt-3 pb-3.5">
        <span className="line-clamp-2 text-[14px] leading-[1.4rem] font-semibold text-ink group-hover:text-accent-soft">{t.title}</span>
        <span className="line-clamp-2 text-[12.5px] leading-5 text-ink-3">{t.text}</span>
        <span className="mt-auto flex items-center gap-2 pt-1 text-[11.5px] text-ink-4">
          <span className="truncate">{n.source}</span>
          <span className="shrink-0">{ago(n.at)}</span>
          {t.untranslated && <span className="ml-auto shrink-0 rounded bg-raised px-1 text-ink-3">原文</span>}
        </span>
      </span>
    </button>
  );
}

// ------------------------------------------------------------------ 详情
function Detail({ open, lang, up, onClose, onError }: { open: Open; lang: Lang; up?: ReturnType<typeof useUpdate>; onClose: () => void; onError: (e: string) => void }) {
  const [raw, setRaw] = useState(false);
  const news = open.kind === "news" ? open.n : null;
  const post = open.kind === "post" ? open.p : null;
  const ad = open.kind === "post" && open.ad;
  const shown = news && newsText(news, lang);
  const t = news ? (raw ? { title: news.title, text: news.summary } : shown!) : postText(post!, lang);
  const link = (news ?? post!).link;
  const level = LEVELS[post?.level ?? "info"];
  const tone = news ? catOf(news.cat).tone : ad ? "#fbbf24" : level.tone;
  const close = useRef<HTMLButtonElement>(null);
  useEffect(() => close.current?.focus(), []);
  return (
    <Modal title={t.title} onClose={onClose} wide>
      <header className="flex items-center gap-3 border-b border-line-soft px-5 py-3">
        <span className="rounded-full px-2 py-0.5 text-xs font-medium" style={{ color: tone, background: `color-mix(in srgb, ${tone} 16%, transparent)` }}>
          {news ? tagName(news.tag, lang) : ad ? "广告" : level.name[lang]}
        </span>
        <span className="min-w-0 truncate text-xs text-ink-3">
          {news ? `${news.source} · ${new Date(news.at).toLocaleString("zh-CN", { hour12: false, dateStyle: "medium", timeStyle: "short" })}` : new Date(post!.updated).toLocaleDateString("zh-CN", { dateStyle: "long" })}
        </span>
        <span className="ml-auto flex items-center gap-2">
          <Seg label="语言" value={lang} onChange={(v) => (setRaw(false), setLang(v))} items={LANGS} />
          <button ref={close} className={`${btn.base} ${btn.ghost} px-2`} onClick={onClose} title="关闭（Esc）">
            <IconClose className="size-4" />
          </button>
        </span>
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {news ? <Pic url={news.image} className="max-h-80 w-full bg-black/30 object-contain" /> : <Pic sha={post!.image} className="max-h-96 w-full bg-black/30 object-contain" />}
        <div className="px-6 py-5">
          <h2 className="text-xl leading-8 font-semibold text-ink selectable">{t.title}</h2>
          <p className="mt-3 text-[14.5px] leading-7 whitespace-pre-line text-ink-2 selectable">{t.text || "没有更多内容。"}</p>
          {shown?.untranslated && <p className="mt-3 text-xs text-ink-4">这一条还没有译文，先显示原文。</p>}
        </div>
      </div>
      <footer className="flex items-center gap-2 border-t border-line-soft px-5 py-3">
        {news && (
          <span className="text-xs text-ink-4">
            {raw || shown?.original ? "原文摘要" : "机器翻译的摘要，以原文为准"}
          </span>
        )}
        <span className="ml-auto flex gap-2">
          {news && news.lang !== lang && news.tr?.[lang] && (
            <button className={`${btn.base} ${btn.secondary}`} onClick={() => setRaw((v) => !v)}>
              {raw ? "看译文" : "看原文摘要"}
            </button>
          )}
          {!news && !ad && post?.level === "update" && up?.state?.newer && (
            <button
              className={`${btn.base} ${btn.primary}`}
              disabled={up.doing === "install" || up.doing === "apply"}
              onClick={() => void up.act("install")}
            >
              {(up.state.busy || up.doing === "install" || up.doing === "apply") && <Spinner />}
              {up.doing === "install" || up.doing === "apply"
                ? (up.state.busy && up.state.bytes ? `正在下载 ${Math.round((up.state.done / up.state.bytes) * 100)}%…` : "正在升级并重启…")
                : `站内一键升级到 ${up.state.latest}`}
            </button>
          )}
          {link && (
            <button className={`${btn.base} ${btn.primary}`} onClick={() => api.open(link).catch((e) => onError(String(e)))}>
              <IconExternal className="size-3.5" />
              {news ? "打开原网页" : "打开链接"}
            </button>
          )}
        </span>
      </footer>
    </Modal>
  );
}

// ------------------------------------------------------------------ 公告列表和广告位
function NoticeItem({ p, lang, onOpen }: { p: Post; lang: Lang; onOpen: () => void }) {
  const lv = LEVELS[p.level ?? "info"];
  const t = postText(p, lang);
  return (
    <li>
      <button onClick={onOpen} className="news-row flex w-full items-baseline gap-3 rounded-lg px-3 py-2 text-left">
        <span className="shrink-0 rounded px-1.5 text-[11px]" style={{ color: lv.tone, background: `color-mix(in srgb, ${lv.tone} 15%, transparent)` }}>
          {p.pin ? "置顶" : lv.name[lang]}
        </span>
        <span className="min-w-0 flex-1 truncate text-sm text-ink">{t.title}</span>
        <span className="shrink-0 text-[11.5px] text-ink-4">{ago(p.updated)}</span>
      </button>
    </li>
  );
}

const vacantText = (b: Board | null) => b?.settings.adHint || "这个位置可以放你的社群、比赛或店铺，所有用户打开软件就能看到。";
const contactText = (b: Board | null) => (b?.settings.contact ? `联系：${b.settings.contact}` : "请联系群主");

export function HomePage({ state, guide, up, chain, gameNeedsRestart, onRetry, onOpenEnv, onFixStep, onOpenHud, onReport, onToast }: {
  state: BoardState;
  /** 还没装好时的开始步骤；装好后没有 */
  guide?: ReactNode;
  up?: ReturnType<typeof useUpdate>;
  chain?: ChainState;
  gameNeedsRestart?: boolean;
  onRetry?: () => void;
  onOpenEnv?: () => void;
  onFixStep?: (id: StepId) => void;
  onOpenHud?: () => void;
  onReport?: () => void;
  onToast: (text: string, kind?: "error" | "info") => void;
}) {
  const lang = useLang();
  const { board, offline, loading, reload } = state;
  const [cat, setCat] = useState<NewsCat | "all">("all");
  const [tag, setTag] = useState<string | null>(null);
  const [open, setOpen] = useState<Open | null>(null);
  const [vacant, setVacant] = useState(false);
  const [limit, setLimit] = useState(24);

  const news = board?.news ?? [];
  const cats = CATS.filter((c) => news.some((n) => n.cat === c.id));
  const inCat = news.filter((n) => cat === "all" || n.cat === cat);
  const tags = cat === "all" ? [] : [...new Set(inCat.map((n) => n.tag))];
  const shown = inCat.filter((n) => !tag || n.tag === tag);

  const left = useMemo<Slide[]>(() => {
    if (!board) return [];
    const notes = board.notices.slice(0, 4).map((p): Slide => {
      const lv = LEVELS[p.level ?? "info"];
      const t = postText(p, lang);
      return { key: p.id, tone: lv.tone, label: lv.name[lang], title: t.title, text: t.text, meta: ago(p.updated), sha: p.image, onOpen: () => setOpen({ kind: "post", p, ad: false }) };
    });
    const ads = board.ads.slice(0, 4).map((p): Slide => {
      const t = postText(p, lang);
      return { key: p.id, tone: "#fbbf24", label: "广告位", title: t.title, text: t.text, sha: p.image, ad: true, onOpen: () => setOpen({ kind: "post", p, ad: true }) };
    });
    if (!ads.length) ads.push({ key: "vacant", tone: "#fbbf24", label: "广告位招租", title: "广告位招租", text: `${vacantText(board)} ${contactText(board)}`, onOpen: () => setVacant(true) });
    // 公告和广告穿插着放，公告在前
    return notes.flatMap((x, i) => (ads[i] ? [x, ads[i]] : [x])).concat(ads.slice(notes.length));
  }, [board, lang]);

  const right = useMemo<Slide[]>(() => {
    if (!board) return [];
    // 每一类先各取最新一条带图的，再按时间补满 6 条
    const pool = board.news.filter((n) => n.image);
    const first = CATS.flatMap((c) => pool.find((n) => n.cat === c.id) ?? []);
    return [...first, ...pool.filter((n) => !first.includes(n)), ...board.news.filter((n) => !n.image)].slice(0, 6).map((n): Slide => {
      const t = newsText(n, lang);
      return { key: n.id, tone: catOf(n.cat).tone, label: `${catOf(n.cat).name[lang]} · ${tagName(n.tag, lang)}`, title: t.title, text: t.text, meta: `${n.source} · ${ago(n.at)}`, url: n.image, onOpen: () => setOpen({ kind: "news", n }) };
    });
  }, [board, lang]);

  const choose = (c: NewsCat | "all") => {
    setCat(c);
    setTag(null);
    setLimit(24);
  };
  let status: ReactNode = null;
  if (offline) status = <span className="text-amber-300">{board ? `暂时取不到新内容，显示上次的（${offline}）` : `取不到公告和新闻：${offline}`}</span>;
  else if (board) status = `更新于 ${ago(board.refreshed || board.at)}`;

  return (
    <div className="flex flex-col gap-5 pb-8" data-testid="home">
      <header className="flex flex-wrap items-center gap-3">
        <h2 className="term-title !text-lg">公告与资讯</h2>
        <span className="text-xs text-ink-4">{status}</span>
        <span className="ml-auto flex items-center gap-2">
          <Seg label="公告和新闻的语言" value={lang} onChange={setLang} items={LANGS} />
          <button className={`${btn.base} ${btn.ghost} px-2`} onClick={reload} disabled={loading} title="取最新内容">
            {loading ? <Spinner /> : <IconRefresh className="size-4" />}
          </button>
        </span>
      </header>

      {up?.state?.newer && (
        <section className="card-edge flex flex-wrap items-center gap-3 rounded-2xl border border-emerald-400/30 bg-emerald-500/8 px-4 py-3" data-testid="home-update-banner">
          <div className="min-w-0 flex-1">
            <p className="text-sm font-semibold text-ink">
              发现新版本 <span className="font-mono text-emerald-300">{up.state.latest}</span>
              <span className="ml-2 text-xs font-normal text-ink-3">（当前 {up.state.now}）</span>
            </p>
            {up.state.notes && <p className="mt-0.5 line-clamp-2 text-xs leading-5 text-ink-2">{up.state.notes}</p>}
            {up.state.busy && up.state.bytes ? (
              <div className="mt-2 flex items-center gap-2 text-xs text-ink-3">
                <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-inset">
                  <div className="h-full rounded-full bg-emerald-400 transition-[width]" style={{ width: `${Math.round((up.state.done / up.state.bytes) * 100)}%` }} />
                </div>
                <span className="font-mono">{Math.round((up.state.done / up.state.bytes) * 100)}%</span>
              </div>
            ) : null}
          </div>
          <button
            className={`${btn.base} ${btn.primary} shrink-0`}
            disabled={up.doing === "install" || up.doing === "apply"}
            onClick={() => void up.act("install")}
          >
            {(up.state.busy || up.doing === "install" || up.doing === "apply") && <Spinner />}
            {up.doing === "install" || up.doing === "apply"
              ? (up.state.busy && up.state.bytes ? `正在下载 ${Math.round((up.state.done / up.state.bytes) * 100)}%…` : "正在升级并重启…")
              : up.state.ready === up.state.latest
                ? "立即安装并重启"
                : "站内一键升级"}
          </button>
        </section>
      )}

      {/* P1-03 & P1-01 & P1-06: 首页直接展示最近一次启动异常或需要重开游戏的明确提示与一键操作 */}
      {chain && !chain.running && (chain.ok === false || chain.partial) && (
        <section className="card-edge rounded-2xl border border-red-400/35 bg-red-500/8 px-4 py-3.5" data-testid="home-chain-alert" role="alert">
          <div className="flex flex-wrap items-start gap-3">
            <div className="min-w-0 flex-1">
              <p className="text-sm font-semibold text-red-200">
                {chain.partial
                  ? "部分功能已启动，但实时悬浮窗 (HUD) 未能打开"
                  : `启动未完成：${chain.failed ? STEP_META[chain.failed].name : "服务链路"}遇到问题`}
              </p>
              <p className="selectable mt-1 text-xs leading-5 text-ink-2">
                {chain.hud_error || chain.error || chain.steps.find((s) => s.state === "failed")?.detail || "请前往环境管理中心检查并修复。"}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              {chain.partial && onOpenHud && (
                <button className={`${btn.base} ${btn.primary} !py-1.5 !text-xs`} onClick={onOpenHud}>
                  重试悬浮窗
                </button>
              )}
              {!chain.partial && chain.failed && onFixStep && (
                <button className={`${btn.base} ${btn.primary} !py-1.5 !text-xs`} onClick={() => onFixStep(chain.failed!)}>
                  去处理
                </button>
              )}
              {onRetry && (
                <button className={`${btn.base} ${btn.secondary} !py-1.5 !text-xs`} onClick={onRetry}>
                  重新启动
                </button>
              )}
              {onOpenEnv && (
                <button className={`${btn.base} ${btn.secondary} !py-1.5 !text-xs`} onClick={onOpenEnv}>
                  环境管理中心
                </button>
              )}
              {onReport && (
                <button className={`${btn.base} ${btn.ghost} !py-1.5 !text-xs`} onClick={onReport}>
                  导出脱敏诊断
                </button>
              )}
            </div>
          </div>
        </section>
      )}
      {gameNeedsRestart && (
        <section className="card-edge rounded-2xl border border-amber-400/35 bg-amber-500/8 px-4 py-3" role="status">
          <p className="text-sm font-medium text-amber-200">雀魂已打开，但尚未接入皮肤中继</p>
          <p className="mt-0.5 text-xs leading-5 text-ink-2">
            雀魂在皮肤中继启动前就开着。请在本局结束后关闭雀魂，再点右上角「全部启动」重新打开，皮肤与牌谱收录才会生效。
          </p>
        </section>
      )}

      <div className="grid gap-5 lg:grid-cols-2">
        <Carousel title="公告与广告" slides={left} every={8} />
        <Carousel title="麻将新闻" slides={right} every={7} />
      </div>

      {guide}

      {!!board?.notices.length && (
        <section className="card-edge rounded-2xl px-4 py-3.5">
          <div className="flex items-baseline gap-3 px-1 pb-2">
            <h3 className="term-title">群主公告</h3>
            {board.settings.group && <span className="ml-auto text-xs text-ink-4 selectable">用户群：{board.settings.group}</span>}
          </div>
          <ul>
            {board.notices.map((p) => (
              <NoticeItem key={p.id} p={p} lang={lang} onOpen={() => setOpen({ kind: "post", p, ad: false })} />
            ))}
          </ul>
        </section>
      )}

      <section>
        <div className="sticky top-0 z-10 -mx-1 mb-3 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl bg-canvas/85 px-1 py-2 backdrop-blur-md">
          <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="新闻分类">
            {[{ id: "all" as const, name: { zh: "全部新闻", ja: "すべて", en: "All" }, tone: "var(--color-accent-soft)" }, ...cats].map((c) => {
              const on = cat === c.id;
              const count = c.id === "all" ? news.length : news.filter((n) => n.cat === c.id).length;
              return (
                <button
                  key={c.id}
                  role="tab"
                  aria-selected={on}
                  onClick={() => choose(c.id)}
                  className={`rounded-lg px-3 py-1.5 text-sm font-medium transition-colors ${on ? "bg-raised text-ink ring-1 ring-line" : "text-ink-3 hover:bg-raised/60 hover:text-ink"}`}
                >
                  <span className="mr-1.5 inline-block size-2 rounded-full align-[1px]" style={{ background: c.tone }} />
                  {c.name[lang]} <span className="text-xs text-ink-4">{count}</span>
                </button>
              );
            })}
          </div>
          {tags.length > 1 && (
            <div className="flex flex-wrap gap-1.5">
              {tags.map((t) => (
                <button
                  key={t}
                  aria-pressed={tag === t}
                  onClick={() => setTag(tag === t ? null : t)}
                  className={`rounded-full px-2.5 py-0.5 text-xs ring-1 transition-colors ${tag === t ? "bg-accent/20 text-ink ring-accent/50" : "text-ink-3 ring-line hover:bg-raised hover:text-ink"}`}
                >
                  {tagName(t, lang)}
                </button>
              ))}
            </div>
          )}
        </div>
        <div className="grid grid-cols-[repeat(auto-fill,minmax(17rem,1fr))] gap-4">
          {shown.slice(0, limit).map((n, i) => (
            <NewsCard key={n.id} n={n} i={i} lang={lang} onOpen={() => setOpen({ kind: "news", n })} />
          ))}
          {!board && Array.from({ length: 8 }, (_, i) => <div key={i} className="skeleton h-60 rounded-2xl" />)}
        </div>
        {shown.length > limit && (
          <div className="mt-5 text-center">
            <button className={`${btn.base} ${btn.secondary}`} onClick={() => setLimit((x) => x + 24)}>
              再看 {Math.min(24, shown.length - limit)} 条
            </button>
          </div>
        )}
      </section>

      {open && <Detail key={open.kind === "news" ? open.n.id : open.p.id} open={open} lang={lang} up={up} onClose={() => setOpen(null)} onError={(e) => onToast(e)} />}
      {vacant && (
        <Modal title="广告位招租" onClose={() => setVacant(false)}>
          <div className="p-6">
            <h2 className="text-base font-semibold text-ink">广告位招租</h2>
            <p className="mt-2 text-sm leading-6 text-ink-2">{vacantText(board)}</p>
            <p className="mt-2 text-sm text-amber-200 selectable">{contactText(board)}</p>
            <div className="mt-5 text-right">
              <button className={`${btn.base} ${btn.secondary}`} onClick={() => setVacant(false)} autoFocus>
                关闭
              </button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ 侧栏顶上的卡片
export function BoardCard({ state, unread, active, onOpen }: { state: BoardState; unread: number; active: boolean; onOpen: () => void }) {
  const lang = useLang();
  const { board, offline } = state;
  const [i, setI] = useState(0);
  const lines = useMemo(() => {
    if (!board) return [];
    return [
      ...board.notices.slice(0, 2).map((p) => ({ key: p.id, tone: LEVELS[p.level ?? "info"].tone, kind: LEVELS[p.level ?? "info"].name[lang], title: postText(p, lang).title, meta: ago(p.updated) })),
      ...board.news.slice(0, 4).map((n) => ({ key: n.id, tone: catOf(n.cat).tone, kind: tagName(n.tag, lang), title: newsText(n, lang).title, meta: ago(n.at) })),
    ];
  }, [board, lang]);
  useEffect(() => {
    if (lines.length < 2) return;
    const t = setInterval(() => setI((x) => x + 1), 6000);
    return () => clearInterval(t);
  }, [lines.length]);
  const cur = lines[i % Math.max(1, lines.length)];
  return (
    <button onClick={onOpen} onPointerMove={spot} data-testid="board-card" className={`board-card spot group mb-2 block w-full cursor-pointer rounded-xl p-2.5 text-left outline-none ${active ? "board-card-on" : ""}`}>
      <span className="flex items-center gap-1.5">
        <span className="min-w-0 flex-1 truncate text-[13px] font-semibold text-ink">公告与资讯</span>
        {unread > 0 && <span className="board-badge rounded-full px-1.5 font-mono text-[10px] leading-4 text-white">{unread}</span>}
        <span className={`size-1.5 shrink-0 rounded-full ${board && !offline ? "bg-emerald-400 shadow-[0_0_6px_#34d399]" : "bg-ink-4"}`} title={offline ? "取不到新内容，显示上次的" : "已连上"} />
      </span>
      <span className="relative mt-2 block h-[3.5rem] overflow-hidden">
        {cur ? (
          <span key={cur.key} className="board-slide absolute inset-0 block">
            <span className="flex items-center gap-1.5 text-[10.5px]">
              <span className="rounded px-1 font-medium" style={{ color: cur.tone, background: `color-mix(in srgb, ${cur.tone} 14%, transparent)` }}>
                {cur.kind}
              </span>
              <span className="truncate text-ink-4">{cur.meta}</span>
            </span>
            <span className="mt-1 line-clamp-2 block text-[12px] leading-[1.15rem] text-ink-2 group-hover:text-ink">{cur.title}</span>
          </span>
        ) : (
          <span className="text-[11.5px] text-ink-4">{offline ? "现在连不上" : "读取中…"}</span>
        )}
      </span>
    </button>
  );
}
