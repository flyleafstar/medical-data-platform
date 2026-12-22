package com.lingshu.medgov.ingestion;

import org.springframework.context.annotation.Profile;

import cn.dev33.satoken.annotation.SaCheckPermission;
import com.lingshu.medgov.common.ApiEnvelope;
import com.lingshu.medgov.security.RbacPermissionConfig;
import com.lingshu.medgov.security.SmCryptoService;
import com.lingshu.medgov.security.TenantContextHolder;
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotEmpty;
import jakarta.validation.constraints.NotNull;
import org.springframework.http.MediaType;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * 双通道多模态数据接入与字段映射模板控制面 API.
 * 统一将在线中台/只读备库增量与离线批量压缩包标准贴源为 {@link UnifiedStagingDispatcher.StagingEvent}.
 */
@RestController
@RequestMapping("/api/v1/ingestion")
@Profile("legacy-demo")
public class IngestionController {

    private static final int MAX_ZIP_ENTRIES = 5000;

    private final UnifiedStagingDispatcher stagingDispatcher;
    private final FieldMappingService fieldMappingService;
    private final SmCryptoService smCryptoService;

    public IngestionController(
            UnifiedStagingDispatcher stagingDispatcher,
            FieldMappingService fieldMappingService,
            SmCryptoService smCryptoService
    ) {
        this.stagingDispatcher = stagingDispatcher;
        this.fieldMappingService = fieldMappingService;
        this.smCryptoService = smCryptoService;
    }

    public record ChannelSyncRequest(
            @NotBlank(message = "connId 不能为空") String connId,
            @NotNull(message = "channel 不能为空") UnifiedStagingDispatcher.ChannelSource channel,
            UnifiedStagingDispatcher.ModalityDomain domain,
            String sourceViewOrTable,
            List<Map<String, Object>> sampleRows
    ) {}

    public record ChannelSyncResponse(
            String tenantId,
            String connId,
            UnifiedStagingDispatcher.ChannelSource channel,
            int stagedCount,
            List<UnifiedStagingDispatcher.StagingEvent> stagedEvents
    ) {}

    public record OfflineUploadResponse(
            String batchId,
            String tenantId,
            String sourceDept,
            int fileCount,
            int stagedCount,
            List<String> modalitiesDetected,
            List<UnifiedStagingDispatcher.StagingEvent> stagedEvents,
            List<FieldMappingService.MappingResolutionResult> mappingResolutions
    ) {}

    public record SaveMappingTemplateRequest(
            @NotBlank(message = "templateName 不能为空") String templateName,
            @NotBlank(message = "sourceDomain 不能为空") String sourceDomain,
            @NotBlank(message = "sourceName 不能为空") String sourceName,
            @NotEmpty(message = "columnToCdmField 不能为空") Map<String, String> columnToCdmField,
            List<String> incomingColumns
    ) {}

    public record SaveMappingTemplateResponse(
            FieldMappingService.FieldMappingTemplate template,
            FieldMappingService.MappingResolutionResult resolution
    ) {}

    /**
     * 通道 A：触发医院既有多模态数据中台或 HIS/LIS/PACS 只读备库增量贴源同步.
     */
    @PostMapping("/sync")
    @SaCheckPermission(RbacPermissionConfig.PERM_INGESTION_SYNC)
    public ApiEnvelope<ChannelSyncResponse> triggerChannelSync(@Valid @RequestBody ChannelSyncRequest request) {
        String tenantId = TenantContextHolder.getTenantId();
        if (request.channel() == UnifiedStagingDispatcher.ChannelSource.OFFLINE_PACKAGE_ZIP) {
            throw new IllegalArgumentException("离线压缩包导入请调用 POST /api/v1/ingestion/upload");
        }

        UnifiedStagingDispatcher.ModalityDomain domain = request.domain() != null
                ? request.domain()
                : UnifiedStagingDispatcher.ModalityDomain.HIS;
        String sourceRef = (request.sourceViewOrTable() == null || request.sourceViewOrTable().isBlank())
                ? request.connId()
                : request.sourceViewOrTable().trim();

        List<Map<String, Object>> rows = (request.sampleRows() == null || request.sampleRows().isEmpty())
                ? List.of(Map.of("connId", request.connId(), "sourceRef", sourceRef, "syncMode", "INCREMENTAL"))
                : request.sampleRows();

        List<UnifiedStagingDispatcher.StagingEvent> events = new ArrayList<>(rows.size());
        LocalDateTime now = LocalDateTime.now();
        int idx = 1;
        for (Map<String, Object> row : rows) {
            String rawPatId = stringFieldOrDefault(row, "rawPatientKey", "PAT_SYNC_" + idx);
            String visitNo = stringFieldOrDefault(row, "visitNo", "VST_" + request.connId() + "_" + idx);
            UnifiedStagingDispatcher.StagingEvent event =
                    request.channel() == UnifiedStagingDispatcher.ChannelSource.DB_READONLY_REPLICA
                            ? stagingDispatcher.normalizeFromReadonlyReplica(
                            tenantId, domain, sourceRef, rawPatId, visitNo, now, row)
                            : stagingDispatcher.normalizeFromMiddlePlatform(
                            tenantId, domain, sourceRef, rawPatId, visitNo, now, row);
            events.add(event);
            idx++;
        }

        ChannelSyncResponse body = new ChannelSyncResponse(
                tenantId,
                request.connId(),
                request.channel(),
                events.size(),
                List.copyOf(events)
        );
        return ApiEnvelope.ok(body, smCryptoService.generateTraceId(tenantId, "INGESTION_SYNC"));
    }

    /**
     * 通道 B：接收离线多模态 ZIP 压缩包或批量文件 (CSV/Excel/XML/PDF/DICOM) 并统一分拣贴源.
     */
    @PostMapping(value = "/upload", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    @SaCheckPermission(RbacPermissionConfig.PERM_INGESTION_UPLOAD)
    public ApiEnvelope<OfflineUploadResponse> uploadOfflinePackage(
            @RequestParam(value = "files", required = false) List<MultipartFile> files,
            @RequestParam(value = "file", required = false) MultipartFile singleFile,
            @RequestParam(value = "sourceDept", required = false, defaultValue = "GENERAL") String sourceDept,
            @RequestParam(value = "batchId", required = false) String batchId
    ) throws IOException {
        List<MultipartFile> allFiles = new ArrayList<>();
        if (files != null) {
            for (MultipartFile f : files) {
                if (f != null && !f.isEmpty()) {
                    allFiles.add(f);
                }
            }
        }
        if (singleFile != null && !singleFile.isEmpty()) {
            allFiles.add(singleFile);
        }
        if (allFiles.isEmpty()) {
            throw new IllegalArgumentException("请至少上传一个非空的 ZIP 压缩包或临床数据文件");
        }

        String tenantId = TenantContextHolder.getTenantId();
        String resolvedBatchId = (batchId == null || batchId.isBlank())
                ? "BATCH_" + UUID.randomUUID().toString().replace("-", "").substring(0, 10).toUpperCase(Locale.ROOT)
                : batchId.trim();

        List<UnifiedStagingDispatcher.StagingEvent> stagedEvents = new ArrayList<>();
        List<FieldMappingService.MappingResolutionResult> resolutions = new ArrayList<>();
        Set<String> modalitiesDetected = new LinkedHashSet<>();
        LocalDateTime now = LocalDateTime.now();

        for (MultipartFile multipartFile : allFiles) {
            String originalName = sanitizeEntryName(multipartFile.getOriginalFilename());
            if (originalName.toLowerCase(Locale.ROOT).endsWith(".zip")) {
                processZipArchive(
                        tenantId, resolvedBatchId, sourceDept, multipartFile, now,
                        stagedEvents, modalitiesDetected
                );
            } else {
                UnifiedStagingDispatcher.ModalityDomain domain = detectDomain(originalName);
                modalitiesDetected.add(domain.name());

                Map<String, Object> parsedMeta = new LinkedHashMap<>();
                parsedMeta.put("fileName", originalName);
                parsedMeta.put("fileSizeBytes", multipartFile.getSize());
                parsedMeta.put("sourceDept", sourceDept);

                if (originalName.toLowerCase(Locale.ROOT).endsWith(".csv")) {
                    List<String> headers = readCsvHeader(multipartFile.getInputStream());
                    if (!headers.isEmpty()) {
                        FieldMappingService.MappingResolutionResult resolution = fieldMappingService.resolveColumns(
                                tenantId, originalName, domain.name(), headers
                        );
                        resolutions.add(resolution);
                        parsedMeta.put("csvHeaders", headers);
                        parsedMeta.put("unmappedColumnCount", resolution.unmappedColumns().size());
                    }
                }

                String s3Uri = buildStagingObjectUri(tenantId, resolvedBatchId, originalName);
                UnifiedStagingDispatcher.StagingEvent event = stagingDispatcher.normalizeFromOfflineImport(
                        tenantId,
                        resolvedBatchId,
                        domain,
                        "PAT_OFFLINE_" + resolvedBatchId,
                        null,
                        now,
                        parsedMeta,
                        s3Uri
                );
                stagedEvents.add(event);
            }
        }

        OfflineUploadResponse body = new OfflineUploadResponse(
                resolvedBatchId,
                tenantId,
                sourceDept,
                allFiles.size(),
                stagedEvents.size(),
                List.copyOf(modalitiesDetected),
                List.copyOf(stagedEvents),
                List.copyOf(resolutions)
        );
        return ApiEnvelope.ok(body, smCryptoService.generateTraceId(tenantId, "INGESTION_UPLOAD"));
    }

    /**
     * 查询当前租户已配置的源表/源文件到标准 CDM 字段映射模板列表.
     */
    @GetMapping("/mapping-templates")
    public ApiEnvelope<List<FieldMappingService.FieldMappingTemplate>> listMappingTemplates(
            @RequestParam(value = "sourceDomain", required = false) String sourceDomain,
            @RequestParam(value = "sourceName", required = false) String sourceName
    ) {
        String tenantId = TenantContextHolder.getTenantId();
        List<FieldMappingService.FieldMappingTemplate> templates;
        if (sourceName != null && !sourceName.isBlank()) {
            templates = fieldMappingService.findTemplateBySource(tenantId, sourceName)
                    .filter(t -> sourceDomain == null || sourceDomain.isBlank()
                            || t.sourceDomain().equalsIgnoreCase(sourceDomain.trim()))
                    .map(List::of)
                    .orElseGet(List::of);
        } else {
            templates = fieldMappingService.listTemplates(tenantId, sourceDomain);
        }
        return ApiEnvelope.ok(templates, smCryptoService.generateTraceId(tenantId, "MAPPING_TEMPLATE_LIST"));
    }

    /**
     * 保存或更新当前租户字段映射模板，并可选对传入原始列名返回未映射列提示.
     */
    @PostMapping("/mapping-templates")
    @SaCheckPermission(RbacPermissionConfig.PERM_INGESTION_UPLOAD)
    public ApiEnvelope<SaveMappingTemplateResponse> saveMappingTemplate(
            @Valid @RequestBody SaveMappingTemplateRequest request
    ) {
        String tenantId = TenantContextHolder.getTenantId();
        FieldMappingService.FieldMappingTemplate saved = fieldMappingService.saveTemplate(
                tenantId,
                request.templateName(),
                request.sourceDomain(),
                request.sourceName(),
                request.columnToCdmField()
        );

        FieldMappingService.MappingResolutionResult resolution = null;
        if (request.incomingColumns() != null && !request.incomingColumns().isEmpty()) {
            resolution = fieldMappingService.resolveColumns(
                    tenantId, saved.sourceName(), saved.sourceDomain(), request.incomingColumns()
            );
        }

        return ApiEnvelope.ok(
                new SaveMappingTemplateResponse(saved, resolution),
                smCryptoService.generateTraceId(tenantId, "MAPPING_TEMPLATE_SAVE")
        );
    }

    private void processZipArchive(
            String tenantId,
            String batchId,
            String sourceDept,
            MultipartFile zipFile,
            LocalDateTime eventTime,
            List<UnifiedStagingDispatcher.StagingEvent> stagedEvents,
            Set<String> modalitiesDetected
    ) throws IOException {
        int entryCount = 0;
        try (ZipInputStream zis = new ZipInputStream(zipFile.getInputStream(), StandardCharsets.UTF_8)) {
            ZipEntry entry;
            while ((entry = zis.getNextEntry()) != null) {
                if (entry.isDirectory()) {
                    zis.closeEntry();
                    continue;
                }
                String entryName = sanitizeEntryName(entry.getName());
                if (entryName.startsWith("__MACOSX/") || entryName.endsWith(".DS_Store")) {
                    zis.closeEntry();
                    continue;
                }
                entryCount++;
                if (entryCount > MAX_ZIP_ENTRIES) {
                    throw new IllegalArgumentException("单次 ZIP 压缩包条目数超出上限: " + MAX_ZIP_ENTRIES);
                }

                UnifiedStagingDispatcher.ModalityDomain domain = detectDomain(entryName);
                modalitiesDetected.add(domain.name());

                Map<String, Object> meta = new LinkedHashMap<>();
                meta.put("archiveName", sanitizeEntryName(zipFile.getOriginalFilename()));
                meta.put("entryPath", entryName);
                meta.put("compressedSizeBytes", entry.getCompressedSize());
                meta.put("sourceDept", sourceDept);

                String s3Uri = buildStagingObjectUri(tenantId, batchId, entryName);
                stagedEvents.add(stagingDispatcher.normalizeFromOfflineImport(
                        tenantId,
                        batchId,
                        domain,
                        "PAT_ZIP_" + batchId + "_" + entryCount,
                        null,
                        eventTime,
                        meta,
                        s3Uri
                ));
                zis.closeEntry();
            }
        }
        if (entryCount == 0) {
            throw new IllegalArgumentException("上传的 ZIP 压缩包中未包含有效数据文件: " + zipFile.getOriginalFilename());
        }
    }

    private static UnifiedStagingDispatcher.ModalityDomain detectDomain(String fileName) {
        String lower = fileName.toLowerCase(Locale.ROOT);
        if (lower.endsWith(".dcm") || lower.endsWith(".dicom") || lower.contains("pacs")) {
            return UnifiedStagingDispatcher.ModalityDomain.PACS;
        }
        if (lower.endsWith(".pdf") || lower.endsWith(".xml") || lower.endsWith(".cda")
                || lower.endsWith(".txt") || lower.endsWith(".docx") || lower.contains("emr")) {
            return UnifiedStagingDispatcher.ModalityDomain.EMR;
        }
        if (lower.contains("lis") || lower.contains("lab") || lower.contains("检验")) {
            return UnifiedStagingDispatcher.ModalityDomain.LIS;
        }
        return UnifiedStagingDispatcher.ModalityDomain.HIS;
    }

    private static List<String> readCsvHeader(InputStream inputStream) throws IOException {
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(inputStream, StandardCharsets.UTF_8))) {
            String headerLine = reader.readLine();
            if (headerLine == null || headerLine.isBlank()) {
                return List.of();
            }
            if (headerLine.startsWith("\uFEFF")) {
                headerLine = headerLine.substring(1);
            }
            return Arrays.stream(headerLine.split(","))
                    .map(col -> col.replace("\"", "").trim())
                    .filter(col -> !col.isBlank())
                    .toList();
        }
    }

    private static String sanitizeEntryName(String rawName) {
        if (rawName == null || rawName.isBlank()) {
            throw new IllegalArgumentException("上传文件名不能为空");
        }
        String normalized = rawName.replace("\\", "/").trim();
        if (normalized.contains("..") || normalized.startsWith("/")) {
            throw new IllegalArgumentException("检测到不安全的文件路径: " + rawName);
        }
        return normalized;
    }

    private static String buildStagingObjectUri(String tenantId, String batchId, String entryName) {
        return "s3://lingshu-staging/" + tenantId + "/" + batchId + "/" + entryName;
    }

    private static String stringFieldOrDefault(Map<String, Object> row, String key, String defaultVal) {
        if (row == null) {
            return defaultVal;
        }
        Object val = row.get(key);
        if (val == null || String.valueOf(val).isBlank()) {
            return defaultVal;
        }
        return String.valueOf(val).trim();
    }
}
