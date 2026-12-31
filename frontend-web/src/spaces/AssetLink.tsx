import { Link } from "react-router-dom";
import { overview } from "./model";
import { scopedReport } from "../components/searchStage";
import { useStage } from "./StageScope";
import { withStage } from "./StagePicker";

export type Asset={asset:string;batchId:string;date:string;domain:string;item:string;target?:string};

export function AssetLink({tid,row}:{tid:string;row:Asset}){
  const {asset,domain,item,batchId,target}=row;
  const scope=useStage();
  if(!item)return null;
  const episode=target||asset;
  if(domain==="PACS")return <Link {...scopedReport(scope,tid,"images",{item,episodeId:episode},scope?"":batchId)}>查看影像与报告 →</Link>;
  const base=overview(tid,"browse");
  const to=scope?withStage(base,scope):base+"&batchId="+encodeURIComponent(batchId);
  if(domain==="EMR")return <Link to={to} state={{tenantId:tid,episode,readDoc:item}}>查看脱敏文书 →</Link>;
  return <Link to={to+"&view=slides&layout=preview"} state={{tenantId:tid,scan:item}}>{scope?.stageVersion?"查看图像索引":"查看图像"} →</Link>;
}
