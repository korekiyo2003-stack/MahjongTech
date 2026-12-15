import { useEffect, useState } from "react";
import { api } from "../api";
import { MONO_FONTS, SANS_FONTS, THEMES, TILE_SKINS, mixHex, spot, themeById } from "../design";
import type {
  HudCloseBehavior,
  HudPreferences,
  HudSkinMode,
  HudStartupMode,
  HudStyleId,
  HudWatchConfig,
  HudWindowLayout,
} from "../types";
import { btn } from "../ui";
import { IconHud, IconRefresh } from "./Icons";

const HUD_STYLES: Array<{ id: HudStyleId; name: string; tag: string; desc: string }> = [
  { id: "classic", name: "经典双栏", tag: "ORIGINAL", desc: "保留原版左风险/右决策双栏 + 牌河 + 策略条" },
  { id: "cyber", name: "赛博战术舱", tag: "TACTICAL", desc: "顶部高光推荐主卡片 + 霓虹描边战术数据" },
  { id: "ink", name: "和风玄墨", tag: "WAFUU", desc: "浮世绘沉稳墨韵、朱印强调与实体卡片层次" },
  { id: "minimal", name: "极简轻浮窗", tag: "MINIMAL", desc: "极小遮挡，核心手牌 + 推荐动作与风险一眼可读" },
  { id: "glass_pro", name: "毛玻璃透视", tag: "FROST", desc: "半透明磨砂透底材质，自然融于雀魂牌桌背景" },
];

const WINDOW_LAYOUTS: Array<{ id: HudWindowLayout; name: string; panes: string[]; desc: string }> = [
  { id: 1, name: "1 窗整合", panes: ["主HUD（牌桌+风险+决策）"], desc: "全部情报合一窗口，经典停靠屏幕右侧" },
  { id: 2, name: "2 窗协同", panes: ["左：风险雷达", "右：决策控盘"], desc: "风险与决策左右拆开，可独立拖动放到牌桌两侧" },
  { id: 3, name: "3 窗座舱", panes: ["顶：牌桌手牌", "左：风险", "右：决策"], desc: "三个独立浮窗完全避开牌桌中央摸切区" },
];

const STARTUP_MODES: Array<{ id: HudStartupMode; name: string; note: string }> = [
  { id: "clickable", name: "直接可点击与拖拽", note: "启动即可直接选下拉框、拖动和点击按钮（推荐）" },
  { id: "smart_hover", name: "智能悬停穿透", note: "空白处穿透游戏，鼠标移到按钮与抓手时自动解锁可点击" },
  { id: "passthrough", name: "全穿透观察模式", note: "默认完全穿透不抢鼠标，按 Alt+Shift+H 临时切换操作" },
];

const CLOSE_BEHAVIORS: Array<{ id: HudCloseBehavior; name: string; note: string }> = [
  { id: "hide", name: "隐藏到后台托盘", note: "按 Alt+Shift+O 可瞬间唤回，不中断挂机与监视" },
  { id: "minimize", name: "折叠为轻量角标", note: "缩成角落小胶囊保留推荐动作与一键展开" },
  { id: "quit", name: "彻底退出 HUD 进程", note: "直接关闭浮窗进程，需时从消费端再打开" },
];

const WATCH_PRESETS: Array<{ id: string; name: string; note: string; patch: Partial<HudWatchConfig> }> = [
  {
    id: "full",
    name: "全量全开监控",
    note: "手牌/牌河/向听/安全牌/评分/控盘全显示",
    patch: {
      show_scores_bar: true, show_dora: true, show_hand: true, show_rivers: true,
      show_shanten: true, show_tenpai_risk: true, show_defense: true,
      show_action_scores: true, show_efficiency: true, show_ev_ranking: true,
      show_controls: true, show_auto_next: true, show_anomalies: true,
    },
  },
  {
    id: "advisor",
    name: "纯净出牌参谋",
    note: "看手牌/建议/牌效率，隐藏自动代打和续局",
    patch: {
      show_scores_bar: true, show_dora: true, show_hand: true, show_rivers: false,
      show_shanten: true, show_tenpai_risk: true, show_defense: true,
      show_action_scores: true, show_efficiency: true, show_ev_ranking: true,
      show_controls: true, show_auto_next: false, show_anomalies: true,
    },
  },
  {
    id: "defense",
    name: "专注防铳雷达",
    note: "主打宝牌/他家听牌/安全牌与防守排序",
    patch: {
      show_scores_bar: true, show_dora: true, show_hand: true, show_rivers: true,
      show_shanten: true, show_tenpai_risk: true, show_defense: true,
      show_action_scores: false, show_efficiency: false, show_ev_ranking: false,
      show_controls: false, show_auto_next: false, show_anomalies: true,
    },
  },
  {
    id: "autopilot",
    name: "自动挂机监看台",
    note: "重点监视托管模式、续局队列与异常告警",
    patch: {
      show_scores_bar: true, show_dora: true, show_hand: false, show_rivers: false,
      show_shanten: false, show_tenpai_risk: true, show_defense: false,
      show_action_scores: true, show_efficiency: false, show_ev_ranking: false,
      show_controls: true, show_auto_next: true, show_anomalies: true,
    },
  },
];

const WATCH_ITEMS: Array<{ key: keyof HudWatchConfig; group: string; name: string; desc: string }> = [
  { key: "show_scores_bar", group: "牌桌基础", name: "各座点数与自风栏", desc: "东/南/西/北实时点数、庄家标记与自家高亮" },
  { key: "show_dora", group: "牌桌基础", name: "宝牌指示与供托", desc: "场上的宝牌指示牌、立直供托数量" },
  { key: "show_hand", group: "牌桌基础", name: "自家手牌与副露", desc: "实时手牌条、摸切/摸牌高亮及吃碰杠副露" },
  { key: "show_rivers", group: "牌桌基础", name: "各家牌河丢牌", desc: "四麻/三麻各座位最近打出的牌河摘要" },
  { key: "show_shanten", group: "风险情报", name: "向听数与有效进张", desc: "实时计算当前向听、有效枚数与进张列表" },
  { key: "show_tenpai_risk", group: "风险情报", name: "他家听牌率与威胁", desc: "各对手实时听牌率与全桌放铳危险度" },
  { key: "show_defense", group: "风险情报", name: "安全牌与防守排序", desc: "手牌安全度升序清单与兜牌防铳排序" },
  { key: "show_action_scores", group: "决策分析", name: "动作评分 (Q/概率)", desc: "当前引擎给出的 Top 候选动作 Q 值及策略概率" },
  { key: "show_efficiency", group: "决策分析", name: "切牌效率对照", desc: "手牌各切选之后向听与进张数量对照" },
  { key: "show_ev_ranking", group: "决策分析", name: "收益效用 EV 与推荐", desc: "综合效用估计与多策略加权最终排序" },
  { key: "show_controls", group: "控盘操控", name: "决策/全自动/策略/模型条", desc: "立即决策、全自动开关、策略流派与模型热切" },
  { key: "show_auto_next", group: "控盘操控", name: "段位自动续局入口", desc: "终局自动识别重开、半庄/东风与段位降级配置" },
  { key: "show_anomalies", group: "系统健康", name: "异常告警横幅", desc: "引擎超时、掉同步或点击兜底状态警告" },
];

const DEFAULT_PREFS: HudPreferences = {
  hud_style: "classic",
  window_layout: 1,
  skin_mode: "follow_console",
  sync_design_library: true,
  opacity: 0.92,
  always_on_top: true,
  default_click_through: false,
  compact_mode: false,
  show_table_panel: true,
  hud_skin: {
    theme: "tokyo-night",
    panel: "glass",
    radius: "round",
    tile: "ivory",
    accent: null,
    mono: "cascadia-mono",
    sans: "segoe",
  },
  launch: {
    startup_mode: "clickable",
    close_behavior: "hide",
    dock_preset: "auto",
    auto_open_with_services: true,
  },
  watch: {
    show_scores_bar: true,
    show_dora: true,
    show_hand: true,
    show_rivers: true,
    show_shanten: true,
    show_tenpai_risk: true,
    show_defense: true,
    show_action_scores: true,
    show_efficiency: true,
    show_ev_ranking: true,
    show_controls: true,
    show_auto_next: true,
    show_anomalies: true,
  },
};

export function HudStudioPage({
  onToast,
  onOpenDesign,
  onOpenReview,
  hudRunning,
}: {
  onToast: (text: string, kind?: "error" | "info") => void;
  onOpenDesign: () => void;
  onOpenReview?: () => void;
  hudRunning: boolean;
}) {
  const [prefs, setPrefs] = useState<HudPreferences>(DEFAULT_PREFS);
  const [saveSource, setSaveSource] = useState<string>("—");
  const [busy, setBusy] = useState(false);

  const reload = async () => {
    try {
      const r = await api.hudPreferences();
      if (r?.preferences) {
        setPrefs((prev) => ({
          ...prev,
          ...r.preferences,
          launch: { ...DEFAULT_PREFS.launch!, ...(r.preferences.launch || {}) },
          watch: { ...DEFAULT_PREFS.watch!, ...(r.preferences.watch || {}) },
          hud_skin: { ...DEFAULT_PREFS.hud_skin!, ...(r.preferences.hud_skin || {}) },
        }));
        setSaveSource(r.source ?? "consumer");
      }
    } catch (e) {
      onToast(`读取 HUD 配置失败：${e}`);
    }
  };

  useEffect(() => {
    void reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const patch = async (p: Record<string, unknown>, okMsg?: string) => {
    setBusy(true);
    setPrefs((prev) => ({
      ...prev,
      ...(p as Partial<HudPreferences>),
      launch: p.launch ? { ...prev.launch!, ...(p.launch as Partial<HudPreferences["launch"]>) } : prev.launch,
      watch: p.watch ? { ...prev.watch!, ...(p.watch as Partial<HudWatchConfig>) } : prev.watch,
      hud_skin: p.hud_skin ? { ...prev.hud_skin!, ...(p.hud_skin as Record<string, unknown>) } : prev.hud_skin,
    }));
    try {
      const r = await api.updateHudPreferences(p);
      if (r?.preferences) {
        setPrefs((prev) => ({
          ...prev,
          ...r.preferences,
          launch: { ...DEFAULT_PREFS.launch!, ...(r.preferences.launch || {}) },
          watch: { ...DEFAULT_PREFS.watch!, ...(r.preferences.watch || {}) },
          hud_skin: { ...DEFAULT_PREFS.hud_skin!, ...(r.preferences.hud_skin || {}) },
        }));
        setSaveSource(r.source ?? "consumer");
      }
      if (okMsg) onToast(okMsg, "info");
    } catch (e) {
      onToast(`保存 HUD 配置失败：${e}`);
    } finally {
      setBusy(false);
    }
  };

  const skinMode = (prefs.skin_mode || (prefs.sync_design_library ? "follow_console" : "custom")) as HudSkinMode;
  const activeSkinObj = (skinMode === "custom" ? prefs.hud_skin : prefs.design) || prefs.hud_skin || {};
  const previewThemeId = String(activeSkinObj.theme || "riichi");
  const basePal = themeById(previewThemeId).colors;
  const customAccent = typeof activeSkinObj.accent === "string" && /^#[0-9a-f]{6}$/i.test(activeSkinObj.accent) ? activeSkinObj.accent : null;
  const pal = customAccent
    ? { ...basePal, accent: customAccent, accentHi: mixHex(customAccent, "#fff", 0.18), accentSoft: mixHex(customAccent, "#fff", 0.45) }
    : basePal;
  const previewRadius = activeSkinObj.radius === "sharp" ? "4px" : "12px";
  const previewPanel = String(activeSkinObj.panel || "terminal");
  const previewTile = String(activeSkinObj.tile || "ivory");
  const w = prefs.watch ?? DEFAULT_PREFS.watch!;
  const launch = prefs.launch ?? DEFAULT_PREFS.launch!;
  const layout = (prefs.window_layout === 2 || prefs.window_layout === 3 ? prefs.window_layout : 1) as HudWindowLayout;

  return (
    <div className="flex flex-col gap-6 pb-8" data-testid="hud-studio-page">
      {/* 顶栏概览 */}
      <header className="term">
        <div className="term-bar">
          <span className="term-dots" aria-hidden>
            <i />
            <i />
            <i />
          </span>
          <span className="truncate font-mono text-xs">
            <span className="text-emerald-300/80">hud@studio</span>
            <span className="text-ink-4">:</span>
            <span className="text-accent-soft">~/skin-and-launch</span>
            <span className="text-ink-4"> · </span>
            <span className="text-ink-2">
              style={prefs.hud_style} layout={layout}x skin={skinMode === "custom" ? previewThemeId : "follow-design"} startup={launch.startup_mode} ({saveSource === "disk" ? "离线直存已就绪" : "实时联动 8780"})
            </span>
          </span>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-4 px-6 py-5">
          <div>
            <h2 className="term-title !text-xl">HUD 专属皮肤与启动库</h2>
            <p className="mt-1 max-w-2xl text-sm text-ink-3">
              单独配置 HUD 的独立皮肤或跟随「设计库」、选择启动开几个 HUD（1 / 2 / 3 窗）、交互习惯（默认可点击 vs 穿透）及启动后监视的内容模块。未启动服务时也能提前保存。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className={`${btn.base} ${btn.ghost}`} onClick={onOpenDesign}>
              去主界面设计库
            </button>
            {onOpenReview && (
              <button type="button" className={`${btn.base} ${btn.ghost}`} onClick={onOpenReview}>
                打开牌谱回放
              </button>
            )}
            <button
              type="button"
              className={`${btn.base} ${btn.secondary}`}
              onClick={() => void api.openHud().then(() => onToast("已唤起/带回 HUD", "info")).catch((e) => onToast(String(e)))}
            >
              <IconHud className="size-4" />
              {hudRunning ? "带回并刷新 HUD" : "打开 HUD"}
            </button>
            {hudRunning && (
              <button
                type="button"
                className={`${btn.base} ${btn.primary}`}
                onClick={() => void api.restartHud().then(() => onToast("已按新启动方式重启 HUD", "info")).catch((e) => onToast(String(e)))}
              >
                <IconRefresh className="size-4" />
                重启 HUD 应用布局
              </button>
            )}
          </div>
        </div>
      </header>

      {/* 区块 1：实时预览与多窗拓扑（所见即所得） */}
      <section className="flex flex-col gap-3">
        <div className="flex items-baseline justify-between">
          <h3 className="text-base font-semibold text-ink">效果实时预览 · {layout} 窗模式 · {HUD_STYLES.find((s) => s.id === prefs.hud_style)?.name}</h3>
          <span className="font-mono text-xs text-ink-3">主题：{themeById(previewThemeId).name} · 材质：{previewPanel} · 牌面：{previewTile}</span>
        </div>
        <div
          className="relative overflow-hidden rounded-2xl border border-line p-4"
          style={{
            background: `radial-gradient(circle at 20% 20%, color-mix(in srgb, ${pal.accent} 16%, transparent), transparent 60%), #12151f`,
          }}
        >
          <div className="mb-2 flex items-center justify-between text-[11px] text-ink-3">
            <span>模拟雀魂 16:9 牌桌视口叠加示意</span>
            <span>开启窗口数：{layout} 个 · 透明度 {Math.round((prefs.opacity ?? 0.92) * 100)}%</span>
          </div>

          <div
            className="grid min-h-[15rem] gap-3 rounded-xl border border-white/10 bg-[#0d1018]/90 p-3"
            style={{
              gridTemplateColumns:
                layout === 1 ? "1fr 16rem" : layout === 2 ? "12rem 1fr 14rem" : "12rem 1fr 14rem",
            }}
          >
            {/* 2/3 窗时左侧风险窗 */}
            {(layout === 2 || layout === 3) && (
              <div
                className="flex flex-col gap-1.5 border p-2.5 text-[11px]"
                style={{
                  borderRadius: previewRadius,
                  background: previewPanel === "glass" ? `${pal.surface}cc` : pal.surface,
                  borderColor: pal.line,
                  color: pal.ink,
                  opacity: prefs.opacity,
                }}
              >
                <div className="flex items-center justify-between font-semibold" style={{ color: pal.accent2 }}>
                  <span>窗口 A · 风险雷达</span>
                  <span className="text-[9px] opacity-75">可拖拽</span>
                </div>
                {w.show_scores_bar && <div className="rounded px-1.5 py-0.5 text-[10px]" style={{ background: pal.inset }}>东25k 南25k 西25k</div>}
                {w.show_shanten && <div className="rounded px-1.5 py-1" style={{ background: pal.inset }}>听牌：1 向听 · 24 枚</div>}
                {w.show_tenpai_risk && <div className="rounded px-1.5 py-1" style={{ background: pal.inset }}>他家听牌率：南 12% · 西 0%</div>}
                {w.show_defense && <div className="rounded px-1.5 py-1" style={{ background: pal.inset }}>安全牌：9m 铳 0.0% · 中 0.0%</div>}
              </div>
            )}

            {/* 中间模拟牌桌 + 3 窗时顶部桌面窗 */}
            <div className="flex flex-col justify-between gap-2">
              {layout === 3 ? (
                <div
                  className="mx-auto flex w-full max-w-[24rem] flex-col gap-1 border p-2 text-[10px]"
                  style={{
                    borderRadius: previewRadius,
                    background: previewPanel === "glass" ? `${pal.surface}cc` : pal.surface,
                    borderColor: pal.line,
                    color: pal.ink,
                    opacity: prefs.opacity,
                  }}
                >
                  <div className="flex items-center justify-between font-semibold">
                    <span>窗口 C · 桌面牌桌条</span>
                    {w.show_dora && <span style={{ color: pal.accentSoft }}>宝牌 9s</span>}
                  </div>
                  {w.show_hand && <div className="font-mono" style={{ color: pal.ink2 }}>手牌 1m 2m 6m 9m 3p 4p 8p 5s 7s 东 西 中</div>}
                  {w.show_rivers && <div style={{ color: pal.ink3 }}>四家牌河 · 实时同步</div>}
                </div>
              ) : (
                <div />
              )}
              <div className="my-auto text-center font-mono text-xs text-ink-4">
                [ 雀魂对战主画面区域 · {launch.startup_mode === "clickable" ? "鼠标正常控制/HUD 直接可点" : launch.startup_mode === "smart_hover" ? "悬停 HUD 控件才接管鼠标" : "HUD 纯穿透不拦截点击"} ]
              </div>
              <div />
            </div>

            {/* 1 窗整合 / 2&3 窗右侧决策窗 */}
            <div
              className="flex flex-col gap-1.5 border p-2.5 text-[11px]"
              style={{
                borderRadius: previewRadius,
                background: previewPanel === "glass" ? `${pal.surface}cc` : pal.surface,
                borderColor: pal.accent,
                color: pal.ink,
                opacity: prefs.opacity,
              }}
            >
              <div className="flex items-center justify-between font-semibold">
                <span style={{ color: pal.accentSoft }}>{layout === 1 ? "主 HUD 整合窗口" : "窗口 B · 决策控盘"}</span>
                <span className="text-[9px] font-mono">{launch.close_behavior}</span>
              </div>
              {layout === 1 && w.show_scores_bar && (
                <div className="grid grid-cols-4 gap-1 text-center font-mono text-[9px]" style={{ color: pal.ink2 }}>
                  <span className="rounded py-0.5" style={{ background: pal.inset }}>东25k</span>
                  <span className="rounded py-0.5" style={{ background: pal.inset }}>南25k</span>
                  <span className="rounded py-0.5" style={{ background: pal.inset }}>西25k</span>
                  <span className="rounded py-0.5" style={{ background: pal.inset }}>北25k</span>
                </div>
              )}
              {layout === 1 && w.show_hand && (
                <div className="truncate rounded px-1.5 py-0.5 font-mono text-[9.5px]" style={{ background: pal.inset }}>
                  手牌 1m 2m 6m 9m 3p 4p 8p 5s…
                </div>
              )}
              {w.show_ev_ranking && (
                <div className="rounded px-1.5 py-1" style={{ background: pal.inset }}>
                  推荐 <strong style={{ color: pal.accent2 }}>切 9m</strong> · EV 96.5
                </div>
              )}
              {w.show_action_scores && (
                <div className="rounded px-1.5 py-1 text-[10px]" style={{ background: pal.inset, color: pal.ink2 }}>
                  切 9m (100%) / 切 中 (0%)
                </div>
              )}
              {layout === 1 && (w.show_shanten || w.show_defense) && (
                <div className="rounded px-1.5 py-1 text-[10px]" style={{ background: pal.inset, color: pal.ink3 }}>
                  {w.show_shanten ? "1 向听 " : ""}{w.show_defense ? "安全牌 9m 0%" : ""}
                </div>
              )}
              {w.show_controls && (
                <div className="mt-auto flex items-center justify-between gap-1 rounded px-1.5 py-1 text-[9.5px]" style={{ background: `${pal.accent}25`, color: pal.accentSoft }}>
                  <span>模型 · 策略 · {w.show_auto_next ? "续局" : "手控"}</span>
                  <span>{prefs.always_on_top ? "置顶" : "常规"}</span>
                </div>
              )}
            </div>
          </div>
        </div>
      </section>

      {/* 区块 2：启动方式（开几个 HUD + 交互/关闭行为） */}
      <section className="grid gap-5 lg:grid-cols-2">
        <div className="card-edge flex flex-col gap-3 rounded-2xl p-4">
          <div>
            <h3 className="text-base font-semibold text-ink">1. 开几个 HUD 窗口 & 形态</h3>
            <p className="text-xs text-ink-3">选择拆分为 1 / 2 / 3 个独立窗口，并搭配 5 种 HUD 排布风格</p>
          </div>
          <div className="grid grid-cols-3 gap-2">
            {WINDOW_LAYOUTS.map((ly) => {
              const on = layout === ly.id;
              return (
                <button
                  key={ly.id}
                  type="button"
                  disabled={busy}
                  onClick={() => void patch({ window_layout: ly.id }, `已切换为 ${ly.name}`)}
                  className={`rounded-xl p-2.5 text-left ring-1 transition-all ${
                    on ? "bg-accent/20 ring-2 ring-accent text-ink" : "bg-inset/75 ring-line-soft text-ink-3 hover:text-ink"
                  }`}
                >
                  <div className="flex items-center justify-between text-xs font-semibold">
                    <span>{ly.name}</span>
                    <span className="font-mono text-[10px] text-accent-soft">{ly.id} 窗</span>
                  </div>
                  <p className="mt-1 text-[10.5px] leading-4 text-ink-4">{ly.desc}</p>
                </button>
              );
            })}
          </div>
          <div className="grid grid-cols-2 gap-2 pt-1 sm:grid-cols-3">
            {HUD_STYLES.map((st) => {
              const on = prefs.hud_style === st.id;
              return (
                <button
                  key={st.id}
                  type="button"
                  disabled={busy}
                  onClick={() => void patch({ hud_style: st.id }, `HUD 形态已换为 ${st.name}`)}
                  className={`rounded-xl px-2.5 py-2 text-left ring-1 ${
                    on ? "bg-accent/18 ring-2 ring-accent text-ink" : "bg-inset/70 ring-line-soft text-ink-3 hover:text-ink"
                  }`}
                >
                  <div className="flex items-center justify-between text-xs font-semibold">
                    <span>{st.name}</span>
                    <span className="font-mono text-[9px] text-accent-soft">{st.tag}</span>
                  </div>
                  <p className="mt-0.5 text-[10px] leading-3.5 text-ink-4">{st.desc}</p>
                </button>
              );
            })}
          </div>
        </div>

        <div className="card-edge flex flex-col gap-3 rounded-2xl p-4">
          <div>
            <h3 className="text-base font-semibold text-ink">2. 启动方式与窗口手感设定</h3>
            <p className="text-xs text-ink-3">单独定义 HUD 启动时的鼠标交互、关闭行为、透明度与自启</p>
          </div>
          <div className="flex flex-col gap-1.5">
            <span className="text-xs font-medium text-ink-2">启动时鼠标交互方式</span>
            <div className="grid gap-1.5">
              {STARTUP_MODES.map((m) => {
                const on = launch.startup_mode === m.id;
                return (
                  <button
                    key={m.id}
                    type="button"
                    disabled={busy}
                    onClick={() => void patch({ launch: { startup_mode: m.id } }, `启动方式已设为：${m.name}`)}
                    className={`flex items-center justify-between rounded-xl px-3 py-2 text-left ring-1 ${
                      on ? "bg-accent/20 ring-accent text-ink" : "bg-inset/75 ring-line-soft text-ink-3 hover:text-ink"
                    }`}
                  >
                    <div>
                      <div className="text-xs font-semibold">{m.name}</div>
                      <div className="text-[10.5px] text-ink-4">{m.note}</div>
                    </div>
                    {on && <span className="rounded bg-accent/25 px-1.5 py-0.5 font-mono text-[10px] text-accent-soft">当前</span>}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="grid gap-2 sm:grid-cols-3">
            {CLOSE_BEHAVIORS.map((c) => {
              const on = launch.close_behavior === c.id;
              return (
                <button
                  key={c.id}
                  type="button"
                  disabled={busy}
                  onClick={() => void patch({ launch: { close_behavior: c.id } })}
                  className={`rounded-xl p-2 text-left ring-1 ${
                    on ? "bg-accent/18 ring-accent text-ink" : "bg-inset/70 ring-line-soft text-ink-3 hover:text-ink"
                  }`}
                >
                  <div className="text-xs font-semibold">× {c.name}</div>
                  <div className="mt-0.5 text-[10px] leading-3.5 text-ink-4">{c.note}</div>
                </button>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-inset/60 px-3 py-2 text-xs ring-1 ring-line-soft">
            <label className="flex cursor-pointer items-center gap-2 text-ink-2">
              <input
                type="checkbox"
                checked={launch.auto_open_with_services !== false}
                onChange={(e) => void patch({ launch: { auto_open_with_services: e.target.checked } })}
                className="size-4 accent-[var(--color-accent)]"
              />
              「全部启动」时自动拉起 HUD
            </label>
            <label className="flex cursor-pointer items-center gap-2 text-ink-2">
              <input
                type="checkbox"
                checked={prefs.always_on_top !== false}
                onChange={(e) => void patch({ always_on_top: e.target.checked })}
                className="size-4 accent-[var(--color-accent)]"
              />
              默认置顶
            </label>
            <label className="flex items-center gap-2 text-ink-2">
              透明度
              <input
                type="range"
                min={0.3}
                max={1}
                step={0.05}
                value={prefs.opacity ?? 0.92}
                onChange={(e) => void patch({ opacity: Number(e.target.value) })}
                className="w-24 accent-[var(--color-accent)]"
              />
              <span className="font-mono text-[11px]">{Math.round((prefs.opacity ?? 0.92) * 100)}%</span>
            </label>
          </div>
        </div>
      </section>

      {/* 区块 3：HUD 专属皮肤库（跟随设计库 OR 独立皮肤） */}
      <section className="card-edge flex flex-col gap-4 rounded-2xl p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-base font-semibold text-ink">3. HUD 专属皮肤库（支持与消费端不同皮肤）</h3>
            <p className="text-xs text-ink-3">选择直接继承主界面「设计库」，或者为 HUD 启用独立配色/材质/圆角/麻将牌面</p>
          </div>
          <div className="flex rounded-xl bg-inset p-1 ring-1 ring-line-soft">
            {(
              [
                ["follow_console", "跟随主界面设计库"],
                ["custom", "HUD 独立专属皮肤"],
              ] as const
            ).map(([m, label]) => (
              <button
                key={m}
                type="button"
                onClick={() => void patch({ skin_mode: m }, `已切换为：${label}`)}
                className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition-colors ${
                  skinMode === m ? "bg-accent text-white shadow-sm" : "text-ink-3 hover:text-ink"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className={skinMode === "follow_console" ? "opacity-55 transition-opacity" : ""}>
          <div className="mb-2 flex items-center justify-between text-xs text-ink-3">
            <span>
              {skinMode === "follow_console"
                ? "当前设为「跟随主界面设计库」— 点击任意色板将自动切为 HUD 独立皮肤"
                : "正在编辑 HUD 独立专属皮肤（不改变消费端主窗口外观）"}
            </span>
          </div>
          <div className="grid grid-cols-[repeat(auto-fill,minmax(10.5rem,1fr))] gap-2.5">
            {THEMES.map((t) => {
              const on = skinMode === "custom" && prefs.hud_skin?.theme === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  onPointerMove={spot}
                  onClick={() => void patch({ skin_mode: "custom", hud_skin: { theme: t.id } })}
                  className={`spot flex items-center gap-2 rounded-xl px-2.5 py-2 text-left ring-1 transition-all ${
                    on ? "ring-2 ring-accent bg-raised" : "ring-line-soft bg-inset/70 hover:ring-ink-4"
                  }`}
                >
                  <span
                    className="grid size-6 shrink-0 place-items-center rounded-md border"
                    style={{ background: t.colors.surface, borderColor: t.colors.accent }}
                  >
                    <span className="size-2.5 rounded-full" style={{ background: t.colors.accent }} />
                  </span>
                  <div className="min-w-0">
                    <div className="truncate text-xs font-semibold text-ink">{t.name}</div>
                    <div className="truncate text-[10px] text-ink-4">{t.id}</div>
                  </div>
                </button>
              );
            })}
          </div>

          <div className="mt-3 grid gap-3 sm:grid-cols-4">
            <div className="rounded-xl bg-inset/70 p-2.5 ring-1 ring-line-soft">
              <div className="mb-1.5 text-[11px] font-medium text-ink-3">面板材质</div>
              <div className="grid grid-cols-3 gap-1">
                {([["terminal", "终端"], ["glass", "玻璃"], ["solid", "实体"]] as const).map(([id, lbl]) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => void patch({ skin_mode: "custom", hud_skin: { panel: id } })}
                    className={`rounded-md py-1 text-xs ${
                      prefs.hud_skin?.panel === id && skinMode === "custom"
                        ? "bg-accent/25 text-ink ring-1 ring-accent"
                        : "bg-surface text-ink-3 hover:text-ink"
                    }`}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
            </div>

            <div className="rounded-xl bg-inset/70 p-2.5 ring-1 ring-line-soft">
              <div className="mb-1.5 text-[11px] font-medium text-ink-3">边角形状</div>
              <div className="grid grid-cols-2 gap-1">
                {([["round", "圆角"], ["sharp", "直角"]] as const).map(([id, lbl]) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => void patch({ skin_mode: "custom", hud_skin: { radius: id } })}
                    className={`rounded-md py-1 text-xs ${
                      prefs.hud_skin?.radius === id && skinMode === "custom"
                        ? "bg-accent/25 text-ink ring-1 ring-accent"
                        : "bg-surface text-ink-3 hover:text-ink"
                    }`}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
            </div>

            <div className="rounded-xl bg-inset/70 p-2.5 ring-1 ring-line-soft">
              <div className="mb-1.5 text-[11px] font-medium text-ink-3">麻将牌面</div>
              <div className="grid grid-cols-4 gap-1">
                {TILE_SKINS.map((ts) => (
                  <button
                    key={ts.id}
                    type="button"
                    onClick={() => void patch({ skin_mode: "custom", hud_skin: { tile: ts.id } })}
                    className={`rounded-md py-1 text-[11px] ${
                      prefs.hud_skin?.tile === ts.id && skinMode === "custom"
                        ? "bg-accent/25 text-ink ring-1 ring-accent"
                        : "bg-surface text-ink-3 hover:text-ink"
                    }`}
                  >
                    {ts.name}
                  </button>
                ))}
              </div>
            </div>

            <div className="rounded-xl bg-inset/70 p-2.5 ring-1 ring-line-soft">
              <div className="mb-1.5 text-[11px] font-medium text-ink-3">字体方案</div>
              <div className="flex flex-wrap gap-1">
                {MONO_FONTS.slice(0, 2).map((f) => (
                  <button
                    key={f.id}
                    type="button"
                    onClick={() => void patch({ skin_mode: "custom", hud_skin: { mono: f.id } })}
                    className={`rounded-md px-1.5 py-1 text-[10px] ${
                      prefs.hud_skin?.mono === f.id && skinMode === "custom"
                        ? "bg-accent/25 text-ink ring-1 ring-accent"
                        : "bg-surface text-ink-3 hover:text-ink"
                    }`}
                  >
                    {f.name}
                  </button>
                ))}
                {SANS_FONTS.slice(0, 2).map((f) => (
                  <button
                    key={f.id}
                    type="button"
                    onClick={() => void patch({ skin_mode: "custom", hud_skin: { sans: f.id } })}
                    className={`rounded-md px-1.5 py-1 text-[10px] ${
                      prefs.hud_skin?.sans === f.id && skinMode === "custom"
                        ? "bg-accent/25 text-ink ring-1 ring-accent"
                        : "bg-surface text-ink-3 hover:text-ink"
                    }`}
                  >
                    {f.name}
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* 区块 4：启动后监视内容定制 */}
      <section className="card-edge flex flex-col gap-4 rounded-2xl p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-base font-semibold text-ink">4. 启动后监视内容模块</h3>
            <p className="text-xs text-ink-3">自由勾取 HUD 展示哪些牌桌、风险、评分与操控区块，精简无关遮挡</p>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {WATCH_PRESETS.map((pr) => (
              <button
                key={pr.id}
                type="button"
                disabled={busy}
                onClick={() => void patch({ watch: pr.patch }, `已套用监视方案：${pr.name}`)}
                title={pr.note}
                className="rounded-lg bg-inset px-2.5 py-1 text-xs font-medium text-ink-2 ring-1 ring-line-soft hover:ring-accent hover:text-ink"
              >
                {pr.name}
              </button>
            ))}
          </div>
        </div>

        <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
          {WATCH_ITEMS.map((item) => {
            const on = Boolean(w[item.key]);
            return (
              <label
                key={item.key}
                className={`flex cursor-pointer items-start justify-between gap-3 rounded-xl p-3 ring-1 transition-colors ${
                  on ? "bg-surface/90 ring-accent/45" : "bg-inset/50 opacity-65 ring-line-soft"
                }`}
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <span className="rounded bg-inset px-1 py-0.5 text-[9.5px] font-mono text-ink-3">{item.group}</span>
                    <span className="text-xs font-semibold text-ink">{item.name}</span>
                  </div>
                  <p className="mt-1 text-[11px] leading-4 text-ink-4">{item.desc}</p>
                </div>
                <input
                  type="checkbox"
                  checked={on}
                  onChange={(e) => void patch({ watch: { [item.key]: e.target.checked } })}
                  className="mt-0.5 size-4 shrink-0 accent-[var(--color-accent)]"
                />
              </label>
            );
          })}
        </div>
      </section>
    </div>
  );
}
