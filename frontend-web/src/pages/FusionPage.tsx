import { useGovernanceScope } from "../components/GovernanceScope";
import { Link } from "react-router-dom";
import { path } from "../spaces/model";
import React, { useEffect, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import { StatusDot } from "../components/StatusDot";
import { Alignment } from "../components/Alignment";
import { usePlatform } from "../context/PlatformContext";
import type {
  FusionWindowPolicy,
  MultimodalEpisode,
  OrphanModalityRecord,
} from "../types/cdm";

type LinkRequest = {id:number;proof:string;episodeId:string;modality:string;recordId:string;
  action:"LINK"|"UNLINK";basis:string;stale:boolean;canReview:boolean};
type Reviews = {basis:string[];pending:LinkRequest[]};
const recordKey = (row:{modality:string;recordId:string}) => row.modality+"|"+row.recordId;

export const FusionPage: React.FC = () => {
  const scope = useGovernanceScope();
  const { activeTenant, openEpisodeDrawer, notify, refreshTrigger, bumpRefresh, canEdit, reload, reportError } = usePlatform();

  const [policies, setPolicies] = useState<FusionWindowPolicy[]>(() =>
    governanceClient.getFusionPoliciesSnapshot()
  );
  const [selectedPolicyId, setSelectedPolicyId] = useState<string>(
    policies[0]?.policyId ?? ""
  );
  const [lisPreDays, setLisPreDays] = useState<number>(policies[0]?.lisWindowPreDays ?? 14);
  const [lisPostDays, setLisPostDays] = useState<number>(policies[0]?.lisWindowPostDays ?? 7);
  const [pacsPreDays, setPacsPreDays] = useState<number>(policies[0]?.pacsWindowPreDays ?? 30);
  const [pacsPostDays, setPacsPostDays] = useState<number>(policies[0]?.pacsWindowPostDays ?? 7);
  const [priorityExactKey, setPriorityExactKey] = useState<boolean>(policies[0]?.priorityExactKey ?? true);
  const [deptMatchHint, setDeptMatchHint] = useState<string>(policies[0]?.deptMatchHint ?? "");
  const [categoryFilter, setCategoryFilter] = useState<string>("ALL");

  const [allEpisodes, setEpisodes] = useState<MultimodalEpisode[]>(() =>
    governanceClient.getEpisodesSnapshot()
  );
  const [allOrphans, setOrphans] = useState<OrphanModalityRecord[]>(() =>
    governanceClient.getOrphanRecordsSnapshot()
  );
  const episodes = scope.id ? allEpisodes.filter(e=>scope.refs.has(e.episodeId)) : allEpisodes;
  const orphans = scope.id ? allOrphans.filter(o=>scope.orphans.has(o.recordId)) : allOrphans;
  const [orphanTargets, setOrphanTargets] = useState<Record<string, string>>({});
  const [fusing, setFusing] = useState(false);
  const [basis, setBasis] = useState<Record<string,string>>({});
  const [reviews,setReviews] = useState<Reviews|null>();

  useEffect(()=>{
    if(activeTenant.projectDuty)return;
    const controller=new AbortController();
    setReviews(undefined);
    void governanceClient.data<Reviews>("fusion/links",undefined,controller.signal)
      .then(data=>{if(!controller.signal.aborted)setReviews(data);})
      .catch(e=>{if(!controller.signal.aborted){setReviews(null);reportError(e);}});
    return ()=>controller.abort();
  },[activeTenant.tenantId,activeTenant.projectDuty,refreshTrigger,reportError]);

  const pending=(reviews?.pending||[]).filter(r=>!scope.id||scope.refs.has(r.episodeId)
    &&(r.action==="UNLINK"||scope.orphans.has(r.recordId)));
  const review = async (r:LinkRequest,action:"APPROVE"|"RETURN")=>{
    setFusing(true);
    try {
      await governanceClient.data("fusion/links",{id:r.id,proof:r.proof,action});
      await reload();
      notify(action==="RETURN"?"已退回，原归属不变":"复核通过，已重新计算归属","success");
    } catch(e){ reportError(e); bumpRefresh(); }
    finally { setFusing(false); }
  };

  useEffect(() => {
    const nextPolicies = governanceClient.getFusionPoliciesSnapshot();
    const nextEpisodes = governanceClient.getEpisodesSnapshot();
    const nextOrphans = governanceClient.getOrphanRecordsSnapshot();
    setPolicies(nextPolicies);
    setEpisodes(nextEpisodes);
    setOrphans(nextOrphans);
    if (nextPolicies.length > 0 && !nextPolicies.some((p) => p.policyId === selectedPolicyId)) {
      const p0 = nextPolicies[0];
      setSelectedPolicyId(p0.policyId);
      setLisPreDays(p0.lisWindowPreDays);
      setLisPostDays(p0.lisWindowPostDays);
      setPacsPreDays(p0.pacsWindowPreDays);
      setPacsPostDays(p0.pacsWindowPostDays);
      setPriorityExactKey(p0.priorityExactKey);
      setDeptMatchHint(p0.deptMatchHint ?? "");
    }
  }, [refreshTrigger]); // eslint-disable-line react-hooks/exhaustive-deps

  const handlePolicySelect = (policyId: string) => {
    setSelectedPolicyId(policyId);
    const found = policies.find((p) => p.policyId === policyId);
    if (found) {
      setLisPreDays(found.lisWindowPreDays);
      setLisPostDays(found.lisWindowPostDays);
      setPacsPreDays(found.pacsWindowPreDays);
      setPacsPostDays(found.pacsWindowPostDays);
      setPriorityExactKey(found.priorityExactKey);
      setDeptMatchHint(found.deptMatchHint ?? "");
    }
  };

  const handleSaveCurrentPolicy = async () => {
    const found = policies.find((p) => p.policyId === selectedPolicyId);
    if (!found) return;
    setFusing(true);
    try {
      await governanceClient.saveFusionPolicy({
        ...found,
        lisWindowPreDays: lisPreDays,
        lisWindowPostDays: lisPostDays,
        pacsWindowPreDays: pacsPreDays,
        pacsWindowPostDays: pacsPostDays,
        priorityExactKey,
        deptMatchHint,
      });
      bumpRefresh();
      notify(`已保存「${found.episodeType}」融合策略并重新计算全库事件包`, "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "保存策略失败", "danger");
    } finally {
      setFusing(false);
    }
  };

  const handleExecuteFusion = async () => {
    setFusing(true);
    try {
      const res = await governanceClient.fusePatientEpisodes();
      setEpisodes(res.data);
      setOrphans(governanceClient.getOrphanRecordsSnapshot());
      bumpRefresh();
      const conflictCnt = res.data.filter((e) => e.crossModalQcStatus === "CONFLICT_BLOCKED").length;
      notify(
        `已按各病种保存的策略重算，共 ${res.data.length} 个事件包，质控拦截 ${conflictCnt} 个`,
        conflictCnt > 0 ? "warning" : "success"
      );
    } catch (error) {
      notify(error instanceof Error ? error.message : "融合计算失败，请刷新后重试。", "danger");
    } finally {
      setFusing(false);
    }
  };

  const candidates = (record:OrphanModalityRecord) => episodes.filter(e=>e.visitTypeStd!=="独立资料"
    &&e.personId===record.personId&&record.candidateEpisodeIds.includes(e.episodeId));
  const handleManualLink = async (orphan: OrphanModalityRecord) => {
    const key = recordKey(orphan);
    const targetEpisodeId = orphanTargets[key];
    if (!targetEpisodeId||!candidates(orphan).some(e=>e.episodeId===targetEpisodeId)) {
      notify("请选择要挂接的目标融合事件包", "warning");
      return;
    }
    setFusing(true);
    try {
      await governanceClient.data("fusion/links",{episodeId:targetEpisodeId,modality:orphan.modality,
        recordId:orphan.recordId,action:"LINK",basis:basis[key]});
      setBasis(prev=>({...prev,[key]:""}));
      setOrphanTargets(prev=>({...prev,[key]:""}));
      bumpRefresh();
      notify("已提交，另一位审核人复核通过后才会挂接。", "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "手动挂接失败", "danger");
    } finally {
      setFusing(false);
    }
  };

  const categories = Array.from(new Set(episodes.map((e) => e.episodeCategory)));
  const filteredEpisodes =
    categoryFilter === "ALL" ? episodes : episodes.filter((e) => e.episodeCategory === categoryFilter);

  const exactCnt = episodes.filter((e) => e.alignmentMethod === "EXACT_APPLY_NO").length;
  const windowCnt = episodes.filter((e) => !["EXACT_APPLY_NO", "VISIT_ONLY", "STANDALONE"].includes(e.alignmentMethod)).length;
  const independentCnt = episodes.filter(e=>e.alignmentMethod==="STANDALONE").length;
  const conflictCnt = episodes.filter((e) => e.crossModalQcStatus === "CONFLICT_BLOCKED").length;

  return (
    <div>
      {scope.banner}
      <div className="page-header">
        <div>
          <h1 className="page-title">数据融合</h1>
          <p className="page-desc">
            {activeTenant.projectDuty?"按来源就诊号核对。缺少就诊号时，影像与文书按时间窗列出候选，检验按原始采样时刻核对，均需独立复核。":
              "按患者与就诊双重核对。时间窗只用于筛选候选，挂接和解绑均需另一位审核人复核。"}
          </p>
        </div>
        {canEdit&&!scope.id&&<div className="page-actions">
          <button type="button" className="btn" disabled={fusing} onClick={handleSaveCurrentPolicy}>
            保存当前病种策略
          </button>
          <button type="button" className="btn btn-primary" disabled={fusing} onClick={handleExecuteFusion}>
            {fusing ? "融合计算中..." : "全局重算多模态融合"}
          </button>
        </div>}
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">事件包总数</div>
          <div className="kpi-value">{episodes.length}</div>
          <div className="kpi-sub">精确关联 {exactCnt} · 时间窗、配对或复核 {windowCnt} · 仅就诊 {episodes.length-exactCnt-windowCnt-independentCnt} · 独立资料 {independentCnt}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">待核对来源记录</div>
          <div className="kpi-value">{orphans.length}</div>
          <div className="kpi-sub">超时间窗或缺失申请单的 LIS/EMR/PACS</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">四域完备事件包</div>
          <div className="kpi-value">{episodes.filter((e) =>
            (["HIS", "LIS", "EMR", "PACS"] as const).every(m => e.modalitiesBitmap.includes(m))
          ).length}</div>
          <div className="kpi-sub">同时涵盖 HIS + LIS + EMR + PACS</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">未通过质控</div>
          <div className="kpi-value">{conflictCnt}</div>
          <div className="kpi-sub">到质量校验查看冲突或文书复核要求</div>
        </div>
      </div>

      {!activeTenant.projectDuty && <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">关联复核{reviews?" · "+pending.length+" 项待核对":""}</h2>
            <span className="panel-subtitle">核对来源与目标就诊。批准会更新工作版本，已有导出授权随之失效。</span>
          </div>
          <button className="btn" disabled={fusing} onClick={()=>void reload().catch(reportError)}>刷新复核</button>
        </div>
        {!reviews?<div className="empty-state">{reviews===null?"申请加载失败，请刷新复核":"正在核对申请…"}</div>:!pending.length?
          <div className="empty-state">当前范围没有待复核的申请</div>:
          pending.map(r=>{
            const target=episodes.find(e=>e.episodeId===r.episodeId);
            const source=orphans.find(o=>recordKey(o)===recordKey(r));
            return <div className="fusion-review" key={r.id}>
              <div>
                <strong>{r.action==="LINK"?"申请挂接":"申请解绑"} · {r.modality}</strong>
                <span className="text-muted">　{source?.eventDate} {source?.summary}</span>
                <div className="mono text-muted">{r.recordId}</div>
              </div>
              <div>目标就诊　<button className="btn-link" disabled={!target} onClick={()=>target&&openEpisodeDrawer(target)}>{r.episodeId}</button>
                {target&&<div className="text-muted">{target.personId} · {target.anchorEventDate}</div>}
              </div>
              <div>{r.basis}{r.stale&&<div className="sp-warn" role="alert">证据已变化，请退回核对</div>}</div>
              {r.canReview?<div className="page-actions">
                <button className="btn btn-sm" disabled={fusing} onClick={()=>review(r,"RETURN")}>退回</button>
                <button className="btn btn-sm btn-primary" disabled={fusing||r.stale||!target} onClick={()=>review(r,"APPROVE")}>核对通过</button>
              </div>:<span>待其他审核人复核</span>}
            </div>;
          })}
      </section>}

      {canEdit && !scope.id && <>
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">分病种 / 分模态临床时间窗策略配置</h2>
            <span className="panel-subtitle">按入院前、出院后分别设置 0 至 180 天，含边界当天。文书沿用检验前窗，出院后至少 14 天。全局重算使用已保存的设置，保留发布状态。{!activeTenant.projectDuty&&"修改并保存策略会使本库退回草稿，已有导出授权失效。"}</span>
          </div>
        </div>
        <div className="panel-body">
          <div className="form-grid form-grid-4" style={{ marginBottom: 10 }}>
            <div className="field-group">
              <label className="field-label">病种融合策略</label>
              <select value={selectedPolicyId} onChange={(e) => handlePolicySelect(e.target.value)}>
                {policies.map((p) => (
                  <option key={p.policyId} value={p.policyId}>
                    {p.episodeType} {p.deptMatchHint ? `(${p.deptMatchHint})` : "(通用兜底)"}
                  </option>
                ))}
              </select>
            </div>
            <div className="field-group">
              <label className="field-label">LIS 检验窗口 (入院前 / 出院后 天)</label>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
                <input type="number" min={0} max={180} value={lisPreDays} onChange={(e) => setLisPreDays(Number(e.target.value))} title="LIS 前窗天数" />
                <input type="number" min={0} max={180} value={lisPostDays} onChange={(e) => setLisPostDays(Number(e.target.value))} title="LIS 后窗天数" />
              </div>
            </div>
            <div className="field-group">
              <label className="field-label">PACS 影像窗口 (入院前 / 出院后 天)</label>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
                <input type="number" min={0} max={180} value={pacsPreDays} onChange={(e) => setPacsPreDays(Number(e.target.value))} title="PACS 前窗天数" />
                <input type="number" min={0} max={180} value={pacsPostDays} onChange={(e) => setPacsPostDays(Number(e.target.value))} title="PACS 后窗天数" />
              </div>
            </div>
            <div className="field-group">
              <label className="field-label">科室匹配关键词</label>
              <input type="text" value={deptMatchHint} placeholder="留空表示全局默认策略" onChange={(e) => setDeptMatchHint(e.target.value)} />
            </div>
          </div>
        </div>
      </div>

      </>}
      {activeTenant.projectDuty ? <Link className="btn" to={path(activeTenant.tenantId,"fusion",{panel:"independent"})}>复核独立资料 →</Link> :
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">未关联记录 ({orphans.length})</h2>
            <span className="panel-subtitle">请凭来源证据选择同一患者的就诊。日期已平移，无法核实的资料请保持独立。</span>
          </div>
        </div>
        <div className="panel-body-flush">
          {orphans.length === 0 ? (
            <div className="empty-state">已入库记录中没有待挂接项。独立资料保留为单独事件，未入库记录请到质量校验查看。</div>
          ) : (
            <div className="table-wrap">
              <table className="data-table rb-table fusion-orphans">
                <thead>
                  <tr>
                    <th>模态 / 记录号</th>
                    <th>归属患者 EMPI</th>
                    <th>检查日期</th>
                    <th>记录摘要</th>
                    <th>未自动融合原因</th>
                    {canEdit&&<><th>目标就诊与依据</th><th>操作</th></>}
                  </tr>
                </thead>
                <tbody>
                  {orphans.map((o) => {
                    const options = candidates(o);
                    const key=recordKey(o);
                    const submitted=pending.some(r=>recordKey(r)===key);
                    const chosenEp = options.find(e=>e.episodeId===orphanTargets[key])?.episodeId??"";
                    return (
                      <tr key={`${o.modality}_${o.recordId}`}>
                        <td data-field="来源记录">
                          <span className="neutral-chip mono">{o.modality}</span>{" "}
                          <span className="mono" style={{ fontWeight: 600 }}>{o.recordId}</span>
                        </td>
                        <td data-field="归属患者" className="mono">{o.personId}</td>
                        <td data-field="检查日期" className="mono">{o.eventDate}</td>
                        <td data-field="记录摘要"><strong>{o.summary}</strong></td>
                        <td data-field="未关联原因" className="text-muted" style={{ fontSize: 12 }}>{o.reason}</td>
                        {canEdit&&<><td data-field="目标与依据">
                          <select
                            aria-label="挂接目标就诊" disabled={submitted||fusing}
                            className="field-control"
                            value={chosenEp}
                            onChange={(e) =>
                              setOrphanTargets((prev) => ({ ...prev, [key]: e.target.value }))
                            }
                          >
                            <option value="">{options.length?"请选择同患者就诊":"暂无同患者就诊"}</option>
                            {options.map((ep) => (
                              <option key={ep.episodeId} value={ep.episodeId}>
                                {ep.episodeId} ({ep.diagnosisLabel||ep.primaryIcd10Name})
                              </option>
                            ))}
                          </select>
                          {chosenEp&&<select className="field-control" aria-label="挂接依据" disabled={submitted||fusing}
                            value={basis[key]||""} onChange={e=>setBasis(prev=>({...prev,[key]:e.target.value}))}>
                            <option value="">请选择核对依据</option>
                            {reviews?.basis.map(s=><option key={s}>{s}</option>)}
                          </select>}
                        </td>
                        <td data-field="操作">
                          <button
                            type="button"
                            className="btn btn-sm btn-primary"
                            disabled={fusing || !chosenEp || !reviews || !basis[key] || submitted}
                            onClick={() => handleManualLink(o)}
                          >
                            {submitted?"等待复核":"提交挂接"}
                          </button>
                        </td></>}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>}

      {/* 融合事件包列表 */}
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">多模态临床事件融合包列表 ({filteredEpisodes.length})</h2>
            <span className="panel-subtitle">打开「360° 档案」核对原件、各类数据和关联依据，可解绑误关联的记录</span>
          </div>
          <select
            className="field-control"
            style={{ width: 200 }}
            value={categoryFilter}
            onChange={(e) => setCategoryFilter(e.target.value)}
          >
            <option value="ALL">全部事件分类</option>
            {categories.map((cat) => (
              <option key={cat} value={cat}>{cat}</option>
            ))}
          </select>
        </div>
        <div className="panel-body-flush">
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>事件包 ID / EMPI</th>
                  <th>科室 / 锚点日期</th>
                  <th>主诊断 · 原码与目标码</th>
                  <th>对齐方式</th>
                  <th>模态覆盖</th>
                  <th>检验 / 文书 / 影像 / 切片</th>
                  <th>跨模态质控</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {filteredEpisodes.map((ep) => (
                  <tr key={ep.episodeId}>
                    <td>
                      <div className="mono" style={{ fontWeight: 600 }}>{ep.episodeId}</div>
                      <div className="mono text-muted" style={{ fontSize: 11 }}>{ep.personId}</div>
                    </td>
                    <td>
                      <div>{ep.deptLabel || ep.deptName || "--"}</div>
                      <div className="mono text-muted" style={{ fontSize: 11 }}>{ep.anchorEventDate}</div>
                    </td>
                    <td>
                      <div>{ep.diagnosisLabel || ep.primaryIcd10Name}</div>
                      {ep.sourceIcd&&<small>原码 ICD-{ep.sourceIcd[0]} · {ep.sourceIcd[1]}</small>}
                      <div className="mono text-muted" style={{ fontSize: 11 }}>ICD-10 · {ep.primaryIcd10Code||"待映射"}</div>
                    </td>
                    <td>
                      <Alignment episode={ep} />
                    </td>
                    <td>
                      <div className="neutral-chip-list">
                        {ep.modalitiesBitmap.map((m) => <span key={m} className="neutral-chip">{m}</span>)}
                      </div>
                    </td>
                    <td className="mono">
                      {ep.lisMetricCount} / {ep.emrDocumentCount} / {ep.pacsSeriesList.length} / {ep.pathologySlideCount ?? 0}
                    </td>
                    <td>
                      {ep.crossModalQcStatus === "PASS" ? (
                        <StatusDot tone="success" label="质控通过" />
                      ) : (
                        <StatusDot tone="danger" label="冲突拦截" />
                      )}
                    </td>
                    <td>
                      <div style={{ display: "flex", gap: 8, whiteSpace: "nowrap" }}>
                        <button type="button" className="btn-link" onClick={() => openEpisodeDrawer(ep)}>360° 档案</button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
};
