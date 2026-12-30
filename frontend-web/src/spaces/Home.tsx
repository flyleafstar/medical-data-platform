import { useEffect, useLayoutEffect, useState, type FormEvent } from "react";
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import type { WorkspaceProps } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { count } from "../types/batches";
import { Frame } from "./Frame";
import { Dashboard } from "./Dashboard";
import { ScopeEditor, empty } from "./Scope";
import { tabs, navigation, canOpen, canCreate, homeTab } from "./navigation";
import { auth, duties, overview, path, projectSteps, type Entry, type Home, type Schema, type Step } from "./model";

function NewProject({schema}:{schema:Schema}){
  const navigate=useNavigate();
  const [scope,set]=useState(empty);
  const [error,warn]=useState("");
  const [busy,wait]=useState(false);
  const selected=Object.values(scope.fields).flat().length;
  async function create(e:FormEvent<HTMLFormElement>){
    e.preventDefault();
    if(busy||!selected)return;
    wait(true);warn("");
    const form=Object.fromEntries(new FormData(e.currentTarget));
    try {
      const result=await api.projects<{tenantId:string}>("",{...form,scope});
      navigate(path(result.tenantId,"manage"),{replace:true});
    }catch(err){warn(errorMessage(err));wait(false);}
  }
  return <form className="sp-box sp-stack" onSubmit={create}>
    <h2>项目申请</h2>
    <div className="sp-grid">
      <label className="sp-wide">项目名称<input name="title" required maxLength={80} placeholder="例如，住院患者检验随访研究"/></label>
      <label>项目截止日<input name="due" type="date"/></label>
    </div>
    <label>研究目的<textarea name="goal" required maxLength={500} placeholder="说明研究对象和拟解决的问题"/></label>
    <ScopeEditor value={scope} onChange={set} schema={schema}/>
    <div className="sp-between sp-divider"><span>已选 {selected} 个字段 · 立项后添加审核人，范围获批后独立接入。</span>
      <button className="btn btn-primary" disabled={!selected||busy}>创建独立项目</button></div>
    {error&&<div role="alert">{error}</div>}
  </form>;
}

function next(w:Entry):[Step,string] {
  if(w.projectStatus!=="ACTIVE")return ["manage",auth[w.projectStatus]];
  if(w.authorization!=="APPROVED")return ["manage",auth[w.authorization]];
  if(!w.available)return ["manage","已到期或来源失效"];
  if(w.projectDuty==="READ")return ["versions","查看已发布版本"];
  if(w.intakeReviews)return ["govern",w.intakeReviews+" 张异常单待审"];
  if(w.associationReviews)return ["fusion",w.associationReviews+" 份独立资料归属待审"];
  if(w.pixelReviews)return ["govern",w.pixelReviews+" 个影像副本待审"];
  if(w.mappingReviews)return ["govern",w.mappingReviews+" 条映射待审"];
  if(w.qualityReviews)return ["govern",w.qualityReviews+" 条质控规则待审"];
  if(w.exportReviews)return ["delivery","导出待审"];
  if(w.projectDuty==="RESEARCH")return ["extract","科研取数"];
  if(w.jobState==="SUBMITTED")return ["fusion","统一复核"];
  if(w.projectDuty==="REVIEW"&&w.draftCount)return ["versions","版本待审"];
  if(!w.job&&w.projectDuty==="REVIEW")return ["govern","查看治理进度"];
  if(!w.job)return ["intake",w.batchCount?"选择治理范围":"待接入"];
  if(w.jobState!=="APPROVED")return w.jobPhase==="FUSION"?["fusion","待融合"]:["govern",w.jobState==="RETURNED"?"退回处理":"待治理"];
  if(!w.projectStudy&&!w.oncologyStudy)return ["fusion","查看融合成果"];
  if(w.publishedCount||w.draftCount)return ["versions","查看版本"];
  return w.projectDuty==="OWNER"?["extract","待取数"]:["fusion","已复核"];
}

export default function ProjectHome({onNavigation,pending,viewerAlias,...props}:WorkspaceProps & {viewerAlias:boolean}){
  const [data,load]=useState<Home>();
  const [lost,deny]=useState<{tid:string;message:string}>();
  const [error,warn]=useState("");
  const [query,search]=useState("");
  const [params]=useSearchParams();
  const {state}=useLocation();
  const navigate=useNavigate();
  const role=props.session.user.role;
  const editor=canCreate(role);
  useEffect(()=>{
    api.reset();
    api.projects<Home>("home").then(load).catch(e=>{if(e.name!=="AbortError")warn(errorMessage(e));});
    return ()=>api.reset();
  },[lost]);
  const all=data?.workspaces.filter(w=>w.tenantId!==lost?.tid)||[];
  const projects=all.filter(w=>w.projectId);
  const tasks=projects.filter(w=>w.myTaskCount||w.reviewCount||w.authorization==="RETURNED"&&w.projectDuty==="OWNER");
  const first=role==="REVIEWER"||projects.some(w=>w.projectDuty==="GOVERN")&&!projects.some(w=>w.projectDuty==="RESEARCH")?"tasks":"projects";
  const requested=params.get("tab")||"overview";
  const tab=homeTab(requested,role,first);
  const home=["overview","browse"].includes(tab);
  const remember="lingshu.source."+props.session.user.id;
  const usable=(w:Entry)=>canOpen(w,role);
  const live=all.filter(usable);
  const target=params.get("tenantId");
  let previous="";
  try {previous=sessionStorage.getItem(remember)||"";}catch {/* 可禁用浏览器存储 */}
  const active=target?all.find(w=>w.tenantId===target):lost?undefined:live.find(w=>w.tenantId===previous)||
    live.find(w=>w.projectId&&(w.batchCount||w.publishedCount))||live.find(w=>!w.isSample&&w.caseCount)||live[0]||all[0];
  const tid=active?.tenantId||"";
  useLayoutEffect(()=>{
    if(!data)return;
    const clear=(event:Event)=>{
      load(undefined);
      deny({tid,message:(event as CustomEvent<string>).detail||"科研库权限已变更，请重新选择。"});
      try {sessionStorage.removeItem(remember);}catch {/* 可禁用浏览器存储 */}
      navigate(overview("",tab),{replace:true});
    };
    window.addEventListener("research-access-lost",clear);
    return ()=>window.removeEventListener("research-access-lost",clear);
  },[data,tid,remember,tab,navigate]);
  useLayoutEffect(()=>{
    if(data||error)onNavigation({source:active,first});
  },[data,error,active,first,onNavigation]);
  useEffect(()=>{
    if(home&&tid)try {sessionStorage.setItem(remember,tid);}catch {/* 仅保留地址中的选择 */}
  },[home,remember,tid]);
  if(!data&&!error)return pending;
  if(viewerAlias&&active){
    const to=active.projectId?path(tid,params.get("step")==="delivery"?"delivery":"versions"):
      (active.oncologyStudy?"/oncology":"/search")+"?tenantId="+encodeURIComponent(tid);
    return <Navigate replace to={to}/>;
  }
  if(tab==="browse"&&active?.projectId&&!projectSteps(active).includes("govern"))return <Navigate replace to={overview(tid)}/>;
  if(requested==="images"){
    const p=new URLSearchParams(params);
    const datasetId=p.get("datasetId")||(state?.tenantId===target&&state.datasetId);
    const slides=p.get("kind")==="slides"||(!p.has("kind")&&!active?.imaging?.series&&active?.imaging?.slides);
    p.set("view",active?.oncologyStudy==="msk"?"assessed":slides&&!active?.oncologyStudy?"slides":"series");
    if(datasetId){
      p.delete("tab");p.set("datasetId",datasetId);
      return <Navigate replace to={(active?.oncologyStudy?"/oncology?":"/datasets?")+p}/>;
    }
    p.set("tab","browse");
    return <Navigate replace to={"/?"+p}/>;
  }
  const title=tab==="browse"?"数据浏览":home?"数据总览":tabs[tab];
  const frame={...props,source:active,title:active?.projectId?active.hospitalName:title};
  const menu=Object.values(navigation({source:active},role,"",params).groups).flat()
    .map(([name,to]):[string,string]=>[name==="质量校验"?"数据治理":name,to]);
  const history=tab==="history";
  const list=history?all.filter(w=>!w.projectId):tab==="tasks"?tasks:projects;
  const shown=list.filter(w=>[w.hospitalName,w.ownerName,w.tenantCode].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  const notice=error||(!active&&lost?.message);
  if(home)return <Frame {...frame}>
    <div className="sp-between dash-title"><h1>{title}</h1>
      {data&&<label>当前数据
        <select aria-label="切换项目或科研库" value={tid} onChange={e=>navigate(overview(e.target.value,tab))}>
          {!active&&<option value="">请选择可用数据</option>}
          {["我的项目","历史科研库","示例库"].map((name,i)=><optgroup label={name} key={name}>
            {all.filter(w=>i===0?w.projectId:!w.projectId&&!!w.isSample===(i===2)).map(w=>
              <option value={w.tenantId} key={w.tenantId} disabled={w.sourceUnavailable}>{w.hospitalName}{!usable(w)?" · 暂不可用":""}</option>)}
          </optgroup>)}
        </select></label>}
    </div>
    {notice?<div role="alert">{notice} <button onClick={()=>location.reload()}>重试</button></div>:
      active&&usable(active)?
      <Dashboard key={tid} staff={role!=="VIEWER"} entry={active} menu={menu} next={next} browse={tab==="browse"}/>:
      <section className="sp-box sp-stack"><h2>{active?.hospitalName||"请选择有权限的项目或科研库"}</h2>
        <p>{active?.sourceUnavailable?"来源批次已失效，请联系负责人。":active?.projectId?"项目尚未获批、已暂停或到期。":"当前没有可查看的数据，请切换来源。"}</p>
        <Link to={active?.projectId?path(tid,"manage"):overview(target||tid,"projects")}>查看我的项目 →</Link>
      </section>}
  </Frame>;
  return <Frame {...frame}>
    <div className="sp-between">
      <div><h1>{tabs[tab]}</h1><p>{history?"原有数据、发布状态和导出凭据在原库保留。":
        tab==="new"?"每个项目有独立成员、接入批次和数据集版本。":
        `${projects.length} 个项目 · ${tasks.length} 个项目有待办`}</p></div>
      {editor&&tab!=="new"&&<Link to={overview(tid,"new")} className="btn btn-primary">＋ 新建项目</Link>}
    </div>
    {error?<div role="alert">{error} <button className="btn" onClick={()=>location.reload()}>重试</button></div>:
    data&&tab==="new"?<NewProject schema={data.schema}/>:
    <section className="sp-box">
      <div className="sp-between"><strong>{history?"历史科研库":tab==="tasks"?"待我处理":"项目列表"} · {shown.length}</strong>
        <input type="search" aria-label="搜索列表" placeholder="名称、负责人或编号" value={query} onChange={e=>search(e.target.value)}/></div>
      {shown.map(w=>{
        const [step,label]=next(w);
        const legacy=role==="VIEWER"?(w.oncologyStudy?"oncology":"search"):"projects";
        const panel=step==="govern"&&w.intakeReviews?"review":step==="fusion"&&w.associationReviews?"independent":"";
        const url=history?"/"+legacy+"?tenantId="+encodeURIComponent(w.tenantId):panel?path(w.tenantId,step,{panel}):
          step==="fusion"&&w.jobState==="APPROVED"&&!w.oncologyStudy&&!w.projectStudy?overview(w.tenantId,"browse")+"&stage=fusion":
          step==="govern"&&w.mappingReviews&&!w.pixelReviews?"/governance?"+new URLSearchParams({tenantId:w.tenantId,pending:"1"}):path(w.tenantId,step);
        return <div className="sp-list-row" key={w.tenantId}>
          <div><Link className="sp-name" to={history?url:path(w.tenantId,w.projectDuty==="READ"?"versions":"manage")}>{w.hospitalName}</Link>
            {usable(w)&&<Link className="dash-open" to={overview(w.tenantId)}>看数据 →</Link>}
            <p>{w.tenantCode}　{history?w.isSample?"示例库":"历史库":duties[w.projectDuty]}{w.due?" · 截至 "+w.due:""}</p></div>
          <div>{history?count(w.caseCount)+(w.oncologyStudy?" 人":" 次事件"):w.projectDuty==="READ"||w.projectDuty==="RESEARCH"?
            count(w.publishedCount)+" 个发布版":count(w.batchCount)+" 个接入批次"}
            <p>{history?count(w.datasetCount)+" 个数据集":w.reviewCount? w.reviewCount+" 项待审核":w.ownerName||"独立项目"}</p></div>
          {w.sourceUnavailable?<span>来源已失效</span>:<Link className="btn" to={url}>{history?"打开原库":label} →</Link>}
        </div>;
      })}
      {!shown.length&&<div className="sp-empty">{query?"没有符合条件的结果":tab==="tasks"?"暂无待办":
        history?"没有历史库":"你还未加入独立项目"} {!history&&<Link to={overview(tid,"history")}>查看历史科研库</Link>}</div>}
    </section>}
  </Frame>;
}
