import { count } from "../types/batches";
import "./IntakeGate.css";

export type GateMode="isolate"|"reject";
type Issue={code:string; label:string; category:"完整性"|"一致性"|"关键字段"|"其他";
  level:"hold"|"warn"|"block"; count:number; lines:number[]; tables?:(number|null)[]; action:string};
export type Gate={mode:GateMode; blocked:boolean; accepted:number; held:number; issues:Issue[]; restricted?:boolean};
const levels={hold:"隔离",warn:"提示",block:"拦截"};

export function GatePolicy({mode,change,disabled}:{mode:GateMode;change:(v:GateMode)=>void;disabled?:boolean}){
  return <label className="gate-policy">准入策略
    <select className="field-control" value={mode} disabled={disabled} onChange={e=>change(e.target.value as GateMode)}>
      <option value="isolate">隔离问题记录</option>
      <option value="reject">需隔离时整批拦截</option>
    </select>
  </label>;
}

export function gateBlocked(gate:Gate|undefined,mode:GateMode){
  return gate?.mode!==mode||gate.blocked!==false;
}

function locations(i:Issue){
  const rows=new Map<number,number[]>();
  i.lines.forEach((n,k)=>{
    if(!Number.isSafeInteger(n)||n<1)return;
    const table=i.tables?.[k]||0;
    rows.set(table,[...(rows.get(table)||[]),n]);
  });
  if(!rows.size)return "未提供行号";
  return Array.from(rows,([t,ns])=>(t?"表 "+t+" · ":"原表")+"第 "+ns.join("、")+" 行").join("，")+
    (i.lines.length<i.count?" 等":"");
}

export function IntakeGate({gate,mode,saved}:{gate?:Gate;mode:GateMode;saved?:boolean}){
  if(!gate||gate.mode!==mode)return <div role="alert">未取得当前策略的准入结果，无法提交。请重新预览。</div>;
  const warnings=gate.issues.reduce((n,i)=>n+(i.level==="warn"?i.count:0),0);
  return <section className="intake-gate" aria-label="数据准入">
    <div className="gate-summary" role="status">
      <strong>数据准入</strong>
      <span>{saved?"接入时通过":gate.blocked?"预计通过":"可进入治理"} <b>{count(gate.accepted)}</b> 条</span>
      <span>{saved?"接入时隔离":"需隔离"} <b>{count(gate.held)}</b> 条</span>
      {!gate.restricted&&<span>建议核实 <b>{count(warnings)}</b> 次</span>}
    </div>
    {gate.restricted&&<div className="gate-note">以上为整批准入数量。当前项目限定了科室或日期，无法确认归属的行号及原因已隐藏。</div>}
    {gate.blocked&&<div role="alert">整批拦截，无法提交。以上为预判数量，请修正后重新预览。</div>}
    {gate.issues.map(i=><div className="gate-issue" key={i.code}>
        <span>{i.category}</span><strong>{i.label}</strong>
        <span data-level={i.level}>{levels[i.level]} {count(i.count)} 次</span>
        <span>{locations(i)}</span>
        <span>{i.action}</span>
      </div>)}
    {!!gate.issues.length&&<div className="gate-note">
      同一行可能命中多项规则，请勿累加次数估算行数。{warnings>0&&"建议核实项不拦截提交。"}
      {saved?"以上为接入时的记录，后续复核以当前对账明细为准。":
        !gate.blocked&&gate.held>0&&"隔离记录不进入治理，可在「异常数据复核」中处理。"}
    </div>}
  </section>;
}
