import {
  appendDemoAudit,
  computeDemoSm3Hex,
  demoStore,
  formatNow,
} from "../mock/demoData";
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
  IngestionChannel,
  MappingTemplate,
  MultimodalEpisode,
  PlatformTaskRecord,
  QcIssueRecord,
  QcRule,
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

type ModeListener = (mode: RuntimeConnectionMode) => void;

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

  private async requestWithFallback<T>(
    path: string,
    init: RequestInit,
    fallback: () => T
  ): Promise<ApiEnvelope<T>> {
    if (this.runtimeMode === "ONLINE") {
      try {
        const res = await fetch(`${this.baseUrl}${path}`, init);
        const contentType = res.headers.get("content-type") ?? "";
        if (res.ok && contentType.includes("application/json")) {
          const parsed = (await res.json()) as ApiEnvelope<T>;
          if (parsed && typeof parsed.code === "number" && "data" in parsed) {
            return parsed;
          }
        }
        this.setRuntimeMode("OFFLINE_DEMO");
      } catch {
        this.setRuntimeMode("OFFLINE_DEMO");
      }
    }
    return this.okEnvelope(fallback());
  }

  async probeBackendConnectivity(): Promise<{ online: boolean; message: string }> {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 2500);
    try {
      const res = await fetch(`${this.baseUrl}/qc/rules`, {
        method: "GET",
        headers: this.headers(false),
        signal: controller.signal,
      });
      const contentType = res.headers.get("content-type") ?? "";
      if (res.ok && contentType.includes("application/json")) {
        this.setRuntimeMode("ONLINE");
        return { online: true, message: "后端 API 连通正常，已切换至在线模式" };
      }
      this.setRuntimeMode("OFFLINE_DEMO");
      return {
        online: false,
        message: `后端返回 HTTP ${res.status}（非生产 JSON 响应），当前保持离线演示模式`,
      };
    } catch {
      this.setRuntimeMode("OFFLINE_DEMO");
      return {
        online: false,
        message: "未检测到运行中的后端服务，当前运行于本地离线演示模式",
      };
    } finally {
      window.clearTimeout(timer);
    }
  }

  /* ==================== 1. 数据接入接口 ==================== */

  async triggerChannelSync(
    connId: string,
    channel: IngestionChannel
  ): Promise<ApiEnvelope<{ stagedCount: number }>> {
    return this.requestWithFallback(
      "/ingestion/sync",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ connId, channel }),
      },
      () => {
        const stagedCount = 120 + Math.floor(Math.random() * 260);
        const conn = demoStore.connections.find((c) => c.connId === connId);
        if (conn) {
          conn.lastWatermarkVal = formatNow();
          conn.updatedAt = formatNow();
          conn.healthStatus = "ONLINE";
        }
        appendDemoAudit(
          this.tenantId,
          "INGESTION",
          "CHANNEL_INCREMENTAL_SYNC",
          connId,
          "张工 (信息科)",
          { channel, stagedCount }
        );
        return { stagedCount };
      }
    );
  }

  async uploadIngestionPackage(
    files: File[],
    metadata: UploadIngestionMetadata
  ): Promise<ApiEnvelope<ImportBatchRecord>> {
    const formData = new FormData();
    files.forEach((file) => {
      formData.append("files", file, file.webkitRelativePath || file.name);
    });
    formData.append("metadata", JSON.stringify(metadata));

    return this.requestWithFallback(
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
          packageName: metadata.packageName || (files[0]?.name ?? "未命名多模态数据包.zip"),
          sourceDept: metadata.sourceDept || "临床多学科队列",
          modalitiesIncluded:
            metadata.modalitiesIncluded.length > 0
              ? metadata.modalitiesIncluded
              : ["HIS_CSV", "PACS_DICOM"],
          fileCount: Math.max(files.length, metadata.files.length, 1),
          parsedRecordCnt: Math.max(files.length, metadata.files.length, 1) * 48,
          hasForeignApplyNo: metadata.hasForeignApplyNo,
          parseStatus: "STAGED",
          templateName: metadata.templateName || "默认标准字段映射",
          createdBy: "张工 (信息科)",
          createdAt: now,
        };
        demoStore.importBatches.unshift(batch);
        appendDemoAudit(
          this.tenantId,
          "INGESTION",
          "OFFLINE_PACKAGE_UPLOAD",
          batch.batchId,
          "张工 (信息科)",
          {
            packageName: batch.packageName,
            fileCount: batch.fileCount,
            templateId: metadata.templateId ?? null,
          }
        );
        return batch;
      }
    );
  }

  async listMappingTemplates(): Promise<ApiEnvelope<MappingTemplate[]>> {
    return this.requestWithFallback(
      "/ingestion/mapping-templates",
      {
        method: "GET",
        headers: this.headers(false),
      },
      () => structuredClone(demoStore.mappingTemplates)
    );
  }

  async saveMappingTemplate(
    req: SaveMappingTemplateRequest
  ): Promise<ApiEnvelope<MappingTemplate>> {
    return this.requestWithFallback(
      "/ingestion/mapping-templates",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(req),
      },
      () => {
        const now = formatNow();
        const existingIdx = req.templateId
          ? demoStore.mappingTemplates.findIndex((t) => t.templateId === req.templateId)
          : -1;
        const tpl: MappingTemplate = {
          templateId:
            req.templateId || `TPL_${req.sourceDomain}_${String(Date.now()).slice(-4)}`,
          templateName: req.templateName,
          sourceDomain: req.sourceDomain,
          vendorTag: req.vendorTag || "CUSTOM_HOSP",
          mappings: structuredClone(req.mappings),
          createdBy: "张工",
          updatedAt: now,
        };
        if (existingIdx >= 0) {
          demoStore.mappingTemplates[existingIdx] = tpl;
        } else {
          demoStore.mappingTemplates.unshift(tpl);
        }
        appendDemoAudit(
          this.tenantId,
          "INGESTION",
          "MAPPING_TEMPLATE_SAVE",
          tpl.templateId,
          "张工 (信息科)",
          {
            templateName: tpl.templateName,
            mappedCount: tpl.mappings.filter((m) => Boolean(m.targetField)).length,
          }
        );
        return tpl;
      }
    );
  }

  /* ==================== 2. 隐私保护 / Vault 审批接口 ==================== */

  async listVaultApprovals(): Promise<ApiEnvelope<VaultApprovalRecord[]>> {
    return this.requestWithFallback(
      "/vault/approvals",
      {
        method: "GET",
        headers: this.headers(false),
      },
      () => structuredClone(demoStore.vaultApprovals)
    );
  }

  async submitVaultApprovalAction(
    req: VaultApprovalActionRequest
  ): Promise<ApiEnvelope<VaultApprovalRecord>> {
    return this.requestWithFallback(
      "/vault/approvals",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(req),
      },
      () => {
        const now = formatNow();
        if (req.action === "CREATE") {
          const id = `VLT_${now.slice(0, 10).replace(/-/g, "")}_${String(demoStore.vaultApprovals.length + 1).padStart(2, "0")}`;
          const personId = req.personId || "EMPI_8F3A91C201";
          const created: VaultApprovalRecord = {
            approvalId: id,
            personId,
            purposeType: req.purposeType || "CRITICAL_CALLBACK",
            reason: req.reason || "临床随访复核申请",
            applicantId: req.operatorId || "张工 (信息科)",
            applicantDept: req.applicantDept || "信息科",
            approver1Id: "周安全员 (信息科)",
            approver1Decision: "PENDING",
            approver2Id: "赵处长 (医务处)",
            approver2Decision: "PENDING",
            status: "PENDING_FIRST",
            sm3TicketHash: computeDemoSm3Hex(`${id}|${personId}|${now}`),
            createdAt: now,
            expiresAt: "24小时内有效",
            maskedTargetHint: "待双人审批后由院端前置机解密",
          };
          demoStore.vaultApprovals.unshift(created);
          appendDemoAudit(
            this.tenantId,
            "PRIVACY",
            "VAULT_APPROVAL_CREATE",
            id,
            created.applicantId,
            { personId, purposeType: created.purposeType }
          );
          return created;
        }

        const target = demoStore.vaultApprovals.find((a) => a.approvalId === req.approvalId);
        if (!target) {
          throw new Error(`Approval not found: ${req.approvalId}`);
        }
        if (req.action === "APPROVE_FIRST") {
          target.approver1Decision = "APPROVED";
          target.status = "PENDING_SECOND";
        } else if (req.action === "APPROVE_SECOND") {
          target.approver1Decision = "APPROVED";
          target.approver2Decision = "APPROVED";
          target.status = "APPROVED";
          target.maskedTargetHint = "已通过双人复核（院端前置机已签发 15 分钟只读凭证）";
        } else if (req.action === "REJECT") {
          if (target.status === "PENDING_FIRST") {
            target.approver1Decision = "REJECTED";
          } else {
            target.approver2Decision = "REJECTED";
          }
          target.status = "REJECTED";
          target.maskedTargetHint = "审批已驳回，Vault 映射保持密文锁定";
        }
        appendDemoAudit(
          this.tenantId,
          "PRIVACY",
          `VAULT_${req.action}`,
          target.approvalId,
          req.operatorId || "复核审批员",
          { personId: target.personId, status: target.status }
        );
        return structuredClone(target);
      }
    );
  }

  /* ==================== 3. 质量校验规则接口 ==================== */

  async listQcRules(): Promise<ApiEnvelope<QcRule[]>> {
    return this.requestWithFallback(
      "/qc/rules",
      {
        method: "GET",
        headers: this.headers(false),
      },
      () => structuredClone(demoStore.qcRules)
    );
  }

  async saveQcRule(req: SaveQcRuleRequest): Promise<ApiEnvelope<QcRule>> {
    return this.requestWithFallback(
      "/qc/rules",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(req),
      },
      () => {
        const now = formatNow();
        const existingIdx = demoStore.qcRules.findIndex((r) => r.ruleCode === req.ruleCode);
        const saved: QcRule = {
          ...req,
          hitCount: existingIdx >= 0 ? demoStore.qcRules[existingIdx].hitCount : 0,
          updatedAt: now,
        };
        if (existingIdx >= 0) {
          demoStore.qcRules[existingIdx] = saved;
        } else {
          demoStore.qcRules.unshift(saved);
        }
        appendDemoAudit(
          this.tenantId,
          "QUALITY",
          existingIdx >= 0 ? "QC_RULE_UPDATE" : "QC_RULE_CREATE",
          saved.ruleCode,
          "张工 (信息科)",
          { enabled: saved.enabled, severity: saved.severity, domain: saved.targetDomain }
        );
        return structuredClone(saved);
      }
    );
  }

  /* ==================== 5. 多模态时间窗融合接口 ==================== */

  async fusePatientEpisodes(
    windowPreDays = 14,
    windowPostDays = 7
  ): Promise<ApiEnvelope<MultimodalEpisode[]>> {
    return this.requestWithFallback(
      "/fusion/execute",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ windowPreDays, windowPostDays }),
      },
      () => {
        // 根据调整的时间窗微调时间窗对齐的置信度并在审计链记录
        const factor = Math.max(0.85, Math.min(1.0, 1 - Math.abs(windowPreDays - 14) * 0.005 - Math.abs(windowPostDays - 7) * 0.004));
        demoStore.episodes.forEach((ep) => {
          if (ep.alignmentMethod === "TEMPORAL_WINDOW") {
            ep.alignmentConfidence = Number((95.2 * factor).toFixed(1));
          }
        });
        appendDemoAudit(
          this.tenantId,
          "FUSION",
          "TEMPORAL_WINDOW_FUSION_EXECUTE",
          `WIN_${windowPreDays}D_${windowPostDays}D`,
          "张工 (信息科)",
          { windowPreDays, windowPostDays, episodeCount: demoStore.episodes.length }
        );
        return structuredClone(demoStore.episodes);
      }
    );
  }

  /* ==================== 6. 黄金归档与撤回接口 ==================== */

  async commitArchive(req: ArchiveCommitRequest): Promise<ApiEnvelope<ArchiveLedgerRecord>> {
    return this.requestWithFallback(
      "/archive/commit",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(req),
      },
      () => {
        const ep = demoStore.episodes.find((item) => item.episodeId === req.episodeId);
        if (!ep) {
          throw new Error(`Episode not found: ${req.episodeId}`);
        }
        if (ep.crossModalQcStatus === "CONFLICT_BLOCKED") {
          throw new Error("存在跨模态侧别冲突拦截，禁止归档");
        }
        const now = formatNow();
        const archiveNo = `ARC_${now.slice(0, 10).replace(/-/g, "")}_${String(demoStore.archiveLedger.length + 1).padStart(4, "0")}`;
        const certHash = computeDemoSm3Hex(`${archiveNo}|${ep.episodeId}|${now}`);
        const record: ArchiveLedgerRecord = {
          archiveNo,
          episodeId: ep.episodeId,
          personId: ep.personId,
          primaryIcd10Name: ep.primaryIcd10Name,
          modalitiesMask: ep.modalitiesBitmap.join("|"),
          gateDeidPass: true,
          gateQcPass: true,
          gateStdPass: true,
          gateFusionPass: true,
          sm3CertHash: certHash,
          status: "ARCHIVED",
          archivedAt: now,
          archivedBy: req.operatorId || "张工 (信息科)",
        };
        ep.archiveNo = archiveNo;
        ep.pipelineStage = "ARCHIVED";
        ep.lineageTrace = [
          ...(ep.lineageTrace ?? []),
          {
            stage: "ARCHIVED",
            timestamp: now,
            operator: record.archivedBy,
            detail: `四道质量门禁通过，签发归档号 ${archiveNo}`,
            sm3Digest: certHash.slice(0, 16),
          },
        ];
        demoStore.archiveLedger.unshift(record);
        appendDemoAudit(
          this.tenantId,
          "ARCHIVE",
          "ARCHIVE_COMMIT",
          archiveNo,
          record.archivedBy,
          { episodeId: ep.episodeId, sm3CertHash: certHash.slice(0, 16) }
        );
        return structuredClone(record);
      }
    );
  }

  async revokeArchive(
    archiveNo: string,
    req: ArchiveRevokeRequest
  ): Promise<ApiEnvelope<ArchiveLedgerRecord>> {
    return this.requestWithFallback(
      `/archive/${encodeURIComponent(archiveNo)}/revoke`,
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(req),
      },
      () => {
        const ledger = demoStore.archiveLedger.find((item) => item.archiveNo === archiveNo);
        if (!ledger) {
          throw new Error(`Archive record not found: ${archiveNo}`);
        }
        ledger.status = "REVOKED";
        ledger.revokeReason = req.reason;
        const ep = demoStore.episodes.find((item) => item.episodeId === ledger.episodeId);
        if (ep) {
          ep.archiveNo = undefined;
          ep.pipelineStage = "FUSED";
        }
        appendDemoAudit(
          this.tenantId,
          "ARCHIVE",
          "ARCHIVE_REVOKE",
          archiveNo,
          req.operatorId || "张工 (信息科)",
          { episodeId: ledger.episodeId, reason: req.reason }
        );
        return structuredClone(ledger);
      }
    );
  }

  /* ==================== 7. 跨模态 CDR 混合语义检索接口 ==================== */

  async searchMultimodalCdr(
    req: CrossModalSearchRequest
  ): Promise<ApiEnvelope<CrossModalSearchResponse>> {
    return this.requestWithFallback(
      "/cdr/multimodal-search",
      {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(req),
      },
      () => {
        const query = req.naturalLanguageQuery.trim().toLowerCase();
        const terms = query
          .split(/[\s,，、;；]+/)
          .map((s) => s.trim())
          .filter(Boolean);

        const filtered = demoStore.episodes
          .filter((ep) => {
            // 必含模态校验
            if (req.requireModalities.length > 0) {
              const ok = req.requireModalities.every((m) => ep.modalitiesBitmap.includes(m));
              if (!ok) return false;
            }
            // PACS 设备类型过滤
            if (req.pacsModality && req.pacsModality !== "ALL") {
              const hasModality = ep.pacsSeriesList.some(
                (s) => s.modalityCode === req.pacsModality
              );
              if (!hasModality) return false;
            }
            // 最大影像层厚过滤
            if (typeof req.maxSliceThicknessMm === "number" && !Number.isNaN(req.maxSliceThicknessMm)) {
              const hasThin = ep.pacsSeriesList.some(
                (s) =>
                  s.sliceThicknessMm !== null &&
                  s.sliceThicknessMm <= req.maxSliceThicknessMm!
              );
              if (!hasThin) return false;
            }
            // 最低 HbA1c 过滤
            if (typeof req.minHba1c === "number" && !Number.isNaN(req.minHba1c)) {
              if (ep.hba1cValue == null || ep.hba1cValue < req.minHba1c) return false;
            }
            // 科室过滤
            if (req.deptName && req.deptName !== "ALL" && ep.deptName !== req.deptName) {
              return false;
            }
            // ICD-10 前缀过滤
            if (req.icd10Prefix && req.icd10Prefix.trim()) {
              if (
                !ep.primaryIcd10Code
                  .toUpperCase()
                  .startsWith(req.icd10Prefix.trim().toUpperCase())
              ) {
                return false;
              }
            }
            // 自然语言 / 语义 / 关键词匹配
            if (terms.length > 0) {
              const positiveCorpus = [
                ep.episodeId,
                ep.personId,
                ep.primaryIcd10Code,
                ep.primaryIcd10Name,
                ep.primaryProcName ?? "",
                ep.deptName ?? "",
                ep.episodeCategory,
                ...ep.pacsSeriesList.map((s) => `${s.modalityCode} ${s.bodyPartStdName} ${s.stdProtocolName} ${s.rawSeriesDesc}`),
                ...(ep.imageFeatures ?? []).map((f) => `${f.findingTypeStd} ${f.anatomicSiteStd} ${f.radsGrade ?? ""}`),
                ...(ep.emrNotes ?? []).flatMap((n) => n.affirmativeConcepts),
                ...(ep.lisDetails ?? []).map((l) => `${l.localItemName} ${l.loincCode}`),
              ]
                .join(" ")
                .toLowerCase();

              const fullCorpus = req.excludeNegatedAndFamilyHistory
                ? positiveCorpus
                : `${positiveCorpus} ${(ep.emrNotes ?? []).map((n) => n.deidCleanText).join(" ").toLowerCase()}`;

              const hitCount = terms.filter((t) => fullCorpus.includes(t)).length;
              if (req.mode === "LEXICAL_ONLY") {
                return hitCount === terms.length;
              }
              return hitCount > 0;
            }
            return true;
          })
          .map((ep, idx) => {
            const copy = structuredClone(ep);
            if (req.mode === "HYBRID_QWEN3") {
              copy.matchScore = Number(Math.max(0.72, (ep.matchScore ?? 0.9) - idx * 0.015).toFixed(3));
            } else if (req.mode === "SEMANTIC_ONLY") {
              copy.matchScore = Number(Math.max(0.68, (ep.matchScore ?? 0.87) - idx * 0.02).toFixed(3));
            } else {
              copy.matchScore = 1.0;
            }
            return copy;
          });

        return {
          total: filtered.length,
          items: filtered,
          latencyMs: req.mode === "LEXICAL_ONLY" ? 34 : 118,
          rerankModel:
            req.mode === "LEXICAL_ONLY"
              ? "Doris Inverted Index (BM25)"
              : "Qwen3-Embedding-4B + Qwen3-Reranker-4B",
        };
      }
    );
  }

  /* ==================== 本地状态只读/协同查询方法（离线演示与页面联动） ==================== */

  getConnectionsSnapshot(): DatasourceConnection[] {
    return structuredClone(demoStore.connections);
  }

  getImportBatchesSnapshot(): ImportBatchRecord[] {
    return structuredClone(demoStore.importBatches);
  }

  getEmpiSnapshot(): EmpiMasterRecord[] {
    return structuredClone(demoStore.empiRecords);
  }

  updateEmpiReviewStatus(
    personId: string,
    reviewStatus: EmpiMasterRecord["reviewStatus"],
    summaryNote?: string
  ): EmpiMasterRecord[] {
    const rec = demoStore.empiRecords.find((r) => r.personId === personId);
    if (rec) {
      rec.reviewStatus = reviewStatus;
      rec.updatedAt = formatNow();
      if (summaryNote) rec.candidateSummary = summaryNote;
      appendDemoAudit(
        this.tenantId,
        "PRIVACY",
        "EMPI_GRAYZONE_REVIEW",
        personId,
        "张工 (信息科)",
        { reviewStatus }
      );
    }
    return this.getEmpiSnapshot();
  }

  getDicomDeidSnapshot(): DicomDeidRecord[] {
    return structuredClone(demoStore.dicomDeidRecords);
  }

  reverifyDicomDeid(recordId: string): DicomDeidRecord[] {
    const rec = demoStore.dicomDeidRecords.find((r) => r.recordId === recordId);
    if (rec) {
      rec.headerTagScrubbed = true;
      rec.pixelBurnInCleared = true;
      rec.uidRemapped = true;
      rec.status = "VERIFIED";
      rec.checkedAt = formatNow();
      appendDemoAudit(
        this.tenantId,
        "PRIVACY",
        "DICOM_DEID_REVERIFY",
        recordId,
        "张工 (信息科)",
        { studyInstanceUid: rec.studyInstanceUid, status: "VERIFIED" }
      );
    }
    return this.getDicomDeidSnapshot();
  }

  getQcIssuesSnapshot(): QcIssueRecord[] {
    return structuredClone(demoStore.qcIssues);
  }

  resolveQcIssue(
    issueId: string,
    nextStatus: "AUTO_CLEANED" | "MANUAL_FIXED" | "QUARANTINED"
  ): QcIssueRecord[] {
    const issue = demoStore.qcIssues.find((i) => i.issueId === issueId);
    if (issue) {
      issue.status = nextStatus;
      issue.resolvedBy = nextStatus === "AUTO_CLEANED" ? "CLEAN_OPERATOR" : "张工 (信息科)";
      issue.resolvedAt = formatNow();
      // 若解除跨模态侧别冲突，同步解锁对应事件包归档门禁
      if (issue.ruleCode === "QC_XM_LATERALITY_001" && nextStatus === "MANUAL_FIXED") {
        const ep = demoStore.episodes.find((e) => e.episodeId === issue.recordKey);
        if (ep) {
          ep.crossModalQcStatus = "PASS";
          ep.pipelineStage = "FUSED";
          ep.conflictDetail = undefined;
        }
      }
      appendDemoAudit(
        this.tenantId,
        "QUALITY",
        `QC_ISSUE_${nextStatus}`,
        issueId,
        issue.resolvedBy,
        { recordKey: issue.recordKey, ruleCode: issue.ruleCode }
      );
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
    if (rec) {
      Object.assign(rec, patch);
      rec.reviewedBy = "张工 (信息科)";
      rec.updatedAt = formatNow();
      appendDemoAudit(
        this.tenantId,
        "GOVERNANCE",
        "CONCEPT_MAPPING_REVIEW",
        mapId,
        "张工 (信息科)",
        patch
      );
    }
    return this.getConceptMappingsSnapshot();
  }

  addConceptMapping(
    item: Omit<ConceptMappingRecord, "mapId" | "updatedAt" | "reviewedBy">
  ): ConceptMappingRecord[] {
    const mapId = `MAP_${String(demoStore.conceptMappings.length + 1).padStart(3, "0")}`;
    demoStore.conceptMappings.unshift({
      ...item,
      mapId,
      reviewedBy: item.mapStatus === "APPROVED" ? "张工 (信息科)" : undefined,
      updatedAt: formatNow(),
    });
    appendDemoAudit(
      this.tenantId,
      "GOVERNANCE",
      "CONCEPT_MAPPING_ADD",
      mapId,
      "张工 (信息科)",
      { localCode: item.localCode, stdCode: item.stdCode }
    );
    return this.getConceptMappingsSnapshot();
  }

  getFusionPoliciesSnapshot(): FusionWindowPolicy[] {
    return structuredClone(demoStore.fusionPolicies);
  }

  getEpisodesSnapshot(): MultimodalEpisode[] {
    return structuredClone(demoStore.episodes);
  }

  getArchiveLedgerSnapshot(): ArchiveLedgerRecord[] {
    return structuredClone(demoStore.archiveLedger);
  }

  getTenantsSnapshot(): WorkspaceTenant[] {
    return structuredClone(demoStore.tenants);
  }

  updateTenantConfig(
    tenantId: string,
    patch: Partial<Pick<WorkspaceTenant, "hospitalName" | "deployMode" | "sm4KeyAlias">>
  ): WorkspaceTenant[] {
    const t = demoStore.tenants.find((item) => item.tenantId === tenantId);
    if (t) {
      Object.assign(t, patch);
      appendDemoAudit(
        this.tenantId,
        "SYSTEM",
        "TENANT_CONFIG_UPDATE",
        tenantId,
        "张工 (信息科)",
        patch
      );
    }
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
