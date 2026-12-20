import React, { useEffect, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type { ConceptMappingRecord } from "../types/cdm";

type GovTab = "concepts" | "operators";

const DOMAIN_LABELS: Record<ConceptMappingRecord["domainId"], string> = {
  CONDITION: "临床诊断 (ICD-10)",
  PROCEDURE: "手术操作 (ICD-9)",
  DRUG: "药品编码 (NHSA)",
  MEASUREMENT_LIS: "检验指标 (LOINC)",
  PACS_PROTOCOL: "影像协议 (RadLex)",
};

const NORMALIZATION_OPERATORS = [
  {
    code: "UNIT_CONVERT_STD",
    domain: "LIS",
    description: "将 mg/dL、g/dL 等异构院区单位按分子量系数自动换算为国标 mmol/L 或 umol/L",
    example: "血清肌酐 1.42 mg/dL → 125.53 umol/L (×88.4)",
    status: "ACTIVE",
  },
  {
    code: "PACS_SERIES_NORM",
    domain: "PACS",
    description: "基于 DICOM Tag (SliceThickness/ContrastBolusAgent) + Qwen3 将技师手输序列名归一化为标准协议码",
    example: "Chest Thin 1.0mm LungWnd → CT_CHEST_PLAIN_THIN_1MM",
    status: "ACTIVE",
  },
  {
    code: "QWEN3_NEGATION_ISOLATE",
    domain: "EMR",
    description: "使用 Qwen3-32B Guided JSON 抽取病历实体，将否认排除项与家族史分离至独立字段",
    example: "「否认恶性肿瘤家族史」→ negated_or_family_terms",
    status: "ACTIVE",
  },
  {
    code: "ICD10_CN20_ALIGN",
    domain: "HIS",
    description: "清洗院内历史扩展编码并映射至国家临床版 2.0 标准 ICD-10 诊断目录",
    example: "I21.001x009 → I21.0 (急性前壁透壁性心肌梗死)",
    status: "ACTIVE",
  },
];

export const GovernancePage: React.FC = () => {
  const { notify, refreshTrigger, bumpRefresh } = usePlatform();
  const [activeTab, setActiveTab] = useState<GovTab>("concepts");

  const [mappings, setMappings] = useState<ConceptMappingRecord[]>(() =>
    governanceClient.getConceptMappingsSnapshot()
  );

  useEffect(() => {
    setMappings(governanceClient.getConceptMappingsSnapshot());
  }, [refreshTrigger]);
  const [domainFilter, setDomainFilter] = useState<string>("ALL");
  const [statusFilter, setStatusFilter] = useState<string>("ALL");
  const [keyword, setKeyword] = useState("");

  // 编辑/新增术语映射弹窗
  const [editing, setEditing] = useState<ConceptMappingRecord | null>(null);
  const [editCode, setEditCode] = useState("");
  const [editName, setEditName] = useState("");
  const [editVocab, setEditVocab] = useState("");

  const [addOpen, setAddOpen] = useState(false);
  const [newDomain, setNewDomain] = useState<ConceptMappingRecord["domainId"]>("MEASUREMENT_LIS");
  const [newVendor, setNewVendor] = useState("WINNING_HEALTH");
  const [newLocalCode, setNewLocalCode] = useState("");
  const [newLocalTerm, setNewLocalTerm] = useState("");
  const [newVocab, setNewVocab] = useState("LOINC");
  const [newStdCode, setNewStdCode] = useState("");
  const [newStdName, setNewStdName] = useState("");

  const filtered = mappings.filter((item) => {
    if (domainFilter !== "ALL" && item.domainId !== domainFilter) return false;
    if (statusFilter !== "ALL" && item.mapStatus !== statusFilter) return false;
    if (keyword.trim()) {
      const k = keyword.trim().toLowerCase();
      const hay = `${item.localCode} ${item.localTermRaw} ${item.stdCode} ${item.stdName}`.toLowerCase();
      if (!hay.includes(k)) return false;
    }
    return true;
  });

  const handleReview = async (mapId: string, mapStatus: "APPROVED" | "REJECTED") => {
    const next = await governanceClient.upsertConceptAsync({ mapStatus }, mapId);
    setMappings(next);
    bumpRefresh();
    notify(
      `术语映射 ${mapId} 已${mapStatus === "APPROVED" ? "审核通过并下发标准词库" : "驳回"}`,
      mapStatus === "APPROVED" ? "success" : "warning"
    );
  };

  const openEditModal = (rec: ConceptMappingRecord) => {
    setEditing(rec);
    setEditCode(rec.stdCode);
    setEditName(rec.stdName);
    setEditVocab(rec.stdVocabulary);
  };

  const handleSaveEdit = async () => {
    if (!editing || !editCode.trim() || !editName.trim()) {
      notify("标准编码与标准名称不能为空", "warning");
      return;
    }
    const next = await governanceClient.upsertConceptAsync(
      {
        stdCode: editCode.trim(),
        stdName: editName.trim(),
        stdVocabulary: editVocab.trim() || editing.stdVocabulary,
        mapStatus: "APPROVED",
      },
      editing.mapId
    );
    setMappings(next);
    setEditing(null);
    bumpRefresh();
    notify(`术语映射 ${editing.mapId} 已修正标准目标码并审核通过`, "success");
  };

  const handleAddMapping = async () => {
    if (!newLocalCode.trim() || !newLocalTerm.trim() || !newStdCode.trim() || !newStdName.trim()) {
      notify("请完整填写本地编码、本地名称及目标标准编码/名称", "warning");
      return;
    }
    const next = await governanceClient.upsertConceptAsync({
      domainId: newDomain,
      vendorTag: newVendor.trim() || "CUSTOM",
      localCode: newLocalCode.trim(),
      localTermRaw: newLocalTerm.trim(),
      stdVocabulary: newVocab.trim() || "ICD-10-CN-2.0",
      stdCode: newStdCode.trim(),
      stdName: newStdName.trim(),
      qwenEmbedSim: 1.0,
      mapStatus: "APPROVED",
    });
    setMappings(next);
    setAddOpen(false);
    setNewLocalCode("");
    setNewLocalTerm("");
    setNewStdCode("");
    setNewStdName("");
    bumpRefresh();
    notify("已新增手工标准术语映射并生效", "success");
  };

  const pendingCnt = mappings.filter((m) => m.mapStatus === "PENDING").length;
  const approvedCnt = mappings.filter((m) => m.mapStatus === "APPROVED").length;
  const avgSim =
    mappings.length > 0
      ? (mappings.reduce((acc, m) => acc + m.qwenEmbedSim, 0) / mappings.length) * 100
      : 0;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">数据治理</h1>
          <p className="page-desc">
            面向 ICD-10-CN-2.0、ICD-9-CM-3、LOINC 与 RadLex 标准的跨院术语映射复核，以及四域标准化清洗算子编排。
          </p>
        </div>
        <div className="page-actions">
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => setAddOpen(true)}
          >
            新增术语映射
          </button>
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">待人工复核术语映射</div>
          <div className="kpi-value">{pendingCnt}</div>
          <div className="kpi-sub">Qwen3-Embedding-4B 自动召回推荐</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">已审定标准词条</div>
          <div className="kpi-value">{approvedCnt}</div>
          <div className="kpi-sub">总计维护 {mappings.length} 条跨院映射规则</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">向量推荐平均相似度</div>
          <div className="kpi-value">{avgSim.toFixed(1)}%</div>
          <div className="kpi-sub">阈值 &gt;= 92% 自动进入待审工作台</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">启用标准化清洗算子</div>
          <div className="kpi-value">{NORMALIZATION_OPERATORS.length}</div>
          <div className="kpi-sub">覆盖 LIS 单位换算 / PACS 协议 / EMR 极性</div>
        </div>
      </div>

      <div className="tab-bar">
        <button
          type="button"
          className={`tab-btn${activeTab === "concepts" ? " active" : ""}`}
          onClick={() => setActiveTab("concepts")}
        >
          标准术语映射知识库 (STD_CONCEPT_MAPPING)
          <span className="tab-count">{pendingCnt} 待审</span>
        </button>
        <button
          type="button"
          className={`tab-btn${activeTab === "operators" ? " active" : ""}`}
          onClick={() => setActiveTab("operators")}
        >
          多模态标准化清洗算子
          <span className="tab-count">{NORMALIZATION_OPERATORS.length}</span>
        </button>
      </div>

      {activeTab === "concepts" && (
        <div className="panel">
          <div className="panel-header">
            <div className="toolbar-group">
              <input
                type="text"
                className="field-control"
                style={{ width: 220 }}
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="检索本地术语、标准码或标准名..."
              />
              <select
                className="field-control"
                style={{ width: 170 }}
                value={domainFilter}
                onChange={(e) => setDomainFilter(e.target.value)}
              >
                <option value="ALL">全部术语域</option>
                <option value="CONDITION">临床诊断 (ICD-10)</option>
                <option value="PROCEDURE">手术操作 (ICD-9)</option>
                <option value="MEASUREMENT_LIS">检验指标 (LOINC)</option>
                <option value="PACS_PROTOCOL">影像协议 (RadLex)</option>
                <option value="DRUG">药品编码 (NHSA)</option>
              </select>
              <select
                className="field-control"
                style={{ width: 140 }}
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                <option value="ALL">全部审核状态</option>
                <option value="PENDING">待审核</option>
                <option value="APPROVED">已通过</option>
                <option value="REJECTED">已驳回</option>
              </select>
            </div>
            <span className="text-muted" style={{ fontSize: 12 }}>
              显示 {filtered.length} / {mappings.length} 条映射
            </span>
          </div>

          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>术语域 / 厂商</th>
                    <th>院内本地编码与原词</th>
                    <th>目标标准词表与编码</th>
                    <th>Qwen3 相似度</th>
                    <th>审核状态</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="empty-state">
                        未检索到符合条件的术语映射记录
                      </td>
                    </tr>
                  ) : (
                    filtered.map((row) => (
                      <tr key={row.mapId}>
                        <td>
                          <span className="neutral-chip">{DOMAIN_LABELS[row.domainId]}</span>
                          <div className="mono text-muted" style={{ fontSize: 11, marginTop: 3 }}>
                            {row.vendorTag}
                          </div>
                        </td>
                        <td style={{ maxWidth: 250 }}>
                          <div style={{ fontWeight: 500 }}>{row.localTermRaw}</div>
                          <div className="mono text-muted" style={{ fontSize: 11 }}>
                            {row.localCode}
                          </div>
                        </td>
                        <td style={{ maxWidth: 280 }}>
                          <div>
                            <span className="mono text-primary-blue">{row.stdCode}</span>{" "}
                            <span>{row.stdName}</span>
                          </div>
                          <div className="mono text-muted" style={{ fontSize: 11 }}>
                            {row.stdVocabulary}
                          </div>
                        </td>
                        <td className="mono">
                          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                            <span className="progress-track" style={{ width: 58 }}>
                              <span
                                className="progress-fill"
                                style={{ width: `${Math.round(row.qwenEmbedSim * 100)}%` }}
                              />
                            </span>
                            <span>{(row.qwenEmbedSim * 100).toFixed(1)}%</span>
                          </div>
                        </td>
                        <td>
                          {row.mapStatus === "APPROVED" ? (
                            <StatusDot tone="success" label="已审定" />
                          ) : row.mapStatus === "PENDING" ? (
                            <StatusDot tone="warning" label="待复核" />
                          ) : (
                            <StatusDot tone="danger" label="已驳回" />
                          )}
                        </td>
                        <td>
                          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                            {row.mapStatus !== "APPROVED" && (
                              <button
                                type="button"
                                className="btn-link"
                                onClick={() => handleReview(row.mapId, "APPROVED")}
                              >
                                通过
                              </button>
                            )}
                            <button
                              type="button"
                              className="btn-link"
                              onClick={() => openEditModal(row)}
                            >
                              修订标准码
                            </button>
                            {row.mapStatus === "PENDING" && (
                              <button
                                type="button"
                                className="btn-link btn-link-danger"
                                onClick={() => handleReview(row.mapId, "REJECTED")}
                              >
                                驳回
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {activeTab === "operators" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">四域标准化清洗与后结构化算子清单</h2>
              <span className="panel-subtitle">在质控放行与多模态融合前自动执行</span>
            </div>
          </div>
          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>算子编码</th>
                    <th>适用域</th>
                    <th>处理逻辑说明</th>
                    <th>标准化转换示例</th>
                    <th>运行状态</th>
                  </tr>
                </thead>
                <tbody>
                  {NORMALIZATION_OPERATORS.map((op) => (
                    <tr key={op.code}>
                      <td className="mono">{op.code}</td>
                      <td>
                        <span className="neutral-chip">{op.domain}</span>
                      </td>
                      <td style={{ maxWidth: 320 }}>{op.description}</td>
                      <td className="mono text-secondary">{op.example}</td>
                      <td>
                        <StatusDot tone="success" label="运行中" />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* 修订目标标准码 Modal */}
      {editing && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="修订目标标准码"
          onClick={(e) => {
            if (e.target === e.currentTarget) setEditing(null);
          }}
        >
          <div className="modal-box">
            <div className="modal-header">
              <h3 className="modal-title">修订标准术语映射 ({editing.mapId})</h3>
              <button type="button" className="btn btn-sm" onClick={() => setEditing(null)}>
                关闭
              </button>
            </div>
            <div className="modal-body">
              <div className="form-grid" style={{ gap: 12 }}>
                <div className="inline-banner" style={{ marginBottom: 0 }}>
                  <span>
                    院内原词：{editing.localTermRaw} (<span className="mono">{editing.localCode}</span>)
                  </span>
                </div>
                <div className="form-grid form-grid-2">
                  <div className="field-group">
                    <label className="field-label">标准词表</label>
                    <input
                      type="text"
                      value={editVocab}
                      onChange={(e) => setEditVocab(e.target.value)}
                    />
                  </div>
                  <div className="field-group">
                    <label className="field-label">标准编码</label>
                    <input
                      type="text"
                      value={editCode}
                      onChange={(e) => setEditCode(e.target.value)}
                    />
                  </div>
                </div>
                <div className="field-group">
                  <label className="field-label">标准术语名称</label>
                  <input
                    type="text"
                    value={editName}
                    onChange={(e) => setEditName(e.target.value)}
                  />
                </div>
              </div>
            </div>
            <div className="modal-footer">
              <button type="button" className="btn" onClick={() => setEditing(null)}>
                取消
              </button>
              <button type="button" className="btn btn-primary" onClick={handleSaveEdit}>
                保存并通过映射
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 新增手工映射 Modal */}
      {addOpen && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="新增标准术语映射"
          onClick={(e) => {
            if (e.target === e.currentTarget) setAddOpen(false);
          }}
        >
          <div className="modal-box">
            <div className="modal-header">
              <h3 className="modal-title">新增跨院标准术语映射</h3>
              <button type="button" className="btn btn-sm" onClick={() => setAddOpen(false)}>
                关闭
              </button>
            </div>
            <div className="modal-body">
              <div className="form-grid" style={{ gap: 12 }}>
                <div className="form-grid form-grid-2">
                  <div className="field-group">
                    <label className="field-label">术语业务域</label>
                    <select
                      value={newDomain}
                      onChange={(e) =>
                        setNewDomain(e.target.value as ConceptMappingRecord["domainId"])
                      }
                    >
                      <option value="MEASUREMENT_LIS">检验指标 (LOINC)</option>
                      <option value="CONDITION">临床诊断 (ICD-10)</option>
                      <option value="PROCEDURE">手术操作 (ICD-9)</option>
                      <option value="PACS_PROTOCOL">影像协议 (RadLex)</option>
                      <option value="DRUG">药品编码 (NHSA)</option>
                    </select>
                  </div>
                  <div className="field-group">
                    <label className="field-label">院内厂商标签</label>
                    <input
                      type="text"
                      value={newVendor}
                      onChange={(e) => setNewVendor(e.target.value)}
                    />
                  </div>
                </div>
                <div className="form-grid form-grid-2">
                  <div className="field-group">
                    <label className="field-label">院内本地编码</label>
                    <input
                      type="text"
                      value={newLocalCode}
                      onChange={(e) => setNewLocalCode(e.target.value)}
                      placeholder="如 LIS_BNP_EAST"
                    />
                  </div>
                  <div className="field-group">
                    <label className="field-label">院内本地术语原文</label>
                    <input
                      type="text"
                      value={newLocalTerm}
                      onChange={(e) => setNewLocalTerm(e.target.value)}
                      placeholder="如 B型钠尿肽前体(东院)"
                    />
                  </div>
                </div>
                <div className="form-grid form-grid-2">
                  <div className="field-group">
                    <label className="field-label">目标标准词表</label>
                    <input
                      type="text"
                      value={newVocab}
                      onChange={(e) => setNewVocab(e.target.value)}
                      placeholder="如 LOINC / ICD-10-CN-2.0 / RADLEX-CN"
                    />
                  </div>
                  <div className="field-group">
                    <label className="field-label">目标标准编码</label>
                    <input
                      type="text"
                      value={newStdCode}
                      onChange={(e) => setNewStdCode(e.target.value)}
                      placeholder="如 33762-6"
                    />
                  </div>
                </div>
                <div className="field-group">
                  <label className="field-label">目标标准术语名称</label>
                  <input
                    type="text"
                    value={newStdName}
                    onChange={(e) => setNewStdName(e.target.value)}
                    placeholder="如 Natriuretic peptide.B prohormone N-Terminal"
                  />
                </div>
              </div>
            </div>
            <div className="modal-footer">
              <button type="button" className="btn" onClick={() => setAddOpen(false)}>
                取消
              </button>
              <button type="button" className="btn btn-primary" onClick={handleAddMapping}>
                保存并启用
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
