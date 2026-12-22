import { useEffect, useState } from "react";
import { governanceClient as client } from "../api/governanceClient";
import { usePlatform } from "../context/PlatformContext";
import type { WorkspaceTenant } from "../types/cdm";

export function SystemPage() {
  const { activeTenant, session, tenants, canEdit, switchTenant, notify, reload, reportError } = usePlatform();
  const [editing, setEditing] = useState<WorkspaceTenant>();
  const [verdict, setVerdict] = useState("");
  const [busy, setBusy] = useState(false);
  const auditLogs = client.getAuditChainSnapshot();
  const canAudit = ["ADMIN", "REVIEWER"].includes(session.user.role);

  useEffect(() => { void reload().catch(reportError); }, [reload, reportError]);

  async function verify() {
    setBusy(true);
    setVerdict("");
    try {
      await reload();
      const { data } = await client.verifyAuditChainOnline();
      setVerdict(data.valid ? `已核对 ${data.checkedCount} 条记录，摘要链连续。` :
        `以下记录的摘要不一致：${data.brokenAuditIds.join("、")}`);
    } catch (error) {
      reportError(error);
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (!editing?.hospitalName.trim()) return;
    setBusy(true);
    try {
      await client.updateTenantConfigAsync(editing.tenantId, {
        hospitalName: editing.hospitalName.trim(), description: editing.description?.trim(),
      });
      setEditing(undefined);
      notify("已保存科研库设置。", "success");
    } catch (error) {
      reportError(error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="page-header">
        <div><h1 className="page-title">系统管理</h1>
          <p className="page-desc">切换科研库、核对本库的操作记录。账号权限在院内工作台管理。</p></div>
        <button className="btn" onClick={() => void reload().catch(reportError)}>刷新</button>
      </div>
      <section className="panel">
        <div className="panel-header"><h2 className="panel-title">科研库列表</h2></div>
        <div className="table-wrap">
          <table className="data-table">
            <thead><tr><th>名称</th><th>负责人</th><th>说明</th><th>操作</th></tr></thead>
            <tbody>{tenants.map(t => <tr key={t.tenantId}>
              <td>{t.isSample && <span className="neutral-chip">示例库</span>} {t.hospitalName} {t.tenantId === activeTenant.tenantId && <span className="neutral-chip">当前</span>}</td>
              <td>{t.ownerName}</td><td>{t.description || "—"}</td>
              <td>{t.sourceUnavailable ? "来源已失效" : t.tenantId !== activeTenant.tenantId ?
                <button className="btn-link" onClick={() => switchTenant(t.tenantId)}>切换</button> :
                canEdit ? <button className="btn-link" onClick={() => setEditing(t)}>编辑</button> : "只读"}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </section>
      {editing && <section className="panel">
        <div className="panel-header"><h2 className="panel-title">编辑当前科研库</h2></div>
        <form className="panel-body form-grid" onSubmit={e => { e.preventDefault(); void save(); }}>
          <label>科研库名称<input className="field-control" required maxLength={100} value={editing.hospitalName}
            onChange={e => setEditing({ ...editing, hospitalName: e.target.value })} /></label>
          <label>说明<textarea className="field-control" value={editing.description || ""}
            onChange={e => setEditing({ ...editing, description: e.target.value })} /></label>
          <div className="page-actions">
            <button type="button" className="btn" disabled={busy} onClick={() => setEditing(undefined)}>取消</button>
            <button className="btn btn-primary" disabled={busy || !editing.hospitalName.trim()}>保存设置</button>
          </div>
        </form>
      </section>}
      {canAudit && (
        <div className="panel">
          <div className="panel-header">
            <div><h2 className="panel-title">科研库操作记录</h2>
              <span className="panel-subtitle">展示最近 60 条记录。校验会核对当前科研库的完整摘要链。</span></div>
            <button className="btn" disabled={busy} onClick={() => void verify()}>校验记录</button>
          </div>
          <div className="panel-body">
            {verdict && <p role="status">{verdict}</p>}
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>模块</th>
                    <th>操作事件</th>
                    <th>目标主键</th>
                    <th>操作人</th>
                    <th>变更摘要</th>
                    <th>当前 SM3 链哈希</th>
                    <th>记录时间</th>
                  </tr>
                </thead>
                <tbody>
                  {auditLogs.map((log) => (
                    <tr key={log.auditId}>
                      <td className="mono">{log.auditId}</td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <span className="neutral-chip">{log.moduleCode}</span>
                      </td>
                      <td className="mono" style={{ fontSize: 11.5 }}>{log.actionName}</td>
                      <td className="mono" style={{ fontSize: 11.5 }}>{log.targetKey}</td>
                      <td style={{ whiteSpace: "nowrap" }}>{log.operatorId}</td>
                      <td className="mono text-secondary" style={{ maxWidth: 260, fontSize: 11.5, wordBreak: "break-word" }}>
                        {log.changePayload}
                      </td>
                      <td className="mono text-primary-blue" style={{ whiteSpace: "nowrap", fontSize: 11.5 }} title={`Prev: ${log.prevSm3Hash}\nCurr: ${log.currSm3Hash}`}>
                        {log.currSm3Hash.slice(0, 12)}...
                      </td>
                      <td className="mono text-secondary" style={{ whiteSpace: "nowrap", fontSize: 11.5 }}>{log.createdAt}</td>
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
}
