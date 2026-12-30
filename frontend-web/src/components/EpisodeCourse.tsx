import { department, relativeTime, serviceText, statuses, type Course, type LabService, type ServiceStatus } from "../types/course";
import type { LisMeasurementDetail } from "../types/cdm";
import "./episodeEvidence.css";

const eventNames = {treatment:"治疗执行",diagnosis:"出院诊断",followup:"随访登记",service:"转科"};
const serviceKey=(lab:LabService)=>lab.serviceStatus==="matched"&&lab.service
  ?"dept:"+lab.service:lab.serviceStatus==="matched"?"unknown":lab.serviceStatus||"unknown";

const segmentKey=(index:number)=>"segment:"+index;
function selectedSegment(course:Course|undefined,key:string){
  const segments=course?.segments;
  const index=Number(key.slice("segment:".length));
  if(!key.startsWith("segment:")||!segments?.[index])return;
  const segment=segments[index];
  return {...segment,includeEnd:index===segments.length-1&&segment.end===course?.duration};
}
export function filterLabs(labs:LisMeasurementDetail[],course:Course|undefined,key:string){
  if(!key)return labs;
  const seg=selectedSegment(course,key);
  if(!seg)return labs.filter(lab=>serviceKey(lab)===key);
  return labs.filter(({service,serviceStatus,sampleSeconds:t})=>serviceStatus==="matched"&&service===seg.code&&
    t!=null&&Number.isFinite(t)&&t>=seg.start&&(t<seg.end||(seg.includeEnd&&t===seg.end)));
}

type FilterProps={labs:LabService[];course?:Course;value:string;visible:number;change:(key:string)=>void};
export function LabServiceFilter({labs,course,value,visible,change}:FilterProps){
  const choices=new Map<string,{label:string;total:number}>();
  for(const lab of labs){
    const key=serviceKey(lab);
    choices.set(key,{label:serviceText(lab),total:(choices.get(key)?.total||0)+1});
  }
  if(!choices.size)return null;
  const segment=selectedSegment(course,value);
  return <div className="ep-filter">
    <label>采样时科室与时段
      <select className="ep-series" value={value} onChange={e=>change(e.target.value)}>
        <option value="">全部检验 · {labs.length}</option>
        <optgroup label="按科室或归属状态">
          {[...choices].map(([key,item])=><option key={key} value={key}>{item.label} · {item.total}</option>)}
        </optgroup>
        {!!course?.segments?.length&&<optgroup label="按在科时段">
          {course.segments.map((s,i)=><option key={i} value={segmentKey(i)}>第 {i+1} 段 · {department(s.code)} · {s.count} 条</option>)}
        </optgroup>}
      </select>
    </label>
    {segment&&<div className="ep-interval">
      <strong>本段 · {relativeTime(segment.start)}（含）至 {relativeTime(segment.end)}（{segment.includeEnd?"含":"不含"}）</strong>
      {visible!==segment.count&&<p role="alert" className="rb-warn">本段登记 {segment.count} 条，能按科室和采样时刻核对 {visible} 条。</p>}
    </div>}
    <small>转科当秒归新科室，出院当秒归末科。按科室筛选会合并同科各段。</small>
  </div>;
}

type Props={course:Course;grants?:string[];showLabs?:(key:string)=>void};
export function EpisodeCourse({course,grants,showLabs}:Props){
  const allowed=(kind:string)=>!grants||grants.includes(kind);
  const {segments,counts}=course;
  const withService=allowed("service")&&(segments!==undefined||counts!==undefined);
  const events=course.events?.filter(e=>e.kind!=="service"&&allowed(e.kind)&&Object.prototype.hasOwnProperty.call(eventNames,e.kind))
    .sort((a,b)=>(a.seconds??Infinity)-(b.seconds??Infinity));
  const withEvents=events!==undefined&&(!grants||grants.some(k=>["treatment","diagnosis","followup"].includes(k)));
  if(!withService&&!withEvents)return null;
  return <section className="panel ep-course" aria-label="住院病程">
    <div className="panel-header"><h4 className="panel-title">住院病程</h4>
      {course.duration!=null&&<small>出院时刻 · {relativeTime(course.duration)}</small>}
      {course.truncated&&<small>仅显示至授权截止日，末段终点为授权边界</small>}
    </div>
    <div className="panel-body">
      {withService&&<>
        <strong>在科时段</strong>
        <p>转科当秒归新科室，出院当秒归末科。各段按采样时刻计数。</p>
        {segments?.length?<ol>{segments.map((seg,i)=><li key={i}>
          <b>{department(seg.code)}</b><span>{relativeTime(seg.start)} 至 {relativeTime(seg.end)}</span>
          <span>检验 {seg.count} 条</span>
          {showLabs&&<button className="btn-link" onClick={()=>showLabs(segmentKey(i))}>查看本段检验</button>}
        </li>)}</ol>:<p className="rb-warn">无可核定的在科时段，不能据入院科室推定检验归属。</p>}
        {counts&&<div className="ep-counts">{(Object.keys(statuses) as ServiceStatus[]).map(k=>
          <span key={k}>{statuses[k]} <b>{counts[k]??"—"}</b></span>)}</div>}
      </>}
      {withEvents&&<><strong>已授权事件</strong>
        {events.length?<ol>{events.map((event,i)=><li key={i}>
          <b>{eventNames[event.kind]}</b><span>{relativeTime(event.seconds)}</span>
          <span>{event.code} · {event.value==null||event.value===""?"缺失":event.value==="GIVEN"?"已执行":event.value}</span>
          {event.table&&event.line!=null&&<small>{event.table==="增量"?"增量序号 ":"来源行 "}{event.line}</small>}
        </li>)}</ol>:<p>当前授权范围内无可见事件记录。</p>}
        {allowed("followup")&&<p>随访 0 和 1 按登记值显示，未登记不补值。</p>}
      </>}
    </div>
  </section>;
}
