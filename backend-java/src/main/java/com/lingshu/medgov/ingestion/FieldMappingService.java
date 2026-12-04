package com.lingshu.medgov.ingestion;

import org.springframework.stereotype.Service;

import java.time.Instant;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

/**
 * 租户级字段映射模板管理与未映射列智能提示服务.
 * 用于对接不同医院 HIS/LIS/EMR/PACS 厂商表结构或离线 CSV/Excel 列名至平台标准 CDM 字段.
 */
@Service
public class FieldMappingService {

    private static final Set<String> VALID_DOMAINS = Set.of("HIS", "LIS", "EMR", "PACS");

    /**
     * 标准 CDM 字段名集合 (对齐 Apache Doris lingshu_multimodal_cdr 核心字段).
     */
    private static final Set<String> STANDARD_CDM_FIELDS = Set.of(
            "person_id",
            "visit_occurrence_id",
            "admit_date_shifted",
            "discharge_date_shifted",
            "dept_std_name",
            "primary_icd10_code",
            "primary_icd10_name",
            "loinc_code",
            "loinc_std_name",
            "value_as_number",
            "unit_std",
            "abnormal_flag",
            "study_instance_uid",
            "series_instance_uid",
            "modality_code",
            "body_part_std_name",
            "laterality_std",
            "deid_clean_text"
    );

    /**
     * 归一化源列名 -> 标准 CDM 字段别名词典.
     */
    private static final Map<String, String> ALIAS_TO_CDM_FIELD;

    /**
     * 按关键词词根进行次级模糊提示的有序规则列表.
     */
    private static final List<Map.Entry<String, String>> KEYWORD_HINTS;

    static {
        Map<String, String> aliases = new LinkedHashMap<>();
        registerAliases(aliases, "person_id",
                "patid", "patientid", "empi", "brid", "hzid", "patno", "患者id", "病人id", "主索引", "患者主索引");
        registerAliases(aliases, "visit_occurrence_id",
                "visitid", "visitno", "zyh", "mzh", "inpatientno", "outpatientno", "applyno", "accessionno",
                "住院号", "门诊号", "就诊号", "申请单号", "检查号");
        registerAliases(aliases, "admit_date_shifted",
                "admitdate", "admissiondate", "admissiontime", "rysj", "ryrq", "visitdate", "入院日期", "入院时间", "就诊日期");
        registerAliases(aliases, "discharge_date_shifted",
                "dischargedate", "dischargetime", "cysj", "cyrq", "出院日期", "出院时间");
        registerAliases(aliases, "dept_std_name",
                "deptname", "department", "departmentname", "ksmc", "ks", "科室", "科室名称", "就诊科室");
        registerAliases(aliases, "primary_icd10_code",
                "icd10", "icdcode", "diagcode", "zdbm", "maindiagcode", "主诊断编码", "诊断编码", "疾病编码");
        registerAliases(aliases, "primary_icd10_name",
                "diagname", "zdmc", "primarydiagnosis", "maindiagnosis", "diagnosis", "主诊断", "诊断名称");
        registerAliases(aliases, "loinc_code",
                "itemcode", "labcode", "loinc", "jyxmbm", "testcode", "检验项目编码", "项目编码");
        registerAliases(aliases, "loinc_std_name",
                "itemname", "labname", "jyxmmc", "testname", "检验项目", "检验名称", "项目名称");
        registerAliases(aliases, "value_as_number",
                "resultval", "resultvalue", "labvalue", "jyjg", "numericvalue", "检验结果", "定量结果", "测定值");
        registerAliases(aliases, "unit_std",
                "unit", "jydw", "resultunit", "单位", "检验单位");
        registerAliases(aliases, "abnormal_flag",
                "abnflag", "flag", "ycbz", "异常标志", "危急值标志");
        registerAliases(aliases, "study_instance_uid",
                "studyuid", "studyinstanceuid", "检查uid");
        registerAliases(aliases, "series_instance_uid",
                "seriesuid", "seriesinstanceuid", "序列uid");
        registerAliases(aliases, "modality_code",
                "modality", "devicetype", "equipment", "检查设备", "影像模态");
        registerAliases(aliases, "body_part_std_name",
                "bodypart", "anatomicpart", "jcbw", "检查部位", "解剖部位");
        registerAliases(aliases, "laterality_std",
                "laterality", "side", "anatomyside", "侧别", "左右侧别", "解剖侧别");
        registerAliases(aliases, "deid_clean_text",
                "emrtext", "notetext", "reporttext", "clinicaltext", "病历内容", "病历文本", "报告内容", "影像所见");
        ALIAS_TO_CDM_FIELD = Collections.unmodifiableMap(aliases);

        KEYWORD_HINTS = List.of(
                Map.entry("icd", "primary_icd10_code"),
                Map.entry("diag", "primary_icd10_name"),
                Map.entry("诊断", "primary_icd10_name"),
                Map.entry("patient", "person_id"),
                Map.entry("患者", "person_id"),
                Map.entry("visit", "visit_occurrence_id"),
                Map.entry("住院", "visit_occurrence_id"),
                Map.entry("loinc", "loinc_code"),
                Map.entry("检验", "loinc_std_name"),
                Map.entry("unit", "unit_std"),
                Map.entry("单位", "unit_std"),
                Map.entry("laterality", "laterality_std"),
                Map.entry("侧别", "laterality_std"),
                Map.entry("modality", "modality_code"),
                Map.entry("dept", "dept_std_name"),
                Map.entry("科室", "dept_std_name"),
                Map.entry("report", "deid_clean_text"),
                Map.entry("病历", "deid_clean_text")
        );
    }

    public record FieldMappingTemplate(
            String templateId,
            String tenantId,
            String templateName,
            String sourceDomain,
            String sourceName,
            Map<String, String> columnToCdmField,
            Instant updatedAt
    ) {}

    public record MappingSuggestion(
            String sourceColumn,
            String suggestedCdmField,
            double confidence,
            String reason
    ) {}

    public record MappingResolutionResult(
            String templateId,
            String sourceName,
            Map<String, String> mappedColumns,
            List<String> unmappedColumns,
            List<MappingSuggestion> suggestions
    ) {}

    /**
     * 租户隔离映射模板仓库: tenantId -> (normalizedSourceName -> template).
     */
    private final Map<String, Map<String, FieldMappingTemplate>> tenantTemplates = new ConcurrentHashMap<>();

    public FieldMappingTemplate saveTemplate(
            String tenantId,
            String templateName,
            String sourceDomain,
            String sourceName,
            Map<String, String> columnToCdmField
    ) {
        String cleanTenant = requireNonBlank(tenantId, "tenantId 不能为空");
        String cleanSourceName = requireNonBlank(sourceName, "sourceName (源文件名或表名) 不能为空");
        String cleanTemplateName = (templateName == null || templateName.isBlank())
                ? cleanSourceName + "_mapping"
                : templateName.trim();
        String normalizedDomain = normalizeDomain(sourceDomain);

        if (columnToCdmField == null || columnToCdmField.isEmpty()) {
            throw new IllegalArgumentException("columnToCdmField 映射配置不能为空");
        }

        Map<String, String> sanitizedMap = new LinkedHashMap<>();
        for (Map.Entry<String, String> entry : columnToCdmField.entrySet()) {
            String srcCol = requireNonBlank(entry.getKey(), "源列名不能为空");
            String cdmField = requireNonBlank(entry.getValue(), "目标标准 CDM 字段名不能为空");
            sanitizedMap.put(srcCol, cdmField);
        }

        String sourceKey = cleanSourceName.toLowerCase(Locale.ROOT);
        Map<String, FieldMappingTemplate> repo = tenantTemplates.computeIfAbsent(
                cleanTenant, k -> new ConcurrentHashMap<>()
        );

        FieldMappingTemplate existing = repo.get(sourceKey);
        String templateId = (existing != null)
                ? existing.templateId()
                : "MAP_" + UUID.randomUUID().toString().replace("-", "").substring(0, 10).toUpperCase(Locale.ROOT);

        FieldMappingTemplate saved = new FieldMappingTemplate(
                templateId,
                cleanTenant,
                cleanTemplateName,
                normalizedDomain,
                cleanSourceName,
                Collections.unmodifiableMap(sanitizedMap),
                Instant.now()
        );
        repo.put(sourceKey, saved);
        return saved;
    }

    public List<FieldMappingTemplate> listTemplates(String tenantId, String sourceDomain) {
        String cleanTenant = requireNonBlank(tenantId, "tenantId 不能为空");
        Map<String, FieldMappingTemplate> repo = tenantTemplates.get(cleanTenant);
        if (repo == null || repo.isEmpty()) {
            return List.of();
        }
        String domainFilter = (sourceDomain == null || sourceDomain.isBlank())
                ? null
                : normalizeDomain(sourceDomain);

        return repo.values().stream()
                .filter(tpl -> domainFilter == null || domainFilter.equals(tpl.sourceDomain()))
                .sorted(Comparator.comparing(FieldMappingTemplate::updatedAt).reversed()
                        .thenComparing(FieldMappingTemplate::sourceName))
                .toList();
    }

    public Optional<FieldMappingTemplate> findTemplateBySource(String tenantId, String sourceName) {
        if (tenantId == null || tenantId.isBlank() || sourceName == null || sourceName.isBlank()) {
            return Optional.empty();
        }
        Map<String, FieldMappingTemplate> repo = tenantTemplates.get(tenantId.trim());
        if (repo == null) {
            return Optional.empty();
        }
        return Optional.ofNullable(repo.get(sourceName.trim().toLowerCase(Locale.ROOT)));
    }

    /**
     * 对未映射的源列名生成标准 CDM 映射建议与提示说明.
     */
    public List<MappingSuggestion> suggestUnmappedColumns(String sourceDomain, Collection<String> unmappedColumns) {
        if (unmappedColumns == null || unmappedColumns.isEmpty()) {
            return List.of();
        }
        List<MappingSuggestion> results = new ArrayList<>(unmappedColumns.size());
        for (String rawColumn : unmappedColumns) {
            if (rawColumn == null || rawColumn.isBlank()) {
                continue;
            }
            String col = rawColumn.trim();
            results.add(inferSingleColumn(sourceDomain, col));
        }
        return List.copyOf(results);
    }

    /**
     * 结合租户已有映射模板解析输入列列表，拆分已映射列与未映射列，并为未映射列生成映射提示.
     */
    public MappingResolutionResult resolveColumns(
            String tenantId,
            String sourceName,
            String sourceDomain,
            List<String> incomingColumns
    ) {
        Optional<FieldMappingTemplate> templateOpt = findTemplateBySource(tenantId, sourceName);
        Map<String, String> lowerCaseTemplateIndex = new LinkedHashMap<>();
        String templateId = null;
        if (templateOpt.isPresent()) {
            FieldMappingTemplate template = templateOpt.get();
            templateId = template.templateId();
            for (Map.Entry<String, String> entry : template.columnToCdmField().entrySet()) {
                lowerCaseTemplateIndex.put(entry.getKey().toLowerCase(Locale.ROOT), entry.getValue());
            }
        }

        Map<String, String> mapped = new LinkedHashMap<>();
        List<String> unmapped = new ArrayList<>();

        if (incomingColumns != null) {
            for (String rawCol : incomingColumns) {
                if (rawCol == null || rawCol.isBlank()) {
                    continue;
                }
                String col = rawCol.trim();
                String target = lowerCaseTemplateIndex.get(col.toLowerCase(Locale.ROOT));
                if (target != null) {
                    mapped.put(col, target);
                } else if (!unmapped.contains(col)) {
                    unmapped.add(col);
                }
            }
        }

        List<MappingSuggestion> suggestions = suggestUnmappedColumns(sourceDomain, unmapped);
        return new MappingResolutionResult(
                templateId,
                sourceName,
                Collections.unmodifiableMap(mapped),
                List.copyOf(unmapped),
                suggestions
        );
    }

    private MappingSuggestion inferSingleColumn(String sourceDomain, String col) {
        String lower = col.toLowerCase(Locale.ROOT);
        if (STANDARD_CDM_FIELDS.contains(lower)) {
            return new MappingSuggestion(
                    col,
                    lower,
                    0.98,
                    "列名与平台标准 CDM 字段完全一致，建议直接确认映射"
            );
        }

        String normalized = normalizeToken(col);
        String exactAlias = ALIAS_TO_CDM_FIELD.get(normalized);
        if (exactAlias != null) {
            return new MappingSuggestion(
                    col,
                    exactAlias,
                    0.90,
                    String.format("命中医疗数据标准别名库 [%s -> %s]", col, exactAlias)
            );
        }

        for (Map.Entry<String, String> hint : KEYWORD_HINTS) {
            if (normalized.contains(hint.getKey())) {
                return new MappingSuggestion(
                        col,
                        hint.getValue(),
                        0.72,
                        String.format("基于关键词 [%s] 推断映射至 [%s]，建议人工复核", hint.getKey(), hint.getValue())
                );
            }
        }

        String domainNote = (sourceDomain == null || sourceDomain.isBlank()) ? "通用" : sourceDomain.toUpperCase(Locale.ROOT);
        return new MappingSuggestion(
                col,
                null,
                0.0,
                String.format("[%s] 域未识别列 [%s]，请人工指定标准 CDM 字段或归入扩展载荷 payload_json", domainNote, col)
        );
    }

    private static void registerAliases(Map<String, String> target, String cdmField, String... aliases) {
        for (String alias : aliases) {
            target.put(normalizeToken(alias), cdmField);
        }
    }

    private static String normalizeToken(String raw) {
        return raw.trim()
                .toLowerCase(Locale.ROOT)
                .replace("_", "")
                .replace("-", "")
                .replace(" ", "");
    }

    private static String normalizeDomain(String domain) {
        if (domain == null || domain.isBlank()) {
            return "HIS";
        }
        String upper = domain.trim().toUpperCase(Locale.ROOT);
        if (!VALID_DOMAINS.contains(upper)) {
            throw new IllegalArgumentException("不支持的模态域: " + domain + "，合法值为 " + VALID_DOMAINS);
        }
        return upper;
    }

    private static String requireNonBlank(String val, String message) {
        if (val == null || val.isBlank()) {
            throw new IllegalArgumentException(message);
        }
        return val.trim();
    }
}
