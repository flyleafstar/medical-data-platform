"""LIS 单位核对。只返回对照和依据，不改原值，不凭结果大小推定倍率。"""
from app.lab_reference import missing_unit

# UCUM 2.3 区分大小写。此表只收无需项目上下文的写法，来源特例另列。
UNITS = {x: x for x in (
    "% 1 s min h d mg/dL g/dL mg/L g/L ng/L pg/mL ng/mL ug/mL ug/L ug/dL mg/mL g mg kg pg "
    "L dL mL uL fL mmol/L mol/L umol/L nmol/L pmol/L meq/L U U/L U/mL [IU]/L [IU]/mL "
    "m[IU]/L m[IU]/mL u[IU]/mL 10*3/uL 10*6/uL 10*9/L 10*12/L /uL /mL /[HPF] /[LPF] "
    "mm[Hg] cm[H2O] [pH] Cel [degF] mm cm m kg/m2 mm/h L/min mL/min mg/g{creat} mg/mmol "
    "kPa ng/dL mg/g mg/mg mmol/mol mosm/kg mosm/L ng{FEU}/mL U/g{Hb} [GPL'U] [MPL'U] "
    "{ratio} {INR} {Spec_grav} [arb'U] [arb'U]/mL"
).split()}
UNITS.update({
    "mEq/L": "meq/L", "mm Hg": "mm[Hg]", "mmHg": "mm[Hg]", "sec": "s", "℃": "Cel", "°C": "Cel",
    "°F": "[degF]", "IU/L": "[IU]/L", "IU/mL": "[IU]/mL", "mIU/L": "m[IU]/L", "mIU/mL": "m[IU]/mL",
    "uIU/mL": "u[IU]/mL", "10^9/L": "10*9/L", "10^12/L": "10*12/L", "10^3/uL": "10*3/uL",
    "10^6/uL": "10*6/uL", "mOsm/kg": "mosm/kg", "mOsm/L": "mosm/L", "mm/hr": "mm/h",
    "#/hpf": "/[HPF]", "#/HPF": "/[HPF]", "#/lpf": "/[LPF]", "#/LPF": "/[LPF]", "#/uL": "/uL",
})

# MIMIC-IV 的 itemid 与原名必须同时匹配。证据及适用范围见 docs/ucum-quality.md。
RATIOS = {
    ("51237", "INR(PT)"): "INR 是国际标准化比值",
    ("51498", "Specific Gravity"): "尿比重是相对密度",
    ("51626", "Free Kappa/Free Lambda Ratio"): "游离轻链 κ/λ 是质量比",
}
REQUIRED = {
    ("50825", "Temperature"): "体温须注明温标",
    ("50819", "PEEP"): "呼气末正压须注明压力单位",
    ("50826", "Tidal Volume"): "潮气量须注明体积单位",
}
LOCAL_REQUIRED = {
    ("JY_FPG", "空腹血糖"): "空腹血糖须标明浓度单位",
    ("JY_HBA1C", "糖化血红蛋白HbA1c"): "糖化血红蛋白须区分百分数和毫摩尔每摩尔",
}
INDICES = {("50934", "H"), ("50947", "I"), ("51678", "L")}
THOUSANDS = {
    ("51133", "Absolute Lymphocyte Count"), ("51265", "Platelet Count"), ("51301", "White Blood Cells"),
    ("52069", "Absolute Basophil Count"), ("52073", "Absolute Eosinophil Count"),
    ("52074", "Absolute Monocyte Count"), ("52075", "Absolute Neutrophil Count"),
}
ALIASES = {
    **{(*item, "K/uL"): ("10*3/uL", "血细胞计数按每微升千计") for item in THOUSANDS},
    **{(code, "pH", "units"): ("[pH]", "原项目为 pH，采用专用符号") for code in ("50820", "50831", "51491")},
    ("50903", "Cholesterol Ratio (Total/HDL)", "Ratio"): ("{ratio}", "总胆固醇与 HDL 胆固醇之比"),
    ("50915", "D-Dimer", "ng/mL FEU"): ("ng{FEU}/mL", "保留纤维蛋白原当量 FEU"),
    ("51276", "Quantitative G6PD", "U/g/Hb"): ("U/g{Hb}", "每克血红蛋白的酶活性"),
    ("51138", "Anticardiolipin Antibody IgG", "GPL"): ("[GPL'U]", "抗心磷脂 IgG 专用单位"),
    ("51139", "Anticardiolipin Antibody IgM", "MPL"): ("[MPL'U]", "抗心磷脂 IgM 专用单位"),
}


def ucum(unit):
    return UNITS.get((unit or "").strip().replace("μ", "u").replace("µ", "u"), "")


def assess(row):
    """融合行或术语行共用。仅判断单位，数值是否适用由质控规则判断。"""
    raw = row.get("unitStd", row.get("unit")) or ""
    unit = raw.strip()
    item = row.get("localCode"), row.get("localItemName", row.get("rawName"))
    mimic = row.get("mimic") is True and not row.get("mixed")
    if missing_unit(unit):
        if mimic:
            if item in RATIOS:
                return dict(state="dimensionless", code="1", basis=f"MIMIC-IV {item[0]} · {RATIOS[item]}，无量纲")
            if item in REQUIRED:
                return dict(state="missing", code="", basis=f"MIMIC-IV {item[0]} · {REQUIRED[item]}，请查原报告")
            if item in INDICES:
                return dict(state="uncertain", code="", basis=f"MIMIC-IV {item[0]} · 单字母缩写，须查仪器项目定义和量纲")
            if item == ("50823", "Required O2"):
                return dict(state="uncertain", code="", basis="MIMIC-IV 50823 · 请核对供氧记录及比例、百分数等报告方式")
        if not row.get("mimic") and not row.get("mixed") and item in LOCAL_REQUIRED:
            return dict(state="missing", code="", basis=f"{item[0]} · {LOCAL_REQUIRED[item]}，请查原报告")
        return dict(state="uncertain", code="", basis="单位为空或占位符，须核实项目定义及报告是否要求单位")

    if mimic:
        match = ALIASES.get((*item, unit))
        if match:
            code, reason = match
            return dict(state="alias", code=code, basis=f"MIMIC-IV {item[0]} · {reason}，对照 {code}")
        if item in INDICES and unit == "U":
            return dict(state="unmapped", code="", basis="H、I、L 的 U 含义未核实，不能认定为酶活性单位")
        if item == ("50892", "CA-125") and unit == "U/mL":
            return dict(state="unmapped", code="", basis="CA-125 的 U 须核对试剂定义，不能直接认定为酶活性单位")
        if item == ("51099", "Protein/Creatinine Ratio") and unit == "Ratio":
            return dict(state="unmapped", code="", basis="尿蛋白肌酐比未标明倍率，须区分 mg/mg 和 mg/g")

    code = ucum(unit)
    if code:
        if raw == code:
            return dict(state="exact", code=code, basis=f"与本地 UCUM 表中的 {code} 写法一致")
        return dict(state="alias", code=code, basis=f"按本地单位别名表对照 {code}，不换算数值")
    if unit in ("m/uL", "K/uL", "M/uL"):
        return dict(state="unmapped", code="", basis="须核对来源、计数项目及倍率，不能按字母大小写推算")
    return dict(state="unmapped", code="", basis="本地 UCUM 表无可靠对照，请核对原单位、大小写和项目定义")
