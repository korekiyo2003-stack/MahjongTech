// 服务管理和系统设置里的几张小页：游戏与地址、运行环境、皮肤控制、启动与退出。
import { useState } from "react";
import { api } from "../api";
import type { RuntimeState, ServiceRow, Settings } from "../types";
import { btn, formatSize } from "../ui";
import { SteamClients } from "./SteamClients";
import { OfficialLinks, SERVERS, ServerPicker, type Server } from "./GameServers";
import { EnvCenter } from "./EnvCenter";
import { IconCheck, IconFolder, IconRefresh } from "./Icons";
import { PlacePanel, RecoverPanel } from "./Recovery";
import { Avatar } from "./StatusBar";
import { Choice, PageHead, Panel, Seg, Toggle } from "./Parts";
import { UpdatePanel, type useUpdate } from "./Update";
import { Spinner } from "./Spinner";

export type Say = (text: string, kind?: "error" | "info") => void;
type Save = (change: Partial<Settings>) => void;

// ------------------------------------------------------------------ 游戏与地址
export function GamePage({ settings, row, locked, onSettings, onToast }: { settings: Settings; row?: ServiceRow; locked: boolean; onSettings: (s: Settings) => void; onToast: Say }) {
  const [path, setPath] = useState(settings.game);
  const [found, setFound] = useState<{ path: string; from: "steam" | "local" }[] | null>(null);
  const [busy, setBusy] = useState("");
  const act = async (name: string, f: () => Promise<void>) => {
    setBusy(name);
    try {
      await f();
    } catch (e) {
      onToast(String(e));
    } finally {
      setBusy("");
    }
  };
  const keep = (p: string, text = "客户端位置已保存") =>
    act("set", async () => {
      const s = await api.setGame(p.trim().replace(/^"|"$/g, ""));
      onSettings(s);
      setPath(s.game);
      onToast(text, "info");
    });
  const scan = () =>
    act("scan", async () => {
      onToast("正在查找雀魂，Steam 里没有的话会找一遍各个硬盘，最多 40 秒", "info");
      const list = await api.scanGame();
      setFound(list);
      if (list.length === 1) {
        onSettings(await api.setGame(list[0].path));
        setPath(list[0].path);
        onToast("找到客户端，位置已保存", "info");
      } else if (!list.length) onToast("这台电脑上没有找到雀魂客户端，可以手动选择，或者改用网页版");
    });
  const pick = () =>
    act("pick", async () => {
      const s = await api.pickGame();
      if (!s) return;
      onSettings(s);
      setPath(s.game);
      onToast("客户端位置已保存", "info");
    });

  const selected = settings.web ? SERVERS.find(item => item.site === settings.site) : undefined;
  const chooseServer = (server: Server | null) => {
    if (locked || busy) return;
    void act("server", async () => {
      const previous = SERVERS.find(item => item.site === settings.site);
      const updated = await api.save(server ? { web: true, site: server.site } : previous ? { web: false } : { web: false, site: SERVERS[0].site });
      onSettings(updated);
      onToast(`已保存。下次启动使用${server?.name ?? "本机客户端"}`, "info");
    });
  };

  return (
    <div className="flex flex-col gap-5 pb-6" data-testid="game-page">
      <PageHead path="game" cmd={settings.web ? "mode=web" : "mode=client"} title="游戏与地址"
        note="选择账号所在区服。切换入口会保留本机游戏路径，不会迁移账号或修改 Steam 文件。" />
      <Panel title="默认启动入口" note={locked ? "启动中，完成后可以切换" : busy === "server" ? "正在保存…" : "下次启动生效"}>
        <ServerPicker withClient value={settings.web ? settings.site : "client"} disabled={!!busy || locked} onSelect={chooseServer} />
        <p className="mt-3 text-sm leading-6 text-ink-2">
          {settings.web ? "软件启动游戏时会使用所选网页版。也可以单独用默认浏览器打开官网。" :
            "本机客户端连接哪个服务器取决于发行版本。Steam 国际中文服用户使用日服账号时，请选「日服」。"}
        </p>
        {!settings.launch_game && <p className="mt-2 text-xs text-ink-3">自动打开游戏已关闭。选服不会更改此设置。</p>}
      </Panel>
      {settings.web ? (
        <Panel title={selected ? `${selected.name}网页版` : "请重新选择服务器"}>
          {selected ? (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <span className="selectable break-all font-mono text-sm text-ink-2">{selected.site}</span>
              <OfficialLinks single={selected} />
            </div>
          ) : <p className="text-sm text-amber-200">已保存的地址不在官方入口列表中。</p>}
        </Panel>
      ) : (
        <Panel title="客户端位置" note={row?.status === "error" ? <span className="text-red-300">{row.message}</span> : settings.game ? "已保存" : "还没设置"}>
          <form
            className="flex flex-wrap gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (path.trim()) void keep(path);
            }}
          >
            <input
              value={path}
              onChange={(e) => setPath(e.target.value)}
              placeholder="请选择 Jantama_MahjongSoul.exe"
              aria-label="客户端位置"
              spellCheck={false}
              className="field min-w-64 flex-1 font-mono !text-[13px]"
            />
            <button type="submit" className={`${btn.base} ${btn.secondary}`} disabled={!!busy || !path.trim() || path === settings.game}>
              {busy === "set" ? <Spinner /> : <IconCheck className="size-3.5" />}
              保存
            </button>
          </form>
          <div className="mt-3 flex flex-wrap gap-2">
            <button className={`${btn.base} ${btn.primary}`} disabled={!!busy} onClick={scan}>
              {busy === "scan" ? <Spinner /> : <IconRefresh />}
              自动查找
            </button>
            <button className={`${btn.base} ${btn.secondary}`} disabled={!!busy} onClick={pick}>
              {busy === "pick" ? <Spinner /> : <IconFolder />}
              手动选择…
            </button>
            {settings.game && (
              <button className={`${btn.base} ${btn.ghost}`} onClick={() => api.open(settings.game).catch((e) => onToast(String(e)))}>
                打开所在文件夹
              </button>
            )}
          </div>
          {found && found.length > 1 && (
            <ul className="mt-4 grid gap-1.5">
              {found.map((f) => (
                <li key={f.path} className="flex items-center gap-3 rounded-xl bg-inset/70 px-3 py-2 ring-1 ring-line-soft">
                  <span className="shrink-0 rounded bg-raised px-1.5 text-[11px] text-ink-3">{f.from === "steam" ? "Steam" : "本机"}</span>
                  <span className="min-w-0 flex-1 truncate font-mono text-[12.5px] text-ink-2" title={f.path}>
                    {f.path}
                  </span>
                  <button className={`${btn.base} ${btn.secondary} !px-2.5 !py-1 !text-xs`} disabled={!!busy || f.path === settings.game} onClick={() => keep(f.path)}>
                    {f.path === settings.game ? "使用中" : "用这个"}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ 运行环境
export function EnvPage({ onSync, runtime, settings, locked, onRuntime, onSave, onCert, onModels, onGame, onToast }: {
  runtime: RuntimeState;
  settings: Settings;
  trusted?: boolean;
  locked: boolean;
  onSync: () => void;
  onRuntime: (r: RuntimeState) => void;
  onSave: Save;
  /** 装证书要先让用户看过说明 */
  onCert: () => void;
  onModels: () => void;
  onGame: () => void;
  onToast: Say;
}) {
  const [busy, setBusy] = useState("");
  const good = runtime.parts.filter((p) => p.state === "ok").length;
  const all = !runtime.python_diagnosis && good === runtime.parts.length;
  const run = async (op: "check" | "fix" | "all" | "stop" | "uncert", done?: string) => {
    setBusy(op);
    try {
      const next = await api.environment(op);
      onRuntime(next);
      // P1-02: 始终使用本次接口返回结果生成提示，避免旧状态反串
      if (op === "check") {
        // A second interpreter or a different set of missing pins can have the
        // same component badges. Refresh the detailed scan in that case too.
        if (next.parts.every((p, i) => p.state === runtime.parts[i]?.state)) await api.envCenterScan(false);
        const failed = next.parts.filter((p) => p.state !== "ok");
        if (next.python_diagnosis) onToast(next.python_diagnosis.message, "error");
        else if (failed.length) onToast(`未通过检测的组件有${failed.map((p) => p.name).join("、")}，请查看下方状态`, "error");
        else onToast("本次检查全部基础组件正常", "info");
      } else if ((op === "fix" || op === "all") && next.parts.some((p) => p.state !== "ok")) {
        onToast("仍有组件未通过检测，请查看下方状态并重新检查", "error");
      } else if (done) {
        onToast(done, "info");
      }
    } catch (e) {
      onToast(String(e));
      api.snapshot().then((s) => onRuntime(s.runtime), () => {});
    } finally {
      setBusy("");
    }
  };
  const tables = async () => {
    setBusy("tables");
    try {
      const r = await api.updateTables();
      onToast(`皮肤数据已更新到 ${r.version}：${r.characters} 名角色，${r.skins} 套皮肤`, "info");
    } catch (e) {
      onToast(String(e));
    } finally {
      setBusy("");
    }
  };
  const off = locked || runtime.running || !!busy;
  const pct = runtime.total ? Math.min(100, (runtime.done / runtime.total) * 100) : 0;

  return (
    <div className="flex flex-col gap-5 pb-6" data-testid="env-page">
      <PageHead path="env" cmd={`check ${good}/${runtime.parts.length}`} title="环境管理中心" note="自动检测已有的 Python 3.12 x64 和依赖。若缺少组件，可选择安装到本程序的独立目录，不会更改系统 Python。">
        {runtime.running ? (
          <button className={`${btn.base} ${btn.secondary}`} onClick={() => api.environment("stop").catch(() => {})}>
            取消下载
          </button>
        ) : (
          <>
            <button className={`${btn.base} ${btn.secondary}`} disabled={off} onClick={() => run("check")}>
              {busy === "check" ? <Spinner /> : <IconRefresh />}
              快速检查
            </button>
            <button className={`${btn.base} ${btn.primary}`} disabled={off || all} onClick={() => run("fix", "环境已装好")}>
              {all ? "基础组件正常" : good ? "一键修复并复检" : `一键安装（约 ${formatSize(runtime.size)}）`}
            </button>
          </>
        )}
      </PageHead>

      <EnvCenter
        runtime={runtime}
        locked={locked || !!busy}
        onCert={onCert}
        onModels={onModels}
        onGame={onGame}
        onSync={onSync}
        onToast={onToast}
      />

      {runtime.running && (
        <div className="card-edge rounded-2xl px-5 py-4" role="status">
          <div className="flex items-baseline gap-3 text-sm">
            <span className="text-ink">{runtime.parts.find((p) => p.state === "working")?.detail || "准备中…"}</span>
            <span className="ml-auto font-mono text-xs text-ink-3">
              {formatSize(runtime.done)} / {formatSize(runtime.total)}
            </span>
          </div>
          <div className="mt-2.5 h-2 overflow-hidden rounded-full bg-inset">
            <div className="h-full rounded-full bg-accent transition-[width] duration-300" style={{ width: `${pct}%` }} />
          </div>
        </div>
      )}
      {!runtime.running && runtime.error && <p className="rounded-2xl border-l-2 border-red-400 bg-red-400/8 px-5 py-3 text-sm leading-6 text-red-200 selectable">{runtime.error}</p>}

      <RecoverPanel locked={off} onToast={onToast} onDone={() => void run("check")} />

      <div className="grid gap-5 lg:grid-cols-2">
        <PlacePanel runtime={runtime} locked={off} onToast={onToast} />
        <Panel title="下载来源" note={`现在用：${runtime.source}`}>
          <Seg
            label="下载来源"
            value={settings.mirror}
            onChange={(mirror) => onSave({ mirror })}
            disabled={runtime.running}
            items={[["auto", "自动"], ["cn", "国内镜像"], ["official", "官方源"]]}
          />
          <p className="mt-3 text-xs leading-5 text-ink-4">下载慢或失败时换一个来源再试。两边的文件都会核对校验值，内容一样。</p>
        </Panel>
        <Panel title="其他">
          <div className="flex flex-wrap gap-2">
            <button className={`${btn.base} ${btn.secondary}`} disabled={off || !all} onClick={tables} title="雀魂更新后出了新角色或新皮肤时用">
              {busy === "tables" && <Spinner />}
              更新皮肤数据
            </button>
            <button className={`${btn.base} ${btn.ghost}`} disabled={off} onClick={() => run("all", "环境已重新安装")}>
              全部重新安装
            </button>
          </div>
          <p className="mt-3 text-xs leading-5 text-ink-4">重新安装不会删除设置和牌谱。</p>
        </Panel>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ 皮肤控制
export function SkinPage({ settings, relay, onSave, onStart }: { settings: Settings; relay?: ServiceRow; onSave: Save; onStart: () => void }) {
  const on = relay?.status === "running";
  return (
    <div className="flex flex-col gap-5 pb-6" data-testid="skin-page">
      <PageHead path="skin" cmd={on ? "relay=on" : "relay=off"} title="皮肤控制" note="只改这台电脑上看到的外观，别人看到的不变。皮肤中继开着时才有效，改完从下一局开始生效。">
        {on ? (
          <span className="rounded-full bg-emerald-400/12 px-3 py-1 text-sm text-emerald-300 ring-1 ring-emerald-400/30">皮肤中继运行中</span>
        ) : (
          <button className={`${btn.base} ${btn.primary}`} onClick={onStart}>
            启动皮肤中继
          </button>
        )}
      </PageHead>
      <div className="grid gap-5 lg:grid-cols-2">
        <Panel title="角色显示">
          <Toggle label="不看男性角色" hint="角色和皮肤列表里不出现男性角色，随机换装也不会抽到" checked={settings.hide_male} onChange={(v) => onSave({ hide_male: v, ...(v && { hide_female: false }) })} />
          <Toggle label="不看女性角色" hint="角色和皮肤列表里不出现女性角色，随机换装也不会抽到" checked={settings.hide_female} onChange={(v) => onSave({ hide_female: v, ...(v && { hide_male: false }) })} />
          <p className="px-3 pt-1 text-xs leading-5 text-ink-4">正在用的主角色会一直保留。对手的角色不受影响。</p>
        </Panel>
        <Panel title="随机换装">
          <Toggle label="每局随机换皮肤" hint="每局开始时换一个角色和皮肤，从标了星的角色里抽" checked={settings.random_star_char || settings.random_all_char} onChange={(v) => onSave({ random_star_char: v, random_all_char: false })} />
          <Toggle label="从全部角色里抽" hint="没标星的角色也会抽到" disabled={!settings.random_star_char && !settings.random_all_char} checked={settings.random_all_char} onChange={(v) => onSave({ random_all_char: v, random_star_char: true })} />
        </Panel>
      </div>
      <p className="rounded-xl border-l-2 border-amber-400/70 bg-amber-400/8 px-4 py-2.5 text-[13px] leading-6 text-amber-100">雀魂的用户协议不允许第三方软件改动客户端内容，用了有被处理账号的可能，请自己判断。</p>
    </div>
  );
}

// ------------------------------------------------------------------ 启动与退出
export function StartPage({ onSteam, settings, version, qq, up, onSave, onLogout }: { onSteam:()=>void; settings: Settings; version: string; qq: string; up: ReturnType<typeof useUpdate>; onSave: Save; onLogout: () => void }) {
  return (
    <div className="flex flex-col gap-5 pb-6" data-testid="start-page">
      <PageHead path="settings" cmd={`exit=${settings.exit}`} title="启动与更新" />
      <SteamClients onSaved={onSteam} />
      <div className="grid items-start gap-5 lg:grid-cols-2">
        <Panel title="启动">
          <Toggle label="登录后自动全部启动" hint="打开软件登录成功，就按启动链路走一遍" checked={settings.auto_up} onChange={(auto_up) => onSave({ auto_up })} />
          <Toggle label="全部启动时打开雀魂" hint="关掉后只启动皮肤中继，游戏自己开" checked={settings.launch_game} onChange={(launch_game) => onSave({ launch_game })} />
          <Toggle label="收录已结束的四人牌谱" hint="开启皮肤中继后，在雀魂游戏里点开一份已结束的普通四人牌谱即可收录（三人麻将暂不支持）" checked={settings.collect_replays} onChange={(collect_replays) => onSave({ collect_replays })} />
          <Toggle label="放进开始菜单" hint="按 Windows 键输入「麻将科技」或 MahjongTech 就能找到" checked={settings.start_menu} onChange={(start_menu) => onSave({ start_menu })} />
        </Panel>
        <Panel title="中继开着时关窗口">
          <Choice
            name="exit"
            value={settings.exit}
            onChange={(exit) => onSave({ exit })}
            options={[
              ["ask", "每次问我"],
              ["quit", "停止中继并退出"],
              ["minimize", "最小化，中继继续开着"],
            ]}
          />
        </Panel>
        <UpdatePanel auto={settings.auto_update} onAuto={(auto_update) => onSave({ auto_update })} up={up} />
        <Panel title="连接线路（国内 / 海外自动切换）">
          <Choice
            name="route"
            value={settings.route}
            onChange={(route) => onSave({ route })}
            options={[
              ["auto", "自动择优（推荐）", "自动区分国内与海外，多路并发择优连接，任一线路故障自动切换"],
              ["cn_a", "国内直连（方案一）", "免梯直连国内加速节点（jsdmirror / Gcore CDN），失败自动切备用"],
              ["cn_b", "通用加速（备用方案二）", "独立实时加速通道（gh-proxy / testingcf / fastly），与方案一完全隔离"],
              ["overseas", "海外主线（实时直连）", "直连海外主服务器，适合海外网络或已开启系统代理的用户"],
            ]}
          />
        </Panel>
        <Panel title="账号">
          <div className="flex items-center gap-3 text-sm text-ink-2">
            <Avatar qq={qq} big className="size-12 ring-2 ring-line" />
            <span>
              <span className="block font-mono text-base text-ink selectable">{qq}</span>
              <span className="text-xs text-ink-4">QQ 登录</span>
            </span>
            <button className={`${btn.base} ${btn.secondary} ml-auto`} onClick={onLogout}>
              退出登录
            </button>
          </div>
          <p className="mt-3 text-xs text-ink-4">麻将科技 {version}</p>
        </Panel>
      </div>
    </div>
  );
}
