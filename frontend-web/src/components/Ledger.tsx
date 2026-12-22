import { useState } from "react";
import type { ResearchDatasetRecord } from "../types/cdm";

const PAGE_SIZE = 10;

export function useLedger<T>(
  records: T[],
  label: string,
  placeholder: string,
  fields: (record: T) => (string | undefined)[],
) {
  const [term, setTerm] = useState("");
  const [page, setPage] = useState(1);
  const words = term.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const matches = words.length ? records.filter(record => {
    const text = fields(record).join(" ").toLowerCase();
    return words.every(word => text.includes(word));
  }) : records;
  const pages = Math.ceil(matches.length / PAGE_SIZE);
  const current = Math.max(1, Math.min(page, pages));
  const rows = matches.slice((current - 1) * PAGE_SIZE, current * PAGE_SIZE);
  const search = (value: string) => {
    setTerm(value);
    setPage(1);
  };
  const controls = records.length > 0 && <div className="ledger-controls">
    <input type="search" aria-label={label} placeholder={placeholder}
      value={term} onChange={event => search(event.target.value)} />
    <span aria-live="polite">匹配 {matches.length} 项，共 {records.length} 项</span>
    {term && <button type="button" className="btn-link" onClick={() => search("")}>清空检索</button>}
    {pages > 1 && <div className="ledger-pages">
      <button type="button" className="btn btn-sm" disabled={current === 1} onClick={() => setPage(current - 1)}>上一页</button>
      <span>{current} / {pages}</span>
      <button type="button" className="btn btn-sm" disabled={current === pages} onClick={() => setPage(current + 1)}>下一页</button>
    </div>}
  </div>;
  return { controls, rows, reset: () => search("") };
}

export function useDatasetLedger(datasets: ResearchDatasetRecord[]) {
  return useLedger(datasets, "检索科研数据集版本", "名称、版本号、编号或指纹", d =>
    [d.name, d.versionTag, d.datasetId, d.sm3Fingerprint, d.description]);
}
