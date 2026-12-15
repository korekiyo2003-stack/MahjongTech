// 各页共用的小部件。外观和控制台一致。
import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import { spot } from "../design";

export function TermBar({ path, cmd, right }: { path: string; cmd: string; right?: ReactNode }) {
  return (
    <div className="term-bar">
      <span className="term-dots" aria-hidden>
        <i />
        <i />
        <i />
      </span>
      <span className="min-w-0 truncate">
        <span className="text-emerald-300/80">mahjong@desk</span>
        <span className="text-ink-4">:</span>
        <span className="text-accent-soft">~/{path}</span>
        <span className="text-ink-4">$ </span>
        <span className="text-ink-2">{cmd}</span>
      </span>
      {right && <span className="ml-auto min-w-0 truncate font-sans text-[13px]">{right}</span>}
    </div>
  );
}

export function PageHead({ path, cmd, title, note, children }: { path: string; cmd: string; title: string; note?: ReactNode; children?: ReactNode }) {
  return (
    <header className="term">
      <TermBar path={path} cmd={cmd} />
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3 px-6 py-4">
        <div className="min-w-0">
          <h2 className="term-title !text-lg">{title}</h2>
          {note && <p className="mt-1 max-w-3xl text-[13px] leading-6 text-ink-3">{note}</p>}
        </div>
        {children && <div className="ml-auto flex flex-wrap items-center gap-2">{children}</div>}
      </div>
    </header>
  );
}

export function Panel({ title, note, children, className = "" }: { title: string; note?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`card-edge rise rounded-2xl px-5 py-4 ${className}`}>
      <div className="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h3 className="term-title">{title}</h3>
        {note && <span className="ml-auto text-[11.5px] text-ink-4">{note}</span>}
      </div>
      {children}
    </section>
  );
}

export function Kpi({ label, value, sub, tone = "text-ink", i = 0, hint }: { label: string; value: string; sub?: ReactNode; tone?: string; i?: number; hint?: string }) {
  return (
    <div className="card-edge spot lift rise rounded-2xl px-4 py-3" style={{ ["--i" as string]: i }} onPointerMove={spot} title={hint}>
      <p className="text-[11.5px] text-ink-3">{label}</p>
      <p className={`mt-1 text-2xl font-semibold tabular-nums ${tone}`}>{value}</p>
      {sub && <p className="mt-0.5 text-[11px] text-ink-4">{sub}</p>}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="card-edge grid place-items-center gap-3 rounded-2xl px-6 py-14 text-center text-sm leading-6 text-ink-3">{children}</div>;
}

export function Toggle({ checked, onChange, label, hint, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: string; hint?: ReactNode; disabled?: boolean }) {
  return (
    <label className={`flex items-start gap-3 rounded-xl px-3 py-2.5 transition-colors hover:bg-raised/60 ${disabled ? "opacity-50" : "cursor-pointer"}`}>
      <span className="min-w-0 flex-1">
        <span className="block text-sm text-ink">{label}</span>
        {hint && <span className="mt-0.5 block text-xs leading-5 text-ink-3">{hint}</span>}
      </span>
      <input type="checkbox" className="peer sr-only" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="relative mt-0.5 h-5 w-9 shrink-0 rounded-full bg-line ring-1 ring-line transition-colors duration-200 peer-checked:bg-accent peer-checked:ring-accent-hi/60 peer-focus-visible:outline-2 peer-focus-visible:outline-accent-hi after:absolute after:top-0.5 after:left-0.5 after:size-4 after:rounded-full after:bg-ink after:shadow-[0_1px_2px_rgb(0_0_0/0.4)] after:transition-transform after:duration-200 peer-checked:after:translate-x-4" />
    </label>
  );
}

/** 单选：整行可点，底下仍是原生 radio */
export function Choice<T extends string>({ name, value, options, onChange, disabled }: {
  name: string;
  value: T;
  options: ReadonlyArray<readonly [value: T, text: string, hint?: string]>;
  onChange: (v: T) => void;
  disabled?: boolean;
}) {
  return (
    <div className="grid gap-1 p-1">
      {options.map(([v, text, hint]) => {
        const on = value === v;
        return (
          <label
            key={v}
            className={`flex items-center gap-3 rounded-xl px-3 py-2 text-sm transition-colors duration-150 ${disabled ? "opacity-50" : "cursor-pointer"} ${
              on ? "bg-accent/12 text-ink ring-1 ring-accent/35" : "text-ink-2 hover:bg-raised/60 hover:text-ink"
            }`}
          >
            <input type="radio" name={name} className="peer sr-only" checked={on} disabled={disabled} onChange={() => onChange(v)} />
            <span className={`grid size-4 shrink-0 place-items-center rounded-full ring-2 transition-colors peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-accent-hi ${on ? "ring-accent-hi" : "ring-line"}`}>
              <span className={`size-2 rounded-full bg-accent-hi transition-transform duration-200 ${on ? "scale-100" : "scale-0"}`} />
            </span>
            <span className="min-w-0">
              {text}
              {hint && <span className="block text-xs leading-5 text-ink-3">{hint}</span>}
            </span>
          </label>
        );
      })}
    </div>
  );
}

/** 几个并排的小按钮，选一个 */
export function Seg<T extends string | number>({ value, onChange, items, disabled, label }: {
  value: T;
  onChange: (v: T) => void;
  items: ReadonlyArray<readonly [value: T, text: ReactNode, hint?: string]>;
  disabled?: boolean;
  label: string;
}) {
  return (
    <div className="flex rounded-lg bg-inset p-0.5 ring-1 ring-line" role="radiogroup" aria-label={label}>
      {items.map(([v, text, hint]) => (
        <button
          key={v}
          role="radio"
          aria-checked={value === v}
          disabled={disabled}
          title={hint}
          onClick={() => onChange(v)}
          className={`rounded-md px-2.5 py-1 text-xs whitespace-nowrap transition-colors ${value === v ? "bg-accent text-white shadow" : "text-ink-3 hover:bg-raised hover:text-ink"}`}
        >
          {text}
        </button>
      ))}
    </div>
  );
}

/** 弹窗底板。关闭按钮由各弹窗自己放；按 Esc 或点外面时调用 onClose */
export function Modal({ title, children, onClose, wide = false }: { title: string; children: ReactNode; onClose?: () => void; wide?: boolean }) {
  // 放到最外层：卡片带动画或磨砂时，里面的固定定位会跑偏
  return createPortal(
    <div className="fade-in fixed inset-0 z-50 grid place-items-center bg-black/55 p-4 backdrop-blur-[2px]" onClick={onClose} onKeyDown={(e) => e.key === "Escape" && onClose?.()}>
      <div
        role="dialog"
        aria-modal
        aria-label={title}
        className={`card-edge pop-in flex max-h-[min(88vh,52rem)] flex-col rounded-2xl shadow-2xl ${wide ? "w-[46rem]" : "w-[30rem]"} max-w-full`}
        onClick={(e) => e.stopPropagation()}
      >
        {children}
      </div>
    </div>,
    document.body,
  );
}
