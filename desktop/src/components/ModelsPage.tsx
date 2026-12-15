// 免费模型：群主在管理页发布和更新，这里下载、核对、删除。
import { useState } from "react";
import { api } from "../api";
import { ago, postText, useLang, type BoardState } from "../board";
import type { Installed, ModelPost } from "../types";
import { btn, formatSize } from "../ui";
import { IconCheck, IconExternal, IconFolder } from "./Icons";
import { Empty, PageHead } from "./Parts";
import type { Say } from "./SettingsPages";

export interface Download {
  id: string;
  done: number;
  total: number;
}

export function ModelsPage({ state, installed, download, onInstalled, onDownload, onToast, onReview }: {
  state: BoardState;
  installed: Installed[];
  download: Download | null;
  onInstalled: (m: Installed[]) => void;
  onDownload: (d: Download | null) => void;
  onToast: Say;
  onReview: () => void;
}) {
  const lang = useLang();
  const { board, offline, loading } = state;
  const [asking, setAsking] = useState("");
  const list = board?.models ?? [];
  const gone = installed.filter((m) => !list.some((p) => p.id === m.id));

  const get = async (m: ModelPost) => {
    onDownload({ id: m.id, done: 0, total: m.bytes });
    try {
      onInstalled(await api.model("get", m.id));
      onToast(m.use === "review" ? `${m.title} 已下载，牌谱复盘会用它` : `${m.title} 已下载`, "info");
    } catch (e) {
      onToast(String(e));
    } finally {
      onDownload(null);
    }
  };
  const drop = async (id: string) => {
    setAsking("");
    try {
      onInstalled(await api.model("drop", id));
    } catch (e) {
      onToast(String(e));
    }
  };
  const removal = (id: string) =>
    asking === id ? (
      <>
        <button className={`${btn.base} ${btn.danger}`} onClick={() => drop(id)}>
          确认删除
        </button>
        <button className={`${btn.base} ${btn.ghost}`} onClick={() => setAsking("")}>
          不删
        </button>
      </>
    ) : (
      <button className={`${btn.base} ${btn.ghost}`} onClick={() => setAsking(id)}>
        删除
      </button>
    );

  return (
    <div className="flex flex-col gap-5 pb-6" data-testid="models-page">
      <PageHead path="models" cmd={`ls · ${installed.length}/${list.length}`} title="免费模型" note="群主发布的免费模型。标着「可用于复盘」的下载后，就能在牌谱复盘里对照每一手；只用来看打完的牌谱。" />
      {offline && <p className="px-1 text-xs text-amber-300">暂时取不到最新列表，下面是上次的内容（{offline}）</p>}
      {!list.length && <Empty>{board ? "现在还没有发布模型。" : loading ? "正在读取模型列表…" : "暂时取不到模型列表，已下载的模型照常能用。"}</Empty>}
      <div className="grid gap-4 lg:grid-cols-2">
        {list.map((m) => {
          const have = installed.find((x) => x.id === m.id);
          const old = have && have.sha256.toLowerCase() !== m.sha256.toLowerCase();
          const now = download?.id === m.id ? download : null;
          const t = postText(m, lang);
          return (
            <article key={m.id} className="card-edge rise flex flex-col gap-3 rounded-2xl px-5 py-4">
              <header className="flex flex-wrap items-center gap-2">
                <h3 className="text-base font-semibold text-ink">{t.title}</h3>
                {m.version && <span className="font-mono text-xs text-ink-4">{m.version}</span>}
                <span className={`ml-auto rounded-full px-2 py-0.5 text-[11.5px] ring-1 ${m.use === "review" ? "bg-emerald-400/12 text-emerald-300 ring-emerald-400/30" : "bg-raised text-ink-3 ring-line"}`}>{m.use === "review" ? "可用于复盘" : "只供下载"}</span>
              </header>
              <p className="text-[13.5px] leading-6 whitespace-pre-line text-ink-2 selectable">{t.text}</p>
              <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-[12.5px]">
                <dt className="text-ink-4">人数</dt>
                <dd className="text-ink-2">{m.players === 3 ? "三人麻将" : "四人麻将"}</dd>
                <dt className="text-ink-4">大小</dt>
                <dd className="text-ink-2">{formatSize(m.bytes)}</dd>
                <dt className="text-ink-4">许可</dt>
                <dd className="text-ink-2">{m.license || "未注明"}</dd>
                <dt className="text-ink-4">更新</dt>
                <dd className="text-ink-2">{ago(m.updated)}</dd>
                <dt className="text-ink-4">SHA-256</dt>
                <dd className="truncate font-mono text-[11.5px] text-ink-3 selectable" title={m.sha256}>
                  {m.sha256}
                </dd>
              </dl>
              {now && (
                <div role="status">
                  <div className="h-2 overflow-hidden rounded-full bg-inset">
                    <div className="h-full rounded-full bg-accent transition-[width] duration-200" style={{ width: `${now.total ? (now.done / now.total) * 100 : 0}%` }} />
                  </div>
                  <p className="mt-1 font-mono text-xs text-ink-3">
                    {formatSize(now.done)} / {formatSize(now.total)}
                  </p>
                </div>
              )}
              <footer className="mt-auto flex flex-wrap items-center gap-2 pt-1">
                {now ? (
                  <button className={`${btn.base} ${btn.secondary}`} onClick={() => api.reviewStop().catch(() => {})}>
                    取消下载
                  </button>
                ) : have && !old ? (
                  <>
                    <span className="inline-flex items-center gap-1.5 text-sm text-emerald-300">
                      <IconCheck className="size-4" />
                      已下载
                    </span>
                    {m.use === "review" && (
                      <button className={`${btn.base} ${btn.secondary}`} onClick={onReview}>
                        去复盘
                      </button>
                    )}
                    <button className={`${btn.base} ${btn.ghost}`} onClick={() => api.open(have.path).catch((e) => onToast(String(e)))}>
                      <IconFolder />
                      打开位置
                    </button>
                    {removal(m.id)}
                  </>
                ) : (
                  <button className={`${btn.base} ${btn.primary}`} disabled={!!download} onClick={() => get(m)}>
                    {old ? "更新" : "下载"}
                  </button>
                )}
                {m.link && (
                  <button className={`${btn.base} ${btn.ghost} ml-auto`} onClick={() => api.open(m.link).catch((e) => onToast(String(e)))}>
                    <IconExternal />
                    来源
                  </button>
                )}
              </footer>
            </article>
          );
        })}
      </div>
      {gone.length > 0 && (
        <section className="card-edge rounded-2xl px-5 py-4">
          <h3 className="term-title">{board ? "已下架、还留在本机的模型" : "本机已有的模型"}</h3>
          <ul className="mt-2 grid gap-1">
            {gone.map((m) => (
              <li key={m.id} className="flex items-center gap-3 text-sm text-ink-2">
                <span className="min-w-0 flex-1 truncate">{m.title}</span>
                <span className="text-xs text-ink-4">{formatSize(m.bytes)}</span>
                {removal(m.id)}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
