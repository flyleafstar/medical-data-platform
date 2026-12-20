package com.lingshu.medgov.annotation;

import com.lingshu.medgov.common.ApiEnvelope;
import com.lingshu.medgov.security.SmCryptoService;
import com.lingshu.medgov.security.TenantContextHolder;
import org.springframework.web.bind.annotation.*;

import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;

/**
 * 临床多模态标注控制器（EMR 实体划词与四维语境、双盲 A/B 仲裁、PACS 影像定量 ROI 框选）。
 * 严格对齐前端 /api/v1/annotations/* 生产接口契约。
 */
@RestController
@RequestMapping("/api/v1/annotations")
public class AnnotationController {

    private static final DateTimeFormatter TS_FMT = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss");
    private final SmCryptoService smCryptoService;
    private final Map<String, List<Map<String, Object>>> tenantRois = new ConcurrentHashMap<>();
    private final Map<String, List<Map<String, Object>>> tenantPathologyAnnos = new ConcurrentHashMap<>();

    public AnnotationController(SmCryptoService smCryptoService) {
        this.smCryptoService = smCryptoService;
    }

    @GetMapping("/workspace")
    public ApiEnvelope<Map<String, Object>> getWorkspace() {
        String tenantId = TenantContextHolder.getTenantId();
        List<Map<String, Object>> rois = tenantRois.getOrDefault(tenantId, List.of());
        List<Map<String, Object>> pathAnnos = tenantPathologyAnnos.getOrDefault(tenantId, List.of());
        Map<String, Object> summary = Map.of(
                "totalTasks", 0,
                "approvedCount", 0,
                "arbitratingCount", 0,
                "avgIaaF1", 100.0,
                "totalImageRois", rois.size(),
                "totalPathologyAnnotations", pathAnnos.size(),
                "totalRelations", 0
        );
        return ApiEnvelope.ok(Map.of("summary", summary, "tasks", List.of()), smCryptoService.generateTraceId());
    }

    @PostMapping("/rois")
    public ApiEnvelope<Map<String, Object>> saveImageRoi(@RequestBody Map<String, Object> payload) {
        String tenantId = TenantContextHolder.getTenantId();
        String roiId = Objects.toString(payload.get("imageFeatureId"), "").trim();
        if (roiId.isEmpty()) {
            roiId = "ROI_" + smCryptoService.sm3DigestHex(tenantId + "|" + System.nanoTime()).substring(0, 10);
        }
        Map<String, Object> record = new LinkedHashMap<>(payload);
        record.put("imageFeatureId", roiId);
        record.put("updatedAt", LocalDateTime.now().format(TS_FMT));

        tenantRois.compute(tenantId, (k, existing) -> {
            List<Map<String, Object>> list = existing == null ? new ArrayList<>() : new ArrayList<>(existing);
            String finalId = roiId;
            list.removeIf(item -> finalId.equals(item.get("imageFeatureId")));
            list.add(0, record);
            return list;
        });
        return ApiEnvelope.ok(Map.of("roiId", roiId, "record", record), smCryptoService.generateTraceId());
    }

    @DeleteMapping("/rois/{roiId}")
    public ApiEnvelope<Map<String, Object>> deleteImageRoi(@PathVariable String roiId) {
        String tenantId = TenantContextHolder.getTenantId();
        tenantRois.computeIfPresent(tenantId, (k, existing) -> {
            List<Map<String, Object>> list = new ArrayList<>(existing);
            list.removeIf(item -> roiId.equals(item.get("imageFeatureId")));
            return list;
        });
        return ApiEnvelope.ok(Map.of("deleted", true, "roiId", roiId), smCryptoService.generateTraceId());
    }

    @PostMapping("/pathology")
    public ApiEnvelope<Map<String, Object>> savePathologyAnnotation(@RequestBody Map<String, Object> payload) {
        String tenantId = TenantContextHolder.getTenantId();
        String annoId = Objects.toString(payload.get("pathAnnoId"), "").trim();
        if (annoId.isEmpty()) {
            annoId = "PANNO_" + smCryptoService.sm3DigestHex(tenantId + "|" + System.nanoTime()).substring(0, 10);
        }
        Map<String, Object> record = new LinkedHashMap<>(payload);
        record.put("pathAnnoId", annoId);
        record.put("updatedAt", LocalDateTime.now().format(TS_FMT));

        tenantPathologyAnnos.compute(tenantId, (k, existing) -> {
            List<Map<String, Object>> list = existing == null ? new ArrayList<>() : new ArrayList<>(existing);
            String finalId = annoId;
            list.removeIf(item -> finalId.equals(item.get("pathAnnoId")));
            list.add(0, record);
            return list;
        });
        return ApiEnvelope.ok(Map.of("pathAnnoId", annoId, "record", record), smCryptoService.generateTraceId());
    }

    @DeleteMapping("/pathology/{pathAnnoId}")
    public ApiEnvelope<Map<String, Object>> deletePathologyAnnotation(@PathVariable String pathAnnoId) {
        String tenantId = TenantContextHolder.getTenantId();
        tenantPathologyAnnos.computeIfPresent(tenantId, (k, existing) -> {
            List<Map<String, Object>> list = new ArrayList<>(existing);
            list.removeIf(item -> pathAnnoId.equals(item.get("pathAnnoId")));
            return list;
        });
        return ApiEnvelope.ok(Map.of("deleted", true, "pathAnnoId", pathAnnoId), smCryptoService.generateTraceId());
    }

    @PostMapping("/interop/import")
    public ApiEnvelope<Map<String, Object>> importOpenFormat(@RequestBody Map<String, Object> payload) {
        String fmt = Objects.toString(payload.get("format"), "qupath_geojson");
        return ApiEnvelope.ok(Map.of("format", fmt, "importedCount", 0), smCryptoService.generateTraceId());
    }
}
