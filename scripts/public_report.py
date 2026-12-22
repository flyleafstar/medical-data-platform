"""Write an offline acceptance record from observed checks. Do not embed original records."""
from __future__ import annotations

from datetime import datetime
from html import escape
from pathlib import Path
from urllib.parse import quote

# Format, kind of input, local sample, exact scope. Paths are relative to output/public-data.
EXAMPLES = [
    ("CSV", "转换表", "packages/pilot-visits.csv", "就诊、检验分别导入单院工作台，确认字段、复核并转入科研库。"),
    ("TSV", "转换表", "packages/tables-plain.zip", "ZIP 内的 labs.tsv 按制表符分列，保留检验项目和单位。"),
    ("CSV.GZ", "原表", "packages/mimic-hosp.zip", "保留 MIMIC-IV 七份压缩原表，按患者与住院号联合匹配。"),
    ("TSV.GZ", "转换表", "packages/tables-gzip.zip", "压缩前后检验值逐项相符。"),
    ("XLS", "转换表", "packages/tables.xls", "旧版 Excel 的 HIS、LIS 两张工作表。"),
    ("XLSX", "转换表", "packages/tables.xlsx", "两张工作表归入一份文件清单，并检查浏览器上传结果。"),
    ("ZIP", "重排原件", "packages/reverse-mr.zip", "反序存放 130 份 MR，按空间位置还原并逐份比对。"),
    ("TXT", "提取正文", "packages/report.txt", "核对去标识后的文书正文。"),
    ("XML", "标准示例", "sources/docs/sampleCCD.xml", "HL7 CDA 临床文书，提取正文。"),
    ("JSON", "标准示例", "sources/docs/diagnosticreport-example.json", "FHIR 报告及只含一份报告的 Bundle。"),
    ("PDF", "嵌入与转换", "packages/report.pdf", "核对原始文字层及扫描版。无文字层时本地识别，需人工对照。"),
    ("DCM", "原文件", "sources/dicom/emri_small_RLE.dcm", "单帧、多帧、不同编码，逐帧比对原片解码结果。"),
    ("DICOM", "同内容副本", "packages/mr.dicom", "大端 DICOM 原始字节，更换扩展名。"),
    ("IMA", "原文件与副本", "sources/dicom/siemens-mr.IMA", "西门子 MR 拼接图按单帧显示，禁用跨切面测距。另测隐式 VR 副本。"),
    ("SVS", "原文件", "sources/slides/CMU-1-Small-Region.svs", "缩略图及不同分辨率的图块。"),
    ("NDPI", "原文件", "sources/slides/Small.ndpi", "原件只读预览，核对分层图块与缩放。"),
    ("TIF", "原文件与转换", "sources/slides/mitosis.tif", "显微图像、灰度与浮点 RGB 多页图，逐页核对显示值。"),
    ("TIFF", "原文件与转换", "sources/slides/brain.tiff", "10 页 16 位灰度，逐页比对像素与翻页显示。"),
    ("PNG", "原文件与转换", "sources/slides/ihc.png", "免疫组化及细胞图像，解码后比对像素。"),
    ("JPG", "原文件与转换", "sources/slides/retina.jpg", "眼底图像，核对尺寸与解码像素。"),
    ("JPEG", "转换图", "packages/region.jpeg", "从真实 SVS 裁出 672 × 512 区域，编码后验证。"),
    ("SVG", "转换图", "packages/mr-grid.svg", "用 MR 灰度生成静态矩形网格，检查显示与回读。"),
]


def rows_for(formats, root):
    missing = {f for f, *_ in EXAMPLES} - formats
    if missing:
        raise ValueError("未成功读取以下格式 " + ", ".join(sorted(missing)))
    for fmt, origin, path, note in EXAMPLES:
        if not (root / path).is_file():
            raise FileNotFoundError(path)
        yield dict(format=fmt, origin=origin, file=path, note=note)


def write_html(report, sources, dest):
    if not report["browser"] or report["status"] != "PASS":
        raise ValueError("完整验收报告需要浏览器测试结果")
    checks = report["checks"]
    labs = next(r for r in checks if "linkedLabs" in r)
    web = next(r for r in checks if "views" in r)
    volume = next(r for r in checks if "sourcePlane" in r)
    frames = next(r["framesIncludingDerived"] for r in checks if "framesIncludingDerived" in r) + volume["files"]
    modalities = sorted({r["modality"] for r in checks if "modality" in r})
    mask = next(r for r in checks if "knownMarkers" in r)
    formats = report["formats"]
    when = datetime.fromisoformat(report["completedUtc"]).astimezone().strftime("%Y-%m-%d %H:%M %z")
    rows = "".join(
        f'<tr><th scope="row">{entry["format"]}</th><td>{entry["origin"]}</td>'
        f'<td>{entry["note"]}</td><td><a href="../{quote(entry["file"])}">{escape(Path(entry["file"]).name)}</a></td></tr>'
        for entry in formats
    )
    provenance = "".join(
        f'<li><a rel="noreferrer" href="{escape(item["url"], quote=True)}">{escape(item["path"])}</a>'
        f' · {item["size"]:,} 字节<code>{item["sha256"]}</code></li>' for item in sources
    )
    shots = "".join(
        f'<a href="../../playwright/public-data/{name}-desktop.png">{label}桌面</a>'
        f'<a href="../../playwright/public-data/{name}-mobile.png">{label}手机</a>'
        for name, label in (("mimic", "原表"), ("workbook", "表格"), ("mr", "多帧 MR"), ("mosaic", "拼接图"), ("volume", "正交视图"), ("local", "本地预览"), ("ndpi", "切片"), ("emr", "文书"), ("ocr", "扫描校对"))
    )
    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>公开医疗样本 · 本地验收报告</title>
<style>
*{{box-sizing:border-box}} body{{margin:0;background:#f1f5f8;color:#19374b;font:15px/1.65 system-ui,sans-serif}}
main{{max-width:1080px;margin:30px auto;padding:0 18px 38px}}h1,h2,p{{margin:0 0 10px}}
header,section,details{{background:white;border:1px solid #d6e2e9;padding:24px;margin-bottom:14px;border-radius:8px}}
h1{{font-size:clamp(23px,4.5vw,32px)}}h2,summary{{font-weight:650;font-size:19px}}summary{{cursor:pointer}}
small{{color:#486575}}a{{color:#07608b;text-underline-offset:3px;overflow-wrap:anywhere}}
strong{{color:#00675e}}.stats{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:18px 0}}
.stats div{{border-left:3px solid #138477;padding-left:14px}}b{{display:block;font-size:27px;line-height:1.25;font-variant-numeric:tabular-nums}}
aside{{background:#fff6e7;color:#714000;padding:12px 15px;border-left:3px solid #c88115}}
nav{{display:flex;flex-wrap:wrap;gap:8px 22px}}table{{width:100%;border-collapse:collapse;table-layout:fixed}}
th,td{{padding:11px 9px;border-bottom:1px solid #e0e9ee;text-align:left;overflow-wrap:anywhere;vertical-align:top}}
thead{{background:#edf4f7}}th:first-child{{width:12%}}th:nth-child(2){{width:16%}}th:last-child{{width:27%}}
li{{margin:10px 0}}code{{display:block;color:#496679;font-size:12px;overflow-wrap:anywhere}}
@media(max-width:680px){{main{{padding:0 10px 20px;margin:12px auto}}header,section,details{{padding:16px}}
.stats{{grid-template-columns:1fr 1fr}}b{{font-size:22px}}table,tbody{{display:block}}thead{{display:none}}
tr{{display:grid;grid-template-columns:90px 1fr;border-bottom:1px solid #d3e0e6;padding:10px 0}}
th,td{{border:none;padding:3px}}th:first-child{{width:auto}}td:nth-child(n+3){{grid-column:1/-1}}}}
</style></head><body><main>
<header><small>灵枢 · 多模态科研库　/　{when}</small>
<h1>公开医疗样本验收报告</h1>
<p><strong>本次覆盖的 {len(formats)} 种输入格式均已通过本地测试。</strong>测试环境为 Java、Python、H2、SQLite 与 Chrome。</p>
<div class="stats">
<div><b>{len(sources)}</b>校验通过的来源文件</div><div><b>{labs["linkedLabs"]:,}</b>已关联的检验</div>
<div><b>{frames}</b>影像帧次（含复用）</div><div><b>{web["views"]}</b>浏览器场景</div>
</div>
<aside>本次用公开样本检验软件兼容性，部分文件为格式转换或扩展名副本。扫描件在本机运行 OCR，需人工复核。未接入医院生产系统、DM8、Doris 或院内大模型服务，也未评估临床准确性。</aside>
</header>
<section><h2>数据核对</h2>
<p>MIMIC-IV Demo 原表有 {labs["patients"]} 名患者、{labs["admissions"]} 次住院和 {labs["labRows"]:,} 条检验。
其中 {labs["noAdmissionId"]:,} 条缺少住院号，保留在加密原件中。其余 {labs["linkedLabs"]:,} 条逐项核对。训练、验证、测试集间没有患者重复。</p>
<p>单院 CSV 流程使用有单位的 1,000 条检验和 275 次住院，日期统一前移 73,048 天，直接导入的原表保留原始日期。
双人审核后下载并校验 CSV、JSONL、ZIP。备份恢复后重新读取 130 层 MR。</p>
<p>影像覆盖 {", ".join(modalities)}。西门子 MR 拼接图通过调窗和重置验证。RTDOSE 仅检查像素，未做剂量计算。扫描件可以对照原页修订，核对前会从发布结果中排除。</p>
<p>另检查了脱敏文书、CSV 和下载包解压后的 {mask["zipEntries"]} 个条目，未检出 {mask["knownMarkers"]} 项已知英文身份、日期和路径特征。这项回归检查无法证明所有隐私信息都已清除。</p>
<nav><a href="acceptance.json">逐项结果 JSON</a><a href="../packages/">本地试用文件</a>
<a href="../../../docs/public-data-validation.md">操作与范围说明</a></nav></section>
<section><h2>输入格式与本地样本</h2>
<p>建议在新建的空白科研库中按行分别导入。含相同记录的不同编码副本需分开测试。单院工作台仅接收指定的就诊及检验 CSV。</p>
<table><thead><tr><th>格式</th><th>来源</th><th>通过的检查</th><th>本地文件</th></tr></thead><tbody>{rows}</tbody></table></section>
<section><h2>页面验证</h2><p>共 {web["views"]} 个场景，浏览器错误 {web["errors"]} 个。包含 {len(web["mobile"])} 组手机布局检查。</p>
<p>通过融合事件的 360° 档案核对文书、原页、影像首尾帧和切片图块。扫描件在质量校验中核对。另在浏览器直接读取 21 份 DICOM 文件，合计 101 帧。预览未发起业务请求或上传。</p>
<nav>{shots}</nav></section>
<details><summary>来源与 SHA-256 校验值（{len(sources)} 份）</summary>
<p>共 {report["sourceBytes"]:,} 字节，含说明、许可和预期拒绝的反例。点击来源链接将访问公开网站。</p>
<ol>{provenance}</ol></details>
</main></body></html>"""
    dest.write_text(html, encoding="utf-8")
