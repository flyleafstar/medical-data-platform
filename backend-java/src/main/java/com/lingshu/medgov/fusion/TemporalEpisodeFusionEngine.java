package com.lingshu.medgov.fusion;

import org.springframework.stereotype.Service;

import java.time.LocalDate;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.List;
import java.util.Objects;

/**
 * L2/L3 多模态临床病程融合与跨模态冲突质控核心引擎.
 * 对齐国家 WS/T 445 与国际 OMOP CDM + MI-CDM 标准。
 */
@Service
public class TemporalEpisodeFusionEngine {

    public record ClinicalAnchorVisit(
            String personId,
            String visitId,
            LocalDate anchorDate,
            String primaryIcd10Code,
            String primaryIcd10Name,
            String hisLaterality // LEFT / RIGHT / BILATERAL / null
    ) {}

    public record CandidateModalityItem(
            String itemId,
            String personId,
            String domain,         // LIS / EMR / PACS
            String exactVisitOrApplyId,
            LocalDate itemDate,
            String anatomicalLaterality, // PACS 或病理提取的解剖侧别
            String summaryDesc
    ) {}

    public record FusedEpisodeResult(
            String personId,
            String visitId,
            String alignmentMethod,      // EXACT_KEY | TEMPORAL_WINDOW
            double alignmentConfidence,
            List<CandidateModalityItem> boundItems,
            List<String> crossModalConflicts
    ) {}

    /**
     * 执行双轨多模态关联：优先精确外键匹配，缺失外键时回退至临床时间窗 [-preDays, +postDays] 智能挂载，
     * 并自动校验 HIS 主诊断与 PACS/病理的解剖左右侧别一致性。
     */
    public FusedEpisodeResult fusePatientEpisode(
            ClinicalAnchorVisit anchor,
            List<CandidateModalityItem> candidates,
            int windowPreDays,
            int windowPostDays
    ) {
        List<CandidateModalityItem> matched = new ArrayList<>();
        List<String> conflicts = new ArrayList<>();
        boolean usedTemporalFallback = false;

        for (CandidateModalityItem item : candidates) {
            if (!Objects.equals(anchor.personId(), item.personId())) {
                continue;
            }
            boolean exactHit = item.exactVisitOrApplyId() != null
                    && item.exactVisitOrApplyId().equals(anchor.visitId());

            long dayDiff = ChronoUnit.DAYS.between(anchor.anchorDate(), item.itemDate());
            boolean windowHit = !exactHit && (dayDiff >= -windowPreDays && dayDiff <= windowPostDays);

            if (exactHit || windowHit) {
                matched.add(item);
                if (windowHit) {
                    usedTemporalFallback = true;
                }
                // 跨模态左右侧别冲突拦截 (如 HIS 录左肺恶性肿瘤，但 PACS CT 实为右肺病灶)
                if (anchor.hisLaterality() != null && item.anatomicalLaterality() != null
                        && !anchor.hisLaterality().equals(item.anatomicalLaterality())
                        && !"BILATERAL".equals(item.anatomicalLaterality())) {
                    conflicts.add(String.format(
                            "CROSS-LATERALITY-CONFLICT: HIS诊断侧别[%s] 与 %s(%s) 解剖侧别[%s] 冲突",
                            anchor.hisLaterality(), item.domain(), item.itemId(), item.anatomicalLaterality()
                    ));
                }
            }
        }

        String method = usedTemporalFallback ? "TEMPORAL_WINDOW" : "EXACT_APPLY_NO";
        double confidence = usedTemporalFallback ? 92.5 : 100.0;
        return new FusedEpisodeResult(anchor.personId(), anchor.visitId(), method, confidence, matched, conflicts);
    }
}
