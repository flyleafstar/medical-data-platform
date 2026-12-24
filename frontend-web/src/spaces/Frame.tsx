import { useEffect, type ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import type { ResearchProps } from "../context/PlatformContext";
import { roleNames } from "../pilot/ui";
import "../styles/spaces.css";

type Props = ResearchProps & {
  title:string; caption?:string; menu:[string,string][]; current:string; children:ReactNode;
};

export function Frame({session,onLogout,loggingOut,title,caption,menu,current,children}:Props){
  const {search}=useLocation();
  useEffect(()=>{
    document.querySelector(".sp-frame main")?.scrollTo(0,0);
    if(matchMedia("(max-width:820px)").matches)
      document.querySelector(".sp-frame .nav-item.active")?.scrollIntoView({block:"nearest",inline:"center"});
  },[search]);
  return <div className="app-shell sp-frame">
    <aside className="app-sidebar">
      <Link to="/" className="sidebar-brand">
        <div className="brand-mark">灵</div>
        <div><div className="brand-title">数据治理与融合</div><div className="brand-sub">灵枢 · 科研协作</div></div>
      </Link>
      <nav className="sidebar-nav" aria-label="工作导航">
        {caption && <Link className="nav-item sp-back" to="/">← 项目与任务</Link>}
        <div className="sidebar-group-label">{caption?"项目流程":"工作空间"}</div>
        {menu.map(([name,to],i)=><Link key={name} to={to} aria-current={current===name?"page":undefined}
          className={"nav-item"+(current===name?" active":"")}>
          <span className="nav-icon">{String(i+1).padStart(2,"0")}</span>{name}
        </Link>)}
      </nav>
      <div className="sidebar-footer"><a href="/">← 返回院内工作台</a></div>
    </aside>
    <div className="app-main">
      <header className="app-topbar">
        <div className="sp-crumb">
          {caption?<Link to="/" title="返回项目与任务">我的项目</Link>:<a href="/">院内工作台</a>}
          <span>/</span><strong title={title}>{title}</strong>
        </div>
        <div className="sp-row"><span>{session.user.displayName} · {caption || roleNames[session.user.role]}</span>
          <button className="btn btn-sm" disabled={loggingOut} onClick={()=>void onLogout()}>退出登录</button></div>
      </header>
      <main className="app-content"><div className="sp-body">{children}</div></main>
    </div>
  </div>;
}
