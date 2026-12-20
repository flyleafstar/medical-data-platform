import React from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { usePlatform } from "../context/PlatformContext";
import { Episode360Drawer } from "./Episode360Drawer";
import {
  IconAnnotation,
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
import { StatusDot } from "./StatusDot";

interface NavItemConfig {
  path: string;
  label: string;
  group: "PIPELINE" | "ASSET" | "PLATFORM";
  icon: React.ReactNode;
}

const NAV_ITEMS: NavItemConfig[] = [
  { path: "/ingestion", label: "数据接入", group: "PIPELINE", icon: <IconIngestion /> },
  { path: "/privacy", label: "隐私保护", group: "PIPELINE", icon: <IconPrivacy /> },
  { path: "/quality", label: "质量校验", group: "PIPELINE", icon: <IconQuality /> },
  { path: "/governance", label: "数据治理", group: "PIPELINE", icon: <IconGovernance /> },
  { path: "/fusion", label: "数据融合", group: "ASSET", icon: <IconFusion /> },
  { path: "/annotation", label: "临床标注", group: "ASSET", icon: <IconAnnotation /> },
  { path: "/archive", label: "数据归档", group: "ASSET", icon: <IconArchive /> },
  { path: "/datasets", label: "科研数据集", group: "ASSET", icon: <IconDataset /> },
  { path: "/search", label: "数据检索", group: "ASSET", icon: <IconSearch /> },
  { path: "/system", label: "系统管理", group: "PLATFORM", icon: <IconSystem /> },
];

export const Layout: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const location = useLocation();
  const navigate = useNavigate();
  const { runtimeMode, activeTenant, tenants, switchTenant, toasts } = usePlatform();

  const currentNav =
    NAV_ITEMS.find((item) => location.pathname.startsWith(item.path)) ?? NAV_ITEMS[0];

  const renderGroup = (group: NavItemConfig["group"], title: string) => (
    <React.Fragment key={group}>
      <div className="sidebar-group-label">{title}</div>
      {NAV_ITEMS.filter((n) => n.group === group).map((item) => (
        <NavLink
          key={item.path}
          to={item.path}
          className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}
        >
          <span className="nav-icon">{item.icon}</span>
          <span>{item.label}</span>
        </NavLink>
      ))}
    </React.Fragment>
  );

  return (
    <div className="app-shell">
      <aside className="app-sidebar">
        <div className="sidebar-brand">
          <div className="brand-mark">LS</div>
          <div className="brand-title-group">
            <span className="brand-title">临床科研数据平台</span>
            <span className="brand-sub">WS/T 445 · OMOP MI-CDM</span>
          </div>
        </div>

        <nav className="sidebar-nav" aria-label="主模块导航">
          {renderGroup("PIPELINE", "采集与治理管道")}
          {renderGroup("ASSET", "融合标注与数据集")}
          {renderGroup("PLATFORM", "平台与安全审计")}
        </nav>

        <div className="sidebar-footer">
          <div>SQLite / DM8 · Doris · Qwen3</div>
          <div className="mono">v1.1.0-research</div>
        </div>
      </aside>

      <div className="app-main">
        <header className="app-topbar">
          <div className="breadcrumb" aria-label="面包屑导航">
            <span className="breadcrumb-root">多模态科研库</span>
            <span className="breadcrumb-sep">/</span>
            <span className="breadcrumb-current">{currentNav.label}</span>
          </div>

          <div className="topbar-right">
            <button
              type="button"
              className="topbar-meta-chip topbar-meta-btn"
              title="点击查看后端运行状态或切换在线/离线模式"
              onClick={() => navigate("/system")}
            >
              <StatusDot
                tone={runtimeMode === "ONLINE" ? "success" : "warning"}
                label={runtimeMode === "ONLINE" ? "在线科研库" : "离线演示模式"}
              />
            </button>

            <label className="topbar-db-picker" title={`当前科研库 ID: ${activeTenant?.tenantId ?? ""}`}>
              <select
                className="topbar-db-select"
                aria-label="切换科研数据库"
                value={activeTenant?.tenantId ?? ""}
                onChange={(e) => {
                  void switchTenant(e.target.value);
                }}
              >
                {tenants.map((t) => (
                  <option key={t.tenantId} value={t.tenantId}>
                    {t.tenantCode} · {t.hospitalName}
                    {typeof t.caseCount === "number" ? ` (${t.caseCount}例)` : ""}
                  </option>
                ))}
              </select>
            </label>

            <div className="topbar-operator">
              <span>{activeTenant?.ownerName || "林主治医师"}</span>
            </div>
          </div>
        </header>

        <main className="app-content">{children}</main>
      </div>

      <Episode360Drawer />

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
