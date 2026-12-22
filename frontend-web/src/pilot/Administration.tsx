import React, { useEffect, useState } from "react";
import { errorMessage, get, post } from "./api";
import type { Audit, Role, Session, User } from "./api";
import { Confirm, date, Empty, Loading, Notice, Panel, roleNames } from "./ui";

function UserForm({
  onDone,
  onCancel,
}: {
  onDone: () => void;
  onCancel: () => void;
}) {
  const [form, setForm] = useState({
    username: "",
    displayName: "",
    password: "",
    role: "OPERATOR" as Role,
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await post<User>("/users", form);
      setForm({ ...form, password: "" });
      onDone();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Panel
      title="添加同事账号"
      subtitle="每人使用独立账号，便于区分处理、审核和查询职责。"
    >
      <form className="p-form" onSubmit={submit}>
        {error && <Notice tone="error">{error}</Notice>}
        <div className="p-form-grid">
          <label>
            登录账号
            <input
              required
              autoComplete="off"
              maxLength={64}
              value={form.username}
              onChange={(e) => setForm({ ...form, username: e.target.value })}
              disabled={busy}
              autoFocus
            />
          </label>
          <label>
            姓名或工作称呼
            <input
              required
              maxLength={80}
              value={form.displayName}
              onChange={(e) =>
                setForm({ ...form, displayName: e.target.value })
              }
              disabled={busy}
            />
          </label>
          <label>
            密码
            <input
              type="password"
              required
              minLength={12}
              autoComplete="new-password"
              value={form.password}
              onChange={(e) => setForm({ ...form, password: e.target.value })}
              disabled={busy}
            />
            <small>至少 12 位，包含字母和数字。通过独立渠道交给本人。</small>
          </label>
          <label>
            工作角色
            <select
              value={form.role}
              onChange={(e) =>
                setForm({ ...form, role: e.target.value as Role })
              }
              disabled={busy}
            >
              {Object.entries(roleNames).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="p-role-help">
          {form.role === "ADMIN"
            ? "管理员可管理账号和执行数据操作；仍受不能自审、双人导出审核的限制。"
            : form.role === "OPERATOR"
              ? "操作员可上传、配置字段、处理数据和隔离问题行，不能代替独立审核员发布。"
              : form.role === "REVIEWER"
                ? "审核员可发布他人上传的批次、审核导出申请，并查看操作记录。"
                : "查询者只查看已发布有效记录，并可申请导出。"}
        </div>
        <div className="p-actions p-end">
          <button
            className="p-button"
            type="button"
            disabled={busy}
            onClick={onCancel}
          >
            取消
          </button>
          <button className="p-button p-primary" disabled={busy}>
            {busy ? "正在创建…" : "创建账号"}
          </button>
        </div>
      </form>
    </Panel>
  );
}

export function Users({ session }: { session: Session }) {
  const [users, setUsers] = useState<User[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [create, setCreate] = useState(false);
  const [target, setTarget] = useState<User | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    get<User[]>("/users", controller.signal)
      .then(setUsers)
      .catch((e) => {
        if (!controller.signal.aborted) setError(errorMessage(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [refresh]);
  async function disable() {
    if (!target) return;
    setBusy(true);
    setActionError("");
    try {
      await post(`/users/${target.id}/disable`);
      setTarget(null);
      setMessage("账号已停用，后续访问会被拒绝，历史操作记录仍保留。");
      setRefresh((x) => x + 1);
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setBusy(false);
    }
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
        <UserForm
          onCancel={() => setCreate(false)}
          onDone={() => {
            setCreate(false);
            setMessage("账号创建成功，请将登录信息安全交给本人。");
            setRefresh((x) => x + 1);
          }}
        />
      ) : (
        <div className="p-intro-strip">
          <div>
            <strong>让每个人，以自己的身份工作。</strong>
            <p>
              建议至少配置一名操作员和两名独立审核员，避免申请与审核职责混在一起。
            </p>
          </div>
          <button
            className="p-button p-primary"
            onClick={() => setCreate(true)}
          >
            ＋ 添加账号
          </button>
        </div>
      )}
      <Panel
        title="本院账号"
        subtitle="停用账号不会删除历史记录。当前账号不能停用自己。"
        action={
          <button
            className="p-button p-small"
            onClick={() => setRefresh((x) => x + 1)}
            disabled={loading}
          >
            刷新
          </button>
        }
      >
        {loading ? (
          <Loading />
        ) : users.length ? (
          <div className="p-table-scroll">
            <table className="p-table">
              <thead>
                <tr>
                  <th>姓名 / 账号</th>
                  <th>角色</th>
                  <th>状态</th>
                  <th>创建时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {users.map((user) => (
                  <tr key={user.id}>
                    <td>
                      <strong>{user.displayName}</strong>
                      <small>
                        {user.username}
                        {user.id === session.user.id ? " · 当前账号" : ""}
                      </small>
                    </td>
                    <td>{roleNames[user.role]}</td>
                    <td>
                      <span
                        className={`p-status ${user.enabled ? "p-status-valid" : "p-status-revoked"}`}
                      >
                        {user.enabled ? "可使用" : "已停用"}
                      </span>
                    </td>
                    <td>{date(user.createdAt)}</td>
                    <td>
                      {user.enabled && user.id !== session.user.id ? (
                        <button
                          className="p-link p-text-danger"
                          onClick={() => {
                            setTarget(user);
                            setActionError("");
                          }}
                        >
                          停用账号
                        </button>
                      ) : (
                        "—"
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="暂无账号记录" />
        )}
      </Panel>
      {target && (
        <Confirm
          title={`停用 ${target.displayName} 的账号`}
          description="该账号将无法继续访问工作台，历史审核与操作记录仍保留。请确认这位同事不再需要访问。"
          actionLabel="确认停用"
          requireReason={false}
          onClose={() => setTarget(null)}
          onConfirm={() => void disable()}
          busy={busy}
          error={actionError}
        />
      )}
    </>
  );
}

const actionNames: Record<string, string> = {
  SETUP: "建立管理员账号",
  LOGIN: "登录",
  LOGIN_FAILED: "登录失败",
  LOGOUT: "退出登录",
  USER_CREATE: "创建账号",
  USER_DISABLE: "停用账号",
  BATCH_UPLOAD: "接收数据批次",
  BATCH_PROCESS: "处理批次",
  BATCH_EXCLUDE: "隔离问题行",
  BATCH_REVIEW: "审核批次",
  BATCH_PUBLISH: "发布批次",
  BATCH_REVOKE: "撤销发布",
  TEMPLATE_SAVE: "保存字段模板",
  EXPORT_REQUEST: "申请导出",
  EXPORT_REVIEW: "审核导出",
  EXPORT_DOWNLOAD: "下载数据",
  EXPORT_REVOKE: "撤销导出",
};
export function Audits() {
  const [items, setItems] = useState<Audit[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [limit, setLimit] = useState(100);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    get<Audit[]>(`/audit?limit=${limit}`, controller.signal)
      .then(setItems)
      .catch((e) => {
        if (!controller.signal.aborted) setError(errorMessage(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [refresh, limit]);
  return (
    <>
      {error && <Notice tone="error">{error}</Notice>}
      <Notice>
        这里保留账号、数据处理、审核及下载操作的记录，不展示密码、会话令牌和原始患者值。
      </Notice>
      <Panel
        title="最近的操作"
        subtitle="用于复核谁在什么时候，对哪一批数据做了什么。"
        action={
          <div className="p-actions">
            <select
              aria-label="显示记录条数"
              value={limit}
              onChange={(e) => setLimit(Number(e.target.value))}
            >
              <option value={100}>最近 100 条</option>
              <option value={500}>最近 500 条</option>
            </select>
            <button
              className="p-button p-small"
              disabled={loading}
              onClick={() => setRefresh((x) => x + 1)}
            >
              刷新
            </button>
          </div>
        }
      >
        {loading ? (
          <Loading />
        ) : items.length ? (
          <div className="p-table-scroll">
            <table className="p-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>操作人</th>
                  <th>操作</th>
                  <th>对象</th>
                  <th>说明</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr key={item.id}>
                    <td>{date(item.createdAt)}</td>
                    <td>{item.actor}</td>
                    <td>{actionNames[item.action] || item.action}</td>
                    <td className="p-code">{item.target}</td>
                    <td className="p-audit-detail">
                      {typeof item.detail === "string"
                        ? item.detail
                        : JSON.stringify(item.detail)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title={error ? "暂时无法读取记录" : "还没有操作记录"}>
            {error
              ? "恢复服务连接后可重新读取。"
              : "完成数据操作后，相关记录会出现在这里。"}
          </Empty>
        )}
      </Panel>
    </>
  );
}
