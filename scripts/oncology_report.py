"""Build a local, aggregate-only acceptance index from the checked downloads and browser evidence."""
from __future__ import annotations

import argparse
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
from urllib.parse import urlencode

OUT = Path(__file__).resolve().parents[1] / "output" / "oncology"
REPORT = OUT / "reports"
TITLES = {"msk": "肺癌", "ispy": "乳腺癌"}
FILES = {"csv": "摘要 CSV", "jsonl": "病程 JSONL", "zip": "全队列 ZIP", "strict.zip": "严格队列 ZIP"}
STEPS = (
    ("ingest", "数据接入批次", "查看来源、清单和解析结果"),
    ("govern", "治理批次", "合并来源，核对脱敏、质控和融合"),
    ("dataset", "科研数据集", "查看成员、分组、版本和流转"),
)


def read(name):
    return json.loads((REPORT / name).read_text(encoding="utf-8"))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def site(tenant, route, text, **params):
    require(re.fullmatch("DOC_DB_[0-9a-f]{16}", tenant), "请使用个人科研库编号")
    query = urlencode({"tenantId": tenant, **params})
    return f'<a class="jump" href="http://127.0.0.1:8087/research/{route}?{escape(query)}">{escape(text)} ↗</a>'


def evidence(name, caption):
    require((REPORT / name).is_file(), "缺少证据文件 " + name)
    return f'<a class="proof" href="reports/{escape(name)}">{escape(caption)}</a>'


def batch_steps(tenant):
    sections = []
    for n, (step, name, hint) in enumerate(STEPS, start=1):
        title = f"{n:02}　{name}"
        if tenant:
            title = site(tenant, "batches", title, step=step)
        sections.append(f"<div><b>{title}</b>{hint}</div>")
    return "".join(sections)


def sample(key, item):
    data = item["input"]
    checks = item["checks"]
    strict = checks["strict"]
    is_lung = key == "msk"
    title = "非小细胞肺癌" if is_lung else "乳腺癌多期 MRI"
    source = "MSK-CHORD" if is_lung else "I-SPY 1"
    inputs = (f'{data["patients"]:,} 人 · {data["timelines"]} 类事件' if is_lung else
              f'{data["patients"]:,} 位影像受试者 · {data["clinical"]:,} 位有临床记录')
    note = ("按测序样本确定癌种。严格队列只取单癌种、诊断后有明确药名、随后至少两天有明确进展评估的患者。"
            if is_lung else "严格队列要求四期 MRI 原片、四次长径测量、病理缓解和无复发生存随访记录齐全。")
    link = site(item["tenant"], "oncology", "打开病程")
    versions = site(item["tenant"], "batches", "科研数据集", step="dataset")
    actions = site(item["tenant"], "release", "审批与下载记录")
    return f"""<article><div class="eyebrow">{source}　·　第 {item['version']} 版已发布</div>
      <h3>{title}</h3><p>研究原始范围　{inputs}</p>
      <div class="measure"><div>专题全队列<strong>{checks['patients']:,}<small> 人</small></strong>
      {item['events']:,} 条事件</div><div>严格队列<strong>{strict['patients']:,}<small> 人</small></strong>
      {strict['events']:,} 条事件</div></div><p>{note}</p><div class="links">{link}{versions}{actions}</div></article>"""


def downloads(key, study):
    rows = []
    for code, title in FILES.items():
        info = study["receipts"][code]
        p = OUT / "exports" / (key + "." + code)
        with p.open("rb") as f:
            require(hashlib.file_digest(f, "sha256").hexdigest() == info["sha256"], "下载内容与审批摘要不符")
        require(info["approvals"] == 2 and info["downloads"] >= 1, "审批或下载未完成")
        cell = f'{title}（历史）' if study["format"] == "lingshu-oncology-v1" else f'<a href="exports/{p.name}">{title}</a>'
        rows.append(f"""<tr><td>{TITLES[key]}</td><td>{cell}</td>
          <td>{info['bytes']/1e6:.2f} MB</td><td>双审通过</td><td>{info['downloads']} / {info['limit']}</td>
          <td><details><summary>{info['sha256'][:12]}…</summary>
          <code>{info['sha256']}</code><br>申请编号 <code>{escape(info['id'])}</code></details></td></tr>""")
    return "".join(rows)


def partition(key, study):
    rows = []
    for name, group in (("全队列", study["checks"]), ("严格队列", study["checks"]["strict"])):
        counts = group["splits"]
        require(sum(counts.values()) == group["patients"], "分组数量不一致")
        segments = "".join(f'<i style="width:{100*counts[k]/group["patients"]:.4f}%"></i>' for k in ("TRAIN","VAL","TEST"))
        rows.append(f"""<div class="group"><b>{TITLES[key]} · {name}</b>
          <div class="bar" aria-hidden="true">{segments}</div>
          <span>训练 {counts['TRAIN']:,}　验证 {counts['VAL']:,}　测试 {counts['TEST']:,}</span></div>""")
    return "".join(rows)


def generate(mixed=""):
    receipts, px = read("receipts-both.json"), read("pixels.json")
    api, browser, batches = read("http-both.json"), read("browser-both.json"), read("batches.json")
    require(all(r["status"] == "PASS" for r in (receipts, api, browser, batches)), "仍有验收未通过")
    require(px["complete"] and (px["series"], px["instances"]) == (9032, 387680), "原片尚未完成逐个校验")
    studies = receipts["studies"]
    for key in TITLES:
        s = studies[key]
        require(s["status"] == "PUBLISHED" and s["auditValid"], "工作空间发布或审计未通过")
        require(s["checks"]["patients"] == s["checks"]["reconciliation"]["sourceMatched"], "来源对账不符")
        require(s["input"] == api["studies"][key]["input"] == browser["studies"][key]["input"], "验收的原始数据范围有变化")
        other = api["studies"][key]["checks"]
        for prop in ("patients", "events", "splits", "labels", "series", "instances"):
            require(s["checks"][prop] == other[prop], "本机与隔离环境核对失败 " + prop)
        for prop in ("patients", "events", "splits"):
            require(s["checks"]["strict"][prop] == other["strict"][prop], "严格队列核对失败 " + prop)
        require(s.get("format") in ("lingshu-oncology-v1","lingshu-oncology-v2"), "请用当前版本重新校验下载回执")
    require(studies["msk"]["tenant"] != studies["ispy"]["tenant"], "两项研究应在不同科研库中")
    require(studies["ispy"]["input"]["frames"] == px["frames"], "影像帧数不符")
    require(all(studies["ispy"]["storage"][k] == px[k] for k in ("series","instances","frames")),
            "登记原片与本机像素缓存未能完整对应")
    cards = "".join(sample(k, studies[k]) for k in TITLES)
    rows = "".join(downloads(k, studies[k]) for k in TITLES)
    split = "".join(partition(k, studies[k]) for k in TITLES)
    links = intro = ""
    if mixed:
        intro = "<p>点击下方分类可直接进入多模态示例库。两个肿瘤专题库各有自己的批次和数据集。</p>"
        links = site(mixed, "workbench", "治理与融合工作台") + site(mixed, "projects", "项目管理")
    proofs = "".join(evidence(k, l) for k, l in (
        ("receipts-both.json","本机审批与摘要"), ("pixels.json","逐实例像素检查"), ("http-both.json","接口与恢复"),
        ("browser-both.json","浏览器全流程"), ("batches.json","批次流转"),
        ("batches/intake-ledger-390.png","接入台账翻页"), ("batches/datasets-ledger-390.png","版本检索"),
        ("batches/govern.png","治理批次"), ("batches/fusion.png","融合范围"),
        ("batches/workbench-390.png","手机工作台"), ("browser/msk-desktop.png","肺癌病程"),
        ("browser/ispy-compare.png","多期原片"), ("browser/ispy-seg.png","分割对照"),
        ("batches/quality.png","质量校验")))
    legacy = ""
    if (REPORT/"legacy/acceptance.json").is_file() and (REPORT/"legacy/workflow.json").is_file():
        old, workflow = read("legacy/acceptance.json"), read("legacy/workflow.json")
        require(old["status"] == workflow["status"] == "PASS", "既有公开库回归未完成")
        legacy = f"另用 {old['sourceFiles']} 份原始样本回归 {len(old['formats'])} 种输入和两个既有公开库的流程。"
        proofs += evidence("legacy/acceptance.json", "原有格式回归") + evidence("legacy/workflow.json", "两库回归")
    recovery = ""
    if receipts.get("restoredMatch") is True:
        require(all(re.fullmatch(r"[A-F0-9]{64}", s["auditHead"]) for s in studies.values()), "恢复核验缺少审计摘要")
        recovery = (f"本机库与恢复副本逐项核对通过。两边的患者分组、病程、导出摘要和审计链一致，"
                    f"肺癌 {studies['msk']['auditEntries']} 条审计记录，乳腺癌 {studies['ispy']['auditEntries']} 条。"
                    "原片核对使用同一份外部缓存，常规备份不包含该缓存。")
    when = escape(receipts["completed"][:19].replace("T"," "))
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>肿瘤专题库治理与融合 · 本机验收记录</title><style>{STYLE}</style>
    <header><div><b>灵枢　 /　 多模态科研库</b><span>本机验收　{when}</span></div></header>
    <main><div class="eyebrow">公开数据 · 单院试点</div><h1>肿瘤专题库治理与融合</h1>
    <p class="lead">2 个科研库完成本机测试发布，4 个数据集版本共下载 8 份文件。原始资料、患者分组、审批和下载摘要逐项核对通过。</p>
    <nav><a href="#cohorts">两套专题库</a><a href="#batches">批次管理</a><a href="#quality">数据核对</a>
    <a href="#exports">下载文件</a><a href="#proof">验收证据</a></nav>
    <section id="cohorts" class="grid">{cards}</section>
    <section id="batches"><h2>批次管理与版本追踪</h2>
    <article>{intro}<div class="steps">{batch_steps(mixed)}</div>
      <p>隔离浏览器测试接入 {batches['ingestion']} 个来源，合并其中 {batches['merged']} 个，核对三类原件，冻结 {batches['frozen']} 个事件，完成归档、恢复、发布和双审下载。另检查手机布局。</p>
      <div class="links">{links}<a href="../../docs/batch-management.md">操作指南</a></div></article></section>
    <section id="quality"><h2>数据核对</h2>
    <article><p>肺癌按患者逐条核对事件、样本和基因检测。全队列中有 {studies['msk']['checks']['labels']:,} 条原研究标为进展或未进展的评估。
    严格队列按事件顺序重新计算，与冻结名单逐人一致。</p>
    <p>I-SPY 1 的 {studies['ispy']['input']['patients']:,} 名受试者中，
    {studies['ispy']['input']['fourPhasePatients']:,} 人有四期原片，{studies['ispy']['input']['measurementsAndOutcome']:,} 人有四期长径和完整结局，
    同时满足两项条件的有 {studies['ispy']['checks']['strict']['patients']:,} 人。</p>
    <p>完整解码 {px['series']:,} 个序列、{px['instances']:,} 个实例和 {px['frames']:,} 帧。
    已逐序列核对本机原片缓存、文件摘要和数据库登记的实例与帧数。
    包含 {px['MR']:,} 个 MR 和 {px['SEG']:,} 个 SEG 序列。{px['variableSizes']:,} 个序列存在不同帧尺寸，{px['rgbFrames']:,} 帧为彩色。
    {px['charsetWarning']:,} 个序列有字符集提示。{px['burnedInUnknown']:,} 个序列缺少完整的无烧录文字声明，仍须人工核对。专题导出不含原片像素。</p>
    <p>病程中的评估、长径和分割资料来自公开研究。病理切片预览另用公开 NDPI 文件验证，未做临床复核。</p>
    <h3>同一患者跨版本保持分组</h3>{split}</article></section>
    <section id="exports"><h2>已审批的本机下载文件</h2>
    <p>历史文件仅供核对已批准的摘要和次数，不提供下载入口。展开摘要可核对完整 SHA-256 和申请编号。下载用量记录的是验收时已使用次数与批准次数。</p>
    <div class="scroll" role="region" aria-label="本机导出清单" tabindex="0"><table>
      <thead><tr><th>专题</th><th>格式</th><th>大小</th><th>审批</th><th>下载用量</th><th>文件摘要</th></tr></thead>
      <tbody>{rows}</tbody></table></div></section>
    <section id="proof"><h2>验收证据</h2><article><p>本机导出的 8 份文件均经两个不同测试审核账号审批。
    {recovery}独立临时库另测重启、恢复和撤回，未撤回本机的测试发布。{legacy}</p><div class="links">{proofs}</div></article></section>
    <aside><b>使用范围</b><p>本机软件验收使用公开研究数据。全病程表示已记录的纵向资料，个体可能缺少部分环节。测试角色的操作不能代替医生审核。
    本次没有对外发布，也未验证院内生产数据库、真实医疗数据或临床效果。</p>
    <p><a href="https://github.com/cBioPortal/datahub/tree/d5f07cdbc33a25089222f91c6ec07a972da783a4/public/msk_chord_2024">MSK-CHORD</a> · Jee 等，2024，CC BY-NC-ND 4.0，仅作本地非商业验证，请勿对外分发加工结果。
    <a href="https://www.cancerimagingarchive.net/collection/ispy1/">I-SPY 1</a> · Newitt、Hylton 等，TCIA，2016，CC BY 3.0。平台重编编号、分龄并关联资料。原始来源及像素文件需要单独备份。
    <a href="../../docs/oncology.md">接入与备份说明</a></p></aside></main></html>"""

STYLE = """
*{box-sizing:border-box}html{background:#f2f6f7;color:#193749;font:15px/1.75 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft Yahei",sans-serif;font-variant-numeric:tabular-nums}
body{margin:0}header{background:#153948;color:#f2ffff}header>div,main{width:min(1080px,92%);margin:auto}
header>div,.links,nav{display:flex;gap:12px;align-items:center;flex-wrap:wrap}header>div{justify-content:space-between;padding:15px 0;gap:4px}
header span{font-size:13px;color:#cfdee3}main{padding:34px 0}h1,h2,h3,b,strong{line-height:1.45}
h1{font-size:clamp(25px,4vw,37px);margin:5px 0}h2{font-size:21px;margin:0 0 14px}h3{font-size:20px;margin:5px 0 8px}
p{margin:5px 0 12px;color:#456073}.lead{font-size:16px}.eyebrow{color:#176b68;font-size:13px;font-weight:650;letter-spacing:.04em}
a{color:#075e7c;text-underline-offset:4px}a:hover{color:#007865}nav{gap:10px 26px;border-bottom:1px solid #d6e3e7;padding:9px 0 14px}
nav a,.jump,.proof{text-decoration:none;font-weight:600}nav a:hover,.jump:hover,.proof:hover{text-decoration:underline}
section,aside{margin-top:28px;scroll-margin-top:16px}article,.scroll{background:white;border:1px solid #d6e3e7;border-radius:9px;padding:23px;min-width:0}
.grid,.measure,.steps,.group{display:grid;gap:18px;grid-template-columns:repeat(2,minmax(0,1fr))}
.grid article{border-top:3px solid #196373;display:flex;flex-direction:column}.grid article:nth-child(2){border-top-color:#268178}
.measure{padding:15px 0;border-block:1px solid #dde8eb;margin:6px 0 10px;font-size:13px;color:#546c78}
.measure strong{display:block;font-size:31px;color:#173f53}.measure small{font-size:14px;font-weight:500}
.measure div+div{border-left:1px solid #dce8ea;padding-left:20px}.links{gap:9px 18px;margin-top:auto;padding-top:9px;font-size:14px}
.steps{grid-template-columns:repeat(3,1fr);font-size:14px;color:#516877;margin-bottom:15px}
.steps b{display:block;color:#1b4356;margin-bottom:6px}.group{grid-template-columns:165px 1fr 315px;align-items:center;font-size:14px;padding:9px 0}
.bar{display:flex;height:10px;border-radius:3px;overflow:hidden}.bar i{background:#176480}.bar i+i{background:#298a81}.bar i:last-child{background:#b7d5df}
.scroll{overflow:auto;padding:0}table{border-collapse:collapse;text-align:left;width:100%;min-width:730px;font-size:14px}th,td{padding:13px 18px;border-bottom:1px solid #e5edef}
th{background:#e8f1f3;color:#334e5c}summary{cursor:pointer;color:#12647e}td:last-child{width:24%}code{overflow-wrap:anywhere}
.proof{padding:6px 10px;background:#eef5f6;border-radius:4px}aside{padding:18px 20px;border-left:3px solid #86adae;background:#eaf2f3;font-size:14px}
@media(max-width:850px){.steps{grid-template-columns:1fr 1fr}.group{grid-template-columns:148px 1fr;gap:7px}.group span{grid-column:1/-1}.grid{grid-template-columns:1fr}}
@media(max-width:550px){main{padding:24px 0}article{padding:16px}.steps{grid-template-columns:1fr;gap:11px}.measure{gap:8px}.measure strong{font-size:26px}
.measure div+div{padding-left:12px}nav{font-size:14px;gap:6px 18px}aside{padding:12px}header>div{display:grid}.group{font-size:13px}.group span{font-size:12px}}
@media screen and (max-width:820px){
table,tbody{display:block;min-width:0}thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
tr{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:5px 10px;padding:14px;border-bottom:1px solid #d6e3e7}
tr:last-child{border:0}td{padding:0;border:0;font-size:13px}td:first-child,td a{font-weight:600}
td:nth-child(4){color:#176b68}td:nth-child(5){grid-column:2/-1}td:nth-child(5)::before{content:"已下载 "}
td:last-child{width:auto;grid-column:1/-1}summary::before{content:"文件摘要　"}}
@media print{html{background:white;font-size:10pt}main,header>div{width:100%}header{background:white}header span,header b{color:#193749}
main{padding:5px 0}nav{display:none}article,aside,tr{break-inside:avoid}.scroll{overflow:visible}table{min-width:0;font-size:9pt}th,td{padding:6px}}
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mixed-tenant", default="", help="可选，含文书、影像和切片的示例科研库编号")
    args = parser.parse_args()
    os.umask(0o077)
    output = OUT / "验收报告.html"
    output.write_text(generate(args.mixed_tenant), encoding="utf-8")
    print(output)
