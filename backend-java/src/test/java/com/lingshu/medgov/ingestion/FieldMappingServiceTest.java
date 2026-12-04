package com.lingshu.medgov.ingestion;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class FieldMappingServiceTest {

    private FieldMappingService service;

    @BeforeEach
    void setUp() {
        service = new FieldMappingService();
    }

    @Test
    void shouldSaveQueryAndIsolateTemplatesPerTenantAndDomain() {
        FieldMappingService.FieldMappingTemplate hospATpl = service.saveTemplate(
                "HOSP_A",
                "卫宁住院主表映射",
                "HIS",
                "V_HIS_INPATIENT",
                Map.of("ZYH", "visit_occurrence_id", "BRID", "person_id")
        );
        FieldMappingService.FieldMappingTemplate hospALis = service.saveTemplate(
                "HOSP_A",
                "LIS检验明细映射",
                "LIS",
                "lis_export.csv",
                Map.of("JYXMBM", "loinc_code", "JYJG", "value_as_number")
        );
        FieldMappingService.FieldMappingTemplate hospBTpl = service.saveTemplate(
                "HOSP_B",
                "东华住院主表映射",
                "HIS",
                "V_HIS_INPATIENT",
                Map.of("ADM_NO", "visit_occurrence_id")
        );

        assertNotNull(hospATpl.templateId());
        assertEquals(2, service.listTemplates("HOSP_A", null).size());
        assertEquals(1, service.listTemplates("HOSP_A", "LIS").size());
        assertEquals(hospALis.templateId(), service.listTemplates("HOSP_A", "LIS").get(0).templateId());
        assertEquals(1, service.listTemplates("HOSP_B", "HIS").size());
        assertEquals("ADM_NO", hospBTpl.columnToCdmField().keySet().iterator().next());

        // 同租户同源名重复保存执行幂等更新并保留 templateId
        FieldMappingService.FieldMappingTemplate updated = service.saveTemplate(
                "HOSP_A",
                "卫宁住院主表映射v2",
                "HIS",
                "v_his_inpatient",
                Map.of("ZYH", "visit_occurrence_id", "BRID", "person_id", "KSMC", "dept_std_name")
        );
        assertEquals(hospATpl.templateId(), updated.templateId());
        assertEquals(3, updated.columnToCdmField().size());
        assertEquals(1, service.listTemplates("HOSP_B", null).size());
    }

    @Test
    void shouldResolveColumnsAndGenerateSuggestionsForUnmappedColumns() {
        service.saveTemplate(
                "HOSP_A",
                "住院离线CSV模板",
                "HIS",
                "his_visit_2026.csv",
                Map.of("ZYH", "visit_occurrence_id", "BRID", "person_id")
        );

        FieldMappingService.MappingResolutionResult resolution = service.resolveColumns(
                "HOSP_A",
                "his_visit_2026.csv",
                "HIS",
                List.of("ZYH", "brid", "primary_icd10_name", "ZDBM", "extra_dept_tag", "custom_ext_foo")
        );

        assertNotNull(resolution.templateId());
        assertEquals(2, resolution.mappedColumns().size());
        assertEquals("visit_occurrence_id", resolution.mappedColumns().get("ZYH"));
        assertEquals("person_id", resolution.mappedColumns().get("brid"));

        assertEquals(
                List.of("primary_icd10_name", "ZDBM", "extra_dept_tag", "custom_ext_foo"),
                resolution.unmappedColumns()
        );
        assertEquals(4, resolution.suggestions().size());

        Map<String, FieldMappingService.MappingSuggestion> byCol = resolution.suggestions().stream()
                .collect(java.util.stream.Collectors.toMap(
                        FieldMappingService.MappingSuggestion::sourceColumn,
                        s -> s
                ));

        // 1. 标准 CDM 同名列直接高置信推荐
        assertEquals("primary_icd10_name", byCol.get("primary_icd10_name").suggestedCdmField());
        assertTrue(byCol.get("primary_icd10_name").confidence() >= 0.95);

        // 2. 医院常用拼音别名精确命中
        assertEquals("primary_icd10_code", byCol.get("ZDBM").suggestedCdmField());
        assertTrue(byCol.get("ZDBM").confidence() >= 0.85);

        // 3. 含关键词次级模糊推荐
        assertEquals("dept_std_name", byCol.get("extra_dept_tag").suggestedCdmField());
        assertTrue(byCol.get("extra_dept_tag").confidence() >= 0.70);

        // 4. 无法识别的自定义扩展列给出人工映射提示
        assertNull(byCol.get("custom_ext_foo").suggestedCdmField());
        assertEquals(0.0, byCol.get("custom_ext_foo").confidence());
        assertTrue(byCol.get("custom_ext_foo").reason().contains("未识别列"));
    }
}
