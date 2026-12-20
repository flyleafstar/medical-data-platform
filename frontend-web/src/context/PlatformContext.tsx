import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import type { MultimodalEpisode, RuntimeConnectionMode, WorkspaceTenant } from "../types/cdm";

export interface ToastMessage {
  id: number;
  text: string;
  tone: "info" | "success" | "warning" | "danger";
}

interface PlatformContextValue {
  runtimeMode: RuntimeConnectionMode;
  bootstrapped: boolean;
  setRuntimeMode: (mode: RuntimeConnectionMode) => void;
  probeBackend: () => Promise<void>;
  activeTenant: WorkspaceTenant;
  tenants: WorkspaceTenant[];
  switchTenant: (tenantId: string) => Promise<void>;
  createWorkspace: (payload: {
    hospitalName: string;
    ownerName: string;
    description: string;
    withSampleCases: boolean;
  }) => Promise<WorkspaceTenant>;
  refreshTenants: () => void;
  syncFromBackend: () => Promise<void>;
  toasts: ToastMessage[];
  notify: (text: string, tone?: ToastMessage["tone"]) => void;
  drawerEpisode: MultimodalEpisode | null;
  openEpisodeDrawer: (episode: MultimodalEpisode) => void;
  closeEpisodeDrawer: () => void;
  refreshTrigger: number;
  bumpRefresh: () => void;
}

const PlatformContext = createContext<PlatformContextValue | null>(null);

export const PlatformProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [runtimeMode, setRuntimeModeState] = useState<RuntimeConnectionMode>(
    governanceClient.getRuntimeMode()
  );
  const [bootstrapped, setBootstrapped] = useState(false);
  const [tenants, setTenants] = useState<WorkspaceTenant[]>(() =>
    governanceClient.getTenantsSnapshot()
  );
  const [activeTenantId, setActiveTenantId] = useState<string>(governanceClient.getTenantId());
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const [drawerEpisode, setDrawerEpisode] = useState<MultimodalEpisode | null>(null);
  const [refreshTrigger, setRefreshTrigger] = useState<number>(0);

  const notify = useCallback((text: string, tone: ToastMessage["tone"] = "info") => {
    const id = Date.now() + Math.floor(Math.random() * 1000);
    setToasts((prev) => [...prev.slice(-3), { id, text, tone }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((item) => item.id !== id));
    }, 3600);
  }, []);

  const bumpRefresh = useCallback(() => {
    setRefreshTrigger((n) => n + 1);
  }, []);

  const syncFromBackend = useCallback(async () => {
    await governanceClient.bootstrapFromBackend(governanceClient.getTenantId());
    setRuntimeModeState(governanceClient.getRuntimeMode());
    setTenants(governanceClient.getTenantsSnapshot());
    setActiveTenantId(governanceClient.getTenantId());
    setRefreshTrigger((n) => n + 1);
  }, []);

  useEffect(() => {
    const unsubscribe = governanceClient.subscribeMode((mode) => {
      setRuntimeModeState(mode);
    });
    // 启动自动探测本地持久化科研库后端（在线模式优先）
    void governanceClient.bootstrapFromBackend().then(() => {
      setRuntimeModeState(governanceClient.getRuntimeMode());
      setTenants(governanceClient.getTenantsSnapshot());
      setActiveTenantId(governanceClient.getTenantId());
      setBootstrapped(true);
      setRefreshTrigger((n) => n + 1);
    });
    return unsubscribe;
  }, []);

  const setRuntimeMode = useCallback(
    (mode: RuntimeConnectionMode) => {
      governanceClient.setRuntimeMode(mode);
      setRuntimeModeState(mode);
      if (mode === "ONLINE") {
        void syncFromBackend();
      }
      notify(
        mode === "ONLINE"
          ? "已切换至在线科研库模式（SQLite 实时持久化）"
          : "已切换至离线演示模式",
        "info"
      );
    },
    [notify, syncFromBackend]
  );

  const probeBackend = useCallback(async () => {
    const res = await governanceClient.probeBackendConnectivity();
    setRuntimeModeState(governanceClient.getRuntimeMode());
    setTenants(governanceClient.getTenantsSnapshot());
    setActiveTenantId(governanceClient.getTenantId());
    setRefreshTrigger((n) => n + 1);
    notify(res.message, res.online ? "success" : "warning");
  }, [notify]);

  const switchTenant = useCallback(
    async (tenantId: string) => {
      governanceClient.setTenantId(tenantId);
      setActiveTenantId(tenantId);
      if (governanceClient.getRuntimeMode() === "ONLINE") {
        await governanceClient.bootstrapFromBackend(tenantId);
        setTenants(governanceClient.getTenantsSnapshot());
      }
      setRefreshTrigger((n) => n + 1);
      const found = governanceClient
        .getTenantsSnapshot()
        .find((item) => item.tenantId === tenantId);
      if (found) {
        notify(`已切换科研数据库：${found.hospitalName}`, "info");
      }
    },
    [notify]
  );

  const createWorkspace = useCallback(
    async (payload: {
      hospitalName: string;
      ownerName: string;
      description: string;
      withSampleCases: boolean;
    }) => {
      const res = await governanceClient.createResearchWorkspace(payload);
      setTenants(governanceClient.getTenantsSnapshot());
      setActiveTenantId(res.data.tenantId);
      setRefreshTrigger((n) => n + 1);
      notify(`已新建并切换到科研数据库「${res.data.hospitalName}」`, "success");
      return res.data;
    },
    [notify]
  );

  const refreshTenants = useCallback(() => {
    setTenants(governanceClient.getTenantsSnapshot());
  }, []);

  const openEpisodeDrawer = useCallback((episode: MultimodalEpisode) => {
    setDrawerEpisode(episode);
  }, []);

  const closeEpisodeDrawer = useCallback(() => {
    setDrawerEpisode(null);
  }, []);

  // 每次数据刷新时同步更新已打开的 360 抽屉
  useEffect(() => {
    if (!drawerEpisode) return;
    const latest = governanceClient
      .getEpisodesSnapshot()
      .find((e) => e.episodeId === drawerEpisode.episodeId);
    if (latest) {
      setDrawerEpisode(latest);
    }
  }, [refreshTrigger]); // eslint-disable-line react-hooks/exhaustive-deps

  const activeTenant =
    tenants.find((t) => t.tenantId === activeTenantId) ?? tenants[0];

  return (
    <PlatformContext.Provider
      value={{
        runtimeMode,
        bootstrapped,
        setRuntimeMode,
        probeBackend,
        activeTenant,
        tenants,
        switchTenant,
        createWorkspace,
        refreshTenants,
        syncFromBackend,
        toasts,
        notify,
        drawerEpisode,
        openEpisodeDrawer,
        closeEpisodeDrawer,
        refreshTrigger,
        bumpRefresh,
      }}
    >
      {children}
    </PlatformContext.Provider>
  );
};

export function usePlatform(): PlatformContextValue {
  const ctx = useContext(PlatformContext);
  if (!ctx) {
    throw new Error("usePlatform must be used within PlatformProvider");
  }
  return ctx;
}
