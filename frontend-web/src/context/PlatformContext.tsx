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
  setRuntimeMode: (mode: RuntimeConnectionMode) => void;
  probeBackend: () => Promise<void>;
  activeTenant: WorkspaceTenant;
  tenants: WorkspaceTenant[];
  switchTenant: (tenantId: string) => void;
  refreshTenants: () => void;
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

  useEffect(() => {
    const unsubscribe = governanceClient.subscribeMode((mode) => {
      setRuntimeModeState(mode);
    });
    return unsubscribe;
  }, []);

  const setRuntimeMode = useCallback(
    (mode: RuntimeConnectionMode) => {
      governanceClient.setRuntimeMode(mode);
      setRuntimeModeState(mode);
      notify(
        mode === "ONLINE"
          ? "已切换至在线模式（将请求 /api/v1 后端服务，异常时自动回退离线演示）"
          : "已切换至离线演示模式（使用本地内置医疗多模态数据集）",
        "info"
      );
    },
    [notify]
  );

  const probeBackend = useCallback(async () => {
    const res = await governanceClient.probeBackendConnectivity();
    setRuntimeModeState(governanceClient.getRuntimeMode());
    notify(res.message, res.online ? "success" : "warning");
  }, [notify]);

  const switchTenant = useCallback(
    (tenantId: string) => {
      governanceClient.setTenantId(tenantId);
      setActiveTenantId(tenantId);
      const found = governanceClient
        .getTenantsSnapshot()
        .find((item) => item.tenantId === tenantId);
      if (found) {
        notify(`当前工作空间已切换为：${found.hospitalName} (${found.tenantCode})`, "info");
      }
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

  const bumpRefresh = useCallback(() => {
    setRefreshTrigger((n) => n + 1);
  }, []);

  const activeTenant =
    tenants.find((t) => t.tenantId === activeTenantId) ?? tenants[0];

  return (
    <PlatformContext.Provider
      value={{
        runtimeMode,
        setRuntimeMode,
        probeBackend,
        activeTenant,
        tenants,
        switchTenant,
        refreshTenants,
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
