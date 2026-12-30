import { Link } from "react-router-dom";
import { journeyStages, stages, type Menu } from "./model";

export function Steps({menu,current}:{menu:Menu;current:string}){
  const links=new Map(menu);
  if(!links.has(stages.intake)&&!links.has(stages.govern))return null;
  return <nav className="sp-steps" aria-label="操作流程">
    {journeyStages.map((key,i)=>{
      const name=stages[key];
      const to=links.get(name)||(key==="extract"?links.get("科研数据集"):undefined);
      const active=current===name||key==="delivery"&&current===stages.versions;
      const part=<><b>{i+1}</b><span>{key==="extract"?(links.has(name)?"按需取数":"科研数据集"):name}</span></>;
      return to?<Link key={key} aria-current={active?"step":undefined} to={to}>{part}</Link>:
        <span key={key} title="由其他岗位完成">{part}</span>;
    })}
  </nav>;
}
