import {
  appendDemoAudit,
  computeDemoSm3Hex,
  demoStore,
  formatNow,
} from "../mock/demoData";
import type {
  AnnotationEntitySpan,
  AnnotationRelationItem,
  AnnotationWorkspaceData,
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
  ImagePresegmentationResult,
  ImageRoiBBox,
  ImportBatchRecord,
  IngestionChannel,
  MappingTemplate,
  MultimodalEpisode,
  OrphanModalityRecord,
  PacsSeriesViewerMetadata,
  PlatformTaskRecord,
  PreannotationEngineRecord,
  QcIssueRecord,
  QcRule,
  ResearchDatasetDetail,
  ResearchDatasetRecord,
  RuntimeConnectionMode,
  SaveMappingTemplateRequest,
  SaveQcRuleRequest,
  Sm3AuditRecord,
  UploadIngestionMetadata,
  VaultApprovalActionRequest,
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

type ModeListener = (mode: RuntimeConnectionMode) => void;

interface LocalExtraStore {
  orphanRecords: OrphanModalityRecord[];
  datasets: ResearchDatasetRecord[];
  annotationSummary: AnnotationWorkspaceData["summary"];
}

const extraStore: LocalExtraStore = {
  orphanRecords: [],
  datasets: [],
  annotationSummary: {
    totalTasks: 0,
    approvedCount: 0,
    arbitratingCount: 0,
    avgIaaF1: 100,
    totalImageRois: 0,
  },
};

export class GovernanceApiClient {
  private runtimeMode: RuntimeConnectionMode = "OFFLINE_DEMO";
  private readonly modeListeners = new Set<ModeListener>();

  constructor(
    private readonly baseUrl = "/api/v1",
    private tenantId = "HOSP_FIRST_AFFILIATED"
  ) {}

  getBaseUrl(): string {
    return this.baseUrl;
  }

  getTenantId(): string {
    return this.tenantId;
  }

  setTenantId(tenantId: string): void {
    this.tenantId = tenantId;
  }

  getRuntimeMode(): RuntimeConnectionMode {
    return this.runtimeMode;
  }

  setRuntimeMode(mode: RuntimeConnectionMode): void {
    if (this.runtimeMode !== mode) {
      this.runtimeMode = mode;
      this.modeListeners.forEach((fn) => fn(mode));
    }
  }

  subscribeMode(listener: ModeListener): () => void {
    this.modeListeners.add(listener);
    return () => {
      this.modeListeners.delete(listener);
    };
  }

  private headers(includeJsonContentType = true): HeadersInit {
    const h: Record<string, string> = {
      "X-LingShu-Tenant": this.tenantId,
    };
    if (includeJsonContentType) {
      h["Content-Type"] = "application/json";
    }
    return h;
  }

  private okEnvelope<T>(data: T, message = "OK (离线演示模式)"): ApiEnvelope<T> {
    return {
      code: 200,
      message,
      data,
      sm3TraceId: computeDemoSm3Hex(`${Date.now()}|${Math.random()}`).slice(0, 24),
    };
  }

  private async requestOnlineOnly<T>(path: string, init: RequestInit): Promise<ApiEnvelope<T>> {
    const res = await fetch(`${this.baseUrl}${path}`, init);
    const contentType = res.headers.get("content-type") ?? "";
    if (!contentType.includes("application/json")) {
      throw new Error(`服务端返回非 JSON 响应 (HTTP ${res.status})`);
    }
    const parsed = (await res.json()) as ApiEnvelope<T>;
    if (!res.ok || (typeof parsed.code === "number" && parsed.code >= 400)) {
      throw new Error(parsed.message || `请求失败 (HTTP ${res.status})`);
    }
    return parsed;
  }

  private async requestWithFallback<T>(
    path: string,
    init: RequestInit,
    fallback: () => T
  ): Promise<ApiEnvelope<T>> {
    if (this.runtimeMode === "ONLINE") {
      try {
        return await this.requestOnlineOnly<T>(path, init);
      } catch (err) {
        // 业务校验错误直接抛给前端提示；网络断连才降级离线
        if (err instanceof Error && !err.message.includes("Failed to fetch") && !err.message.includes("非 JSON")) {
          throw err;
        }
        this.setRuntimeMode("OFFLINE_DEMO");
      }
    }
    return this.okEnvelope(fallback());
  }

  private hydrateFromBootstrap(payload: Record<string, unknown>): void {
    if (Array.isArray(payload.workspaces)) {
      demoStore.tenants = (payload.workspaces as Array<Record<string, unknown>>).map((w) => ({
        tenantId: String(w.tenantId ?? ""),
        tenantCode: String(w.tenantCode ?? "DR-DB"),
        hospitalName: String(w.hospitalName ?? ""),
        orgCode: String(w.tenantCode ?? "LOCAL-RES"),
        deployMode: (w.deployMode as WorkspaceTenant["deployMode"]) ?? "LOCAL_RESEARCH_DB",
        sm4KeyAlias: `sm4-local-${String(w.tenantCode ?? "key").toLowerCase()}`,
        licenseFingerprint: "LOCAL-SQLITE-RESEARCH-DB",
        expireAt: "长期有效",
        status: "ACTIVE",
        ownerName: String(w.ownerName ?? "临床科研医师"),
        description: String(w.description ?? ""),
        caseCount: Number(w.caseCount ?? 0),
        datasetCount: Number(w.datasetCount ?? 0),
      }));
    }
    if (Array.isArray(payload.connections)) {
      demoStore.connections = payload.connections as DatasourceConnection[];
    }
    if (Array.isArray(payload.importBatches)) {
      demoStore.importBatches = payload.importBatches as ImportBatchRecord[];
    }
    if (Array.isArray(payload.mappingTemplates)) {
      demoStore.mappingTemplates = payload.mappingTemplates as MappingTemplate[];
    }
    if (Array.isArray(payload.episodes)) {
      demoStore.episodes = payload.episodes as MultimodalEpisode[];
    }
    if (Array.isArray(payload.orphanRecords)) {
      extraStore.orphanRecords = payload.orphanRecords as OrphanModalityRecord[];
    }
    if (Array.isArray(payload.fusionPolicies)) {
      demoStore.fusionPolicies = payload.fusionPolicies as FusionWindowPolicy[];
    }
    if (Array.isArray(payload.qcRules)) {
      demoStore.qcRules = payload.qcRules as QcRule[];
    }
    if (Array.isArray(payload.qcIssues)) {
      demoStore.qcIssues = payload.qcIssues as QcIssueRecord[];
    }
    if (Array.isArray(payload.conceptMappings)) {
      demoStore.conceptMappings = payload.conceptMappings as ConceptMappingRecord[];
    }
    if (Array.isArray(payload.empiRecords)) {
      demoStore.empiRecords = payload.empiRecords as EmpiMasterRecord[];
    }
    if (Array.isArray(payload.dicomDeidRecords)) {
      demoStore.dicomDeidRecords = payload.dicomDeidRecords as DicomDeidRecord[];
    }
    if (Array.isArray(payload.vaultApprovals)) {
      demoStore.vaultApprovals = payload.vaultApprovals as VaultApprovalRecord[];
    }
    if (Array.isArray(payload.archiveRecords)) {
      demoStore.archiveLedger = payload.archiveRecords as ArchiveLedgerRecord[];
    }
    if (Array.isArray(payload.datasets)) {
      extraStore.datasets = payload.datasets as ResearchDatasetRecord[];
    }
    if (payload.annotationSummary && typeof payload.annotationSummary === "object") {
      extraStore.annotationSummary = payload.annotationSummary as AnnotationWorkspaceData["summary"];
    }
    if (Array.isArray(payload.auditLogs)) {
      demoStore.auditChain = (payload.auditLogs as Array<Record<string, unknown>>).map((a) => ({
        auditId: Number(a.auditId ?? 0),
        tenantId: String(a.tenantId ?? this.tenantId),
        moduleCode: String(a.moduleName ?? "SYSTEM"),
        actionName: String(a.actionCode ?? ""),
        targetKey: String(a.targetBizId ?? ""),
        operatorId: String(a.operatorName ?? "林主治医师"),
        changePayload: String(a.diffSummary ?? "{}"),
        prevSm3Hash: String(a.prevSm3Hash ?? ""),
        currSm3Hash: String(a.currSm3Hash ?? ""),
        createdAt: String(a.createdAt ?? ""),
      }));
    }
  }

  /** 启动或切换科研库时向后端拉取真实 SQLite 持久化状态 */
  async bootstrapFromBackend(tenantId?: string): Promise<{ online: boolean; message: string }> {
    if (tenantId) {
      this.tenantId = tenantId;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 3000);
    try {
      const res = await fetch(`${this.baseUrl}/bootstrap`, {
        method: "GET",
        headers: this.headers(false),
        signal: controller.signal,
      });
      const contentType = res.headers.get("content-type") ?? "";
      if (res.ok && contentType.includes("application/json")) {
        const parsed = (await res.json()) as ApiEnvelope<Record<string, unknown>>;
        if (parsed && parsed.code === 200 && parsed.data) {
          this.hydrateFromBootstrap(parsed.data);
          if (typeof parsed.data.tenantId === "string" && parsed.data.tenantId) {
            this.tenantId = parsed.data.tenantId;
          }
          this.setRuntimeMode("ONLINE");
          return { online: true, message: "已连接本地持久化科研库后端（在线模式）" };
        }
      }
      this.setRuntimeMode("OFFLINE_DEMO");
      return { online: false, message: "未检测到运行中的后端服务，当前运行于离线演示模式" };
    } catch {
      this.setRuntimeMode("OFFLINE_DEMO");
      return { online: false, message: "未检测到运行中的后端服务，当前运行于离线演示模式" };
    } finally {
      window.clearTimeout(timer);
    }
  }

  async probeBackendConnectivity(): Promise<{ online: boolean; message: string }> {
    return this.bootstrapFromBackend(this.tenantId);
  }

  /* ==================== 0. 医生个人科研数据库管理 ==================== */

  async createResearchWorkspace(payload: {
    hospitalName: string;
    ownerName: string;
    description: string;
    withSampleCases: boolean;
  }): Promise<ApiEnvelope<WorkspaceTenant>> {
    const res = await this.requestWithFallback<WorkspaceTenant>(
      "/workspaces",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(payload),
      },
      () => {
        const tid = `DOC_DB_${Date.now().toString(36).toUpperCase()}`;
        const ws: WorkspaceTenant = {
          tenantId: tid,
          tenantCode: `DR-${tid.slice(-4)}`,
          hospitalName: payload.hospitalName,
          orgCode: tid,
          deployMode: "LOCAL_RESEARCH_DB",
          sm4KeyAlias: "sm4-local-research",
          licenseFingerprint: "OFFLINE-DEMO",
          expireAt: "长期有效",
          status: "ACTIVE",
          ownerName: payload.ownerName,
          description: payload.description,
          caseCount: 0,
          datasetCount: 0,
        };
        demoStore.tenants.push(ws);
        return ws;
      }
    );
    if (this.runtimeMode === "ONLINE") {
      await this.bootstrapFromBackend(res.data.tenantId);
    }
    return res;
  }

  /* ==================== 1. 数据接入接口 ==================== */

  getSampleZipUrl(): string {
    return `${this.baseUrl}/ingestion/sample-zip`;
  }

  async previewCsvHeaders(
    headers: string[],
    sampleRows: Array<Record<string, string>>,
    domainHint?: string
  ): Promise<ApiEnvelope<HeaderPreviewResult>> {
    return this.requestWithFallback(
      "/ingestion/preview-headers",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ headers, sampleRows, domainHint }),
      },
      () => ({
        detectedDomain: domainHint || "HIS",
        domainConfidence: 0.85,
        mappings: headers.map((h) => ({
          sourceColumn: h,
          sampleValue: String(sampleRows[0]?.[h] ?? ""),
          targetField: "",
          autoMatched: false,
          confidence: 0.5,
          candidates: [],
        })),
        recommendedTemplate: {},
      })
    );
  }

  async triggerChannelSync(
    connId: string,
    channel: IngestionChannel
  ): Promise<ApiEnvelope<{ stagedCount: number }>> {
    const res = await this.requestWithFallback(
      "/ingestion/sync",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ connId, channel }),
      },
      () => {
        const stagedCount = 1;
        const conn = demoStore.connections.find((c) => c.connId === connId);
        if (conn) {
          conn.lastWatermarkVal = formatNow();
          conn.updatedAt = formatNow();
          conn.healthStatus = "ONLINE";
        }
        appendDemoAudit(this.tenantId, "INGESTION", "CHANNEL_INCREMENTAL_SYNC", connId, "林主治医师", { channel, stagedCount });
        return { stagedCount };
      }
    );
    if (this.runtimeMode === "ONLINE") {
      await this.bootstrapFromBackend();
    }
    return res;
  }

  async uploadIngestionPackage(
    files: File[],
    metadata: UploadIngestionMetadata & { customMapping?: Record<string, string> }
  ): Promise<ApiEnvelope<ImportBatchRecord>> {
    const formData = new FormData();
    files.forEach((file) => {
      formData.append("files", file, file.webkitRelativePath || file.name);
    });
    formData.append("metadata", JSON.stringify(metadata));

    const res = await this.requestWithFallback(
      "/ingestion/upload",
      {
        method: "POST",
        headers: this.headers(false),
        body: formData,
      },
      () => {
        const now = formatNow();
        const suffix = String(demoStore.importBatches.length + 1).padStart(3, "0");
        const batch: ImportBatchRecord = {
          batchId: `BATCH_${now.slice(0, 10).replace(/-/g, "")}_${suffix}`,
          packageName: metadata.packageName || (files[0]?.name ?? "未命名数据包.zip"),
          sourceDept: metadata.sourceDept || "医生个人科研队列",
          modalitiesIncluded: metadata.modalitiesIncluded.length > 0 ? metadata.modalitiesIncluded : ["HIS", "PACS"],
          fileCount: Math.max(files.length, metadata.files.length, 1),
          parsedRecordCnt: Math.max(files.length, metadata.files.length, 1),
          hasForeignApplyNo: metadata.hasForeignApplyNo,
          parseStatus: "STAGED",
          templateName: metadata.templateName || "默认标准字段映射",
          createdBy: "林主治医师",
          createdAt: now,
        };
        demoStore.importBatches.unshift(batch);
        return batch;
      }
    );
    if (this.runtimeMode === "ONLINE") {
      await this.bootstrapFromBackend();
    }
    return res;
  }

  async listMappingTemplates(): Promise<ApiEnvelope<MappingTemplate[]>> {
    return this.requestWithFallback(
      "/ingestion/mapping-templates",
      { method: "GET", headers: this.headers(false) },
      () => structuredClone(demoStore.mappingTemplates)
    );
  }

  async saveMappingTemplate(req: SaveMappingTemplateRequest): Promise<ApiEnvelope<MappingTemplate>> {
    const res = await this.requestWithFallback(
      "/ingestion/mapping-templates",
      { method: "POST", headers: this.headers(), body: JSON.stringify(req) },
      () => {
        const now = formatNow();
        const saved: MappingTemplate = {
          templateId: req.templateId || `TPL_${Date.now()}`,
          templateName: req.templateName,
          sourceDomain: req.sourceDomain,
          vendorTag: req.vendorTag,
          mappings: structuredClone(req.mappings),
          createdBy: "林主治医师",
          updatedAt: now,
        };
        demoStore.mappingTemplates.unshift(saved);
        return saved;
      }
    );
    if (this.runtimeMode === "ONLINE") {
      await this.bootstrapFromBackend();
    }
    return res;
  }

  /* ==================== 2. 隐私保护 / Vault / EMPI ==================== */

  async listVaultApprovals(): Promise<ApiEnvelope<VaultApprovalRecord[]>> {
    return this.requestWithFallback(
      "/vault/approvals",
      { method: "GET", headers: this.headers(false) },
      () => structuredClone(demoStore.vaultApprovals)
    );
  }

  async submitVaultApprovalAction(req: VaultApprovalActionRequest): Promise<ApiEnvelope<VaultApprovalRecord>> {
    const res = await this.requestWithFallback(
      "/vault/approvals",
      { method: "POST", headers: this.headers(), body: JSON.stringify(req) },
      () => {
        const now = formatNow();
        if (req.action === "CREATE") {
          const item: VaultApprovalRecord = {
            approvalId: `VLT_${Date.now()}`,
            personId: req.personId || "EMPI_UNKNOWN",
            purposeType: req.purposeType || "CRITICAL_CALLBACK",
            reason: req.reason || "临床随访复核",
            applicantId: req.operatorId || "林主治医师",
            applicantDept: req.applicantDept || "胸外科",
            approver1Id: "伦理委员会 · 李主任",
            approver1Decision: "PENDING",
            approver2Id: "信息安全科 · 王科长",
            approver2Decision: "PENDING",
            status: "PENDING_FIRST",
            sm3TicketHash: computeDemoSm3Hex(`${now}|${req.personId}`),
            createdAt: now,
            expiresAt: now,
            maskedTargetHint: `${req.personId} (待双审)`,
          };
          demoStore.vaultApprovals.unshift(item);
          return item;
        }
        const target = demoStore.vaultApprovals.find((v) => v.approvalId === req.approvalId);
        if (!target) throw new Error("未找到审批单");
        if (req.action === "APPROVE_FIRST") {
          target.approver1Decision = "APPROVED";
          target.status = "PENDING_SECOND";
        } else if (req.action === "APPROVE_SECOND") {
          target.approver2Decision = "APPROVED";
          target.status = "APPROVED";
        } else {
          target.status = "REJECTED";
        }
        return structuredClone(target);
      }
    );
    if (this.runtimeMode === "ONLINE") {
      await this.bootstrapFromBackend();
    }
    return res;
  }

  async previewDeidText(rawText: string, offsetDays = -97): Promise<ApiEnvelope<{ deid_text: string; redactions: Array<{ type: string; raw: string; masked: string }>; allowlist_protected: string[] }>> {
    return this.requestWithFallback(
      "/deid/preview",
      { method: "POST", headers: this.headers(), body: JSON.stringify({ rawText, offsetDays }) },
      () => ({ deid_text: rawText, redactions: [], allowlist_protected: [] })
    );
  }

  async reviewEmpiAsync(personId: string, reviewStatus: EmpiMasterRecord["reviewStatus"]): Promise<EmpiMasterRecord[]> {
    if (this.runtimeMode === "ONLINE") {
      await this.requestOnlineOnly(`/empi/${encodeURIComponent(personId)}/review`, {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ reviewStatus }),
      });
      await this.bootstrapFromBackend();
      return this.getEmpiSnapshot();
    }
    return this.updateEmpiReviewStatus(personId, reviewStatus);
  }

  /* ==================== 3. 质量校验规则与工单修复 ==================== */

  async listQcRules(): Promise<ApiEnvelope<QcRule[]>> {
    return this.requestWithFallback(
      "/qc/rules",
      { method: "GET", headers: this.headers(false) },
      () => structuredClone(demoStore.qcRules)
    );
  }

  async saveQcRule(req: SaveQcRuleRequest): Promise<ApiEnvelope<QcRule[]>> {
    const res = await this.requestWithFallback(
      "/qc/rules",
      { method: "POST", headers: this.headers(), body: JSON.stringify(req) },
      () => {
        const now = formatNow();
        const existing = demoStore.qcRules.find((r) => r.ruleCode === req.ruleCode);
        if (existing) {
          Object.assign(existing, req, { updatedAt: now });
        } else {
          demoStore.qcRules.unshift({ ...req, hitCount: 0, updatedAt: now });
        }
        return structuredClone(demoStore.qcRules);
      }
    );
    if (this.runtimeMode === "ONLINE") {
      await this.bootstrapFromBackend();
    }
    return res;
  }

  async resolveQcIssueAsync(
    issueId: string,
    nextStatus: "AUTO_CLEANED" | "MANUAL_FIXED" | "QUARANTINED"
  ): Promise<QcIssueRecord[]> {
    if (this.runtimeMode === "ONLINE") {
      await this.requestOnlineOnly(`/qc/issues/${encodeURIComponent(issueId)}/resolve`, {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ status: nextStatus, operator: "林主治医师" }),
      });
      await this.bootstrapFromBackend();
      return this.getQcIssuesSnapshot();
    }
    return this.resolveQcIssue(issueId, nextStatus);
  }

  /* ==================== 4. 术语标准映射 ==================== */

  async upsertConceptAsync(
    payload: Partial<ConceptMappingRecord>,
    mapId?: string
  ): Promise<ConceptMappingRecord[]> {
    if (this.runtimeMode === "ONLINE") {
      const path = mapId ? `/governance/concepts/${encodeURIComponent(mapId)}` : "/governance/concepts";
      await this.requestOnlineOnly(path, {
        method: mapId ? "PUT" : "POST",
        headers: this.headers(),
        body: JSON.stringify(payload),
      });
      await this.bootstrapFromBackend();
      return this.getConceptMappingsSnapshot();
    }
    if (mapId) {
      return this.updateConceptMapping(mapId, payload);
    }
    return this.addConceptMapping(payload as Omit<ConceptMappingRecord, "mapId" | "updatedAt" | "reviewedBy">);
  }

  /* ==================== 5. 多模态融合（时间窗策略 + 手动挂接/解绑孤儿记录） ==================== */

  async fusePatientEpisodes(windowPreDays = 14, windowPostDays = 7): Promise<ApiEnvelope<MultimodalEpisode[]>> {
    const res = await this.requestWithFallback(
      "/fusion/execute",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ windowPreDays, windowPostDays }),
      },
      () => structuredClone(demoStore.episodes)
    );
    if (this.runtimeMode === "ONLINE") {
      await this.bootstrapFromBackend();
      return { ...res, data: this.getEpisodesSnapshot() };
    }
    return res;
  }

  async saveFusionPolicy(policy: Partial<FusionWindowPolicy>): Promise<ApiEnvelope<FusionWindowPolicy[]>> {
    const res = await this.requestWithFallback(
      "/fusion/policies",
      { method: "POST", headers: this.headers(), body: JSON.stringify(policy) },
      () => {
        const idx = demoStore.fusionPolicies.findIndex((p) => p.policyId === policy.policyId);
        const item = {
          policyId: policy.policyId || `POL_${Date.now()}`,
          episodeType: policy.episodeType || "自定义融合策略",
          anchorEventDomain: policy.anchorEventDomain || "ADMISSION",
          lisWindowPreDays: policy.lisWindowPreDays ?? 14,
          lisWindowPostDays: policy.lisWindowPostDays ?? 7,
          pacsWindowPreDays: policy.pacsWindowPreDays ?? 30,
          pacsWindowPostDays: policy.pacsWindowPostDays ?? 7,
          pathologyPostDays: policy.pathologyPostDays ?? 30,
          priorityExactKey: policy.priorityExactKey ?? true,
          deptMatchHint: policy.deptMatchHint ?? "",
        } as FusionWindowPolicy;
        if (idx >= 0) demoStore.fusionPolicies[idx] = item;
        else demoStore.fusionPolicies.unshift(item);
        return structuredClone(demoStore.fusionPolicies);
      }
    );
    if (this.runtimeMode === "ONLINE") {
      await this.bootstrapFromBackend();
    }
    return res;
  }

  async manualFusionLink(
    episodeId: string,
    modality: "LIS" | "EMR" | "PACS",
    recordId: string,
    action: "LINK" | "UNLINK",
    note = ""
  ): Promise<ApiEnvelope<{ episodes: MultimodalEpisode[]; orphanRecords: OrphanModalityRecord[] }>> {
    const res = await this.requestWithFallback(
      "/fusion/links",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ episodeId, modality, recordId, action, note }),
      },
      () => ({
        episodes: structuredClone(demoStore.episodes),
        orphanRecords: structuredClone(extraStore.orphanRecords),
      })
    );
    if (this.runtimeMode === "ONLINE") {
      await this.bootstrapFromBackend();
    }
    return res;
  }

  /* ==================== 6. 临床多模态标注工作台（EMR 双盲 + PACS ROI） ==================== */

  async getAnnotationWorkspace(): Promise<ApiEnvelope<AnnotationWorkspaceData>> {
    return this.requestWithFallback(
      "/annotations/workspace",
      { method: "GET", headers: this.headers(false) },
      () => ({
        entitySchema: [
          { label: "疾病诊断", color: "#cb2634", bg: "#ffece8", stdVocab: "ICD-10-CN-2.0" },
          { label: "手术操作", color: "#008026", bg: "#e8ffea", stdVocab: "ICD-9-CM-3" },
          { label: "检验指标", color: "#7c3aed", bg: "#f5f3ff", stdVocab: "LOINC" },
          { label: "影像病灶特征", color: "#0e7490", bg: "#ecfeff", stdVocab: "RadLex" },
        ],
        assertionOptions: [
          { code: "AFFIRMED", label: "现病阳性" },
          { code: "NEGATED", label: "否认排除" },
          { code: "HISTORICAL", label: "既往史" },
          { code: "FAMILY_HISTORY", label: "家族史" },
        ],
        summary: extraStore.annotationSummary,
        tasks: [],
      })
    );
  }

  async updateAnnotationTask(
    taskId: string,
    payload: {
      role?: "A" | "B" | "FINAL";
      spans?: AnnotationEntitySpan[];
      relations?: AnnotationRelationItem[];
      phenotype?: Record<string, unknown>;
      stage?: string;
      arbitrateStrategy?: "ADOPT_A" | "ADOPT_B" | "MERGE_UNION";
      note?: string;
    }
  ): Promise<ApiEnvelope<AnnotationWorkspaceData>> {
    const res = await this.requestOnlineOnly<AnnotationWorkspaceData>(
      `/annotations/tasks/${encodeURIComponent(taskId)}`,
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(payload),
      }
    );
    await this.bootstrapFromBackend();
    return res;
  }

  async rerunAiPrelabel(taskId: string, engineCode = "QWEN3_VLLM"): Promise<ApiEnvelope<AnnotationWorkspaceData>> {
    const res = await this.requestOnlineOnly<AnnotationWorkspaceData>(
      `/annotations/tasks/${encodeURIComponent(taskId)}/ai-prelabel`,
      { method: "POST", headers: this.headers(), body: JSON.stringify({ engineCode }) }
    );
    await this.bootstrapFromBackend();
    return res;
  }

  async saveImageRoi(payload: {
    imageFeatureId?: string;
    episodeId: string;
    pacsId: string;
    sliceIndex: number;
    geometryType?: "BBOX" | "POLYGON" | "RULER";
    bbox: ImageRoiBBox;
    polygon?: number[][];
    rulerMm?: number | null;
    huMean?: number | null;
    findingTypeStd: string;
    anatomicSiteStd: string;
    lateralityStd: "LEFT" | "RIGHT" | "BILATERAL" | "UNPAIRED";
    maxDiameterMm?: number | null;
    solidRatioPct?: number | null;
    stenosisPct?: number | null;
    radsGrade?: string;
    extractorProvenance?: string;
    note?: string;
  }): Promise<ApiEnvelope<{ roiId: string; workspace: AnnotationWorkspaceData }>> {
    const res = await this.requestOnlineOnly<{ roiId: string; workspace: AnnotationWorkspaceData }>(
      "/annotations/rois",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(payload),
      }
    );
    await this.bootstrapFromBackend();
    return res;
  }

  async deleteImageRoi(roiId: string): Promise<ApiEnvelope<AnnotationWorkspaceData>> {
    const res = await this.requestOnlineOnly<AnnotationWorkspaceData>(
      `/annotations/rois/${encodeURIComponent(roiId)}`,
      { method: "DELETE", headers: this.headers(false) }
    );
    await this.bootstrapFromBackend();
    return res;
  }

  getSeriesDicomUrl(pacsId: string, sliceIndex: number): string {
    return `${this.baseUrl}/pacs/series/${encodeURIComponent(pacsId)}/dicom?slice=${sliceIndex}&tenantId=${encodeURIComponent(this.tenantId)}`;
  }

  async getPacsSeriesViewerMetadata(pacsId: string): Promise<ApiEnvelope<PacsSeriesViewerMetadata>> {
    return this.requestOnlineOnly<PacsSeriesViewerMetadata>(
      `/pacs/series/${encodeURIComponent(pacsId)}/metadata?tenantId=${encodeURIComponent(this.tenantId)}`,
      { method: "GET", headers: this.headers(false) }
    );
  }

  getPathologySlideImageUrl(slideId: string): string {
    return `${this.baseUrl}/pathology/slides/${encodeURIComponent(slideId)}/image?tenantId=${encodeURIComponent(this.tenantId)}`;
  }

  async runImagePresegmentation(payload: {
    engineCode: string;
    modality: "PACS" | "PATHOLOGY";
    pacsId?: string;
    slideId?: string;
    sliceIndex?: number;
    promptBBox?: ImageRoiBBox;
    promptPoint?: { x: number; y: number };
  }): Promise<ApiEnvelope<ImagePresegmentationResult>> {
    return this.requestOnlineOnly<ImagePresegmentationResult>("/preannotation/segment-image", {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify(payload),
    });
  }

  async savePathologyAnnotation(payload: {
    pathAnnoId?: string;
    episodeId: string;
    slideId: string;
    geometryType: "POLYGON" | "POINT";
    coordinates: number[][];
    cellClass: string;
    qupathColor: string;
    positivePct?: number | null;
    areaUm2?: number | null;
    provenance?: string;
    note?: string;
  }): Promise<ApiEnvelope<{ pathAnnoId: string; workspace: AnnotationWorkspaceData }>> {
    const res = await this.requestOnlineOnly<{ pathAnnoId: string; workspace: AnnotationWorkspaceData }>(
      "/annotations/pathology",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(payload),
      }
    );
    await this.bootstrapFromBackend();
    return res;
  }

  async deletePathologyAnnotation(pathAnnoId: string): Promise<ApiEnvelope<AnnotationWorkspaceData>> {
    const res = await this.requestOnlineOnly<AnnotationWorkspaceData>(
      `/annotations/pathology/${encodeURIComponent(pathAnnoId)}`,
      { method: "DELETE", headers: this.headers(false) }
    );
    await this.bootstrapFromBackend();
    return res;
  }

  async listPreannotationEngines(): Promise<ApiEnvelope<PreannotationEngineRecord[]>> {
    return this.requestOnlineOnly<PreannotationEngineRecord[]>("/preannotation/engines", {
      method: "GET",
      headers: this.headers(false),
    });
  }

  async updatePreannotationEngine(
    engineCode: string,
    payload: { endpointUrl?: string; modelName?: string; authToken?: string; enabled?: boolean; probeNow?: boolean }
  ): Promise<ApiEnvelope<PreannotationEngineRecord>> {
    return this.requestOnlineOnly<PreannotationEngineRecord>(
      `/preannotation/engines/${encodeURIComponent(engineCode)}`,
      {
        method: "PUT",
        headers: this.headers(),
        body: JSON.stringify(payload),
      }
    );
  }

  async probePreannotationEngine(engineCode: string): Promise<ApiEnvelope<PreannotationEngineRecord>> {
    return this.requestOnlineOnly<PreannotationEngineRecord>(
      `/preannotation/engines/${encodeURIComponent(engineCode)}/probe`,
      { method: "POST", headers: this.headers(), body: JSON.stringify({}) }
    );
  }

  getAnnotationInteropExportUrl(params: {
    taskId: string;
    format: "label_studio_json" | "label_studio_xml" | "doccano_jsonl" | "coco_json" | "dicom_sr_json" | "qupath_geojson";
    slideId?: string;
    pacsId?: string;
  }): string {
    const q = new URLSearchParams({
      taskId: params.taskId,
      format: params.format,
      tenantId: this.tenantId,
    });
    if (params.slideId) q.set("slideId", params.slideId);
    if (params.pacsId) q.set("pacsId", params.pacsId);
    return `${this.baseUrl}/annotations/interop/export?${q.toString()}`;
  }

  async importOpenAnnotationFormat(payload: {
    taskId: string;
    format: "qupath_geojson" | "label_studio_json" | "doccano_jsonl" | "coco_json";
    content: string;
    slideId?: string;
    pacsId?: string;
  }): Promise<ApiEnvelope<{ importedCount: number; format: string; workspace: AnnotationWorkspaceData }>> {
    const res = await this.requestOnlineOnly<{ importedCount: number; format: string; workspace: AnnotationWorkspaceData }>(
      "/annotations/interop/import",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(payload),
      }
    );
    await this.bootstrapFromBackend();
    return res;
  }

  /* ==================== 7. 黄金归档与撤回 ==================== */

  async commitArchive(req: ArchiveCommitRequest): Promise<ApiEnvelope<ArchiveLedgerRecord>> {
    if (this.runtimeMode === "ONLINE") {
      const res = await this.requestOnlineOnly<ArchiveLedgerRecord[]>("/archive/commit", {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ episodeIds: [req.episodeId], operator: req.operatorId || "林主治医师" }),
      });
      await this.bootstrapFromBackend();
      const first = res.data[0];
      if (!first) {
        throw new Error("该事件包存在未解决质控阻断或已归档");
      }
      return { ...res, data: first };
    }
    return this.requestWithFallback(
      "/archive/commit",
      { method: "POST", headers: this.headers(), body: JSON.stringify(req) },
      () => {
        const ep = demoStore.episodes.find((item) => item.episodeId === req.episodeId);
        if (!ep) throw new Error(`Episode not found: ${req.episodeId}`);
        const now = formatNow();
        const archiveNo = `ARC-${now.slice(0, 7).replace("-", "")}-${String(demoStore.archiveLedger.length + 1).padStart(4, "0")}`;
        const record: ArchiveLedgerRecord = {
          archiveNo,
          episodeId: ep.episodeId,
          personId: ep.personId,
          primaryIcd10Name: ep.primaryIcd10Name,
          modalitiesMask: ep.modalitiesBitmap.join("+"),
          gateDeidPass: true,
          gateQcPass: true,
          gateStdPass: true,
          gateFusionPass: true,
          sm3CertHash: computeDemoSm3Hex(`${archiveNo}|${ep.episodeId}`),
          status: "ARCHIVED",
          archivedAt: now,
          archivedBy: req.operatorId || "林主治医师",
        };
        ep.archiveNo = archiveNo;
        demoStore.archiveLedger.unshift(record);
        return record;
      }
    );
  }

  async revokeArchive(archiveNo: string, req: ArchiveRevokeRequest): Promise<ApiEnvelope<ArchiveLedgerRecord>> {
    const res = await this.requestWithFallback(
      `/archive/${encodeURIComponent(archiveNo)}/revoke`,
      { method: "POST", headers: this.headers(), body: JSON.stringify(req) },
      () => {
        const ledger = demoStore.archiveLedger.find((item) => item.archiveNo === archiveNo);
        if (!ledger) throw new Error(`Archive record not found: ${archiveNo}`);
        ledger.status = "REVOKED";
        ledger.revokeReason = req.reason;
        return structuredClone(ledger);
      }
    );
    if (this.runtimeMode === "ONLINE") {
      await this.bootstrapFromBackend();
    }
    return res;
  }

  /* ==================== 8. 版本化科研数据集保存与真文件导出 ==================== */

  async listDatasets(): Promise<ApiEnvelope<ResearchDatasetRecord[]>> {
    return this.requestWithFallback(
      "/datasets",
      { method: "GET", headers: this.headers(false) },
      () => structuredClone(extraStore.datasets)
    );
  }

  async createDataset(payload: {
    name: string;
    versionTag: string;
    description: string;
    episodeIds?: string[];
    filterCriteria?: Record<string, unknown>;
    splitConfig?: { trainRatio: number; valRatio: number; seed: number };
  }): Promise<ApiEnvelope<ResearchDatasetRecord>> {
    const res = await this.requestOnlineOnly<ResearchDatasetRecord>("/datasets", {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify(payload),
    });
    await this.bootstrapFromBackend();
    return res;
  }

  async getDatasetDetail(datasetId: string): Promise<ApiEnvelope<ResearchDatasetDetail>> {
    return this.requestOnlineOnly<ResearchDatasetDetail>(
      `/datasets/${encodeURIComponent(datasetId)}`,
      { method: "GET", headers: this.headers(false) }
    );
  }

  async deleteDataset(datasetId: string): Promise<ApiEnvelope<{ deleted: boolean; datasetId: string }>> {
    const res = await this.requestOnlineOnly<{ deleted: boolean; datasetId: string }>(
      `/datasets/${encodeURIComponent(datasetId)}`,
      { method: "DELETE", headers: this.headers(false) }
    );
    await this.bootstrapFromBackend();
    return res;
  }

  getDatasetExportUrl(datasetId: string, format: "jsonl" | "csv" | "zip"): string {
    return `${this.baseUrl}/datasets/${encodeURIComponent(datasetId)}/export?format=${format}&tenantId=${encodeURIComponent(this.tenantId)}`;
  }

  /* ==================== 9. 跨模态检索 & 审计 ==================== */

  async searchMultimodalCdr(req: CrossModalSearchRequest): Promise<ApiEnvelope<CrossModalSearchResponse>> {
    return this.requestWithFallback(
      "/cdr/multimodal-search",
      { method: "POST", headers: this.headers(), body: JSON.stringify(req) },
      () => ({
        total: demoStore.episodes.length,
        items: structuredClone(demoStore.episodes),
        latencyMs: 32,
        rerankModel: "Local Offline Fallback",
      })
    );
  }

  async verifyAuditChainOnline(): Promise<ApiEnvelope<{ valid: boolean; checkedCount: number; brokenAuditIds: number[] }>> {
    return this.requestWithFallback(
      "/audit/verify",
      { method: "GET", headers: this.headers(false) },
      () => ({ valid: true, checkedCount: demoStore.auditChain.length, brokenAuditIds: [] })
    );
  }

  async updateTenantConfigAsync(
    tenantId: string,
    patch: Partial<Pick<WorkspaceTenant, "hospitalName" | "deployMode" | "sm4KeyAlias" | "description">>
  ): Promise<WorkspaceTenant[]> {
    if (this.runtimeMode === "ONLINE") {
      await this.requestOnlineOnly(`/workspaces/${encodeURIComponent(tenantId)}`, {
        method: "PUT",
        headers: this.headers(),
        body: JSON.stringify(patch),
      });
      await this.bootstrapFromBackend();
      return this.getTenantsSnapshot();
    }
    return this.updateTenantConfig(tenantId, patch);
  }

  /* ==================== 本地缓存快照读取方法 ==================== */

  getConnectionsSnapshot(): DatasourceConnection[] {
    return structuredClone(demoStore.connections);
  }
  getImportBatchesSnapshot(): ImportBatchRecord[] {
    return structuredClone(demoStore.importBatches);
  }
  getEmpiSnapshot(): EmpiMasterRecord[] {
    return structuredClone(demoStore.empiRecords);
  }
  updateEmpiReviewStatus(personId: string, reviewStatus: EmpiMasterRecord["reviewStatus"], summaryNote?: string): EmpiMasterRecord[] {
    const rec = demoStore.empiRecords.find((r) => r.personId === personId);
    if (rec) {
      rec.reviewStatus = reviewStatus;
      rec.updatedAt = formatNow();
      if (summaryNote) rec.candidateSummary = summaryNote;
    }
    return this.getEmpiSnapshot();
  }
  getDicomDeidSnapshot(): DicomDeidRecord[] {
    return structuredClone(demoStore.dicomDeidRecords);
  }
  reverifyDicomDeid(recordId: string): DicomDeidRecord[] {
    const rec = demoStore.dicomDeidRecords.find((r) => r.recordId === recordId);
    if (rec) {
      rec.status = "VERIFIED";
      rec.checkedAt = formatNow();
    }
    return this.getDicomDeidSnapshot();
  }
  getQcIssuesSnapshot(): QcIssueRecord[] {
    return structuredClone(demoStore.qcIssues);
  }
  resolveQcIssue(issueId: string, nextStatus: "AUTO_CLEANED" | "MANUAL_FIXED" | "QUARANTINED"): QcIssueRecord[] {
    const issue = demoStore.qcIssues.find((i) => i.issueId === issueId);
    if (issue) {
      issue.status = nextStatus;
      issue.resolvedAt = formatNow();
    }
    return this.getQcIssuesSnapshot();
  }
  getConceptMappingsSnapshot(): ConceptMappingRecord[] {
    return structuredClone(demoStore.conceptMappings);
  }
  updateConceptMapping(
    mapId: string,
    patch: Partial<Pick<ConceptMappingRecord, "mapStatus" | "stdCode" | "stdName" | "stdVocabulary">>
  ): ConceptMappingRecord[] {
    const rec = demoStore.conceptMappings.find((m) => m.mapId === mapId);
    if (rec) Object.assign(rec, patch, { updatedAt: formatNow() });
    return this.getConceptMappingsSnapshot();
  }
  addConceptMapping(item: Omit<ConceptMappingRecord, "mapId" | "updatedAt" | "reviewedBy">): ConceptMappingRecord[] {
    demoStore.conceptMappings.unshift({ ...item, mapId: `MAP_${Date.now()}`, updatedAt: formatNow() });
    return this.getConceptMappingsSnapshot();
  }
  getFusionPoliciesSnapshot(): FusionWindowPolicy[] {
    return structuredClone(demoStore.fusionPolicies);
  }
  getEpisodesSnapshot(): MultimodalEpisode[] {
    return structuredClone(demoStore.episodes);
  }
  getOrphanRecordsSnapshot(): OrphanModalityRecord[] {
    return structuredClone(extraStore.orphanRecords);
  }
  getArchiveLedgerSnapshot(): ArchiveLedgerRecord[] {
    return structuredClone(demoStore.archiveLedger);
  }
  getDatasetsSnapshot(): ResearchDatasetRecord[] {
    return structuredClone(extraStore.datasets);
  }
  getAnnotationSummarySnapshot(): AnnotationWorkspaceData["summary"] {
    return structuredClone(extraStore.annotationSummary);
  }
  getTenantsSnapshot(): WorkspaceTenant[] {
    return structuredClone(demoStore.tenants);
  }
  updateTenantConfig(
    tenantId: string,
    patch: Partial<Pick<WorkspaceTenant, "hospitalName" | "deployMode" | "sm4KeyAlias">>
  ): WorkspaceTenant[] {
    const t = demoStore.tenants.find((item) => item.tenantId === tenantId);
    if (t) Object.assign(t, patch);
    return this.getTenantsSnapshot();
  }
  getPlatformTasksSnapshot(): PlatformTaskRecord[] {
    return structuredClone(demoStore.platformTasks);
  }
  getAuditChainSnapshot(): Sm3AuditRecord[] {
    return structuredClone(demoStore.auditChain);
  }
}

export const governanceClient = new GovernanceApiClient();
