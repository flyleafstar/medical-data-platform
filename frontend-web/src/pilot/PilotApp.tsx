import React, { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, errorMessage, get, post, setSessionToken } from "./api";
import type { Domain, Session } from "./api";
import { Loading, Notice, roleNames } from "./ui";
import { Batches } from "./Batches";
import { Records } from "./Records";
import { Exports } from "./Exports";
import { Users, Audits } from "./Administration";
import "./pilot.css";

const ResearchApp = lazy(() => import("../ResearchApp"));

// 仅通知其他标签页重新校验会话，避免同一浏览器切换账号后仍显示旧数据。
const sessionChange = "lingshu-account-changed";
function notifySessionChange() {
  try { localStorage.setItem(sessionChange, Date.now().toString()); }
  catch { /* 浏览器可能禁用站点存储，服务端仍会校验每个请求。 */ }
}

type Tab = "batches" | "records" | "exports" | "users" | "audit";
const tabs: Array<{ id: Tab; title: string; caption: string; mark: string }> = [
  { id: "batches", title: "数据批次", caption: "接入、处理与发布", mark: "01" },
  { id: "records", title: "数据查询", caption: "查看已发布记录", mark: "02" },
  { id: "exports", title: "受控导出", caption: "申请、复核与下载", mark: "03" },
  { id: "users", title: "账号管理", caption: "分配工作职责", mark: "04" },
  { id: "audit", title: "操作记录", caption: "追溯每一次变更", mark: "05" },
];

function AccessForm({
  setup,
  overview,
  onSession,
}: {
  setup: boolean;
  overview: boolean;
  onSession: (session: Session) => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const session = await post<Session>(
        setup ? "/setup" : "/auth/login",
        setup ? { username, password, displayName } : { username, password },
      );
      setPassword("");
      notifySessionChange();
      onSession(session);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="p-access">
      <div className="p-access-intro">
        <a className="p-brand" href="/">
          <span className="p-brand-symbol">灵</span>
          <span>
            灵枢<span className="p-brand-sub">院内数据工作台</span>
          </span>
        </a>
        <div className="p-access-story">
          <span className="p-eyebrow">让每一批数据都有来处</span>
          <h1>
            从院内记录，
            <br />
            到一份科研数据集。
          </h1>
          <p>
            导入有记录，发布有复核，导出有边界。
            <br />
            把日常数据工作放在一条清晰的流程里。
          </p>
          <ol>
            <li>
              <span>1</span>导入与检查
            </li>
            <li>
              <span>2</span>独立审核发布
            </li>
            <li>
              <span>3</span>双人批准导出
            </li>
          </ol>
        </div>
        <small>院内数据治理 · 多模态科研库</small>
      </div>
      <div className="p-access-main">
        <form onSubmit={submit} className="p-access-form">
          <span className="p-eyebrow">{setup ? "首次使用" : "欢迎回来"}</span>
          <h2>{setup ? "建立管理账号" : "登录工作台"}</h2>
          <p>
            {setup
              ? "创建本院的第一个账号。完成后，请添加操作员及两名独立审核员。"
              : overview ? "登录后进入数据总览。选择项目或科研库，点击统计数字即可查看明细。" : "使用管理员分配的账号，继续你的数据工作。"}
          </p>
          {error && <Notice tone="error">{error}</Notice>}
          <label>
            账号
            <input
              required
              autoComplete="username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              disabled={busy}
              maxLength={64}
              autoFocus
            />
          </label>
          {setup && (
            <label>
              姓名或工作称呼
              <input
                required
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
                disabled={busy}
                maxLength={80}
                autoComplete="name"
              />
            </label>
          )}
          <label>
            密码
            <input
              type="password"
              required
              minLength={setup ? 12 : 1}
              autoComplete={setup ? "new-password" : "current-password"}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              disabled={busy}
            />
            {setup && (
              <small>
                至少 12 位，包含字母和数字；请勿使用患者信息作为密码。
              </small>
            )}
          </label>
          <button className="p-button p-primary p-full" disabled={busy}>
            {busy ? "正在验证…" : setup ? "创建账号并进入" : "登录"}
          </button>
          <p className="p-access-note">
            {setup
              ? "没有预设密码，账号信息由你自行设置。"
              : "登录信息仅在当前会话中使用。账号被停用或会话到期时需要重新登录。"}
          </p>
        </form>
        <p className="p-prototype-link">登录后查看已授权的数据、项目和待办。</p>
      </div>
    </div>
  );
}

export function PilotApp() {
  const [session, setSession] = useState<Session | null>(null);
  const [setup, setSetup] = useState(false);
  const research = useRef(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [tab, setTab] = useState<Tab>("batches");
  const [loggingOut, setLoggingOut] = useState(false);
  const [exportPreset, setExportPreset] = useState<
    { batchId: string; domain: Domain } | undefined
  >();
  const acceptSession = useCallback((value: Session) => {
    if (research.current && location.pathname === "/" && new URLSearchParams(location.search).get("workspace") !== "pilot")
      history.replaceState(null, "", "/research/" + location.search);
    setSessionToken(value.csrfToken);
    setExportPreset(undefined);
    setSession(value);
    setSetup(false);
    setError("");
    setTab(value.user.role === "VIEWER" ? "records" : "batches");
  }, []);
  const bootstrap = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const status = await get<{ setupRequired: boolean; researchEnabled: boolean }>(
        "/setup/status",
      );
      research.current = status.researchEnabled;
      setSetup(status.setupRequired);
      if (!status.setupRequired) {
        try {
          acceptSession(await get<Session>("/auth/me"));
        } catch (e) {
          if (!(e instanceof ApiError && e.status === 401)) throw e;
        }
      }
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, [acceptSession]);
  useEffect(() => {
    void bootstrap();
  }, [bootstrap]);
  useEffect(() => {
    const expire = () => {
      setSession(null);
      setSessionToken("");
      setExportPreset(undefined);
      if (location.pathname !== "/") history.replaceState(null, "", "/");
      setError("会话已结束，请重新登录。尚未提交的操作不会自动继续。");
    };
    const revalidate = () => {
      setSessionToken("");
      setSession(null);
      setExportPreset(undefined);
      void bootstrap();
    };
    const onStorage = (e: StorageEvent) => { if (e.key === sessionChange) revalidate(); };
    const onShow = (e: PageTransitionEvent) => { if (e.persisted) revalidate(); };
    window.addEventListener("storage", onStorage);
    window.addEventListener("pageshow", onShow);
    window.addEventListener("pilot-session-expired", expire);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener("pageshow", onShow);
      window.removeEventListener("pilot-session-expired", expire);
    };
  }, [bootstrap]);
  async function logout() {
    setLoggingOut(true);
    try {
      await post("/auth/logout");
      notifySessionChange();
      setSession(null);
      setSessionToken("");
      setExportPreset(undefined);
      if (location.pathname !== "/") history.replaceState(null, "", "/");
      setError("");
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoggingOut(false);
    }
  }
  function startExport(batchId: string, domain: Domain) {
    setExportPreset({ batchId, domain });
    setTab("exports");
  }
  if (loading)
    return (
      <div className="pilot-root p-boot">
        <Loading>正在连接院内工作台…</Loading>
      </div>
    );
  if (!session)
    return (
      <div className="pilot-root">
        {error && (
          <div className="p-access-error">
            <Notice tone="error">
              {error}{" "}
              <button className="p-link" onClick={() => void bootstrap()}>
                重新检查连接
              </button>
            </Notice>
          </div>
        )}
        <AccessForm setup={setup} overview={research.current && !new URLSearchParams(location.search).has("workspace")} onSession={acceptSession} />
      </div>
    );
  if (/^\/research(?:\/|$)/.test(location.pathname)) {
    return (
      <Suspense fallback={<div className="pilot-root p-boot"><Loading>正在打开多模态科研库…</Loading></div>}>
        {error && <div className="research-error" role="alert">{error}</div>}
        <ResearchApp session={session} onLogout={logout} loggingOut={loggingOut} />
      </Suspense>
    );
  }
  const allowed = tabs
    .filter((item) => item.id !== "users" || session.user.role === "ADMIN")
    .filter(
      (item) =>
        item.id !== "audit" ||
        ["ADMIN", "REVIEWER"].includes(session.user.role),
    )
    .filter((item) => item.id !== "batches" || session.user.role !== "VIEWER");
  const active = tabs.find((item) => item.id === tab)!;
  return (
    <div className="pilot-root p-shell">
      <aside className="p-sidebar">
        <a className="p-brand" href="/">
          <span className="p-brand-symbol">灵</span>
          <span>
            灵枢<span className="p-brand-sub">院内数据工作台</span>
          </span>
        </a>
        <div className="p-workspace-label">
          <span className="p-live-dot" /> 本院工作空间
        </div>
        <nav aria-label="工作台导航">
          {allowed.map((item) => (
            <button
              key={item.id}
              className={`p-nav-item ${tab === item.id ? "is-active" : ""}`}
              aria-current={tab === item.id ? "page" : undefined}
              onClick={() => {
                setTab(item.id);
                if (item.id !== "exports") setExportPreset(undefined);
              }}
            >
              <span className="p-nav-mark">{item.mark}</span>
              <span>
                <strong>{item.title}</strong>
                <small>{item.caption}</small>
              </span>
              <span className="p-nav-arrow">›</span>
            </button>
          ))}
          {research.current && <a href="/research/" className="p-nav-item p-research-link">
            <span className="p-nav-mark">06</span>
            <span><strong>数据总览</strong><small>{session.user.role === "VIEWER" ? "检索与受控导出" : "数据治理与融合"}</small></span>
            <span className="p-nav-arrow">→</span>
          </a>}
        </nav>
        <div className="p-sidebar-bottom">
          <span>院内数据治理</span>
          <p>仅处理授权范围内的 CSV 数据。</p>
        </div>
      </aside>
      <div className="p-main">
        <header className="p-topbar">
          <span>
            院内数据管理 <span className="p-slash">/</span> {active.title}
          </span>
          <div className="p-user">
            <span>
              <strong>{session.user.displayName}</strong>
              <small>{roleNames[session.user.role]}</small>
            </span>
            <button
              className="p-button p-small"
              onClick={() => void logout()}
              disabled={loggingOut}
            >
              {loggingOut ? "退出中…" : "退出登录"}
            </button>
          </div>
        </header>
        <main className="p-content">
          <header className="p-page-heading">
            <div>
              <span className="p-eyebrow">{active.caption}</span>
              <h1>{active.title}</h1>
            </div>
            <span className="p-scope">就诊记录 / 检验记录</span>
          </header>
          {error && <Notice tone="error">{error}</Notice>}
          {tab === "batches" && (
            <Batches session={session} onExport={startExport} />
          )}{" "}
          {tab === "records" && <Records onExport={startExport} />}{" "}
          {tab === "exports" && (
            <Exports session={session} preset={exportPreset} />
          )}{" "}
          {tab === "users" && <Users session={session} />}{" "}
          {tab === "audit" && <Audits />}
        </main>
        <footer className="p-footer">
          数据处理与查询以当前授权为限 · 原始患者编号不会在标准记录中展示
        </footer>
      </div>
    </div>
  );
}
