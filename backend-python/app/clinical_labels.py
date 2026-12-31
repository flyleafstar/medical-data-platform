"""浏览用中文名称。保留原码、原名、分组键和标准映射。"""
import csv
from pathlib import Path

from app.mapping_library import MODALITIES

with Path(__file__).with_name("mimic_labels.csv").open(encoding="utf-8", newline="") as _file:
    MIMIC = {r["itemid"]: (r["label"], r["zh"]) for r in csv.DictReader(_file)}

# HL7 R4 示例血常规中，白细胞分类的百分比和绝对计数共用英文原名。
CBC = {
    "718-7": ("Haemoglobin", "血红蛋白"), "789-8": ("Red Cell Count", "红细胞计数"),
    "4544-3": ("Haematocrit", "红细胞压积"), "787-2": ("Mean Cell Volume", "平均红细胞体积"),
    "785-6": ("Mean Cell Haemoglobin", "平均红细胞血红蛋白量"),
    "777-3": ("Platelet Count", "血小板计数"), "6690-2": ("White Cell Count", "白细胞计数"),
    "770-8": ("Neutrophils", "中性粒细胞百分比"), "751-8": ("Neutrophils", "中性粒细胞绝对计数"),
    "736-9": ("Lymphocytes", "淋巴细胞百分比"), "731-0": ("Lymphocytes", "淋巴细胞绝对计数"),
    "5905-5": ("Monocytes", "单核细胞百分比"), "742-7": ("Monocytes", "单核细胞绝对计数"),
    "713-8": ("Eosinophils", "嗜酸性粒细胞百分比"), "711-2": ("Eosinophils", "嗜酸性粒细胞绝对计数"),
    "706-2": ("Basophils", "嗜碱性粒细胞百分比"), "704-7": ("Basophils", "嗜碱性粒细胞绝对计数"),
}
TITLES = {
    "Complete Blood Count": "血常规", "CBC": "血常规", "FBC": "血常规",
    "Complete Blood Count with Differential": "血常规及白细胞分类", "CBC with Differential": "血常规及白细胞分类",
    "BMP": "基础代谢检查", "Basic Metabolic Panel": "基础代谢检查",
    "CMP": "综合代谢检查", "Comprehensive Metabolic Panel": "综合代谢检查",
    "Lipid Panel": "血脂", "Urinalysis": "尿常规", "Liver Function Panel": "肝功能",
    "Renal Function Panel": "肾功能", "HbA1c": "糖化血红蛋白", "CRP": "C反应蛋白", "ESR": "血沉",
    "PT": "凝血酶原时间", "APTT": "活化部分凝血活酶时间", "ABG": "动脉血气分析",
}
SPECIMENS = {
    "Blood": "血液", "Urine": "尿液", "Other Body Fluid": "其他体液", "Cerebrospinal Fluid": "脑脊液",
    "Joint Fluid": "关节液", "Pleural": "胸腔积液", "Ascites": "腹水", "Bone Marrow": "骨髓",
    "Stool": "粪便", "Fluid": "体液", "Whole Blood": "全血", "Serum": "血清", "Plasma": "血浆",
    "Sputum": "痰液", "Swab": "拭子",
}
SITES = {"WHOLE BODY": "全身", "WHOLEBODY": "全身", "HEAD": "头颅", "BRAIN": "脑部",
         "CHEST": "胸部", "ABDOMEN": "腹部", "PELVIS": "盆腔", "BREAST": "乳腺"}
DEVICES = {**MODALITIES, "RTDOSE": "放疗剂量", "DR": "数字摄影", "SEG": "分割掩膜"}


def mimic_id(measurement):
    # 仅 MIMIC 导入器生成批次_ML序号。普通检验的本地编码和名称都可能与其重合。
    batch, _, index = measurement.rpartition("_ML")
    return bool(batch) and index.isdecimal()


def lab_name(code, name, mimic=False):
    pair = (MIMIC if mimic else CBC).get(code)
    return pair[1] if pair and name == pair[0] else name


# 仅给公开字典中的明确取值加注。数值、单位和隐藏文本保持原样。
_RESULTS = {
    "52033": {"ART.": "动脉血", "VEN.": "静脉血", "CENTRAL VENOUS.": "中心静脉血", "MIX.": "混合标本"},
    "50812": {"INTUBATED.": "已插管", "NOT INTUBATED.": "未插管"},
    "50828": {"CONTROLLED.": "控制通气", "SPONTANEOUS.": "自主呼吸"},
}
_TERMS = {"NEGATIVE": "阴性", "POSITIVE": "阳性", "NEG": "阴性", "POS": "阳性",
          "DONE": "已完成", "FEW": "少量", "MANY": "大量", "YELLOW": "黄色", "CLEAR": "清澈"}


def lab_display(row, public_label=None):
    code, name = row.get("localCode"), row.get("localItemName")
    label = public_label if code and public_label else lab_name(code, name, mimic_id(row.get("measurementId") or ""))
    if not label or label == name:
        return row
    shown = dict(row, displayName=label)
    value = row.get("valueAsConcept")
    if value and code in MIMIC and not row.get("resultTextWithheld"):
        text = _RESULTS.get(code, {}).get(value) or _TERMS.get(value)
        if text:
            shown["displayValue"] = f"{text}（{value}）"
    return shown


def image_name(value):
    return f"{DEVICES[value]} {value}" if value in DEVICES else SITES.get(value, value)


# 仅对照完整来源标题。业务科室缩写限 MIMIC 使用，原始编码不参与翻译推断。
SERVICES = {"CMED": "心内科", "CSURG": "心脏外科", "GYN": "妇科", "MED": "综合内科",
            "NMED": "神经内科", "NSURG": "神经外科", "OMED": "肿瘤内科", "ORTHO": "骨科",
            "PSYCH": "精神科", "SURG": "普通外科", "TRAUM": "创伤科", "TSURG": "胸外科", "VSURG": "血管外科"}
DOCUMENTS = {"EMR_NOTE": "临床文书", "EMR_ADMIT": "入院记录", "EMR_DISCHARGE": "出院记录",
             "EMR_SURGERY": "手术记录", "EMR_PDF": "电子文书", "EMR_PDF_OCR": "扫描文书",
             "EMR_JSON": "结构化文书", "EMR_TXT": "文本病历", "PACS_REPORT": "影像报告",
             "PATHOLOGY_REPORT": "病理报告"}
with Path(__file__).with_name("mimic_diagnoses.csv").open(encoding="utf-8-sig", newline="") as _file:
    DIAGNOSES = {r["title"]:r["zh"] for r in csv.DictReader(_file)}


def visit_labels(ep):
    labels = {}
    name, dept = ep.get("primaryIcd10Name"), ep.get("deptName")
    if name in DIAGNOSES:
        labels["diagnosisLabel"] = DIAGNOSES[name]
    if dept in SERVICES and (ep.get("rawSyxh") or "").startswith("MIMIC_H_"):
        labels["deptLabel"] = f"{SERVICES[dept]}（{dept}）"
    return labels
