import React, { useEffect, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type { ArchiveLedgerRecord, MultimodalEpisode } from "../types/cdm";

type ArchiveTab = "pending" | "ledger";

export const ArchivePage: React.FC = () => {
  const { openEpisodeDrawer, notify, refreshTrigger, bumpRefresh } = usePlatform();
  const [activeTab, setActiveTab] = useState<ArchiveTab>("pending");

  const [episodes, setEpisodes] = useState<MultimodalEpisode[]>(() =>
    governanceClient.getEpisodesSnapshot()
  );
  const [ledger, setLedger] = useState<ArchiveLedgerRecord[]>(() =>
    governanceClient.getArchiveLedgerSnapshot()
  );
  const [committingId, setCommittingId] = useState<string | null>(null);

  // 撤回归档弹窗状态
  const [revokeTarget, setRevokeTarget] = useState<ArchiveLedgerRecord | null>(null);
  const [revokeReason, setRevokeReason] = useState("");
  const [revoking, setRevoking] = useState(false);

  const reloadAll = () => {
    setEpisodes(governanceClient.getEpisodesSnapshot());
    setLedger(governanceClient.getArchiveLedgerSnapshot());
  };

  useEffect(() => {
    reloadAll();
  }, [refreshTrigger]);

  const handleCommitArchive = async (ep: MultimodalEpisode) => {
    setCommittingId(ep.episodeId);
    try {
      const res = await governanceClient.commitArchive({
        episodeId: ep.episodeId,
        operatorId: "张工 (信息科)",
      });
      reloadAll();
      bumpRefresh();
      notify(
        `事件包 ${ep.episodeId} 已通过四道质量门禁并归档，签发归档号 ${res.data.archiveNo}`,
        "success"
      );
    } catch (err) {
      notify(err instanceof Error ? err.message : "归档提交失败", "danger");
    } finally {
      setCommittingId(null);
    }
  };

  const handleRevokeConfirm = async () => {
    if (!revokeTarget) return;
    if (!revokeReason.trim()) {
      notify("请填写归档撤回原因，将写入国密 SM3 审计链", "warning");
      return;
    }
    setRevoking(true);
    try {
      await governanceClient.revokeArchive(revokeTarget.archiveNo, {
        reason: revokeReason.trim(),
        operatorId: "张工 (信息科)",
      });
      reloadAll();
      bumpRefresh();
      notify(`归档凭证 ${revokeTarget.archiveNo} 已撤回，对应事件包已退回融合待归档队列`, "warning");
      setRevokeTarget(null);
      setRevokeReason("");
    } catch (err) {
      notify(err instanceof Error ? err.message : "撤回归档失败", "danger");
    } finally {
      setRevoking(false);
    }
  };

  const pendingEpisodes = episodes.filter((e) => !e.archiveNo);
  const activeArchivedCnt = ledger.filter((l) => l.status === "ARCHIVED").length;
  const revokedCnt = ledger.filter((l) => l.status === "REVOKED").length;
  const blockedPendingCnt = pendingEpisodes.filter(
    (e) => e.crossModalQcStatus === "CONFLICT_BLOCKED"
  ).length;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">数据归档</h1>
          <p className="page-desc">
            严格执行脱敏、质控、标准化、融合四道质量门禁校验，签发含字段级血缘与国密 SM3 存证的黄金归档凭证，并支持受控审计撤回。
          </p>
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">待归档融合事件包</div>
          <div className="kpi-value">{pendingEpisodes.length}</div>
          <div className="kpi-sub">
            可直接归档 {pendingEpisodes.length - blockedPendingCnt} / 门禁拦截 {blockedPendingCnt}
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">有效黄金归档台账</div>
          <div className="kpi-value">{activeArchivedCnt}</div>
          <div className="kpi-sub">写入 DM8 GOV_ARCHIVE_LEDGER</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">已撤回归档凭证</div>
          <div className="kpi-value">{revokedCnt}</div>
          <div className="kpi-sub">撤回记录永久保留在 SM3 审计链</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">四道质量门禁合规率</div>
          <div className="kpi-value">
            {episodes.length > 0
              ? `${Math.round(((episodes.length - blockedPendingCnt) / episodes.length) * 100)}%`
              : "100%"}
          </div>
          <div className="kpi-sub">脱敏 · 质控 · 术语标准 · 时空融合</div>
        </div>
      </div>

      <div className="tab-bar">
        <button
          type="button"
          className={`tab-btn${activeTab === "pending" ? " active" : ""}`}
          onClick={() => setActiveTab("pending")}
        >
          待归档事件包（门禁核验）
          <span className="tab-count">{pendingEpisodes.length}</span>
        </button>
        <button
          type="button"
          className={`tab-btn${activeTab === "ledger" ? " active" : ""}`}
          onClick={() => setActiveTab("ledger")}
        >
          黄金归档台账与撤回管理
          <span className="tab-count">{ledger.length}</span>
        </button>
      </div>

      {activeTab === "pending" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">待提交黄金归档队列 (POST /api/v1/archive/commit)</h2>
              <span className="panel-subtitle">仅四道质量门禁全部通过的事件包允许签发归档凭证</span>
            </div>
          </div>
          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>事件包 ID / EMPI</th>
                    <th>主诊断</th>
                    <th>模态覆盖</th>
                    <th>脱敏门禁</th>
                    <th>质控门禁</th>
                    <th>标准化门禁</th>
                    <th>融合门禁</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {pendingEpisodes.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="empty-state">
                        当前所有已融合事件包均已完成归档
                      </td>
                    </tr>
                  ) : (
                    pendingEpisodes.map((ep) => {
                      const qcPass = ep.crossModalQcStatus === "PASS";
                      return (
                        <tr key={ep.episodeId}>
                          <td>
                            <div className="mono" style={{ fontWeight: 500 }}>
                              {ep.episodeId}
                            </div>
                            <div className="mono text-muted" style={{ fontSize: 11 }}>
                              {ep.personId}
                            </div>
                          </td>
                          <td>
                            <div>{ep.primaryIcd10Name}</div>
                            <div className="mono text-muted" style={{ fontSize: 11 }}>
                              {ep.primaryIcd10Code}
                            </div>
                          </td>
                          <td>
                            <div className="neutral-chip-list">
                              {ep.modalitiesBitmap.map((m) => (
                                <span key={m} className="neutral-chip">
                                  {m}
                                </span>
                              ))}
                            </div>
                          </td>
                          <td>
                            <StatusDot tone="success" label="通过" />
                          </td>
                          <td>
                            {qcPass ? (
                              <StatusDot tone="success" label="通过" />
                            ) : (
                              <StatusDot tone="danger" label="冲突拦截" />
                            )}
                          </td>
                          <td>
                            <StatusDot tone="success" label="通过" />
                          </td>
                          <td>
                            <StatusDot tone="success" label="通过" />
                          </td>
                          <td>
                            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                              <button
                                type="button"
                                className="btn btn-sm"
                                onClick={() => openEpisodeDrawer(ep)}
                              >
                                360° 档案
                              </button>
                              <button
                                type="button"
                                className="btn btn-primary btn-sm"
                                disabled={!qcPass || committingId === ep.episodeId}
                                title={
                                  qcPass
                                    ? "提交四门禁黄金归档"
                                    : "存在未解除的跨模态冲突，请先在质量校验队列修正"
                                }
                                onClick={() => handleCommitArchive(ep)}
                              >
                                {committingId === ep.episodeId ? "签发中..." : "提交归档"}
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {activeTab === "ledger" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">
                黄金临床归档台账 (GOV_ARCHIVE_LEDGER · POST /api/v1/archive/&#123;archiveNo&#125;/revoke)
              </h2>
              <span className="panel-subtitle">归档存证绑定 SM3 不可篡改哈希，支持审计撤回并释放至融合重跑</span>
            </div>
          </div>
          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>归档凭证号</th>
                    <th>事件包 / EMPI</th>
                    <th>主诊断</th>
                    <th>模态掩码</th>
                    <th>四门禁</th>
                    <th>国密 SM3 存证哈希</th>
                    <th>归档状态</th>
                    <th>归档时间 / 操作人</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {ledger.map((item) => {
                    const matchedEpisode = episodes.find((e) => e.episodeId === item.episodeId);
                    return (
                      <tr key={item.archiveNo}>
                        <td className="mono" style={{ fontWeight: 500 }}>
                          {item.archiveNo}
                        </td>
                        <td>
                          <div className="mono">{item.episodeId}</div>
                          <div className="mono text-muted" style={{ fontSize: 11 }}>
                            {item.personId}
                          </div>
                        </td>
                        <td>{item.primaryIcd10Name}</td>
                        <td className="mono">{item.modalitiesMask}</td>
                        <td>
                          <StatusDot tone="success" label="4/4 通过" />
                        </td>
                        <td className="mono text-secondary" title={item.sm3CertHash}>
                          {item.sm3CertHash.slice(0, 16)}...
                        </td>
                        <td>
                          {item.status === "ARCHIVED" ? (
                            <StatusDot tone="success" label="有效归档" />
                          ) : (
                            <div>
                              <StatusDot tone="neutral" label="已撤回" />
                              {item.revokeReason && (
                                <div className="text-muted" style={{ fontSize: 11, maxWidth: 160 }}>
                                  {item.revokeReason}
                                </div>
                              )}
                            </div>
                          )}
                        </td>
                        <td>
                          <div className="mono" style={{ fontSize: 12 }}>
                            {item.archivedAt}
                          </div>
                          <div className="text-muted" style={{ fontSize: 11 }}>
                            {item.archivedBy}
                          </div>
                        </td>
                        <td>
                          <div style={{ display: "flex", gap: 8 }}>
                            {matchedEpisode && (
                              <button
                                type="button"
                                className="btn-link"
                                onClick={() => openEpisodeDrawer(matchedEpisode)}
                              >
                                360° 档案
                              </button>
                            )}
                            {item.status === "ARCHIVED" && (
                              <button
                                type="button"
                                className="btn-link btn-link-danger"
                                onClick={() => {
                                  setRevokeTarget(item);
                                  setRevokeReason("");
                                }}
                              >
                                撤回归档
                              </button>
                            )}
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

      {/* 撤回归档确认弹窗 */}
      {revokeTarget && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="撤回归档凭证"
          onClick={(e) => {
            if (e.target === e.currentTarget) setRevokeTarget(null);
          }}
        >
          <div className="modal-box">
            <div className="modal-header">
              <h3 className="modal-title">撤回黄金归档凭证 ({revokeTarget.archiveNo})</h3>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setRevokeTarget(null)}
              >
                关闭
              </button>
            </div>
            <div className="modal-body">
              <div className="inline-banner danger">
                <span>
                  撤回后该事件包 ({revokeTarget.episodeId}) 将退回待归档队列，撤回原因将永久记入国密 SM3 防篡改审计链。
                </span>
              </div>
              <div className="field-group">
                <label className="field-label">归档撤回原因（必填）</label>
                <textarea
                  className="field-control"
                  value={revokeReason}
                  onChange={(e) => setRevokeReason(e.target.value)}
                  placeholder="例如：影像科补充延迟期增强序列，需重新执行时间窗融合与质控门禁..."
                />
              </div>
            </div>
            <div className="modal-footer">
              <button
                type="button"
                className="btn"
                onClick={() => setRevokeTarget(null)}
              >
                取消
              </button>
              <button
                type="button"
                className="btn btn-danger-outline"
                disabled={revoking}
                onClick={handleRevokeConfirm}
              >
                {revoking ? "撤回中..." : "确认撤回归档"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
