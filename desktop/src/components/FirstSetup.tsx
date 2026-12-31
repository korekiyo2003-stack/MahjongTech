import { useEffect, useState } from "react";
import { api, on } from "../api";
import { btn, formatSize } from "../ui";
import type { EnvCenterScan, RuntimeState } from "../types";
import { Modal } from "./Parts";
import { Spinner } from "./Spinner";

const labels = {system:"系统和存储", webview2:"界面运行库", python:"Python 运行环境", relay:"中继与牌谱收录", review:"牌谱复盘", hud:"悬浮窗"};
export function FirstSetup({onClose}:{onClose:()=>void}) {
  const [scan,setScan] = useState<EnvCenterScan|null>(null);
  const [phase,setPhase] = useState<"scan"|"install"|"idle">("scan");
  const [progress,setProgress] = useState<RuntimeState|null>(null);
  const [error,setError] = useState("");
  const [cancelling,setCancelling] = useState(false);
  const running = phase === "install";
  const rows = Object.entries(labels).map(([id,label])=>({id,label,item:scan?.items.find(x=>x.id===id)}));
  const ready = scan && !scan.summary.python_diagnosis && rows.every(r=>r.item?.status==="ok");
  const blocked = rows.some(r=>["system","webview2"].includes(r.id) && r.item?.status==="error");
  useEffect(()=>on<RuntimeState>("runtime", setProgress),[]);
  useEffect(()=>{
    if(phase==="idle") return;
    let active=true;
    const task = window.setTimeout(()=>{
      const action=phase==="scan" ? api.envCenterScan(true) : api.envCenterAction("first_setup");
      action.then(r=>{ if(active) setScan(r); },e=>{ if(active) setError(String(e)); })
        .finally(()=>{if(active){setPhase("idle");setCancelling(false);setProgress(null);}});
    },0);
    return ()=>{active=false;window.clearTimeout(task);};
  },[phase]);
  const cancel=()=>{
    setCancelling(true);
    void api.envCenterAction("cancel_setup").catch(e=>{setError(String(e));setCancelling(false);});
  };
  const percent=progress && progress.total>0 ? Math.max(0,Math.min(100,Math.floor(100*progress.done/progress.total))) : 0;
  return <Modal title="首次使用" onClose={running ? undefined : onClose}>
    <div className="overflow-y-auto p-6 text-left" data-testid="first-setup-panel">
      <h2 className="text-lg font-semibold text-ink">准备运行环境</h2>
      <p className="mt-1 text-sm leading-6 text-ink-2">优先使用电脑里已有的组件。缺少时单独安装，不会替换系统 Python。</p>
      <ul className="my-4 divide-y divide-line-soft rounded-xl bg-inset/70 px-4">
        {rows.map(({id,label,item})=><li key={id} className="py-2 text-sm">
          <div className="flex items-center justify-between gap-3">
            <span className="text-ink">{label}</span>
            <span className={item?.status==="ok"?"text-emerald-400":"text-ink-2"}>
              {phase==="scan" ? "检测中" : item?.status==="ok" ? "✓ 通过" : running ? "准备中" : item?.status==="error" ? "× 需处理" : "待检查"}
            </span>
          </div>
          {phase==="idle" && item?.status==="error" && (id==="system" || id==="webview2" || id==="python" || !item.blocked_by) &&
            <p className="selectable mt-1 max-h-20 overflow-auto break-words text-xs leading-5 text-ink-3">{item.detail}</p>}
        </li>)}
      </ul>
      <div aria-live="polite" className="text-sm leading-6 text-ink-2">
        {error ? <p role="alert" className="selectable break-words text-rose-400">{error}</p> :
          phase==="scan" ? "正在检测组件，请稍候…" :
          running ? <div>{cancelling?"正在取消…":percent===100?"正在解压并验证组件，请保持窗口打开…":progress?.total?"正在下载组件 · "+percent+"%":"正在核对本地文件…"}
           <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-inset"><div className="h-full bg-accent transition-all" style={{width:percent+"%"}} /></div></div> :
          ready ? <p data-testid="setup-ready">基础组件已就绪。用已获准的 QQ 号登录后，按提示选择客户端。脚本、证书和模型将在登录后检查。</p> :
          blocked ? "请先处理上方的系统问题，再重新检测。" :
          <p>预计下载 {formatSize(scan?.summary.download_bytes??0)}，预留 {formatSize(scan?.summary.install_bytes??0)} 磁盘空间。中断后可重新进入这里继续。</p>}
      </div>
      <div className="mt-5 flex justify-end gap-2">
        {running ? <button disabled={cancelling||!progress?.running} className={btn.base+" "+btn.secondary} onClick={cancel}>取消安装</button> :
          !ready && <button className={btn.base+" "+btn.ghost} onClick={onClose}>稍后再说</button>}
        <button autoFocus data-testid="setup-primary" className={btn.base+" "+btn.primary} disabled={phase!=="idle"}
          onClick={()=>{if(ready && !error) return onClose();setError("");setPhase(blocked||error||!scan?"scan":"install");}}>
          {phase!=="idle" && <Spinner/>}
          {phase==="scan"?"正在检测":running?"安装中":blocked||error||!scan?"重新检测":ready?"返回登录":"安装缺失组件"}
        </button>
      </div>
    </div>
  </Modal>;
}
