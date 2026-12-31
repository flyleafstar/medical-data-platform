import { useLayoutEffect, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { RecordBrowser } from "../components/RecordBrowser";
import { canInspect } from "../components/RecordEvidence";
import { hasStage, scopeLabel, type SearchStage } from "../components/searchStage";
import { usePlatform } from "../context/PlatformContext";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { overview } from "../spaces/model";
import { StageScope } from "../spaces/StageScope";
import { invalidStage, matchesStage, stageParams, withStage, type DataScope } from "../spaces/StagePicker";

function ScopedSearch({tenant,route}:{tenant:string;route:string}){
  const {closeEpisodeDrawer}=usePlatform();
  const [params]=useSearchParams();
  const [stage,setStage]=useState<SearchStage>();
  const [error,warn]=useState("");
  const [retry,refresh]=useState(0);
  useLayoutEffect(()=>{
    const request=new AbortController();
    const selection=stageParams(params);
    closeEpisodeDrawer();
    warn("");
    if(api.getTenantId()!==tenant){warn("项目已切换，请重新选择。");return;}
    api.data<{dataScope?:DataScope;version:number}>("dashboard",selection,request.signal).then(({dataScope:scope,version})=>{
      if(request.signal.aborted||api.getTenantId()!==tenant)return;
      if(!scope||!matchesStage(scope,selection))throw new Error("无法核对所选阶段、批次或版本，请重新选择。");
      if(!scope.available)throw new Error(scope.message||"所选阶段暂无可见结果。");
      if(!Number.isSafeInteger(version)||version<0)throw new Error("未能核对数据版本。");
      setStage({scope,version,tenant,route});
    }).catch(e=>{if(!request.signal.aborted)warn(errorMessage(e));});
    return ()=>{request.abort();closeEpisodeDrawer();};
  },[tenant,route,params,retry]);
  if(!stage)return error?<p className="sp-box" role="alert">{error} <button className="btn btn-sm" onClick={()=>refresh(n=>n+1)}>重试</button>
    {" "}<Link to={withStage(overview(tenant,"browse"),stageParams(params))}>返回数据浏览</Link></p>:
    <p role="status">正在核对检索阶段和版本…</p>;
  return <StageScope.Provider value={stage.scope}>
    <div className="sp-between">
      <strong>{scopeLabel(stage.scope)} · 只读</strong>
      <Link to={withStage(overview(tenant,"browse"),stage.scope)}>返回数据浏览 →</Link>
    </div>
    <RecordBrowser searchStage={stage}/>
  </StageScope.Provider>;
}

export function SearchPage() {
  const { activeTenant:w, session, refreshTrigger, release, closeEpisodeDrawer } = usePlatform();
  const [params]=useSearchParams();
  const location=useLocation();
  const sourceRoute=params.has("term")||params.has("termKey") ? location.key : undefined;
  useLayoutEffect(()=>{
    if(!sourceRoute)return;
    closeEpisodeDrawer();
    return closeEpisodeDrawer;
  },[sourceRoute,release.version]);
  if(params.has("termKey")||sourceRoute&&(!canInspect(session.user.role,w.projectDuty)||
    params.getAll("term").length!==1||!params.get("term")?.trim()||
    params.has("batchId")&&(params.getAll("batchId").length!==1||!params.get("batchId")?.trim())))
    return <p role="alert">来源词条或批次无效，请重新选择。</p>;
  if(hasStage(params)){
    const allowed=!!(w.projectId&&w.available&&!w.sourceUnavailable&&!w.isSample&&!w.projectStudy&&!w.oncologyStudy&&
      w.projectDuty&&canInspect(session.user.role,w.projectDuty));
    if(invalidStage(params,allowed)||params.getAll("tenantId").length!==1||params.get("tenantId")!==w.tenantId||
      ["scopeDigest","datasetId","split","term","termKey"].some(k=>params.has(k)))
      return <p role="alert">阶段检索范围无效。 <Link to={overview(w.tenantId,"browse")}>返回数据浏览</Link></p>;
    return <ScopedSearch key={JSON.stringify([w.tenantId,location.key,release.version,refreshTrigger])} tenant={w.tenantId} route={location.key}/>;
  }
  const query = "?tenantId=" + encodeURIComponent(w.tenantId);
  return <>
    <div className="page-header">
      <div>
        <h1 className="page-title">数据检索</h1>
        <p className="page-desc">按事件或单条明细查询。日期已平移，独立资料的主索引不代表患者人数。</p>
      </div>
      <div className="page-actions">
        {session.user.role !== "VIEWER" && <Link className="btn" to={"/governance" + query}>标准映射</Link>}
        <Link className="btn" to={"/datasets" + query}>科研数据集</Link>
      </div>
    </div>
    <RecordBrowser key={sourceRoute}/>
  </>;
}
