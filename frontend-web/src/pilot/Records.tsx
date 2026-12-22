import { useEffect, useState } from "react";
import { errorMessage, get } from "./api";
import type { DataRecord, Domain, RecordPage } from "./api";
import { Empty, Loading, Notice, Panel, short, Status } from "./ui";

export function RecordsTable({
  records,
  showStatus = false,
  onExport,
}: {
  records: DataRecord[];
  showStatus?: boolean;
  onExport?: (batchId: string, domain: Domain) => void;
}) {
  const [previewPage, setPreviewPage] = useState(1);
  useEffect(() => setPreviewPage(1), [records]);
  if (!records.length)
    return (
      <Empty title="暂无可显示的记录">
        处理完成或发布审核通过后，记录将在这里出现。
      </Empty>
    );
  return (
    <>
      <div className="p-table-scroll">
        <table className="p-table">
          <thead>
            <tr>
              <th>脱敏患者编号</th>
              <th>脱敏就诊编号</th>
              <th>科室 / 就诊日期</th>
              <th>检验项目</th>
              <th>数值 / 单位</th>
              <th>检验日期</th>
              {showStatus ? (
                <>
                  <th>原文件行号</th>
                  <th>检查结果</th>
                </>
              ) : (
                <>
                  <th>来源批次</th>
                  {onExport && <th>操作</th>}
                </>
              )}
            </tr>
          </thead>
          <tbody>
            {records
              .slice((previewPage - 1) * 50, previewPage * 50)
              .map((row) => (
                <tr key={row.id}>
                  <td className="p-code" title={row.patientKey}>
                    {short(row.patientKey || "—")}
                  </td>
                  <td className="p-code" title={row.visitKey}>
                    {short(row.visitKey || "—")}
                  </td>
                  <td>
                    <strong>{row.department || "—"}</strong>
                    <small>{row.visitDate || "—"}</small>
                  </td>
                  <td>{row.testName || "—"}</td>
                  <td>
                    {row.value === null || row.value === undefined
                      ? "—"
                      : `${row.value} ${row.unit || ""}`}
                  </td>
                  <td>{row.testDate || "—"}</td>
                  {showStatus ? (
                    <>
                      <td>{row.rowNumber}</td>
                      <td>
                        <Status value={row.status} />
                      </td>
                    </>
                  ) : (
                    <>
                      <td className="p-code" title={row.batchId}>
                        {short(row.batchId)}
                        <small>版本 {row.batchVersion}</small>
                      </td>
                      {onExport && (
                        <td>
                          <button
                            className="p-link"
                            onClick={() => onExport(row.batchId, row.domain)}
                          >
                            申请导出本批次
                          </button>
                        </td>
                      )}
                    </>
                  )}
                </tr>
              ))}
          </tbody>
        </table>
      </div>
      {records.length > 50 && (
        <div className="p-pagination">
          <span>
            共 {records.length} 条 · 第 {previewPage} /{" "}
            {Math.ceil(records.length / 50)} 页
          </span>
          <div className="p-actions">
            <button
              className="p-button p-small"
              disabled={previewPage <= 1}
              onClick={() => setPreviewPage((p) => p - 1)}
            >
              上一页
            </button>
            <button
              className="p-button p-small"
              disabled={previewPage * 50 >= records.length}
              onClick={() => setPreviewPage((p) => p + 1)}
            >
              下一页
            </button>
          </div>
        </div>
      )}
    </>
  );
}

export function Records({
  onExport,
}: {
  onExport: (batchId: string, domain: Domain) => void;
}) {
  const [form, setForm] = useState({
    patientKey: "",
    department: "",
    from: "",
    to: "",
    batchId: "",
  });
  const [filters, setFilters] = useState(form);
  const [page, setPage] = useState(1);
  const [data, setData] = useState<RecordPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    setData(null);
    const params = new URLSearchParams({ page: String(page), pageSize: "20" });
    Object.entries(filters).forEach(([k, v]) => {
      if (v.trim()) params.set(k, v.trim());
    });
    get<RecordPage>(`/records?${params}`, controller.signal)
      .then(setData)
      .catch((e) => {
        if (!controller.signal.aborted) setError(errorMessage(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [filters, page, refresh]);
  return (
    <>
      <Notice>
        这里只显示已发布批次中的有效记录。导出需要单独申请，并由两名不同的审核人批准。
      </Notice>
      <Panel title="查找记录" subtitle="可按科室、就诊日期或脱敏编号缩小范围。">
        <form
          className="p-form p-filter-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (form.from && form.to && form.from > form.to) {
              setError("开始日期不能晚于结束日期。");
              return;
            }
            setPage(1);
            setFilters({ ...form });
          }}
        >
          <label>
            科室
            <input
              value={form.department}
              onChange={(e) => setForm({ ...form, department: e.target.value })}
              placeholder="输入科室名称"
            />
          </label>
          <label>
            就诊日期从
            <input
              type="date"
              value={form.from}
              onChange={(e) => setForm({ ...form, from: e.target.value })}
            />
          </label>
          <label>
            至
            <input
              type="date"
              min={form.from || undefined}
              value={form.to}
              onChange={(e) => setForm({ ...form, to: e.target.value })}
            />
          </label>
          <label>
            脱敏患者编号
            <input
              value={form.patientKey}
              onChange={(e) => setForm({ ...form, patientKey: e.target.value })}
              placeholder="完整脱敏编号"
            />
          </label>
          <label>
            批次编号
            <input
              value={form.batchId}
              onChange={(e) => setForm({ ...form, batchId: e.target.value })}
              placeholder="可留空"
            />
          </label>
          <div className="p-actions">
            <button className="p-button p-primary" disabled={loading}>
              查询
            </button>
            <button
              type="button"
              className="p-button"
              onClick={() => {
                const empty = {
                  patientKey: "",
                  department: "",
                  from: "",
                  to: "",
                  batchId: "",
                };
                setForm(empty);
                setFilters(empty);
                setPage(1);
              }}
            >
              清空条件
            </button>
          </div>
        </form>
      </Panel>
      {error && (
        <Notice tone="error">
          {error}{" "}
          <button className="p-link" onClick={() => setRefresh((x) => x + 1)}>
            重试
          </button>
        </Notice>
      )}
      <Panel
        title="已发布数据"
        subtitle={
          data ? `共 ${data.total} 条符合条件的记录` : "正在读取记录数量"
        }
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
        ) : data?.items.length ? (
          <RecordsTable records={data.items} onExport={onExport} />
        ) : (
          <Empty title={error ? "数据暂不可用" : "没有符合条件的已发布记录"}>
            {error
              ? "请重试连接，页面不会使用示例记录替代。"
              : "尝试调整条件，或等待操作员上传、审核员发布数据。"}
          </Empty>
        )}
        {data && data.total > 0 && (
          <div className="p-pagination">
            <span>
              第 {page} / {Math.max(1, Math.ceil(data.total / data.pageSize))}{" "}
              页
            </span>
            <div className="p-actions">
              <button
                className="p-button p-small"
                disabled={loading || page <= 1}
                onClick={() => setPage((x) => x - 1)}
              >
                上一页
              </button>
              <button
                className="p-button p-small"
                disabled={loading || page * data.pageSize >= data.total}
                onClick={() => setPage((x) => x + 1)}
              >
                下一页
              </button>
            </div>
          </div>
        )}
      </Panel>
    </>
  );
}
