// 支持作者：常驻消费端侧栏底部，文字、图片和链接均由管理后端「支持作者」页实时编辑同步。
import { useState } from "react";
import { api } from "../api";
import { spot } from "../design";
import type { Support } from "../types";
import { btn } from "../ui";
import { IconExternal } from "./Icons";
import { Pic } from "./HomePage";
import { Modal, PageHead } from "./Parts";

export function SupportPage({ support, onToast }: { support: Support | null; onToast: (text: string) => void }) {
  const [big, setBig] = useState<Support["pics"][number] | null>(null);
  if (!support)
    return (
      <div className="flex flex-col gap-5 pb-6" data-testid="support-page">
        <PageHead path="support" cmd="show" title="支持作者" note="内容与收款码由管理后端同步更新。" />
        <section className="card-edge rise rounded-2xl p-6">
          <p className="text-[15px] leading-8 text-ink-2">感谢使用麻将科技！作者暂未配置赞助说明与收款码，待管理后端保存并开启显示后会自动同步展示。</p>
        </section>
      </div>
    );
  const { pics } = support;
  return (
    <div className="flex flex-col gap-5 pb-6" data-testid="support-page">
      <PageHead path="support" cmd="show" title={support.title} />
      <div className={`grid items-start gap-5 ${pics.length && support.text ? "lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]" : ""}`}>
        {(support.text || support.link) && (
          <section className="card-edge rise rounded-2xl p-6">
            {support.text && <p className="selectable text-[15px] leading-8 break-words whitespace-pre-wrap text-ink">{support.text}</p>}
            {support.link && (
              <button className={`${btn.base} ${btn.primary} ${support.text ? "mt-5" : ""}`} title={support.link} onClick={() => api.open(support.link).catch((e) => onToast(String(e)))}>
                <IconExternal />
                {support.linkText || "打开链接"}
              </button>
            )}
          </section>
        )}
        {pics.length > 0 && (
          <div className={`grid gap-4 ${pics.length === 1 ? "max-w-[26rem]" : "grid-cols-[repeat(auto-fill,minmax(14rem,1fr))]"}`}>
            {pics.map((p, i) => (
              <button key={p.sha} onClick={() => setBig(p)} onPointerMove={spot} title="点开看大图" className="card-edge spot lift rise rounded-2xl p-3 text-center outline-none focus-visible:outline-2 focus-visible:outline-accent-hi" style={{ ["--i" as string]: i }}>
                <span className="grid min-h-40 place-items-center overflow-hidden rounded-xl bg-white">
                  <span className="col-start-1 row-start-1 text-sm text-slate-500">图片还没取到</span>
                  <Pic sha={p.sha} className="relative col-start-1 row-start-1 max-h-[22rem] w-full object-contain" />
                </span>
                {p.label && <span className="mt-2.5 block text-sm text-ink-2">{p.label}</span>}
              </button>
            ))}
          </div>
        )}
      </div>
      {big && (
        <Modal title={big.label || "图片"} onClose={() => setBig(null)}>
          <div className="flex min-h-0 flex-col items-center gap-4 p-5">
            <span className="grid min-h-0 place-items-center overflow-hidden rounded-xl bg-white">
              <Pic sha={big.sha} className="max-h-[min(70vh,40rem)] max-w-full object-contain" />
            </span>
            {big.label && <p className="text-sm text-ink-2">{big.label}</p>}
            <button className={`${btn.base} ${btn.secondary}`} onClick={() => setBig(null)} autoFocus>
              关闭
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}
