import {useEffect,useState} from "react";
import {api} from "../api";

const clients=[["2717220","日服"],["1329410","国际中文服"],["2739990","国际服 · EN"]] as const;
export function SteamClients({compact=false,onSaved}:{compact?:boolean;onSaved?:()=>void}){
  const [rows,setRows]=useState<Awaited<ReturnType<typeof api.steamScan>>>([]);
  const [busy,setBusy]=useState(true);
  const [msg,setMsg]=useState("");
  async function refresh(){
    setBusy(true);
    try {
      const next=await api.steamScan();
      if(!Array.isArray(next)) throw new Error("Steam 检测未返回客户端列表，请重新扫描");
      setRows(next);setMsg("");
    }
    catch(e){setRows([]);setMsg(String(e))}
    finally{setBusy(false)}
  }
  useEffect(()=>{void refresh()},[]);
  async function useClient(id:string,installed:boolean){
    setBusy(true);setMsg("");
    try{
      const result=await api.steamUse(id,installed?"launch":"install");
      if(result.launch)onSaved?.();
      setMsg(result.launch?"已保存并请求 Steam 启动，请在游戏内确认登录区服。":"已请求 Steam 安装。由 Steam 确认地区与可用性，安装后点重新扫描。");
    }catch(e){setMsg(String(e))}
    finally{await refresh()}
  }
  return <section data-testid="steam-clients" className={compact?"space-y-2":"space-y-3 rounded-2xl border border-line bg-inset/60 p-5"}>
    <div className="flex items-center justify-between"><strong className="text-sm text-ink">Steam 客户端</strong>
      <button type="button" className="text-xs text-ink-2 hover:text-ink" disabled={busy} onClick={()=>{setMsg("");void refresh()}}>{busy?"处理中…":"重新扫描"}</button></div>
    <div className="grid grid-cols-3 gap-2">{clients.map(([id,name])=>{
      const item=rows.find(r=>r.id===id);
      return <button type="button" data-testid={"steam-"+id} title={item?.path||name} key={id} disabled={!item||busy}
        onClick={()=>void useClient(id,!!item?.path)}
        className={"rounded-xl border px-1 py-2 text-sm disabled:opacity-60 "+(item?.active?"border-accent bg-accent/15 text-ink":"border-line bg-inset/60 text-ink hover:bg-raised")}>
        <span className="block font-medium">{name}</span>
        <span className="block text-xs text-ink-2">{!item?"等待扫描":item.path?(item.active?"当前 · 启动":"切换并启动"):"去 Steam 安装"}</span>
      </button>
    })}</div>
    {!compact&&rows.filter(r=>r.path).map(r=><p key={r.id} className="selectable break-all text-xs text-ink-2">{clients.find(v=>v[0]===r.id)?.[1]} · {r.path}</p>)}
    <p className="text-xs leading-5 text-ink-2">国际中文服与大陆国服不同。切换前请先退出游戏。</p>
    {msg&&<p role="status" className="text-sm text-amber-200">{msg}</p>}
  </section>
}
