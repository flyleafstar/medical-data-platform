import { overview } from "./model";

export type Domain="labs"|"images"|"unlinked";
export const reportLabels:Record<Domain,string>={labs:"检验报告单",images:"影像报告",unlinked:"未关联检验"};

export function reportLink(tenantId:string,domain:Domain,focus:{item?:string;episodeId?:string}={},batchId=""){
  return {to:overview(tenantId,"browse")+"&"+new URLSearchParams({report:domain,...(batchId?{batchId}:{})}),
    state:{tenantId,report:{domain,...focus},fromDetail:!!focus.item&&!focus.episodeId}};
}
