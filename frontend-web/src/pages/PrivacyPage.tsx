import { Link } from "react-router-dom";
import { useGovernanceScope } from "../components/GovernanceScope";
import React, { useEffect, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type {
  DicomDeidRecord,
  EmpiMasterRecord,
} from "../types/cdm";

type PrivacyTab = "empi" | "dicom";

export const PrivacyPage: React.FC = () => {
  const scope = useGovernanceScope();
  const { activeTenant, notify, refreshTrigger, bumpRefresh, reportError } = usePlatform();
  const [activeTab, setActiveTab] = useState<PrivacyTab>("empi");

  const [allEmpi, setEmpiList] = useState<EmpiMasterRecord[]>(() =>
    governanceClient.getEmpiSnapshot()
  );
  const [allDicom, setDicomList] = useState<DicomDeidRecord[]>(() =>
    governanceClient.getDicomDeidSnapshot()
  );

  const empiList = scope.id ? allEmpi.filter(e=>scope.persons.has(e.personId)) : allEmpi;
  const dicomList = scope.id ? allDicom.filter(d=>scope.dicom.has(d.recordId)) : allDicom;
  const [empiFilter, setEmpiFilter] = useState<string>("ALL");
  useEffect(() => {
    setEmpiList(governanceClient.getEmpiSnapshot());
    setDicomList(governanceClient.getDicomDeidSnapshot());
  }, [refreshTrigger]);

  const handleEmpiReview = async (
    personId: string,
    status: EmpiMasterRecord["reviewStatus"]
  ) => {
    const updated = await governanceClient.reviewEmpiAsync(personId, status);
    setEmpiList(updated);
    bumpRefresh();
    notify(`主索引 ${personId} 复核状态已更新为 ${status}`, "success");
  };

  const filteredEmpi =
    empiFilter === "ALL"
      ? empiList
      : empiList.filter((item) => item.reviewStatus === empiFilter);

  const grayZoneCnt = empiList.filter((e) => e.reviewStatus === "PENDING_SPLIT_CHECK").length;
  const dicomVerifiedCnt = dicomList.filter((d) => d.status === "VERIFIED").length;

  return (
    <div>
      {scope.banner}
      <div className="page-header">
        <div>
          <h1 className="page-title">隐私保护</h1>
          <p className="page-desc">
            复核患者主索引及影像处理记录。本地版未接入身份复原服务，也未验证影像像素脱敏。
          </p>
        </div>
        <Link className="btn" to={"/identity?tenantId="+encodeURIComponent(activeTenant.tenantId)}>主索引纠错</Link>
      </div>
      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">EMPI 患者主索引总数</div>
          <div className="kpi-value">{empiList.length}</div>
          <div className="kpi-sub">当前科研库内的索引数量</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">EMPI 灰区待复核记录</div>
          <div className="kpi-value">{grayZoneCnt}</div>
          <div className="kpi-sub">匹配置信度 80% - 92% 触发人工拆分复核</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">DICOM 台账标记通过</div>
          <div className="kpi-value">
            {dicomVerifiedCnt} / {dicomList.length}
          </div>
          <div className="kpi-sub">记录状态仅供核对，需另行检查原片</div>
        </div>
      </div>

      <div className="tab-bar">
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
                                window.confirm("确认已核对主索引 " + row.personId + "，且候选记录属于同一人？") &&
                                handleEmpiReview(row.personId, "CONFIRMED").catch(reportError)
                              }
                            >
                              确认现有归属
                            </button>
                          </div>
                        ) : (
                          <span className="text-muted" style={{ fontSize: 12 }}>
                            {row.reviewStatus==="CONFIRMED"?"已复核":"自动归并"}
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
              <h2 className="panel-title">PACS 影像处理记录</h2>
              <span className="panel-subtitle">仅展示已有处理标记。未实施像素 OCR 复检，请在受控环境人工核验。</span>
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
                    <th>台账状态</th>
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
                          label={row.pixelBurnInCleared ? "标记已处理" : "待像素清洗"}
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
                              ? "已登记"
                              : row.status === "PENDING_OCR"
                                ? "待 OCR 核验"
                                : "脱敏失败拦截"
                          }
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

    </div>
  );
};
