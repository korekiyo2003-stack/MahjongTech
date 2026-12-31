import { useState } from "react";
import { api } from "../api";

export const SERVERS = [
  { key: "cn", name: "国服", note: "中文网页", site: "https://game.maj-soul.com/1/" },
  { key: "jp", name: "日服", note: "日本語", site: "https://game.mahjongsoul.com/" },
  { key: "global", name: "国际服", note: "English", site: "https://mahjongsoul.game.yo-star.com/" },
] as const;
export type Server = typeof SERVERS[number];

export function ServerPicker({ value, onSelect, disabled = false, withClient = false }: {
  value: string;
  onSelect: (server: Server | null) => void;
  disabled?: boolean;
  withClient?: boolean;
}) {
  const options = withClient ? [null, ...SERVERS] : SERVERS;
  return (
    <div className={withClient ? "grid grid-cols-2 gap-2 lg:grid-cols-4" : "grid grid-cols-3 gap-2"}
      role="group" aria-label="选择雀魂服务器">
      {options.map(server => {
        const selected = value === (server?.site ?? "client");
        return (
          <button type="button" key={server?.key ?? "client"} aria-pressed={selected}
            data-testid={`server-${server?.key ?? "client"}`} disabled={disabled}
            onClick={() => onSelect(server)}
            className={`relative rounded-xl border px-3 py-3 text-left transition-colors focus-visible:outline-2 focus-visible:outline-accent-hi disabled:opacity-60 ${
              selected ? "border-accent-hi bg-accent/15 text-ink" : "border-line bg-inset/60 text-ink-2 hover:bg-raised" }`}>
            <span className="flex items-center justify-between gap-1 text-sm font-semibold">
              {server?.name ?? "本机客户端"}
              {selected && <span aria-hidden="true" className="text-accent-hi">✓</span>}
            </span>
            <span className="mt-1 block text-xs text-ink-3">{server?.note ?? "Steam / 独立版"}</span>
          </button>
        );
      })}
    </div>
  );
}

// This path opens the public login page in the default browser, independently
// of desktop login, saved launch preferences and the running game.
export function OfficialLinks({ single }: { single?: Server }) {
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const launch = async (server: Server) => {
    if (pending) return;
    setError("");
    setPending(server.key);
    try {
      await api.open(server.site);
    } catch {
      setError(`浏览器未能打开，请复制网址 ${server.site}`);
    } finally {
      setPending("");
    }
  };
  return (
    <div>
      <div className="flex flex-wrap items-center gap-1" role="group" aria-label="在默认浏览器打开雀魂">
        {!single && <span className="mr-auto text-xs text-ink-2">雀魂网页版</span>}
        {(single ? [single] : SERVERS).map(server => (
          <button key={server.key} type="button" data-testid={`official-${server.key}`}
            title={`在默认浏览器打开${server.name} · ${server.site}`}
            aria-label={`打开雀魂${server.name}官网`} onClick={() => void launch(server)}
            disabled={!!pending}
            className="rounded-lg bg-accent/15 px-3 py-1.5 text-sm font-medium text-ink hover:bg-accent/25 focus-visible:outline-2 focus-visible:outline-accent-hi disabled:opacity-60">
            {pending === server.key ? "打开中…" : single ? `直接打开${server.name} ↗` : server.name + " ↗"}
          </button>
        ))}
      </div>
      {error && <p role="alert" className="selectable mt-2 break-all text-xs text-amber-200">{error}</p>}
    </div>
  );
}
