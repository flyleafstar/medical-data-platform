import React from "react";
import { Link, Navigate, NavLink, useLocation, useNavigate } from "react-router-dom";
import { usePlatform } from "../context/PlatformContext";
import { Episode360Drawer } from "./Episode360Drawer";
import { hasStage } from "./searchStage";
import { centers } from "../projects/model";
import { ProjectFrame } from "../spaces/Flow";
import { invalidStage, stageParams, withStage } from "../spaces/StagePicker";
import { overview, path } from "../spaces/model";
import { invalidBatch, projectSection, toolName, useResearchPage } from "../spaces/navigation";
import { catalogLink } from "../types/batches";
import { roleNames } from "../pilot/ui";

export const Layout: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const location = useLocation();
  const navigate = useNavigate();
  const { release, session, drawerEpisode, activeTenant, tenants, switchTenant, toasts, onLogout, loggingOut } = usePlatform();
  const viewerWaiting = session.user.role === "VIEWER" && release.status !== "PUBLISHED";
  const tenantQuery = "?tenantId=" + encodeURIComponent(activeTenant.tenantId);
  const page = useResearchPage();
  const isCenter = Object.keys(centers).includes(page);
  const staff = session.user.role !== "VIEWER";
  const params = new URLSearchParams(location.search);
  const project = staff ? params.get("projectId") : "";
  const job = params.get("jobId");
  const projectTool = Boolean(project && (activeTenant.oncologyStudy
    ? page === "oncology"
    : ["privacy", "quality", "fusion"].includes(page)));
  const projectQuery = tenantQuery + (project ? "&projectId=" + encodeURIComponent(project) : "");

  React.useEffect(() => {
    const params = new URLSearchParams(location.search);
    if(page==="search"&&hasStage(params))return;
    if (params.get("tenantId") !== activeTenant.tenantId) {
      params.set("tenantId", activeTenant.tenantId);
      navigate({ pathname: location.pathname, search: params.toString() }, { replace: true });
    }
  }, [location.pathname, location.search, activeTenant.tenantId, navigate,page]);

  const section=page==="oncology"&&params.has("datasetId")?"datasets":page;
  const title=toolName(section,activeTenant.oncologyStudy);
  const blocked=staff&&invalidBatch(page,params);
  const content=blocked?<div className="scope-bar" role="alert">
    批次编号缺失或不唯一，请重新选择批次。
    <Link to={activeTenant.projectId?path(activeTenant.tenantId,"govern"):catalogLink(activeTenant.tenantId,"govern")}>选择治理批次 →</Link>
  </div>:children;
  if(activeTenant.projectId){
    const tid=activeTenant.tenantId;
    const step=projectSection(page,params,activeTenant);
    if(step==="delivery"||step==="extract"||(step==="versions"&&page!=="batches"))return <Navigate to={path(tid,step)} replace/>;
    const back=page==="search"&&!invalidStage(params,true)?withStage(overview(tid),stageParams(params)):overview(tid);
    return <ProjectFrame step={step}>
      <div className="sp-between"><strong>{title}</strong>
        <Link to={step==="browse"?back:path(tid,step)}>返回项目工作台 →</Link></div>
      {content}
    </ProjectFrame>;
  }

  return (
    <>
      <div className="app-main">
        <header className="app-topbar">
          <div className="breadcrumb" aria-label="面包屑导航">
            <span className="breadcrumb-root">数据治理与融合</span>
            <span className="breadcrumb-sep">/</span>
            <span className="breadcrumb-current">{title}</span>
          </div>

          <div className="topbar-right">
            <Link className="btn btn-sm research-home" to={overview(activeTenant.tenantId,"work")}>项目与任务</Link>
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
              {!blocked && !projectTool && page !== "release" &&
                <span>{params.get("batchId") ? "当前批次" : "全库工具"}</span>}
              <NavLink to={"/projects"+projectQuery}>返回项目</NavLink>
              {job && <NavLink to={"/tasks"+projectQuery+"&jobId="+encodeURIComponent(job)}>返回任务</NavLink>}
            </div> : page !== "release" && <NavLink to={"/release" + projectQuery}>查看发布与导出 →</NavLink>}
          </div>
          {viewerWaiting && page !== "release" ? (
            <div className="panel"><div className="empty-state"><h2>当前科研库尚未发布</h2>
              <p>请选择其他已发布的科研库，或等待独立审核员发布后刷新。</p>
              <button className="btn" onClick={() => window.location.reload()}>刷新发布状态</button>
            </div></div>
          ) : content}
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
    </>
  );
};
