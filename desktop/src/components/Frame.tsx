// 窗口没有系统标题栏：右上角的最小化、最大化、关闭在这里画，拖动靠页头上的 data-tauri-drag-region。
import { useEffect, useState, type ReactNode } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";

const win = () => { try { return getCurrentWindow(); } catch { return null; } };

export function WindowButtons() {
  const [max, setMax] = useState(false);
  useEffect(() => {
    const w = win();
    if (!w) return;
    const look = () => void w.isMaximized().then(setMax, () => {});
    look();
    const off = w.onResized(look);
    return () => void off.then((f) => f(), () => {});
  }, []);
  const one = (label: string, act: () => void, icon: ReactNode, cls = "hover:bg-ink/10 hover:text-ink") => (
    <button type="button" tabIndex={-1} aria-label={label} title={label} onClick={act} className={`grid h-9 w-11 place-items-center text-ink-3 transition-colors ${cls}`}>
      <svg viewBox="0 0 12 12" className="size-3" fill="none" stroke="currentColor" strokeWidth="1.1" aria-hidden>{icon}</svg>
    </button>
  );
  return (
    <div className="fixed top-0 right-0 z-[80] flex" data-testid="window-buttons">
      {one("最小化", () => void win()?.minimize(), <path d="M1.5 6h9" />)}
      {one(max ? "还原" : "最大化", () => void win()?.toggleMaximize(), max ? <><rect x="1.5" y="3.5" width="7" height="7" rx="1" /><path d="M4 3.5V2.5a1 1 0 0 1 1-1h4.500a1 1 0 0 1 1 1V7a1 1 0 0 1-1 1h-1" /></> : <rect x="1.5" y="1.5" width="9" height="9" rx="1.2" />)}
      {one("关闭", () => void win()?.close(), <path d="m2 2 8 8M10 2l-8 8" />, "hover:bg-red-500 hover:text-white")}
    </div>
  );
}
