import { useEffect, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { usePlatform } from "../context/PlatformContext";
import { governanceClient as api } from "../api/governanceClient";
import { catalogLink } from "../types/batches";
import { errorMessage } from "../pilot/api";

type Scope = {id:string;name:string;refs:string[];orphans:string[];sources:string[];persons:string[];dicom:string[]};

export function useGovernanceScope(){
  const [params]=useSearchParams();
  const batchId=params.get("batchId")||"";
  const projectId=params.get("projectId")||"";
  const id=batchId||projectId;
  const {activeTenant,refreshTrigger}=usePlatform();
  const {pathname}=useLocation();
  const tid=activeTenant.tenantId;
  const [scope,setScope]=useState<{key:string;data:Scope}>();
  const [error,setError]=useState("");
  const key=JSON.stringify([tid,batchId,projectId,refreshTrigger]);
  useEffect(()=>{
    let live=true;
    setError("");
    if(id)void api.batches<Scope>("scope",{id:batchId,projectId}).then(data=>{
      if(!data.id||batchId&&data.id!==batchId)throw new Error("批次范围与请求不符，请重新读取。");
      if(live)setScope({key,data});
    })
      .catch(e=>{if(live){setError(errorMessage(e));setScope(undefined);}});
    return ()=>{live=false;};
  },[batchId,id,key,projectId]);
  const data=scope?.key===key?scope.data:undefined;
  const refs=new Set(data?.refs), orphans=new Set(data?.orphans);
  const persons=new Set(data?.persons), dicom=new Set(data?.dicom);
  const banner=<div className="scope-bar">
    {id?<><span>{error|| (data?"治理批次 · "+data.name+" · "+refs.size+" 个融合事件":"正在核对批次范围…")}</span>
      {data&&<Link to={catalogLink(tid,"govern",data.id)}>返回批次</Link>}
      <Link to={pathname+"?tenantId="+encodeURIComponent(tid)}>查看全库</Link></>:
      <Link to={catalogLink(tid,"govern")}>按治理批次查看 →</Link>}
  </div>;
  return {id,batchId:data?.id,projectId,banner,refs,orphans,persons,dicom,sources:data?.sources||[]};
}
