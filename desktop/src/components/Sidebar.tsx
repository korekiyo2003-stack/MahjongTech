import { useEffect, useState, type ReactNode } from "react";
import { IconChart, IconGear, IconRocket } from "./Icons";

export type GroupId = "service" | "system" | "research";

export interface NavItem {
  key: string;
  label: string;
  hint?: string;
  /** 右侧小标记：黄点、计数之类 */
  badge?: ReactNode;
}
export interface NavGroup {
  id: GroupId;
  title: string;
  icon: ReactNode;
  badge?: ReactNode;
  items: NavItem[];
}

export const NAV_GROUPS: NavGroup[] = [
  {
    id: "service",
    title: "服务管理",
    icon: <IconRocket />,
    items: [
      { key: "service.pipeline", label: "启动链路", hint: "全部启动、停止的进度" },
      { key: "service.ports", label: "端口与耗时", hint: "每一环的启动用时，修改和保存端口" },
      { key: "service.cards", label: "服务状态", hint: "各项服务的启停、PID 和日志" },
      { key: "game", label: "游戏与地址", hint: "自动查找或手动选择雀魂客户端，或者改用网页版" },
      { key: "env", label: "环境管理中心", hint: "检测、一键部署、自修复与当前版本环境说明" },
    ],
  },
  {
    id: "system",
    title: "系统设置",
    icon: <IconGear />,
    items: [
      { key: "skin", label: "皮肤控制", hint: "不看男性、不看女性、每局随机换皮肤" },
      { key: "hud", label: "HUD 皮肤库", hint: "1 / 2 / 3 窗可视化 HUD、皮肤、交互与监视模块" },
      { key: "design", label: "设计库", hint: "17 套配色、12 种特效与实时 HUD 联动" },
      { key: "start", label: "启动与更新", hint: "自动启动、软件更新、关窗口时怎么处理、账号" },
    ],
  },
  {
    id: "research",
    title: "研究分析",
    icon: <IconChart />,
    items: [
      { key: "tactics", label: "战术统计", hint: "和了率、放铳率、立直率、副露率、顺位" },
      { key: "review", label: "牌谱复盘", hint: "打完的牌谱逐手对照模型" },
      { key: "models", label: "免费模型", hint: "群主发布的免费模型" },
      { key: "glossary", label: "术语与教学", hint: "新手入门、进阶手册、术语表，都附出处" },
    ],
  },
];

const STORE = "mahjongtech.sidebar";

function loadCollapsed(): Partial<Record<GroupId, boolean>> {
  try {
    return JSON.parse(localStorage.getItem(STORE) ?? "{}") ?? {};
  } catch {
    return {};
  }
}

function Chevron({ open }: { open: boolean }) {
  return (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"
      className={`size-3.5 shrink-0 transition-transform duration-200 ${open ? "rotate-90" : ""}`} aria-hidden>
      <path d="m7.5 5 5 5-5 5" />
    </svg>
  );
}

/** 和分组标题一样大的单独入口 */
export function SideLink({ icon, label, active, onClick }: { icon: ReactNode; label: string; active: boolean; onClick: () => void }) {
  return (
    <button
      onClick={onClick}
      aria-current={active ? "page" : undefined}
      data-testid="nav-support"
      className={`group flex w-full items-center gap-2.5 rounded-lg px-2 py-2 text-left transition-colors hover:bg-raised/70 ${active ? "bg-raised/70" : ""}`}
    >
      <span className="grid size-7 shrink-0 place-items-center rounded-lg bg-rose-400/12 text-rose-300 ring-1 ring-rose-400/30">{icon}</span>
      <span className={`min-w-0 flex-1 truncate text-sm font-semibold ${active ? "text-ink" : "text-ink-2"}`}>{label}</span>
    </button>
  );
}

export function Sidebar({
  groups,
  active,
  onSelect,
  top,
  bottom,
}: {
  groups: NavGroup[];
  active: string;
  onSelect: (key: string) => void;
  /** 分组上方的内容（公告与资讯卡片） */
  top?: ReactNode;
  /** 分组下方的单独入口（支持作者） */
  bottom?: ReactNode;
}) {
  const [collapsed, setCollapsed] = useState(loadCollapsed);
  useEffect(() => localStorage.setItem(STORE, JSON.stringify(collapsed)), [collapsed]);

  return (
    <nav className="flex w-52 shrink-0 flex-col gap-1 overflow-y-auto border-r border-line-soft bg-canvas/55 px-2.5 py-3 backdrop-blur-md" aria-label="功能分组">
      {top}
      {groups.map((g) => {
        const open = !collapsed[g.id];
        const hasActive = g.items.some((it) => it.key === active);
        return (
          <section key={g.id} data-testid={`nav-group-${g.id}`}>
            <button
              className={`group flex w-full items-center gap-2.5 rounded-lg px-2 py-2 text-left transition-colors hover:bg-raised/70 ${
                hasActive && !open ? "bg-raised/50" : ""
              }`}
              aria-expanded={open}
              onClick={() => setCollapsed((c) => ({ ...c, [g.id]: !c[g.id] }))}
              title={open ? "折叠" : "展开"}
            >
              <span
                className={`grid size-7 shrink-0 place-items-center rounded-lg ring-1 transition-colors ${
                  hasActive
                    ? "bg-accent/16 text-accent-soft shadow-[0_0_14px_-3px_var(--color-accent)] ring-accent/40"
                    : "bg-inset text-ink-3 ring-line-soft group-hover:text-ink-2 group-hover:ring-line"
                }`}
              >
                {g.icon}
              </span>
              <span className={`min-w-0 flex-1 truncate text-sm font-semibold ${hasActive ? "text-ink" : "text-ink-2"}`}>{g.title}</span>
              {g.badge}
              <span className="text-ink-4 group-hover:text-ink-3">
                <Chevron open={open} />
              </span>
            </button>
            <div className={`grid transition-[grid-template-rows] duration-200 ease-out ${open ? "grid-rows-[1fr]" : "grid-rows-[0fr]"}`}>
              <div className="min-h-0 overflow-hidden">
                <ul className="ml-[1.35rem] border-l border-line-soft py-0.5 pl-2">
                  {g.items.map((it) => {
                    const on = it.key === active;
                    return (
                      <li key={it.key}>
                        <button
                          tabIndex={open ? 0 : -1}
                          onClick={() => onSelect(it.key)}
                          aria-current={on ? "page" : undefined}
                          title={it.hint}
                          data-testid={`nav-${it.key}`}
                          className={`group/it relative my-0.5 flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-left text-[13px] transition-[background-color,color,padding] duration-200 ${
                            on
                              ? "bg-linear-to-r from-accent/22 to-accent/4 text-ink"
                              : "text-ink-3 hover:bg-raised/60 hover:pl-3.5 hover:text-ink"
                          }`}
                        >
                          {on && <span className="absolute top-1.5 bottom-1.5 -left-[0.6rem] w-0.5 rounded-full bg-accent-hi shadow-[0_0_8px_1px_var(--color-accent)]" />}
                          <span className="min-w-0 flex-1 truncate">{it.label}</span>
                          {!it.badge && (
                            <span className={`font-mono text-[11px] transition-[opacity,transform] duration-200 ${on ? "text-accent-soft opacity-100" : "-translate-x-1 text-ink-4 opacity-0 group-hover/it:translate-x-0 group-hover/it:opacity-100"}`}>
                              ›
                            </span>
                          )}
                          {it.badge}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </div>
            </div>
          </section>
        );
      })}
      {bottom && <div className="mt-auto border-t border-line-soft pt-2">{bottom}</div>}
    </nav>
  );
}
