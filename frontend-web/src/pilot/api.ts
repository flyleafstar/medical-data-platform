import type { components } from "./generated";
export type User = components["schemas"]["User"];
export type Session = components["schemas"]["Session"];
export type Batch = components["schemas"]["Batch"];
export type DataRecord = components["schemas"]["DataRecord"];
export type Issue = components["schemas"]["Issue"];
export type Template = components["schemas"]["Template"];
export type ExportRequest = components["schemas"]["ExportRequest"];
export type Audit = components["schemas"]["Audit"];
export type RecordPage = components["schemas"]["RecordPage"];
export type PublishedBatch = components["schemas"]["PublishedBatch"];
export type Role = User["role"];
export type Domain = Batch["domain"];

let csrfToken = "";
export function setSessionToken(token: string) {
  csrfToken = token;
}
export function getSessionToken() {
  return csrfToken;
}
export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}
const base = "/api/pilot/v1";
async function responseError(res: Response, notifyExpired = true) {
  let message = `请求未完成（${res.status}），请稍后重试。`;
  try {
    const body = await res.json();
    if (typeof body.message === "string") message = body.message;
  } catch {
    /* Keep readable HTTP error. */
  }
  if (res.status === 401 && notifyExpired)
    window.dispatchEvent(new Event("pilot-session-expired"));
  return new ApiError(message, res.status);
}
export async function request<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !(options.body instanceof FormData))
    headers.set("Content-Type", "application/json");
  if (options.method && options.method !== "GET" && csrfToken)
    headers.set("X-CSRF-Token", csrfToken);
  const controller = new AbortController();
  const cancel = () => controller.abort(options.signal?.reason);
  if (options.signal?.aborted) cancel();
  else options.signal?.addEventListener("abort", cancel, { once: true });
  const timer = setTimeout(
    () => controller.abort(new DOMException("请求等待超时", "TimeoutError")),
    30000,
  );
  let res: Response;
  try {
    res = await fetch(base + path, {
      ...options,
      headers,
      credentials: "same-origin",
      signal: controller.signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError")
      throw error;
    if (controller.signal.reason?.name === "TimeoutError") {
      throw new ApiError(
        "服务响应超时。请先刷新确认操作状态，再决定是否重试。",
        0,
      );
    }
    throw new ApiError(
      "暂时无法连接服务。请检查连接后重试，操作未被标记为成功。",
      0,
    );
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener("abort", cancel);
  }
  if (!res.ok)
    throw await responseError(res, !["/auth/me", "/auth/login"].includes(path));
  let body: { code: number; message?: string; data: T };
  try {
    body = await res.json();
  } catch {
    throw new ApiError("服务返回了无法识别的内容，请联系管理员。", 502);
  }
  if (
    !body ||
    typeof body !== "object" ||
    body.code !== 0 ||
    body.data === null ||
    body.data === undefined
  )
    throw new ApiError(
      body?.message || "服务未确认操作成功，请刷新后检查。",
      502,
    );
  return body.data;
}
export const get = <T>(path: string, signal?: AbortSignal) =>
  request<T>(path, { signal });
export const post = <T>(path: string, data: unknown = {}) =>
  request<T>(path, { method: "POST", body: JSON.stringify(data) });
export async function downloadExport(id: string): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`${base}/exports/${encodeURIComponent(id)}/download`, {
      credentials: "same-origin",
      headers: { "X-CSRF-Token": csrfToken },
    });
  } catch {
    throw new ApiError(
      "下载连接中断。请先刷新申请状态，确认剩余下载次数后重试。",
      0,
    );
  }
  if (!res.ok) throw await responseError(res);
  if (!res.headers.get("content-type")?.toLowerCase().includes("text/csv")) {
    throw new ApiError(
      "服务未返回 CSV 文件，下载未完成。请刷新申请状态后重试。",
      502,
    );
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `院内数据_${id.replace(/[^a-zA-Z0-9_-]/g, "")}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "操作未完成，请重试。";
}
