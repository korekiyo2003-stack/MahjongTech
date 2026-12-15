// HUD 皮肤库：形态、布局、独立皮肤和显示内容。上面的预览就是真正的 HUD，改完马上看到。
import { MONO_FONTS, SANS_FONTS, TILE_SKINS, spot } from "../design";
import { DEFAULT_HUD, setHud, useHudSkin, type HudLayout, type HudPart, type HudStyleId } from "../hud";
import { tableAt, type Ev } from "../table";
import { HUD_THEMES } from "../themes";
import type { ReviewDecision } from "../types";
import { btn } from "../ui";
import { Hud } from "./Hud";
import { IconCheck } from "./Icons";
import { PageHead, Panel, Seg } from "./Parts";

const STYLES: { id: HudStyleId; name: string; desc: string }[] = [
  { id: "classic", name: "经典", desc: "实体卡片，信息最全" },
  { id: "cyber", name: "赛博战术舱", desc: "发光边框，首选动作放大" },
  { id: "ink", name: "和风玄墨", desc: "墨底朱印，明朝体局名" },
  { id: "minimal", name: "极简轻浮窗", desc: "只留手牌和对照" },
  { id: "glass_pro", name: "毛玻璃透视", desc: "半透明磨砂，透出背景" },
];
const LAYOUTS: { id: HudLayout; name: string; panes: string }[] = [
  { id: 1, name: "一栏", panes: "全部叠在一起" },
  { id: 2, name: "两栏", panes: "牌桌 | 手牌和对照" },
  { id: 3, name: "三栏", panes: "手牌在上，牌桌 | 对照" },
];
const PARTS: { key: HudPart; name: string; desc: string }[] = [
  { key: "scores", name: "四家点数", desc: "自风、点数、立直标记" },
  { key: "dora", name: "宝牌指示牌", desc: "随开杠增加" },
  { key: "rivers", name: "四家牌河", desc: "摸切变淡，立直宣言牌红框" },
  { key: "others", name: "别家手牌", desc: "牌谱里有记录才显示" },
  { key: "hand", name: "自己的手牌", desc: "含摸到的牌和副露" },
  { key: "shanten", name: "向听数", desc: "复盘过的牌谱才有" },
  { key: "advice", name: "实际与首选", desc: "这一手打了什么，模型首选什么" },
  { key: "candidates", name: "候选动作", desc: "前四个动作的概率" },
];
const PRESETS: { name: string; on: HudPart[] }[] = [
  { name: "全部显示", on: PARTS.map((p) => p.key) },
  { name: "只看牌局", on: ["scores", "dora", "rivers", "hand"] },
  { name: "只看对照", on: ["hand", "shanten", "advice", "candidates"] },
];

// 预览用的一小段牌局
const SAMPLE: Ev[] = [
  { type: "start_kyoku", bakaze: "S", kyoku: 2, honba: 1, kyotaku: 0, oya: 1, scores: [27300, 31800, 18900, 22000], dora_marker: "4p",
    tehais: [["2m", "3m", "4m", "6m", "7m", "3p", "4p", "5pr", "5s", "6s", "8s", "8s", "C"], ["1m", "9m", "2p", "3p", "7p", "8p", "1s", "3s", "E", "E", "W", "N", "P"],
      ["1m", "4m", "6m", "9p", "9p", "2s", "3s", "4s", "7s", "S", "W", "F", "F"], ["5m", "8m", "9m", "1p", "6p", "6p", "7p", "2s", "5s", "9s", "S", "N", "C"]] },
  ...([[1, "5p", "N"], [2, "8p", "1m"], [3, "7s", "C"], [0, "P", "C"], [1, "4s", "9m"], [2, "5s", "W"], [3, "8p", "N"], [0, "1p", "P"], [1, "6p", "W"], [2, "3p", "S"], [3, "9m", "S"], [0, "9p", "1p"],
    [1, "4p", "1m"], [2, "7p", "3p"], [3, "6s", "1p"], [0, "S", "9p"]] as [number, string, string][]).flatMap(([actor, pai, out]) => [
    { type: "tsumo", actor, pai }, { type: "dahai", actor, pai: out, tsumogiri: pai === out }]),
  { type: "tsumo", actor: 1, pai: "9s" }, { type: "reach", actor: 1 }, { type: "dahai", actor: 1, pai: "9s", tsumogiri: true }, { type: "reach_accepted", actor: 1 },
  { type: "tsumo", actor: 2, pai: "2m" }, { type: "dahai", actor: 2, pai: "2m", tsumogiri: true },
  { type: "tsumo", actor: 3, pai: "1s" }, { type: "dahai", actor: 3, pai: "1s", tsumogiri: true },
  { type: "tsumo", actor: 0, pai: "5m" },
];
const TABLE = tableAt(SAMPLE, SAMPLE.length - 1)!;
const DECISION = {
  match: false, actual: "discard:8s", actual_label: "打 8s", actual_prob: 0.21, best: "discard:S", best_label: "打 南", best_prob: 0.64, shanten: 1, shanten_after_best: 1,
  top: [["discard:S", 0.64], ["discard:8s", 0.21], ["discard:7m", 0.09], ["discard:6m", 0.04]].map(([action, prob]) => ({ action, label: "", prob, q: 0 })),
} as unknown as ReviewDecision;

export function HudStudioPage({ onOpenDesign, onOpenReview }: { onOpenDesign: () => void; onOpenReview: () => void }) {
  const { prefs, skin, theme } = useHudSkin();
  const own = (p: Parameters<typeof setHud>[0]["skin"]) => setHud({ follow: false, skin: { ...skin, ...p } });
  const slim = prefs.style === "minimal";

  return (
    <div className="flex flex-col gap-6 pb-8" data-testid="hud-studio-page">
      <PageHead path="hud" cmd={`style=${prefs.style} layout=${prefs.layout} skin=${prefs.follow ? "design" : skin.theme}`} title="HUD 皮肤库" note="HUD 用来回放打完的牌谱，并显示每一手和模型首选的对照。这里可以给它单独换一套皮肤，不影响主界面。">
        <button className={`${btn.base} ${btn.ghost}`} onClick={onOpenDesign}>
          去设计库
        </button>
        <button className={`${btn.base} ${btn.ghost}`} onClick={() => setHud(DEFAULT_HUD)}>
          恢复默认
        </button>
        <button className={`${btn.base} ${btn.primary}`} onClick={onOpenReview}>
          打开牌谱回放
        </button>
      </PageHead>

      <Hud table={TABLE} seat={0} decision={DECISION} ready names={["自己", "下家", "对家", "上家"]} />

      <div className="grid gap-5 xl:grid-cols-2">
        <Panel title="形态">
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
            {STYLES.map((s) => (
              <button
                key={s.id}
                aria-pressed={prefs.style === s.id}
                onClick={() => setHud({ style: s.id })}
                className={`rounded-xl px-3 py-2.5 text-left ring-1 transition-colors ${prefs.style === s.id ? "bg-accent/18 ring-2 ring-accent" : "bg-inset/70 ring-line-soft hover:ring-ink-4"}`}
              >
                <span className="block text-sm font-semibold text-ink">{s.name}</span>
                <span className="mt-0.5 block text-[11.5px] leading-4 text-ink-3">{s.desc}</span>
              </button>
            ))}
          </div>
        </Panel>
        <Panel title="布局和透明度" note={slim ? "极简形态固定为一栏" : undefined}>
          <div className={`grid grid-cols-3 gap-2 ${slim ? "opacity-50" : ""}`}>
            {LAYOUTS.map((l) => (
              <button
                key={l.id}
                disabled={slim}
                aria-pressed={prefs.layout === l.id}
                onClick={() => setHud({ layout: l.id })}
                className={`rounded-xl px-3 py-2.5 text-left ring-1 transition-colors ${prefs.layout === l.id ? "bg-accent/18 ring-2 ring-accent" : "bg-inset/70 ring-line-soft hover:ring-ink-4"}`}
              >
                <span className="block text-sm font-semibold text-ink">{l.name}</span>
                <span className="mt-0.5 block text-[11.5px] leading-4 text-ink-3">{l.panes}</span>
              </button>
            ))}
          </div>
          <label className="mt-4 flex items-center gap-3 text-sm text-ink-2">
            不透明度
            <input type="range" min={0.5} max={1} step={0.02} value={prefs.opacity} onChange={(e) => setHud({ opacity: Number(e.target.value) })} className="flex-1 accent-[var(--color-accent)]" />
            <span className="w-10 text-right font-mono text-xs text-ink-3">{Math.round(prefs.opacity * 100)}%</span>
          </label>
        </Panel>
      </div>

      <Panel
        title="皮肤"
        note={
          <Seg label="皮肤来源" value={prefs.follow ? "follow" : "own"} onChange={(v) => setHud({ follow: v === "follow" })} items={[["follow", "跟随设计库"], ["own", "单独一套"]]} />
        }
      >
        <div className={`grid grid-cols-[repeat(auto-fill,minmax(10.5rem,1fr))] gap-2.5 ${prefs.follow ? "opacity-70" : ""}`}>
          {HUD_THEMES.map((t) => {
            const on = theme.id === t.id;
            return (
              <button
                key={t.id}
                onPointerMove={spot}
                aria-pressed={on}
                onClick={() => own({ theme: t.id })}
                title={t.note}
                className={`spot flex items-center gap-2.5 rounded-xl px-2.5 py-2 text-left ring-1 transition-all ${on ? "bg-raised ring-2 ring-accent" : "bg-inset/70 ring-line-soft hover:ring-ink-4"}`}
              >
                <span className="flex size-7 shrink-0 items-center justify-center gap-0.5 rounded-md" style={{ background: t.colors.surface, boxShadow: `inset 0 0 0 1px ${t.colors.line}` }}>
                  <i className="size-2 rounded-full" style={{ background: t.colors.accent }} />
                  <i className="size-2 rounded-full" style={{ background: t.colors.accent2 }} />
                </span>
                <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-ink">{t.name}</span>
                {on && <IconCheck className="size-3.5 shrink-0 text-accent-soft" />}
              </button>
            );
          })}
        </div>
        <div className="mt-4 flex flex-wrap items-center gap-x-6 gap-y-3 text-xs text-ink-3">
          <span className="flex items-center gap-2">
            材质
            <Seg label="材质" value={skin.panel} onChange={(panel) => own({ panel })} items={[["terminal", "终端"], ["glass", "玻璃"], ["solid", "实体"]]} />
          </span>
          <span className="flex items-center gap-2">
            边角
            <Seg label="边角" value={skin.radius} onChange={(radius) => own({ radius })} items={[["round", "圆角"], ["sharp", "直角"]]} />
          </span>
          <span className="flex items-center gap-2">
            牌面
            <Seg label="牌面" value={skin.tile} onChange={(tile) => own({ tile })} items={TILE_SKINS.map((t) => [t.id, t.name, t.note] as const)} />
          </span>
          <span className="flex items-center gap-2">
            数字字体
            <Seg label="数字字体" value={skin.mono} onChange={(mono) => own({ mono })} items={MONO_FONTS.map((f) => [f.id, f.name] as const)} />
          </span>
          <span className="flex items-center gap-2">
            界面字体
            <Seg label="界面字体" value={skin.sans} onChange={(sans) => own({ sans })} items={SANS_FONTS.map((f) => [f.id, f.name] as const)} />
          </span>
        </div>
        {prefs.follow && <p className="mt-3 text-xs text-ink-4">现在跟着设计库走。点上面任意一项，就会改成单独一套。</p>}
      </Panel>

      <Panel
        title="显示内容"
        note={
          <span className="flex gap-1.5">
            {PRESETS.map((p) => (
              <button
                key={p.name}
                onClick={() => setHud({ show: Object.fromEntries(PARTS.map((x) => [x.key, p.on.includes(x.key)])) })}
                className="rounded-lg bg-inset px-2.5 py-1 text-xs text-ink-2 ring-1 ring-line-soft hover:text-ink hover:ring-accent"
              >
                {p.name}
              </button>
            ))}
          </span>
        }
      >
        <div className="grid gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
          {PARTS.map((p) => {
            const on = prefs.show[p.key];
            return (
              <label key={p.key} className={`flex cursor-pointer items-start gap-3 rounded-xl p-3 ring-1 transition-colors ${on ? "bg-surface/90 ring-accent/45" : "bg-inset/50 ring-line-soft"}`}>
                <span className="min-w-0 flex-1">
                  <span className={`block text-[13px] font-semibold ${on ? "text-ink" : "text-ink-3"}`}>{p.name}</span>
                  <span className="mt-0.5 block text-[11.5px] leading-4 text-ink-4">{p.desc}</span>
                </span>
                <input type="checkbox" checked={on} onChange={(e) => setHud({ show: { [p.key]: e.target.checked } })} className="mt-0.5 size-4 shrink-0 accent-[var(--color-accent)]" />
              </label>
            );
          })}
        </div>
      </Panel>
    </div>
  );
}
