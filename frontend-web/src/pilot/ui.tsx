import React, { useEffect, useRef, useState } from "react";
import type { Domain, Role } from "./api";
export const roleNames: Record<Role, string> = {
  ADMIN: "管理员",
  OPERATOR: "数据操作员",
  REVIEWER: "审核员",
  VIEWER: "查询者",
};
export const fields: Record<Domain, Array<[string, string]>> = {
  VISIT: [
    ["patientId", "患者编号"],
    ["visitId", "就诊编号"],
    ["department", "科室"],
    ["visitDate", "就诊日期"],
  ],
  LAB: [
    ["patientId", "患者编号"],
    ["visitId", "就诊编号"],
    ["department", "科室"],
    ["visitDate", "就诊日期"],
    ["testName", "检验项目"],
    ["value", "检验数值"],
    ["unit", "单位"],
    ["testDate", "检验日期"],
  ],
};
export const exportFields: Array<[string, string]> = [
  ["patientKey", "脱敏患者编号"],
  ["visitKey", "脱敏就诊编号"],
  ["department", "科室"],
  ["visitDate", "就诊日期"],
  ["testName", "检验项目"],
  ["value", "检验数值"],
  ["unit", "单位"],
  ["testDate", "检验日期"],
];
export const domainName = (domain: Domain) =>
  domain === "LAB" ? "检验记录" : "就诊记录";
export const date = (value?: string) =>
  value
    ? new Intl.DateTimeFormat("zh-CN", {
        dateStyle: "short",
        timeStyle: "short",
      }).format(new Date(value))
    : "—";
export const short = (value: string) =>
  value.length > 18 ? `${value.slice(0, 8)}…${value.slice(-5)}` : value;
const statusLabels: Record<string, string> = {
  RECEIVED: "待处理",
  READY_REVIEW: "待发布审核",
  PUBLISHED: "已发布",
  REJECTED: "已驳回",
  REVOKED: "已撤销",
  FAILED: "处理失败",
  PENDING_FIRST: "待第一人审核",
  PENDING_SECOND: "待第二人审核",
  APPROVED: "审核已通过",
  EXPIRED: "已过期",
  VALID: "有效",
  BLOCKED: "待处理问题",
  EXCLUDED: "已隔离",
};
export function Status({ value }: { value: string }) {
  return (
    <span className={`p-status p-status-${value.toLowerCase()}`}>
      {statusLabels[value] || value}
    </span>
  );
}
export function Empty({
  title,
  children,
}: {
  title: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="p-empty">
      <span className="p-empty-mark" aria-hidden="true">
        ＋
      </span>
      <strong>{title}</strong>
      {children && <p>{children}</p>}
    </div>
  );
}
export function Loading({
  children = "正在读取最新数据…",
}: {
  children?: React.ReactNode;
}) {
  return (
    <div className="p-loading" role="status">
      <span className="p-spinner" />
      {children}
    </div>
  );
}
export function Notice({
  tone = "info",
  children,
}: {
  tone?: "info" | "error" | "success";
  children: React.ReactNode;
}) {
  return (
    <div
      className={`p-notice p-notice-${tone}`}
      role={tone === "error" ? "alert" : "status"}
    >
      {children}
    </div>
  );
}
export function Panel({
  title,
  subtitle,
  action,
  children,
}: {
  title: string;
  subtitle?: string;
  action?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section className="p-panel">
      <header className="p-panel-head">
        <div>
          <h2>{title}</h2>
          {subtitle && <p>{subtitle}</p>}
        </div>
        {action}
      </header>
      {children}
    </section>
  );
}
export function Confirm({
  title,
  description,
  actionLabel = "确认",
  reasonLabel = "请填写原因",
  requireReason = true,
  onConfirm,
  onClose,
  busy = false,
  error,
}: {
  title: string;
  description: string;
  actionLabel?: string;
  reasonLabel?: string;
  requireReason?: boolean;
  onConfirm: (reason: string) => void;
  onClose: () => void;
  busy?: boolean;
  error?: string;
}) {
  const [reason, setReason] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    dialog.current?.showModal();
    return () => dialog.current?.close();
  }, []);
  return (
    <dialog
      className="p-dialog"
      ref={dialog}
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) onClose();
      }}
      aria-labelledby="confirm-title"
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          onConfirm(reason);
        }}
      >
        <h2 id="confirm-title">{title}</h2>
        <p>{description}</p>
        {requireReason && (
          <label>
            {reasonLabel}
            <textarea
              required
              minLength={2}
              maxLength={500}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              disabled={busy}
              autoFocus
            />
          </label>
        )}
        {error && <Notice tone="error">{error}</Notice>}
        <div className="p-actions">
          <button
            className="p-button"
            type="button"
            onClick={onClose}
            disabled={busy}
          >
            取消
          </button>
          <button className="p-button p-primary" disabled={busy}>
            {busy ? "正在提交…" : actionLabel}
          </button>
        </div>
      </form>
    </dialog>
  );
}
