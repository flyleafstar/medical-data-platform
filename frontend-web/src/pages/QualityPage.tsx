import { outcomes, type Coverage } from "../governance/model";
import { useGovernanceScope } from "../components/GovernanceScope";
import React, { useEffect, useState } from "react";
import { OcrReview } from "../components/source/OcrReview";
import { governanceClient } from "../api/governanceClient";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { path } from "../spaces/model";
import { link } from "../projects/model";
import { useLedger } from "../components/Ledger";
import { WorkDrawer } from "../components/WorkDrawer";
import type { QcIssueRecord, QcRule, MultimodalEpisode, EmrStructuredNote } from "../types/cdm";

type QualityTab = "rules" | "issues";
type Check = Coverage & { condition?:string; ruleCode:string; ruleName:string; targetDomain:string; hits:number; records:number; events:number };
type Preview = { version:number; edition:string; checks:Check[]; builtins:Check[]; configured?:boolean };

function QuarantineReview({ issue }: { issue:QcIssueRecord }) {
  const {release, reload, notify, reportError} = usePlatform();
  const [open,setOpen] = useState(false);
  const [reason,setReason] = useState("");
  const [saving,setSaving] = useState(false);
  if (!issue.canReview || issue.reviewState!=="READY") {
    return <span className="text-muted">{issue.reviewState==="SELF"?"请另一位审核人复核":
      issue.reviewState==="UNVERIFIED"?"隔离人身份待核实，保留隔离":"等待独立复核"}</span>;
  }
  async function review() {
    setSaving(true);
    try {
      const result=await governanceClient.data<{currentStatus:"OPEN"|"CLEARED"}>("qc/review",{
        issueId:issue.issueId,version:release.version,decision:"APPROVED",reason:reason.trim()
      });
      await reload();
      if(result.currentStatus==="OPEN")notify("已解除人工隔离，当前规则仍有问题待核对","warning");
      else notify("此工单已解除隔离，其他质控要求保持不变","success");
    } catch(e) { reportError(e); }
    finally { setSaving(false); }
  }
  return <>
    <button className="btn-link" onClick={()=>setOpen(true)}>独立复核</button>
    {open&&<WorkDrawer title="解除隔离复核" busy={saving} close={()=>setOpen(false)}>
      <strong>{issue.ruleCode} · {issue.episodeId}</strong>
      <p>{issue.issueDetail}</p>
      <p>隔离人 {issue.resolvedBy} · {issue.resolvedAt}</p>
      <label>复核依据
        <textarea className="field-control" rows={4} placeholder="至少 4 个字，请勿填写患者信息"
          value={reason} maxLength={300} onChange={e=>setReason(e.target.value)}/>
      </label>
      <p className="rb-warn">仅解除本工单的人工隔离。系统会重新质控，仍有异常时继续阻断，旧版导出授权将失效。</p>
      <button className="btn btn-primary" disabled={saving||reason.trim().length<4} onClick={review}>确认解除隔离</button>
    </WorkDrawer>}
  </>;
}

export const QualityPage: React.FC = () => {
  const scope = useGovernanceScope();
  const {state} = useLocation();
  const navigate = useNavigate();
  const [scan, reviewScan] = useState<{episodeId:string; note:EmrStructuredNote}>();
  const { notify, openEpisodeDrawer, bumpRefresh, refreshTrigger, release, reportError, activeTenant, canEdit } = usePlatform();
  const [activeTab, setActiveTab] = useState<QualityTab>(()=>
    !canEdit || scope.id || new URLSearchParams(window.location.search).get("view")==="issues" ? "issues" : "rules");

  const [rules, setRules] = useState<QcRule[]>(() => governanceClient.getQcRulesSnapshot());
  const [allIssues, setIssues] = useState<QcIssueRecord[]>(() =>
    governanceClient.getQcIssuesSnapshot()
  );
  const [domainFilter, setDomainFilter] = useState<string>("ALL");
  const [issueStatusFilter, setIssueStatusFilter] = useState<string>("ALL");

  const [preview, setPreview] = useState<Preview>();
  const [selected, setSelected] = useState("");
  const [ruleFilter, setRuleFilter] = useState(()=>new URLSearchParams(window.location.search).get("rule")||"");
  const [block, setBlock] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setRules(governanceClient.getQcRulesSnapshot());
    setIssues(governanceClient.getQcIssuesSnapshot());
  }, [refreshTrigger]);

  const handleToggleRule = async (rule: QcRule) => {
    if (!rule.enabled) return previewRules(rule.ruleCode);
    await governanceClient.saveQcRule({ ruleCode:rule.ruleCode, enabled:false });
    bumpRefresh();
    notify(`质控规则 ${rule.ruleCode} 已停用`, "warning");
  };

  async function previewRules(existing?:string) {
    setSaving(true);
    try {
      const data = await governanceClient.data<Preview>("qc/preview");
      const checks = existing ? [...data.builtins,...data.checks].filter(c=>c.ruleCode===existing) :
        data.checks.filter(c=>!rules.some(r=>r.ruleCode===c.ruleCode));
      if (!checks.length) return notify(existing?"检查已变化，请刷新":"所有本地检查均已配置");
      setPreview({...data,checks,configured:!!existing}); setSelected(checks[0].ruleCode); setBlock(false);
    } finally { setSaving(false); }
  }
  async function enableRule() {
    if (!preview) return;
    setSaving(true);
    try {
      await governanceClient.saveQcRule(preview.configured?{ruleCode:selected,enabled:true}:{ruleCode:selected, expectedVersion:preview.version,
        severity:block?"BLOCKER":"WARNING", enabled:true});
      bumpRefresh(); setPreview(undefined); setRuleFilter(selected); setIssueStatusFilter("ALL"); setActiveTab("issues");
      notify("规则已启用，质控结果已更新", "success");
    } finally { setSaving(false); }
  }
  async function inspect(issue:QcIssueRecord, scan=false) {
    const ep = await governanceClient.data<MultimodalEpisode>("records/episode", {episodeId:issue.episodeId});
    if (scan) {
      const note = ep.emrNotes?.find(n=>n.noteChunkId===issue.recordKey);
      if (!note) throw new Error("未找到对应文书，请刷新后重新核对");
      return reviewScan({episodeId:ep.episodeId, note});
    }
    const tab = issue.modalitiesInvolved==="LIS" ? "lis" : issue.modalitiesInvolved==="EMR" ? "emr" :
      issue.modalitiesInvolved==="PACS" ? "pacs" : "overview";
    openEpisodeDrawer(issue.detached ? ep : {...ep,focus:{tab,id:issue.recordKey}});
  }

  const handleResolveIssue = async (
    issue: QcIssueRecord,
    status: Exclude<QcIssueRecord["status"],"OPEN">
  ) => {
    const next = await governanceClient.resolveQcIssueAsync(issue.issueId, status);
    setIssues(next);
    bumpRefresh();
    const action = {QUARANTINED:"已隔离，停止纳入科研集",
      MANUAL_FIXED:"示例数据已修正", AUTO_CLEANED:"示例数据已清洗"};
    notify(action[status],status==="QUARANTINED" ? "warning" : "success");
  };

  const issues = scope.id ? allIssues.filter(i=>i.episodeId&&scope.refs.has(i.episodeId)
    &&i.batchId&&scope.sources.includes(i.batchId)) : allIssues;
  const visibleRules = domainFilter==="ALL" ? rules : rules.filter(r=>r.targetDomain===domainFilter);
  const filteredRules = scope.id ? visibleRules.map(r=>({...r,hitCount:issues.filter(i=>i.ruleCode===r.ruleCode).length})) : visibleRules;
  const fromNote = state?.scan && state.tenantId===activeTenant.tenantId && canEdit;
  const linked = fromNote && issues.find(i=>i.status==="OPEN" && i.suggestedOperator==="REVIEW_OCR"
    && i.episodeId===state.episodeId && i.recordKey===state.scan);
  useEffect(()=>{
    if(linked) void inspect(linked,true).catch(reportError);
  },[linked]);
  const filteredIssues = issues.filter(i=>(!ruleFilter || i.ruleCode===ruleFilter) &&
    (issueStatusFilter==="ALL" || i.status===issueStatusFilter));
  const ledger = useLedger(filteredIssues,"检索质控工单","事件编号、异常描述或主索引",
    i=>[i.issueId,i.episodeId,i.personId,i.recordKey,i.issueDetail]);
  const executable = rules.filter(r=>r.executable);
  const openIssueCnt = issues.filter(i=>i.status==="OPEN").length;
  const held = issues.filter(i=>i.status==="QUARANTINED").length;
  const partial = governanceClient.getImportBatchesSnapshot().filter(b=>!scope.id||scope.sources.includes(b.batchId)).flatMap(b =>
    (b.manifest ?? []).filter(f => f.mappingStatus === "PARTIAL_MAPPED" && /\.csv(\.gz)?$/i.test(f.relativePath))
      .map(f => ({ id: b.batchId + "/" + f.relativePath, detail: f.detail }))
  );
  const blockerIssueCnt = held + issues.filter(i=>i.status==="OPEN" &&
    (["BLOCKER","CRITICAL"].includes(i.severity)||i.ruleCode==="EMR-OCR-REVIEW")).length;

  return (
    <div>
      {scope.banner}
      {fromNote&&<button className="btn btn-sm" onClick={()=>navigate(-1)}>← 返回文书核验</button>}
      {scan&&<OcrReview {...scan} key={activeTenant.tenantId+scan.note.noteChunkId} close={()=>reviewScan(undefined)}/>}
      <div className="page-header">
        <div>
          <h1 className="page-title">质量校验</h1>
          <p className="page-desc">
            工单数按规则的开单方式统计。多条命中记录可能合并为一张工单，未阻断不代表所有规则均可判定。
          </p>
        </div>
        <div className="page-actions">
          {activeTenant.projectId?<Link className="btn btn-primary" to={path(activeTenant.tenantId,"govern")}>质控试跑与复核</Link>:
          <button
            type="button"
            className="btn btn-primary"
            disabled={saving||!canEdit||Boolean(scope.id)}
            onClick={() => void previewRules().catch(reportError)}
          >
            新建质控规则
          </button>}
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">可执行质控规则</div>
          <div className="kpi-value">{executable.length}</div>
          <div className="kpi-sub">
            已启用 {executable.filter((r) => r.enabled).length} / 已停用{" "}
            {executable.filter((r) => !r.enabled).length}
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">待处理与隔离工单</div>
          <div className="kpi-value">{openIssueCnt + held}</div>
          <div className="kpi-sub">阻断 {blockerIssueCnt} 张 · 已隔离 {held} 张</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">已自动 / 人工修复工单</div>
          <div className="kpi-value">
            {issues.filter((i) => i.status === "AUTO_CLEANED" || i.status === "MANUAL_FIXED").length}
          </div>
          <div className="kpi-sub">修复后自动重新进入融合与归档门禁</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">待核对扫描文书</div>
          <div className="kpi-value">{issues.filter(i => i.suggestedOperator === "REVIEW_OCR" && i.status === "OPEN").length}</div>
          <div className="kpi-sub">核对原页后自动重新检查</div>
        </div>
      </div>

      {partial.length > 0 && <div className="inline-banner warning" style={{ marginBottom: 12 }}>
        <strong>接入时有表格仅部分入库</strong>
        {partial.map(item => <div key={item.id}>{item.detail}</div>)}
      </div>}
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
          <span className="tab-count">{openIssueCnt} 待处理 · {held} 隔离</span>
        </button>
      </div>

      {activeTab === "rules" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">质控规则</h2>
              <span className="panel-subtitle">启用前预检可判定范围。下表保留原始配置，旧版自定义表达式不执行。</span>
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
                    <th>运行方式</th>
                    <th>严重级别</th>
                    <th>工单数</th>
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
                        {rule.executable ? "本地检查" : "仅保存配置"}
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
                      <td><button className="btn-link" disabled={!rule.hitCount} onClick={()=>{
                        setRuleFilter(rule.ruleCode); setIssueStatusFilter("ALL"); setActiveTab("issues"); ledger.reset();
                      }}>{rule.hitCount}</button></td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <div style={{ display: "inline-flex", alignItems: "center", gap: 8, whiteSpace: "nowrap" }}>
                          {activeTenant.projectId&&rule.executable?
                          <Link to={path(activeTenant.tenantId,"govern",{rule:rule.ruleCode})}>申请变更</Link>:
                          <button
                            type="button"
                            role="switch"
                            disabled={saving||!canEdit||Boolean(scope.id)||!rule.executable}
                            aria-checked={!!rule.executable && rule.enabled}
                            aria-label={`切换规则 ${rule.ruleCode}`}
                            className={`switch-btn${rule.executable && rule.enabled ? " checked" : ""}`}
                            onClick={() => handleToggleRule(rule).catch(reportError)}
                          >
                            <span className="switch-thumb" />
                          </button>}
                          <span className="text-secondary" style={{ fontSize: 12, whiteSpace: "nowrap" }}>
                            {!rule.executable ? "未执行" : rule.enabled ? "已启用" : "已停用"}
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
              <h2 className="panel-title">质控工单</h2>
              <span className="panel-subtitle">阻断项和隔离项不能进入科研数据集。修订映射后按当前数据自动复检。</span>
            </div>
            <div className="toolbar-group">
              <select
                className="field-control"
                style={{ width: 160 }}
                aria-label="工单状态" value={issueStatusFilter}
                onChange={(e) => setIssueStatusFilter(e.target.value)}
              >
                <option value="ALL">全部工单状态</option>
                <option value="OPEN">待修复 (OPEN)</option>
                <option value="AUTO_CLEANED">已自动清洗</option>
                <option value="MANUAL_FIXED">已人工修正</option>
                <option value="QUARANTINED">已隔离</option>
              </select>
              <select className="field-control" aria-label="工单规则" value={ruleFilter} onChange={e=>setRuleFilter(e.target.value)}>
                <option value="">全部规则</option>
                {[...new Set([...issues.map(i=>i.ruleCode), ...rules.map(r=>r.ruleCode)])].map(k=><option key={k}>{k}</option>)}
              </select>
            </div>
          </div>
          {ledger.controls}
          {!filteredIssues.length && <p className="empty-state">当前筛选范围没有工单。</p>}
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
                  {ledger.rows.map((iss) => (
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
                          {iss.detached&&"原记录 · 已脱离 "}{iss.recordKey}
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
                        {iss.episodeId && <button className="btn-link" onClick={()=>void inspect(iss).catch(reportError)}>{iss.detached?"查看就诊":"查看记录"}</button>}
                        {iss.termKey && <Link to={link("governance",activeTenant.tenantId,scope.projectId,{batchId:scope.batchId,term:iss.termKey,qcRule:iss.ruleCode})}> 核对映射</Link>}
                        {iss.status==="QUARANTINED" ? <QuarantineReview key={release.version} issue={iss}/> :
                        iss.suggestedOperator==="REVIEW_IDENTITY" ?
                          <Link to={"/identity?"+new URLSearchParams({tenantId:activeTenant.tenantId,person:iss.personId})}>核对归属</Link> :
                        iss.suggestedOperator === "REVIEW_OCR" && iss.episodeId ? (
                          canEdit && activeTenant ? (
                            <button type="button" className="btn-link" onClick={()=>void inspect(iss,true).catch(reportError)}>核对扫描原页</button>
                          ) : "待操作员核对原页"
                        ) : iss.status === "OPEN" && canEdit ? (
                          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                            {release.isSample && iss.suggestedOperator!=="CHECK_SOURCE" && iss.severity !== "BLOCKER" && (
                              <button
                                type="button"
                                className="btn-link"
                                onClick={() => handleResolveIssue(iss, "AUTO_CLEANED").catch(reportError)}
                              >
                                自动算子修复
                              </button>
                            )}
                            {release.isSample && iss.suggestedOperator!=="CHECK_SOURCE" && <button
                              type="button"
                              className="btn-link"
                              onClick={() => handleResolveIssue(iss, "MANUAL_FIXED").catch(reportError)}
                            >
                              人工确认修正
                            </button>}
                            <button
                              type="button"
                              className="btn-link btn-link-danger"
                              onClick={() => handleResolveIssue(iss, "QUARANTINED").catch(reportError)}
                            >
                              隔离
                            </button>
                          </div>
                        ) : (
                          <span className="text-muted" style={{ fontSize: 12 }}>
                            {iss.status === "OPEN" ? "待操作员处理" : `已闭环 (${iss.resolvedBy})`}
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

      {preview && <div className="overlay-backdrop" role="dialog" aria-label="质控规则预检" aria-modal="true">
        <aside className="drawer-panel rb-drawer">
          <div className="drawer-header"><h2 className="panel-title">启用检查前预检</h2>
            <button className="btn btn-sm" disabled={saving} onClick={()=>setPreview(undefined)}>关闭</button></div>
          <div className="drawer-body">
            <p>科研库第 {preview.version} 版 · {preview.edition}。仅检查已关联记录，分母为可判定记录。</p>
            {preview.checks.map(c=><label className="qc-template" key={c.ruleCode}>
              <input type="radio" name="check" checked={c.ruleCode===selected} onChange={()=>setSelected(c.ruleCode)}/>
              <span>{c.ruleName}{c.condition&&<small>{c.condition}</small>}
                <small>{c.targetDomain} · 输入 {c.inputs.toLocaleString()} · 可判定 {c.checked.toLocaleString()} · 涉及 {c.events} 个事件</small>
                <small>命中 {c.hits.toLocaleString()} · 未命中 {c.missed.toLocaleString()} · 不适用 {c.inapplicable.toLocaleString()} · 证据不足 {c.insufficient.toLocaleString()}</small>
                {Object.entries(c.reasons).map(([k,r])=><small key={k}>{outcomes[r.group]} · {r.label} · {r.count.toLocaleString()} 条{r.action&&"　"+r.action}</small>)}</span>
            </label>)}
            {!preview.configured&&<label><input type="checkbox" checked={block} onChange={e=>setBlock(e.target.checked)}/> 命中时阻断事件，默认仅提示</label>}
            <p className="rb-warn">启用后会转为草稿并撤销旧的导出授权。不会修改源记录。</p>
            <button className="btn btn-primary" disabled={saving} onClick={()=>void enableRule().catch(reportError)}>确认启用</button>
          </div>
        </aside>
      </div>}
    </div>
  );
};
