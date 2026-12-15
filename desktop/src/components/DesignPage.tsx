import { useRef, useState, type ReactNode } from "react";
import { DEFAULT_DESIGN, EFFECTS, SCENES, THEMES, TILE_SKINS, setDesign, shrinkImage, spot, useDesign, type Design, type EffectId, type Motion, type PanelStyle } from "../design";
import { CANVAS_FX } from "../effects";
import type { ThemePreset } from "../themes";
import { btn } from "../ui";
import { FxSurface } from "./Backdrop";
import { IconCheck, IconFolder } from "./Icons";
import { PageHead } from "./Parts";

/** 设计库：主界面的配色、背景和质感。只放几套常用的。 */
export function DesignPage({ onToast }: { onToast: (text: string, kind?: "error" | "info") => void }) {
  const d = useDesign();
  const pal = `${d.theme}${d.accent ?? ""}`;

  return (
    <div className="flex flex-col gap-6 pb-6">
      <PageHead path="design" cmd={`theme=${d.theme} fx=${d.effect} panel=${d.panel}`} title="设计库" note="换主界面的配色、背景和质感，点一下马上生效。">
        <button className={`${btn.base} ${btn.secondary}`} onClick={() => setDesign({ ...DEFAULT_DESIGN, bgImage: d.bgImage })}>
          恢复默认
        </button>
      </PageHead>

      {/* ------------------------------------------------ 场景预设 */}
      <Section title="整套更换" note="配色、背景、面板一起换">
        <div className="grid grid-cols-[repeat(auto-fill,minmax(11rem,1fr))] gap-3">
          {SCENES.map((sc, i) => {
            const t = THEMES.find((x) => x.id === sc.patch.theme)!.colors;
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
      <Section title="配色" note={<AccentPicker d={d} />}>
        <div className="grid grid-cols-[repeat(auto-fill,minmax(15.5rem,1fr))] gap-4">
          {THEMES.map((t, i) => (
            <ThemeCard key={t.id} t={t} i={i} active={d.theme === t.id} onPick={() => setDesign({ theme: t.id })} />
          ))}
        </div>
      </Section>

      {/* ------------------------------------------------ 特效 */}
      <Section
        title="背景"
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
            <EffectCard key={e.id} id={e.id} name={e.name} note={e.note} i={i} d={d} pal={pal} />
          ))}
        </div>
      </Section>

      {/* ------------------------------------------------ 背景图 + 质感 */}
      <div className="@container">
        <div className="grid grid-cols-1 gap-6 @4xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
          <Section title="自己的背景图">
            <BgImagePicker d={d} onToast={onToast} />
          </Section>
          <div className="flex flex-col gap-6">
            <Section title="面板">
              <div className="grid grid-cols-3 gap-3">
                {(
                  [
                    ["terminal", "终端", "标题栏和扫描线"],
                    ["glass", "玻璃", "半透明磨砂"],
                    ["solid", "实体", "不透明"],
                  ] as [PanelStyle, string, string][]
                ).map(([id, name, note]) => (
                  <Choice key={id} active={d.panel === id} onClick={() => setDesign({ panel: id })} name={name} note={note}>
                    <PanelMini kind={id} />
                  </Choice>
                ))}
              </div>
            </Section>
            <Section title="边角">
              <div className="grid grid-cols-2 gap-3">
                <Choice active={d.radius === "round"} onClick={() => setDesign({ radius: "round" })} name="圆角" note="柔和">
                  <span className="block h-8 w-14 rounded-xl border-2 border-accent-soft/70" />
                </Choice>
                <Choice active={d.radius === "sharp"} onClick={() => setDesign({ radius: "sharp" })} name="直角" note="利落">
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
          <Section title="界面大小">
            <div className="card-edge rounded-2xl p-4">
              <label className="grid grid-cols-[minmax(0,1fr)_3rem] items-center gap-3 text-sm">
                <input
                  type="range"
                  aria-label="界面大小"
                  min={0.85}
                  max={1.25}
                  step={0.05}
                  value={d.scale}
                  onChange={(e) => setDesign({ scale: Number(e.target.value) })}
                  className="accent-[var(--color-accent)]"
                />
                <span className="text-right font-mono text-ink-2">{Math.round(d.scale * 100)}%</span>
              </label>
              <p className="mt-2 text-xs text-ink-4">文字看着太小就往右拉。</p>
            </div>
          </Section>
          <Section title="动画">
            <div className="grid grid-cols-3 gap-3">
              {(
                [
                  ["full", "完整", "全部动画"],
                  ["reduced", "减弱", "背景静止"],
                  ["off", "关闭", "没有动画"],
                ] as [Motion, string, string][]
              ).map(([id, name, note]) => (
                <Choice key={id} active={d.motion === id} onClick={() => setDesign({ motion: id })} name={name} note={note}>
                  <MotionMini kind={id} />
                </Choice>
              ))}
            </div>
          </Section>
          <Section title="牌面">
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

    </div>
  );
}

function AccentPicker({ d }: { d: Design }) {
  const base = THEMES.find((t) => t.id === d.theme)!.colors.accent;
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

function MotionMini({ kind }: { kind: Motion }) {
  return (
    <span className="relative block h-9 w-16 overflow-hidden rounded-md border border-line bg-inset">
      <span className={`absolute inset-y-0 left-0 w-1/2 ${kind === "full" ? "stripes" : ""} bg-accent/30`} />
      <span className={`absolute top-1.5 left-2 size-2 rounded-full bg-accent-soft ${kind === "full" ? "breathe-core" : ""}`} />
      {kind !== "off" && <span className="absolute right-2 bottom-1.5 h-1 w-6 rounded-full bg-ink-4/70" />}
    </span>
  );
}

function Section({ title, note, children }: { title: string; note?: ReactNode; children: ReactNode }) {
  return (
    <section>
      <div className="mb-3 flex items-center gap-3">
        <h3 className="term-title">{title}</h3>
        {note && <span className="ml-auto text-xs text-ink-4">{note}</span>}
      </div>
      {children}
    </section>
  );
}

function ThemeCard({ t, i, active, onPick }: { t: ThemePreset; i: number; active: boolean; onPick: () => void }) {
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
              <span style={{ color: "#34d399" }}>mahjong@desk</span>
              <span style={{ color: c.ink4 }}>:</span>
              <span style={{ color: c.accentSoft }}>~</span>
              <span style={{ color: c.ink4 }}>$ </span>
              <span style={{ color: c.ink2 }}>up</span>
            </div>
            <div style={{ color: c.ink3 }}>
              [<span style={{ color: "#34d399" }}> OK </span>] <span style={{ color: c.ink }}>env</span> 96 ms
            </div>
            <div style={{ color: c.ink3 }}>
              [<span style={{ color: c.accentSoft }}> .. </span>] <span style={{ color: c.ink }}>relay</span>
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
    </div>
  );
}

function EffectCard({ id, name, note, i, d, pal }: { id: EffectId; name: string; note: string; i: number; d: Design; pal: string }) {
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
          <span className="absolute top-2 left-2 rounded bg-black/40 px-1.5 font-mono text-[10px] text-ink-3">悬停预览</span>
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
