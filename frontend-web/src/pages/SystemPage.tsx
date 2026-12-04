import React, { useEffect, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import { StatusDot } from "../components/StatusDot";
import { ThroughputChart } from "../components/ThroughputChart";
import { usePlatform } from "../context/PlatformContext";
import { computeDemoSm3Hex } from "../mock/demoData";
import type { PlatformTaskRecord, Sm3AuditRecord, WorkspaceTenant } from "../types/cdm";

type SystemTab = "tenants" | "tasks" | "audit";

export const SystemPage: React.FC = () => {
  const {
    runtimeMode,
    setRuntimeMode,
    probeBackend,
    activeTenant,
    tenants,
    switchTenant,
    refreshTenants,
    notify,
    refreshTrigger,
  } = usePlatform();

  const [activeTab, setActiveTab] = useState<SystemTab>("tenants");
  const [probing, setProbing] = useState(false);

  const [tasks] = useState<PlatformTaskRecord[]>(() =>
    governanceClient.getPlatformTasksSnapshot()
  );
  const [auditLogs, setAuditLogs] = useState<Sm3AuditRecord[]>(() =>
    governanceClient.getAuditChainSnapshot()
  );
  const [auditVerifyMsg, setAuditVerifyMsg] = useState<{
    ok: boolean;
    detail: string;
  } | null>(null);

  // 编辑租户弹窗
  const [editingTenant, setEditingTenant] = useState<WorkspaceTenant | null>(null);
  const [editHospName, setEditHospName] = useState("");
  const [editDeployMode, setEditDeployMode] =
    useState<WorkspaceTenant["deployMode"]>("PRIVATE_XINCHUANG");
  const [editSm4Alias, setEditSm4Alias] = useState("");

  useEffect(() => {
    setAuditLogs(governanceClient.getAuditChainSnapshot());
  }, [refreshTrigger, activeTab]);

  const handleProbe = async () => {
    setProbing(true);
    try {
      await probeBackend();
    } finally {
      setProbing(false);
    }
  };

  const openEditTenant = (t: WorkspaceTenant) => {
    setEditingTenant(t);
    setEditHospName(t.hospitalName);
    setEditDeployMode(t.deployMode);
    setEditSm4Alias(t.sm4KeyAlias);
  };

  const handleSaveTenant = () => {
    if (!editingTenant || !editHospName.trim() || !editSm4Alias.trim()) {
      notify("医院名称与 SM4 密钥别名不能为空", "warning");
      return;
    }
    governanceClient.updateTenantConfig(editingTenant.tenantId, {
      hospitalName: editHospName.trim(),
      deployMode: editDeployMode,
      sm4KeyAlias: editSm4Alias.trim(),
    });
    refreshTenants();
    setAuditLogs(governanceClient.getAuditChainSnapshot());
    setEditingTenant(null);
    notify(`工作空间 ${editingTenant.tenantCode} 配置已更新并写入 SM3 审计链`, "success");
  };

  const handleVerifyAuditChain = () => {
    const latest = governanceClient.getAuditChainSnapshot();
    setAuditLogs(latest);
    let brokenAt: number | null = null;
    for (let i = 0; i < latest.length; i++) {
      const curr = latest[i];
      const expectedPrev = i === 0 ? "0".repeat(64) : latest[i - 1].currSm3Hash;
      const expectedCurr = computeDemoSm3Hex(
        `${expectedPrev}|${curr.auditId}|${curr.moduleCode}|${curr.actionName}|${curr.targetKey}|${curr.changePayload}`
      );
      if (curr.prevSm3Hash !== expectedPrev || curr.currSm3Hash !== expectedCurr) {
        brokenAt = curr.auditId;
        break;
      }
    }
    if (brokenAt === null) {
      setAuditVerifyMsg({
        ok: true,
        detail: `SM3 链式防篡改校验通过：全部 ${latest.length} 条审计记录前后哈希连续一致，未检出篡改迹象。`,
      });
      notify(`SM3 审计链完整性校验通过 (${latest.length}/${latest.length})`, "success");
    } else {
      setAuditVerifyMsg({
        ok: false,
        detail: `校验异常：AUDIT_ID=${brokenAt} 处检测到哈希链断裂。`,
      });
      notify(`SM3 审计链校验发现异常 (AUDIT_ID=${brokenAt})`, "danger");
    }
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">系统管理</h1>
          <p className="page-desc">
            多租户医院工作空间与信创 License 配置、后台治理任务中心监控，以及国密 SM3 链式防篡改安全审计。
          </p>
        </div>
        <div className="page-actions">
          <button
            type="button"
            className="btn"
            disabled={probing}
            onClick={handleProbe}
          >
            {probing ? "检测中..." : "检测后端 API 连通性"}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() =>
              setRuntimeMode(runtimeMode === "ONLINE" ? "OFFLINE_DEMO" : "ONLINE")
            }
          >
            切换为{runtimeMode === "ONLINE" ? "离线演示模式" : "在线模式"}
          </button>
        </div>
      </div>

      {/* 运行模式客观状态条 */}
      <div className={`inline-banner ${runtimeMode === "ONLINE" ? "info" : ""}`}>
        <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <StatusDot
            tone={runtimeMode === "ONLINE" ? "success" : "warning"}
            label={runtimeMode === "ONLINE" ? "当前运行状态：在线模式" : "当前运行状态：离线演示模式"}
          />
          <span className="text-secondary">
            API 基址 <span className="mono">{governanceClient.getBaseUrl()}</span> · 请求头{" "}
            <span className="mono">X-LingShu-Tenant: {activeTenant.tenantId}</span>
          </span>
        </div>
        <span className="text-muted">
          {runtimeMode === "ONLINE"
            ? "所有操作优先请求生产后端，如遇网络不可达自动回退本地演示数据"
            : "当前使用本地模拟医疗多模态数据集，支持完整交互与 SM3 演示审计"}
        </span>
      </div>

      <div className="tab-bar">
        <button
          type="button"
          className={`tab-btn${activeTab === "tenants" ? " active" : ""}`}
          onClick={() => setActiveTab("tenants")}
        >
          工作空间与租户配置
          <span className="tab-count">{tenants.length}</span>
        </button>
        <button
          type="button"
          className={`tab-btn${activeTab === "tasks" ? " active" : ""}`}
          onClick={() => setActiveTab("tasks")}
        >
          平台任务中心概览
          <span className="tab-count">{tasks.length}</span>
        </button>
        <button
          type="button"
          className={`tab-btn${activeTab === "audit" ? " active" : ""}`}
          onClick={() => setActiveTab("audit")}
        >
          SM3 链式审计日志
          <span className="tab-count">{auditLogs.length}</span>
        </button>
      </div>

      {activeTab === "tenants" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">医院多租户工作空间与国密密钥配置 (SYS_WORKSPACE_TENANT)</h2>
              <span className="panel-subtitle">支持院内自用、信创私有化交付与区域多中心协作模式</span>
            </div>
          </div>
          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>租户编码 / ID</th>
                    <th>医疗机构名称</th>
                    <th>部署模式</th>
                    <th>SM4 密钥别名</th>
                    <th>硬件指纹签名</th>
                    <th>License 有效期</th>
                    <th>状态</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {tenants.map((t) => {
                    const isCurrent = t.tenantId === activeTenant.tenantId;
                    return (
                      <tr key={t.tenantId}>
                        <td>
                          <div className="mono" style={{ fontWeight: 500 }}>
                            {t.tenantCode}
                          </div>
                          <div className="mono text-muted" style={{ fontSize: 11 }}>
                            {t.tenantId}
                          </div>
                        </td>
                        <td>
                          <div style={{ fontWeight: 500 }}>
                            {t.hospitalName}{" "}
                            {isCurrent && <span className="neutral-chip">当前工作空间</span>}
                          </div>
                          <div className="mono text-muted" style={{ fontSize: 11 }}>
                            机构码: {t.orgCode}
                          </div>
                        </td>
                        <td className="mono">{t.deployMode}</td>
                        <td className="mono">{t.sm4KeyAlias}</td>
                        <td className="mono text-secondary">{t.licenseFingerprint}</td>
                        <td className="mono">{t.expireAt.slice(0, 10)}</td>
                        <td>
                          <StatusDot
                            tone={
                              t.status === "ACTIVE"
                                ? "success"
                                : t.status === "EXPIRING_SOON"
                                  ? "warning"
                                  : "danger"
                            }
                            label={
                              t.status === "ACTIVE"
                                ? "授权有效"
                                : t.status === "EXPIRING_SOON"
                                  ? "即将到期"
                                  : "已停用"
                            }
                          />
                        </td>
                        <td>
                          <div style={{ display: "flex", gap: 8 }}>
                            {!isCurrent && (
                              <button
                                type="button"
                                className="btn-link"
                                onClick={() => switchTenant(t.tenantId)}
                              >
                                切换空间
                              </button>
                            )}
                            <button
                              type="button"
                              className="btn-link"
                              onClick={() => openEditTenant(t)}
                            >
                              编辑配置
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {activeTab === "tasks" && (
        <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <div className="panel" style={{ marginBottom: 0 }}>
            <div className="panel-header">
              <div>
                <h2 className="panel-title">近 7 日贴源入湖与多模态事件融合吞吐趋势</h2>
                <span className="panel-subtitle">统计口径：Doris ods_unified_staging_event 与 cdm_episode_fusion</span>
              </div>
            </div>
            <div className="panel-body">
              <ThroughputChart />
            </div>
          </div>

          <div className="panel" style={{ marginBottom: 0 }}>
            <div className="panel-header">
              <div>
                <h2 className="panel-title">后台调度与算力任务执行概览</h2>
                <span className="panel-subtitle">统一监控 SeaTunnel / DolphinScheduler / vLLM-Ascend / Doris 作业</span>
              </div>
            </div>
            <div className="panel-body-flush">
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>任务编号</th>
                      <th>任务名称</th>
                      <th>模块</th>
                      <th>执行引擎</th>
                      <th>进度</th>
                      <th>处理记录数</th>
                      <th>耗时</th>
                      <th>状态</th>
                      <th>触发主体</th>
                    </tr>
                  </thead>
                  <tbody>
                    {tasks.map((task) => (
                      <tr key={task.taskId}>
                        <td className="mono">{task.taskId}</td>
                        <td style={{ fontWeight: 500 }}>{task.taskName}</td>
                        <td>
                          <span className="neutral-chip">{task.moduleCode}</span>
                        </td>
                        <td className="mono text-secondary">{task.engine}</td>
                        <td>
                          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                            <span className="progress-track">
                              <span
                                className="progress-fill"
                                style={{ width: `${task.progressPct}%` }}
                              />
                            </span>
                            <span className="mono">{task.progressPct}%</span>
                          </div>
                        </td>
                        <td className="mono">{task.processedRows.toLocaleString()}</td>
                        <td className="mono">{task.durationSec}s</td>
                        <td>
                          <StatusDot
                            tone={
                              task.status === "SUCCESS"
                                ? "success"
                                : task.status === "RUNNING"
                                  ? "info"
                                  : task.status === "WARNING"
                                    ? "warning"
                                    : "danger"
                            }
                            label={
                              task.status === "SUCCESS"
                                ? "已完成"
                                : task.status === "RUNNING"
                                  ? "运行中"
                                  : task.status === "WARNING"
                                    ? "部分告警"
                                    : "执行失败"
                            }
                          />
                        </td>
                        <td className="text-secondary">{task.operatorId}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </div>
      )}

      {activeTab === "audit" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">国密 SM3 链式防篡改安全审计日志 (SYS_AUDIT_CHAIN)</h2>
              <span className="panel-subtitle">每条记录的当前哈希均串联前序记录哈希，任何篡改均可立即检出</span>
            </div>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={handleVerifyAuditChain}
            >
              校验全链 SM3 完整性
            </button>
          </div>
          <div className="panel-body">
            {auditVerifyMsg && (
              <div className={`inline-banner ${auditVerifyMsg.ok ? "info" : "danger"}`}>
                <span>{auditVerifyMsg.detail}</span>
              </div>
            )}
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>审计 ID</th>
                    <th>业务模块</th>
                    <th>操作事件</th>
                    <th>目标主键</th>
                    <th>操作人</th>
                    <th>变更摘要</th>
                    <th>前序 SM3 哈希</th>
                    <th>当前 SM3 哈希</th>
                    <th>记录时间</th>
                  </tr>
                </thead>
                <tbody>
                  {[...auditLogs].reverse().map((log) => (
                    <tr key={log.auditId}>
                      <td className="mono">{log.auditId}</td>
                      <td>
                        <span className="neutral-chip">{log.moduleCode}</span>
                      </td>
                      <td className="mono">{log.actionName}</td>
                      <td className="mono">{log.targetKey}</td>
                      <td>{log.operatorId}</td>
                      <td className="mono text-secondary" style={{ maxWidth: 220, wordBreak: "break-all" }}>
                        {log.changePayload}
                      </td>
                      <td className="mono text-muted" title={log.prevSm3Hash}>
                        {log.prevSm3Hash.slice(0, 12)}...
                      </td>
                      <td className="mono text-primary-blue" title={log.currSm3Hash}>
                        {log.currSm3Hash.slice(0, 12)}...
                      </td>
                      <td className="mono text-secondary">{log.createdAt}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* 编辑工作空间 Modal */}
      {editingTenant && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="编辑工作空间配置"
          onClick={(e) => {
            if (e.target === e.currentTarget) setEditingTenant(null);
          }}
        >
          <div className="modal-box">
            <div className="modal-header">
              <h3 className="modal-title">编辑租户工作空间 ({editingTenant.tenantCode})</h3>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setEditingTenant(null)}
              >
                关闭
              </button>
            </div>
            <div className="modal-body">
              <div className="form-grid" style={{ gap: 12 }}>
                <div className="field-group">
                  <label className="field-label">医疗机构名称</label>
                  <input
                    type="text"
                    value={editHospName}
                    onChange={(e) => setEditHospName(e.target.value)}
                  />
                </div>
                <div className="form-grid form-grid-2">
                  <div className="field-group">
                    <label className="field-label">部署形态</label>
                    <select
                      value={editDeployMode}
                      onChange={(e) =>
                        setEditDeployMode(e.target.value as WorkspaceTenant["deployMode"])
                      }
                    >
                      <option value="PRIVATE_XINCHUANG">PRIVATE_XINCHUANG (信创私有化)</option>
                      <option value="SELF_USE">SELF_USE (院内自用)</option>
                      <option value="MULTICENTER_SAAS">MULTICENTER_SAAS (多中心协作)</option>
                    </select>
                  </div>
                  <div className="field-group">
                    <label className="field-label">租户国密 SM4 密钥别名</label>
                    <input
                      type="text"
                      value={editSm4Alias}
                      onChange={(e) => setEditSm4Alias(e.target.value)}
                    />
                  </div>
                </div>
              </div>
            </div>
            <div className="modal-footer">
              <button
                type="button"
                className="btn"
                onClick={() => setEditingTenant(null)}
              >
                取消
              </button>
              <button type="button" className="btn btn-primary" onClick={handleSaveTenant}>
                保存配置
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
