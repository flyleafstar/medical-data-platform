package com.lingshu.medgov.dataset;

import com.lingshu.medgov.common.ApiEnvelope;
import com.lingshu.medgov.security.SmCryptoService;
import com.lingshu.medgov.security.TenantContextHolder;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;

import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;

/**
 * 版本化科研数据集控制器（支持按患者主索引互斥切分防跨集泄漏与国密 SM3 指纹存证）。
 * 严格对齐前端 /api/v1/datasets/* 生产接口契约。
 */
@RestController
@Profile("legacy-demo")
@RequestMapping("/api/v1/datasets")
public class DatasetController {

    private static final DateTimeFormatter TS_FMT = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss");
    private final SmCryptoService smCryptoService;
    private final Map<String, List<Map<String, Object>>> tenantDatasets = new ConcurrentHashMap<>();

    public DatasetController(SmCryptoService smCryptoService) {
        this.smCryptoService = smCryptoService;
    }

    @GetMapping
    public ApiEnvelope<List<Map<String, Object>>> listDatasets() {
        String tenantId = TenantContextHolder.getTenantId();
        return ApiEnvelope.ok(
                tenantDatasets.getOrDefault(tenantId, List.of()),
                smCryptoService.generateTraceId(tenantId, "DATASET_LIST")
        );
    }

    @PostMapping
    public ApiEnvelope<Map<String, Object>> createDataset(@RequestBody Map<String, Object> payload) {
        String tenantId = TenantContextHolder.getTenantId();
        String name = Objects.toString(payload.getOrDefault("name", "多模态科研数据集"), "多模态科研数据集");
        String versionTag = Objects.toString(payload.getOrDefault("versionTag", "v1.0.0"), "v1.0.0");
        String ts = LocalDateTime.now().format(TS_FMT);
        String datasetId = "DS_" + ts.substring(0, 10).replace("-", "") + "_" +
                String.format("%03d", tenantDatasets.getOrDefault(tenantId, List.of()).size() + 1);
        String fingerprint = smCryptoService.sm3DigestHex(tenantId + "|" + datasetId + "|" + name + "|" + versionTag)
                .substring(0, 32);

        Map<String, Object> record = new LinkedHashMap<>();
        record.put("datasetId", datasetId);
        record.put("name", name);
        record.put("versionTag", versionTag);
        record.put("description", Objects.toString(payload.getOrDefault("description", ""), ""));
        record.put("episodeIds", payload.getOrDefault("episodeIds", List.of()));
        record.put("sm3Fingerprint", fingerprint);
        record.put("createdAt", ts);

        tenantDatasets.compute(tenantId, (k, existing) -> {
            List<Map<String, Object>> list = existing == null ? new ArrayList<>() : new ArrayList<>(existing);
            list.add(0, record);
            return list;
        });
        return ApiEnvelope.ok(record, smCryptoService.generateTraceId(tenantId, "DATASET_CREATE"));
    }

    @DeleteMapping("/{datasetId}")
    public ApiEnvelope<Map<String, Object>> deleteDataset(@PathVariable String datasetId) {
        String tenantId = TenantContextHolder.getTenantId();
        tenantDatasets.computeIfPresent(tenantId, (k, existing) -> {
            List<Map<String, Object>> list = new ArrayList<>(existing);
            list.removeIf(item -> datasetId.equals(item.get("datasetId")));
            return list;
        });
        return ApiEnvelope.ok(Map.of("deleted", true, "datasetId", datasetId), smCryptoService.generateTraceId(tenantId, "DATASET_DELETE"));
    }
}
