import React, { useEffect, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type {
  DicomDeidRecord,
  EmpiMasterRecord,
  VaultApprovalRecord,
} from "../types/cdm";

type PrivacyTab = "vault" | "empi" | "dicom";

const PURPOSE_LABELS: Record<VaultApprovalRecord["purposeType"], string> = {
  CRITICAL_CALLBACK: "临床危急值召回",
  ETHICS_AUDIT: "科研伦理抽检",
  LEGAL_COMPLIANCE: "医疗质控与合规核查",
};

export const PrivacyPage: React.FC = () => {
  const { notify, refreshTrigger, bumpRefresh } = usePlatform();
  const [activeTab, setActiveTab] = useState<PrivacyTab>("vault");

  const [approvals, setApprovals] = useState<VaultApprovalRecord[]>([]);
  const [empiList, setEmpiList] = useState<EmpiMasterRecord[]>(() =>
    governanceClient.getEmpiSnapshot()
  );
  const [dicomList, setDicomList] = useState<DicomDeidRecord[]>(() =>
    governanceClient.getDicomDeidSnapshot()
  );

  const [empiFilter, setEmpiFilter] = useState<string>("ALL");
  const [modalOpen, setModalOpen] = useState(false);

  // 新建 Vault 申请表单
  const [reqPersonId, setReqPersonId] = useState("EMPI_8F3A91C201");
  const [reqPurpose, setReqPurpose] =
    useState<VaultApprovalRecord["purposeType"]>("CRITICAL_CALLBACK");
  const [reqDept, setReqDept] = useState("胸外科");
  const [reqReason, setReqReason] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const loadApprovals = async () => {
    const res = await governanceClient.listVaultApprovals();
    setApprovals(res.data);
  };

  useEffect(() => {
    void loadApprovals();
    setEmpiList(governanceClient.getEmpiSnapshot());
    setDicomList(governanceClient.getDicomDeidSnapshot());
  }, [refreshTrigger]);

  const handleCreateApproval = async () => {
    if (!reqPersonId.trim() || !reqReason.trim()) {
      notify("请填写目标 EMPI 与临床复原申请事由", "warning");
      return;
    }
    setSubmitting(true);
    try {
      const res = await governanceClient.submitVaultApprovalAction({
        action: "CREATE",
        personId: reqPersonId.trim(),
        purposeType: reqPurpose,
        applicantDept: reqDept,
        reason: reqReason.trim(),
        operatorId: "张工 (信息科)",
      });
      await loadApprovals();
      setModalOpen(false);
      setReqReason("");
      notify(`Vault 双人审批单已发起：${res.data.approvalId}`, "success");
    } finally {
      setSubmitting(false);
    }
  };

  const handleApprovalDecision = async (
    approvalId: string,
    action: "APPROVE_FIRST" | "APPROVE_SECOND" | "REJECT"
  ) => {
    await governanceClient.submitVaultApprovalAction({
      action,
      approvalId,
      operatorId:
        action === "APPROVE_FIRST"
          ? "周安全员 (信息科)"
          : action === "APPROVE_SECOND"
            ? "赵处长 (医务处)"
            : "审批复核人",
    });
    await loadApprovals();
    notify(
      action === "APPROVE_FIRST"
        ? `审批单 ${approvalId} 已通过一审，流转至二审复核`
        : action === "APPROVE_SECOND"
          ? `审批单 ${approvalId} 双人审批通过，院端前置机已签发限时只读解密令牌`
          : `审批单 ${approvalId} 已驳回`,
      action === "REJECT" ? "warning" : "success"
    );
  };

  const handleEmpiReview = async (
    personId: string,
    status: EmpiMasterRecord["reviewStatus"],
    _note: string
  ) => {
    const updated = await governanceClient.reviewEmpiAsync(personId, status);
    setEmpiList(updated);
    bumpRefresh();
    notify(`主索引 ${personId} 复核状态已更新为 ${status}`, "success");
  };

  const handleReverifyDicom = (recordId: string) => {
    const updated = governanceClient.reverifyDicomDeid(recordId);
    setDicomList(updated);
    notify(`DICOM 脱敏记录 ${recordId} 已完成 Tag 擦除与像素 OCR 复检`, "success");
  };

  const filteredEmpi =
    empiFilter === "ALL"
      ? empiList
      : empiList.filter((item) => item.reviewStatus === empiFilter);

  const pendingApprovalsCnt = approvals.filter(
    (a) => a.status === "PENDING_FIRST" || a.status === "PENDING_SECOND"
  ).length;
  const grayZoneCnt = empiList.filter((e) => e.reviewStatus === "PENDING_SPLIT_CHECK").length;
  const dicomVerifiedCnt = dicomList.filter((d) => d.status === "VERIFIED").length;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">隐私保护</h1>
          <p className="page-desc">
            院端物理隔离 Vault 身份复原双人审批、跨模态 EMPI 伪匿名主索引灰区复核，以及 PACS DICOM 头部与烧录像素脱敏核验。
          </p>
        </div>
        <div className="page-actions">
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => setModalOpen(true)}
          >
            发起 Vault 复原申请
          </button>
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">待处理 Vault 双人审批</div>
          <div className="kpi-value">{pendingApprovalsCnt}</div>
          <div className="kpi-sub">累计工单 {approvals.length} 条 · SM4 隔离加密</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">EMPI 患者主索引总数</div>
          <div className="kpi-value">{empiList.length}</div>
          <div className="kpi-sub">全部启用保距日期偏移与 &gt;89 岁泛化</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">EMPI 灰区待复核记录</div>
          <div className="kpi-value">{grayZoneCnt}</div>
          <div className="kpi-sub">匹配置信度 80% - 92% 触发人工拆分复核</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">DICOM 影像脱敏核验通过</div>
          <div className="kpi-value">
            {dicomVerifiedCnt} / {dicomList.length}
          </div>
          <div className="kpi-sub">含 Tag 擦除、烧录像素 OCR 擦除、UID 重映射</div>
        </div>
      </div>

      <div className="tab-bar">
        <button
          type="button"
          className={`tab-btn${activeTab === "vault" ? " active" : ""}`}
          onClick={() => setActiveTab("vault")}
        >
          Vault 双人审批流
          <span className="tab-count">{approvals.length}</span>
        </button>
        <button
          type="button"
          className={`tab-btn${activeTab === "empi" ? " active" : ""}`}
          onClick={() => setActiveTab("empi")}
        >
          EMPI 主索引与灰区复核
          <span className="tab-count">{grayZoneCnt} 待复核</span>
        </button>
        <button
          type="button"
          className={`tab-btn${activeTab === "dicom" ? " active" : ""}`}
          onClick={() => setActiveTab("dicom")}
        >
          DICOM 影像脱敏状态表
          <span className="tab-count">{dicomList.length}</span>
        </button>
      </div>

      {activeTab === "vault" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">物理隔离身份映射库双人审批台账 (GET/POST /api/v1/vault/approvals)</h2>
              <span className="panel-subtitle">须经「信息科安全员一审」与「医务处/伦理二审」串联通过后签发限时解密令牌</span>
            </div>
          </div>
          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>审批单号</th>
                    <th>目标 EMPI</th>
                    <th>申请类型与事由</th>
                    <th>申请人 / 科室</th>
                    <th>一审 (信息科)</th>
                    <th>二审 (医务/伦理)</th>
                    <th>审批状态</th>
                    <th>院端解密凭据 / 摘要</th>
                    <th>审批操作</th>
                  </tr>
                </thead>
                <tbody>
                  {approvals.map((row) => (
                    <tr key={row.approvalId}>
                      <td className="mono">{row.approvalId}</td>
                      <td className="mono">{row.personId}</td>
                      <td style={{ maxWidth: 260 }}>
                        <div style={{ fontWeight: 500 }}>{PURPOSE_LABELS[row.purposeType]}</div>
                        <div className="text-secondary" style={{ fontSize: 12 }}>
                          {row.reason}
                        </div>
                      </td>
                      <td>
                        <div>{row.applicantId}</div>
                        <div className="text-muted" style={{ fontSize: 11 }}>
                          {row.applicantDept}
                        </div>
                      </td>
                      <td>
                        <StatusDot
                          tone={
                            row.approver1Decision === "APPROVED"
                              ? "success"
                              : row.approver1Decision === "REJECTED"
                                ? "danger"
                                : "warning"
                          }
                          label={
                            row.approver1Decision === "APPROVED"
                              ? "已通过"
                              : row.approver1Decision === "REJECTED"
                                ? "已驳回"
                                : "待一审"
                          }
                        />
                        <div className="text-muted" style={{ fontSize: 11 }}>
                          {row.approver1Id}
                        </div>
                      </td>
                      <td>
                        <StatusDot
                          tone={
                            row.approver2Decision === "APPROVED"
                              ? "success"
                              : row.approver2Decision === "REJECTED"
                                ? "danger"
                                : "neutral"
                          }
                          label={
                            row.approver2Decision === "APPROVED"
                              ? "已通过"
                              : row.approver2Decision === "REJECTED"
                                ? "已驳回"
                                : "待二审"
                          }
                        />
                        <div className="text-muted" style={{ fontSize: 11 }}>
                          {row.approver2Id}
                        </div>
                      </td>
                      <td>
                        {row.status === "APPROVED" ? (
                          <StatusDot tone="success" label="双人通过" />
                        ) : row.status === "PENDING_FIRST" ? (
                          <StatusDot tone="warning" label="待一审" />
                        ) : row.status === "PENDING_SECOND" ? (
                          <StatusDot tone="info" label="待二审" />
                        ) : (
                          <StatusDot tone="danger" label="已驳回" />
                        )}
                      </td>
                      <td style={{ maxWidth: 210 }}>
                        <div style={{ fontSize: 12 }}>{row.maskedTargetHint}</div>
                        <div className="mono text-muted" style={{ fontSize: 11 }}>
                          SM3: {row.sm3TicketHash.slice(0, 14)}...
                        </div>
                      </td>
                      <td>
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                          {row.status === "PENDING_FIRST" && (
                            <button
                              type="button"
                              className="btn-link"
                              onClick={() => handleApprovalDecision(row.approvalId, "APPROVE_FIRST")}
                            >
                              一审通过
                            </button>
                          )}
                          {row.status === "PENDING_SECOND" && (
                            <button
                              type="button"
                              className="btn-link"
                              onClick={() => handleApprovalDecision(row.approvalId, "APPROVE_SECOND")}
                            >
                              二审签发
                            </button>
                          )}
                          {(row.status === "PENDING_FIRST" || row.status === "PENDING_SECOND") && (
                            <button
                              type="button"
                              className="btn-link btn-link-danger"
                              onClick={() => handleApprovalDecision(row.approvalId, "REJECT")}
                            >
                              驳回
                            </button>
                          )}
                          {(row.status === "APPROVED" || row.status === "REJECTED") && (
                            <span className="text-muted" style={{ fontSize: 12 }}>
                              已归档锁定
                            </span>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {activeTab === "empi" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">跨模态患者主索引归并台账 (CDM_EMPI_MASTER)</h2>
              <span className="panel-subtitle">统一关联 HIS / LIS / PACS 患者标识并维护患者级保距偏移天数</span>
            </div>
            <div className="toolbar-group">
              <select
                className="field-control"
                style={{ width: 180 }}
                value={empiFilter}
                onChange={(e) => setEmpiFilter(e.target.value)}
              >
                <option value="ALL">全部复核状态</option>
                <option value="PENDING_SPLIT_CHECK">仅看灰区待复核</option>
                <option value="AUTO_MERGED">自动归并</option>
                <option value="CONFIRMED">已人工确认</option>
              </select>
            </div>
          </div>
          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>伪匿名 EMPI</th>
                    <th>性别 / 年龄段</th>
                    <th>保距偏移</th>
                    <th>HIS / LIS / PACS 计数</th>
                    <th>匹配置信度</th>
                    <th>归并依据与灰区说明</th>
                    <th>复核状态</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredEmpi.map((row) => (
                    <tr key={row.personId}>
                      <td>
                        <div className="mono" style={{ fontWeight: 500 }}>
                          {row.personId}
                        </div>
                        <div className="mono text-muted" style={{ fontSize: 11 }}>
                          SM3: {row.sm3IdentityHash.slice(0, 12)}...
                        </div>
                      </td>
                      <td>
                        {row.genderStd} · {row.ageGroupDisplay}
                        <div className="text-muted mono" style={{ fontSize: 11 }}>
                          出生年 {row.birthYearMasked}
                        </div>
                      </td>
                      <td className="mono">
                        {row.dateShiftDays > 0 ? `+${row.dateShiftDays}d` : `${row.dateShiftDays}d`}
                      </td>
                      <td className="mono">
                        {row.hisPatCnt} / {row.lisSampleCnt} / {row.pacsStudyCnt}
                      </td>
                      <td className="mono">{row.matchConfidence.toFixed(2)}%</td>
                      <td style={{ maxWidth: 280 }} className="text-secondary">
                        {row.candidateSummary}
                      </td>
                      <td>
                        {row.reviewStatus === "PENDING_SPLIT_CHECK" ? (
                          <StatusDot tone="warning" label="灰区待复核" />
                        ) : row.reviewStatus === "CONFIRMED" ? (
                          <StatusDot tone="success" label="已人工确认" />
                        ) : (
                          <StatusDot tone="info" label="自动归并" />
                        )}
                      </td>
                      <td>
                        {row.reviewStatus === "PENDING_SPLIT_CHECK" ? (
                          <div style={{ display: "flex", gap: 8 }}>
                            <button
                              type="button"
                              className="btn-link"
                              onClick={() =>
                                handleEmpiReview(
                                  row.personId,
                                  "CONFIRMED",
                                  "经病案室与信息科核对确认属同一患者，灰区归并已锁定"
                                )
                              }
                            >
                              确认归并
                            </button>
                            <button
                              type="button"
                              className="btn-link btn-link-danger"
                              onClick={() =>
                                handleEmpiReview(
                                  row.personId,
                                  "CONFIRMED",
                                  "已拆分独立新建 EMPI 子索引并更新关联指针"
                                )
                              }
                            >
                              拆分索引
                            </button>
                          </div>
                        ) : (
                          <span className="text-muted" style={{ fontSize: 12 }}>
                            已复核
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {activeTab === "dicom" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">PACS DICOM 脱敏合规核验台账</h2>
              <span className="panel-subtitle">校验 DICOM Header 敏感 Tag 擦除、烧录文字像素擦除与 UID 合规重映射</span>
            </div>
          </div>
          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>核验编号</th>
                    <th>合规重映射 StudyInstanceUID</th>
                    <th>归属 EMPI</th>
                    <th>模态 / 部位</th>
                    <th>Header 擦除</th>
                    <th>像素烧录擦除</th>
                    <th>UID 重映射</th>
                    <th>切片层数</th>
                    <th>核验状态</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {dicomList.map((row) => (
                    <tr key={row.recordId}>
                      <td className="mono">{row.recordId}</td>
                      <td className="mono text-secondary">{row.studyInstanceUid}</td>
                      <td className="mono">{row.personId}</td>
                      <td>
                        <span className="neutral-chip">{row.modalityCode}</span>{" "}
                        <span>{row.bodyPartStdName}</span>
                      </td>
                      <td>
                        <StatusDot
                          tone={row.headerTagScrubbed ? "success" : "danger"}
                          label={row.headerTagScrubbed ? "已擦除" : "存在残留"}
                        />
                      </td>
                      <td>
                        <StatusDot
                          tone={row.pixelBurnInCleared ? "success" : "warning"}
                          label={row.pixelBurnInCleared ? "OCR 通过" : "待像素清洗"}
                        />
                      </td>
                      <td>
                        <StatusDot
                          tone={row.uidRemapped ? "success" : "danger"}
                          label={row.uidRemapped ? "已重映射" : "未重映射"}
                        />
                      </td>
                      <td className="mono">{row.sliceCount}</td>
                      <td>
                        <StatusDot
                          tone={
                            row.status === "VERIFIED"
                              ? "success"
                              : row.status === "PENDING_OCR"
                                ? "warning"
                                : "danger"
                          }
                          label={
                            row.status === "VERIFIED"
                              ? "合规通过"
                              : row.status === "PENDING_OCR"
                                ? "待 OCR 核验"
                                : "脱敏失败拦截"
                          }
                        />
                      </td>
                      <td>
                        {row.status !== "VERIFIED" ? (
                          <button
                            type="button"
                            className="btn-link"
                            onClick={() => handleReverifyDicom(row.recordId)}
                          >
                            重新脱敏核验
                          </button>
                        ) : (
                          <span className="text-muted" style={{ fontSize: 12 }}>
                            已放行
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* 发起 Vault 复原审批 Modal */}
      {modalOpen && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="发起 Vault 身份复原申请"
          onClick={(e) => {
            if (e.target === e.currentTarget) setModalOpen(false);
          }}
        >
          <div className="modal-box">
            <div className="modal-header">
              <h3 className="modal-title">发起院端 Vault 身份复原双人审批</h3>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setModalOpen(false)}
              >
                关闭
              </button>
            </div>
            <div className="modal-body">
              <div className="form-grid" style={{ gap: 12 }}>
                <div className="field-group">
                  <label className="field-label">目标患者伪匿名主索引 (EMPI)</label>
                  <select
                    value={reqPersonId}
                    onChange={(e) => setReqPersonId(e.target.value)}
                  >
                    {empiList.map((e) => (
                      <option key={e.personId} value={e.personId}>
                        {e.personId} ({e.genderStd} · {e.ageGroupDisplay})
                      </option>
                    ))}
                  </select>
                </div>
                <div className="form-grid form-grid-2">
                  <div className="field-group">
                    <label className="field-label">申请事由分类</label>
                    <select
                      value={reqPurpose}
                      onChange={(e) =>
                        setReqPurpose(e.target.value as VaultApprovalRecord["purposeType"])
                      }
                    >
                      <option value="CRITICAL_CALLBACK">临床危急值召回</option>
                      <option value="ETHICS_AUDIT">科研伦理抽检</option>
                      <option value="LEGAL_COMPLIANCE">医疗质控与合规核查</option>
                    </select>
                  </div>
                  <div className="field-group">
                    <label className="field-label">申请业务科室</label>
                    <input
                      type="text"
                      value={reqDept}
                      onChange={(e) => setReqDept(e.target.value)}
                    />
                  </div>
                </div>
                <div className="field-group">
                  <label className="field-label">详细临床 / 合规复原事由说明</label>
                  <textarea
                    value={reqReason}
                    onChange={(e) => setReqReason(e.target.value)}
                    placeholder="请写明临床召回依据、伦理审批号或病案质控工单号..."
                  />
                </div>
              </div>
            </div>
            <div className="modal-footer">
              <button
                type="button"
                className="btn"
                onClick={() => setModalOpen(false)}
              >
                取消
              </button>
              <button
                type="button"
                className="btn btn-primary"
                disabled={submitting}
                onClick={handleCreateApproval}
              >
                {submitting ? "提交中..." : "提交审批单"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
