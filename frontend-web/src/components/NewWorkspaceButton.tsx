import { useState } from "react";
import { usePlatform } from "../context/PlatformContext";
import { IconClose } from "./Icons";

export function NewWorkspaceButton() {
  const { createWorkspace, notify, session, canEdit } = usePlatform();
  const [newDbOpen, setNewDbOpen] = useState(false);
  const [newDbName, setNewDbName] = useState("");
  const [newDbOwner, setNewDbOwner] = useState(session.user.displayName);
  const [newDbDesc, setNewDbDesc] = useState("");
  const [creatingDb, setCreatingDb] = useState(false);

  const handleCreateNewDb = async () => {
    if (!newDbName.trim()) {
      notify("请输入医生个人科研数据库名称", "warning");
      return;
    }
    setCreatingDb(true);
    try {
      await createWorkspace({
        hospitalName: newDbName.trim(),
        ownerName: newDbOwner.trim() || session.user.displayName,
        description: newDbDesc.trim() || "医生本地上传多模态专病科研数据库",
        withSampleCases: false,
      });
      setNewDbOpen(false);
      setNewDbName("");
      setNewDbDesc("");
    } catch (err) {
      notify(err instanceof Error ? err.message : "新建科研库失败", "danger");
    } finally {
      setCreatingDb(false);
    }
  };

  if (!canEdit) return null;
  return <>
    <button type="button" className="btn" onClick={() => setNewDbOpen(true)}>新建个人科研库</button>
      {/* 新建医生个人科研数据库弹窗 */}
      {newDbOpen && (
        <div className="modal-backdrop" onClick={() => !creatingDb && setNewDbOpen(false)}>
          <div className="modal-box" role="dialog" aria-label="新建科研库" aria-modal="true" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h3 className="modal-title">新建医生个人科研数据库</h3>
              <button type="button" className="btn-icon" onClick={() => !creatingDb && setNewDbOpen(false)} aria-label="关闭">
                <IconClose />
              </button>
            </div>
            <div className="modal-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div className="field-group">
                <label className="field-label" htmlFor="new-research-name">科研数据库名称</label>
                <input
                  type="text"
                  id="new-research-name" placeholder="如：张医生_早期肺腺癌随访科研库"
                  value={newDbName}
                  onChange={(e) => setNewDbName(e.target.value)}
                />
              </div>
              <div className="field-group">
                <label className="field-label" htmlFor="new-research-owner">课题负责人 / 医师</label>
                <input id="new-research-owner" type="text" value={newDbOwner} onChange={(e) => setNewDbOwner(e.target.value)} />
              </div>
              <div className="field-group">
                <label className="field-label" htmlFor="new-research-desc">科研库说明</label>
                <textarea id="new-research-desc" rows={2} placeholder="记录专病方向、纳排范围与数据来源" value={newDbDesc} onChange={(e) => setNewDbDesc(e.target.value)} />
              </div>
              <p className="text-secondary">新建的是空白科研库。如需演练，请切换至示例库。</p>
            </div>
            <div className="modal-footer">
              <button type="button" className="btn" onClick={() => !creatingDb && setNewDbOpen(false)}>取消</button>
              <button type="button" className="btn btn-primary" disabled={creatingDb} onClick={handleCreateNewDb}>
                {creatingDb ? "创建中..." : "确认创建并切换"}
              </button>
            </div>
          </div>
        </div>
      )}
  </>;
}
