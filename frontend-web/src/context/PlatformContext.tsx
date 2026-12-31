import type { RecordSummary } from "../types/records";
import React, { createContext, useCallback, useContext, useEffect, useLayoutEffect, useState } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import { governanceClient } from "../api/governanceClient";
import type { ResearchRelease } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import type { Session } from "../pilot/api";
import { isSourceStep, type Navigation } from "../spaces/navigation";
import { overview } from "../spaces/model";
import type { Board } from "../projects/model";
import type { MultimodalEpisode, WorkspaceTenant } from "../types/cdm";

export interface ToastMessage {
  id: number;
  text: string;
  tone: "info" | "success" | "warning" | "danger";
}

export type ResearchProps = { session: Session; onLogout: () => Promise<void>; loggingOut: boolean };

export type WorkspaceProps = ResearchProps & { onNavigation: (next: Navigation) => void; pending: React.ReactElement };

interface PlatformContextValue extends ResearchProps {
  canEdit: boolean;
  board?: Board;
  index?: RecordSummary[];
  release: ResearchRelease;
  reload: () => Promise<void>;
  activeTenant: WorkspaceTenant;
  setNavigationBatch: (batch?: Navigation["checked"]) => void;
  tenants: WorkspaceTenant[];
  switchTenant: (tenantId: string) => void;
  createWorkspace: (payload: {
    hospitalName: string;
    ownerName: string;
    description: string;
    withSampleCases: boolean;
  }) => Promise<WorkspaceTenant>;
  toasts: ToastMessage[];
  notify: (text: string, tone?: ToastMessage["tone"]) => void;
  reportError: (error: unknown) => void;
  drawerEpisode: MultimodalEpisode | null;
  openEpisodeDrawer: (episode: MultimodalEpisode) => void;
  closeEpisodeDrawer: () => void;
  refreshTrigger: number;
  bumpRefresh: () => void;
}

const PlatformContext = createContext<PlatformContextValue | null>(null);

export const PlatformProvider: React.FC<React.PropsWithChildren<WorkspaceProps & {
  mode: "directory" | "versions" | "catalog" | "quality" | "tools";
  setNavigationBatch: PlatformContextValue["setNavigationBatch"];
}>> = ({ children, mode, onNavigation, setNavigationBatch, pending, ...props }) => {
  const { session } = props;
  const canEdit = ["ADMIN", "OPERATOR"].includes(session.user.role);
  const [tenants, setTenants] = useState<WorkspaceTenant[]>([]);
  const [release, setRelease] = useState<ResearchRelease>();
  const [index, setIndex] = useState<RecordSummary[]>();
  const [board, setBoard] = useState<Board>();
  const [error, setError] = useState("");
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const [drawerEpisode, setDrawerEpisode] = useState<MultimodalEpisode | null>(null);
  const [refreshTrigger, setRefreshTrigger] = useState(0);
  const [params] = useSearchParams();
  const tenantId = params.get("tenantId") || "HOSP_FIRST_AFFILIATED";

  const notify = useCallback((text: string, tone: ToastMessage["tone"] = "info") => {
    const id = Date.now() + Math.random();
    setToasts(prev => [...prev.filter(t => t.text !== text || t.tone !== tone).slice(-2), { id, text, tone }]);
    window.setTimeout(() => setToasts(prev => prev.filter(t => t.id !== id)), 4500);
  }, []);

  const reportError = useCallback((err: unknown) => {
    if (!(err instanceof DOMException && err.name === "AbortError")) {
      notify(errorMessage(err), "danger");
    }
  }, [notify]);

  const bumpRefresh = useCallback(() => setRefreshTrigger(n => n + 1), []);

  const reload = useCallback(async () => {
    if (mode === "directory" || mode === "versions") {
      const snapshot = await governanceClient.projectOverview(mode === "versions");
      if (!snapshot) return;
      setBoard(snapshot);
      setRelease(snapshot.releaseDetails);
    } else if (mode === "catalog") {
      const result = await governanceClient.catalog();
      if (!result) return;
      setIndex(result.episodes ?? []);
      setRelease(result.releaseDetails);
    } else {
      const details = await governanceClient.bootstrapFromBackend(false);
      setRelease(details ?? await governanceClient.release());
    }
    setTenants(governanceClient.getTenantsSnapshot());
    bumpRefresh();
  }, [bumpRefresh, mode]);

  const switchTenant = useCallback((id: string) => {
    if (id === tenantId) return;
    setRelease(undefined);
    setError("");
    setToasts([]);
    setDrawerEpisode(null);
    setTenants([]);
    const url = new URL(location.href);
    url.search = new URLSearchParams({tenantId: id}).toString();
    location.replace(url.href);
  }, [tenantId]);

  useEffect(() => {
    let mounted = true;
    governanceClient.reset(tenantId, mode === "quality");
    void reload().catch(err => {
      if (mounted) setError(errorMessage(err));
    });
    return () => {
      mounted = false;
      governanceClient.reset();
    };
  }, [tenantId, reload, mode]);

  useEffect(() => {
    const changed = () => {
      setTenants(governanceClient.getTenantsSnapshot());
      void governanceClient.release().then(setRelease).catch(reportError);
    };
    const clear = (event: Event) => {
      setTenants([]);
      setBoard(undefined);
      setIndex(undefined);
      setRelease(undefined);
      setDrawerEpisode(null);
      setToasts([]);
      setError((event as CustomEvent<string>).detail || "科研库权限已变更，请重新连接。");
    };
    window.addEventListener("research-refreshed", changed);
    window.addEventListener("research-access-lost", clear);
    return () => {
      window.removeEventListener("research-refreshed", changed);
      window.removeEventListener("research-access-lost", clear);
    };
  }, [reportError]);

  const createWorkspace = useCallback(async (payload: Parameters<typeof governanceClient.createResearchWorkspace>[0]) => {
    const { data } = await governanceClient.createResearchWorkspace(payload);
    switchTenant(data.tenantId);
    return data;
  }, [switchTenant]);

  useEffect(() => {
    setDrawerEpisode(prev => prev?.focus ? null : prev && (governanceClient.getEpisodesSnapshot()
      .find(ep => ep.episodeId === prev.episodeId) ?? null));
  }, [refreshTrigger]);

  const activeTenant = tenants.find(t => t.tenantId === tenantId);
  const projectId = params.get("projectId") || undefined;
  const batchId = board?.projects.find(p => p.id === projectId)?.governanceId;
  useLayoutEffect(() => {
    if (error) onNavigation({});
    else if (activeTenant) onNavigation({source: activeTenant, projectId, batchId});
  }, [activeTenant, projectId, batchId, error, onNavigation]);
  if (error) return <main className="research-loading">
    <h1>多模态科研库</h1>
    <p role="alert">{error}</p>
    <button className="btn btn-primary" onClick={() => location.reload()}>重新连接</button>{" "}
    <a className="btn" href={"/research"+overview(tenantId,"work")}>返回项目与任务</a>
    <p><a href="/?workspace=pilot">返回院内工作台</a></p>
  </main>;
  if (!release || !activeTenant) return pending;
  return (
    <PlatformContext.Provider value={{
      ...props, canEdit: activeTenant.projectDuty ? ["OWNER","GOVERN"].includes(activeTenant.projectDuty) : canEdit, board, index, release, reload, activeTenant, tenants, switchTenant, createWorkspace,
      setNavigationBatch, toasts, notify, reportError, drawerEpisode, openEpisodeDrawer: setDrawerEpisode,
      closeEpisodeDrawer: () => setDrawerEpisode(null), refreshTrigger, bumpRefresh,
    }}>
      {children}
    </PlatformContext.Provider>
  );
};

export function usePlatform(): PlatformContextValue {
  const ctx = useContext(PlatformContext);
  if (!ctx) throw new Error("PlatformProvider 未初始化");
  return ctx;
}

// 规则追溯和标准映射都能打开接入批次，只有已核实的治理批次可用于质控、脱敏和融合。
export function useNavigationBatch(id?: string, step?: string) {
  const { setNavigationBatch } = usePlatform();
  const { key } = useLocation();
  useLayoutEffect(() => {
    if (!id || !isSourceStep(step)) return;
    setNavigationBatch({key, id, step});
    return () => setNavigationBatch(undefined);
  }, [key, id, step, setNavigationBatch]);
}
