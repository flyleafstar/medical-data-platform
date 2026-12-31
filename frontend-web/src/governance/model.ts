import { useEffect, useMemo, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { usePlatform } from "../context/PlatformContext";
import type { Preset, Rule as MappingRule } from "../components/MappingLab";
import type { Gate } from "../components/IntakeGate";
import type { Batch } from "../types/batches";
import { errorMessage } from "../pilot/api";

export const outcomes:Record<string,string>={hits:"命中",missed:"未命中",inapplicable:"不适用",insufficient:"证据不足"};
export const domains:Record<string,string>={HIS:"就诊",LIS:"检验",PROC:"手术",EMR:"文书",PACS:"影像",PATH:"病理与图像",STUDY:"专题患者",HOLD:"接入异常",PATIENT_LAB:"仅关联患者",UNLINKED:"待关联"};
export const termDomains:Record<string,string>={MEASUREMENT_LIS:"检验",CONDITION:"诊断",PROCEDURE:"手术",PACS_PROTOCOL:"影像协议"};
export const status:Record<string,string>={APPROVED:"通过",REJECTED:"退回",PENDING:"待复核",WITHDRAWN:"撤回",OPEN:"待处理",QUARANTINED:"已隔离",AUTO_CLEANED:"已清洗",MANUAL_FIXED:"已修正",BLOCKER:"阻断",CRITICAL:"严重",WARNING:"提示"};
type Change={edition?:string;id:number;status:string;basis:string;author:string;reviewer?:string;reason?:string;submitted:string;reviewed?:string;enabled?:boolean;action?:string;stdCode?:string;presetName?:string;version?:string;editionId?:string};
export type Coverage={inputs:number;checked:number;hits:number;missed:number;inapplicable:number;insufficient:number;
  eventsByGroup:Record<string,number>;reasons:Record<string,{label:string;group:string;count:number;action?:string}>};
export type Rule=Partial<Coverage>&{restricted?:boolean;code:string;kind:string;name:string;domain:string;blockingEvents?:number;category?:string;general?:boolean;severity:string;inputs:number;checked:number;hits:number;events:number;
  condition:string;beforeHits?:number;resolved?:number;introduced?:number;local?:string;builtin?:boolean;configured?:boolean;pending?:boolean;updated?:string;history?:Change[]};
export type UnitAssessment={state:"exact"|"alias"|"uncertain"|"missing"|"dimensionless"|"unmapped";code:string;basis:string};
export type Term={unitAssessment?:UnitAssessment;assessment?:{rank:number;isolated?:number;reason:string;category:string};displayName?:string;edition?:string;key:string;domain:string;batch:string;name:string;code:string;unit:string;count:number;source:string;target:string;
  targetName:string;system:string;version:string;revision?:number;pending:boolean;state:string;reason:string;history:Change[];
  specimen?:string;method?:string;ucum?:string;candidate?:string;caution?:string;trialState?:string;trialRows?:number};
type Source={gate?:Gate;name:string;created:string;operator:string;count:number;template:string;files:{modality?:string;detail?:string;rowCount?:number;
  fieldMapping?:Record<string,string>;mappingStatus?:string;unmappedColumns?:string[]}[]};
type Totals={required?:number;allHits?:number;rows:number;events:number;passed:number;terms:number;mapped:number;mappedRows:number;changed:number;trial:number;formal:number;domains:Record<string,number>};
type Measures=Record<string,number>;
type Balance={owner:string;jobs:{assignee:string;project:string}[];labs:Record<string,Measures>;terms:Record<string,Measures>;covered:Measures};
type Delivery={datasetId:string;name:string;versionTag:string;domain:string;columns:number;records:number;patients:number;events:number;unlinked?:number;status:string};
export type Summary={restricted?:boolean;deliveries?:Delivery[];balance?:Balance;canReadOriginal?:boolean;trialCode?:string;qualityTrialId?:number;batch:string;step:string;name:string;edition:string;study:string;proof:string;version:number;sources:Record<string,Source>;
  applied:{name:string;terms:number;rows:number}[];presets:Preset[];trials:{id:number;author:string;date:string;rule:MappingRule;matched:number;rows:number;presetId?:number}[];
  rules:Rule[];totals:Totals;runId?:number;stale:boolean;inactive:boolean;
  management:Batch["history"];
  history:{id:number;edition?:string;date:string;author:string;action:string;version:number;digest:string;totals:Totals}[]};
export type Row={priorGroup?:string;sourceIcd?:[string,string];reasons?:Record<string,string>;id:string;domain:string;batch:string;ref:string;name?:string;before?:string;after?:string;sourceCode?:string;delta?:"resolved"|"introduced";changed?:boolean;pixel?:string;series?:number;
  case?:{alias:string;separate?:string;passed:boolean;link:string;cohort?:string;datasets?:{id:string;name:string;version:string}[]};
  mapping?:Term;hits:string[];checked:string[];issues?:Record<string,{status:string;by?:string;at?:string}>;
  current?:{value?:number;date?:string;alignment?:string;recordId:string}};
export type Selection={query?:string;by?:"items"|"patients"|"records";item?:string;patient?:string;compareId?:number;priorGroup?:string;reason?:string;rule?:string;term?:string;group?:string;domain?:string;source?:string};
export type Open=(where:Selection)=>void;

export function useEvidence<T>(body:object, version=0):{value?:T;error?:string}{
  const {refreshTrigger,activeTenant}=usePlatform();
  const payload=JSON.stringify(body);
  const key=[activeTenant.tenantId,refreshTrigger,version,payload].join("|");
  const [result,set]=useState<{key:string;value?:T;error?:string}>();
  useEffect(()=>{
    const stop=new AbortController();
    api.batches<T>("evidence",JSON.parse(payload),stop.signal).then(value=>{if(!stop.signal.aborted)set({key,value});})
      .catch(e=>{if(!stop.signal.aborted)set({key,error:errorMessage(e)});});
    return ()=>stop.abort();
  },[key,payload]);
  return result?.key===key?result:{};
}
export function useSummary(body:object,version=0) {
  const {value,error}=useEvidence<Summary>(body,version);
  const visible=useMemo(()=>value&&({...value,rules:value.rules.filter(r=>!r.restricted)}),[value]);
  return {value:visible,error};
}
export const scope=(s:Summary)=>({id:s.batch,runId:s.runId||undefined,proof:s.proof,trialCode:s.trialCode,qualityTrialId:s.qualityTrialId});

export function deskUrl(tid:string,batchId:string,tab="rules"){
  return "/evidence?"+new URLSearchParams({tenantId:tid,batchId,tab});
}
