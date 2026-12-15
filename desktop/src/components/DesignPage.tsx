import { useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "../api";
import {
  DEFAULT_DESIGN, EFFECTS, GALLERIES, MONO_FONTS, SANS_FONTS, SCENES, THEMES, TILE_SKINS, contrast, hue, setDesign, shrinkImage, spot,
  themeById, useDesign, wcagGrade, type Design, type EffectId, type Motion, type PanelStyle, type ThemePreset,
} from "../design";
import type { HudPreferences, HudStyleId, HudWindowLayout } from "../types";
import { CANVAS_FX } from "../effects";
import { btn } from "../ui";
import { FxSurface } from "./Backdrop";
import { IconCheck, IconExternal, IconFolder } from "./Icons";

/** 设计库：配色主题、面板质感、背景特效、背景图与 HUD 联动。 */
export function DesignPage({ onToast, onOpenHudStudio }: { onToast: (text: string, kind?: "error" | "info") => void; onOpenHudStudio?: () => void }) {
  const d = useDesign();
  const open = (url: string) => api.open(url).catch((e) => onToast(String(e)));
  const pal = `${d.theme}${d.accent ?? ""}`;

  return (
    <div className="flex flex-col gap-6 pb-6">
      {/* ------------------------------------------------ 标题 */}
      <header className="term">
        <div className="term-bar">
          <span className="term-dots" aria-hidden>
            <i />
            <i />
            <i />
          </span>
          <span className="truncate">
            <span className="text-emerald-300/80">mahjong@desk</span>
            <span className="text-ink-4">:</span>
            <span className="text-accent-soft">~/design</span>
            <span className="text-ink-4">$ </span>
            <span className="text-ink-2">
              design set --theme {d.theme}
              {d.accent ? ` --accent ${d.accent}` : ""} --fx {d.effect} --panel {d.panel} --scale {d.scale.toFixed(2)} --motion {d.motion}
            </span>
          </span>
        </div>
        <div className="flex flex-wrap items-end gap-x-6 gap-y-3 px-6 py-5">
          <div className="min-w-0">
            <h2 className="term-title !text-xl">设计库</h2>
            <p className="mt-1.5 max-w-2xl text-sm leading-6 text-ink-3">
              {THEMES.length} 套配色 · {EFFECTS.length - 1} 种背景特效 · {SCENES.length} 个场景预设。配置写入 localStorage（mahjongtech.design），即时生效并实时联动 HUD。
            </p>
          </div>
          <button className={`${btn.base} ${btn.secondary} ml-auto shrink-0`} onClick={() => setDesign({ ...DEFAULT_DESIGN, bgImage: d.bgImage })}>
            恢复默认
          </button>
        </div>
      </header>

      {/* ------------------------------------------------ HUD 多设计风格 & 多窗拆分联动 */}
      <HudDesignSyncPanel onToast={onToast} onOpenHudStudio={onOpenHudStudio} />

      {/* ------------------------------------------------ 场景预设 */}
      <Section title="场景预设" tag="scenes" note="配色 + 特效 + 面板 + 圆角，一次切换">
        <div className="grid grid-cols-[repeat(auto-fill,minmax(11rem,1fr))] gap-3">
          {SCENES.map((sc, i) => {
            const t = themeById(sc.patch.theme ?? d.theme).colors;
            const on = sc.patch.theme === d.theme && sc.patch.effect === d.effect && sc.patch.panel === d.panel && sc.patch.radius === d.radius && !d.accent;
            return (
              <button
                key={sc.id}
                onClick={() => setDesign(sc.patch)}
                onPointerMove={spot}
                className={`spot lift rise group relative overflow-hidden rounded-xl px-3.5 py-3 text-left ring-1 ${on ? "ring-2 ring-accent" : "ring-line hover:ring-ink-4"}`}
                style={{ ["--i" as string]: i, background: `linear-gradient(135deg, ${t.surface}, ${t.canvas})` }}
              >
                <span
                  className="absolute -top-6 -right-6 size-20 rounded-full opacity-60 blur-xl transition-transform duration-500 group-hover:scale-150"
                  style={{ background: `radial-gradient(circle, ${t.accent}, transparent 70%)` }}
                />
                <span className="relative flex items-center gap-1.5">
                  <i className="size-2.5 rounded-full" style={{ background: t.accent }} />
                  <i className="size-2.5 rounded-full" style={{ background: t.accent2 }} />
                  {on && (
                    <span className="ml-auto" style={{ color: t.accentSoft }}>
                      <IconCheck className="size-3.5" />
                    </span>
                  )}
                </span>
                <span className="relative mt-2 block text-sm font-semibold" style={{ color: t.ink }}>
                  {sc.name}
                </span>
                <span className="relative block truncate font-mono text-[10.5px]" style={{ color: t.ink3 }}>
                  {sc.note}
                </span>
              </button>
            );
          })}
        </div>
      </Section>

      {/* ------------------------------------------------ 配色 */}
      <Section title="配色主题" tag="themes" note={<AccentPicker d={d} />}>
        <div className="grid grid-cols-[repeat(auto-fill,minmax(15.5rem,1fr))] gap-4">
          {THEMES.map((t, i) => (
            <ThemeCard key={t.id} t={t} i={i} active={d.theme === t.id} onPick={() => setDesign({ theme: t.id })} onOpen={open} />
          ))}
        </div>
      </Section>

      {/* ------------------------------------------------ 特效 */}
      <Section
        title="背景特效"
        tag="backdrop"
        note={
          <label className="flex items-center gap-2">
            强度
            <input
              type="range"
              min={0.2}
              max={1}
              step={0.05}
              value={d.intensity}
              onChange={(e) => setDesign({ intensity: Number(e.target.value) })}
              className="w-36 accent-[var(--color-accent)]"
            />
            <span className="w-9 font-mono text-ink-2">{Math.round(d.intensity * 100)}%</span>
          </label>
        }
      >
        <div className="grid grid-cols-[repeat(auto-fill,minmax(13.5rem,1fr))] gap-4">
          {EFFECTS.map((e, i) => (
            <EffectCard key={e.id} id={e.id} name={e.name} note={e.note} local={e.local} interactive={e.interactive} i={i} d={d} pal={pal} />
          ))}
        </div>
      </Section>

      {/* ------------------------------------------------ 背景图 + 质感 */}
      <div className="@container">
        <div className="grid grid-cols-1 gap-6 @4xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
          <Section title="本地背景图" tag="wallpaper" note="JPEG 重编码 · 长边 ≤ 1920 px">
            <BgImagePicker d={d} onToast={onToast} />
          </Section>
          <div className="flex flex-col gap-6">
            <Section title="面板质感" tag="panel">
              <div className="grid grid-cols-3 gap-3">
                {(
                  [
                    ["terminal", "终端", "标题栏 + 扫描线"],
                    ["glass", "玻璃", "backdrop-filter 模糊"],
                    ["solid", "实体", "不透明"],
                  ] as [PanelStyle, string, string][]
                ).map(([id, name, note]) => (
                  <Choice key={id} active={d.panel === id} onClick={() => setDesign({ panel: id })} name={name} note={note}>
                    <PanelMini kind={id} />
                  </Choice>
                ))}
              </div>
            </Section>
            <Section title="圆角" tag="radius">
              <div className="grid grid-cols-2 gap-3">
                <Choice active={d.radius === "round"} onClick={() => setDesign({ radius: "round" })} name="圆角" note="12–16 px">
                  <span className="block h-8 w-14 rounded-xl border-2 border-accent-soft/70" />
                </Choice>
                <Choice active={d.radius === "sharp"} onClick={() => setDesign({ radius: "sharp" })} name="直角" note="2–3 px">
                  <span className="block h-8 w-14 rounded-[3px] border-2 border-accent-soft/70" />
                </Choice>
              </div>
            </Section>
          </div>
        </div>
      </div>

      {/* ------------------------------------------------ 排版 · 动态 · 牌面 */}
      <div className="@container">
        <div className="grid grid-cols-1 gap-6 @4xl:grid-cols-3">
          <Section title="排版与缩放" tag="type">
            <div className="card-edge flex flex-col gap-3 rounded-2xl p-4 text-xs text-ink-3">
              <label className="grid grid-cols-[3.2rem_minmax(0,1fr)_3rem] items-center gap-3">
                缩放
                <input
                  type="range"
                  min={0.85}
                  max={1.25}
                  step={0.05}
                  value={d.scale}
                  onChange={(e) => setDesign({ scale: Number(e.target.value) })}
                  className="accent-[var(--color-accent)]"
                />
                <span className="font-mono text-ink-2">{Math.round(d.scale * 100)}%</span>
              </label>
              <div className="grid grid-cols-[3.2rem_minmax(0,1fr)] items-start gap-3">
                <span className="pt-1">等宽</span>
                <Seg value={d.mono} onChange={(v) => setDesign({ mono: v })} items={MONO_FONTS.map((f) => [f.id, f.name, f.stack])} />
              </div>
              <div className="grid grid-cols-[3.2rem_minmax(0,1fr)] items-start gap-3">
                <span className="pt-1">界面</span>
                <Seg value={d.sans} onChange={(v) => setDesign({ sans: v })} items={SANS_FONTS.map((f) => [f.id, f.name, f.stack])} />
              </div>
              <p className="rounded-lg bg-inset px-3 py-2 font-mono text-[12px] text-ink-2 ring-1 ring-line-soft">
                0O 1lI 5S 8B · 立直 一発 向聴 · ΔQ 0.0123
              </p>
            </div>
          </Section>
          <Section title="动态效果" tag="motion">
            <div className="grid grid-cols-3 gap-3">
              {(
                [
                  ["full", "完整", "循环动画 + 过渡 + 画布"],
                  ["reduced", "减弱", "画布静帧，停循环动画"],
                  ["off", "关闭", "再去掉全部过渡"],
                ] as [Motion, string, string][]
              ).map(([id, name, note]) => (
                <Choice key={id} active={d.motion === id} onClick={() => setDesign({ motion: id })} name={name} note={note}>
                  <MotionMini kind={id} />
                </Choice>
              ))}
            </div>
          </Section>
          <Section title="牌面" tag="tiles">
            <div className="grid grid-cols-2 gap-3">
              {TILE_SKINS.map((t) => (
                <button
                  key={t.id}
                  onClick={() => setDesign({ tile: t.id })}
                  data-tile={t.id}
                  className={`card-edge lift flex items-center gap-3 rounded-xl px-3 py-3 text-left ${d.tile === t.id ? "shadow-[0_0_0_2px_var(--color-accent)]" : ""}`}
                >
                  <span className="flex gap-1 pt-1">
                    <span className="mj-tile">
                      <span className="n" style={{ color: "#1f2433" }}>
                        五
                      </span>
                      <span className="s" style={{ color: "#b91c1c" }}>
                        萬
                      </span>
                    </span>
                    <span className="mj-tile">
                      <span className="h" style={{ color: "#dc2626" }}>
                        中
                      </span>
                    </span>
                  </span>
                  <span className="min-w-0">
                    <span className="block text-sm font-semibold text-ink">{t.name}</span>
                    <span className="block text-[11px] text-ink-4">{t.note}</span>
                  </span>
                </button>
              ))}
            </div>
          </Section>
        </div>
      </div>

      {/* ------------------------------------------------ 灵感 */}
      <Section title="来源与合集" tag="references" note="在浏览器打开">
        <div className="grid grid-cols-[repeat(auto-fill,minmax(17rem,1fr))] gap-3">
          {GALLERIES.map((g) => (
            <LinkCard key={g.url} label={g.label} note={g.note} url={g.url} onOpen={open} />
          ))}
          {THEMES.filter((t) => t.source).map((t) => (
            <LinkCard key={t.id} label={t.name} note={t.source!.label} url={t.source!.url} onOpen={open} swatch={t.colors.accent} />
          ))}
        </div>
      </Section>
    </div>
  );
}

function AccentPicker({ d }: { d: Design }) {
  const base = themeById(d.theme).colors.accent;
  const cur = d.accent ?? base;
  const presets = ["#6366f1", "#38bdf8", "#22c55e", "#f59e0b", "#ef4444", "#ec4899", "#a855f7", "#14b8a6"];
  return (
    <span className="flex items-center gap-2">
      强调色
      <span className="flex gap-1">
        {presets.map((c) => (
          <button
            key={c}
            onClick={() => setDesign({ accent: c })}
            className={`size-4 rounded-full ring-2 transition-transform hover:scale-125 ${d.accent === c ? "ring-ink" : "ring-transparent"}`}
            style={{ background: c }}
            title={c}
          />
        ))}
      </span>
      <label className="relative size-5 cursor-pointer overflow-hidden rounded-md ring-1 ring-line" title="自定义">
        <input type="color" value={cur} onChange={(e) => setDesign({ accent: e.target.value })} className="absolute -inset-2 size-9 cursor-pointer" />
      </label>
      <span className="font-mono text-ink-2">{cur}</span>
      {d.accent && (
        <button className="text-ink-4 underline-offset-2 hover:text-ink hover:underline" onClick={() => setDesign({ accent: null })}>
          用主题色
        </button>
      )}
    </span>
  );
}

function Seg<T extends string>({ value, onChange, items }: { value: T; onChange: (v: T) => void; items: (readonly [T, string, string])[] }) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {items.map(([id, name, stack]) => (
        <button
          key={id}
          onClick={() => onChange(id)}
          className={`rounded-lg px-2.5 py-1 text-[12px] ring-1 transition-colors ${value === id ? "bg-accent/20 text-ink ring-accent/60" : "text-ink-3 ring-line hover:bg-raised hover:text-ink"}`}
          style={{ fontFamily: stack }}
          title={stack}
        >
          {name}
        </button>
      ))}
    </div>
  );
}

function MotionMini({ kind }: { kind: Motion }) {
  return (
    <span className="relative block h-9 w-16 overflow-hidden rounded-md border border-line bg-inset">
      <span className={`absolute inset-y-0 left-0 w-1/2 ${kind === "full" ? "stripes" : ""} bg-accent/30`} />
      <span className={`absolute top-1.5 left-2 size-2 rounded-full bg-accent-soft ${kind === "full" ? "breathe-core" : ""}`} />
      {kind !== "off" && <span className="absolute right-2 bottom-1.5 h-1 w-6 rounded-full bg-ink-4/70" />}
    </span>
  );
}

function Section({ title, tag, note, children }: { title: string; tag: string; note?: ReactNode; children: ReactNode }) {
  return (
    <section>
      <div className="mb-3 flex items-center gap-3">
        <h3 className="term-title">{title}</h3>
        <span className="mono-label">{tag}</span>
        {note && <span className="ml-auto text-xs text-ink-4">{note}</span>}
      </div>
      {children}
    </section>
  );
}

function ThemeCard({ t, i, active, onPick, onOpen }: { t: ThemePreset; i: number; active: boolean; onPick: () => void; onOpen: (url: string) => void }) {
  const c = t.colors;
  return (
    <div
      role="button"
      tabIndex={0}
      onClick={onPick}
      onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && onPick()}
      onPointerMove={spot}
      className={`card-edge spot lift rise group cursor-pointer rounded-2xl p-3 outline-none focus-visible:outline-2 focus-visible:outline-accent-hi ${
        active ? "shadow-[0_0_0_2px_var(--color-accent),0_18px_36px_-18px_var(--color-accent)]" : ""
      }`}
      style={{ ["--i" as string]: i }}
    >
      {/* 用这套主题自己的颜色画一个迷你终端 */}
      <div className="overflow-hidden rounded-xl p-2.5 transition-transform duration-300 group-hover:scale-[1.02]" style={{ background: c.canvas, boxShadow: `inset 0 0 0 1px ${c.lineSoft}` }}>
        <div className="overflow-hidden rounded-lg" style={{ background: c.surface, boxShadow: `0 8px 18px -10px #000, inset 0 0 0 1px ${c.line}` }}>
          <div className="flex items-center gap-1 px-2 py-1.5" style={{ borderBottom: `1px solid ${c.lineSoft}` }}>
            {["#ff5f57", "#febc2e", "#28c840"].map((x) => (
              <i key={x} className="size-1.5 rounded-full" style={{ background: x }} />
            ))}
            <span className="ml-1 font-mono text-[9px]" style={{ color: c.ink4 }}>
              ~/chain
            </span>
          </div>
          <div className="px-2 py-1.5 font-mono text-[10px] leading-[15px]">
            <div>
              <span style={{ color: "#34d399" }}>riichi@desk</span>
              <span style={{ color: c.ink4 }}>:</span>
              <span style={{ color: c.accentSoft }}>~</span>
              <span style={{ color: c.ink4 }}>$ </span>
              <span style={{ color: c.ink2 }}>riichictl up</span>
            </div>
            <div style={{ color: c.ink3 }}>
              [<span style={{ color: "#34d399" }}> OK </span>] <span style={{ color: c.ink }}>mortal</span> 96 ms
            </div>
            <div style={{ color: c.ink3 }}>
              [<span style={{ color: c.accentSoft }}> .. </span>] <span style={{ color: c.ink }}>consumer</span>
              <span className="cursor-blink ml-1 !h-2.5 !w-1.5" style={{ background: c.accentSoft }} />
            </div>
            <div className="mt-1.5 flex h-6 items-end gap-[3px]">
              {[0.45, 0.8, 0.3, 0.95, 0.6, 0.75, 0.4, 0.9, 0.55].map((h, k) => (
                <span
                  key={k}
                  className="flex-1 rounded-t-[2px] transition-[height] duration-500 group-hover:[height:var(--hh)]"
                  style={{ height: `${h * 70}%`, ["--hh" as string]: `${(1 - h * 0.6) * 100}%`, background: k % 3 === 2 ? c.accent2 : c.accent, opacity: 0.85 }}
                />
              ))}
            </div>
          </div>
        </div>
      </div>

      <div className="mt-3 flex items-center gap-2">
        <span className="text-sm font-semibold text-ink">{t.name}</span>
        {active && (
          <span className="grid size-4 place-items-center rounded-full bg-accent text-white">
            <IconCheck className="size-3" />
          </span>
        )}
        <span className="ml-auto flex -space-x-1">
          {[c.canvas, c.surface, c.accent, c.accent2, c.ink].map((x, k) => (
            <i key={k} className="size-3.5 rounded-full ring-2 ring-surface transition-transform group-hover:translate-y-[-2px]" style={{ background: x, transitionDelay: `${k * 30}ms` }} />
          ))}
        </span>
      </div>
      <p className="mt-0.5 truncate text-xs text-ink-3">{t.note}</p>
      <p className="mt-1 flex flex-wrap gap-x-2 font-mono text-[10.5px] text-ink-4" title="WCAG 2.x 对比度：正文 ink / 次要 ink-3，背景 surface">
        <span>
          ink {contrast(c.ink, c.surface).toFixed(1)}:1 <b className="font-normal text-ink-3">{wcagGrade(contrast(c.ink, c.surface))}</b>
        </span>
        <span>
          ink-3 {contrast(c.ink3, c.surface).toFixed(1)}:1 <b className="font-normal text-ink-3">{wcagGrade(contrast(c.ink3, c.surface))}</b>
        </span>
        <span>H {hue(c.accent)}°</span>
      </p>
      {t.source && (
        <button
          className="mt-1.5 inline-flex items-center gap-1 text-[11px] text-ink-4 transition-colors hover:text-accent-soft"
          onClick={(e) => {
            e.stopPropagation();
            onOpen(t.source!.url);
          }}
          title={t.source.url}
        >
          来源 · {t.source.label}
          <IconExternal className="size-3" />
        </button>
      )}
    </div>
  );
}

function EffectCard({ id, name, note, local, interactive, i, d, pal }: { id: EffectId; name: string; note: string; local?: boolean; interactive?: boolean; i: number; d: Design; pal: string }) {
  const [hover, setHover] = useState(false);
  const active = d.effect === id;
  return (
    <button
      onClick={() => setDesign({ effect: id })}
      onPointerEnter={() => setHover(true)}
      onPointerLeave={() => setHover(false)}
      className={`card-edge lift rise group overflow-hidden rounded-2xl text-left ${active ? "shadow-[0_0_0_2px_var(--color-accent),0_18px_36px_-18px_var(--color-accent)]" : ""}`}
      style={{ ["--i" as string]: i }}
    >
      <div className="relative aspect-[16/9] overflow-hidden bg-canvas">
        {id !== "none" && <FxSurface effect={id} intensity={Math.max(0.6, d.intensity)} theme={pal} active={hover || active} still={d.motion === "off"} />}
        {/* 预览里放一块迷你面板，看特效衬在内容后面的效果 */}
        <div className="absolute inset-x-5 bottom-3 rounded-md border border-line/70 bg-surface/80 px-2 py-1.5 backdrop-blur-[2px] transition-transform duration-300 group-hover:-translate-y-1">
          <div className="h-1.5 w-1/3 rounded-full bg-accent-soft/70" />
          <div className="mt-1 h-1 w-2/3 rounded-full bg-ink-4/60" />
        </div>
        {!hover && !active && id in CANVAS_FX && (
          <span className="absolute top-2 left-2 rounded bg-black/40 px-1.5 font-mono text-[10px] text-ink-3">hover ▶</span>
        )}
        {active && (
          <span className="absolute top-2 right-2 grid size-5 place-items-center rounded-full bg-accent text-white shadow-lg">
            <IconCheck className="size-3.5" />
          </span>
        )}
      </div>
      <div className="px-3 py-2.5">
        <p className="flex items-center gap-2 text-sm font-semibold text-ink">
          {name}
          {local && <span className="rounded bg-pink-400/12 px-1.5 font-mono text-[10px] font-normal text-pink-300 ring-1 ring-pink-400/25" title="移植自本机 SakuraOverlay">SakuraOverlay</span>}
          {interactive && <span className="rounded bg-sky-400/12 px-1.5 font-mono text-[10px] font-normal text-sky-300 ring-1 ring-sky-400/25" title="响应指针位置">pointer</span>}
        </p>
        <p className="truncate text-xs text-ink-3" title={note}>
          {note}
        </p>
      </div>
    </button>
  );
}

function BgImagePicker({ d, onToast }: { d: Design; onToast: (text: string, kind?: "error" | "info") => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [drag, setDrag] = useState(false);
  const take = async (f: File | undefined) => {
    if (!f) return;
    if (!f.type.startsWith("image/")) {
      onToast("只能用图片文件");
      return;
    }
    try {
      setDesign({ bgImage: await shrinkImage(f) });
      onToast("背景图已换上", "info");
    } catch (e) {
      onToast(String(e));
    }
  };
  return (
    <div className="card-edge rounded-2xl p-4">
      <div
        onClick={() => input.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setDrag(true);
        }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDrag(false);
          take(e.dataTransfer.files?.[0]);
        }}
        className={`group relative grid aspect-[16/7] cursor-pointer place-items-center overflow-hidden rounded-xl border-2 border-dashed transition-colors ${
          drag ? "border-accent bg-accent/10" : "border-line hover:border-accent-soft/60"
        }`}
      >
        {d.bgImage ? (
          <>
            <div className="absolute -inset-3 bg-cover bg-center" style={{ backgroundImage: `url(${d.bgImage})`, filter: d.bgBlur ? `blur(${d.bgBlur / 2}px)` : undefined }} />
            <div className="absolute inset-0" style={{ background: `color-mix(in srgb, var(--color-canvas) ${Math.round(d.bgDim * 100)}%, transparent)` }} />
            <span className="relative rounded-lg bg-black/45 px-3 py-1.5 text-xs text-ink opacity-0 transition-opacity group-hover:opacity-100">点击或拖入替换</span>
          </>
        ) : (
          <span className="flex flex-col items-center gap-2 text-sm text-ink-3">
            <span className="grid size-10 place-items-center rounded-xl bg-raised text-ink-2 ring-1 ring-line transition-transform group-hover:-translate-y-0.5">
              <IconFolder className="size-5" />
            </span>
            点击选择或拖入图片
          </span>
        )}
        <input
          ref={input}
          type="file"
          accept="image/*"
          className="hidden"
          onChange={(e) => {
            take(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
      </div>
      <div className="mt-4 grid grid-cols-[auto_minmax(0,1fr)_3rem] items-center gap-x-3 gap-y-2 text-xs text-ink-3">
        <span>遮罩</span>
        <input type="range" min={0} max={0.95} step={0.01} value={d.bgDim} onChange={(e) => setDesign({ bgDim: Number(e.target.value) })} className="accent-[var(--color-accent)]" />
        <span className="font-mono text-ink-2">{Math.round(d.bgDim * 100)}%</span>
        <span>模糊</span>
        <input type="range" min={0} max={24} step={1} value={d.bgBlur} onChange={(e) => setDesign({ bgBlur: Number(e.target.value) })} className="accent-[var(--color-accent)]" />
        <span className="font-mono text-ink-2">{d.bgBlur}px</span>
      </div>
      {d.bgImage && (
        <button className={`${btn.base} ${btn.ghost} mt-3 px-2 text-xs`} onClick={() => setDesign({ bgImage: null })}>
          移除背景图
        </button>
      )}
    </div>
  );
}

function Choice({ active, onClick, name, note, children }: { active: boolean; onClick: () => void; name: string; note: string; children: ReactNode }) {
  return (
    <button
      onClick={onClick}
      className={`card-edge lift flex flex-col items-center gap-2 rounded-xl px-2 py-3 text-center ${active ? "shadow-[0_0_0_2px_var(--color-accent)]" : ""}`}
    >
      <span className="grid h-12 place-items-center">{children}</span>
      <span className="text-sm font-semibold text-ink">{name}</span>
      <span className="text-[11px] leading-4 text-ink-4">{note}</span>
    </button>
  );
}

function PanelMini({ kind }: { kind: PanelStyle }) {
  if (kind === "terminal")
    return (
      <span className="block w-16 overflow-hidden rounded-md border border-line bg-[var(--term-bg)]">
        <span className="flex gap-0.5 border-b border-line bg-raised px-1 py-0.5">
          <i className="size-1 rounded-full bg-[#ff5f57]" />
          <i className="size-1 rounded-full bg-[#febc2e]" />
          <i className="size-1 rounded-full bg-[#28c840]" />
        </span>
        <span className="block h-6 bg-[repeating-linear-gradient(180deg,rgb(255_255_255/0.05)_0_1px,transparent_1px_3px)]" />
      </span>
    );
  if (kind === "glass")
    return (
      <span className="relative block h-9 w-16 overflow-hidden rounded-md bg-linear-to-br from-accent to-accent-2">
        <span className="absolute inset-1.5 rounded border border-white/25 bg-white/15 backdrop-blur-sm" />
      </span>
    );
  return <span className="block h-9 w-16 rounded-md border border-line bg-surface shadow-md" />;
}

function LinkCard({ label, note, url, onOpen, swatch }: { label: string; note: string; url: string; onOpen: (url: string) => void; swatch?: string }) {
  return (
    <button onClick={() => onOpen(url)} onPointerMove={spot} className="card-edge spot lift group flex items-center gap-3 rounded-xl px-4 py-3 text-left" title={url}>
      <span
        className="grid size-8 shrink-0 place-items-center rounded-lg ring-1 ring-line"
        style={{ background: swatch ? `linear-gradient(135deg, ${swatch}, color-mix(in srgb, ${swatch} 40%, #000))` : "var(--color-raised)" }}
      >
        <IconExternal className="size-3.5 text-white/90" />
      </span>
      <span className="min-w-0">
        <span className="block truncate text-sm font-semibold text-ink">{label}</span>
        <span className="block truncate text-xs text-ink-4">{note}</span>
      </span>
      <span className="ml-auto text-ink-4 transition-transform group-hover:translate-x-1">→</span>
    </button>
  );
}

const HUD_STYLES_META: { id: HudStyleId; name: string; tag: string; desc: string }[] = [
  { id: "classic", name: "经典双栏 (保留)", tag: "480×900", desc: "保留原版双栏结构 + 牌河总览 + 策略切换条" },
  { id: "cyber", name: "赛博战术舱", tag: "HUD PRO", desc: "高清战术横幅、发光风险仪表与推荐动作卡" },
  { id: "ink", name: "和风玄墨", tag: "WAFUU", desc: "温润和纸/玄墨层次、朱印指示与高对比牌面" },
  { id: "minimal", name: "极简轻浮窗", tag: "COMPACT", desc: "低遮挡紧凑条形面板，只留关键手牌/推荐/开关" },
  { id: "glass_pro", name: "毛玻璃透视", tag: "GLASS", desc: "通透亚克力分层 + 自适应设计库主题色调" },
];

const HUD_LAYOUTS_META: { id: HudWindowLayout; name: string; note: string }[] = [
  { id: 1, name: "单 HUD 整合", note: "全部模块合一窗口，经典右侧停靠" },
  { id: 2, name: "双 HUD 分栏", note: "左风险分析窗 + 右决策控盘窗，独立拖放" },
  { id: 3, name: "三 HUD 模块化", note: "桌面牌桌窗 + 风险窗 + 决策策略窗" },
];

function HudDesignSyncPanel({ onToast, onOpenHudStudio }: { onToast: (text: string, kind?: "error" | "info") => void; onOpenHudStudio?: () => void }) {
  const [prefs, setPrefs] = useState<HudPreferences>({
    hud_style: "classic",
    window_layout: 1,
    skin_mode: "follow_console",
    sync_design_library: true,
    opacity: 0.92,
    always_on_top: true,
    default_click_through: false,
    compact_mode: false,
    show_table_panel: true,
  });
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.hudPreferences().then((r) => {
      if (r?.preferences) setPrefs(r.preferences);
    }).catch(() => {});
  }, []);

  const patchHud = async (patch: Record<string, unknown>, okMsg?: string) => {
    setBusy(true);
    setPrefs((prev) => ({ ...prev, ...(patch as Partial<HudPreferences>) }));
    try {
      const r = await api.updateHudPreferences(patch);
      if (r?.preferences) setPrefs(r.preferences);
      if (okMsg) onToast(okMsg, "info");
    } catch (e) {
      onToast(`同步 HUD 设置失败：${e}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section
      title="HUD 悬浮窗视觉与多窗拆分"
      tag="hud studio"
      note={
        <div className="flex items-center gap-2">
          {onOpenHudStudio && (
            <button type="button" className={`${btn.base} ${btn.ghost} !py-1 !text-xs`} onClick={onOpenHudStudio}>
              进入 HUD 皮肤与启动库 →
            </button>
          )}
          <button
            type="button"
            className={`${btn.base} ${btn.secondary} !py-1 !text-xs`}
            onClick={() => void api.openHud().catch((e) => onToast(String(e)))}
          >
            打开 / 带回 HUD
          </button>
        </div>
      }
    >
      <div className="card-edge flex flex-col gap-4 rounded-2xl p-4">
        <div className="grid gap-3 sm:grid-cols-5">
          {HUD_STYLES_META.map((st) => {
            const active = prefs.hud_style === st.id;
            return (
              <button
                key={st.id}
                type="button"
                disabled={busy}
                onClick={() => void patchHud({ hud_style: st.id }, `HUD 风格已切换为：${st.name}`)}
                className={`card-edge lift flex flex-col gap-1.5 rounded-xl p-3 text-left transition-all ${
                  active ? "ring-2 ring-accent shadow-[0_0_0_2px_var(--color-accent)]" : "opacity-85 hover:opacity-100"
                }`}
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="text-xs font-semibold text-ink">{st.name}</span>
                  <span className="rounded bg-inset px-1 py-0.5 font-mono text-[9px] text-accent-soft">{st.tag}</span>
                </div>
                <div className="h-10 rounded-lg bg-inset/90 p-1.5 ring-1 ring-line-soft">
                  {st.id === "minimal" ? (
                    <div className="flex h-full items-center gap-1">
                      <span className="h-2.5 w-8 rounded bg-accent/60" />
                      <span className="h-2.5 flex-1 rounded bg-sky-400/40" />
                    </div>
                  ) : st.id === "cyber" ? (
                    <div className="grid h-full grid-cols-3 gap-1">
                      <span className="rounded bg-amber-400/35 ring-1 ring-amber-300/40" />
                      <span className="col-span-2 rounded bg-cyan-400/30 ring-1 ring-cyan-300/40" />
                    </div>
                  ) : st.id === "ink" ? (
                    <div className="grid h-full grid-cols-2 gap-1">
                      <span className="rounded-sm bg-rose-400/25 border border-rose-300/35" />
                      <span className="rounded-sm bg-amber-200/20 border border-amber-200/35" />
                    </div>
                  ) : (
                    <div className="grid h-full grid-cols-2 gap-1">
                      <span className="rounded bg-amber-400/25" />
                      <span className="rounded bg-sky-400/30" />
                    </div>
                  )}
                </div>
                <p className="text-[10.5px] leading-4 text-ink-3">{st.desc}</p>
              </button>
            );
          })}
        </div>

        <div className="grid gap-3 border-t border-line-soft pt-3 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
          <div className="flex flex-col gap-1.5">
            <span className="text-xs font-medium text-ink-2">多窗模式（1 / 2 / 3 个 HUD 窗口独立停靠或聚合）</span>
            <div className="grid grid-cols-3 gap-2">
              {HUD_LAYOUTS_META.map((ly) => {
                const on = Number(prefs.window_layout) === ly.id;
                return (
                  <button
                    key={ly.id}
                    type="button"
                    disabled={busy}
                    onClick={() => void patchHud({ window_layout: ly.id }, `HUD 已切换为 ${ly.name}`)}
                    className={`rounded-xl px-3 py-2 text-left ring-1 transition-colors ${
                      on ? "bg-accent/20 text-ink ring-accent" : "bg-inset/70 text-ink-3 ring-line-soft hover:text-ink"
                    }`}
                  >
                    <div className="flex items-center justify-between text-xs font-semibold">
                      <span>{ly.name}</span>
                      <span className="font-mono text-[10px] text-accent-soft">{ly.id} HUD</span>
                    </div>
                    <p className="mt-0.5 text-[10.5px] leading-4 text-ink-4">{ly.note}</p>
                  </button>
                );
              })}
            </div>
          </div>

          <div className="flex flex-col justify-center gap-2 rounded-xl bg-inset/60 p-3 text-xs ring-1 ring-line-soft">
            <label className="flex cursor-pointer items-center justify-between gap-2">
              <span className="text-ink-2">HUD 继承设计库全部配色/质感/圆角/牌面</span>
              <input
                type="checkbox"
                checked={Boolean(prefs.sync_design_library)}
                onChange={(e) => void patchHud({ sync_design_library: e.target.checked })}
                className="size-4 accent-[var(--color-accent)]"
              />
            </label>
            <label className="flex cursor-pointer items-center justify-between gap-2">
              <span className="text-ink-2">打开后直接可点击与拖拽（不锁强制穿透）</span>
              <input
                type="checkbox"
                checked={!prefs.default_click_through}
                onChange={(e) => void patchHud({ default_click_through: !e.target.checked })}
                className="size-4 accent-[var(--color-accent)]"
              />
            </label>
          </div>
        </div>
      </div>
    </Section>
  );
}

