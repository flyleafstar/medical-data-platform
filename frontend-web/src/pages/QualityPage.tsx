import React, { useEffect, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type { QcIssueRecord, QcRule, SaveQcRuleRequest } from "../types/cdm";

type QualityTab = "rules" | "issues";

export const QualityPage: React.FC = () => {
  const { notify, bumpRefresh, refreshTrigger } = usePlatform();
  const [activeTab, setActiveTab] = useState<QualityTab>("rules");

  const [rules, setRules] = useState<QcRule[]>([]);
  const [issues, setIssues] = useState<QcIssueRecord[]>(() =>
    governanceClient.getQcIssuesSnapshot()
  );
  const [domainFilter, setDomainFilter] = useState<string>("ALL");
  const [issueStatusFilter, setIssueStatusFilter] = useState<string>("ALL");

  const [createOpen, setCreateOpen] = useState(false);
  const [formState, setFormState] = useState<SaveQcRuleRequest>({
    ruleCode: "",
    targetDomain: "CROSS_MODAL",
    dimension: "跨模态融合一致性",
    ruleName: "",
    engineExprType: "DORIS_SQL",
    ruleExpression: "",
    cleanOperatorCode: "UNIT_CONVERT_STD",
    severity: "CRITICAL",
    enabled: true,
  });
  const [saving, setSaving] = useState(false);

  const loadRules = async () => {
    const res = await governanceClient.listQcRules();
    setRules(res.data);
  };

  useEffect(() => {
    void loadRules();
    setIssues(governanceClient.getQcIssuesSnapshot());
  }, [refreshTrigger]);

  const handleToggleRule = async (rule: QcRule) => {
    const nextEnabled = !rule.enabled;
    await governanceClient.saveQcRule({
      ruleCode: rule.ruleCode,
      targetDomain: rule.targetDomain,
      dimension: rule.dimension,
      ruleName: rule.ruleName,
      engineExprType: rule.engineExprType,
      ruleExpression: rule.ruleExpression,
      cleanOperatorCode: rule.cleanOperatorCode,
      severity: rule.severity,
      enabled: nextEnabled,
    });
    await loadRules();
    notify(
      `质控规则 ${rule.ruleCode} 已${nextEnabled ? "启用" : "停用"}`,
      nextEnabled ? "success" : "warning"
    );
  };

  const handleCreateRule = async () => {
    if (!formState.ruleCode.trim() || !formState.ruleName.trim() || !formState.ruleExpression.trim()) {
      notify("请完整填写规则编码、规则名称与校验表达式", "warning");
      return;
    }
    setSaving(true);
    try {
      await governanceClient.saveQcRule({
        ...formState,
        ruleCode: formState.ruleCode.trim().toUpperCase(),
        ruleName: formState.ruleName.trim(),
        ruleExpression: formState.ruleExpression.trim(),
      });
      await loadRules();
      setCreateOpen(false);
      setFormState({
        ruleCode: "",
        targetDomain: "CROSS_MODAL",
        dimension: "跨模态融合一致性",
        ruleName: "",
        engineExprType: "DORIS_SQL",
        ruleExpression: "",
        cleanOperatorCode: "UNIT_CONVERT_STD",
        severity: "CRITICAL",
        enabled: true,
      });
      notify("新质控规则已保存并写入规则引擎", "success");
    } finally {
      setSaving(false);
    }
  };

  const handleResolveIssue = async (
    issue: QcIssueRecord,
    status: "AUTO_CLEANED" | "MANUAL_FIXED" | "QUARANTINED"
  ) => {
    const next = await governanceClient.resolveQcIssueAsync(issue.issueId, status);
    setIssues(next);
    bumpRefresh();
    notify(
      status === "AUTO_CLEANED"
        ? `工单 ${issue.issueId} 已执行清洗算子自动修复`
        : status === "MANUAL_FIXED"
          ? `工单 ${issue.issueId} 已人工修正并解除对应事件包归档阻断`
          : `工单 ${issue.issueId} 已移入数据隔离区`,
      status === "QUARANTINED" ? "warning" : "success"
    );
  };

  const filteredRules =
    domainFilter === "ALL"
      ? rules
      : rules.filter((r) => r.targetDomain === domainFilter);

  const filteredIssues =
    issueStatusFilter === "ALL"
      ? issues
      : issues.filter((i) => i.status === issueStatusFilter);

  const openIssueCnt = issues.filter((i) => i.status === "OPEN").length;
  const blockerIssueCnt = issues.filter((i) => i.status === "OPEN" && i.severity === "BLOCKER").length;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">质量校验</h1>
          <p className="page-desc">
            零代码配置四域与跨模态一致性校验规则，拦截侧别冲突、量纲漂移与影像断层并驱动异常修复队列。
          </p>
        </div>
        <div className="page-actions">
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => setCreateOpen(true)}
          >
            新建质控规则
          </button>
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">已配置质控规则</div>
          <div className="kpi-value">{rules.length}</div>
          <div className="kpi-sub">
            运行中 {rules.filter((r) => r.enabled).length} / 已停用{" "}
            {rules.filter((r) => !r.enabled).length}
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">待处理异常拦截工单</div>
          <div className="kpi-value">{openIssueCnt}</div>
          <div className="kpi-sub">其中 BLOCKER 阻断级 {blockerIssueCnt} 条</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">已自动 / 人工修复工单</div>
          <div className="kpi-value">
            {issues.filter((i) => i.status === "AUTO_CLEANED" || i.status === "MANUAL_FIXED").length}
          </div>
          <div className="kpi-sub">修复后自动重新进入融合与归档门禁</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">跨模态规则引擎支持</div>
          <div className="kpi-value">4 类</div>
          <div className="kpi-sub">Doris SQL / Aviator / Qwen3 / DICOM Tag</div>
        </div>
      </div>

      <div className="tab-bar">
        <button
          type="button"
          className={`tab-btn${activeTab === "rules" ? " active" : ""}`}
          onClick={() => setActiveTab("rules")}
        >
          质控规则引擎 (GOV_QC_RULE)
          <span className="tab-count">{rules.length}</span>
        </button>
        <button
          type="button"
          className={`tab-btn${activeTab === "issues" ? " active" : ""}`}
          onClick={() => setActiveTab("issues")}
        >
          异常拦截与修复队列 (GOV_QC_ISSUE)
          <span className="tab-count">{openIssueCnt} 待处理</span>
        </button>
      </div>

      {activeTab === "rules" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">四域与跨模态质控规则列表 (GET/POST /api/v1/qc/rules)</h2>
              <span className="panel-subtitle">支持实时启停规则与绑定自动清洗算子</span>
            </div>
            <div className="toolbar-group">
              <select
                className="field-control"
                style={{ width: 170 }}
                value={domainFilter}
                onChange={(e) => setDomainFilter(e.target.value)}
              >
                <option value="ALL">全部目标域</option>
                <option value="CROSS_MODAL">跨模态 (CROSS_MODAL)</option>
                <option value="HIS">HIS</option>
                <option value="LIS">LIS</option>
                <option value="EMR">EMR</option>
                <option value="PACS">PACS</option>
              </select>
            </div>
          </div>
          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>规则编码</th>
                    <th>目标域 / 维度</th>
                    <th>规则名称与表达式</th>
                    <th>执行引擎 / 绑定算子</th>
                    <th>严重级别</th>
                    <th>命中次</th>
                    <th>启用状态</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredRules.map((rule) => (
                    <tr key={rule.ruleCode}>
                      <td className="mono">{rule.ruleCode}</td>
                      <td>
                        <div>
                          <span className="neutral-chip">{rule.targetDomain}</span>
                        </div>
                        <div className="text-muted" style={{ fontSize: 11, marginTop: 3 }}>
                          {rule.dimension}
                        </div>
                      </td>
                      <td style={{ maxWidth: 340 }}>
                        <div style={{ fontWeight: 500 }}>{rule.ruleName}</div>
                        <div
                          className="mono text-secondary"
                          style={{
                            fontSize: 11,
                            marginTop: 3,
                            wordBreak: "break-all",
                          }}
                        >
                          {rule.ruleExpression}
                        </div>
                      </td>
                      <td>
                        <div className="mono">{rule.engineExprType}</div>
                        <div className="mono text-muted" style={{ fontSize: 11 }}>
                          算子: {rule.cleanOperatorCode || "--"}
                        </div>
                      </td>
                      <td>
                        <StatusDot
                          tone={
                            rule.severity === "BLOCKER"
                              ? "danger"
                              : rule.severity === "CRITICAL"
                                ? "warning"
                                : "info"
                          }
                          label={rule.severity}
                        />
                      </td>
                      <td className="mono">{rule.hitCount}</td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <div style={{ display: "inline-flex", alignItems: "center", gap: 8, whiteSpace: "nowrap" }}>
                          <button
                            type="button"
                            role="switch"
                            aria-checked={rule.enabled}
                            aria-label={`切换规则 ${rule.ruleCode}`}
                            className={`switch-btn${rule.enabled ? " checked" : ""}`}
                            onClick={() => handleToggleRule(rule)}
                          >
                            <span className="switch-thumb" />
                          </button>
                          <span className="text-secondary" style={{ fontSize: 12, whiteSpace: "nowrap" }}>
                            {rule.enabled ? "已启用" : "已停用"}
                          </span>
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

      {activeTab === "issues" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">异常拦截与修复工单队列 (GOV_QC_ISSUE)</h2>
              <span className="panel-subtitle">BLOCKER 级冲突将强制阻断对应事件包提交黄金归档，修正后自动解锁</span>
            </div>
            <div className="toolbar-group">
              <select
                className="field-control"
                style={{ width: 160 }}
                value={issueStatusFilter}
                onChange={(e) => setIssueStatusFilter(e.target.value)}
              >
                <option value="ALL">全部工单状态</option>
                <option value="OPEN">待修复 (OPEN)</option>
                <option value="AUTO_CLEANED">已自动清洗</option>
                <option value="MANUAL_FIXED">已人工修正</option>
                <option value="QUARANTINED">已隔离</option>
              </select>
            </div>
          </div>
          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>工单编号 / 触发规则</th>
                    <th>EMPI / 目标主键</th>
                    <th>涉及模态</th>
                    <th>级别</th>
                    <th>异常明细与冲突快照</th>
                    <th>处理状态</th>
                    <th>修复操作</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredIssues.map((iss) => (
                    <tr key={iss.issueId}>
                      <td>
                        <div className="mono">{iss.issueId}</div>
                        <div className="mono text-muted" style={{ fontSize: 11 }}>
                          {iss.ruleCode}
                        </div>
                      </td>
                      <td>
                        <div className="mono">{iss.personId}</div>
                        <div className="mono text-secondary" style={{ fontSize: 11 }}>
                          {iss.recordKey}
                        </div>
                      </td>
                      <td>
                        <span className="neutral-chip">{iss.modalitiesInvolved}</span>
                      </td>
                      <td>
                        <StatusDot
                          tone={
                            iss.severity === "BLOCKER"
                              ? "danger"
                              : iss.severity === "CRITICAL"
                                ? "warning"
                                : "info"
                          }
                          label={iss.severity}
                        />
                      </td>
                      <td style={{ maxWidth: 320 }}>
                        <div>{iss.issueDetail}</div>
                        <div className="mono text-muted" style={{ fontSize: 11, marginTop: 3 }}>
                          {iss.rawConflictSnapshot}
                        </div>
                      </td>
                      <td>
                        {iss.status === "OPEN" ? (
                          <StatusDot tone="danger" label="待处理" />
                        ) : iss.status === "QUARANTINED" ? (
                          <StatusDot tone="neutral" label="已隔离" />
                        ) : (
                          <StatusDot
                            tone="success"
                            label={iss.status === "AUTO_CLEANED" ? "算子已清洗" : "已人工修正"}
                          />
                        )}
                        {iss.resolvedAt && (
                          <div className="mono text-muted" style={{ fontSize: 11 }}>
                            {iss.resolvedAt}
                          </div>
                        )}
                      </td>
                      <td>
                        {iss.status === "OPEN" ? (
                          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                            {iss.severity !== "BLOCKER" && (
                              <button
                                type="button"
                                className="btn-link"
                                onClick={() => handleResolveIssue(iss, "AUTO_CLEANED")}
                              >
                                自动算子修复
                              </button>
                            )}
                            <button
                              type="button"
                              className="btn-link"
                              onClick={() => handleResolveIssue(iss, "MANUAL_FIXED")}
                            >
                              人工确认修正
                            </button>
                            <button
                              type="button"
                              className="btn-link btn-link-danger"
                              onClick={() => handleResolveIssue(iss, "QUARANTINED")}
                            >
                              隔离
                            </button>
                          </div>
                        ) : (
                          <span className="text-muted" style={{ fontSize: 12 }}>
                            已闭环 ({iss.resolvedBy})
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

      {/* 新建质控规则 Modal */}
      {createOpen && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="新建质控规则"
          onClick={(e) => {
            if (e.target === e.currentTarget) setCreateOpen(false);
          }}
        >
          <div className="modal-box">
            <div className="modal-header">
              <h3 className="modal-title">新建质控规则 (POST /api/v1/qc/rules)</h3>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setCreateOpen(false)}
              >
                关闭
              </button>
            </div>
            <div className="modal-body">
              <div className="form-grid" style={{ gap: 12 }}>
                <div className="form-grid form-grid-2">
                  <div className="field-group">
                    <label className="field-label">规则编码</label>
                    <input
                      type="text"
                      value={formState.ruleCode}
                      onChange={(e) =>
                        setFormState((s) => ({ ...s, ruleCode: e.target.value }))
                      }
                      placeholder="如 QC_PACS_THICKNESS_006"
                    />
                  </div>
                  <div className="field-group">
                    <label className="field-label">目标业务域</label>
                    <select
                      value={formState.targetDomain}
                      onChange={(e) =>
                        setFormState((s) => ({
                          ...s,
                          targetDomain: e.target.value as QcRule["targetDomain"],
                        }))
                      }
                    >
                      <option value="CROSS_MODAL">跨模态 (CROSS_MODAL)</option>
                      <option value="HIS">HIS</option>
                      <option value="LIS">LIS</option>
                      <option value="EMR">EMR</option>
                      <option value="PACS">PACS</option>
                    </select>
                  </div>
                </div>

                <div className="field-group">
                  <label className="field-label">规则名称</label>
                  <input
                    type="text"
                    value={formState.ruleName}
                    onChange={(e) =>
                      setFormState((s) => ({ ...s, ruleName: e.target.value }))
                    }
                    placeholder="如 肺结节薄层CT层厚不应超过 1.5mm"
                  />
                </div>

                <div className="form-grid form-grid-3">
                  <div className="field-group">
                    <label className="field-label">质量维度</label>
                    <select
                      value={formState.dimension}
                      onChange={(e) =>
                        setFormState((s) => ({
                          ...s,
                          dimension: e.target.value as QcRule["dimension"],
                        }))
                      }
                    >
                      <option value="跨模态融合一致性">跨模态融合一致性</option>
                      <option value="完整性">完整性</option>
                      <option value="一致性">一致性</option>
                      <option value="合理性">合理性</option>
                      <option value="规范性">规范性</option>
                    </select>
                  </div>
                  <div className="field-group">
                    <label className="field-label">规则执行引擎</label>
                    <select
                      value={formState.engineExprType}
                      onChange={(e) =>
                        setFormState((s) => ({
                          ...s,
                          engineExprType: e.target.value as QcRule["engineExprType"],
                        }))
                      }
                    >
                      <option value="DORIS_SQL">DORIS_SQL</option>
                      <option value="AVIATOR_EXPR">AVIATOR_EXPR</option>
                      <option value="QWEN3_SEMANTIC_CHECK">QWEN3_SEMANTIC_CHECK</option>
                      <option value="DICOM_TAG_CHECK">DICOM_TAG_CHECK</option>
                    </select>
                  </div>
                  <div className="field-group">
                    <label className="field-label">告警/拦截级别</label>
                    <select
                      value={formState.severity}
                      onChange={(e) =>
                        setFormState((s) => ({
                          ...s,
                          severity: e.target.value as QcRule["severity"],
                        }))
                      }
                    >
                      <option value="BLOCKER">BLOCKER (阻断归档)</option>
                      <option value="CRITICAL">CRITICAL (严重告警)</option>
                      <option value="WARNING">WARNING (一般提示)</option>
                    </select>
                  </div>
                </div>

                <div className="field-group">
                  <label className="field-label">绑定自动清洗算子编码</label>
                  <input
                    type="text"
                    value={formState.cleanOperatorCode}
                    onChange={(e) =>
                      setFormState((s) => ({ ...s, cleanOperatorCode: e.target.value }))
                    }
                    placeholder="如 UNIT_CONVERT_STD / SERIES_NORM"
                  />
                </div>

                <div className="field-group">
                  <label className="field-label">规则表达式 / SQL</label>
                  <textarea
                    value={formState.ruleExpression}
                    onChange={(e) =>
                      setFormState((s) => ({ ...s, ruleExpression: e.target.value }))
                    }
                    placeholder="输入 Doris SQL、Aviator 表达式或 DICOM Tag 校验规则..."
                  />
                </div>
              </div>
            </div>
            <div className="modal-footer">
              <button
                type="button"
                className="btn"
                onClick={() => setCreateOpen(false)}
              >
                取消
              </button>
              <button
                type="button"
                className="btn btn-primary"
                disabled={saving}
                onClick={handleCreateRule}
              >
                {saving ? "提交中..." : "保存并启用规则"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
