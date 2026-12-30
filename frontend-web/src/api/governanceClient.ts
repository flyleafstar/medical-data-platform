import type { RecordSummary } from "../types/records";
import { ApiError, getSessionToken } from "../pilot/api";
import type { Board } from "../projects/model";
import type {
  ArchiveCommitRequest,
  ArchiveLedgerRecord,
  ArchiveRevokeRequest,
  ConceptMappingRecord,
  CrossModalSearchRequest,
  CrossModalSearchResponse,
  DatasourceConnection,
  DicomDeidRecord,
  EmpiMasterRecord,
  FusionWindowPolicy,
  ImportBatchRecord,
  MappingTemplate,
  MultimodalEpisode,
  OrphanModalityRecord,
  PacsSeriesViewerMetadata,
  QcIssueRecord,
  QcRule,
  ResearchDatasetDetail,
  ResearchDatasetRecord,
  SaveMappingTemplateRequest,
  SaveQcRuleRequest,
  Sm3AuditRecord,
  UploadIngestionMetadata,
  VaultApprovalRecord,
  WorkspaceTenant,
} from "../types/cdm";

export interface ApiEnvelope<T> {
  code: number;
  message: string;
  data: T;
  sm3TraceId: string;
}

export interface HeaderPreviewResult {
  detectedDomain: string;
  domainConfidence: number;
  mappings: Array<{
    sourceColumn: string;
    sampleValue: string;
    targetField: string;
    autoMatched: boolean;
    confidence: number;
    candidates: Array<{
      targetField: string;
      displayName: string;
      domain: string;
      confidence: number;
      reasons: string[];
    }>;
  }>;
  recommendedTemplate: Record<string, string>;
}

export type ResearchRelease = {
  version: number;
  status: "DRAFT" | "PUBLISHED" | "REVOKED";
  canPublish: boolean;
  canRevoke: boolean;
  isSample: boolean;
  validRows: number;
  blockedRows: number;
  openBlockers: number;
  reviewerName?: string;
  comment?: string;
};

export type ResearchExport = {
  id: string;
  datasetId: string;
  datasetName: string;
  versionTag: string;
  version: number;
  format: "zip" | "csv" | "jsonl";
  purpose: string;
  requestedBy: string;
  requestedByName: string;
  status: "PENDING_FIRST" | "PENDING_SECOND" | "APPROVED" | "REJECTED" | "REVOKED" | "EXPIRED";
  firstReviewer?: string;
  secondReviewer?: string;
  reviewComments: string[];
  legacyFormat?: boolean;
  createdAt: string;
  expiresAt: string;
  maxDownloads: number;
  downloadCount: number;
  canReview: boolean;
  canDownload: boolean;
  canRevoke: boolean;
  fileHash?: string;
};

function emptyCache() {
  return {
    tenants: [] as WorkspaceTenant[],
    connections: [] as DatasourceConnection[],
    importBatches: [] as ImportBatchRecord[],
    mappingTemplates: [] as MappingTemplate[],
    targetFields: {} as Record<string,Record<string,string>>,
    episodes: [] as MultimodalEpisode[],
    orphanRecords: [] as OrphanModalityRecord[],
    fusionPolicies: [] as FusionWindowPolicy[],
    qcRules: [] as QcRule[],
    qcIssues: [] as QcIssueRecord[],
    conceptMappings: [] as ConceptMappingRecord[],
    empiRecords: [] as EmpiMasterRecord[],
    dicomDeidRecords: [] as DicomDeidRecord[],
    vaultApprovals: [] as VaultApprovalRecord[],
    archiveLedger: [] as ArchiveLedgerRecord[],
    datasets: [] as ResearchDatasetRecord[],
    auditChain: [] as Sm3AuditRecord[],
  };
}

export class GovernanceApiClient {
  private readonly baseUrl = "/api/research/v1";
  private cache = emptyCache();
  private tenantId = "";
  private qualityOnly = false;
  private lifetime = new AbortController();
  private revision = 0;

  getTenantId() {
    return this.tenantId;
  }

  reset(tenantId = "", qualityOnly = false) {
    this.qualityOnly = qualityOnly;
    this.lifetime.abort();
    this.lifetime = new AbortController();
    this.revision++;
    this.tenantId = tenantId;
    this.cache = emptyCache();
  }

  private headers(json = true): HeadersInit {
    const headers: Record<string, string> = {
      "X-LingShu-Tenant": this.tenantId,
      "X-CSRF-Token": getSessionToken(),
    };
    if (json) headers["Content-Type"] = "application/json";
    return headers;
  }

  private async fetchResponse(path: string, init: RequestInit): Promise<Response> {
    const signal = init.signal && AbortSignal.any ? AbortSignal.any([this.lifetime.signal, init.signal]) : this.lifetime.signal;
    let response: Response;
    try {
      response = await fetch(this.baseUrl + path, {
        ...init, credentials: "same-origin", cache: "no-store", signal,
      });
      signal.throwIfAborted();
    } catch (err) {
      if (signal.aborted) throw err;
      throw new ApiError("无法连接科研库。请检查服务并刷新，确认结果后再重试。", 0);
    }
    if (!response.ok) {
      if (response.status === 401) window.dispatchEvent(new Event("pilot-session-expired"));
      const body = await response.json().catch(() => null);
      signal.throwIfAborted();
      const lostSource = response.status === 409 && /来源批次|关联的单院批次/.test(body?.message || "");
      const lostPublication = response.status === 403 && init.method !== "DELETE" &&
        (path === "/cdr/multimodal-search" || path.startsWith("/records") || path.startsWith("/oncology/") || (path.startsWith("/datasets") && init.method === "GET"));
      const lostProject = response.status === 403 && /不是此项目成员|项目未获批/.test(body?.message || "");
      if (lostSource || lostPublication || lostProject) {
        this.reset();
        window.dispatchEvent(new CustomEvent("research-access-lost", { detail: body?.message }));
      }
      throw new ApiError(body?.message || `请求未完成（${response.status}），请刷新后重试。`, response.status);
    }
    return response;
  }

  private async requestOnlineOnly<T>(path: string, init: RequestInit): Promise<ApiEnvelope<T>> {
    const signal = this.lifetime.signal;
    const response = await this.fetchResponse(path, init);
    const body = await response.json().catch(() => null);
    signal.throwIfAborted();
    init.signal?.throwIfAborted();
    if (body?.code !== 200 || body.data == null) {
      throw new Error(body?.message || "科研库未确认结果，请刷新后检查。");
    }
    return body;
  }

  private applyBootstrap(data: Record<string,unknown>) {
    if (data.tenantId !== this.tenantId || !Array.isArray(data.workspaces)
      || !data.workspaces.some(w => w.tenantId === this.tenantId)) {
      throw new Error("无法确认当前科研库，请重新选择。");
    }
    this.cache = emptyCache();
    this.hydrateFromBootstrap(data);
  }

  // The four project views only need the directory, release and counts. Do not
  // transfer every clinical event and laboratory result to load a to-do list.
  async projectOverview(versionsOnly = false) {
    const revision = ++this.revision;
    const { data } = await this.requestOnlineOnly<Board & {tenantId:string; workspaces:WorkspaceTenant[];
      releaseDetails:ResearchRelease}>(versionsOnly ? "/projects?view=versions" : "/projects", {
      method: "GET", headers: this.headers(false),
    });
    if (revision !== this.revision) return;
    this.applyBootstrap({tenantId:data.tenantId, workspaces:data.workspaces});
    return data;
  }

  async catalog() {
    const revision = ++this.revision;
    const { data } = await this.requestOnlineOnly<{ releaseDetails: ResearchRelease; episodes?: RecordSummary[] }>(
      "/catalog", { method: "GET", headers: this.headers(false) });
    if (revision !== this.revision) return;
    this.applyBootstrap({ ...data, episodes: [] });
    return data;
  }

  async data<T>(path: "dashboard" | "intake/issues" | "intake/inspect" | "intake/propose" | "intake/review" |
    "pixels" | "pixels/start" | "pixels/frame" | "pixels/submit" | "pixels/review" | "pixels/revoke" | "records" | "records/episode" | "records/journey" | "records/reports" | "records/check" | "standards/catalog" | "standards/preview" |
    "standards/submit" | "standards/review" | "standards/template" | "standards/editions" | "standards/search" | "standards/report" | "standards/assist" | "standards/trial" |
    "standards/batch" | "standards/batch/view" | "standards/batch/next" | "ingestion/fields" | "standards/learning" | "standards/presets" |
    "fusion/associations" | "intake/manifest" | "intake/backlog" | "feeds" | "feeds/preview" | "feeds/run" | "feeds/reconcile" | "identity" | "identity/alerts" | "identity/preview" | "identity/submit" | "identity/review" |
    "snapshots/freeze" | "snapshots/compare" | "snapshots/evidence" | "qc/preview" | "qc/scan" | "qc/draft" | "qc/trial" | "qc/effects" | "qc/baseline" |
    "qc/builtin" | "qc/terms" | "qc/assist" | "qc/propose" | "qc/review", body?: object, signal?: AbortSignal) {
    return (await this.requestOnlineOnly<T>("/" + path, {
      signal, method: body ? "POST" : "GET", headers: this.headers(!!body), body: body && JSON.stringify(body),
    })).data;
  }

  async bootstrapFromBackend(notify = true) {
    const revision = ++this.revision;
    const { data } = await this.requestOnlineOnly<Record<string, unknown> & {releaseDetails?: ResearchRelease}>(this.qualityOnly ? "/qc/catalog?compact=1" : "/bootstrap?compact=1", {
      method: "GET", headers: this.headers(false),
    });
    if (revision !== this.revision) return;
    this.applyBootstrap(data);
    if (notify) window.dispatchEvent(new Event("research-refreshed"));
    return data.releaseDetails;
  }

  async projects<T>(action = "", body?: object, targetId?: string): Promise<T> {
    const headers = new Headers(this.headers(Boolean(body)));
    if (targetId) headers.set("X-Project-Target", targetId);
    return (await this.requestOnlineOnly<T>("/projects" + (action ? "/" + action : ""), {
      method: body ? "POST" : "GET", headers, body: body ? JSON.stringify(body) : undefined,
    })).data;
  }

  async batches<T>(action = "", body?: object, signal?:AbortSignal): Promise<T> {
    const lifetime = this.lifetime.signal;
    const path = "/batches" + (action ? "/" + action : "");
    const init = { signal, method: body ? "POST" : "GET", headers: this.headers(Boolean(body)),
      body: body ? JSON.stringify(body) : undefined };
    try {
      return (await this.requestOnlineOnly<T>(path, init)).data;
    } catch (e) {
      // Only the unaudited summary can be replayed. Detail reads append to the access log.
      if (action !== "evidence" || !body || "view" in body || lifetime.aborted || signal?.aborted ||
          !(e instanceof ApiError) || ![0, 502].includes(e.status)) throw e;
      return (await this.requestOnlineOnly<T>(path, init)).data;
    }
  }

  async oncology<T>(path: string, body?: object, method = body ? "POST" : "GET"): Promise<T> {
    return (await this.requestOnlineOnly<T>("/oncology/" + path, {
      method, headers: this.headers(Boolean(body)), body: body ? JSON.stringify(body) : undefined,
    })).data;
  }

  studyDicomUrl(series: string, frame: number): string {
    return `${this.baseUrl}/oncology/frames/${encodeURIComponent(series)}/${frame}.dcm?tenantId=${encodeURIComponent(this.tenantId)}`;
  }

  async oncologyFrame(series: string, frame: number, signal?: AbortSignal): Promise<Blob> {
    const r = await this.fetchResponse(`/oncology/frames/${encodeURIComponent(series)}/${frame}`, {
      method: "GET", headers: this.headers(false), signal,
    });
    if (r.headers.get("Content-Type") !== "image/png") throw new Error("预览格式异常");
    return r.blob();
  }

  async release() {
    return (await this.requestOnlineOnly<ResearchRelease>("/release", {
      method: "GET", headers: this.headers(false),
    })).data;
  }

  async updateRelease(action: "publish" | "revoke", version: number, comment: string) {
    return (await this.requestOnlineOnly<ResearchRelease>(`/release/${action}`, {
      method: "POST", headers: this.headers(), body: JSON.stringify({ version, comment }),
    })).data;
  }

  async versionRelease(action: "publish" | "revoke", datasetId:string, revision:number, comment:string) {
    return (await this.requestOnlineOnly(`/release/${action}`, {
      method: "POST", headers: this.headers(), body: JSON.stringify({datasetId,revision,comment}),
    })).data;
  }

  async exportRequests() {
    return (await this.requestOnlineOnly<ResearchExport[]>("/exports", {
      method: "GET", headers: this.headers(false),
    })).data;
  }

  async applyForExport(payload: Pick<ResearchExport, "datasetId" | "format" | "purpose" | "maxDownloads"> & { expiresInHours: number; revision?: number }) {
    await this.requestOnlineOnly<ResearchExport>("/exports", {
      method: "POST", headers: this.headers(), body: JSON.stringify(payload),
    });
  }

  async reviewExport(id: string, decision: "APPROVE" | "REJECT" | "REVOKE", comment: string) {
    const action = decision === "REVOKE" ? "revoke" : "review";
    const payload = decision === "REVOKE" ? { reason: comment } : { decision, comment };
    await this.requestOnlineOnly<ResearchExport>(`/exports/${encodeURIComponent(id)}/${action}`, {
      method: "POST", headers: this.headers(), body: JSON.stringify(payload),
    });
  }

  async download(request: ResearchExport) {
    const signal = this.lifetime.signal;
    const response = await this.fetchResponse(`/exports/${encodeURIComponent(request.id)}/download`, {
      method: "POST", headers: this.headers(), body: "{}",
    });
    const type = response.headers.get("Content-Type")?.split(";")[0].toLowerCase();
    const allowed = {
      zip: ["application/zip"],
      csv: ["text/csv"],
      jsonl: ["application/x-ndjson", "application/jsonl", "application/jsonlines"],
    };
    if (!type || !allowed[request.format].includes(type)) {
      throw new Error("下载内容格式异常，请刷新核对下载次数。");
    }
    const blob = await response.blob();
    signal.throwIfAborted();
    if (!blob.size) throw new Error("下载文件为空，请刷新核对下载次数。");
    saveBlob(blob, `科研数据_${request.id}.${request.format}`);
  }

  async samplePackage() {
    const res = await this.fetchResponse("/ingestion/sample-zip", {
      method: "GET", headers: this.headers(false),
    });
    if (!res.headers.get("Content-Type")?.includes("application/zip")) {
      throw new Error("示例包格式有误，请刷新重试。");
    }
    const blob = await res.blob();
    if (!blob.size) throw new Error("示例包为空，请刷新重试。");
    return new File([blob], "doctor_multimodal_sample.zip", { type: "application/zip" });
  }

  private hydrateFromBootstrap(payload: Record<string, unknown>): void {
    if (Array.isArray(payload.workspaces)) {
      this.cache.tenants = (payload.workspaces as Array<Record<string, unknown>>).map((w) => ({
        tenantId: String(w.tenantId ?? ""),
        tenantCode: String(w.tenantCode ?? ""),
        projectId: w.projectId ? String(w.projectId) : undefined,
        projectDuty: w.projectDuty ? String(w.projectDuty) : undefined,
        available: w.available === true,
        sourceUnavailable: w.sourceUnavailable === true,
        isSample: w.isSample === true,
        oncologyStudy: w.oncologyStudy === "msk" || w.oncologyStudy === "ispy" ? w.oncologyStudy : undefined,
        hospitalName: String(w.hospitalName ?? ""),
        orgCode: String(w.orgCode ?? ""),
        deployMode: (w.deployMode as WorkspaceTenant["deployMode"]) ?? "LOCAL_RESEARCH_DB",
        sm4KeyAlias: "",
        licenseFingerprint: "",
        expireAt: "",
        status: "ACTIVE",
        ownerName: String(w.ownerName ?? ""),
        description: String(w.description ?? ""),
        caseCount: Number(w.caseCount ?? 0),
        datasetCount: Number(w.datasetCount ?? 0),
        projectCount: Number(w.projectCount ?? 0),
        myTaskCount: Number(w.myTaskCount ?? 0),
        reviewCount: Number(w.reviewCount ?? 0),
        downloadCount: Number(w.downloadCount ?? 0),
        releaseStatus: String(w.releaseStatus ?? ""),
        releaseVersion: Number(w.releaseVersion ?? 0),
      }));
    }
    if (Array.isArray(payload.connections)) {
      this.cache.connections = payload.connections as DatasourceConnection[];
    }
    if (Array.isArray(payload.importBatches)) {
      this.cache.importBatches = payload.importBatches as ImportBatchRecord[];
    }
    if (payload.targetFields) this.cache.targetFields = payload.targetFields as typeof this.cache.targetFields;
    if (Array.isArray(payload.mappingTemplates)) {
      this.cache.mappingTemplates = payload.mappingTemplates as MappingTemplate[];
    }
    if (Array.isArray(payload.episodes)) {
      this.cache.episodes = payload.episodes as MultimodalEpisode[];
    }
    if (Array.isArray(payload.orphanRecords)) {
      this.cache.orphanRecords = payload.orphanRecords as OrphanModalityRecord[];
    }
    if (Array.isArray(payload.fusionPolicies)) {
      this.cache.fusionPolicies = payload.fusionPolicies as FusionWindowPolicy[];
    }
    if (Array.isArray(payload.qcRules)) {
      this.cache.qcRules = payload.qcRules as QcRule[];
    }
    if (Array.isArray(payload.qcIssues)) {
      this.cache.qcIssues = payload.qcIssues as QcIssueRecord[];
    }
    if (Array.isArray(payload.conceptMappings)) {
      this.cache.conceptMappings = payload.conceptMappings as ConceptMappingRecord[];
    }
    if (Array.isArray(payload.empiRecords)) {
      this.cache.empiRecords = payload.empiRecords as EmpiMasterRecord[];
    }
    if (Array.isArray(payload.dicomDeidRecords)) {
      this.cache.dicomDeidRecords = payload.dicomDeidRecords as DicomDeidRecord[];
    }
    if (Array.isArray(payload.vaultApprovals)) {
      this.cache.vaultApprovals = payload.vaultApprovals as VaultApprovalRecord[];
    }
    if (Array.isArray(payload.archiveRecords)) {
      this.cache.archiveLedger = payload.archiveRecords as ArchiveLedgerRecord[];
    }
    if (Array.isArray(payload.datasets)) {
      this.cache.datasets = payload.datasets as ResearchDatasetRecord[];
    }
    if (Array.isArray(payload.auditLogs)) {
      this.cache.auditChain = (payload.auditLogs as Array<Record<string, unknown>>).map((a) => ({
        auditId: Number(a.auditId ?? 0),
        tenantId: String(a.tenantId ?? this.tenantId),
        moduleCode: String(a.moduleName ?? "SYSTEM"),
        actionName: String(a.actionCode ?? ""),
        targetKey: String(a.targetBizId ?? ""),
        operatorId: String(a.operatorName ?? "未知账号"),
        changePayload: String(a.diffSummary ?? "{}"),
        prevSm3Hash: String(a.prevSm3Hash ?? ""),
        currSm3Hash: String(a.currSm3Hash ?? ""),
        createdAt: String(a.createdAt ?? ""),
      }));
    }
  }

  async createResearchWorkspace(payload: {
    hospitalName: string;
    ownerName: string;
    description: string;
    withSampleCases: boolean;
  }): Promise<ApiEnvelope<WorkspaceTenant>> {
    const res = await this.requestOnlineOnly<WorkspaceTenant>("/workspaces", {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(payload),
      });

    return res;
  }

  async previewCsvHeaders(
    headers: string[],
    domainHint?: string
  ): Promise<ApiEnvelope<HeaderPreviewResult>> {
    return this.requestOnlineOnly<HeaderPreviewResult>("/ingestion/preview-headers", {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ headers, domainHint }),
      });
  }

  async prepare<T>(files: File[], metadata: object): Promise<T> {
    const res = await this.requestOnlineOnly<T>("/ingestion/prepare", this.package(files, metadata));
    return res.data;
  }

  private package(files: File[], metadata: object): RequestInit {
    const data = new FormData();
    files.forEach(file => data.append("files", file, file.webkitRelativePath || file.name));
    data.append("metadata", JSON.stringify(metadata));
    return {method: "POST", headers: this.headers(false), body: data};
  }

  async uploadIngestionPackage(
    files: File[],
    metadata: Pick<UploadIngestionMetadata, "packageName" | "sourceDept"> & Partial<UploadIngestionMetadata> & { customMapping?: Record<string, string> },
    refresh = true
  ): Promise<ApiEnvelope<ImportBatchRecord>> {
    const res = await this.requestOnlineOnly<ImportBatchRecord>("/ingestion/upload", this.package(files, metadata));
    if (refresh) await this.bootstrapFromBackend();
    return res;
  }

  targetFields(domain: string) {
    return this.cache.targetFields[domain] ?? {};
  }

  async listMappingTemplates(): Promise<ApiEnvelope<MappingTemplate[]>> {
    return this.requestOnlineOnly<MappingTemplate[]>("/ingestion/mapping-templates", { method: "GET", headers: this.headers(false) });
  }

  async saveMappingTemplate(req: SaveMappingTemplateRequest): Promise<ApiEnvelope<MappingTemplate>> {
    const res = await this.requestOnlineOnly<MappingTemplate>("/ingestion/mapping-templates", { method: "POST", headers: this.headers(), body: JSON.stringify(req) });
    await this.bootstrapFromBackend();
    return res;
  }

  async listVaultApprovals(): Promise<ApiEnvelope<VaultApprovalRecord[]>> {
    return this.requestOnlineOnly<VaultApprovalRecord[]>("/vault/approvals", { method: "GET", headers: this.headers(false) });
  }

  async previewDeidText(rawText: string, offsetDays = -97): Promise<ApiEnvelope<{ deid_text: string; redactions: Array<{ type: string; raw: string; masked: string }>; allowlist_protected: string[] }>> {
    return this.requestOnlineOnly<{ deid_text: string; redactions: Array<{ type: string; raw: string; masked: string }>; allowlist_protected: string[] }>("/deid/preview", { method: "POST", headers: this.headers(), body: JSON.stringify({ rawText, offsetDays }) });
  }

  async reviewEmpiAsync(personId: string, reviewStatus: EmpiMasterRecord["reviewStatus"]): Promise<EmpiMasterRecord[]> {
    await this.requestOnlineOnly(`/empi/${encodeURIComponent(personId)}/review`, {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify({ reviewStatus }),
    });
    await this.bootstrapFromBackend();
    return this.getEmpiSnapshot();
  }

  getQcRulesSnapshot(): QcRule[] {
    return structuredClone(this.cache.qcRules);
  }

  async saveQcRule(req: SaveQcRuleRequest) {
    await this.requestOnlineOnly("/qc/rules", { method:"POST", headers:this.headers(), body:JSON.stringify(req) });
    await this.bootstrapFromBackend();
  }

  async resolveQcIssueAsync(
    issueId: string,
    nextStatus: QcIssueRecord["status"]
  ): Promise<QcIssueRecord[]> {
    await this.requestOnlineOnly(`/qc/issues/${encodeURIComponent(issueId)}/resolve`, {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify({ status: nextStatus }),
    });
    await this.bootstrapFromBackend();
    return this.getQcIssuesSnapshot();
  }

  async fusePatientEpisodes(): Promise<ApiEnvelope<MultimodalEpisode[]>> {
    const res = await this.requestOnlineOnly<MultimodalEpisode[]>("/fusion/execute", {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({}),
      });
    await this.bootstrapFromBackend();
    return { ...res, data: this.getEpisodesSnapshot() };
  }

  async saveFusionPolicy(policy: Partial<FusionWindowPolicy>): Promise<ApiEnvelope<FusionWindowPolicy[]>> {
    const res = await this.requestOnlineOnly<FusionWindowPolicy[]>("/fusion/policies", { method: "POST", headers: this.headers(), body: JSON.stringify(policy) });
    await this.bootstrapFromBackend();
    return res;
  }

  async manualFusionLink(
    episodeId: string,
    modality: "LIS" | "EMR" | "PACS",
    recordId: string,
    action: "LINK" | "UNLINK",
    note = ""
  ): Promise<ApiEnvelope<{ episodes: MultimodalEpisode[]; orphanRecords: OrphanModalityRecord[] }>> {
    const res = await this.requestOnlineOnly<{ episodes: MultimodalEpisode[]; orphanRecords: OrphanModalityRecord[] }>("/fusion/links", {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ episodeId, modality, recordId, action, note }),
      });
    await this.bootstrapFromBackend();
    return res;
  }

  async verifyOcr(payload:{episodeId:string;docId:string;text:string;revision:number;confirmed:boolean}) {
    await this.requestOnlineOnly("/qc/verify-ocr", {
      method:"POST",headers:this.headers(),body:JSON.stringify(payload),
    });
    await this.bootstrapFromBackend();
  }

  getSeriesDicomUrl(pacsId: string, sliceIndex: number): string {
    return `${this.baseUrl}/pacs/series/${encodeURIComponent(pacsId)}/preview?slice=${sliceIndex}&tenantId=${encodeURIComponent(this.tenantId)}`;
  }

  async getPacsSeriesViewerMetadata(pacsId: string): Promise<ApiEnvelope<PacsSeriesViewerMetadata>> {
    return this.requestOnlineOnly<PacsSeriesViewerMetadata>(
      `/pacs/series/${encodeURIComponent(pacsId)}/metadata?preview=1&tenantId=${encodeURIComponent(this.tenantId)}`,
      { method: "GET", headers: this.headers(false) }
    );
  }

  getDocumentPageUrl(docId: string, page: number): string {
    return `${this.baseUrl}/qc/documents/${encodeURIComponent(docId)}/pages/${page}?tenantId=${encodeURIComponent(this.tenantId)}`;
  }

  getPathologySlideImageUrl(slideId: string): string {
    return `${this.baseUrl}/pathology/slides/${encodeURIComponent(slideId)}/image?tenantId=${encodeURIComponent(this.tenantId)}`;
  }

  async commitArchive(req: ArchiveCommitRequest): Promise<ApiEnvelope<ArchiveLedgerRecord>> {
    const res = await this.requestOnlineOnly<ArchiveLedgerRecord[]>("/archive/commit", {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify({ episodeIds: [req.episodeId] }),
    });
    await this.bootstrapFromBackend();
    const first = res.data[0];
    if (!first) {
      throw new Error("该事件包存在未解决质控阻断或已归档");
    }
    return { ...res, data: first };
  }

  async revokeArchive(archiveNo: string, req: ArchiveRevokeRequest): Promise<ApiEnvelope<ArchiveLedgerRecord>> {
    const res = await this.requestOnlineOnly<ArchiveLedgerRecord>(`/archive/${encodeURIComponent(archiveNo)}/revoke`, { method: "POST", headers: this.headers(), body: JSON.stringify(req) });
    await this.bootstrapFromBackend();
    return res;
  }

  async listDatasets(): Promise<ApiEnvelope<ResearchDatasetRecord[]>> {
    return this.requestOnlineOnly<ResearchDatasetRecord[]>("/datasets", { method: "GET", headers: this.headers(false) });
  }

  async createDataset(payload: {
    expectedVersion?: number;
    name: string;
    versionTag: string;
    description: string;
    episodeIds?: string[];
    filterCriteria?: Record<string, unknown>;
    splitConfig?: { trainRatio: number; valRatio: number; seed: number };
  }): Promise<ApiEnvelope<ResearchDatasetRecord>> {
    return this.requestOnlineOnly<ResearchDatasetRecord>("/datasets", {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify(payload),
    });
  }

  async getDatasetDetail(datasetId: string): Promise<ApiEnvelope<ResearchDatasetDetail>> {
    return this.requestOnlineOnly<ResearchDatasetDetail>(
      `/datasets/${encodeURIComponent(datasetId)}`,
      { method: "GET", headers: this.headers(false) }
    );
  }

  async deleteDataset(datasetId: string): Promise<ApiEnvelope<{ deleted: boolean; datasetId: string }>> {
    return this.requestOnlineOnly<{ deleted: boolean; datasetId: string }>(
      `/datasets/${encodeURIComponent(datasetId)}`,
      { method: "DELETE", headers: this.headers(false) }
    );
  }

  async searchMultimodalCdr(req: CrossModalSearchRequest): Promise<ApiEnvelope<CrossModalSearchResponse>> {
    return this.requestOnlineOnly<CrossModalSearchResponse>("/cdr/multimodal-search", { method: "POST", headers: this.headers(), body: JSON.stringify(req) });
  }

  async verifyAuditChainOnline(): Promise<ApiEnvelope<{ valid: boolean; checkedCount: number; brokenAuditIds: number[] }>> {
    return this.requestOnlineOnly<{ valid: boolean; checkedCount: number; brokenAuditIds: number[] }>("/audit/verify", { method: "GET", headers: this.headers(false) });
  }

  async updateTenantConfigAsync(
    tenantId: string,
    patch: Partial<Pick<WorkspaceTenant, "hospitalName" | "deployMode" | "sm4KeyAlias" | "description">>
  ): Promise<WorkspaceTenant[]> {
    await this.requestOnlineOnly(`/workspaces/${encodeURIComponent(tenantId)}`, {
      method: "PUT",
      headers: this.headers(),
      body: JSON.stringify(patch),
    });
    await this.bootstrapFromBackend();
    return this.getTenantsSnapshot();
  }

  getConnectionsSnapshot(): DatasourceConnection[] {
    return structuredClone(this.cache.connections);
  }

  getImportBatchesSnapshot(): ImportBatchRecord[] {
    return structuredClone(this.cache.importBatches);
  }

  getEmpiSnapshot(): EmpiMasterRecord[] {
    return structuredClone(this.cache.empiRecords);
  }

  getDicomDeidSnapshot(): DicomDeidRecord[] {
    return structuredClone(this.cache.dicomDeidRecords);
  }

  getQcIssuesSnapshot(): QcIssueRecord[] {
    return structuredClone(this.cache.qcIssues);
  }

  getConceptMappingsSnapshot(): ConceptMappingRecord[] {
    return structuredClone(this.cache.conceptMappings);
  }

  getFusionPoliciesSnapshot(): FusionWindowPolicy[] {
    return structuredClone(this.cache.fusionPolicies);
  }

  getEpisodesSnapshot(): MultimodalEpisode[] {
    return structuredClone(this.cache.episodes);
  }

  getOrphanRecordsSnapshot(): OrphanModalityRecord[] {
    return structuredClone(this.cache.orphanRecords);
  }

  getArchiveLedgerSnapshot(): ArchiveLedgerRecord[] {
    return structuredClone(this.cache.archiveLedger);
  }

  getDatasetsSnapshot(): ResearchDatasetRecord[] {
    return structuredClone(this.cache.datasets);
  }

  getTenantsSnapshot(): WorkspaceTenant[] {
    return structuredClone(this.cache.tenants);
  }

  getAuditChainSnapshot(): Sm3AuditRecord[] {
    return structuredClone(this.cache.auditChain);
  }
}

export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const governanceClient = new GovernanceApiClient();
