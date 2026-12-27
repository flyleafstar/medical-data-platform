"""Longitudinal studies keep source-relative clocks, not artificial admission dates."""

from collections import defaultdict
import random


def partitions(membership):
    """Split once on stable source IDs. Never persist the source IDs or re-split filtered subsets."""
    strata = defaultdict(list)
    for pid, groups in membership.items():
        if not groups:
            raise ValueError("未找到患者的样本病种")
        strata["NSCLC" if "NSCLC" in groups else min(groups)].append(pid)
    result = {}
    for group, members in strata.items():
        keys = sorted(members)
        random.Random("2026/" + group).shuffle(keys)
        train, val = round(len(keys) * 0.7), round(len(keys) * 0.15)
        for i, key in enumerate(keys):
            result[key] = "TRAIN" if i < train else "VAL" if i < train + val else "TEST"
    return result


SCHEMA = """
CREATE TABLE IF NOT EXISTS oncology_sources (
    tenant_id TEXT PRIMARY KEY REFERENCES workspaces(tenant_id),
    study TEXT NOT NULL CHECK (study IN ('msk', 'ispy')),
    batch_id TEXT NOT NULL REFERENCES import_batches(batch_id),
    stats TEXT NOT NULL,
    evidence_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS oncology_patients (
    tenant_id TEXT NOT NULL REFERENCES workspaces(tenant_id),
    ref TEXT NOT NULL,
    sex TEXT NOT NULL,
    age_band TEXT NOT NULL,
    stage TEXT NOT NULL,
    outcome TEXT NOT NULL,
    event_count INTEGER NOT NULL,
    labels INTEGER NOT NULL,
    has_diagnosis INTEGER NOT NULL,
    has_drug INTEGER NOT NULL,
    has_surgery INTEGER NOT NULL,
    has_radiation INTEGER NOT NULL,
    has_assessment INTEGER NOT NULL,
    has_path INTEGER NOT NULL,
    followups INTEGER NOT NULL,
    has_all_phases INTEGER NOT NULL,
    issues TEXT NOT NULL,
    payload BLOB NOT NULL,
    partition TEXT NOT NULL CHECK(partition IN ('TRAIN','VAL','TEST')),
    PRIMARY KEY (tenant_id, ref)
);
-- Keep directory reads off the pages containing the compressed clinical timelines and frame digests.
CREATE INDEX IF NOT EXISTS oncology_patient_list ON oncology_patients(
    tenant_id,ref,sex,age_band,stage,outcome,event_count,has_diagnosis,has_assessment,
    has_surgery,has_drug,has_radiation,has_path,followups,issues,has_all_phases);
CREATE TABLE IF NOT EXISTS oncology_segments (
    tenant_id TEXT NOT NULL,
    ref TEXT NOT NULL,
    sample TEXT NOT NULL,
    content BLOB NOT NULL,
    PRIMARY KEY (tenant_id,ref,sample),
    FOREIGN KEY (tenant_id,ref) REFERENCES oncology_patients(tenant_id,ref) DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE IF NOT EXISTS oncology_members (
    tenant_id TEXT NOT NULL,
    ref TEXT NOT NULL,
    cohort TEXT NOT NULL,
    subtype TEXT NOT NULL,
    genes TEXT NOT NULL,
    PRIMARY KEY (tenant_id, ref, cohort),
    FOREIGN KEY (tenant_id,ref) REFERENCES oncology_patients(tenant_id,ref)
);
CREATE INDEX IF NOT EXISTS oncology_members_by_cohort ON oncology_members(tenant_id,cohort,ref);
CREATE TABLE IF NOT EXISTS oncology_facets (
    tenant_id TEXT NOT NULL,
    ref TEXT NOT NULL,
    field TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY(tenant_id,ref,field,value),
    FOREIGN KEY (tenant_id,ref) REFERENCES oncology_patients(tenant_id,ref)
);
CREATE INDEX IF NOT EXISTS oncology_facets_by_value ON oncology_facets(tenant_id,field,value,ref);
CREATE TABLE IF NOT EXISTS oncology_series (
    tenant_id TEXT NOT NULL,
    ref TEXT NOT NULL,
    series_key TEXT NOT NULL,
    exam TEXT NOT NULL,
    phase TEXT NOT NULL,
    modality TEXT NOT NULL,
    sequence TEXT NOT NULL,
    instances INTEGER NOT NULL,
    archive TEXT NOT NULL,
    checksum TEXT NOT NULL,
    frame_hashes BLOB NOT NULL,
    frames INTEGER NOT NULL,
    rows INTEGER NOT NULL,
    cols INTEGER NOT NULL,
    layout TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(tenant_id, series_key),
    FOREIGN KEY (tenant_id,ref) REFERENCES oncology_patients(tenant_id,ref)
);
CREATE INDEX IF NOT EXISTS oncology_series_by_patient ON oncology_series(tenant_id,ref);
CREATE INDEX IF NOT EXISTS oncology_series_list ON oncology_series(
    tenant_id,ref,phase,series_key,modality,sequence,instances);
"""

COHORTS = {
    "NSCLC": "非小细胞肺癌", "BREAST": "乳腺癌", "COLON": "结直肠癌",
    "PROSTATE": "前列腺癌", "PANCREAS": "胰腺癌", "ISPY": "乳腺癌 · I-SPY 1",
}
CANCER_TYPES = {
    "Non-Small Cell Lung Cancer": "NSCLC", "Breast Cancer": "BREAST", "Colorectal Cancer": "COLON",
    "Prostate Cancer": "PROSTATE", "Pancreatic Cancer": "PANCREAS",
}
STUDIES = {
    "msk": {"name": "MSK-CHORD", "cohort": "NSCLC", "license": "CC BY-NC-ND 4.0",
            "citation": "Jee et al. Nature (2024). DOI 10.1038/s41586-024-08167-5",
            "url": "https://www.cbioportal.org/study/summary?id=msk_chord_2024",
            "clock": "患者内相对日。0 为首份样本测序基准，负值表示此前。生存时间另以月计。"},
    "ispy": {"name": "I-SPY 1", "cohort": "ISPY", "license": "CC BY 3.0",
             "citation": "Newitt, Hylton et al., TCIA (2016). DOI 10.7937/K9/TCIA.2016.HdHpgJLK",
             "url": "https://www.cancerimagingarchive.net/collection/ispy1/",
             "clock": "T1 至 T4 是试验阶段。RFS 从新辅助治疗开始计日，生存随访从入组计日。"},
}
# Each event is an array with a stable position per source and patient.
# The first element is START_DATE for MSK, never an inferred absolute date.
EVENTS = {
    "diagnosis": ("诊断登记", "DX_DESCRIPTION AJCC CLINICAL_GROUP PATH_GROUP STAGE_CDM_DERIVED SUMMARY"),
    "specimen_surgery": ("样本采集", "SAMPLE_ID SEQ_DATE"),
    "specimen": ("样本测序", "SAMPLE_ID"),
    "surgery": ("手术及取样记录", "SUBTYPE"),
    "treatment": ("药物治疗", "STOP_DATE SUBTYPE AGENT RX_INVESTIGATIVE FLAG_OROTOPICAL"),
    "radiation": ("放射治疗", "SUBTYPE"),
    "prior_meds": ("既往用药评估", "PRIOR_MED_TO_MSK Treatment_TYPE INFERRED_TX_PROB"),
    "performance_status": ("体能状态", "ECOG"),
    "pdl1": ("PD-L1 检测", "PDL1_POSITIVE SOURCE"),
    "mmr": ("错配修复检测", "MMR_ABSENT"),
    "gleason": ("Gleason 评分", "GLEASON_SCORE SOURCE"),
    "cea_labs": ("CEA 检验", "RESULT LR_UNIT_MEASURE"),
    "psa_labs": ("PSA 检验", "RESULT LR_UNIT_MEASURE"),
    "ca_15-3_labs": ("CA 15-3 检验", "RESULT LR_UNIT_MEASURE"),
    "ca_19-9_labs": ("CA 19-9 检验", "RESULT LR_UNIT_MEASURE"),
    "cancer_presence": ("肿瘤存在评估 · NLP", "HAS_CANCER PROCEDURE_TYPE NLP_HAS_CANCER_PROBABILITY"),
    "tumor_sites": ("肿瘤部位 · NLP", "TUMOR_SITE SOURCE_SPECIFIC"),
    "progression": ("进展评估 · NLP", "PROGRESSION PROCEDURE_TYPE NLP_PROGRESSION_PROBABILITY"),
}
ISPY_EVENTS = {
    "mr": ("MRI 检查", "EXAM SERIES INSTANCES"),
    "diameter": ("MRI 病灶长径", "MM"),
    "pathology": ("术后病理", "PCR RCB_CLASS"),
    "followup": ("生存随访", "RFS_DAYS RFS_EVENT SURVIVAL_DAYS STATUS"),
}
PHASES = ("T1", "T2", "T3", "T4")


def schema_for(study):
    events = EVENTS if study == "msk" else ISPY_EVENTS
    return {k: {"title": title, "fields": ["DAY" if study == "msk" else "PHASE", *fields.split()]}
            for k, (title, fields) in events.items()}
