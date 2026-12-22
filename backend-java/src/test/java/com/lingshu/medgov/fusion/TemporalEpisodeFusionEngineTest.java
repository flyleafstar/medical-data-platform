package com.lingshu.medgov.fusion;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.time.LocalDate;
import java.util.List;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

class TemporalEpisodeFusionEngineTest {

  private TemporalEpisodeFusionEngine engine;

  @BeforeEach
  void setUp() {
    engine = new TemporalEpisodeFusionEngine();
  }

  @Test
  void shouldUseExactApplyKeyWithFullConfidenceWhenAllMatchedByVisitId() {
    TemporalEpisodeFusionEngine.ClinicalAnchorVisit anchor =
        new TemporalEpisodeFusionEngine.ClinicalAnchorVisit(
            "EMPI_001",
            "VST_20260318_01",
            LocalDate.of(2026, 3, 18),
            "C34.101",
            "右肺上叶恶性肿瘤",
            "RIGHT");

    List<TemporalEpisodeFusionEngine.CandidateModalityItem> candidates =
        List.of(
            new TemporalEpisodeFusionEngine.CandidateModalityItem(
                "LIS_101",
                "EMPI_001",
                "LIS",
                "VST_20260318_01",
                LocalDate.of(2026, 3, 17),
                null,
                "癌胚抗原 CEA"),
            new TemporalEpisodeFusionEngine.CandidateModalityItem(
                "PACS_101",
                "EMPI_001",
                "PACS",
                "VST_20260318_01",
                LocalDate.of(2026, 2, 1),
                "RIGHT",
                "术前胸部薄层 CT"));

    TemporalEpisodeFusionEngine.FusedEpisodeResult result =
        engine.fusePatientEpisode(anchor, candidates, 14, 7);

    assertEquals("EXACT_APPLY_NO", result.alignmentMethod());
    assertEquals(100.0, result.alignmentConfidence());
    assertEquals(2, result.boundItems().size());
    assertTrue(result.crossModalConflicts().isEmpty());
  }

  @Test
  void shouldFallbackToTemporalWindowWithinBoundsAndExcludeCrossPatient() {
    TemporalEpisodeFusionEngine.ClinicalAnchorVisit anchor =
        new TemporalEpisodeFusionEngine.ClinicalAnchorVisit(
            "EMPI_001",
            "VST_20260318_01",
            LocalDate.of(2026, 3, 18),
            "I21.001",
            "急性前壁心肌梗死",
            "LEFT");

    List<TemporalEpisodeFusionEngine.CandidateModalityItem> candidates =
        List.of(
            // 边界 -14 天：命中
            new TemporalEpisodeFusionEngine.CandidateModalityItem(
                "PACS_IN_PRE",
                "EMPI_001",
                "PACS",
                null,
                LocalDate.of(2026, 3, 4),
                "LEFT",
                "冠脉 CTA"),
            // 边界 +7 天：命中
            new TemporalEpisodeFusionEngine.CandidateModalityItem(
                "LIS_IN_POST", "EMPI_001", "LIS", null, LocalDate.of(2026, 3, 25), null, "肌钙蛋白复查"),
            // -15 天：超窗排除
            new TemporalEpisodeFusionEngine.CandidateModalityItem(
                "PACS_OUT_PRE",
                "EMPI_001",
                "PACS",
                null,
                LocalDate.of(2026, 3, 3),
                "LEFT",
                "超窗早期检查"),
            // +8 天：超窗排除
            new TemporalEpisodeFusionEngine.CandidateModalityItem(
                "LIS_OUT_POST", "EMPI_001", "LIS", null, LocalDate.of(2026, 3, 26), null, "超窗随访检验"),
            // 不同患者即使 visitId 相同也应排除
            new TemporalEpisodeFusionEngine.CandidateModalityItem(
                "OTHER_PAT",
                "EMPI_999",
                "EMR",
                "VST_20260318_01",
                LocalDate.of(2026, 3, 18),
                "LEFT",
                "他院或他患记录"));

    TemporalEpisodeFusionEngine.FusedEpisodeResult result =
        engine.fusePatientEpisode(anchor, candidates, 14, 7);

    assertEquals("TEMPORAL_WINDOW", result.alignmentMethod());
    assertEquals(0.0, result.alignmentConfidence());
    assertEquals(2, result.boundItems().size());
    assertEquals(
        List.of("PACS_IN_PRE", "LIS_IN_POST"),
        result.boundItems().stream()
            .map(TemporalEpisodeFusionEngine.CandidateModalityItem::itemId)
            .toList());
    assertTrue(result.crossModalConflicts().isEmpty());
  }

  @Test
  void shouldDetectCrossModalLateralityConflictWhileAllowingBilateral() {
    TemporalEpisodeFusionEngine.ClinicalAnchorVisit anchor =
        new TemporalEpisodeFusionEngine.ClinicalAnchorVisit(
            "EMPI_002",
            "VST_20260320_02",
            LocalDate.of(2026, 3, 20),
            "C34.102",
            "左肺上叶恶性肿瘤",
            "LEFT");

    List<TemporalEpisodeFusionEngine.CandidateModalityItem> candidates =
        List.of(
            new TemporalEpisodeFusionEngine.CandidateModalityItem(
                "PACS_RIGHT_CONFLICT",
                "EMPI_002",
                "PACS",
                "VST_20260320_02",
                LocalDate.of(2026, 3, 19),
                "RIGHT",
                "胸部CT提示右肺上叶结节"),
            new TemporalEpisodeFusionEngine.CandidateModalityItem(
                "EMR_BILATERAL_OK",
                "EMPI_002",
                "EMR",
                "VST_20260320_02",
                LocalDate.of(2026, 3, 20),
                "BILATERAL",
                "双肺多发微小结节"),
            new TemporalEpisodeFusionEngine.CandidateModalityItem(
                "LIS_NULL_LAT",
                "EMPI_002",
                "LIS",
                "VST_20260320_02",
                LocalDate.of(2026, 3, 20),
                null,
                "血常规"));

    TemporalEpisodeFusionEngine.FusedEpisodeResult result =
        engine.fusePatientEpisode(anchor, candidates, 14, 7);

    assertEquals(3, result.boundItems().size());
    assertEquals(1, result.crossModalConflicts().size());
    assertTrue(result.crossModalConflicts().get(0).contains("CROSS-LATERALITY-CONFLICT"));
    assertTrue(result.crossModalConflicts().get(0).contains("PACS_RIGHT_CONFLICT"));
  }

  @Test
  void mustNotUseTimeWindowToOverrideKnownDifferentVisitKey() {
    var anchor =
        new TemporalEpisodeFusionEngine.ClinicalAnchorVisit(
            "P1", "VISIT_A", LocalDate.of(2026, 1, 1), "", "", null);
    var candidate =
        new TemporalEpisodeFusionEngine.CandidateModalityItem(
            "I1", "P1", "LIS", "VISIT_B", LocalDate.of(2026, 1, 1), null, "another visit");
    var result = engine.fusePatientEpisode(anchor, List.of(candidate), 14, 7);
    assertTrue(result.boundItems().isEmpty());
    assertEquals(0.0, result.alignmentConfidence());
  }
}
