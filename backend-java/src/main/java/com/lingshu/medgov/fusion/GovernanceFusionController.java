package com.lingshu.medgov.fusion;

import org.springframework.context.annotation.Profile;

import cn.dev33.satoken.annotation.SaCheckPermission;
import com.lingshu.medgov.common.ApiEnvelope;
import com.lingshu.medgov.security.RbacPermissionConfig;
import com.lingshu.medgov.security.SmCryptoService;
import com.lingshu.medgov.security.TenantContextHolder;
import jakarta.validation.Valid;
import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.time.Instant;
import java.time.LocalDate;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

/**
 * 数据质控规则、多模态病程时空融合、黄金归档存证与跨模态 CDR 混合检索控制面 API.
 */
@RestController
@RequestMapping("/api/v1")
@Profile("legacy-demo")
public class GovernanceFusionController {

    private static final String GLOBAL_TENANT = "GLOBAL";
    private static final Set<String> VALID_QC_DOMAINS = Set.of("HIS", "LIS", "EMR", "PACS", "CROSS_MODAL");
    private static final Set<String> VALID_SEVERITIES = Set.of("BLOCKER", "CRITICAL", "WARNING");
    private static final DateTimeFormatter ARCHIVE_DATE_FMT = DateTimeFormatter.BASIC_ISO_DATE;

    private final TemporalEpisodeFusionEngine fusionEngine;
    private final SmCryptoService smCryptoService;

    /**
     * 质控规则仓库: tenantId (或 GLOBAL) -> (ruleCode -> rule).
     */
    private final Map<String, Map<String, QcRuleDto>> qcRuleStore = new ConcurrentHashMap<>();

    /**
     * 租户融合病程包索引: tenantId -> (episodeId -> episode).
     */
    private final Map<String, Map<String, MultimodalEpisodeDto>> episodeStore = new ConcurrentHashMap<>();

    /**
     * 租户黄金归档台账: tenantId -> (archiveNo -> archiveRecord).
     */
    private final Map<String, Map<String, ArchiveLedgerRecord>> archiveStore = new ConcurrentHashMap<>();

    public GovernanceFusionController(
            TemporalEpisodeFusionEngine fusionEngine,
            SmCryptoService smCryptoService
    ) {
        this.fusionEngine = fusionEngine;
        this.smCryptoService = smCryptoService;
        initDefaultGlobalQcRules();
    }

    public record QcRuleDto(
            String ruleCode,
            String tenantId,
            String targetDomain,
            String dimension,
            String ruleName,
            String engineExprType,
            String ruleExpression,
            String cleanOperatorCode,
            String severity,
            boolean enabled,
            Instant updatedAt
    ) {}

    public record SaveQcRuleRequest(
            @NotBlank(message = "ruleCode 不能为空") String ruleCode,
            @NotBlank(message = "targetDomain 不能为空") String targetDomain,
            @NotBlank(message = "dimension 不能为空") String dimension,
            @NotBlank(message = "ruleName 不能为空") String ruleName,
            @NotBlank(message = "engineExprType 不能为空") String engineExprType,
            @NotBlank(message = "ruleExpression 不能为空") String ruleExpression,
            String cleanOperatorCode,
            @NotBlank(message = "severity 不能为空") String severity,
            Boolean enabled
    ) {}

    public record FusionExecuteRequest(
            @Min(value = 0, message = "windowPreDays 不能为负数")
            @Max(value = 365, message = "windowPreDays 不能超过 365 天")
            Integer windowPreDays,
            @Min(value = 0, message = "windowPostDays 不能为负数")
            @Max(value = 365, message = "windowPostDays 不能超过 365 天")
            Integer windowPostDays,
            List<TemporalEpisodeFusionEngine.ClinicalAnchorVisit> anchors,
            List<TemporalEpisodeFusionEngine.CandidateModalityItem> candidates
    ) {}

    public record DicomSeriesOccurrenceDto(
            String imageOccurrenceId,
            String studyInstanceUid,
            String seriesInstanceUid,
            String modalityCode,
            String radlexBodyPartCode,
            String bodyPartStdName,
            String lateralityStd,
            String rawSeriesDesc,
            String stdProtocolCode,
            String stdProtocolName,
            String contrastPhase,
            Double sliceThicknessMm,
            int instanceSliceCount,
            boolean pixelDeidVerified,
            boolean sliceContinuityPass,
            String dicomwebWadoUri
    ) {}

    public record MultimodalEpisodeDto(
            String episodeId,
            String personId,
            String visitOccurrenceId,
            String episodeCategory,
            String anchorEventDate,
            String alignmentMethod,
            double alignmentConfidence,
            List<String> modalitiesBitmap,
            String crossModalQcStatus,
            String primaryIcd10Code,
            String primaryIcd10Name,
            int lisMetricCount,
            int emrEntityCount,
            List<DicomSeriesOccurrenceDto> pacsSeriesList,
            String archiveNo
    ) {}

    public record ArchiveCommitRequest(
            @NotBlank(message = "episodeId 不能为空") String episodeId,
            @NotBlank(message = "operatorId 不能为空") String operatorId,
            Boolean gateDeidPass,
            Boolean gateQcPass,
            Boolean gateStdPass,
            Boolean gateFusionPass,
            Map<String, Object> lineageTrace
    ) {}

    public record ArchiveRevokeRequest(
            @NotBlank(message = "operatorId 不能为空") String operatorId,
            @NotBlank(message = "reason 不能为空") String reason
    ) {}

    public record ArchiveLedgerRecord(
            String archiveNo,
            String tenantId,
            String episodeId,
            String personId,
            String modalitiesMask,
            boolean gateDeidPass,
            boolean gateQcPass,
            boolean gateStdPass,
            boolean gateFusionPass,
            String status,
            String sm3CertHash,
            String committedBy,
            Instant archivedAt,
            String revokedBy,
            Instant revokedAt,
            String revokeReason
    ) {}

    public record CrossModalSearchRequest(
            String naturalLanguageQuery,
            String mode,
            boolean excludeNegatedAndFamilyHistory,
            List<String> requireModalities,
            String pacsModality,
            Double maxSliceThicknessMm,
            Double minHba1c
    ) {}

    public record MultimodalSearchResponse(
            int total,
            List<MultimodalEpisodeDto> items
    ) {}

    /**
     * 查询当前租户可见的质控与跨模态校验规则（含 GLOBAL 平台基线规则与当前租户覆盖/自定义规则）.
     */
    @GetMapping("/qc/rules")
    public ApiEnvelope<List<QcRuleDto>> listQcRules(
            @RequestParam(value = "targetDomain", required = false) String targetDomain
    ) {
        String tenantId = TenantContextHolder.getTenantId();
        String domainFilter = (targetDomain == null || targetDomain.isBlank())
                ? null
                : normalizeQcDomain(targetDomain);

        Map<String, QcRuleDto> merged = new LinkedHashMap<>();
        merged.putAll(qcRuleStore.getOrDefault(GLOBAL_TENANT, Map.of()));
        merged.putAll(qcRuleStore.getOrDefault(tenantId, Map.of()));

        List<QcRuleDto> rules = merged.values().stream()
                .filter(rule -> domainFilter == null || domainFilter.equals(rule.targetDomain()))
                .sorted(Comparator.comparing(QcRuleDto::ruleCode))
                .toList();

        return ApiEnvelope.ok(rules, smCryptoService.generateTraceId(tenantId, "QC_RULE_LIST"));
    }

    /**
     * 新增或更新当前租户的质控与跨模态一致性校验规则.
     */
    @PostMapping("/qc/rules")
    @SaCheckPermission(RbacPermissionConfig.PERM_QC_MANAGE)
    public ApiEnvelope<QcRuleDto> saveQcRule(@Valid @RequestBody SaveQcRuleRequest request) {
        String tenantId = TenantContextHolder.getTenantId();
        String normalizedDomain = normalizeQcDomain(request.targetDomain());
        String normalizedSeverity = normalizeSeverity(request.severity());

        QcRuleDto saved = new QcRuleDto(
                request.ruleCode().trim().toUpperCase(Locale.ROOT),
                tenantId,
                normalizedDomain,
                request.dimension().trim(),
                request.ruleName().trim(),
                request.engineExprType().trim().toUpperCase(Locale.ROOT),
                request.ruleExpression().trim(),
                request.cleanOperatorCode() == null ? null : request.cleanOperatorCode().trim(),
                normalizedSeverity,
                request.enabled() == null || request.enabled(),
                Instant.now()
        );
        qcRuleStore.computeIfAbsent(tenantId, k -> new ConcurrentHashMap<>())
                .put(saved.ruleCode(), saved);

        return ApiEnvelope.ok(saved, smCryptoService.generateTraceId(tenantId, "QC_RULE_SAVE"));
    }

    /**
     * 执行 L2/L3 多模态临床病程融合与跨模态左右侧别冲突检测，返回标准 {@link MultimodalEpisodeDto} 列表.
     */
    @PostMapping("/fusion/execute")
    public ApiEnvelope<List<MultimodalEpisodeDto>> executeFusion(
            @Valid @RequestBody(required = false) FusionExecuteRequest request
    ) {
        String tenantId = TenantContextHolder.getTenantId();
        int preDays = (request == null || request.windowPreDays() == null) ? 14 : request.windowPreDays();
        int postDays = (request == null || request.windowPostDays() == null) ? 7 : request.windowPostDays();

        List<TemporalEpisodeFusionEngine.ClinicalAnchorVisit> anchors =
                (request != null && request.anchors() != null && !request.anchors().isEmpty())
                        ? request.anchors()
                        : defaultClinicalAnchors(tenantId);
        List<TemporalEpisodeFusionEngine.CandidateModalityItem> candidates =
                (request != null && request.candidates() != null && !request.candidates().isEmpty())
                        ? request.candidates()
                        : defaultModalityCandidates(tenantId);

        List<MultimodalEpisodeDto> results = runFusionAndIndex(tenantId, anchors, candidates, preDays, postDays);
        return ApiEnvelope.ok(results, smCryptoService.generateTraceId(tenantId, "FUSION_EXECUTE"));
    }

    /**
     * 提交黄金临床归档：强校验四重门禁与跨模态冲突状态，生成归档编号与国密 SM3 存证摘要.
     */
    @PostMapping("/archive/commit")
    @SaCheckPermission(RbacPermissionConfig.PERM_ARCHIVE_COMMIT)
    public ApiEnvelope<ArchiveLedgerRecord> commitArchive(@Valid @RequestBody ArchiveCommitRequest request) {
        String tenantId = TenantContextHolder.getTenantId();
        // legacy-demo 仅保留演示接口；真实发布门禁由 pilot 服务端持久化结果决定。
        boolean deidPass = Boolean.TRUE.equals(request.gateDeidPass());
        boolean qcPass = Boolean.TRUE.equals(request.gateQcPass());
        boolean stdPass = Boolean.TRUE.equals(request.gateStdPass());
        boolean fusionPass = Boolean.TRUE.equals(request.gateFusionPass());

        if (!(deidPass && qcPass && stdPass && fusionPass)) {
            throw new IllegalStateException("归档门禁校验未通过：必须同时满足脱敏、质控、术语标准化与多模态融合四重门禁");
        }

        Map<String, MultimodalEpisodeDto> tenantEpisodes = episodeStore.getOrDefault(tenantId, Map.of());
        MultimodalEpisodeDto episode = tenantEpisodes.get(request.episodeId().trim());
        if (episode == null) { throw new IllegalArgumentException("病程不存在，禁止归档"); }
        if ("CONFLICT_BLOCKED".equals(episode.crossModalQcStatus())) {
            throw new IllegalStateException("病程包 [" + episode.episodeId() + "] 存在未解决的跨模态质控冲突，禁止归档");
        }

        String personId = (episode != null) ? episode.personId() : "EMPI_UNKNOWN";
        String modalitiesMask = (episode != null)
                ? String.join("|", episode.modalitiesBitmap())
                : "HIS|LIS|EMR|PACS";

        Instant now = Instant.now();
        String archiveNo = "ARC_" + LocalDate.now().format(ARCHIVE_DATE_FMT) + "_"
                + UUID.randomUUID().toString().replace("-", "").substring(0, 8).toUpperCase(Locale.ROOT);
        String sm3CertHash = smCryptoService.sm3DigestHex(String.join("|",
                tenantId, archiveNo, request.episodeId().trim(), personId, modalitiesMask,
                request.operatorId().trim(), now.toString()));

        ArchiveLedgerRecord record = new ArchiveLedgerRecord(
                archiveNo,
                tenantId,
                request.episodeId().trim(),
                personId,
                modalitiesMask,
                deidPass,
                qcPass,
                stdPass,
                fusionPass,
                "ACTIVE",
                sm3CertHash,
                request.operatorId().trim(),
                now,
                null,
                null,
                null
        );
        archiveStore.computeIfAbsent(tenantId, k -> new ConcurrentHashMap<>()).put(archiveNo, record);

        if (episode != null) {
            MultimodalEpisodeDto updatedEpisode = withArchiveNo(episode, archiveNo);
            episodeStore.computeIfAbsent(tenantId, k -> new ConcurrentHashMap<>())
                    .put(updatedEpisode.episodeId(), updatedEpisode);
        }

        return ApiEnvelope.ok(record, smCryptoService.generateTraceId(tenantId, "ARCHIVE_COMMIT"));
    }

    /**
     * 撤回已归档记录并清除对应病程包的活跃归档编号，生成链式 SM3 撤回审计摘要.
     */
    @PostMapping("/archive/{archiveNo}/revoke")
    @SaCheckPermission(RbacPermissionConfig.PERM_ARCHIVE_REVOKE)
    public ApiEnvelope<ArchiveLedgerRecord> revokeArchive(
            @PathVariable("archiveNo") String archiveNo,
            @Valid @RequestBody ArchiveRevokeRequest request
    ) {
        String tenantId = TenantContextHolder.getTenantId();
        Map<String, ArchiveLedgerRecord> tenantArchives = archiveStore.get(tenantId);
        if (tenantArchives == null || !tenantArchives.containsKey(archiveNo)) {
            throw new IllegalArgumentException("未找到属于当前租户的归档记录: " + archiveNo);
        }

        ArchiveLedgerRecord existing = tenantArchives.get(archiveNo);
        if (!"ACTIVE".equals(existing.status())) {
            throw new IllegalStateException("归档记录 [" + archiveNo + "] 当前状态为 " + existing.status() + "，无法重复撤回");
        }

        Instant now = Instant.now();
        String revokedCertHash = smCryptoService.sm3DigestHex(String.join("|",
                existing.sm3CertHash(), tenantId, archiveNo, "REVOKED",
                request.operatorId().trim(), request.reason().trim(), now.toString()));

        ArchiveLedgerRecord revoked = new ArchiveLedgerRecord(
                existing.archiveNo(),
                existing.tenantId(),
                existing.episodeId(),
                existing.personId(),
                existing.modalitiesMask(),
                existing.gateDeidPass(),
                existing.gateQcPass(),
                existing.gateStdPass(),
                existing.gateFusionPass(),
                "REVOKED",
                revokedCertHash,
                existing.committedBy(),
                existing.archivedAt(),
                request.operatorId().trim(),
                now,
                request.reason().trim()
        );
        tenantArchives.put(archiveNo, revoked);

        Map<String, MultimodalEpisodeDto> tenantEpisodes = episodeStore.get(tenantId);
        if (tenantEpisodes != null && tenantEpisodes.containsKey(existing.episodeId())) {
            MultimodalEpisodeDto ep = tenantEpisodes.get(existing.episodeId());
            if (archiveNo.equals(ep.archiveNo())) {
                tenantEpisodes.put(ep.episodeId(), withArchiveNo(ep, null));
            }
        }

        return ApiEnvelope.ok(revoked, smCryptoService.generateTraceId(tenantId, "ARCHIVE_REVOKE"));
    }

    /**
     * 跨 HIS/LIS/EMR/PACS 多模态 CDR 联合检索接口，对齐前端 {@code CrossModalSearchRequest}.
     */
    @PostMapping("/cdr/multimodal-search")
    public ApiEnvelope<MultimodalSearchResponse> searchMultimodalCdr(
            @RequestBody(required = false) CrossModalSearchRequest request
    ) {
        String tenantId = TenantContextHolder.getTenantId();
        Map<String, MultimodalEpisodeDto> tenantEpisodes = episodeStore.get(tenantId);
        if (tenantEpisodes == null || tenantEpisodes.isEmpty()) {
            runFusionAndIndex(
                    tenantId,
                    defaultClinicalAnchors(tenantId),
                    defaultModalityCandidates(tenantId),
                    14,
                    7
            );
            tenantEpisodes = episodeStore.getOrDefault(tenantId, Map.of());
        }

        CrossModalSearchRequest effective = (request == null)
                ? new CrossModalSearchRequest("", "HYBRID_QWEN3", true, List.of(), null, null, null)
                : request;

        List<MultimodalEpisodeDto> matched = tenantEpisodes.values().stream()
                .filter(ep -> matchesRequiredModalities(ep, effective.requireModalities()))
                .filter(ep -> matchesPacsCriteria(ep, effective.pacsModality(), effective.maxSliceThicknessMm()))
                .filter(ep -> matchesQueryText(ep, effective.naturalLanguageQuery()))
                .sorted(Comparator.comparing(MultimodalEpisodeDto::anchorEventDate).reversed()
                        .thenComparing(MultimodalEpisodeDto::episodeId))
                .toList();

        return ApiEnvelope.ok(
                new MultimodalSearchResponse(matched.size(), matched),
                smCryptoService.generateTraceId(tenantId, "CDR_MULTIMODAL_SEARCH")
        );
    }

    private List<MultimodalEpisodeDto> runFusionAndIndex(
            String tenantId,
            List<TemporalEpisodeFusionEngine.ClinicalAnchorVisit> anchors,
            List<TemporalEpisodeFusionEngine.CandidateModalityItem> candidates,
            int preDays,
            int postDays
    ) {
        Map<String, MultimodalEpisodeDto> tenantIndex =
                episodeStore.computeIfAbsent(tenantId, k -> new ConcurrentHashMap<>());
        List<MultimodalEpisodeDto> results = new ArrayList<>(anchors.size());

        for (TemporalEpisodeFusionEngine.ClinicalAnchorVisit anchor : anchors) {
            TemporalEpisodeFusionEngine.FusedEpisodeResult fused =
                    fusionEngine.fusePatientEpisode(anchor, candidates, preDays, postDays);

            Set<String> modalities = new LinkedHashSet<>();
            modalities.add("HIS");
            int lisCount = 0;
            int emrCount = 0;
            List<DicomSeriesOccurrenceDto> pacsSeries = new ArrayList<>();

            for (TemporalEpisodeFusionEngine.CandidateModalityItem item : fused.boundItems()) {
                String domain = item.domain() == null ? "" : item.domain().toUpperCase(Locale.ROOT);
                if (!domain.isBlank()) {
                    modalities.add(domain);
                }
                if ("LIS".equals(domain)) {
                    lisCount++;
                } else if ("EMR".equals(domain)) {
                    emrCount++;
                } else if ("PACS".equals(domain)) {
                    pacsSeries.add(toDicomSeriesDto(tenantId, anchor, item));
                }
            }

            String episodeId = "EP_" + anchor.visitId();
            MultimodalEpisodeDto existing = tenantIndex.get(episodeId);
            String existingArchiveNo = (existing != null) ? existing.archiveNo() : null;
            String qcStatus = fused.crossModalConflicts().isEmpty() ? "PASS" : "CONFLICT_BLOCKED";

            MultimodalEpisodeDto dto = new MultimodalEpisodeDto(
                    episodeId,
                    fused.personId(),
                    fused.visitId(),
                    inferEpisodeCategory(anchor.primaryIcd10Code()),
                    anchor.anchorDate().toString(),
                    fused.alignmentMethod(),
                    fused.alignmentConfidence(),
                    List.copyOf(modalities),
                    qcStatus,
                    anchor.primaryIcd10Code(),
                    anchor.primaryIcd10Name(),
                    lisCount,
                    emrCount,
                    List.copyOf(pacsSeries),
                    existingArchiveNo
            );
            tenantIndex.put(episodeId, dto);
            results.add(dto);
        }
        return List.copyOf(results);
    }

    private DicomSeriesOccurrenceDto toDicomSeriesDto(
            String tenantId,
            TemporalEpisodeFusionEngine.ClinicalAnchorVisit anchor,
            TemporalEpisodeFusionEngine.CandidateModalityItem item
    ) {
        String laterality = (item.anatomicalLaterality() == null || item.anatomicalLaterality().isBlank())
                ? "UNPAIRED"
                : item.anatomicalLaterality().toUpperCase(Locale.ROOT);
        String uidSuffix = smCryptoService.sm3DigestHex(tenantId + "|" + item.itemId()).substring(0, 12);
        return new DicomSeriesOccurrenceDto(
                "IMG_" + item.itemId(),
                "1.2.826.0.1.3680043.10.2026." + uidSuffix.substring(0, 6),
                "1.2.826.0.1.3680043.10.2026." + uidSuffix,
                "CT",
                "RID1243",
                "胸部",
                laterality,
                item.summaryDesc(),
                "CT_CHEST_PLAIN_THIN_1MM",
                "胸部平扫薄层 1.0mm",
                "NON_CONTRAST",
                1.0,
                312,
                true,
                true,
                "http://127.0.0.1:8081/dcm4chee-arc/aets/DCM4CHEE/rs/studies/" + anchor.visitId()
        );
    }

    private List<TemporalEpisodeFusionEngine.ClinicalAnchorVisit> defaultClinicalAnchors(String tenantId) {
        String p1 = "EMPI_" + smCryptoService.hmacSm3Hex(tenantId + ":PAT_001").substring(0, 10);
        String p2 = "EMPI_" + smCryptoService.hmacSm3Hex(tenantId + ":PAT_002").substring(0, 10);
        return List.of(
                new TemporalEpisodeFusionEngine.ClinicalAnchorVisit(
                        p1, "VST_20260318_001", LocalDate.of(2026, 3, 18),
                        "C34.101", "右肺上叶恶性肿瘤", "RIGHT"
                ),
                new TemporalEpisodeFusionEngine.ClinicalAnchorVisit(
                        p2, "VST_20260320_002", LocalDate.of(2026, 3, 20),
                        "I21.001", "急性前壁心肌梗死", "LEFT"
                )
        );
    }

    private List<TemporalEpisodeFusionEngine.CandidateModalityItem> defaultModalityCandidates(String tenantId) {
        String p1 = "EMPI_" + smCryptoService.hmacSm3Hex(tenantId + ":PAT_001").substring(0, 10);
        String p2 = "EMPI_" + smCryptoService.hmacSm3Hex(tenantId + ":PAT_002").substring(0, 10);
        return List.of(
                new TemporalEpisodeFusionEngine.CandidateModalityItem(
                        "LIS_001", p1, "LIS", "VST_20260318_001",
                        LocalDate.of(2026, 3, 17), null, "癌胚抗原 CEA 定量测定"
                ),
                new TemporalEpisodeFusionEngine.CandidateModalityItem(
                        "EMR_001", p1, "EMR", "VST_20260318_001",
                        LocalDate.of(2026, 3, 18), "RIGHT", "胸外科术前讨论及手术记录"
                ),
                new TemporalEpisodeFusionEngine.CandidateModalityItem(
                        "PACS_001", p1, "PACS", null,
                        LocalDate.of(2026, 3, 15), "RIGHT", "胸部薄层 CT 平扫 1.0mm 右肺上叶磨玻璃结节"
                ),
                new TemporalEpisodeFusionEngine.CandidateModalityItem(
                        "LIS_002", p2, "LIS", "VST_20260320_002",
                        LocalDate.of(2026, 3, 20), null, "高敏肌钙蛋白 I / HbA1c"
                ),
                new TemporalEpisodeFusionEngine.CandidateModalityItem(
                        "PACS_002", p2, "PACS", "VST_20260320_002",
                        LocalDate.of(2026, 3, 20), "LEFT", "冠状动脉造影左前降支近段狭窄"
                )
        );
    }

    private void initDefaultGlobalQcRules() {
        Map<String, QcRuleDto> defaults = new ConcurrentHashMap<>();
        Instant initTime = Instant.now();
        defaults.put("QC_CROSS_LATERALITY_001", new QcRuleDto(
                "QC_CROSS_LATERALITY_001",
                GLOBAL_TENANT,
                "CROSS_MODAL",
                "跨模态融合一致性",
                "HIS 主诊断与 PACS/病理左右解剖侧别一致性拦截",
                "QWEN3_SEMANTIC_CHECK",
                "his.laterality == null || pacs.laterality == 'BILATERAL' || his.laterality == pacs.laterality",
                "LATERALITY_CONFLICT_BLOCK",
                "BLOCKER",
                true,
                initTime
        ));
        defaults.put("QC_PACS_SLICE_CONTINUITY_001", new QcRuleDto(
                "QC_PACS_SLICE_CONTINUITY_001",
                GLOBAL_TENANT,
                "PACS",
                "完整性",
                "DICOM 序列层厚连续性与像素烧录脱敏核验",
                "DICOM_TAG_CHECK",
                "pixel_deid_verified == 1 && slice_continuity_pass == 1",
                "DICOM_SERIES_NORM",
                "CRITICAL",
                true,
                initTime
        ));
        defaults.put("QC_LIS_UNIT_STD_001", new QcRuleDto(
                "QC_LIS_UNIT_STD_001",
                GLOBAL_TENANT,
                "LIS",
                "规范性",
                "检验定量指标国标单位换算及 LOINC 映射校验",
                "DORIS_SQL",
                "loinc_code IS NOT NULL AND unit_std IS NOT NULL",
                "UNIT_CONVERT",
                "WARNING",
                true,
                initTime
        ));
        qcRuleStore.put(GLOBAL_TENANT, defaults);
    }

    private static boolean matchesRequiredModalities(MultimodalEpisodeDto ep, List<String> required) {
        if (required == null || required.isEmpty()) {
            return true;
        }
        Set<String> present = new LinkedHashSet<>();
        for (String m : ep.modalitiesBitmap()) {
            present.add(m.toUpperCase(Locale.ROOT));
        }
        for (String req : required) {
            if (req != null && !req.isBlank() && !present.contains(req.trim().toUpperCase(Locale.ROOT))) {
                return false;
            }
        }
        return true;
    }

    private static boolean matchesPacsCriteria(
            MultimodalEpisodeDto ep,
            String pacsModality,
            Double maxSliceThicknessMm
    ) {
        boolean needModality = pacsModality != null && !pacsModality.isBlank();
        boolean needThickness = maxSliceThicknessMm != null;
        if (!needModality && !needThickness) {
            return true;
        }
        for (DicomSeriesOccurrenceDto series : ep.pacsSeriesList()) {
            boolean modOk = !needModality || pacsModality.trim().equalsIgnoreCase(series.modalityCode());
            boolean thickOk = !needThickness
                    || (series.sliceThicknessMm() != null && series.sliceThicknessMm() <= maxSliceThicknessMm);
            if (modOk && thickOk) {
                return true;
            }
        }
        return false;
    }

    private static boolean matchesQueryText(MultimodalEpisodeDto ep, String query) {
        if (query == null || query.isBlank()) {
            return true;
        }
        StringBuilder searchable = new StringBuilder();
        searchable.append(nullToEmpty(ep.primaryIcd10Code())).append(' ')
                .append(nullToEmpty(ep.primaryIcd10Name())).append(' ')
                .append(nullToEmpty(ep.episodeCategory())).append(' ')
                .append(nullToEmpty(ep.personId())).append(' ')
                .append(nullToEmpty(ep.visitOccurrenceId()));
        for (DicomSeriesOccurrenceDto series : ep.pacsSeriesList()) {
            searchable.append(' ').append(nullToEmpty(series.stdProtocolName()))
                    .append(' ').append(nullToEmpty(series.rawSeriesDesc()))
                    .append(' ').append(nullToEmpty(series.bodyPartStdName()));
        }
        String corpus = searchable.toString().toLowerCase(Locale.ROOT);
        for (String token : query.trim().toLowerCase(Locale.ROOT).split("\\s+")) {
            if (!token.isBlank() && !corpus.contains(token)) {
                return false;
            }
        }
        return true;
    }

    private static MultimodalEpisodeDto withArchiveNo(MultimodalEpisodeDto src, String archiveNo) {
        return new MultimodalEpisodeDto(
                src.episodeId(),
                src.personId(),
                src.visitOccurrenceId(),
                src.episodeCategory(),
                src.anchorEventDate(),
                src.alignmentMethod(),
                src.alignmentConfidence(),
                src.modalitiesBitmap(),
                src.crossModalQcStatus(),
                src.primaryIcd10Code(),
                src.primaryIcd10Name(),
                src.lisMetricCount(),
                src.emrEntityCount(),
                src.pacsSeriesList(),
                archiveNo
        );
    }

    private static String inferEpisodeCategory(String icd10Code) {
        if (icd10Code == null) {
            return "综合临床多模态病程包";
        }
        String upper = icd10Code.toUpperCase(Locale.ROOT);
        if (upper.startsWith("C")) {
            return "围手术期多模态包";
        }
        if (upper.startsWith("I21") || upper.startsWith("I20")) {
            return "急性冠脉PCI多模态包";
        }
        return "慢病随访多模态包";
    }

    private static String normalizeQcDomain(String domain) {
        String upper = domain.trim().toUpperCase(Locale.ROOT);
        if (!VALID_QC_DOMAINS.contains(upper)) {
            throw new IllegalArgumentException("不支持的质控目标域: " + domain + "，合法值为 " + VALID_QC_DOMAINS);
        }
        return upper;
    }

    private static String normalizeSeverity(String severity) {
        String upper = severity.trim().toUpperCase(Locale.ROOT);
        if (!VALID_SEVERITIES.contains(upper)) {
            throw new IllegalArgumentException("不支持的规则严重级别: " + severity + "，合法值为 " + VALID_SEVERITIES);
        }
        return upper;
    }

    private static String nullToEmpty(String value) {
        return value == null ? "" : value;
    }
}
