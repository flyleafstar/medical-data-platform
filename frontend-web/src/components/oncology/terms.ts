import type { Value } from "../../types/oncology";

const fields: Record<string, string> = {
  DAY: "相对日", PHASE: "试验阶段", DX_DESCRIPTION: "诊断与部位", AJCC: "肿瘤分期（AJCC）",
  CLINICAL_GROUP: "临床分期组", PATH_GROUP: "病理分期组", STAGE_CDM_DERIVED: "登记衍生分期",
  SUMMARY: "简要分期", SAMPLE_ID: "样本代号", SEQ_DATE: "测序相对日", STOP_DATE: "结束相对日",
  SUBTYPE: "记录类型", AGENT: "药物", RX_INVESTIGATIVE: "研究用药", FLAG_OROTOPICAL: "口服或外用",
  PRIOR_MED_TO_MSK: "就诊前用药", Treatment_TYPE: "治疗类型", INFERRED_TX_PROB: "用药推断概率",
  ECOG: "体能状态评分（ECOG）", PDL1_POSITIVE: "PD-L1 是否阳性", SOURCE: "资料来源",
  MMR_ABSENT: "错配修复（MMR）是否缺失", GLEASON_SCORE: "格里森评分（Gleason）",
  RESULT: "检验结果", LR_UNIT_MEASURE: "单位", HAS_CANCER: "是否提示肿瘤", PROCEDURE_TYPE: "检查类型",
  NLP_HAS_CANCER_PROBABILITY: "肿瘤存在模型概率", TUMOR_SITE: "肿瘤部位", SOURCE_SPECIFIC: "检查来源",
  PROGRESSION: "是否提示进展", NLP_PROGRESSION_PROBABILITY: "进展模型概率", EXAM: "检查代号",
  SERIES: "序列数", INSTANCES: "实例数", MODALITY: "影像类型", SEQUENCE: "影像序列",
  MM: "病灶长径（mm）", PCR: "病理完全缓解（pCR）", RCB_CLASS: "残余肿瘤负荷分级（RCB）",
  RFS_DAYS: "无复发生存时间（天）", RFS_EVENT: "无复发生存事件（RFS）",
  SURVIVAL_DAYS: "入组后生存随访（天）", STATUS: "随访状态",
  sex: "性别", ageBand: "年龄段", stage: "最高登记分期", outcome: "随访状态",
  receptor: "受体分型", er: "雌激素受体（ER）", pr: "孕激素受体（PR）", her2: "人表皮生长因子受体 2（HER2）",
  smoking: "吸烟史推断", pdL1: "PD-L1 是否阳性", osMonths: "总生存时间（月）",
  cohort: "病种队列", subtype: "肿瘤亚型", type: "样本类型", primarySite: "原发部位",
  oncotree: "肿瘤分类（OncoTree）", panel: "测序面板", tmb: "非同义肿瘤突变负荷（TMB）",
  msi: "微卫星不稳定性（MSI）", purity: "肿瘤纯度", mutations: "变异分类", structural: "结构变异",
  copyNumber: "拷贝数改变",
};
const titles: Record<string, string> = {
  diagnosis: "诊断登记", specimen_surgery: "样本采集", specimen: "样本测序", surgery: "手术及取样记录",
  treatment: "药物治疗", radiation: "放射治疗", prior_meds: "既往用药评估",
  performance_status: "体能状态（ECOG）", pdl1: "程序性死亡配体 1 检测（PD-L1）",
  mmr: "错配修复检测（MMR）", gleason: "格里森评分（Gleason）",
  cea_labs: "癌胚抗原检验（CEA）", psa_labs: "前列腺特异性抗原检验（PSA）",
  "ca_15-3_labs": "糖类抗原 15-3 检验（CA 15-3）", "ca_19-9_labs": "糖类抗原 19-9 检验（CA 19-9）",
  cancer_presence: "肿瘤存在评估 · NLP", tumor_sites: "肿瘤部位 · NLP", progression: "进展评估 · NLP",
  mr: "磁共振检查（MRI）", diameter: "磁共振病灶长径（MRI）", pathology: "术后病理记录", followup: "生存随访",
};

export const phaseName: Record<string, string> = {
  T1: "治疗前", T2: "首周期后", T3: "方案间期", T4: "化疗后术前", POST: "术后", FOLLOW: "随访", NA: "阶段不明",
};
const sequences: Record<string, string> = {
  MR: "磁共振", T1: "T1 加权序列", T2: "T2 加权序列", "SER 图": "信号增强比图",
  "PE1 图": "信号增强百分比图 1", "PE2 图": "信号增强百分比图 2", "CAD 二次采集": "计算机辅助检测二次采集",
  "VOI 乳腺组织分割": "感兴趣体积内乳腺组织分割", "VOI 强化区域分割": "感兴趣体积内强化区域分割",
};


const subtypes = [
  ["LUAD", "Lung Adenocarcinoma", "肺腺癌"],
  ["COAD", "Colon Adenocarcinoma", "结肠腺癌"],
  ["IDC", "Breast Invasive Ductal Carcinoma", "乳腺浸润性导管癌"],
  ["PRAD", "Prostate Adenocarcinoma", "前列腺腺癌"],
  ["PAAD", "Pancreatic Adenocarcinoma", "胰腺腺癌"],
  ["READ", "Rectal Adenocarcinoma", "直肠腺癌"],
  ["BRCA", "Invasive Breast Carcinoma", "浸润性乳腺癌"],
  ["LUSC", "Lung Squamous Cell Carcinoma", "肺鳞癌"],
  ["COADREAD", "Colorectal Adenocarcinoma", "结直肠腺癌"],
  ["ILC", "Breast Invasive Lobular Carcinoma", "乳腺浸润性小叶癌"],
  ["NSCLC", "Non-Small Cell Lung Cancer", "非小细胞肺癌"],
  ["PANET", "Pancreatic Neuroendocrine Tumor", "胰腺神经内分泌肿瘤"],
  ["BRCNOS", "Breast Invasive Carcinoma, NOS", "乳腺浸润性癌（未特指）"],
  ["LUNE", "Large Cell Neuroendocrine Carcinoma", "大细胞神经内分泌癌"],
  ["BRCANOS", "Breast Invasive Cancer, NOS", "浸润性乳腺癌（未特指）"],
  ["MACR", "Mucinous Adenocarcinoma of the Colon and Rectum", "结直肠黏液腺癌"],
  ["LUCA", "Lung Carcinoid", "肺类癌"],
  ["MDLC", "Breast Mixed Ductal and Lobular Carcinoma", "乳腺混合性导管癌和小叶癌"],
  ["NSCLCPD", "Poorly Differentiated Non-Small Cell Lung Cancer", "低分化非小细胞肺癌"],
  ["LUAS", "Lung Adenosquamous Carcinoma", "肺腺鳞癌"],
  ["PAASC", "Adenosquamous Carcinoma of the Pancreas", "胰腺腺鳞癌"],
  ["LUPC", "Pleomorphic Carcinoma of the Lung", "肺多形性癌"],
  ["ALUCA", "Atypical Lung Carcinoid", "肺不典型类癌"],
  ["PAAC", "Acinar Cell Carcinoma of the Pancreas", "胰腺腺泡细胞癌"],
  ["LNET", "Lung Neuroendocrine Tumor", "肺神经内分泌肿瘤"],
  ["MBC", "Metaplastic Breast Cancer", "乳腺化生性癌"],
  ["UCP", "Undifferentiated Carcinoma of the Pancreas", "胰腺未分化癌"],
  ["CMC", "Medullary Carcinoma of the Colon", "结肠髓样癌"],
  ["SRCCR", "Signet Ring Cell Adenocarcinoma of the Colon and Rectum", "结直肠印戒细胞腺癌"],
  ["SARCL", "Sarcomatoid Carcinoma of the Lung", "肺肉瘤样癌"],
  ["PRNE", "Prostate Neuroendocrine Carcinoma", "前列腺神经内分泌癌"],
  ["PRSCC", "Prostate Small Cell Carcinoma", "前列腺小细胞癌"],
  ["IMMC", "Breast Invasive Mixed Mucinous Carcinoma", "乳腺浸润性混合型黏液癌"],
  ["ACBC", "Adenoid Cystic Breast Cancer", "乳腺腺样囊性癌"],
  ["IPMN", "Intraductal Papillary Mucinous Neoplasm", "导管内乳头状黏液性肿瘤"],
  ["LCLC", "Large Cell Lung Carcinoma", "肺大细胞癌"],
  ["PANEC", "Pancreatic Neuroendocrine Carcinoma", "胰腺神经内分泌癌"],
  ["LUACC", "Adenoid Cystic Carcinoma of the Lung", "肺腺样囊性癌"],
  ["LAIS", "Lung Adenocarcinoma In Situ", "肺原位腺癌"],
  ["BNNOS", "Breast Neoplasm, NOS", "乳腺肿瘤（未特指）"],
  ["MMBC", "Mixed Type Metaplastic Breast Cancer", "乳腺混合型化生性癌"],
  ["LECLC", "Lymphoepithelioma-like Carcinoma of the Lung", "肺淋巴上皮瘤样癌"],
  ["SPN", "Solid Pseudopapillary Neoplasm of the Pancreas", "胰腺实性假乳头状肿瘤"],
  ["SPCC", "Spindle Cell Carcinoma of the Lung", "肺梭形细胞癌"],
  ["PB", "Pancreatoblastoma", "胰母细胞瘤"],
  ["SPC", "Solid Papillary Carcinoma of the Breast", "乳腺实性乳头状癌"],
  ["LUMEC", "Mucoepidermoid Carcinoma of the Lung", "肺黏液表皮样癌"],
  ["BRAME", "Adenomyoepithelioma of the Breast", "乳腺腺肌上皮瘤"],
  ["DCIS", "Breast Ductal Carcinoma In Situ", "乳腺导管原位癌"],
  ["MCN", "Mucinous Cystic Neoplasm", "黏液性囊性肿瘤"],
  ["CSNOS", "Breast Invasive Carcinosarcoma, NOS", "乳腺浸润性癌肉瘤（未特指）"],
  ["JSCB", "Juvenile Secretory Carcinoma of the Breast", "乳腺青少年型分泌性癌"],
  ["MCS", "Metaplastic Carcinosarcoma", "化生性癌肉瘤"],
  ["PPB", "Pleuropulmonary Blastoma", "胸膜肺母细胞瘤"],
  ["MASC", "Metaplastic Adenosquamous Carcinoma", "化生性腺鳞癌"],
  ["NUTCL", "NUT Carcinoma of the Lung", "肺 NUT 癌"],
  ["MSCC", "Metaplastic Squamous Cell Carcinoma", "化生性鳞状细胞癌"],
  ["BLCLC", "Basaloid Large Cell Carcinoma of the Lung", "肺基底样大细胞癌"],
  ["PD", "Paget Disease of the Nipple", "乳头佩吉特病"],
  ["OSGCT", "Osteoclastic Giant Cell Tumor", "破骨细胞型巨细胞瘤"],
  ["CAIS", "Colon Adenocarcinoma In Situ", "结肠原位腺癌"],
  ["MASCC", "Metaplastic Adenocarcinoma with Spindle Cell Differentiation", "伴梭形细胞分化的化生性腺癌"],
  ["ITPN", "Intraductal Tubulopapillary Neoplasm", "导管内管状乳头状肿瘤"],
];

const histology: Record<string, string> = {
  "ADENOCARCINOMA, NOS": "腺癌（未特指）", "INFILTRATING DUCT CARCINOMA": "浸润性导管癌",
  "ADENOCARCINOMA COMBINED WITH OTHER TYPES OF CARCINOMA": "腺癌混合其他类型癌",
  "LOBULAR CARCINOMA, NOS": "小叶癌（未特指）", "SQUAMOUS CELL CARCINOMA, NOS": "鳞状细胞癌（未特指）",
  "MUCINOUS ADENOCARCINOMA": "黏液腺癌", "CARCINOID TUMOR, MALIGNANT": "恶性类癌",
  "SQ CELL CA, KERATINIZING TYPE, NOS": "角化型鳞状细胞癌（未特指）", "ACINAR CELL CARCINOMA": "腺泡细胞癌",
  "LOBULAR CA + IFDC/DCIS": "小叶癌伴浸润性导管癌或导管原位癌",
  "NON-SMALL CELL CARCINOMA (C34._)": "非小细胞癌", "ADENOCARCINOMA IN POLYP,NOS": "息肉内腺癌（未特指）",
  "ADENOCA IN TUBULOVILLOUS ADENOMA": "管状绒毛状腺瘤内腺癌", "CARCINOMA, NOS": "癌（未特指）",
  "LARGE CELL NEUROENDOCRINE CARCINOMA": "大细胞神经内分泌癌", "TUBULAR ADENOCARCINOMA": "管状腺癌",
  "ADENOSQUAMOUS CARCINOMA": "腺鳞癌", "SQ CELL CA, LARGE CELL, NON-KERATINIZING": "大细胞非角化型鳞状细胞癌",
  "INFILTRATING DUCT MIXED W/OTHER TYPES OF CA (C50._)": "浸润性导管癌混合其他类型癌",
  "NEUROENDOCRINE CARCINOMA": "神经内分泌癌", "ACINAR CELL CYSTADENOCARCINOMA": "腺泡细胞囊腺癌",
  "SIGNET RING CEL CARCINOMA": "印戒细胞癌", "ATYPICAL CARCINOID TUMOR": "不典型类癌",
  "PLEOMORPHIC CARCINOMA": "多形性癌", "LOBULAR CARCINOMA IN SITU": "小叶原位癌",
  "SMALL CELL CARCINOMA, NOS": "小细胞癌（未特指）", "ADENOCARCINOMA, CA INSITU": "原位腺癌",
  "METAPLASTIC CARCINOMA, NOS": "化生性癌（未特指）",
  "MINIMALLY INVASIVE ADENOCARCINOMA, NON MUCINOUS": "非黏液性微浸润性腺癌",
  "SOLID CARCINOMA, NOS": "实性癌（未特指）",
  "INTRADUCTAL CA, NON-INFILTRATING, NOS": "非浸润性导管内癌（未特指）",
  "PAPILLARY ADENOCARCINOMA, NOS": "乳头状腺癌（未特指）", "MEDULLARY CARCINOMA, NOS": "髓样癌（未特指）",
  "BRONCHIOLO-ALVEOLAR CARCINOMA, MUCINOUS (C34._)": "黏液性细支气管肺泡癌",
  "BRONCHIOLO-ALVEOLAR CA MIXED MUC/NON MUCINOUS (C34._)": "黏液性与非黏液性混合型细支气管肺泡癌",
  "INTRADUCTAL MIXED W/OTHER TYPES OF CA, IN SITU": "导管内癌混合其他类型原位癌",
  "BRONCHIOLO-ALVEOLAR ADENOCARCINOMA": "细支气管肺泡腺癌",
  "SMALL CELL-LARGE CELL CARCINOMA": "小细胞与大细胞混合癌",
  "BASALOID SQUAMOUS CELL CARCINOMA": "基底样鳞状细胞癌", "PSEUDOSARCOMATOUS CARCINOMA": "假肉瘤样癌",
  "BLASTOMA, NOS": "母细胞瘤（未特指）",
  "ADENOCARCINOMA WITH NEUROENDOCRINE DIFFERENTIATION": "伴神经内分泌分化的腺癌",
  "APOCRINE ADENOCARCINOMA": "大汗腺腺癌", "ADENOID CYSTIC CARCINOMA": "腺样囊性癌",
  "COMPOSITE CARCINOID": "复合性类癌", "LARGE CELL CARCINOMA, NOS": "大细胞癌（未特指）",
  "MUCIN-PRODUCING ADENOCARINOMA": "产黏液腺癌", "MICROPAP ADENOCA (C34) DX < 2018 USE 8507/3": "微乳头状腺癌",
  "SPINDLE CELL CARCINOMA": "梭形细胞癌", "MICROPAPILLARY CARCINOMA": "微乳头状癌",
  "MIXED ISLET CELL & EXOCRINE ADENOCA": "混合性胰岛细胞癌与外分泌腺癌",
  "BRONCHIOL-ALVEOL ADENOCA (CIS)": "细支气管肺泡原位腺癌",
  "PAGET'S DISEASE & INFILT DUCT CA": "佩吉特病伴浸润性导管癌",
  "DUCTAL CARCINOMA IN SITU, SOLID TYPE (C50._)": "实性型导管原位癌",
  "INTRADUCTAL CARCINOMA & LOBULAR CARCINOMA IN SITU": "导管内癌与小叶原位癌",
  "ADENOCARCINOMA IN VILLOUS ADENOMA": "绒毛状腺瘤内腺癌",
  "INFILTRATING LOBULAR MIXED W/OTHER TYPES OF CA (C50._)": "浸润性小叶癌混合其他类型癌",
  "PAPILLARY CARCINOMA, NOS": "乳头状癌（未特指）",
  "INTRADUCTAL PAPILLARY ADENOCA W/ INVASION": "伴浸润的导管内乳头状腺癌", "INFLAMMATORY CARCINOMA": "炎性癌",
  "CLEAR CELL ADENOCARCINOMA, NOS": "透明细胞腺癌（未特指）",
  "CARCINOMA WITH OSTEOCLAST-LIKE GIANT CELLS": "伴破骨细胞样巨细胞的癌",
  "INTRADUCTAL PAPILLARY-MUCINOUS CARCINOMA, NON-INVASIVE": "非浸润性导管内乳头状黏液癌",
  "PSEUDOPAPILLARY CARCINOMA, SOLID(C25._)": "实性假乳头状癌", "CARCINOSARCOMA, NOS": "癌肉瘤（未特指）",
  "ISLET CELL CARCINOMA": "胰岛细胞癌", "SCHMINKE TUMOR/LYMPHOEPITHELIAL CARCINOMA": "施明克瘤／淋巴上皮癌",
  "CARCINOMA, ANAPLASTIC TYPE, NOS": "间变性癌（未特指）", "PANCREATOBLASTOMA": "胰母细胞瘤",
  "CARCINOMA, UNDIFFERENTIATED TYPE, NOS": "未分化癌（未特指）", "JUVENILE CARCINOMA OF BREAST": "乳腺青少年型癌",
  "INTRACYSTIC CARCINOMA, NOS": "囊内癌（未特指）", "GIANT CELL & SPINDLE CELL CARCINOMA": "巨细胞与梭形细胞癌",
  "EPITHELIOID SARCOMA": "上皮样肉瘤", "SQ CELL CA, SPINDLE CELL TYPE": "梭形细胞型鳞状细胞癌",
  "MUCOEPIDERMOID CARCINOMA": "黏液表皮样癌", "INTRADUCTAL MICROPAPILLARY CARCINOMA (C50._)": "导管内微乳头状癌",
  "GIANT CELL CARCINOMA": "巨细胞癌", "CRIBRIFORM CARCINOMA": "筛状癌", "BASALOID CARCINOMA": "基底样癌",
  "CRIBRIFORM INTRADUCTAL CA": "筛状导管内癌", "ADENOCA, INTESTINAL TYPE": "肠型腺癌",
  "INTRADUCTAL PAPILLARY-MUCINOUS CA INVASIVE (C25._)": "浸润性导管内乳头状黏液癌",
  "CHONDROBLASTIC OSTEOSARCOMA": "软骨母细胞型骨肉瘤", "CYSTADENOCARCINOMA, NOS": "囊腺癌（未特指）",
  "ADENOCA CIS IN TUBULOVILLOUS ADENOMA": "管状绒毛状腺瘤内原位腺癌", "FETAL ADENOCARCINOMA": "胎儿型腺癌",
  "GASTRINOMA, MALIGNANT": "恶性胃泌素瘤", "NEUROBLASTOMA, NOS": "神经母细胞瘤（未特指）",
  "ENDODERMAL SINUS TUMOR": "内胚窦瘤",
  "LANGERHANS CELL HISTIOCYTOSIS, NOS": "朗格汉斯细胞组织细胞增生症（未特指）",
  "NON-INFILT INTRADUCTAL PAPILL ADENOCA": "非浸润性导管内乳头状腺癌", "PULMONARY BLASTOMA": "肺母细胞瘤",
  "ADENOCA W/ SQUAMOUS METAPLASIA": "伴鳞状化生的腺癌", "NUT midline carcinoma": "中线 NUT 癌",
  "ADENOCA IN MULT ADENOMATOUS POLYPS": "多发腺瘤性息肉内腺癌",
  "MUCINOUS CYSTADENOCARCICOMA, NON-INVASIVE (c25_.)": "非浸润性黏液性囊腺癌",
  "SOLID PAPILLARY CARCINOMA WITH INVASION": "伴浸润的实性乳头状癌", "PAGET'S DISEASE, MAMMARY": "乳腺佩吉特病",
  "UNDIFFERENTIATED SARCOMA": "未分化肉瘤",
  "MARGINAL ZONE B-CELL LYMPHOMA, NOS": "边缘区 B 细胞淋巴瘤（未特指）",
  "ADENOCA IN SITU IN ADENOMATOUS POLYP": "腺瘤性息肉内原位腺癌", "PHYLLODES TUMOR MALIGNANT": "恶性叶状肿瘤",
  "MALIGNANT MELANOMA, NOS": "恶性黑色素瘤（未特指）",
  "LARGE CELL (KI-1+) LYMPHOMA": "大细胞淋巴瘤（Ki-1 阳性）",
  "SQUAMOUS CELL CARCINOMA, CLEAR CELL TYPE": "透明细胞型鳞状细胞癌",
  "LARGE CELL CARCINOMA WITH RHABDOID PHENOTYPE": "伴横纹肌样表型的大细胞癌",
  "PROSTATIC INTRAEPITHELIAL NEOPLASIA, GRADE III (C61.9)": "前列腺上皮内瘤变 Ⅲ 级",
  "SARCOMA, NOS": "肉瘤（未特指）",
};

const locations: Record<string, string> = {
  "LUNG, UPPER LOBE": "肺上叶", "PROSTATE": "前列腺", "LUNG, LOWER LOBE": "肺下叶",
  "RECTUM, NOS": "直肠（未特指）", "PANCREAS, HEAD": "胰头", "BREAST, UOQ": "乳腺外上象限",
  "BREAST, NOS": "乳腺（未特指）", "BREAST, OVERLAPPING LESION OF BREAST": "乳腺交搭跨越病变",
  "SIGMOID COLON": "乙状结肠", "CECUM": "盲肠", "ASCENDING COLON": "升结肠", "PANCREAS, TAIL": "胰尾",
  "RECTOSIGMOID JUNCTION": "直乙交界处", "PANCREAS, BODY": "胰体", "BREAST, UIQ": "乳腺内上象限",
  "LUNG, MIDDLE LOBE": "肺中叶", "LUNG, NOS": "肺（未特指）", "BREAST, LOQ": "乳腺外下象限",
  "DESCENDING COLON": "降结肠", "TRANSVERSE COLON": "横结肠", "PANCREAS, OVERLAPPING LESION": "胰腺交搭跨越病变",
  "BREAST, LIQ": "乳腺内下象限", "BREAST, CENTRAL PORTION": "乳腺中央部", "COLON, HEPATIC FLEXURE": "结肠肝曲",
  "MAIN BRONCHUS": "主支气管", "SPLENIC FLEXURE OF COLON": "结肠脾曲", "LUNG, OTHER PARTS": "肺其他部位",
  "PANCREAS, NOS": "胰腺（未特指）", "OTHER SPECIFIED PARTS OF PANCREAS": "胰腺其他特指部位",
  "COLON, OTHER PARTS": "结肠其他部位", "COLON, NOS": "结肠（未特指）", "BREAST, AXILLARY TAIL": "乳腺腋尾部",
  "RECTUM, OTHER PARTS": "直肠其他部位", "BREAST, NIPPLE  (AREOLA)": "乳头（乳晕）", "STOMACH, CARDIA": "胃贲门",
  "PANCREAS, DUCT": "胰管", "APPENDIX": "阑尾",
};

const agents: Record<string, string> = {
  "FLUOROURACIL": "氟尿嘧啶", "LEUCOVORIN": "亚叶酸", "INVESTIGATIONAL": "研究用药（未列具体药名）",
  "OXALIPLATIN": "奥沙利铂", "IRINOTECAN": "伊立替康", "CAPECITABINE": "卡培他滨", "ZOLEDRONIC ACID": "唑来膦酸",
  "CARBOPLATIN": "卡铂", "LEUPROLIDE": "亮丙瑞林", "GEMCITABINE": "吉西他滨", "PACLITAXEL": "紫杉醇",
  "PEMETREXED": "培美曲塞", "BEVACIZUMAB": "贝伐珠单抗", "LETROZOLE": "来曲唑", "ANASTROZOLE": "阿那曲唑",
  "CYCLOPHOSPHAMIDE": "环磷酰胺", "PACLITAXEL PROTEIN-BOUND": "蛋白结合型紫杉醇", "TAMOXIFEN": "他莫昔芬",
  "PEMBROLIZUMAB": "帕博利珠单抗", "DOXORUBICIN": "多柔比星", "DOCETAXEL": "多西他赛", "DEGARELIX": "地加瑞克",
  "FULVESTRANT": "氟维司群", "PALBOCICLIB": "哌柏西利", "ABIRATERONE": "阿比特龙", "EXEMESTANE": "依西美坦",
  "BICALUTAMIDE": "比卡鲁胺", "CISPLATIN": "顺铂", "FLOXURIDINE": "氟尿苷", "TRASTUZUMAB": "曲妥珠单抗",
  "OSIMERTINIB": "奥希替尼", "MEGESTROL": "甲地孕酮", "ENZALUTAMIDE": "恩扎卢胺", "GOSERELIN": "戈舍瑞林",
  "VINORELBINE": "长春瑞滨", "METHOTREXATE": "甲氨蝶呤", "NIVOLUMAB": "纳武利尤单抗", "EVEROLIMUS": "依维莫司",
  "ERLOTINIB": "厄洛替尼", "PERTUZUMAB": "帕妥珠单抗", "ERIBULIN": "艾立布林", "ABEMACICLIB": "阿贝西利",
  "PANITUMUMAB": "帕尼单抗", "ETOPOSIDE": "依托泊苷", "OLAPARIB": "奥拉帕利", "CETUXIMAB": "西妥昔单抗",
  "RAMUCIRUMAB": "雷莫西尤单抗", "TIPIRACIL-TRIFLURIDINE": "替匹嘧啶与曲氟尿苷",
  "DOXORUBICIN LIPOSOMAL": "多柔比星脂质体", "ATEZOLIZUMAB": "阿替利珠单抗",
  "FAM-TRASTUZUMAB DERUXTECAN": "德曲妥珠单抗", "IRINOTECAN LIPOSOMAL": "伊立替康脂质体", "MITOMYCIN": "丝裂霉素",
  "CABAZITAXEL": "卡巴他赛", "CRIZOTINIB": "克唑替尼", "ADO-TRASTUZUMAB EMTANSINE": "恩美曲妥珠单抗",
  "YTTRIUM Y-90 THERASPHERES": "钇-90 玻璃微球", "DAROLUTAMIDE": "达罗他胺", "TEMOZOLOMIDE": "替莫唑胺",
  "DURVALUMAB": "度伐利尤单抗", "ALPELISIB": "阿培利司", "APALUTAMIDE": "阿帕他胺",
  "SACITUZUMAB GOVITECAN": "戈沙妥珠单抗", "IPILIMUMAB": "伊匹木单抗", "REGORAFENIB": "瑞戈非尼",
  "RITUXIMAB": "利妥昔单抗", "ALECTINIB": "阿来替尼", "AFATINIB": "阿法替尼",
  "RADIUM RA-223 DICHLORIDE": "二氯化镭-223", "RALOXIFENE": "雷洛昔芬", "RIBOCICLIB": "瑞波西利",
  "LAPATINIB": "拉帕替尼", "FLUOROURACIL TOPICAL": "外用氟尿嘧啶", "LUTETIUM LU-177 DOTATATE": "镥-177 氧奥曲肽",
  "TRAMETINIB": "曲美替尼", "TUCATINIB": "图卡替尼", "LORLATINIB": "洛拉替尼", "DABRAFENIB": "达拉非尼",
  "SOTORASIB": "索托拉西布", "VINCRISTINE": "长春新碱", "PAMIDRONATE": "帕米膦酸盐", "BCG": "卡介苗",
  "HYALURONIDASE-TRASTUZUMAB": "透明质酸酶与曲妥珠单抗",
  "HYALURONIDASE/PERTUZUMAB/TRASTUZUMAB": "透明质酸酶、帕妥珠单抗与曲妥珠单抗", "ENCORAFENIB": "恩考芬尼",
  "NERATINIB": "奈拉替尼", "CABOZANTINIB": "卡博替尼", "YTTRIUM Y-90 MICROSPHERES": "钇-90 微球",
  "IMATINIB": "伊马替尼", "CAPMATINIB": "卡马替尼", "HYDROXYUREA": "羟基脲", "VINBLASTINE": "长春碱",
  "LENALIDOMIDE": "来那度胺", "BRIGATINIB": "布格替尼", "NILUTAMIDE": "尼鲁米特", "SELPERCATINIB": "塞普替尼",
  "RUCAPARIB": "卢卡帕利", "RELUGOLIX": "瑞卢戈利", "DACOMITINIB": "达可替尼", "VEMURAFENIB": "维莫非尼",
  "IXABEPILONE": "伊沙匹隆", "SUNITINIB": "舒尼替尼", "THIOTEPA": "塞替派", "BINIMETINIB": "比美替尼",
  "ELACESTRANT": "艾拉司群", "EPIRUBICIN": "表柔比星", "MITOXANTRONE": "米托蒽醌", "ENTRECTINIB": "恩曲替尼",
  "IFOSFAMIDE": "异环磷酰胺", "IBRUTINIB": "伊布替尼", "TOREMIFENE": "托瑞米芬", "FLUTAMIDE": "氟他胺",
  "SODIUM IODIDE I-131": "碘化钠（碘-131）", "CYTARABINE": "阿糖胞苷", "FLUDARABINE": "氟达拉滨",
  "AFLIBERCEPT OPHTHALMIC": "眼用阿柏西普", "BORTEZOMIB": "硼替佐米", "TEPOTINIB": "特泊替尼",
  "RUXOLITINIB": "芦可替尼", "MELPHALAN": "美法仑", "DACARBAZINE": "达卡巴嗪", "CERITINIB": "塞瑞替尼",
  "TALAZOPARIB": "他拉唑帕利", "BENDAMUSTINE": "苯达莫司汀", "MERCAPTOPURINE": "巯嘌呤", "TOPOTECAN": "拓扑替康",
  "COBIMETINIB": "考比替尼", "SORAFENIB": "索拉非尼", "VENETOCLAX": "维奈克拉", "LURBINECTEDIN": "芦比替定",
  "AZACITIDINE": "阿扎胞苷", "DARATUMUMAB": "达雷妥尤单抗", "LAROTRECTINIB": "拉罗替尼", "BLEOMYCIN": "博来霉素",
  "LENVATINIB": "仑伐替尼", "ISOTRETINOIN": "异维 A 酸", "AMIVANTAMAB": "埃万妥单抗", "TRIPTORELIN": "曲普瑞林",
  "NIRAPARIB": "尼拉帕利", "ACALABRUTINIB": "阿可替尼", "ADAGRASIB": "阿达格拉西布",
  "AC225 H11B6 MED 20-321": "锕-225 来源标识，药名待核", "ESTRAMUSTINE": "雌莫司汀", "DASATINIB": "达沙替尼",
  "CARMUSTINE": "卡莫司汀", "GEFITINIB": "吉非替尼", "CARFILZOMIB": "卡非佐米",
  "DARATUMUMAB-HYALURONIDASE": "达雷妥尤单抗与透明质酸酶", "NINTEDANIB": "尼达尼布",
  "SIPULEUCEL-T": "自体细胞治疗制剂，药名待核", "LETROZOLE-RIBOCICLIB": "来曲唑与瑞波西利",
  "MOBOCERTINIB": "莫博赛替尼", "HYALURONIDASE-RITUXIMAB": "透明质酸酶与利妥昔单抗",
  "PROCARBAZINE": "丙卡巴肼", "POMALIDOMIDE": "泊马度胺", "NILOTINIB": "尼洛替尼",
  "LUTETIUM LU-177 DOTA-JR11": "镥-177 来源标识，药名待核", "DECITABINE": "地西他滨", "TAZEMETOSTAT": "他泽司他",
  "SODIUM IODIDE I-131 MIP-1095": "碘-131 来源标识，药名待核", "OBINUTUZUMAB": "奥妥珠单抗",
  "ZANUBRUTINIB": "泽布替尼", "INTERFERON ALFA-2B": "干扰素 α-2b", "ERDAFITINIB": "厄达替尼", "BUSULFAN": "白消安",
  "DACTINOMYCIN": "放线菌素 D", "ENFORTUMAB VEDOTIN": "维恩妥尤单抗", "AXITINIB": "阿昔替尼",
  "TRETINOIN": "维 A 酸", "MECHLORETHAMINE": "氮芥", "PAZOPANIB": "培唑帕尼", "BRENTUXIMAB VEDOTIN": "维布妥昔单抗",
  "DIETHYLSTILBESTROL": "己烯雌酚", "IXAZOMIB": "伊沙佐米", "DAUNORUBICIN": "柔红霉素", "VISMODEGIB": "维莫德吉",
  "PONATINIB": "泊那替尼", "IDARUBICIN": "伊达比星", "CEMIPLIMAB": "西米普利单抗", "AVELUMAB": "阿维鲁单抗",
  "SAMARIUM SM-153 LEXIDRONAM": "钐-153 制剂，药名待核", "CLADRIBINE": "克拉屈滨", "ALEMTUZUMAB": "阿仑单抗",
  "ELOTUZUMAB": "埃罗妥珠单抗", "THIOGUANINE": "硫鸟嘌呤", "PEGASPARGASE": "培门冬酶",
  "OFATUMUMAB": "奥法妥木单抗", "VORINOSTAT": "伏立诺他", "THALIDOMIDE": "沙利度胺", "ASCIMINIB": "阿思尼布",
  "CU64 NOTA-PSMAI-PEG-CY55-C' DOTS": "铜-64 来源标识，药名待核", "IVOSIDENIB": "艾伏尼布",
  "PENTOSTATIN": "喷司他丁", "ECULIZUMAB": "依库珠单抗", "ROMIDEPSIN": "罗米地辛",
  "YTTRIUM Y-90 CLIVATUZUMAB": "钇-90 来源标识，药名待核", "BOSUTINIB": "博舒替尼",
  "NECITUMUMAB": "耐昔妥珠单抗", "LOMUSTINE": "洛莫司汀", "SODIUM IODIDE I-131 MIBG": "碘-131 标记物，药名待核",
  "IDELALISIB": "艾代拉里斯", "LUTETIUM LU-177 DOTAEBTATE": "镥-177 来源标识，药名待核",
  "ABT-888 (VELIPARIB)": "维利帕尼",
  "CYTARABINE LIPOSOMAL-DAUNORUBICIN LIPOSOMAL": "阿糖胞苷脂质体与柔红霉素脂质体", "RIPRETINIB": "瑞派替尼",
  "ALDESLEUKIN": "阿地白介素", "MITOTANE": "米托坦", "BEXAROTENE TOPICAL": "外用贝沙罗汀",
  "BLINATUMOMAB": "贝林妥欧单抗", "ABARELIX": "阿巴瑞克", "DUVELISIB": "度维利塞", "ROCILETINIB": "罗西替尼",
  "ETOPOSIDE PHOSPHATE": "磷酸依托泊苷", "TREMELIMUMAB": "替西木单抗",
  "LUTETIUM LU-177 5B1-MVT1075": "镥-177 来源标识，药名待核", "MITOMYCIN OPHTHALMIC": "眼用丝裂霉素",
  "GILTERITINIB": "吉瑞替尼", "SODIUM IODIDE I-131 3F8": "碘-131 来源标识，药名待核", "PRALSETINIB": "普拉替尼",
  "SIROLIMUS TOPICAL": "外用西罗莫司", "CYTARABINE LIPOSOMAL": "阿糖胞苷脂质体",
  "RADIUM RA-223 CHLORIDE": "氯化镭-223", "PEMIGATINIB": "佩米替尼", "CHLORAMBUCIL": "苯丁酸氮芥",
  "SODIUM IODIDE I-131 OMBURTAMAB 8H9": "碘-131 来源标识，药名待核",
  "YTTRIUM Y-90 IBRITUMOMAB TIUXETAN": "钇-90 标记物，药名待核", "MIDOSTAURIN": "米哚妥林",
  "CLOFARABINE": "氯法拉滨", "ARSENIC TRIOXIDE": "三氧化二砷", "TRABECTEDIN": "曲贝替定",
  "ENASIDENIB": "恩西地平", "POLATUZUMAB VEDOTIN": "维泊妥珠单抗", "IDECABTAGENE VICLEUCEL": "伊基奥仑赛",
  "SELINEXOR": "塞利尼索", "TECLISTAMAB": "特立妥单抗", "SELUMETINIB": "司美替尼",
  "SODIUM IODIDE I-131 BC8 ANTICD45": "碘-131 来源标识，药名待核",
  "ASPARAGINASE ESCHERICHIA COLI": "大肠杆菌来源门冬酰胺酶",
};


const sites: Record<string, string> = {
  lung: "肺", bone: "骨", liver: "肝", "lymph nodes": "淋巴结", other: "其他", "cns/brain": "中枢神经系统／脑",
  "intra-abdominal": "腹腔内", pleura: "胸膜", "reproductive organs": "生殖器官", "adrenal glands": "肾上腺",
  breast: "乳腺", prostate: "前列腺", pancreas: "胰腺", colon: "结肠", rectum: "直肠", cecum: "盲肠", bowel: "肠道",
  "sigmoid colon": "乙状结肠", "ascending colon": "升结肠", "descending colon": "降结肠", "transverse colon": "横结肠",
  "rectosigmoid colon": "直乙结肠", "hepatic flexure": "结肠肝曲", kidney: "肾", anus: "肛门", skin: "皮肤",
  "lung - right upper": "右肺上叶", "small intestine": "小肠", "left colon": "左半结肠", "bile duct": "胆管",
  "rectosigmoid colon,bowel": "直乙结肠、肠道", "rectum,colon": "直肠、结肠", "chest wall": "胸壁", unknown: "未知",
};
const variants: Record<string, string> = {
  Missense_Mutation: "错义突变", Frame_Shift_Del: "移码缺失", Frame_Shift_Ins: "移码插入", frameshift_insertion: "移码插入",
  Nonsense_Mutation: "无义突变", Nonstop_Mutation: "终止密码子丢失", In_Frame_Del: "非移码缺失", In_Frame_Ins: "非移码插入",
  Splice_Site: "剪接位点", Splice_Region: "剪接区", Translation_Start_Site: "翻译起始位点", Intron: "内含子",
  "5'Flank": "5′ 侧翼区", "3'Flank": "3′ 侧翼区", "5'UTR": "5′ 非翻译区", "3'UTR": "3′ 非翻译区",
  Silent: "沉默突变", IGR: "基因间区", nonsynonymous_SNV: "非同义单核苷酸变异", RNA: "核糖核酸",
  DELETION: "缺失", INVERSION: "倒位", TRANSLOCATION: "易位", DUPLICATION: "重复",
};
const summaries: Record<string, string> = {
  "Distant metastases/systemic disease": "远处转移或全身性病变", Localized: "局限", Distant: "远处病变",
  "Regional to lymph nodes": "区域淋巴结受累", "Regional both 2and 3": "直接侵犯并累及区域淋巴结",
  "Regional by direct extension": "区域直接侵犯", "Regional, lymph nodes only": "仅区域淋巴结受累",
  "Regional, extension and nodes": "直接侵犯并累及区域淋巴结", "Regional, direct extension": "区域直接侵犯",
  "N/A": "来源未注明", "In situ": "原位", "Unknown/Unstaged": "未知或未分期", "Unstaged  unknown": "未分期或未知",
  "Regional nos": "区域病变（未特指）",
};
const treatments: Record<string, string> = {
  SAMPLE: "取样", PROCEDURE: "操作记录", Chemo: "化疗", Targeted: "靶向治疗", Immuno: "免疫治疗",
  Hormone: "激素治疗", Biologic: "生物治疗", "Bone Treatment": "骨相关治疗", Other: "其他",
  Investigational: "研究性治疗", "Radiation Therapy": "放射治疗",
};
const images: Record<string, string> = {
  MR: "磁共振", CT: "计算机断层扫描", PET: "正电子发射断层显像", SEG: "分割掩膜", "Submitted Films": "送阅影像",
};
const receptors: Record<string, string> = {
  TripleNeg: "三阴性", HRposHER2neg: "激素受体（HR）阳性／HER2 阴性", HER2pos: "HER2 阳性",
};
const oncotree: Record<string, string> = {};
export const descriptions: Record<string, string> = {
  Female: "女", Male: "男", Unknown: "未知", UNKNOWN: "未知", LIVING: "随访时存活", DECEASED: "死亡", LOST: "失访",
  "Stage 1-3": "I–III 期", "Stage 4": "IV 期", Indeterminate: "无法确定", Never: "从不吸烟",
  "Former/Current Smoker": "既往或目前吸烟", Yes: "是", No: "否", Y: "是", N: "否", TRUE: "是", FALSE: "否",
  Primary: "原发", Metastasis: "转移", "Local Recurrence": "局部复发", Stable: "稳定", Instable: "不稳定",
  "Do not report": "不报告", "Do Not Report": "不报告", "Medical Therapy": "药物治疗",
  "No prior medications": "此前无用药记录", "Prior medications to MSK": "到 MSK 就诊前有用药记录",
  "Pathology Reports (NLP)": "病理报告自动提取", CDM: "研究数据来源标识", "ng/ml": "纳克／毫升", "Units/ml": "单位／毫升",
  ...treatments, ...receptors, ...images, ...summaries, ...variants,
};
for (const [code, english, name] of subtypes) {
  oncotree[code] = name;
  descriptions[english] = name;
}
for (const site of ["Lung", "Liver", "Bone", "Pleura", "Lymph Nodes", "CNS/Brain", "Intra-Abdominal", "Reproductive Organs", "Adrenal Glands"]) {
  descriptions[site] = sites[site.toLowerCase()];
}


const aliases: Record<string, string> = {
  phase: "PHASE", sequence: "SEQUENCE", modality: "MODALITY", pcr: "PCR", rcb: "RCB_CLASS", rfsEvent: "RFS_EVENT",
  rfsDays: "RFS_DAYS", survivalDays: "SURVIVAL_DAYS", agent: "AGENT", site: "TUMOR_SITE",
  ONCOTREE_CODE: "oncotree", CANCER_TYPE_DETAILED: "subtype", PRIMARY_SITE: "primarySite", SAMPLE_TYPE: "type",
  GENE_PANEL: "panel", TMB_NONSYNONYMOUS: "tmb", MSI_TYPE: "msi", TUMOR_PURITY: "purity",
};
const pick = (terms: Record<string, string>, key: string) =>
  Object.prototype.hasOwnProperty.call(terms, key) ? terms[key] : undefined;
const canonical = (key: string) => pick(aliases, key) ?? key;
export const fieldLabel = (key: string) => pick(fields, canonical(key)) ?? key;
export const eventTitle = (group: string, fallback = group) => pick(titles, group) ?? fallback;

// Keep classification codes local to their field. A gene symbol can also be an OncoTree code.
const receptorResult = { "0": "阴性", "1": "阳性", "2": "无法确定" };
const levels = { "88": "不适用", "99": "未知或未分期", UNK: "未知", OCCULT: "隐匿期", IIINOS: "III 期（未特指）" };
const coded: Record<string, Record<string, string>> = {
  PHASE: phaseName, SEQUENCE: sequences, MODALITY: images, PROCEDURE_TYPE: images, SOURCE_SPECIFIC: images,
  PCR: { "0": "未达到", "1": "达到" },
  RFS_EVENT: { "0": "末次随访时删失", "1": "发生局部或远处进展，或死亡" },
  RCB_CLASS: { "0": "无残余浸润癌（RCB-0）", "1": "少量残余（RCB-I）", "2": "中等残余（RCB-II）", "3": "广泛残余（RCB-III）" },
  FLAG_OROTOPICAL: { "0": "否", "1": "是" }, er: receptorResult, pr: receptorResult, her2: receptorResult,
  mutations: variants, structural: variants, oncotree, SUMMARY: summaries, SUBTYPE: treatments, receptor: receptors,
  cohort: { NSCLC: "非小细胞肺癌", COLON: "结直肠癌", BREAST: "乳腺癌", PROSTATE: "前列腺癌", PANCREAS: "胰腺癌", ISPY: "乳腺癌" },
  copyNumber: { "2": "扩增", "-2": "深度缺失", "0": "中性", NA: "未提供" },
};

function diagnosis(raw: string) {
  const parts = /^(.+?) \| (.+?) \(M\d+\/\d+ \| C\d+\)$/.exec(raw);
  if (!parts) return "诊断原文待核";
  const type = pick(histology, parts[1]) ?? "组织学名称待核";
  const site = pick(locations, parts[2]) ?? "部位待核";
  return site + " · " + type;
}

export function termName(value: Value | undefined, field = ""): string {
  if (value == null || value === "") return "未提供";
  const raw = String(value);
  const key = canonical(field);
  if (key === "DX_DESCRIPTION" || (!key && raw.includes(" | "))) return diagnosis(raw);
  if (key === "AGENT") return pick(agents, raw) ?? "药物原名待核";
  if (key === "primarySite" || key === "TUMOR_SITE") return pick(sites, raw.toLowerCase()) ?? "部位原名待核";
  if (key === "AJCC" || key === "CLINICAL_GROUP" || key === "PATH_GROUP") {
    return pick(levels, raw) ?? (/^(?:[0-4]|I{1,3}|IV)(?:[A-C][1-3]?)?$/.test(raw) ? raw + " 期" : "分期原码待核");
  }
  if (key === "ECOG" || key === "GLEASON_SCORE") return /^\d+$/.test(raw) ? raw + " 分" : raw;
  if (key === "SEQUENCE" && /[\u4e00-\u9fff]/.test(raw) && !pick(sequences, raw)) return raw;
  const codes = Object.prototype.hasOwnProperty.call(coded, key) ? coded[key] : undefined;
  if (codes) return pick(codes, raw) ?? "原码待核";
  if (key && !pick(fields, key)) return raw;
  const name = pick(descriptions, raw);
  if (name) return name;
  if (!key) return pick(agents, raw) ?? raw;
  if (key === "subtype" && raw !== "未提供") return "亚型原名待核";
  return raw;
}

export function display(value: Value | undefined, field = ""): string {
  const name = termName(value, field);
  if (value == null || value === "" || name === String(value) || name.startsWith(value + " ")) return name;
  return name + "（" + value + "）";
}
