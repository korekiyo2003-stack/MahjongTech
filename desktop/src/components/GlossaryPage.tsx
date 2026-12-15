import { useMemo, useState, type ReactNode } from "react";
import { api } from "../api";
import { spot } from "../design";
import { PageHead, Panel } from "./Parts";
import { Tile } from "./ReviewPage";

/*
 * 术语与教学。内容只来自下列公开资料；没有出处的结论不写。
 * 图表里只用资料正文给出的数字（博客图片里的数没有读到，不引用）。
 */
const REFS: { id: number; label: string; url: string; note: string }[] = [
  { id: 1, label: "Riichi Book I（Daina Chiba）", url: "https://github.com/dainachiba/RiichiBooks", note: "ch3 基础与牌效 · ch7 立直 · ch8 防守 · ch9 副露" },
  { id: 2, label: "Path of Houou：起手向听统计", url: "https://pathofhouou.blogspot.com/2021/01/analysis-rates-by-starting-shanten.html", note: "约 125 万场凤凰桌牌谱" },
  { id: 3, label: "Path of Houou：筋与放铳率", url: "https://pathofhouou.blogspot.com/2020/05/analysis-tile-deal-in-rates-by-live-suji.html", note: "约 120 万场凤凰桌牌谱" },
  { id: 4, label: "Path of Houou：点差与打法变化", url: "https://pathofhouou.blogspot.com/2021/02/analysis-playstyle-changes-based-on-lead.html", note: "凤凰桌平均成绩基线" },
  { id: 5, label: "Path of Houou：立直前后的筋", url: "https://pathofhouou.blogspot.com/2026/01/analysis-suji-before-vs-after-riichi.html", note: "2026-01" },
  { id: 6, label: "石井一馬（最高位）学习路线", url: "https://news.livedoor.com/article/detail/30088810/", note: "発男道場，2025-11" },
  { id: 7, label: "Suphx（Li et al., 2020）", url: "https://arxiv.org/abs/2003.13590", note: "arXiv 2003.13590" },
  { id: 8, label: "Tina's Tactics #3：打法风格区间", url: "https://narma.squarespace.com/news/2018/6/13/tinas-tactics-3-knowing-your-play-style", note: "NARMA，2018" },
  { id: 9, label: "How to Riichi City：成绩页解读", url: "https://sites.google.com/view/howtoriichicity/the-profile-page", note: "Riichi City 传说段均值" },
  { id: 10, label: "Mortal（Equim-chan）", url: "https://github.com/Equim-chan/Mortal", note: "开源四人麻将模型" },
];

function Refs({ r }: { r?: number[] }) {
  if (!r?.length) return null;
  return (
    <span className="ml-1 inline-flex gap-0.5 align-[1px]">
      {r.map((id) => {
        const ref = REFS.find((x) => x.id === id)!;
        return (
          <button
            key={id}
            onClick={() => api.open(ref.url)}
            title={`${ref.label} · ${ref.note}`}
            className="rounded px-1 font-mono text-[10px] leading-4 text-accent-soft/90 ring-1 ring-accent/30 transition-colors hover:bg-accent/20"
          >
            {id}
          </button>
        );
      })}
    </span>
  );
}

const Tiles = ({ s, cap }: { s: string; cap?: string }) => (
  <span className="inline-flex flex-col items-center gap-1">
    <span className="flex gap-0.5">
      {s.split(" ").map((t, i) => (
        <Tile key={i} t={t} />
      ))}
    </span>
    {cap && <span className="text-[10.5px] text-ink-4">{cap}</span>}
  </span>
);

// ================================================================= 新手
interface Lesson {
  t: string;
  rule: ReactNode;
  why?: ReactNode;
  ex?: { s: string; cap: string }[];
  trap?: string;
  r: number[];
}

const LESSONS: Lesson[] = [
  {
    t: "先定手的方向",
    rule: "起手先决定这手牌走哪条路：立直、役牌、混一色、断幺。",
    why: "没有役就不能荣和（门清自摸除外）。方向定了，留什么、拆什么就清楚了。",
    ex: [{ s: "C C", cap: "役牌对子：碰了就有役" }],
    r: [6],
  },
  {
    t: "向听与进张",
    rule: "向听 = 离听牌还差几步；进张 = 能让向听减少的牌（种类 / 枚数）。两种打法比进张，多的优先。",
    why: "进张越多，下一巡前进的概率越高。",
    r: [1],
  },
  {
    t: "搭子的好坏",
    rule: "两面 > 嵌张 > 边张。孤张保留价值：3–7 > 2·8 > 1·9 > 字牌。",
    why: "两面等 2 种 8 枚，嵌张、边张只等 1 种 4 枚。",
    ex: [
      { s: "4p 5p", cap: "两面 · 等 3p6p" },
      { s: "4p 6p", cap: "嵌张 · 等 5p" },
      { s: "1p 2p", cap: "边张 · 等 3p" },
    ],
    r: [1],
  },
  {
    t: "对子留两组",
    rule: "门清时保留两组对子，有三组就拆一组；副露手可以留三组。",
    why: "一组做雀头，一组可以碰或成刻；对子多了门清很难听牌。",
    ex: [{ s: "2s 2s 7m 7m", cap: "两组对子" }],
    r: [1],
  },
  {
    t: "听牌了：默认立直",
    rule: "听牌后基线是立刻立直。默听是例外：愚形又没宝牌、领先、等现物、打点已经够高、还有很多改良。",
    trap: "常见错误：好型听牌却因为“怕放铳”而默听。",
    r: [1],
  },
  {
    t: "听牌形和枚数",
    rule: "两面 2 种 8 枚；亚两面、延张单骑 2 种 6 枚；双碰 2 种 4 枚；嵌张、边张 1 种 4 枚；单骑 1 种 3 枚。",
    ex: [
      { s: "3m 4m", cap: "两面 8 枚" },
      { s: "5s 5s 8m 8m", cap: "双碰 4 枚" },
      { s: "E", cap: "单骑 3 枚" },
    ],
    r: [1],
  },
  {
    t: "别人立直了：押还是引",
    rule: "看自己三件事：听牌、高打点（7700 以上）、好型。满足两项就押；一向听或更差、打点低、愚形占两项就弃和。",
    trap: "常见错误：两向听还在打危险牌。",
    r: [1],
  },
  {
    t: "弃和打什么",
    rule: "现物最安全 → 见过的字牌、筋 1·9 → 其他筋牌、No-chance → 无筋幺九 → 无筋中张最危险。",
    why: "筋只防两面；立直宣言牌的筋比平常危险，立直后切出的筋更可靠。",
    r: [1, 5],
  },
  {
    t: "吃碰的时机",
    rule: "鸣了能直接听牌、还能去掉愚形 → 鸣。鸣了还是两向听且愚形，或打点从 7700 以上掉到 2000 以下 → 不鸣。",
    r: [1],
  },
  {
    t: "看自己的成绩",
    rule: "天凤凤凰桌平均：和了 20.9%、放铳 12.9%、立直 16.9%、副露 34.6%。放铳率长期在 11–13% 就是正常水平。",
    why: "放铳率随段位上升而下降；至少 100 局再看数字，否则波动太大。",
    r: [4, 8, 9, 1],
  },
];

function NovicePath({ q }: { q: string }) {
  const shown = LESSONS.map((l, i) => ({ l, i })).filter(({ l }) => !q || JSON.stringify([l.t, l.why, l.trap, l.ex]).toLowerCase().includes(q) || String(l.rule).toLowerCase().includes(q));
  return (
    <div className="novice flex flex-col gap-5">
      <section className="novice-banner rise rounded-2xl px-6 py-5">
        <p className="text-[11px] font-semibold tracking-[0.2em] text-emerald-300/80">学习顺序</p>
        <div className="mt-3 grid gap-3 sm:grid-cols-3">
          {[
            ["① 押引 + 序盘方向", "最先学：别人立直怎么办，起手走哪条路"],
            ["② 牌效与听牌形", "进张、搭子、对子、听牌枚数"],
            ["③ 点数计算、读牌", "可以后放；读牌很少直接改变切牌"],
          ].map(([a, b], i) => (
            <div key={a} className="rounded-xl bg-black/15 px-4 py-3 ring-1 ring-white/10" style={{ ["--i" as string]: i }}>
              <p className="text-sm font-semibold text-ink">{a}</p>
              <p className="mt-0.5 text-xs leading-5 text-ink-3">{b}</p>
            </div>
          ))}
        </div>
        <p className="mt-3 text-[11px] text-ink-4">
          依据石井一馬（最高位）的学习建议，以及 Riichi Book I 的入门章节 <Refs r={[6, 1]} />
        </p>
      </section>

      <ol className="relative flex flex-col gap-4 pl-12">
        <span className="absolute top-2 bottom-2 left-[1.15rem] w-px bg-linear-to-b from-emerald-400/60 via-accent/40 to-transparent" aria-hidden />
        {shown.map(({ l, i }) => (
          <li key={l.t} className="rise relative" style={{ ["--i" as string]: Math.min(i, 10) }}>
            <span className="absolute top-3 -left-12 grid size-9 place-items-center rounded-full bg-canvas font-mono text-sm font-bold text-emerald-300 ring-2 ring-emerald-400/50 shadow-[0_0_14px_rgb(52_211_153/0.25)]">
              {String(i + 1).padStart(2, "0")}
            </span>
            <article className="novice-card spot lift grid gap-x-8 gap-y-3 rounded-2xl px-5 py-4 lg:grid-cols-[minmax(0,1fr)_auto]" onPointerMove={spot}>
              <div className="max-w-[52rem] min-w-0">
                <h3 className="text-base font-semibold text-ink">{l.t}</h3>
                <p className="mt-1.5 text-[14px] leading-6 text-ink">
                  {l.rule}
                  <Refs r={l.r} />
                </p>
                {l.why && <p className="mt-1 text-[13px] leading-6 text-ink-3">{l.why}</p>}
                {l.trap && <p className="mt-2 inline-block rounded-lg bg-amber-400/8 px-3 py-1.5 text-xs text-amber-200/90 ring-1 ring-amber-400/20">{l.trap}</p>}
              </div>
              {l.ex && (
                <div className="flex flex-wrap items-end gap-5 self-center rounded-xl bg-black/15 px-4 py-3 ring-1 ring-white/5">
                  {l.ex.map((e) => (
                    <Tiles key={e.cap} s={e.s} cap={e.cap} />
                  ))}
                </div>
              )}
            </article>
          </li>
        ))}
        {shown.length === 0 && <p className="text-sm text-ink-3">没有匹配的内容。</p>}
      </ol>
    </div>
  );
}

// ================================================================= 进阶
interface Row {
  k: string;
  v: ReactNode;
  r?: number[];
}
interface Section {
  p: number;
  t: string;
  en: string;
  rows: Row[];
  viz?: "waits" | "shanten" | "safety" | "bench";
}

const SECTIONS: Section[] = [
  {
    p: 1, t: "牌效率与牌理", en: "Efficiency", viz: "shanten",
    rows: [
      { k: "受入", v: "进张的种类与枚数。比较候选打法时先比一向听与听牌阶段的受入。", r: [1] },
      { k: "起手分布", v: "第一摸后多数手牌为 3–4 向听，约 20% 更好、约 10% 更差。", r: [2] },
      { k: "每步巡数", v: "平均每降一向听：5→4 0.84 巡，4→3 1.0，3→2 1.3，2→1 2.0。越接近听牌，每一步越慢。", r: [2] },
      { k: "搭子价值", v: "两面 > 嵌张 > 边张；孤张 3–7 > 2·8 > 1·9 > 字牌；嵌张中 35/46/57 优于 13/24/68/79。", r: [1] },
      { k: "对子数", v: "门清 2 组，副露手 3 组。", r: [1] },
      { k: "向听倒退", v: "只在一向听受入少于 2 种时考虑。", r: [1] },
    ],
  },
  {
    p: 2, t: "立直判断", en: "Riichi", viz: "waits",
    rows: [
      { k: "基线", v: "听牌即立（insta-riichi）。", r: [1] },
      { k: "默听条件", v: "愚形无宝牌、领先、等现物、打点已高、改良多。", r: [1] },
      { k: "好型 vs 打点", v: "荣和最低打点 < 5200：优先打点；≥ 5200：优先好型。", r: [1] },
      { k: "七对子", v: "宝牌单骑立直。", r: [1] },
      { k: "趋势", v: "凤凰桌近年的立直率高于早年牌谱。", r: [4] },
    ],
  },
  {
    p: 3, t: "押引", en: "Push / Fold",
    rows: [
      { k: "对听牌者", v: "听牌 / 高打点（≥ 7700）/ 好型 中占两项 → 押；一向听以下 / 低打点 / 愚形 占两项 → 引。", r: [1] },
      { k: "对立直", v: "听牌：只打 D 级以内（好型高打点例外）。一向听：打 C 级或更安全，满贯确定才打 D。两向听以上：B 级或更安全，否则弃和。", r: [1] },
      { k: "点差", v: "领先 2 万以上放铳反而增加（作者推测是故意送铳）；小幅领先副露增加；庄家立直率高。", r: [4] },
    ],
  },
  {
    p: 4, t: "危险度分级", en: "Safety tiers", viz: "safety",
    rows: [
      { k: "筋的细节", v: "筋中 1·9 最安全、3·7 最危险。见过的筋越多，剩下的无筋越危险：约 5 条之后每多一条死筋，无筋 +≈0.5%（两筋无筋 +≈1%）。", r: [3] },
      { k: "立直前后", v: "立直后切出的筋更可靠；立直宣言牌的筋比平常危险。", r: [5] },
    ],
  },
  {
    p: 5, t: "副露判断", en: "Calling",
    rows: [
      { k: "不鸣", v: "便宜且慢（鸣后仍两向听且愚形）；或打点从 7700+ 掉到 2000 以下。", r: [1] },
      { k: "鸣", v: "鸣了直接听牌并去掉愚形。", r: [1] },
      { k: "例外", v: "南四领先、场上 2 根以上立直棒、庄家落后、门清役牌。", r: [1] },
    ],
  },
  {
    p: 6, t: "读牌", en: "Hand reading",
    rows: [{ k: "定位", v: "想继续提升的玩家应学读牌，但它很少直接改变当下的切牌；优先级排在押引与牌效之后。", r: [6] }],
  },
  {
    p: 7, t: "AI 最优解怎么读", en: "Model reading",
    rows: [
      { k: "Mortal", v: "动作价值模型：对每个合法动作给出 Q 值，推荐 = argmax Q。「牌谱复盘」用的 Mortal-S42 就是这一系的社区模型，在「免费模型」里下载。", r: [10] },
      { k: "GRP", v: "全局奖励预测器：每局一行特征输入，输出 24 种终局名次排列的概率，用来算顺位概率，不参与选打法。", r: [10] },
      { k: "Suphx", v: "三项技术：全局奖励预测（把整场结果分摊到每局）、Oracle guiding（先看隐藏信息训练，再逐步去掉）、运行时策略自适应（每局开始用模拟对局微调）。天凤十段，评级高于 99.99% 的排名玩家。", r: [7] },
      { k: "复盘方法", v: "按 ΔQ 从大到小看偏离；落在 Top-3 内的多为近似等价，不必纠结；按立直 / 副露 / 押引分类找系统性偏差。（本工具的用法）" },
    ],
  },
  {
    p: 8, t: "成绩指标与目标区间", en: "Benchmarks", viz: "bench",
    rows: [
      { k: "风格区间", v: "放铳 10–11% 偏防守、12–13% 平均；副露 35–36%；立直 16–18%；和了 22–23%。放铳率随段位上升下降。", r: [8] },
      { k: "Riichi City", v: "传说段平均：和了约 24%、放铳约 11.8%、立直约 19.5%。", r: [9] },
      { k: "样本量", v: "至少 100 局才能可靠估计水平。", r: [1] },
    ],
  },
];

const WAITS: { s: string; name: string; kinds: number; n: number }[] = [
  { s: "3m 4m", name: "两面", kinds: 2, n: 8 },
  { s: "2m 3m 4m 4m", name: "亚两面", kinds: 2, n: 6 },
  { s: "3m 4m 5m 6m", name: "延张单骑", kinds: 2, n: 6 },
  { s: "5s 5s 8m 8m", name: "双碰", kinds: 2, n: 4 },
  { s: "4p 6p", name: "嵌张", kinds: 1, n: 4 },
  { s: "1p 2p", name: "边张", kinds: 1, n: 4 },
  { s: "E", name: "单骑", kinds: 1, n: 3 },
];

const SHANTEN_STEPS: [string, number][] = [["5→4", 0.84], ["4→3", 1.0], ["3→2", 1.3], ["2→1", 2.0]];

/** Riichi Book I ch8 的安全度表，按危险程度合并成五档 */
const TIERS: { g: string; c: string; items: string }[] = [
  { g: "S", c: "#34d399", items: "现物" },
  { g: "A", c: "#86efac", items: "已见过的字牌（见得越多越安全）· 筋 1·9" },
  { g: "B", c: "#fde047", items: "筋 4·5·6 · No-chance · 筋 2·8 · 筋 3·7 · 早巡 One-chance · 一张都没见过的字牌" },
  { g: "C", c: "#fb923c", items: "无筋 1·9 · 晚巡 One-chance" },
  { g: "D", c: "#f87171", items: "无筋 2·8 · 无筋 3·7 · 无筋 4·5·6（最危险）" },
];

const BENCH: { k: string; v: number; max: number }[] = [
  { k: "和了率", v: 20.87, max: 40 },
  { k: "放铳率", v: 12.86, max: 40 },
  { k: "立直率", v: 16.93, max: 40 },
  { k: "副露率", v: 34.58, max: 40 },
];

function Viz({ kind }: { kind: Section["viz"] }) {
  if (kind === "waits")
    return (
      <div className="mt-3 grid gap-1.5">
        {WAITS.map((w) => (
          <div key={w.name} className="grid grid-cols-[4.5rem_7rem_minmax(0,1fr)_5rem] items-center gap-3 text-xs">
            <span className="text-ink-2">{w.name}</span>
            <span className="flex origin-left scale-75 gap-0.5">{w.s.split(" ").map((t, i) => <Tile key={i} t={t} />)}</span>
            <span className="relative h-2 overflow-hidden rounded-full bg-line/50">
              <span className="grow-w absolute inset-y-0 left-0 rounded-full bg-linear-to-r from-accent to-accent-2" style={{ width: `${(w.n / 8) * 100}%` }} />
            </span>
            <span className="text-right font-mono whitespace-nowrap text-ink-3">{w.kinds} 种 {w.n} 枚</span>
          </div>
        ))}
        <p className="text-[10.5px] text-ink-4">枚数为不计自家与可见牌时的理论最大值 <Refs r={[1]} /></p>
      </div>
    );
  if (kind === "shanten")
    return (
      <div className="mt-3 flex max-w-2xl items-end gap-3">
        {SHANTEN_STEPS.map(([k, v]) => (
          <div key={k} className="flex flex-1 flex-col items-center gap-1">
            <span className="font-mono text-[11px] text-ink-2">{v.toFixed(2)}</span>
            <span className="w-full rounded-t-md bg-linear-to-t from-accent/40 to-accent-2/80" style={{ height: `${v * 34}px` }} />
            <span className="font-mono text-[10.5px] text-ink-4">{k}</span>
          </div>
        ))}
        <p className="w-28 shrink-0 text-[10.5px] leading-4 text-ink-4">每降一向听的平均巡数 <Refs r={[2]} /></p>
      </div>
    );
  if (kind === "safety")
    return (
      <div className="mt-3 flex flex-col gap-1.5">
        {TIERS.map((t) => (
          <div key={t.g} className="grid grid-cols-[1.75rem_minmax(0,1fr)] items-center gap-2.5">
            <span className="grid size-7 place-items-center rounded-md font-mono text-sm font-bold text-[#11131a]" style={{ background: t.c }}>{t.g}</span>
            <span className="rounded-md bg-black/15 px-2.5 py-1 text-xs text-ink-2 ring-1 ring-white/5" style={{ boxShadow: `inset 3px 0 0 ${t.c}` }}>{t.items}</span>
          </div>
        ))}
        <p className="text-[10.5px] text-ink-4">对立直者，由安全到危险；原表细分 16 级 <Refs r={[1]} /></p>
      </div>
    );
  if (kind === "bench")
    return (
      <div className="mt-3 flex flex-col gap-1.5">
        {BENCH.map((b) => (
          <div key={b.k} className="grid grid-cols-[3.5rem_minmax(0,1fr)_3.5rem] items-center gap-3 text-xs">
            <span className="text-ink-2">{b.k}</span>
            <span className="relative h-2 overflow-hidden rounded-full bg-line/50">
              <span className="grow-w absolute inset-y-0 left-0 rounded-full bg-linear-to-r from-sky-400/70 to-accent-2" style={{ width: `${(b.v / b.max) * 100}%` }} />
            </span>
            <span className="text-right font-mono text-ink-3">{b.v.toFixed(1)}%</span>
          </div>
        ))}
        <p className="text-[10.5px] text-ink-4">天凤凤凰桌平均玩家，平均和了 5,638 点 <Refs r={[4]} /></p>
      </div>
    );
  return null;
}

function AdvancedHandbook({ q }: { q: string }) {
  const secs = SECTIONS.map((s) => ({ ...s, rows: s.rows.filter((r) => !q || `${s.t} ${s.en} ${r.k} ${String(r.v)}`.toLowerCase().includes(q)) })).filter((s) => s.rows.length || (!q && s.viz));
  return (
    <div className="grid gap-4 xl:grid-cols-2">
      {secs.map((s, i) => (
        <section key={s.p} className="adv-card card-edge rise rounded-2xl px-5 py-4" style={{ ["--i" as string]: i }}>
          <header className="mb-2.5 flex items-baseline gap-2.5">
            <span className="rounded-md bg-accent/15 px-1.5 font-mono text-xs font-bold text-accent-soft ring-1 ring-accent/35">P{s.p}</span>
            <h3 className="term-title">{s.t}</h3>
            <span className="mono-label">{s.en}</span>
          </header>
          <dl className="flex flex-col">
            {s.rows.map((r) => (
              <div key={r.k} className="grid grid-cols-[6.5rem_minmax(0,1fr)] gap-3 border-t border-line-soft/60 py-2 first:border-t-0">
                <dt className="font-mono text-[12px] text-accent-soft">{r.k}</dt>
                <dd className="text-[13px] leading-6 text-ink-2">
                  {r.v}
                  <Refs r={r.r} />
                </dd>
              </div>
            ))}
          </dl>
          {!q && <Viz kind={s.viz} />}
        </section>
      ))}
      {secs.length === 0 && <p className="text-sm text-ink-3">没有匹配的内容。</p>}
    </div>
  );
}

// ================================================================= 术语表
interface Term {
  t: string;
  en?: string;
  cat: string;
  def: string;
  f?: string;
  r?: number[];
}

const TERMS: Term[] = [
  { cat: "模型指标", t: "决策点", en: "decision point", def: "需要做选择且合法动作不止一个的时刻：自家摸牌后、立直宣言后、副露后打牌，以及他家打牌后能否吃碰杠荣。只有一个合法动作的时刻不计。" },
  { cat: "模型指标", t: "策略概率 π", en: "policy", def: "模型对每个合法动作给出的选择概率。界面里的「π(推荐)」是首选动作的概率。" },
  { cat: "模型指标", t: "Q 值", en: "action value", def: "模型估计的某个动作的长期价值（对终局结果的期望贡献）。只在同一决策点的动作之间比较才有意义。" },
  { cat: "模型指标", t: "ΔQ（Q 值损失）", en: "Q-loss", def: "首选动作与实际动作的 Q 值差。一致时为 0。用于衡量一次偏离的代价，ΣΔQ 为累计损失。", f: "ΔQ = Q(argmax π) − Q(a_actual)" },
  { cat: "模型指标", t: "Top-1 一致率", en: "top-1 agreement", def: "实际动作等于模型首选动作的决策点比例。赤五与普通五视为同一动作。", f: "一致决策点 / 决策点" },
  { cat: "模型指标", t: "Top-3 一致率", en: "top-3 agreement", def: "实际动作落在模型概率前三名之内的比例，比 Top-1 更能容忍近似等价的选择。" },
  { cat: "模型指标", t: "95% 置信区间（Wilson）", en: "Wilson score interval", def: "比例估计的不确定范围。样本少时区间宽；n < 30 的分组在界面上用 * 标出，结论不稳定。", f: "(p + z²/2n ± z·√(p(1−p)/n + z²/4n²)) / (1 + z²/n), z = 1.96" },
  { cat: "模型指标", t: "倾向偏差", en: "bias", def: "按动作类别统计的系统性偏离。立直/副露「过度」= 实际选了而模型没选；「不足」= 模型选了而实际没选；和了「见逃」= 模型选和了而实际没和。" },
  { cat: "牌效", t: "向听数", en: "shanten", def: "距离听牌还差的最少换牌次数。0 = 听牌，−1 = 和了形。本工具按一般形、七对子、国士无双三种取最小值，14 张时取打出一张后的最小值。" },
  { cat: "牌效", t: "有效进张", en: "ukeire", def: "能让向听数减少的牌的剩余枚数。" },
  { cat: "牌效", t: "巡目阶段", en: "game stage", def: "按自家摸牌次数划分：序盘 1–6、中盘 7–12、终盘 13 以后。" },
  { cat: "战术统计", t: "和了率", en: "win rate", def: "自家和了的局数占总局数的比例。", f: "和了局数 / 总局数" },
  { cat: "战术统计", t: "放铳率", en: "deal-in rate", def: "自家打出的牌被他家荣和的局数比例。", f: "放铳局数 / 总局数" },
  { cat: "战术统计", t: "立直率", en: "riichi rate", def: "自家立直成立（reach_accepted）的局数比例。", f: "立直局数 / 总局数" },
  { cat: "战术统计", t: "副露率", en: "call rate", def: "自家有吃、碰或明杠的局数比例（暗杠不算副露）。", f: "副露局数 / 总局数" },
  { cat: "战术统计", t: "流局听牌率", en: "tenpai at draw", def: "荒牌流局时自家听牌的比例。根据流局罚符的点数变动判断；四家同为听牌或同为不听时无法区分，不计入分母。" },
  { cat: "战术统计", t: "平均打点", en: "average win value", def: "每次和了的平均得点（含本场与供托）。", f: "和了得点 / 和了次数" },
  { cat: "战术统计", t: "平均和了巡目", en: "average win turn", def: "和了时自家已摸牌的次数，越小越快。雷达图把它反向作为「速度」。" },
  { cat: "战术统计", t: "收支比", en: "win/deal-in ratio", def: "和了得点总和与放铳失点总和之比，大于 1 表示攻守收支为正。" },
  { cat: "战术统计", t: "平均顺位", en: "average placement", def: "完整对局（有 end_game）的终局名次平均值。同分时座位号小者在前。", f: "Σ 名次 / 对局数" },
  { cat: "战术统计", t: "战术画像（雷达图）", en: "radar profile", def: "六项指标按参考区间线性归一化到 0–1：和了率 15–35%、放铳率 6–18%（反向）、立直率 10–30%、副露率 15–45%、平均打点 4500–8500、和了巡目 9–14（反向）。区间只用于作图，不是评价标准。" },
  { cat: "系统", t: "MJAI", def: "麻将 AI 通用的事件格式，一行一个 JSON 事件（start_kyoku、tsumo、dahai、hora 等）。牌谱复盘只读这种文件，离线进行。" },
  { cat: "系统", t: "Mortal", def: "开源的四人麻将模型。复盘时在本机对每个决策点算一次，结果存在本机，下次打开直接读取。", r: [10] },
  { cat: "系统", t: "启动预算", en: "startup budget", def: "启动链路里每一环最多等 10 秒。超过就在启动链路和启动耗时里标红。" },
  { cat: "防守", t: "现物", en: "genbutsu", def: "立直者自己打过的牌。振听规则下他不能荣和这张，是唯一完全安全的牌。", r: [1] },
  { cat: "防守", t: "筋", en: "suji", def: "与对方打过的牌相隔 3 的牌（打过 4，则 1、7 为筋）。只对两面听牌安全，对嵌张、单骑、双碰无效。", r: [1, 3] },
  { cat: "防守", t: "无筋", en: "musuji", def: "两侧都没有被打过的数牌，对两面听牌没有保护，中张无筋最危险。", r: [1, 3] },
  { cat: "防守", t: "No-chance / One-chance", def: "某张牌四枚全部可见时，以它为一边的两面不可能成立（No-chance）；可见三枚时只剩一种可能（One-chance）。", r: [1] },
  { cat: "防守", t: "弃和", en: "betaori", def: "放弃和了，只打安全牌避免放铳。", r: [1] },
  { cat: "防守", t: "送铳", en: "sashikomi", def: "故意打出可能放铳的牌，用小的损失结束对局或保住顺位。", r: [4] },
  { cat: "牌效", t: "好型 / 愚形", def: "好型：两面等两种以上、枚数多的听牌；愚形：嵌张、边张、单骑等一种牌的听牌。", r: [1] },
  { cat: "牌效", t: "向听倒退", en: "shanten back", def: "主动把向听数退一步以换取更好的形。Riichi Book I 的基准：只在一向听受入少于 2 种时考虑。", r: [1] },
  { cat: "立直", t: "即立", en: "insta-riichi", def: "听牌后立刻立直。现代主流打法的基线，默听是有条件的例外。", r: [1] },
  { cat: "立直", t: "默听", en: "dama", def: "门清听牌但不立直。保留改良、换听和隐藏听牌的余地，代价是少一番和放弃一发、里宝牌。", r: [1] },
  { cat: "战术统计", t: "押引", en: "push / fold", def: "对手先制（尤其立直）时，继续进攻还是弃和的判断。依据：自家向听、打点、待ち质量和对手威胁。", r: [1] },
  { cat: "战术统计", t: "安定段位", en: "stable rank", def: "按当前顺位分布长期打下去收敛到的段位（天凤用语），比当前段位更能反映实力。", r: [7] },
];

function TermList({ q }: { q: string }) {
  const [cat, setCat] = useState<string | null>(null);
  const cats = [...new Set(TERMS.map((t) => t.cat))];
  const shown = TERMS.filter((t) => (!cat || t.cat === cat) && (!q || `${t.t} ${t.en ?? ""} ${t.def} ${t.f ?? ""}`.toLowerCase().includes(q)));
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap gap-1.5">
        {[null, ...cats].map((c) => (
          <button
            key={String(c)}
            onClick={() => setCat(c)}
            className={`rounded-full px-3 py-1 text-xs ring-1 transition-colors ${cat === c ? "bg-accent/20 text-ink ring-accent/50" : "text-ink-3 ring-line hover:bg-raised hover:text-ink"}`}
          >
            {c ?? "全部"} <span className="text-ink-4">{c ? TERMS.filter((t) => t.cat === c).length : TERMS.length}</span>
          </button>
        ))}
      </div>
      <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,21rem),1fr))] gap-3">
        {shown.map((t, i) => (
          <article key={t.t} className="card-edge spot lift rise rounded-2xl px-4 py-3" style={{ ["--i" as string]: Math.min(i, 14) }} onPointerMove={spot}>
            <div className="flex items-baseline gap-2">
              <h3 className="text-[14px] font-semibold text-ink">{t.t}</h3>
              {t.en && <span className="font-mono text-[11px] text-ink-4">{t.en}</span>}
              <span className="ml-auto rounded-md bg-raised px-1.5 text-[10px] text-ink-3 ring-1 ring-line-soft">{t.cat}</span>
            </div>
            <p className="mt-1.5 text-[13px] leading-6 text-ink-2">
              {t.def}
              <Refs r={t.r} />
            </p>
            {t.f && <pre className="mt-2 overflow-x-auto rounded-lg bg-black/25 px-3 py-2 font-mono text-[12px] text-accent-soft ring-1 ring-line-soft selectable">{t.f}</pre>}
          </article>
        ))}
        {shown.length === 0 && <p className="text-sm text-ink-3">没有匹配的术语。</p>}
      </div>
    </div>
  );
}

// ================================================================= 页面
type Track = "novice" | "advanced" | "terms";
const TRACK_KEY = "mahjongtech.glossary";
const TRACKS: { id: Track; label: string; sub: string }[] = [
  { id: "novice", label: "新手入门", sub: `${LESSONS.length} 课` },
  { id: "advanced", label: "进阶手册", sub: `P1–P${SECTIONS.length}` },
  { id: "terms", label: "术语表", sub: `${TERMS.length} 条` },
];

export function GlossaryPage() {
  const [track, setTrack] = useState<Track>(() => {
    const v = localStorage.getItem(TRACK_KEY);
    return v === "advanced" || v === "terms" ? v : "novice";
  });
  const [q, setQ] = useState("");
  const key = q.trim().toLowerCase();
  const pick = (t: Track) => {
    setTrack(t);
    localStorage.setItem(TRACK_KEY, t);
  };
  const cmd = useMemo(() => `man riichi-${track}${key ? ` | grep "${q.trim()}"` : ""}`, [track, key, q]);
  return (
    <div className="flex flex-col gap-5 pb-6">
      <PageHead path="study" cmd={cmd} title="术语与教学" note="新手入门、进阶手册和术语表，都附出处。">
        <div className="flex rounded-lg bg-inset p-0.5 ring-1 ring-line" role="tablist">
          {TRACKS.map((t) => (
            <button
              key={t.id}
              role="tab"
              aria-selected={track === t.id}
              onClick={() => pick(t.id)}
              className={`rounded-md px-3 py-1 text-xs transition-colors ${track === t.id ? (t.id === "novice" ? "bg-emerald-500 text-[#06281c]" : "bg-accent text-white") + " shadow" : "text-ink-3 hover:bg-raised hover:text-ink"}`}
            >
              {t.label} <span className="opacity-70">{t.sub}</span>
            </button>
          ))}
        </div>
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="搜索"
          className="w-44 rounded-lg bg-inset px-3 py-1.5 text-sm text-ink ring-1 ring-line outline-none placeholder:text-ink-4 focus:ring-accent/60"
        />
      </PageHead>

      {track === "novice" && <NovicePath q={key} />}
      {track === "advanced" && <AdvancedHandbook q={key} />}
      {track === "terms" && <TermList q={key} />}

      <Panel title="出处" note="点编号打开原文">
        <ol className="grid gap-x-6 gap-y-1.5 text-xs md:grid-cols-2">
          {REFS.map((r) => (
            <li key={r.id} className="flex items-baseline gap-2">
              <span className="font-mono text-accent-soft">[{r.id}]</span>
              <button className="truncate text-left text-ink-2 hover:text-accent-soft" onClick={() => api.open(r.url)} title={r.url}>
                {r.label}
              </button>
              <span className="truncate text-ink-4">{r.note}</span>
            </li>
          ))}
        </ol>
        <p className="mt-3 text-[11px] leading-5 text-ink-4">
          只收录资料正文给出的规则和数字；博客图表里的数值未能逐项核对，没有引用。规则类结论来自单一教材时按该教材原意转述，实战中仍需结合场况。
        </p>
      </Panel>
    </div>
  );
}
