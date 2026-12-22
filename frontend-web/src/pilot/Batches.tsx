import { ResearchBridge } from "./ResearchBridge";
import React, { useEffect, useState } from "react";
import { errorMessage, get, post, request } from "./api";
import type {
  Batch,
  DataRecord,
  Domain,
  Issue,
  Session,
  Template,
} from "./api";
import {
  Confirm,
  date,
  domainName,
  Empty,
  fields,
  Loading,
  Notice,
  Panel,
  Status,
} from "./ui";
import { RecordsTable } from "./Records";

function Upload({
  onDone,
  onCancel,
}: {
  onDone: (batch: Batch) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState("");
  const [purpose, setPurpose] = useState("");
  const [domain, setDomain] = useState<Domain>("VISIT");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!file) {
      setError("请选择一个 CSV 文件。");
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      setError("文件超过 5 MB，请拆分后重新上传。");
      return;
    }
    setBusy(true);
    setError("");
    const body = new FormData();
    body.set("file", file);
    body.set("name", name);
    body.set("purpose", purpose);
    body.set("domain", domain);
    try {
      onDone(await request<Batch>("/batches", { method: "POST", body }));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Panel
      title="导入一个数据批次"
      subtitle="每个批次只上传一种记录。请先确认本次用途属于已授权范围。"
    >
      <form className="p-form" onSubmit={submit}>
        {error && <Notice tone="error">{error}</Notice>}
        <div className="p-form-grid">
          <label>
            批次名称
            <input
              required
              maxLength={120}
              value={name}
              onChange={(e) => setName(e.target.value)}
              disabled={busy}
              placeholder="例如：12 月门诊就诊记录"
              autoFocus
            />
          </label>
          <label>
            数据类型
            <select
              value={domain}
              onChange={(e) => setDomain(e.target.value as Domain)}
              disabled={busy}
            >
              <option value="VISIT">就诊记录</option>
              <option value="LAB">检验记录</option>
            </select>
          </label>
          <label className="p-span-all">
            使用目的
            <textarea
              required
              minLength={4}
              maxLength={500}
              value={purpose}
              onChange={(e) => setPurpose(e.target.value)}
              disabled={busy}
              placeholder="说明本批数据的具体用途、项目或授权范围"
            />
          </label>
          <label className="p-upload p-span-all">
            <span className="p-upload-icon" aria-hidden="true">
              ↑
            </span>
            <strong>{file ? file.name : "选择 CSV 文件"}</strong>
            <span>
              {file
                ? `${(file.size / 1024).toFixed(1)} KB`
                : "UTF-8 编码 · 最大 5 MB · 最多 10,000 条记录"}
            </span>
            <input
              type="file"
              accept=".csv,text/csv"
              required
              onChange={(e) => {
                const f = e.target.files?.[0] || null;
                setFile(f);
                if (f && !name) setName(f.name.replace(/\.csv$/i, ""));
              }}
              disabled={busy}
            />
          </label>
        </div>
        <p className="p-help">
          支持的目标字段：{fields[domain].map(([, label]) => label).join("、")}
          。下一步会让你选择每个字段对应的表头。
        </p>
        <Notice>
          请勿上传影像、PDF、病历正文或含未授权内容的文件。多余列不会进入标准记录，原始文件仅用于本次受控处理。
        </Notice>
        <div className="p-actions p-end">
          <button
            type="button"
            className="p-button"
            onClick={onCancel}
            disabled={busy}
          >
            取消
          </button>
          <button className="p-button p-primary" disabled={busy}>
            {busy ? "正在上传并检查文件…" : "上传并配置字段"}
          </button>
        </div>
      </form>
    </Panel>
  );
}

function BatchDetail({
  id,
  session,
  onBack,
  onExport,
}: {
  id: string;
  session: Session;
  onBack: () => void;
  onExport: (batchId: string, domain: Domain) => void;
}) {
  const [batch, setBatch] = useState<Batch | null>(null);
  const [records, setRecords] = useState<DataRecord[]>([]);
  const [issues, setIssues] = useState<Issue[]>([]);
  const [issuePage, setIssuePage] = useState(1);
  const [templates, setTemplates] = useState<Template[]>([]);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [templateName, setTemplateName] = useState("");
  const [selectedTemplate, setSelectedTemplate] = useState("");
  const [rows, setRows] = useState<number[]>([]);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const [action, setAction] = useState<
    "exclude" | "approve" | "reject" | "revoke" | null
  >(null);
  const [actionError, setActionError] = useState("");
  const canEdit = ["ADMIN", "OPERATOR"].includes(session.user.role);
  const canReview = ["ADMIN", "REVIEWER"].includes(session.user.role);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    Promise.all([
      get<Batch>(`/batches/${id}`, controller.signal),
      get<DataRecord[]>(`/batches/${id}/records`, controller.signal),
      get<Issue[]>(`/batches/${id}/issues`, controller.signal),
      get<Template[]>("/templates", controller.signal),
    ])
      .then(([b, r, i, t]) => {
        setBatch(b);
        setRecords(r);
        setIssues(i);
        setIssuePage(1);
        setTemplates(t);
        setMapping(
          Object.fromEntries(
            fields[b.domain].map(([target]) => [
              target,
              b.mapping?.[target] || b.headers.find((h) => h === target) || "",
            ]),
          ),
        );
        setRows([]);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(errorMessage(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [id, reload]);
  async function process(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const b = await post<Batch>(`/batches/${id}/process`, {
        mapping,
        templateName: templateName.trim() || undefined,
      });
      setBatch(b);
      setMessage("处理已完成。请检查问题清单，再交由另一名账号审核发布。");
      setReload((v) => v + 1);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  async function saveTemplate() {
    if (!batch || !templateName.trim()) {
      setError("请先填写模板名称。");
      return;
    }
    if (fields[batch.domain].some(([field]) => !mapping[field])) {
      setError("请先完成所有必填字段的对应关系。");
      return;
    }
    setBusy(true);
    setError("");
    try {
      await post<Template>("/templates", {
        name: templateName.trim(),
        domain: batch.domain,
        mapping,
      });
      setTemplates(await get<Template[]>("/templates"));
      setMessage("字段模板已保存，下次导入同类表格时可复用。");
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  async function confirm(reason: string) {
    setBusy(true);
    setActionError("");
    try {
      if (action === "exclude")
        await post(`/batches/${id}/exclude`, { rows, reason });
      else if (action === "revoke")
        await post(`/batches/${id}/revoke`, { reason });
      else
        await post(`/batches/${id}/review`, {
          decision: action === "approve" ? "APPROVE" : "REJECT",
          comment: reason,
        });
      setMessage(
        action === "exclude"
          ? "已隔离选中的问题行，原始检查记录仍保留。"
          : action === "approve"
            ? "批次已发布，现在可以在数据查询中检索有效记录。"
            : action === "revoke"
              ? "批次已撤销，相关查询与下载授权已停止。"
              : "审核已驳回，操作员可修正后重新处理。",
      );
      setAction(null);
      setReload((x) => x + 1);
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  const startAction = (next: typeof action) => {
    setAction(next);
    setActionError("");
  };
  if (loading && !batch)
    return (
      <>
        <button className="p-link p-back" onClick={onBack}>
          ← 返回批次列表
        </button>
        {error ? <Notice tone="error">{error}</Notice> : <Loading />}
      </>
    );
  if (!batch)
    return (
      <>
        <button className="p-link p-back" onClick={onBack}>
          ← 返回批次列表
        </button>
        <Notice tone="error">
          {error || "暂时无法读取批次。"}{" "}
          <button className="p-link" onClick={() => setReload((x) => x + 1)}>
            重试
          </button>
        </Notice>
      </>
    );
  const editable =
    canEdit &&
    ["RECEIVED", "READY_REVIEW", "REJECTED", "FAILED"].includes(batch.status);
  const unresolved = issues.filter((i) => !i.resolved);
  const openRows = [...new Set(unresolved.map((i) => i.rowNumber))];
  return (
    <>
      <div className="p-detail-toolbar">
        <button className="p-link p-back" onClick={onBack} disabled={busy}>
          ← 返回批次列表
        </button>
        <button
          className="p-button p-small"
          onClick={() => setReload((x) => x + 1)}
          disabled={busy || loading}
        >
          刷新状态
        </button>
      </div>
      {error && <Notice tone="error">{error}</Notice>}
      {message && <Notice tone="success">{message}</Notice>}
      <section className="p-batch-title">
        <div>
          <div className="p-inline">
            <h2>{batch.name}</h2>
            <Status value={batch.status} />
          </div>
          <p>
            {domainName(batch.domain)} · {batch.createdByName} 上传 ·{" "}
            {date(batch.createdAt)}
          </p>
          <span className="p-code">
            批次 {batch.id} · 版本 {batch.version}
          </span>
        </div>
        {batch.status === "PUBLISHED" && (
          <button
            className="p-button p-primary"
            onClick={() => onExport(batch.id, batch.domain)}
          >
            申请导出
          </button>
        )}
      </section>
      <div className="p-flow">
        <span className="is-done">1 文件接收</span>
        <span className={batch.status !== "RECEIVED" ? "is-done" : ""}>
          2 字段处理
        </span>
        <span className={batch.status === "PUBLISHED" ? "is-done" : ""}>
          3 独立审核
        </span>
        <span className={batch.status === "PUBLISHED" ? "is-done" : ""}>
          4 发布查询
        </span>
      </div>
      <div className="p-stats">
        <div>
          <span>文件记录</span>
          <strong>{batch.totalRows}</strong>
        </div>
        <div>
          <span>有效记录</span>
          <strong>{batch.validRows}</strong>
        </div>
        <div>
          <span>问题行</span>
          <strong>{batch.issueRows}</strong>
        </div>
        <div>
          <span>已隔离</span>
          <strong>{batch.excludedRows}</strong>
        </div>
      </div>
      <div className="p-purpose">
        <strong>使用目的</strong>
        <p>{batch.purpose}</p>
        {batch.reviewComment && (
          <p>
            <strong>最近审核意见：</strong>
            {batch.reviewComment}
          </p>
        )}
      </div>
      {loading && <Loading>正在更新批次状态…</Loading>}
      <Panel
        title="字段对应关系"
        subtitle={
          editable
            ? "把文件中的表头，对应到需要的标准字段。所有字段均为必填。"
            : "本批次使用的字段对应关系。"
        }
      >
        <form className="p-form" onSubmit={process}>
          {editable && templates.some((t) => t.domain === batch.domain) && (
            <label>
              使用已有模板
              <select
                value={selectedTemplate}
                onChange={(e) => {
                  const t = templates.find((t) => t.id === e.target.value);
                  setSelectedTemplate(e.target.value);
                  if (t) {
                    const applied = Object.fromEntries(
                      fields[batch.domain].map(([target]) => [
                        target,
                        batch.headers.includes(t.mapping[target])
                          ? t.mapping[target]
                          : "",
                      ]),
                    );
                    setMapping(applied);
                    if (Object.values(applied).some((v) => !v))
                      setError(
                        "模板中的部分表头不在此文件中，请补齐对应关系。",
                      );
                    else setError("");
                  }
                }}
                disabled={busy}
              >
                <option value="">请选择模板</option>
                {templates
                  .filter((t) => t.domain === batch.domain)
                  .map((t) => (
                    <option value={t.id} key={t.id}>
                      {t.name}
                    </option>
                  ))}
              </select>
            </label>
          )}
          <div className="p-mapping-grid">
            {fields[batch.domain].map(([target, label]) => (
              <label key={target}>
                <span>
                  {label}
                  <small>
                    {target.toLowerCase().includes("date")
                      ? "格式：年-月-日"
                      : ""}
                  </small>
                </span>
                <select
                  required
                  value={mapping[target] || ""}
                  onChange={(e) =>
                    setMapping({ ...mapping, [target]: e.target.value })
                  }
                  disabled={busy || !editable}
                >
                  <option value="">选择源文件表头</option>
                  {batch.headers.map((h) => (
                    <option value={h} key={h}>
                      {h}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          {editable && (
            <>
              <div className="p-form-grid">
                <label>
                  模板名称（可选）
                  <input
                    value={templateName}
                    onChange={(e) => setTemplateName(e.target.value)}
                    disabled={busy}
                    maxLength={100}
                    placeholder="保存后可在下次导入复用"
                  />
                </label>
                <div className="p-actions p-align-bottom">
                  <button
                    className="p-button"
                    type="button"
                    disabled={busy}
                    onClick={() => void saveTemplate()}
                  >
                    保存字段模板
                  </button>
                </div>
              </div>
              {batch.version > 0 && (
                <p className="p-help">
                  重新处理会生成新版本，并清除旧的隔离和审核结果。已发布的数据不能直接重新处理。
                </p>
              )}
              <div className="p-actions p-end">
                <button
                  className="p-button p-primary"
                  disabled={busy || loading}
                >
                  {busy
                    ? "正在处理，请稍候…"
                    : batch.status === "RECEIVED"
                      ? "检查并处理数据"
                      : "重新处理数据"}
                </button>
              </div>
            </>
          )}
        </form>
      </Panel>
      <Panel
        title="问题清单"
        subtitle="这里只展示问题类型和行号，不展示原始患者编号。"
        action={
          editable && openRows.length > 0 ? (
            <button
              className="p-button"
              disabled={busy || rows.length === 0}
              onClick={() => startAction("exclude")}
            >
              隔离选中问题行（{rows.length}）
            </button>
          ) : undefined
        }
      >
        {issues.length ? (
          <>
            <div className="p-table-scroll">
              <table className="p-table">
                <thead>
                  <tr>
                    {editable && (
                      <th>
                        <input
                          aria-label="选择全部未解决问题行"
                          type="checkbox"
                          checked={
                            openRows.length > 0 &&
                            rows.length === openRows.length
                          }
                          disabled={!openRows.length || busy}
                          onChange={(e) =>
                            setRows(e.target.checked ? openRows : [])
                          }
                        />
                      </th>
                    )}
                    <th>原文件行号</th>
                    <th>问题字段</th>
                    <th>检查说明</th>
                    <th>处理状态</th>
                  </tr>
                </thead>
                <tbody>
                  {issues
                    .slice((issuePage - 1) * 50, issuePage * 50)
                    .map((issue) => (
                      <tr key={issue.id}>
                        {editable && (
                          <td>
                            <input
                              type="checkbox"
                              aria-label={`选择第 ${issue.rowNumber} 行`}
                              disabled={issue.resolved || busy}
                              checked={rows.includes(issue.rowNumber)}
                              onChange={(e) =>
                                setRows((prev) =>
                                  e.target.checked
                                    ? [...new Set([...prev, issue.rowNumber])]
                                    : prev.filter((n) => n !== issue.rowNumber),
                                )
                              }
                            />
                          </td>
                        )}
                        <td>{issue.rowNumber}</td>
                        <td>
                          {fields[batch.domain].find(
                            ([field]) => field === issue.field,
                          )?.[1] || issue.field}
                        </td>
                        <td>
                          {issue.message}
                          {issue.resolutionReason && (
                            <small>隔离说明：{issue.resolutionReason}</small>
                          )}
                        </td>
                        <td>
                          <Status
                            value={issue.resolved ? "EXCLUDED" : "BLOCKED"}
                          />
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
            <p className="p-table-note">
              {issues.length > 50 && (
                <span className="p-pagination">
                  <span>
                    共 {issues.length} 项问题 · 第 {issuePage} /{" "}
                    {Math.ceil(issues.length / 50)} 页
                  </span>
                  <span className="p-actions">
                    <button
                      className="p-button p-small"
                      disabled={issuePage <= 1}
                      onClick={() => setIssuePage((p) => p - 1)}
                    >
                      上一页
                    </button>
                    <button
                      className="p-button p-small"
                      disabled={issuePage * 50 >= issues.length}
                      onClick={() => setIssuePage((p) => p + 1)}
                    >
                      下一页
                    </button>
                  </span>
                </span>
              )}
              隔离后该行不会发布。若需修复内容，请修改源文件后新建批次；不要通过隔离掩盖本应修正的数据。
            </p>
          </>
        ) : (
          <Empty
            title={
              batch.status === "RECEIVED"
                ? "处理后在这里查看问题"
                : "本批次没有检查问题"
            }
          >
            {batch.status === "RECEIVED"
              ? "先完成字段对应，再开始处理。"
              : "请继续检查标准记录并交由另一名账号审核。"}
          </Empty>
        )}
      </Panel>
      <Panel
        title="标准记录预览"
        subtitle="患者与就诊编号已转换为脱敏键。仅有效记录会进入发布查询。"
      >
        <RecordsTable records={records} showStatus />
      </Panel>
      {batch.status === "READY_REVIEW" && (
        <Panel
          title="发布审核"
          subtitle="上传、处理或隔离过本版本的人不能自审。审核通过后，有效记录才会出现在正式查询中。"
        >
          <div className="p-form">
            {unresolved.length > 0 && (
              <Notice tone="error">
                还有 {openRows.length}{" "}
                行未解决的阻断问题，请先隔离或重新处理，不能直接发布。
              </Notice>
            )}
            {!canReview ? (
              <Notice>请交由管理员或审核员复核本批次。</Notice>
            ) : batch.createdBy === session.user.id ? (
              <Notice>
                你是本批次的上传者，请由另一名审核员登录后完成发布审核。
              </Notice>
            ) : (
              <div className="p-actions">
                <button
                  className="p-button"
                  disabled={busy}
                  onClick={() => startAction("reject")}
                >
                  驳回并说明原因
                </button>
                <button
                  className="p-button p-primary"
                  disabled={
                    busy || unresolved.length > 0 || batch.validRows === 0
                  }
                  onClick={() => startAction("approve")}
                >
                  审核通过并发布
                </button>
              </div>
            )}
          </div>
        </Panel>
      )}
      {batch.status === "PUBLISHED" && canEdit && (
        <ResearchBridge key={batch.id} batchId={batch.id} domain={batch.domain} session={session} />
      )}
      {batch.status === "PUBLISHED" && canReview && (
        <div className="p-actions p-end">
          <button
            className="p-button p-danger"
            disabled={busy}
            onClick={() => startAction("revoke")}
          >
            撤销本批次发布
          </button>
        </div>
      )}
      {action && (
        <Confirm
          title={
            action === "exclude"
              ? "隔离选中的问题行"
              : action === "approve"
                ? "确认审核并发布"
                : action === "reject"
                  ? "驳回本批次"
                  : "撤销批次发布"
          }
          description={
            action === "exclude"
              ? `将隔离 ${rows.length} 行。隔离行不会进入正式查询与导出，操作记录将保留。`
              : action === "approve"
                ? `将发布 ${batch.validRows} 条有效记录。请确认字段、检查结果及用途均已复核。`
                : action === "reject"
                  ? "操作员会看到你的意见，可修正后重新处理。"
                  : "撤销后，本批次不再出现在正式查询中，相关下载授权失效。"
          }
          actionLabel={action === "approve" ? "确认发布" : "确认提交"}
          reasonLabel={action === "approve" ? "审核意见" : "处理原因"}
          busy={busy}
          error={actionError}
          onClose={() => setAction(null)}
          onConfirm={(reason) => void confirm(reason)}
        />
      )}
    </>
  );
}

export function Batches({
  session,
  onExport,
}: {
  session: Session;
  onExport: (batchId: string, domain: Domain) => void;
}) {
  const [batches, setBatches] = useState<Batch[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [reload, setReload] = useState(0);
  const [upload, setUpload] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const canEdit = ["ADMIN", "OPERATOR"].includes(session.user.role);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    get<Batch[]>("/batches", controller.signal)
      .then(setBatches)
      .catch((e) => {
        if (!controller.signal.aborted) setError(errorMessage(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [reload, selected]);
  if (selected)
    return (
      <BatchDetail
        id={selected}
        session={session}
        onBack={() => {
          setSelected(null);
          setReload((x) => x + 1);
        }}
        onExport={onExport}
      />
    );
  return (
    <>
      {message && <Notice tone="success">{message}</Notice>}
      {error && (
        <Notice tone="error">
          {error}{" "}
          <button className="p-link" onClick={() => setReload((x) => x + 1)}>
            重试
          </button>
        </Notice>
      )}
      {upload ? (
        <Upload
          onCancel={() => setUpload(false)}
          onDone={(batch) => {
            setUpload(false);
            setSelected(batch.id);
            setMessage(
              batch.duplicate
                ? "发现相同文件与用途，已打开原批次，未重复创建。"
                : "文件已接收，请继续完成字段对应。",
            );
          }}
        />
      ) : (
        <>
          <div className="p-intro-strip">
            <div>
              <strong>把一批数据从接收，带到可用。</strong>
              <p>先检查字段与问题，再交给另一名同事审核。所有步骤都有记录。</p>
            </div>
            {canEdit && (
              <button
                className="p-button p-primary"
                onClick={() => setUpload(true)}
              >
                ＋ 导入 CSV 批次
              </button>
            )}
          </div>
          <div className="p-stats">
            <div>
              <span>全部批次</span>
              <strong>{loading ? "—" : batches.length}</strong>
            </div>
            <div>
              <span>待处理</span>
              <strong>
                {loading
                  ? "—"
                  : batches.filter((b) =>
                      ["RECEIVED", "FAILED", "REJECTED"].includes(b.status),
                    ).length}
              </strong>
            </div>
            <div>
              <span>待发布审核</span>
              <strong>
                {loading
                  ? "—"
                  : batches.filter((b) => b.status === "READY_REVIEW").length}
              </strong>
            </div>
            <div>
              <span>已发布</span>
              <strong>
                {loading
                  ? "—"
                  : batches.filter((b) => b.status === "PUBLISHED").length}
              </strong>
            </div>
          </div>
        </>
      )}
      <Panel
        title="批次列表"
        subtitle="状态来自已保存的处理与审核结果。"
        action={
          <button
            className="p-button p-small"
            onClick={() => setReload((x) => x + 1)}
            disabled={loading}
          >
            刷新
          </button>
        }
      >
        {loading ? (
          <Loading />
        ) : batches.length ? (
          <div className="p-table-scroll">
            <table className="p-table">
              <thead>
                <tr>
                  <th>批次 / 文件</th>
                  <th>类型</th>
                  <th>记录数</th>
                  <th>状态</th>
                  <th>上传人 / 时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {batches.map((batch) => (
                  <tr key={batch.id}>
                    <td>
                      <button
                        className="p-link p-title-link"
                        onClick={() => setSelected(batch.id)}
                      >
                        {batch.name}
                      </button>
                      <small>{batch.fileName}</small>
                    </td>
                    <td>{domainName(batch.domain)}</td>
                    <td>
                      {batch.totalRows}
                      <small>
                        有效 {batch.validRows} / 隔离 {batch.excludedRows}
                      </small>
                    </td>
                    <td>
                      <Status value={batch.status} />
                    </td>
                    <td>
                      {batch.createdByName}
                      <small>{date(batch.createdAt)}</small>
                    </td>
                    <td>
                      <button
                        className="p-link"
                        onClick={() => setSelected(batch.id)}
                      >
                        查看与处理 →
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title={error ? "批次暂不可用" : "还没有导入批次"}>
            {error
              ? "请检查服务连接后重试。"
              : canEdit
                ? "点击「导入 CSV 批次」，从一份授权的就诊或检验表格开始。"
                : "等待数据操作员导入并处理后，你可以在这里进行发布审核。"}
          </Empty>
        )}
      </Panel>
    </>
  );
}
