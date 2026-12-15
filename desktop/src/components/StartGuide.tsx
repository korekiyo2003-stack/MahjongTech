// 第一次使用的三步，装好后不再出现。
import { btn } from "../ui";
import { IconCheck } from "./Icons";

export interface GuideStep {
  title: string;
  text: string;
  done: boolean;
  action: string;
  run: () => void;
  /** 旁边的次要按钮 */
  more?: { text: string; run: () => void };
}
export function StartGuide({ steps }: { steps: GuideStep[] }) {
  const next = steps.findIndex((s) => !s.done);
  return (
    <section className="card-edge rounded-2xl px-5 py-4" data-testid="guide">
      <h3 className="term-title">第一次使用</h3>
      <ol className="mt-3 grid gap-3 md:grid-cols-3">
        {steps.map((s, i) => (
          <li key={s.title} className={`flex items-start gap-3 rounded-xl px-4 py-3 ring-1 ${i === next ? "bg-accent/12 ring-accent/45" : "bg-inset/60 ring-line-soft"}`}>
            <span className={`grid size-6 shrink-0 place-items-center rounded-full text-xs font-semibold ${s.done ? "bg-emerald-400/20 text-emerald-300" : i === next ? "bg-accent text-white" : "bg-raised text-ink-3"}`}>
              {s.done ? <IconCheck className="size-3.5" /> : i + 1}
            </span>
            <div className="min-w-0 flex-1">
              <p className="text-sm font-semibold text-ink">{s.title}</p>
              <p className="mt-0.5 text-[12.5px] leading-5 [overflow-wrap:anywhere] text-ink-3">{s.text}</p>
              {!s.done && (
                <span className="mt-2.5 flex flex-wrap gap-1.5">
                  <button className={`${btn.base} ${i === next ? btn.primary : btn.secondary} !py-1 !text-[13px]`} onClick={s.run}>
                    {s.action}
                  </button>
                  {s.more && (
                    <button className={`${btn.base} ${btn.ghost} !py-1 !text-[13px]`} onClick={s.more.run}>
                      {s.more.text}
                    </button>
                  )}
                </span>
              )}
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}
