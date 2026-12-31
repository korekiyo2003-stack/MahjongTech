import { IconClose, IconError } from "./Icons";

export interface Toast {
  id: number;
  text: string;
  variant?: "error" | "success";
}

export function Toasts({ items, onDismiss }: { items: Toast[]; onDismiss: (id: number) => void }) {
  return (
    <div className="pointer-events-none fixed right-5 bottom-5 z-50 flex w-[22rem] flex-col gap-2">
      {items.map((t) => {
        const isSuccess = t.variant === "success";
        return (
          <div
            key={t.id}
            role={isSuccess ? "status" : "alert"}
            className={`pointer-events-auto flex items-start gap-3 rounded-xl bg-raised/95 px-4 py-3 text-sm text-ink shadow-[0_18px_40px_-16px_rgb(0_0_0/0.8)] ring-1 backdrop-blur ${
              isSuccess ? "ring-emerald-400/35" : "ring-red-400/30"
            }`}
          >
            {isSuccess ? (
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                className="mt-0.5 size-4 shrink-0 text-emerald-300"
                aria-hidden="true"
              >
                <circle cx="12" cy="12" r="9" />
                <path d="m8.5 12.5 2.5 2.5 4.5-5" />
              </svg>
            ) : (
              <IconError className="mt-0.5 size-4 shrink-0 text-red-300" />
            )}
            <span className="flex-1 leading-5">{t.text}</span>
            <button className="rounded p-0.5 text-ink-3 hover:bg-surface hover:text-ink" onClick={() => onDismiss(t.id)} aria-label="关闭">
              <IconClose />
            </button>
          </div>
        );
      })}
    </div>
  );
}
