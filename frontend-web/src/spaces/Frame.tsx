import { useEffect, type ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import type { ResearchProps } from "../context/PlatformContext";
import { IconArchive, IconDataset, IconFusion, IconGovernance, IconIngestion, IconQuality, IconSearch, IconSystem } from "../components/Icons";
import { roleNames } from "../pilot/ui";
import "../styles/spaces.css";
import "../styles/console.css";

const icons:Record<string,typeof IconDataset>={
  数据总览:IconDataset,数据浏览:IconSearch,数据接入:IconIngestion,数据治理:IconGovernance,数据融合:IconFusion,
  科研取数:IconSearch,科研数据集:IconDataset,发布与导出:IconArchive,我的项目:IconArchive,我的任务:IconQuality,
  历史科研库:IconDataset,新建项目:IconIngestion,项目管理:IconSystem,标准映射:IconGovernance,接入与质控:IconQuality,
};

type Props = ResearchProps & {
  title:string; caption?:string; menu:[string,string][]; current:string; children:ReactNode;
};

export function Brand(){
  return <Link to="/" className="sidebar-brand">
    <svg width="36" height="36" viewBox="0 0 36 36" aria-hidden="true">
      <rect width="36" height="36" rx="10" fill="#276CEC"/>
      <path d="M12 6h12v6h6v12h-6v6H12v-6H6V12h6Z" fill="white"/>
      <path d="M5 19h8l3-6 4 10 3-6 2 2h6" fill="none" stroke="#276CEC" strokeWidth="2.2" strokeLinejoin="round"/>
    </svg>
    <div><div className="brand-title">灵枢医疗数据</div><div className="brand-sub">数据治理与融合平台</div></div>
  </Link>;
}

export function Frame({session,onLogout,loggingOut,title,caption,menu,current,children}:Props){
  const {search,key}=useLocation();
  useEffect(()=>{
    document.querySelector(".sp-frame main")?.scrollTo(0,0);
    if(matchMedia("(max-width:820px)").matches)
      document.querySelector(".sp-frame .nav-item.active")?.scrollIntoView({block:"nearest",inline:"center"});
  },[search,key]);
  return <div className="app-shell sp-console sp-frame">
    <aside className="app-sidebar">
      <Brand/>
      <nav className="sidebar-nav" aria-label="工作导航">
        {caption && <Link className="nav-item sp-back" to="/?tab=work">← 项目与任务</Link>}
        <div className="sidebar-group-label">数据空间</div>
        {menu.map(([name,to])=>{
          const Icon=icons[name]||IconArchive;
          return <div key={name} className="sp-nav">
          {["数据接入","接入与质控","我的项目","科研取数"].includes(name)&&
            <div className="sidebar-group-label">{name==="我的项目"?"项目协作":name==="科研取数"?"科研交付":"治理流程"}</div>}
          <Link to={to} aria-current={current===name?"page":undefined}
          className={"nav-item"+(current===name?" active":"")}>
          <span className="nav-icon"><Icon size={17}/></span>{name}
          </Link></div>;
        })}
      </nav>
      <div className="sidebar-footer"><a href="/?workspace=pilot"><IconSystem size={16}/> 院内工作台 <span>↗</span></a></div>
    </aside>
    <div className="app-main">
      <header className="app-topbar">
        <div className="sp-crumb">
          {caption?<Link to="/?tab=projects" title="返回项目与任务">我的项目</Link>:<a href="/?workspace=pilot">院内工作台</a>}
          <span>/</span><strong title={title}>{title}</strong>
        </div>
        <div className="sp-row"><span className="sp-user-avatar" aria-hidden="true">{session.user.displayName.slice(0,1)}</span>
          <span>{session.user.displayName} · {caption || roleNames[session.user.role]}</span>
          <button className="btn btn-sm" disabled={loggingOut} onClick={()=>void onLogout()}>退出登录</button></div>
      </header>
      <main className="app-content"><div className="sp-body">{children}</div></main>
    </div>
  </div>;
}
