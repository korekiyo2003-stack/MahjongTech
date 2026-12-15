import { IconClose } from "./Icons";

export interface Toast {
  id: number;
  kind: "error" | "info";
  text: string;
}

export function Toasts({ items, onDismiss }: { items: Toast[]; onDismiss: (id: number) => void }) {
  return (
    <div className="pointer-events-none fixed right-5 bottom-12 z-50 flex w-[24rem] flex-col gap-2">
      {items.map((t) => (
        <div
          key={t.id}
          className={`toast-in pointer-events-auto flex items-start gap-2 rounded-xl px-3.5 py-2.5 text-sm shadow-xl ring-1 ${
            t.kind === "error" ? "bg-[#3a2430] text-red-100 ring-red-400/30" : "bg-raised text-ink ring-line"
          }`}
        >
          <span className="selectable min-w-0 flex-1 break-words leading-5">{t.text}</span>
          <button className="text-ink-3 hover:text-ink" onClick={() => onDismiss(t.id)} title="关闭">
            <IconClose />
          </button>
        </div>
      ))}
    </div>
  );
}
