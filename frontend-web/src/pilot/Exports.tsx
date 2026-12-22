import React, { useEffect, useState } from "react";
import { downloadExport, errorMessage, get, post } from "./api";
import type { Domain, ExportRequest, PublishedBatch, Session } from "./api";
import {
  Confirm,
  date,
  domainName,
  Empty,
  exportFields,
  Loading,
  Notice,
  Panel,
  short,
  Status,
} from "./ui";

function ExportForm({
  batches,
  preset,
  onDone,
  onCancel,
}: {
  batches: PublishedBatch[];
  preset?: { batchId: string; domain: Domain };
  onDone: () => void;
  onCancel: () => void;
}) {
  const [batchId, setBatchId] = useState(preset?.batchId || "");
  const [domain, setDomain] = useState<Domain>(preset?.domain || "VISIT");
  const [selectedFields, setSelectedFields] = useState<string[]>([
    "patientKey",
    "visitKey",
    "department",
    "visitDate",
  ]);
  const [purpose, setPurpose] = useState("");
  const [hours, setHours] = useState(24);
  const [downloads, setDownloads] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const selected = batches.find((b) => b.id === batchId);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedFields.length) {
      setError("请至少选择一个导出字段。");
      return;
    }
    setBusy(true);
    setError("");
    try {
      await post<ExportRequest>("/exports", {
        batchId,
        fields: selectedFields,
        purpose,
        expiresInHours: hours,
        maxDownloads: downloads,
      });
      onDone();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Panel
      title="申请导出数据"
      subtitle="只申请本次工作需要的字段。批准后，文件仅允许申请人下载。"
    >
      <form className="p-form" onSubmit={submit}>
        {error && <Notice tone="error">{error}</Notice>}
        <label>
          已发布批次
          <select
            required
            value={batchId}
            disabled={busy}
            onChange={(e) => {
              setBatchId(e.target.value);
              const b = batches.find((b) => b.id === e.target.value);
              if (b) {
                setDomain(b.domain);
                if (b.domain === "VISIT")
                  setSelectedFields((prev) =>
                    prev.filter((f) =>
                      exportFields.slice(0, 4).some(([key]) => key === f),
                    ),
                  );
              }
            }}
          >
            <option value="">请选择批次</option>
            {preset && !batches.some((b) => b.id === preset.batchId) && (
              <option value={preset.batchId}>
                查询所选批次 · {short(preset.batchId)}
              </option>
            )}
            {batches.map((b) => (
              <option key={b.id} value={b.id}>
                {b.name} · {domainName(b.domain)} · {b.validRows} 条
              </option>
            ))}
          </select>
        </label>
        <Notice>
          申请范围是所选批次的全部有效记录
          {selected
            ? `（${selected.validRows} 条，版本 ${selected.version}）`
            : ""}
          ，不等同于查询页当前筛选结果。将固定申请时的数据版本。
        </Notice>
        <fieldset className="p-fieldset">
          <legend>允许导出的字段</legend>
          <div className="p-check-grid">
            {exportFields
              .filter((_, index) => domain === "LAB" || index < 4)
              .map(([field, label]) => (
                <label className="p-check" key={field}>
                  <input
                    type="checkbox"
                    disabled={busy}
                    checked={selectedFields.includes(field)}
                    onChange={(e) =>
                      setSelectedFields((prev) =>
                        e.target.checked
                          ? [...prev, field]
                          : prev.filter((v) => v !== field),
                      )
                    }
                  />
                  {label}
                </label>
              ))}
          </div>
        </fieldset>
        <label>
          具体使用目的
          <textarea
            required
            minLength={4}
            maxLength={500}
            value={purpose}
            onChange={(e) => setPurpose(e.target.value)}
            disabled={busy}
            placeholder="说明用途、使用人员及授权范围，供两名审核人复核"
          />
        </label>
        <div className="p-form-grid">
          <label>
            有效时长（小时）
            <input
              type="number"
              min={1}
              max={72}
              step={1}
              value={hours}
              onChange={(e) => setHours(Number(e.target.value))}
              required
              disabled={busy}
            />
            <small>从申请创建时开始计时，最多 72 小时。</small>
          </label>
          <label>
            最多下载次数
            <input
              type="number"
              min={1}
              max={5}
              step={1}
              value={downloads}
              onChange={(e) => setDownloads(Number(e.target.value))}
              required
              disabled={busy}
            />
            <small>每次成功获取文件都会扣减一次，最多 5 次。</small>
          </label>
        </div>
        <div className="p-actions p-end">
          <button
            type="button"
            className="p-button"
            onClick={onCancel}
            disabled={busy}
          >
            取消
          </button>
          <button className="p-button p-primary" disabled={busy || !batchId}>
            {busy ? "正在提交申请…" : "提交申请，等待双人审核"}
          </button>
        </div>
      </form>
    </Panel>
  );
}

export function Exports({
  session,
  preset,
}: {
  session: Session;
  preset?: { batchId: string; domain: Domain };
}) {
  const [items, setItems] = useState<ExportRequest[]>([]);
  const [batches, setBatches] = useState<PublishedBatch[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [create, setCreate] = useState(Boolean(preset));
  const [refresh, setRefresh] = useState(0);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [downloading, setDownloading] = useState<string | null>(null);
  const [action, setAction] = useState<{
    request: ExportRequest;
    kind: "APPROVE" | "REJECT" | "REVOKE";
  } | null>(null);
  const [actionError, setActionError] = useState("");
  const canReview = ["ADMIN", "REVIEWER"].includes(session.user.role);
  useEffect(() => {
    if (preset) setCreate(true);
  }, [preset]);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    Promise.all([
      get<ExportRequest[]>("/exports", controller.signal),
      get<PublishedBatch[]>("/published-batches", controller.signal),
    ])
      .then(([e, b]) => {
        setItems(e);
        setBatches(b);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(errorMessage(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [refresh]);
  async function confirm(reason: string) {
    if (!action) return;
    setBusy(true);
    setActionError("");
    try {
      await post(
        `/exports/${action.request.id}/${action.kind === "REVOKE" ? "revoke" : "review"}`,
        action.kind === "REVOKE"
          ? { reason }
          : { decision: action.kind, comment: reason },
      );
      setMessage(
        action.kind === "REVOKE"
          ? "导出授权已撤销，后续下载将被阻止。"
          : action.kind === "REJECT"
            ? "已驳回该申请，意见已保存。"
            : "你的审核意见已保存。只有两名不同审核人均通过后，申请人才可下载。",
      );
      setAction(null);
      setRefresh((x) => x + 1);
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  async function download(item: ExportRequest) {
    setDownloading(item.id);
    setError("");
    setMessage("");
    try {
      await downloadExport(item.id);
      setMessage(
        "文件已交给浏览器下载，下载记录与次数已更新。请在浏览器下载列表中查看。",
      );
      setRefresh((x) => x + 1);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setDownloading(null);
    }
  }
  function start(
    request: ExportRequest,
    kind: "APPROVE" | "REJECT" | "REVOKE",
  ) {
    setAction({ request, kind });
    setActionError("");
  }
  return (
    <>
      {error && (
        <Notice tone="error">
          {error}{" "}
          <button className="p-link" onClick={() => setRefresh((x) => x + 1)}>
            重试
          </button>
        </Notice>
      )}
      {message && <Notice tone="success">{message}</Notice>}
      {create ? (
        <ExportForm
          key={preset?.batchId || "new"}
          batches={batches}
          preset={preset}
          onCancel={() => setCreate(false)}
          onDone={() => {
            setCreate(false);
            setMessage(
              "导出申请已提交，需要两名不同账号审核；申请人不能审核自己的申请。",
            );
            setRefresh((x) => x + 1);
          }}
        />
      ) : (
        <div className="p-intro-strip">
          <div>
            <strong>数据带出之前，再多一份确认。</strong>
            <p>独立双人审核 · 限定字段 · 到期失效 · 限次下载</p>
          </div>
          <button
            className="p-button p-primary"
            onClick={() => setCreate(true)}
            disabled={loading}
          >
            ＋ 新建导出申请
          </button>
        </div>
      )}
      <Panel
        title={canReview ? "本院导出申请" : "我的导出申请"}
        subtitle="审批结果、有效时间与下载次数均由服务端核验。"
        action={
          <button
            className="p-button p-small"
            disabled={loading}
            onClick={() => setRefresh((x) => x + 1)}
          >
            刷新
          </button>
        }
      >
        {loading ? (
          <Loading />
        ) : items.length ? (
          <div className="p-export-list">
            {items.map((item) => {
              const mine = item.requestedBy === session.user.id;
              const pending = ["PENDING_FIRST", "PENDING_SECOND"].includes(
                item.status,
              );
              const alreadyReviewed =
                item.firstReviewer === session.user.id ||
                item.secondReviewer === session.user.id;
              const reviewable =
                canReview && !mine && !alreadyReviewed && pending;
              const downloadable =
                mine &&
                item.status === "APPROVED" &&
                item.downloadCount < item.maxDownloads &&
                new Date(item.expiresAt).getTime() > Date.now();
              return (
                <article className="p-export-card" key={item.id}>
                  <div className="p-export-top">
                    <div>
                      <div className="p-inline">
                        <h3>{item.batchName}</h3>
                        <Status value={item.status} />
                      </div>
                      <p>
                        {item.requestedByName} 申请 · {date(item.createdAt)} ·{" "}
                        {item.recordCount} 条记录
                      </p>
                    </div>
                    <button
                      className="p-link"
                      aria-expanded={expanded === item.id}
                      onClick={() =>
                        setExpanded(expanded === item.id ? null : item.id)
                      }
                    >
                      {expanded === item.id ? "收起详情 ↑" : "申请详情 ↓"}
                    </button>
                  </div>
                  <p className="p-export-purpose">{item.purpose}</p>
                  <div className="p-export-foot">
                    <span>
                      有效至 {date(item.expiresAt)}{" "}
                      <span className="p-dot-separator">·</span> 已下载{" "}
                      {item.downloadCount} / {item.maxDownloads} 次
                    </span>
                    <div className="p-actions">
                      {reviewable && (
                        <>
                          <button
                            className="p-button p-small"
                            onClick={() => start(item, "REJECT")}
                          >
                            驳回
                          </button>
                          <button
                            className="p-button p-primary p-small"
                            onClick={() => start(item, "APPROVE")}
                          >
                            {item.status === "PENDING_FIRST"
                              ? "第一人审核"
                              : "第二人审核"}
                          </button>
                        </>
                      )}
                      {pending && mine && (
                        <span className="p-muted">等待独立审核</span>
                      )}
                      {pending && alreadyReviewed && (
                        <span className="p-muted">你已审核，等待另一人</span>
                      )}
                      {downloadable && (
                        <button
                          className="p-button p-primary p-small"
                          disabled={downloading !== null}
                          onClick={() => void download(item)}
                        >
                          {downloading === item.id ? "正在下载…" : "下载 CSV"}
                        </button>
                      )}
                      {item.status === "APPROVED" &&
                        mine &&
                        item.downloadCount >= item.maxDownloads && (
                          <span className="p-muted">下载次数已用完</span>
                        )}
                      {(mine || canReview) &&
                        [
                          "PENDING_FIRST",
                          "PENDING_SECOND",
                          "APPROVED",
                        ].includes(item.status) && (
                          <button
                            className="p-button p-small p-danger"
                            onClick={() => start(item, "REVOKE")}
                          >
                            撤销
                          </button>
                        )}
                    </div>
                  </div>
                  {expanded === item.id && (
                    <div className="p-export-detail">
                      <dl>
                        <div>
                          <dt>申请编号</dt>
                          <dd className="p-code">{item.id}</dd>
                        </div>
                        <div>
                          <dt>批次版本</dt>
                          <dd>{item.batchVersion}</dd>
                        </div>
                        <div>
                          <dt>导出字段</dt>
                          <dd>
                            {item.fields
                              .map(
                                (f) =>
                                  exportFields.find(
                                    ([key]) => key === f,
                                  )?.[1] || f,
                              )
                              .join("、")}
                          </dd>
                        </div>
                        <div>
                          <dt>第一人审核</dt>
                          <dd>{item.firstReviewer ? "已通过" : "待审核"}</dd>
                        </div>
                        <div>
                          <dt>第二人审核</dt>
                          <dd>{item.secondReviewer ? "已通过" : "待审核"}</dd>
                        </div>
                        {item.fileHash && (
                          <div>
                            <dt>下载文件摘要</dt>
                            <dd className="p-code">{item.fileHash}</dd>
                          </div>
                        )}
                      </dl>
                      {item.reviewComments?.length > 0 && (
                        <div>
                          <strong>审核意见</strong>
                          <ul>
                            {item.reviewComments.map((comment, i) => (
                              <li key={i}>{comment}</li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </div>
                  )}
                </article>
              );
            })}
          </div>
        ) : (
          <Empty title={error ? "申请暂不可用" : "还没有导出申请"}>
            {error
              ? "请恢复服务连接后重试。"
              : "先发布数据批次，再提交具体用途与所需字段。"}
          </Empty>
        )}
      </Panel>
      {action && (
        <Confirm
          title={
            action.kind === "REVOKE"
              ? "撤销导出授权"
              : action.kind === "REJECT"
                ? "驳回导出申请"
                : "审核导出申请"
          }
          description={
            action.kind === "REVOKE"
              ? "撤销后将停止后续下载；已下载的文件无法从接收者设备自动收回。"
              : action.kind === "REJECT"
                ? "请说明不予导出的原因，申请人会看到你的意见。"
                : `请确认 ${action.request.recordCount} 条记录的范围、字段与用途符合授权。你的审核会被记录，且不能代替另一位审核人。`
          }
          reasonLabel={action.kind === "REVOKE" ? "撤销原因" : "审核意见"}
          actionLabel={action.kind === "APPROVE" ? "确认审核通过" : "确认提交"}
          onClose={() => setAction(null)}
          onConfirm={(reason) => void confirm(reason)}
          busy={busy}
          error={actionError}
        />
      )}
    </>
  );
}
