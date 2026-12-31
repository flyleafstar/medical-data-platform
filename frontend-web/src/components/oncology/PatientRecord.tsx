import { useEffect, useState } from "react";
import { governanceClient as api } from "../../api/governanceClient";
import { errorMessage } from "../../pilot/api";
import type { Patient, Source } from "../../types/oncology";
import { ClinicalEvents, type PatientProps } from "./ClinicalEvents";
import { Evidence } from "./Evidence";
import { Imaging } from "./Imaging";

type Settings={allowPixels:boolean;seriesKey?:string;focus?:string|null;frozen?:boolean};
export function PatientRecord(props:PatientProps & Settings){
  const {patient,source,focus}=props;
  const [group,index]=focus?.split(".")||[];
  const event=patient.events[group]?.[Number(index)];
  if(focus&&!event)return <p role="alert">当前范围未找到指定病程记录，请返回列表重新选择。</p>;
  return <ClinicalEvents {...props}>
    {source.study==="msk"?<Evidence {...props}/>:<Imaging {...props}/>}
  </ClinicalEvents>;
}

export function BrowseStudy({tenant,person,back,...settings}:Settings&{tenant:string;person:string;back:()=>void}){
  const [data,set]=useState<PatientProps>();
  const [error,warn]=useState("");
  useEffect(()=>{
    let active=true;
    if(api.getTenantId()!==tenant){warn("数据范围已变化，请返回列表重新选择。");return;}
    Promise.all([api.oncology<Source>("summary"),api.oncology<Patient>("patients/"+encodeURIComponent(person))])
      .then(([source,patient])=>{
        if(!active)return;
        if(patient.ref!==person||api.getTenantId()!==tenant)throw new Error("患者范围已变化，请重新选择。");
        set({source,patient,busy:false});
      }).catch(e=>{if(active)warn(errorMessage(e));});
    return ()=>{active=false;};
  },[tenant,person]);
  return <div className="onc">
    <div className="sp-between"><button className="btn btn-sm" onClick={back}>← 返回数据浏览</button>
      <span>{data?.source.name} · 当前科研库</span></div>
    <div className="panel onc-detail">
      {data?<PatientRecord {...data} {...settings}/>:error?<p role="alert">{error}</p>:<p role="status">正在核对患者病程…</p>}
    </div>
  </div>;
}
