import { lazy, Suspense, useEffect, useState } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { Frame, Sidebar } from "./spaces/Frame";
import ProjectFlow from "./spaces/Flow";
import { isProjectAlias, useResearchPage, type Navigation } from "./spaces/navigation";
import { centers } from "./projects/model";
import { Layout } from "./components/Layout";
import { PlatformProvider, usePlatform, type ResearchProps } from "./context/PlatformContext";
import { DatasetsPage } from "./pages/DatasetsPage";
import { IngestionPage } from "./pages/IngestionPage";
import { ResearchReleasePage } from "./pages/ResearchReleasePage";
import { SearchPage } from "./pages/SearchPage";
import "./styles/research.css";
import "./styles/batches.css";
import "./styles/records.css";

const ProjectHome = lazy(() => import("./spaces/Home"));
const EvidencePage = lazy(() => import("./governance/Desk"));
const BatchesPage = lazy(() => import("./pages/BatchesPage"));
const Center = lazy(() => import("./projects/Center"));
const OncologyPage = lazy(() => import("./pages/OncologyPage").then(module => ({ default: module.OncologyPage })));
const ArchivePage = lazy(() => import("./pages/ArchivePage").then(module => ({ default: module.ArchivePage })));
const FusionPage = lazy(() => import("./pages/FusionPage").then(module => ({ default: module.FusionPage })));
const IdentityPage = lazy(() => import("./pages/IdentityPage"));
const GovernancePage = lazy(() => import("./pages/GovernancePage").then(module => ({ default: module.GovernancePage })));
const PrivacyPage = lazy(() => import("./pages/PrivacyPage").then(module => ({ default: module.PrivacyPage })));
const QualityPage = lazy(() => import("./pages/QualityPage").then(module => ({ default: module.QualityPage })));
const SystemPage = lazy(() => import("./pages/SystemPage").then(module => ({ default: module.SystemPage })));

function ResearchRoutes() {
  const { canEdit, session, activeTenant, board } = usePlatform();
  const study = activeTenant.oncologyStudy;
  const params = new URLSearchParams(useLocation().search);
  const studyKey = [activeTenant.tenantId,params.get("datasetId"),params.get("projectId")].join("/");
  if(board?.space)return <ProjectFlow/>;
  const home = session.user.role !== "VIEWER" ? "/projects" : study ? "/oncology" : "/search";
  return (
    <Layout>
      <Suspense fallback={<p role="status">正在载入科研工具…</p>}>
        <Routes>
          {session.user.role !== "VIEWER" && <Route path="/evidence" element={<EvidencePage />} />}
          {session.user.role !== "VIEWER" && <Route path="/batches" element={<BatchesPage />} />}
          {session.user.role !== "VIEWER" && Object.keys(centers).map(path =>
            <Route path={"/"+path} key={path} element={<Center key={path} />} />)}
          {study ? <>
            <Route path="/oncology" element={<OncologyPage view="timeline" key={studyKey} />} />
            <Route path="/datasets" element={<OncologyPage view="datasets" key="datasets" />} />
            {session.user.role !== "VIEWER" && <>
              <Route path="/ingestion" element={<OncologyPage view="source" key="source" />} />
            </>}
          </> : <>
          {canEdit && <>
            <Route path="/ingestion" element={<IngestionPage />} />
            <Route path="/privacy" element={<PrivacyPage />} />
            <Route path="/archive" element={<ArchivePage />} />
          </>}
          {session.user.role !== "VIEWER" && <Route path="/quality" element={<QualityPage />} />}
          {session.user.role !== "VIEWER" && <Route path="/fusion" element={<FusionPage />} />}
          {session.user.role !== "VIEWER" && <Route path="/identity" element={<IdentityPage />} />}
          {session.user.role !== "VIEWER" && <Route path="/governance" element={<GovernancePage key={params.get("batchId")} />} />}
          {session.user.role !== "VIEWER" && <Route path="/system" element={<SystemPage />} />}
          <Route path="/datasets" element={<DatasetsPage />} />
          <Route path="/search" element={<SearchPage />} />
          </>}
          <Route path="/annotation/*" element={<Navigate to={(session.user.role==="VIEWER"?home:"/workbench")
            + "?tenantId=" + encodeURIComponent(activeTenant.tenantId)} replace />} />
          <Route path="/release" element={<ResearchReleasePage />} />
          <Route path="*" element={<Navigate to={home + "?tenantId=" + encodeURIComponent(activeTenant.tenantId)} replace />} />
        </Routes>
      </Suspense>
    </Layout>
  );
}

function ResearchWorkspace(props: ResearchProps) {
  const { search, key } = useLocation();
  const path = useResearchPage();
  const [scope,show]=useState<Navigation>({});
  const [checked,setNavigationBatch]=useState<Navigation["checked"]>();
  useEffect(()=>{
    const clear=()=>show({});
    window.addEventListener("research-access-lost",clear);
    return ()=>window.removeEventListener("research-access-lost",clear);
  },[]);
  const alias = isProjectAlias(path);
  const viewerAlias = alias && props.session.user.role === "VIEWER";
  const directory = path==="flow" || alias;
  const params = new URLSearchParams(search);
  const mode = path==="flow" && ["versions","delivery"].includes(params.get("step")||"") ? "versions" : directory ? "directory" : path==="quality" ? "quality" : ["search","datasets","governance","identity","evidence"].includes(path) ? "catalog" : "tools";
  const tenant = params.get("tenantId");
  const source=tenant&&tenant!==scope.source?.tenantId?undefined:scope.source;
  const message=<p role="status">正在读取工作区…</p>;
  const pending=source?.projectId?<Frame {...props} source={source} title={source.hospitalName}>{message}</Frame>:message;
  const workspace={...props,onNavigation:show,pending};
  return <div className="app-shell sp-console">
    <Sidebar scope={{...scope,source,checked:checked?.key===key?checked:undefined}} role={props.session.user.role}/>
    {!path||path==="home"||viewerAlias?
      <Suspense fallback={pending}><ProjectHome {...workspace} viewerAlias={viewerAlias}/></Suspense>:
      <PlatformProvider {...workspace} setNavigationBatch={setNavigationBatch} key={(path === "release" ? path : mode) + (tenant ?? "HOSP_FIRST_AFFILIATED")} mode={mode}>
        <ResearchRoutes />
      </PlatformProvider>}
  </div>;
}

export default function ResearchApp(props: ResearchProps) {
  return <BrowserRouter basename="/research"><ResearchWorkspace {...props} /></BrowserRouter>;
}
