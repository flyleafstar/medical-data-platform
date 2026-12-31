"""项目通用提示。只核对来源证据，不推断诊断、不改写原值。"""
from decimal import Decimal, InvalidOperation
import math
import re
from typing import NamedTuple

from app.intake_gate import NUMBER, is_missing


class Check(NamedTuple):
    domain: str
    category: str
    name: str
    condition: str
    clear: str
    action: str


GENERAL = {
    "HIS-ADMIT": Check("HIS", "完整性", "就诊起始日期缺失", "就诊记录没有可用的就诊或入院日期。",
                       "已登记就诊起始日期", "回查就诊登记与日期字段，勿用导入时间替代。"),
    "HIS-DISCHARGE": Check("HIS", "完整性", "住院未登记出院日期", "仅核对明确的住院记录。在院患者也可能没有出院日期。",
                           "已登记出院日期", "先确认是否仍在院，再核对出院结算与增量同步。"),
    "HIS-DEPT": Check("HIS", "完整性", "就诊科室缺失或未提供", "科室为空或仅有占位值。",
                      "已提供科室", "核对科室字段和本院科室字典，保留来源名称。"),
    "HIS-TYPE": Check("HIS", "编码规范", "就诊类型未明确", "就诊类型为空、未知或未提供，无法按就诊类型分组。",
                      "已提供就诊类型", "回查就诊类别对照，不根据是否有出院日期猜测。"),
    "HIS-DIAG-NAME": Check("HIS", "完整性", "主诊断名称未提供", "仅核对来源诊断名称，不以缺 ICD-10 目标码代替名称缺失。",
                           "已有来源诊断名称", "核实首位诊断及原码字典版本，保留尚未编码的名称。"),

    "LAB-CODE": Check("LIS", "完整性", "检验本地项目码缺失", "本地检验项目码为空或仅有占位值，标准码单独检查。",
                      "已提供本地项目码", "核对检验字典和源接口，若仅有标准码请说明来源。"),
    "LAB-NAME": Check("LIS", "完整性", "检验项目名称缺失", "未提供可用名称，或仅有系统占位名称。",
                      "有可显示的项目名称", "对照项目码和来源字典，保留同名不同标本的区别。"),
    "LAB-DATE": Check("LIS", "完整性", "检验日期缺失", "已关联的检验没有可用检验日期。",
                      "已登记检验日期", "核对来源时间字段，勿用就诊日期回填。"),
    "LAB-STAY": Check("LIS", "一致性", "检验日期在住院日期范围外", "按同次住院的入出院自然日核对，含两端。院前检查和出院后补报均可能合理。",
                      "检验日期在住院范围内，含首尾两天", "核实就诊关联与检验时间含义，不自动解绑。"),
    "LAB-REFERENCE": Check("LIS", "完整性", "数值检验未提供参考范围", "有数值，但无上下限和参考范围文本。单侧限值也计为已提供。",
                           "已有参考限值或参考范围文本", "先确认该项目是否提供参考范围，再核对仪器与报告字段。"),
    "LAB-NUMERIC": Check("LIS", "一致性", "检验结果文本与数值不一致", "仅比较单个十进制数字文本和同一条数值。定性、带比较符的结果不参加比较。",
                         "数字文本与数值一致", "回查原表的文本、数值、精度及更正记录，勿自动选取其中一个。"),

    "PACS-DATE": Check("PACS", "完整性", "影像检查日期缺失", "按序列核对检查日期是否可用。",
                       "已提供检查日期", "核对检查登记和影像日期，勿按文件时间推断。"),
    "PACS-BODY": Check("PACS", "编码规范", "影像检查部位未明确", "标准部位为空、未知或未特指。该字段可能为可选项。",
                       "有具体的部位标识", "结合部位原文与协议核实是否适用，不自动推断解剖部位。"),
    "PACS-REPORT": Check("PACS", "完整性", "影像序列未关联所见或结论", "检查序列所见、结论及已核实的检查级所见。按序列计数，不按日期猜配。",
                         "序列已有所见或结论", "回查报告来源和检查关联键，区分尚未接入与原本无报告。"),
    "PACS-PIXEL": Check("PACS", "人工核验", "影像像素尚无核验记录", "有原片登记，但未记录像素核验通过，也无已复核的脱敏副本。",
                        "像素已有核验记录或复核副本", "到像素复核核对烧录信息。提示规则不替代影像访问和交付限制。"),
    "PACS-FRAMES": Check("PACS", "合理性", "有原片的序列帧数无效", "有原片登记但未记录正帧数。单帧有效，多帧文件不能按文件个数计数。",
                         "已记录正帧数", "核对源文件的多帧信息与序列索引。"),
    "PACS-THICKNESS": Check("PACS", "合理性", "多帧 CT 或 MR 层厚缺失或无效", "只核对已登记原片且总帧数大于 1 的 CT、MR 序列，层厚需为正值。",
                            "已登记正层厚", "逐序列核实层厚是否适用，勿将帧间距当层厚。"),

    "EMR-DATE": Check("EMR", "完整性", "文书日期缺失", "核对文书日期。上传文件沿用就诊日期时，不能证明文书实际签署日期。",
                      "已有文书日期", "回查病历系统的文书时间和来源，保留未知状态。"),
    "EMR-SECTION": Check("EMR", "编码规范", "文书缺少具体章节编码", "章节码为空或仅有通用的 NOTE、UPLOADED_TEXT 标记。",
                         "已提供具体章节标识", "核实文书模板与章节字典，非结构化文件可保留通用类别。"),
    "EMR-PAGES": Check("EMR", "合理性", "PDF 文书未登记有效页数", "仅检查电子 PDF 与扫描识别 PDF 的登记页数是否为正。",
                       "PDF 页数为正", "核对源 PDF 页数、拆页和识别任务。"),
    "EMR-CONTENT": Check("EMR", "人工核验", "文书正文仅余遮蔽标记或分隔符", "去掉已知脱敏标记后只剩空白、下划线或标点。空正文由原规则检查。",
                         "去标识正文仍有可见内容", "核对提取或脱敏环节，不反推被遮蔽的文本。"),

    "PATH-SIZE": Check("PATH", "合理性", "切片或图像宽高无效", "按页检查宽度和高度是否均为正像素数。",
                       "宽度和高度均为正", "核对页头尺寸、方向和解码结果。"),
    "PATH-PAGE": Check("PATH", "一致性", "图像页码与总页数不符", "逐页核对 1 ≤ 页码 ≤ 总页数。单页图像也按第 1 页检查。",
                       "页码在总页数范围内", "核对源文件页表和拆页顺序，不自动重排。"),
    "PATH-SCALE": Check("PATH", "完整性", "金字塔切片双轴像素尺寸不全", "仅检查分块切片两轴的微米每像素值。两轴可以不相等，普通图片不适用。",
                        "两轴像素尺寸均为正", "回查扫描仪标定和切片元数据，核实前不进行物理距离换算。"),
}

FIELDS = {"HIS-ADMIT": "anchorEventDate", "HIS-DEPT": "deptName", "HIS-TYPE": "visitTypeStd",
          "HIS-DIAG-NAME": "localDiagName", "LAB-CODE": "localCode", "LAB-NAME": "localItemName",
          "LAB-DATE": "measureTimeShifted", "PACS-DATE": "studyDateShifted"}
REDACTED = re.compile(r"\[[A-Z_]+_REDACTED\]")


def has_content(text):
    return bool(re.search(r"[^\W_]", REDACTED.sub("", text or "")))


def outcome(hit):
    return ("hits", "detected") if hit else ("missed", "clear")


def classify(code, row, ctx):
    if ctx.get("nonVisit") and code.startswith("HIS-"):
        return "inapplicable", "nonVisit"
    if code in FIELDS:
        value = row.get(FIELDS[code])
        if code == "LAB-NAME" and value and value == row.get("localCode"):
            return "insufficient", "nameIsCode"
        return outcome(is_missing(value, "item") or value == "未提供诊断")
    if code in ("HIS-DISCHARGE", "LAB-STAY"):
        if ctx.get("nonVisit") or ctx.get("visitType") == "OUTPATIENT":
            return "inapplicable", "notStay"
        if ctx.get("visitType") != "INPATIENT":
            return "insufficient", "unknownStay"
        start, end = ctx["stay"]
        if code == "HIS-DISCHARGE":
            return outcome(not end)
        day = row.get("measureTimeShifted")
        if not day or not start or not end or end < start:
            return "insufficient", "noWindow"
        if day < start:
            return "hits", "beforeStay"
        return ("hits", "afterStay") if day > end else outcome(False)
    if code == "LAB-REFERENCE":
        if row["valueAsNumber"] is None:
            return "inapplicable", "noNumber"
        return outcome(row["rangeLow"] is None and row["rangeHigh"] is None and is_missing(row.get("refRange")))
    if code == "LAB-NUMERIC":
        if row["valueAsNumber"] is None:
            return "inapplicable", "noNumber"
        if row["measurementId"] in ctx.get("noSourceText", ()):
            return "insufficient", "noSourceText"
        text = (row.get("valueAsConcept") or "").strip()
        if not text or text == "___":
            return "insufficient", "noSourceText"
        if not NUMBER.fullmatch(text):
            return "inapplicable", "nonDecimal"
        try:
            return outcome(Decimal(text) != Decimal(str(row["valueAsNumber"])))
        except InvalidOperation:
            return "insufficient", "invalidDecimal"
    if code == "PACS-BODY":
        body = row.get("bodyPartStdName")
        return outcome(is_missing(body) or body == "未特指部位")
    if code == "PACS-REPORT":
        if has_content(row.get("findings")) or has_content(row.get("impression")):
            return outcome(False)
        if ctx.get("studyReport"):
            return "missed", "studyReport"
        if row.get("findings") or row.get("impression") or ctx.get("maskedReport"):
            return "insufficient", "maskedReport"
        if ctx.get("otherReport"):
            return "insufficient", "otherReport"
        return outcome(True)
    if code in ("PACS-PIXEL", "PACS-FRAMES", "PACS-THICKNESS"):
        if not row.get("hasPixels"):
            return "inapplicable", "indexOnly"
        if code == "PACS-PIXEL":
            return outcome(not row.get("pixelDeidVerified") and not row.get("pixelCopyId"))
        frames = row.get("instanceSliceCount") or 0
        if code == "PACS-FRAMES":
            return outcome(frames < 1)
        if row.get("modalityCode") not in ("CT", "MR") or frames == 1:
            return "inapplicable", "notVolume"
        if frames < 1:
            return "insufficient", "unknownFrames"
        mm = row.get("sliceThicknessMm") or 0
        return outcome(not math.isfinite(mm) or mm <= 0)
    if code == "EMR-DATE":
        if row.get("docDateShifted") and row.get("sectionStdCode") == "UPLOADED_TEXT":
            return "insufficient", "borrowedDay"
        return outcome(not row.get("docDateShifted"))
    if code == "EMR-SECTION":
        section = row.get("sectionStdCode")
        return outcome(is_missing(section) or section in ("NOTE", "UPLOADED_TEXT"))
    if code == "EMR-PAGES":
        if row["noteDomain"] not in ("EMR_PDF", "EMR_PDF_OCR"):
            return "inapplicable", "notPdf"
        return outcome((row.get("pdfPages") or 0) < 1)
    if code == "EMR-CONTENT":
        text = row["deidCleanText"].strip()
        if not text:
            return "inapplicable", "emptyNote"
        return outcome(not has_content(text))
    if code == "PATH-SIZE":
        return outcome(min(row["widthPx"], row["heightPx"]) <= 0)
    if code == "PATH-PAGE":
        return outcome(not 1 <= row["pageNumber"] <= row["pageCount"])
    if code == "PATH-SCALE":
        if not row["tiled"]:
            return "inapplicable", "notSlide"
        return outcome(not row["scaled"])
    raise KeyError(code)
