import { useState } from "react";
import type { Domain, Session } from "./api";
import { Notice, Panel } from "./ui";

type Workspace = { tenantId: string; hospitalName: string; isSample: boolean; activeStatus: string; projectId?:string; projectDuty?:string; available?:boolean; sourceUnavailable?: boolean };
type Transfer = { targetBatchId: string; importedRows: number; duplicate: boolean; version: number };
type Props = { batchId: string; domain: Domain; session: Session };

async function research<T>(endpoint: string, init?: RequestInit): Promise<T> {
  const response = await fetch("/api/research/v1" + endpoint, {
    credentials: "same-origin",
    signal: AbortSignal.timeout(45000),
    ...init,
  });
  if (response.status === 401) window.dispatchEvent(new Event("pilot-session-expired"));
  const result = await response.json().catch(() => null);
  if (!response.ok || result?.code !== 200 || result.data == null)
    throw new Error(result?.message || "科研库没有确认结果，请检查服务连接后重试。");
  return result.data;
}

export function ResearchBridge({ batchId, domain, session }: Props) {
  const [targets, setTargets] = useState<Workspace[]>();
  const [selected, setSelected] = useState("");
  const [result, setResult] = useState<Transfer>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const canWrite = ["ADMIN", "OPERATOR"].includes(session.user.role);
  if (!canWrite) return null;
  async function perform(loadOnly: boolean) {
    setBusy(true);
    setError("");
    try {
      if (loadOnly) {
        const workspaces = await research<Workspace[]>("/workspaces");
        setTargets(workspaces.filter(w => w.isSample === false && w.activeStatus === "ACTIVE" && !w.sourceUnavailable &&
          (!w.projectId || w.available && ["OWNER","GOVERN"].includes(w.projectDuty||""))));
      } else if (selected) {
        const data = await research<Transfer>("/bridge/import-published", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": session.csrfToken },
          body: JSON.stringify({ batchId, workspaceId: selected }),
        });
        setResult(data);
      }
    } catch (e) {
      setError(e instanceof Error && !(e instanceof TypeError) && !(e instanceof DOMException)
        ? e.message : "连接中断，请核对科研库后重试。同一个批次不会重复写入。");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Panel title="转入科研库"
      subtitle={domain === "LAB" ? "请先把对应的就诊批次转入同一个科研库。系统会核对患者、就诊编号和日期。" : "仅转入已发布的有效记录，保留去标识编号。姓名和原始文件不会转入。"}
      action={!targets && <button type="button" className="p-button p-small" disabled={busy}
        onClick={() => void perform(true)}>{busy ? "正在读取…" : "选择科研库"}</button>}>
      {(targets || error) && <div className="p-form">
        {error && <Notice tone="error">{error}</Notice>}
        {targets && (targets.length ? <>
          <label>目标科研库
            <select value={selected} disabled={busy} onChange={e => {
              setSelected(e.target.value); setError(""); setResult(undefined);
            }}>
              <option value="">选择非示例科研库</option>
              {targets.map(w => <option key={w.tenantId} value={w.tenantId}>{w.hospitalName}</option>)}
            </select>
          </label>
          {result ? <Notice tone="success">
            {result.duplicate ? "该版本已转入，无需重复操作。" : "已转入，科研库需独立审核后再发布。"}
            版本 {result.version}，共 {result.importedRows} 条。
            {" "}<a className="p-link" href={"/research/?"+new URLSearchParams({tab:"browse",tenantId:selected,batchId:result.targetBatchId})}>预览本批数据 →</a>
            {" "}<a className="p-link" href={"/research/fusion?tenantId=" + encodeURIComponent(selected)}>查看融合结果 →</a>
          </Notice> : <>
            <Notice>转入会更新目标库版本，已发布的科研数据需重新审核。若来源批次撤回，整个关联科研库将暂停访问。</Notice>
            <div className="p-actions p-end">
              <button className="p-button" type="button" disabled={busy} onClick={() => {
                setTargets(undefined); setSelected(""); setError("");
              }}>取消</button>
              <button className="p-button p-primary" type="button" disabled={busy || !selected}
                onClick={() => void perform(false)}>{busy ? "正在转入…" : "确认转入科研库"}</button>
            </div>
          </>}
        </> : <Notice>暂无可用的非示例科研库，请先在科研工作台创建空白库。</Notice>)}
      </div>}
    </Panel>
  );
}
