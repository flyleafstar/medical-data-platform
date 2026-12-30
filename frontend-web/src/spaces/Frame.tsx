import { Fragment, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import type { ResearchProps } from "../context/PlatformContext";
import { IconArchive, IconChecklist, IconDataset, IconFusion, IconGovernance, IconImages, IconIngestion,
  IconPrivacy, IconQuality, IconReview, IconSearch, IconSync, IconSystem } from "../components/Icons";
import { duties, overview, type Duty } from "./model";
import { navigation, useResearchPage, type Navigation } from "./navigation";
import type { Role } from "../pilot/api";
import type { WorkspaceTenant } from "../types/cdm";
import { roleNames } from "../pilot/ui";
import "../styles/spaces.css";
import "../styles/console.css";

const icons:Record<string,typeof IconDataset>={
  来源对账与补采:IconChecklist,院内增量:IconSync,异常复核:IconReview,独立资料:IconImages,
  数据总览:IconDataset,数据浏览:IconSearch,数据接入:IconIngestion,数据治理:IconGovernance,数据融合:IconFusion,
  科研取数:IconSearch,科研数据集:IconDataset,发布与导出:IconArchive,我的项目:IconArchive,我的任务:IconQuality,
  历史科研库:IconDataset,新建项目:IconIngestion,项目管理:IconSystem,标准映射:IconGovernance,接入与质控:IconQuality,
  批次管理:IconDataset,主索引纠错:IconPrivacy,隐私保护:IconPrivacy,质量校验:IconQuality,数据检索:IconSearch,
  任务中心:IconQuality,数据资产中心:IconDataset,治理与融合工作台:IconGovernance,系统管理:IconSystem,全病程专题:IconFusion,专题数据集:IconDataset,
};

export function Sidebar({scope,role}:{scope:Navigation;role:Role}){
  const params=new URLSearchParams(useLocation().search);
  const {source}=scope;
  const {groups,current,tid}=navigation(scope,role,useResearchPage(),params);
  const [library,expand]=useState<string>();
  const expanded=library===tid;
  const inside=groups.本库管理?.some(([name])=>name===current);
  const context=source?.projectId?"项目 · "+duties[source.projectDuty as Duty]:source?.isSample?"示例库 · 演示数据":
    source?"历史科研库 · "+roleNames[role]:"数据治理与融合平台";
  const nav=useRef<HTMLElement>(null);
  useLayoutEffect(()=>{if(inside)expand(tid);},[tid,inside,current]);
  useLayoutEffect(()=>{
    const reveal=()=>nav.current?.querySelector("[aria-current=page]")?.scrollIntoView({block:"nearest",inline:"nearest"});
    reveal();
    window.addEventListener("resize",reveal);
    return ()=>window.removeEventListener("resize",reveal);
  },[current,tid,source?.projectDuty,source?.available,inside&&expanded]);
  return <aside className="app-sidebar">
    <Link to={tid?overview(tid):"/"} className="sidebar-brand">
    <svg width="36" height="36" viewBox="0 0 36 36" aria-hidden="true">
      <rect width="36" height="36" rx="10" fill="#276CEC"/>
      <path d="M12 6h12v6h6v12h-6v6H12v-6H6V12h6Z" fill="white"/>
      <path d="M5 19h8l3-6 4 10 3-6 2 2h6" fill="none" stroke="#276CEC" strokeWidth="2.2" strokeLinejoin="round"/>
    </svg>
    <div><div className="brand-title">灵枢医疗数据</div><div className="brand-sub">{context}</div></div>
    </Link>
    <nav ref={nav} className="sidebar-nav" aria-label="工作导航">
      {Object.entries(groups).map(([group,items])=>items.length>0&&<Fragment key={group}>
        {group==="本库管理"?<button type="button" className={"nav-item nav-more"+(inside&&!expanded?" active":"")}
          aria-expanded={expanded} aria-current={inside&&!expanded?"page":undefined}
          onClick={()=>expand(expanded?undefined:tid)}>
          <span className="nav-icon"><IconSystem size={17}/></span>{group}
          <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="m2 4 4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.5"/></svg>
        </button>:<div className="sidebar-group-label">{group}</div>}
        {(group!=="本库管理"||expanded)&&items.map(([name,to])=>{
          const Icon=icons[name]||IconArchive;
          const label=<><span className="nav-icon"><Icon size={17}/></span>{name}</>;
          const active=current===name;
          const item={"aria-current":active?"page" as const:undefined,className:active?"nav-item active":"nav-item"};
          return to?<Link key={name} to={to} {...item}>{label}</Link>:
            <a key={name} role="link" aria-disabled="true" {...item} title="批次范围尚未确认，请等待核验或重试">{label}</a>;
        })}
      </Fragment>)}
    </nav>
    <div className="sidebar-footer"><a href="/?workspace=pilot"><IconSystem size={16}/> 院内工作台 <span>↗</span></a></div>
  </aside>;
}

type Props=ResearchProps & {title:string;source?:WorkspaceTenant;children:ReactNode};

export function Frame({session,onLogout,loggingOut,title,source,children}:Props){
  const {key}=useLocation();
  const project=source?.projectId?source:undefined;
  useLayoutEffect(()=>{document.querySelector(".sp-frame main")?.scrollTo(0,0);},[key]);
  return <div className="app-main sp-frame">
    <header className="app-topbar">
      <div className="sp-crumb">
        {project?<Link to={overview(project.tenantId,"projects")}>我的项目</Link>:<a href="/?workspace=pilot">院内工作台</a>}
        <span>/</span><strong title={title}>{title}</strong>
      </div>
      <div className="sp-row"><span className="sp-user-avatar" aria-hidden="true">{session.user.displayName.slice(0,1)}</span>
        <span>{session.user.displayName} · {project?duties[project.projectDuty as Duty]:roleNames[session.user.role]}</span>
        <button className="btn btn-sm" disabled={loggingOut} onClick={()=>void onLogout()}>退出登录</button></div>
    </header>
    <main className="app-content"><div className="sp-body">{children}</div></main>
  </div>;
}
