import React from "react";
import { Link, Navigate, NavLink, useLocation, useNavigate } from "react-router-dom";
import { usePlatform } from "../context/PlatformContext";
import { Episode360Drawer } from "./Episode360Drawer";
import {
  IconArchive,
  IconDataset,
  IconFusion,
  IconGovernance,
  IconIngestion,
  IconPrivacy,
  IconQuality,
  IconSearch,
  IconSystem,
} from "./Icons";
import { Brand } from "../spaces/Frame";
import { ProjectFrame } from "../spaces/Flow";
import { overview, path } from "../spaces/model";
import { roleNames } from "../pilot/ui";

interface NavItemConfig {
  path: string;
  label: string;
  group: "CENTER" | "PIPELINE" | "ASSET" | "PLATFORM";
  icon: React.ReactNode;
}

const BATCH_NAV: NavItemConfig = { path: "/batches", label: "批次管理", group: "PIPELINE", icon: <IconDataset /> };
const CENTER_NAV: NavItemConfig[] = [
  {path: "/projects", label: "项目管理", group: "CENTER", icon: <IconArchive size={17} />},
  {path: "/tasks", label: "任务中心", group: "CENTER", icon: <IconQuality size={17} />},
  {path: "/assets", label: "数据资产中心", group: "CENTER", icon: <IconDataset size={17} />},
  {path: "/workbench", label: "治理与融合工作台", group: "CENTER", icon: <IconGovernance size={17} />},
];

const NAV_ITEMS: NavItemConfig[] = [
  BATCH_NAV,
  { path: "/ingestion", label: "数据接入", group: "PIPELINE", icon: <IconIngestion /> },
  { path: "/identity", label: "主索引纠错", group: "PIPELINE", icon: <IconPrivacy /> },
  { path: "/privacy", label: "隐私保护", group: "PIPELINE", icon: <IconPrivacy /> },
  { path: "/quality", label: "质量校验", group: "PIPELINE", icon: <IconQuality /> },
  { path: "/governance", label: "标准映射", group: "PIPELINE", icon: <IconGovernance /> },
  { path: "/fusion", label: "数据融合", group: "PIPELINE", icon: <IconFusion /> },
  { path: "/archive", label: "数据归档", group: "ASSET", icon: <IconArchive /> },
  { path: "/datasets", label: "科研数据集", group: "ASSET", icon: <IconDataset /> },
  { path: "/search", label: "数据检索", group: "ASSET", icon: <IconSearch /> },
  { path: "/release", label: "发布与导出", group: "ASSET", icon: <IconArchive /> },
  { path: "/system", label: "系统管理", group: "PLATFORM", icon: <IconSystem /> },
];

const STUDY_NAV: NavItemConfig[] = [
  BATCH_NAV,
  { path: "/ingestion", label: "接入与质控", group: "PIPELINE", icon: <IconQuality /> },
  { path: "/oncology", label: "全病程专题", group: "ASSET", icon: <IconFusion /> },
  { path: "/datasets", label: "专题数据集", group: "ASSET", icon: <IconDataset /> },
  { path: "/release", label: "发布与导出", group: "ASSET", icon: <IconArchive /> },
];

export const Layout: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const location = useLocation();
  const navigate = useNavigate();
  const { release, board, session, drawerEpisode, activeTenant, tenants, switchTenant, toasts, canEdit, onLogout, loggingOut } = usePlatform();
  const tools = activeTenant.oncologyStudy
    ? STUDY_NAV.filter(item => session.user.role !== "VIEWER" || ["/oncology", "/datasets", "/release"].includes(item.path))
    : NAV_ITEMS.filter(item => canEdit || ["/search", "/datasets", "/release"].includes(item.path)
    || (["/system", "/batches", "/governance", "/identity"].includes(item.path) && session.user.role === "REVIEWER"));
  const viewerWaiting = session.user.role === "VIEWER" && release.status !== "PUBLISHED";
  const tenantQuery = "?tenantId=" + encodeURIComponent(activeTenant.tenantId);
  const isCenter = CENTER_NAV.some(n => n.path === location.pathname);
  const staff = session.user.role !== "VIEWER";
  const nav = staff ? [...CENTER_NAV, ...tools] : tools;
  const params = new URLSearchParams(location.search);
  const project = staff ? params.get("projectId") : "";
  const job = params.get("jobId");
  const projectTool = Boolean(project && (activeTenant.oncologyStudy
    ? location.pathname === "/oncology"
    : ["/privacy", "/quality", "/fusion"].includes(location.pathname)));
  const projectQuery = tenantQuery + (project ? "&projectId=" + encodeURIComponent(project) : "");

  function navQuery(item: NavItemConfig) {
    if (item.path === "/projects") return tenantQuery;
    if (item.group === "CENTER" || item.path === "/release") return projectQuery;
    const local = ["/privacy", "/quality", "/fusion"].includes(item.path);
    const batchId = params.get("batchId") || board?.projects.find(p=>p.id===project)?.governanceId;
    if (local && (project || batchId)) {
      const scope = new URLSearchParams(projectQuery);
      if (batchId) scope.set("batchId",batchId);
      if (project && job) scope.set("jobId",job);
      return "?"+scope.toString();
    }
    if (project) {
      const context = new URLSearchParams(projectQuery);
      if (job) context.set("jobId",job);
      return "?"+context.toString();
    }
    return tenantQuery;
  }

  React.useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (params.get("tenantId") !== activeTenant.tenantId) {
      params.set("tenantId", activeTenant.tenantId);
      navigate({ pathname: location.pathname, search: params.toString() }, { replace: true });
    }
  }, [location.pathname, location.search, activeTenant.tenantId, navigate]);

  const section = location.pathname==="/oncology" && params.has("datasetId") ? "/datasets" : location.pathname;
  React.useEffect(() => {
    if (window.matchMedia("(max-width: 820px)").matches) {
      document.querySelector(".sidebar-nav .nav-item.active")?.scrollIntoView({ block: "nearest", inline: "center" });
    }
  }, [section]);

  const currentNav =
    nav.find((item) => section.startsWith(item.path)) ??
    NAV_ITEMS[0];

  const renderGroup = (group: NavItemConfig["group"], title: string) => (
    <React.Fragment key={group}>
      {nav.some(n => n.group === group) && <div className="sidebar-group-label">{title}</div>}
      {nav.filter((n) => n.group === group).map((item) => (
        <Link
          key={item.path}
          to={item.path + navQuery(item)}
          aria-current={item===currentNav?"page":undefined}
          className={item===currentNav?"nav-item active":"nav-item"}
        >
          <span className="nav-icon">{item.icon}</span>
          <span>{item.label}</span>
        </Link>
      ))}
    </React.Fragment>
  );

  if(activeTenant.projectId){
    const tid=activeTenant.tenantId;
    const step=location.pathname==="/release"?"delivery":location.pathname==="/datasets"?"versions":
      location.pathname==="/search"&&activeTenant.projectDuty==="RESEARCH"?"extract":null;
    if(step)return <Navigate to={path(tid,step)} replace/>;
    const page=location.pathname==="/search"&&!params.has("term")||location.pathname==="/oncology"&&!project?"browse":
      location.pathname==="/ingestion"||location.pathname==="/batches"?"intake":
      ["/identity","/fusion","/oncology"].includes(location.pathname)?"fusion":"govern";
    return <ProjectFrame step={page}>
      <div className="sp-between"><strong>{currentNav.label}</strong>
        <Link to={page==="browse"?overview(tid):path(tid,page)}>返回项目工作台 →</Link></div>
      {children}
    </ProjectFrame>;
  }

  return (
    <div className="app-shell sp-console">
      <aside className="app-sidebar">
        <Brand/>

        <nav className="sidebar-nav" aria-label="主模块导航">
          <div className="sidebar-group-label">数据空间</div>
          <Link className="nav-item" to={overview(activeTenant.tenantId)}><span className="nav-icon"><IconDataset/></span>数据总览</Link>
          <Link className="nav-item" to={overview(activeTenant.tenantId,"browse")}><span className="nav-icon"><IconSearch/></span>数据浏览</Link>
          {renderGroup("ASSET", "科研工作")}
          {renderGroup("PIPELINE", "治理工具")}
          {renderGroup("CENTER", "项目协作")}
          {renderGroup("PLATFORM", "工作空间")}
        </nav>

        <div className="sidebar-footer">
          <a href="/?workspace=pilot">← 返回院内工作台</a>
        </div>
      </aside>

      <div className="app-main">
        <header className="app-topbar">
          <div className="breadcrumb" aria-label="面包屑导航">
            <span className="breadcrumb-root">数据治理与融合</span>
            <span className="breadcrumb-sep">/</span>
            <span className="breadcrumb-current">{currentNav.label}</span>
          </div>

          <div className="topbar-right">
            <a className="btn btn-sm research-home" href="/research/?tab=work">项目与任务</a>
            <label className="topbar-db-picker" title={`当前科研库 ID: ${activeTenant?.tenantId ?? ""}`}>
              <select
                className="topbar-db-select"
                aria-label="切换科研数据库"
                value={activeTenant?.tenantId ?? ""}
                onChange={(e) => {
                  void switchTenant(e.target.value);
                }}
              >
                {tenants.filter(t=>!t.projectId).map((t) => (
                  <option key={t.tenantId} value={t.tenantId} disabled={t.sourceUnavailable}>
                    {t.sourceUnavailable ? "来源已失效 · " : t.isSample ? "示例库 · " : ""}
                    {t.tenantCode} · {t.hospitalName}
                    {t.oncologyStudy
                      ? (t.caseCount ? ` (全库 ${t.caseCount.toLocaleString("zh-CN")} 人)` : " (待发布)")
                      : (typeof t.caseCount === "number" ? ` (${t.caseCount} 次事件)` : "")}
                  </option>
                ))}
              </select>
            </label>

            <div className="topbar-operator">
              <span>{session.user.displayName} · {roleNames[session.user.role]}</span>
            </div>
            <button className="btn btn-sm" onClick={() => void onLogout()} disabled={loggingOut}>
              {loggingOut ? "退出中…" : "退出登录"}
            </button>
          </div>
        </header>

        <main className="app-content">
          <div className="research-status">
            <span>{release.isSample && <strong className="sample-flag">示例库 · 含演示数据</strong>}
              工作空间第 {release.version} 版 · {{ DRAFT: "待审核", PUBLISHED: "已发布", REVOKED: "已撤回" }[release.status]}
            </span>
            {project && !isCenter ? <div className="page-actions">
              {!projectTool && location.pathname !== "/release" &&
                <span>{params.get("batchId") ? "当前批次" : "全库工具"}</span>}
              <NavLink to={"/projects"+projectQuery}>返回项目</NavLink>
              {job && <NavLink to={"/tasks"+projectQuery+"&jobId="+encodeURIComponent(job)}>返回任务</NavLink>}
            </div> : location.pathname !== "/release" && <NavLink to={"/release" + projectQuery}>查看发布与导出 →</NavLink>}
          </div>
          {viewerWaiting && location.pathname !== "/release" ? (
            <div className="panel"><div className="empty-state"><h2>当前科研库尚未发布</h2>
              <p>请选择其他已发布的科研库，或等待独立审核员发布后刷新。</p>
              <button className="btn" onClick={() => window.location.reload()}>刷新发布状态</button>
            </div></div>
          ) : children}
        </main>
      </div>

      {drawerEpisode && <Episode360Drawer key={drawerEpisode.episodeId} />}

      {toasts.length > 0 && (
        <div className="toast-container" role="status" aria-live="polite">
          {toasts.map((t) => (
            <div key={t.id} className={`toast-item ${t.tone}`}>
              {t.text}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
