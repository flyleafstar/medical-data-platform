package com.lingshu.medgov.ingestion;

import org.springframework.stereotype.Component;

import java.time.LocalDateTime;
import java.util.Map;

/**
 * 双通道统一贴源分发器 (Unified Staging Dispatcher).
 * 核心设计原则：无论是【对接医院既有数据中台/备库】还是【离线批量导入 CSV/XML/PDF/DICOM 压缩包】，
 * 均在此层标准化为 StagingEvent 写入 Apache Doris ods_unified_staging_event，使下游治理与融合引擎 100% 复用。
 */
@Component
public class UnifiedStagingDispatcher {

    public enum ChannelSource {
        MIDDLE_PLATFORM,     // 对接医院既有数据中台 (Hive/Doris/CDR视图/ESB总线)
        DB_READONLY_REPLICA, // 直连 HIS/LIS/PACS 只读备库双水位线增量
        OFFLINE_PACKAGE_ZIP  // 科室或多中心离线导入包 (CSV/Excel + CDA/PDF + DICOM目录)
    }

    public enum ModalityDomain {
        HIS, LIS, EMR, PACS
    }

    public record StagingEvent(
            String tenantId,
            String stagingEventId,
            ChannelSource channelSource,
            ModalityDomain sourceDomain,
            String sourceTableOrPackage,
            String rawPatientKey,
            String rawVisitOrAccessionNo,
            LocalDateTime eventTimeRaw,
            Map<String, Object> payload,
            String binaryObjectUri // 针对 PACS DICOM 序列或扫描 PDF 指向 SeaweedFS S3 URI
    ) {}

    public StagingEvent normalizeFromMiddlePlatform(
            String tenantId,
            ModalityDomain domain,
            String viewName,
            String rawPatId,
            String visitNo,
            LocalDateTime eventTime,
            Map<String, Object> rowMap
    ) {
        String eventId = "MP_" + domain.name() + "_" + visitNo + "_" + System.nanoTime();
        return new StagingEvent(
                tenantId, eventId, ChannelSource.MIDDLE_PLATFORM, domain,
                viewName, rawPatId, visitNo, eventTime, rowMap, null
        );
    }

    public StagingEvent normalizeFromReadonlyReplica(
            String tenantId,
            ModalityDomain domain,
            String sourceTable,
            String rawPatId,
            String visitNo,
            LocalDateTime eventTime,
            Map<String, Object> rowMap
    ) {
        String eventId = "DB_" + domain.name() + "_" + visitNo + "_" + System.nanoTime();
        return new StagingEvent(
                tenantId, eventId, ChannelSource.DB_READONLY_REPLICA, domain,
                sourceTable, rawPatId, visitNo, eventTime, rowMap, null
        );
    }

    public StagingEvent normalizeFromOfflineImport(
            String tenantId,
            String batchId,
            ModalityDomain domain,
            String rawPatId,
            String accessionNoOrNull,
            LocalDateTime inferredTime,
            Map<String, Object> parsedMeta,
            String s3ObjectUri
    ) {
        String eventId = "IMP_" + batchId + "_" + domain.name() + "_" + System.nanoTime();
        return new StagingEvent(
                tenantId, eventId, ChannelSource.OFFLINE_PACKAGE_ZIP, domain,
                batchId, rawPatId, accessionNoOrNull, inferredTime, parsedMeta, s3ObjectUri
        );
    }
}
