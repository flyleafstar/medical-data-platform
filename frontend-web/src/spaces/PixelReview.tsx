import { useEffect, useState, type PointerEvent } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { useFlow } from "./Flow";

type Job={jobId:string; status:string; comment?:string; revokeReason?:string; created:string};
type Series=Job&{seriesId:string; batch:string; modality:string; frames:number; scanned:number[]; seen:number[];
  mine:boolean; flagged:number[]; history:Job[]};
type Box=[number,number,number,number];
type ImagePair={frame:number; large:boolean; original:string; clean:string; stamp:string; reason:string;
  size:[number,number]; auto:Box[]; manual:Box[]; skip:number[]};
const names:Record<string,string>={NEW:"未处理",OPEN:"处理中",PENDING:"待独立复核",APPROVED:"副本已复核",RETURNED:"已退回",REVOKED:"已撤销"};
const prefix="data:image/png;base64,";

function Compare({data,edit,save,dirty}:{data:ImagePair;edit:boolean;save:(v:object)=>void;dirty:(v:boolean)=>void}){
  const [manual,set]=useState(data.manual),[skip,omit]=useState(data.skip),[reason,note]=useState(data.reason);
  const [point,start]=useState<number[]>(),[draft,draw]=useState<Box>(),[zoom,enlarge]=useState(false);
  const [w,h]=data.size;
  const boxes=[...data.auto.filter((_,i)=>!skip.includes(i)),...manual];
  const large=boxes.some(([, ,a,b])=>a*8>w&&b*8>h)||boxes.reduce((sum,[, ,a,b])=>sum+a*b,0)>.08*w*h;
  const explain=large||skip.length>0;
  const changed=JSON.stringify([manual,skip,reason])!==JSON.stringify([data.manual,data.skip,data.reason]);
  useEffect(()=>dirty(changed),[changed,dirty]);
  function xy(e:PointerEvent<SVGSVGElement>){
    const rect=e.currentTarget.getBoundingClientRect();
    return [Math.max(0,Math.min(w,Math.round((e.clientX-rect.left)*w/rect.width))),
            Math.max(0,Math.min(h,Math.round((e.clientY-rect.top)*h/rect.height)))];
  }
  function box(e:PointerEvent<SVGSVGElement>):Box|undefined{
    if(!point)return;
    const [x,y]=xy(e),[a,b]=point;
    return [Math.min(x,a),Math.min(y,b),Math.abs(x-a),Math.abs(y-b)];
  }
  const cancel=()=>{start(undefined);draw(undefined);};
  return <>
    <div className="sp-between">
      <span>检测 {data.auto.length} 框 · 手工 {manual.length} 框 · 标为误检 {skip.length} 框</span>
      <button className="btn btn-sm" onClick={()=>enlarge(!zoom)}>{zoom?"并排对照":"放大核对"}</button>
    </div>
    <div className={"px-pair"+(zoom?" px-zoom":"")}>
      <div><p>原帧 · 仅限本项目核对</p>
        <svg viewBox={["0 0",w,h].join(" ")} role="img" aria-label="原帧与遮盖框" className={edit?"px-draw":""}
          onPointerDown={e=>{if(edit&&e.button===0){e.currentTarget.setPointerCapture(e.pointerId);start(xy(e));}}}
          onPointerMove={e=>{if(point)draw(box(e));}} onPointerCancel={cancel}
          onPointerUp={e=>{const b=box(e);if(b&&b[2]&&b[3])set([...manual,b]);cancel();}}>
          <image width={w} height={h} href={prefix+data.original}/>
          {[...data.auto,...manual,...(draft?[draft]:[])].map(([x,y,width,height],i)=>
            <g key={i} stroke={skip.includes(i)?"#ffa995":i<data.auto.length?"#57e3da":"#ffc66a"}>
              <rect {...{x,y,width,height}} strokeWidth={Math.max(1,w/530)} fill="none" strokeDasharray={skip.includes(i)?"6 5":undefined}/>
              {i<data.auto.length&&<text x={x} y={Math.max(w/34,y-5)} fill="white" fontSize={w/34}>{i+1}</text>}
            </g>)}
        </svg>
      </div>
      <div><p>脱敏副本 · {changed?"修正尚未保存":"当前结果"}</p><img src={prefix+data.clean} alt="已写入遮盖的研究用副本"/></div>
    </div>
    {edit?<div className="sp-stack">
      <div className="sp-row">
        <span>在原帧拖动补画遮盖框。</span>
        <button className="btn btn-sm" disabled={!manual.length} onClick={()=>set(manual.slice(0,-1))}>撤销一个手工框</button>
        <button className="btn btn-sm" disabled={!changed||explain&&reason.trim().length<4}
          onClick={()=>save({manual,skip,reason})}>保存并重建副本</button>
      </div>
      {!!data.auto.length&&<details><summary>核对误检框 · 取消遮盖须说明理由</summary>
        <div className="sp-row">{data.auto.map((_,i)=><label key={i} className="sp-check">
          <input type="checkbox" checked={skip.includes(i)} onChange={e=>omit(e.target.checked?[...skip,i]:skip.filter(k=>k!==i))}/>
          第 {i+1} 框误检</label>)}</div>
      </details>}
      {large&&<p className="sp-warn">遮盖范围较大，可能影响组织显示。请修正或核实后说明原因。</p>}
      {explain&&<label>遮盖复核说明<input maxLength={200} value={reason} onChange={e=>note(e.target.value)}/></label>}
    </div>:explain&&<p className="sp-warn">{large&&"存在大面积遮盖　"}{skip.length>0&&"未遮盖第 "+skip.map(x=>x+1).join("、")+" 框 · "}{data.reason}</p>}
  </>;
}

export function PixelReview(){
  const {s,board,run}=useFlow();
  const [list,load]=useState<Series[]>([]),[id,select]=useState(""),[error,warn]=useState("");
  const [pair,show]=useState<ImagePair>(),[changed,dirty]=useState(false),[comment,note]=useState("");
  const [n,page]=useState(1),[message,progress]=useState(""),[confirmed,confirm]=useState(false);
  const reviewer=s.duty==="REVIEW";
  useEffect(()=>{
    let live=true;
    api.data<{series:Series[]}>("pixels").then(({series})=>{
      if(live){load(series);warn("");}
    }).catch(e=>{if(live)warn(errorMessage(e));});
    return ()=>{live=false;};
  },[board]);
  if(error)return <div role="alert">影像清单加载失败　{error}</div>;
  const item=list.find(r=>r.seriesId===id)||list.find(r=>r.status==="PENDING"&&reviewer)||list[0];
  if(!item)return null;
  const {jobId,seriesId,status,frames,seen}=item;
  const edit=status==="OPEN"&&item.mine,review=status==="PENDING"&&reviewer;
  const approved=status==="APPROVED",canSee=edit||review||approved;
  const reset=(key:string)=>{select(key);show(undefined);page(1);confirm(false);note("");dirty(false);};
  const send=(op:"start"|"submit"|"review"|"revoke",decision?:string)=>run(async()=>{
    await api.data(`pixels/${op}`,{jobId,seriesId,confirmed,comment,decision});
    await reload();reset(seriesId);
  },"影像复核状态已更新");
  const reload=async()=>load((await api.data<{series:Series[]}>("pixels")).series);
  function open(frame:number,extra?:object){
    void run(async()=>{
      const image=await api.data<ImagePair>("pixels/frame",{jobId,frame,action:extra?"edit":"view",stamp:pair?.stamp,...extra});
      select(seriesId);show(image);page(frame);confirm(false);dirty(false);
      await reload();
    });
  }
  function scan(){
    void run(async()=>{
      try{
        for(let i=1;i<=frames;i++)if(!item.scanned.includes(i)){
          progress("本地扫描 "+i+" / "+frames);
          await api.data("pixels/frame",{jobId,frame:i,action:"scan"});
        }
      }finally{progress("");await reload();}
    });
  }
  return <section className="sp-box sp-stack">
    <div className="sp-between"><h2>影像像素脱敏</h2>
      <span>{list.filter(t=>t.status==="APPROVED").length} / {list.length} 序列已复核</span></div>
    <p>仅生成研究用 8 位 PNG，保留原片。自动检测可能漏掉文字或框住组织，请逐帧对照后再确认。</p>
    <label>检查序列<select value={seriesId} disabled={changed} onChange={e=>reset(e.target.value)}>
      {list.map((r,i)=><option key={r.seriesId} value={r.seriesId}>
        {i+1} · {r.batch} · {r.modality} · {r.frames} 帧 · {names[r.status]}</option>)}
    </select></label>
    {item.comment&&<p>复核意见　{item.comment}</p>}
    {item.revokeReason&&<p className="sp-warn">撤销原因　{item.revokeReason}</p>}
    {!reviewer&&["NEW","RETURNED","REVOKED"].includes(status)&&<div>
      <button className="btn btn-primary" onClick={()=>send("start")}>{status==="NEW"?"开始处理副本":"新建复核单"}</button></div>}
    {canSee&&<>
      <div className="sp-row"><span>已扫描 {item.scanned.length} 帧 · 检出候选 {item.flagged.length} 帧 · 本人已看 {seen.length} 帧</span>
        {edit&&item.scanned.length<frames&&<button className="btn btn-sm" onClick={scan}>扫描剩余帧</button>}
        {message&&<span role="status">{message}</span>}
      </div>
      <div className="sp-row">
        <button className="btn btn-sm" disabled={changed||n<=1} onClick={()=>open(n-1)}>上一帧</button>
        <label>定位帧<input type="number" min={1} max={frames} value={n} disabled={changed} onChange={e=>page(Number(e.target.value))}/></label>
        <span>共 {frames} 帧</span>
        <button className="btn btn-sm" disabled={changed||n<1||n>frames} onClick={()=>open(n)}>打开对照</button>
        <button className="btn btn-sm" disabled={changed||n>=frames} onClick={()=>open(n+1)}>下一帧</button>
        {seen.length<frames&&<button className="btn btn-sm" disabled={changed} onClick={()=>open(
          Array.from({length:frames},(_,i)=>i+1).find(i=>!seen.includes(i))!)}>首个未看帧</button>}
      </div>
      {pair&&<><strong>正在核对第 {pair.frame} 帧</strong><Compare key={pair.frame+pair.stamp} data={pair} edit={edit} dirty={dirty}
        save={opts=>open(pair.frame,opts)}/></>}
    </>}
    {(review||approved&&reviewer)&&<label>影像复核意见<input value={comment} maxLength={300} onChange={e=>note(e.target.value)}/></label>}
    {(edit||review)&&<div className="sp-row">
      <label className="sp-check"><input type="checkbox" disabled={changed||seen.length!==frames} checked={confirmed}
        onChange={e=>confirm(e.target.checked)}/>我已逐帧核对可识别文字与遮盖范围</label>
      <button className="btn btn-primary" disabled={changed||!confirmed||review&&comment.trim().length<2}
        onClick={()=>edit?send("submit"):send("review","APPROVE")}>{edit?"提交独立复核":"通过影像复核"}</button>
      {review&&<button className="btn" disabled={comment.trim().length<2} onClick={()=>send("review","RETURN")}>退回修正</button>}
    </div>}
    {approved&&reviewer&&<details><summary>撤销当前副本</summary>
      <p className="sp-warn">引用本副本的版本将暂停，未完成的授权将撤销。请填写上方意见。</p>
      <button className="btn" disabled={comment.trim().length<2} onClick={()=>send("revoke")}>确认撤销副本</button>
    </details>}
    {!!item.history.length&&<details><summary>以往复核单 · {item.history.length}</summary>
      {item.history.map(h=><p key={h.jobId}>{h.created} · {names[h.status]} · {h.revokeReason||h.comment}</p>)}</details>}
  </section>;
}
