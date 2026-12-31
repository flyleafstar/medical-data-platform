import type { MultimodalEpisode } from "../types/cdm";
import { reportLink } from "../spaces/reportLink";
import { withStage, type DataScope } from "../spaces/StagePicker";

export type SearchStage={scope:DataScope;version:number;tenant:string;route:string};
export type InspectedEpisode=MultimodalEpisode & {focus?:MultimodalEpisode["focus"] & {searchStage?:SearchStage}};
export const hasStage=(params:URLSearchParams)=>["stage","stageBatch","stageVersion","scopeDigest"].some(k=>params.has(k));

export function scopeLabel(s:DataScope){
  const batch=s.batches.find(b=>b.id===s.stageBatch);
  return [{intake:"接入",govern:"治理后",fusion:"融合后"}[s.stage],
    batch?.name||s.stageBatch||(s.stage==="intake"?"全部可用来源":"当前治理批次"),
    s.stageVersion?"阶段快照 · "+(s.selectedVersionLabel||s.stageVersion):"当前数据"].join(" / ");
}

export function scopedReport(scope:DataScope|undefined,...args:Parameters<typeof reportLink>){
  const link=reportLink(...args);
  return {...link,to:withStage(link.to,scope)};
}
