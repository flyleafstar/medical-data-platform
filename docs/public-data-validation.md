# 公开医疗数据验收与复跑指南

本轮在本机验证 **22 种输入格式**。仓库保存下载地址、SHA-256 摘要、测试和生成脚本。样本、预览和验收结果仅保存在本地 `output/`。下方数字是对这份固定清单的本机实测结果。

## 直接试用

用操作员账号进入[多模态科研库](http://127.0.0.1:8087/research/)，在**空白科研库**的“数据接入”中上传一个样本。单院工作台的接入口保留就诊和检验 CSV 约束。所有样本均用于软件验证，各来源没有共同的患者关系。

| 想验证的操作 | 本地文件，位于 `output/public-data/` | 预期结果 |
|---|---|---|
| 七张真实压缩表一起导入 | `packages/mimic-hosp.zip` | 100 名患者、275 次住院、79,307 条精确关联检验。核对回执中的 28,420 条缺住院号记录 |
| 试用双工作表 Excel | `packages/tables.xlsx` | 清单显示 HIS 和 LIS，入库 275 次就诊、1,000 条检验 |
| 扫描件核对 | `packages/scan.pdf` | 「质量校验 → 异常拦截与修复队列 → 核对扫描原页」，检查识别文字、脱敏占位符和日期，确认后重新质控 |
| 多帧 MR | sources/dicom/emri_small_RLE.dcm | 「数据融合 → 360° 档案 → 原件核对」中查看第 1 帧和第 10 帧，检查翻帧和重置 |
| 西门子 MR 拼接图 | sources/dicom/siemens-mr.IMA | 一幅图包含多个切面，按整帧显示。可以调窗和重置 |
| 反序 MR | packages/reverse-mr.zip | 130 层按空间位置还原并逐层比对原件。打开 3D 正交 MPR 核对另外两个切面 |
| 分层切片 | sources/slides/Small.ndpi | 从档案打开 19,840 × 16,384 像素切片，检查缩放和图块读取 |
| 多页图像 | sources/slides/brain.tiff | 打开 10 页 16 位灰度图，切换原件页核对 |

在数据接入页点击「本地 DICOM 预览」可直接查看单一序列，不上传文件。平台仅对已入库且空间方向、间距校验合格的规则序列提供正交视图。

多个来源请从[批次管理](batch-management.md)选择相应的治理范围，核对各来源与事件的关联。另有独立的[肿瘤专题库指南](oncology.md)，用于核对真实纵向记录和多期影像。

`packages/` 内是可单独试用的文件。无效 PDF 和含空白单位的单院 CSV 另放在 `expected-rejections/`，只用于验证系统能否拒绝或标记错误。上游样本中另有两个已知异常文件，详见下方说明。

有些文件是同一数据的不同编码或压缩副本。请分批测试，多份表格使用不同空白科研库，避免人为重复。标准的院内批次演练使用 `packages/pilot-visits.csv` 与 `packages/pilot-labs.csv`，按[单院操作顺序](local-development.md)分别复核、发布和转入。

## 复现整套测试

首次安装依照 [README](../README.md) 准备 Python 3.12、Node.js、Java 21、Maven、curl 和 Chrome。在项目根目录执行以下命令。构建前若已有本项目服务占用程序包，先用 `make stop` 正常停止服务，按需用 `make data-backup` 留存本地副本。

```bash
make setup
make check
make browser-check
make public-check
```

- `make check` 包括构建和离线格式回归。常规 CI 不下载公开医疗样本。
- `make public-data` 单独准备数据，首次运行会补装生成旧版 Excel 样本的 `xlwt`。执行 `make public-check` 也会自动完成该准备过程，并校验所有文件。
- 内网复跑可先在允许下载的环境准备依赖和原文件，确保测试机装有项目依赖、Chrome 及 [xlwt](../tests/fixtures/public/requirements.txt)，将 `output/public-data/sources/` 按原目录迁移至测试机，再用 `make public-check-offline`。它重新校验本地文件并生成转换样本，不请求上游网站。
- 暂时没有浏览器时可执行 `source scripts/toolchain-env.sh` 后运行 `ai-ascend-qwen/.venv/bin/python scripts/public-check.py --offline --skip-browser`，只生成 `http-only.json`，不计作浏览器验收。
- 测试通过临时目录和独立端口启动真实 Java 网关和 Python 服务。创建临时账号，上传、质控、融合、复核、双人审批、限次下载，在新目录恢复备份后重新登录，核对影像和原件。退出时清理临时库。现有 `.data/` 不参与测试。
- 先核对本次命令退出码与报告时间。完整结果在 `output/public-data/reports/acceptance.html` 和 `acceptance.json`，浏览器记录和桌面、手机截图在 `output/playwright/public-data/`。测试失败时请保留旧的通过记录并核对本次日志。

总体验收按每次命令输出及报告时间核对。浏览器脚本会检查桌面和手机布局、实际渲染像素、翻帧、图像页和扫描件复核，医院环境需另行验证。

## 复跑两个公开科研库

执行过 `make public-data` 或 `make public-check`，且当前程序包已构建时，运行 `make public-workflow`。该命令按清单离线校验 48 份原文件，在临时端口重新建库。它不会改动正在使用的科研库。运行约需数分钟，命令成功时写入 `output/public-data/reports/workflow.json`。程序退出后临时库和文件自动清理，报告保留本轮计数与下载摘要。不同运行生成的库、数据集及申请编号各不相同。

| 验收点 | 固定公开样本的预期结果 |
| --- | --- |
| 接入和质控 | 两个库共 18 批、169 个入库文件。报告源文件、压缩包和解包后的文件按不同口径计数。检查两库各 5 条内置规则已启用，扫描件复核独立处理。自定义表达式仅保存配置。 |
| 住院及检验 | 100 个患者主索引、275 次住院。252 次有检验，23 次仅有就诊。79,307 条按原表核对住院归属、项目、单位、数值与患者内日期偏移。缺住院号的 28,420 行只保留在原件中。 |
| 检验保护 | 保留数值和放行清单中的分类结果。276 条其他非空自由文本在发布时标记 `resultTextWithheld`，与 5,424 条原始空值分开。 |
| 融合 | 全局重算保留各场景的检验和影像窗口。无可靠就诊关系的 33 项资料作为独立事件，不把跨来源样本拼成同一位患者。 |
| 原件核对 | 以同源 PDF 和 TXT 核对扫描表，保留脱敏占位符。9 份文书、13 组影像共 195 帧、11 份切片或图像共 22 页 |
| 发布 | 操作账号不能发布自身编辑的版本。用独立测试角色发布和审批。正式多模态数据集选 30 个原件，3 份同源转换件不重复入组 |
| 导出及回读 | 两库各验证 CSV、JSONL 和 ZIP。检查两次审核、申请人、下载上限、文件摘要、清单、已知标识符、成员分组及质控状态。DICOM 像素未核验时禁止按已脱敏归档，导出不含原片 |

普通库 ZIP 仅含 manifest.json、episodes.jsonl、cohort_wide_table.csv 和 README_DATA_DICTIONARY.md。成员和分组冻结后，申请导出时生成文件快照。科研库版本变化后需重新走发布与申请。

## 数据从哪里来

[来源清单](../tests/fixtures/public/sources.json)登记 48 份上游文件，共 63,458,697 字节，含 2 份说明与许可、预期拒绝的文件和包含 130 个 DICOM 文件的压缩包。脚本拒绝长度或摘要不符的文件，发现本地缓存有差异时不覆盖。查明来源变化后再单独更新清单。

| 来源 | 样本和用途 |
|---|---|
| Johnson 等（2023），[PhysioNet · MIMIC-IV Clinical Database Demo 2.2](https://physionet.org/content/mimic-iv-demo/2.2/)，[DOI 10.13026/dp1f-ex47](https://doi.org/10.13026/dp1f-ex47) | 公开的脱敏住院数据，使用公开演示子集的 7 张表。随附 README 与 [ODbL 许可](https://physionet.org/files/mimic-iv-demo/2.2/LICENSE.txt)。没有从该数据获取原始自由文本病历 |
| [pydicom 3.0.2](https://github.com/pydicom/pydicom/blob/v3.0.2/src/pydicom/data/test_files/README.txt) 与 [pydicom-data](https://github.com/pydicom/pydicom-data) | 19 个 DICOM 测试文件，包含同源图像的不同编码版本和已知异常文件 |
| [Chris Rorden · dcm_qa](https://github.com/neurolabusc/dcm_qa) | 西门子原生扩展名 `.IMA`，保留 720 × 720 MR 拼接图的完整 DICOM 字节。仅缩短本地文件名 |
| [3D Slicer DICOMReaders](https://github.com/Slicer/Slicer/blob/main/Applications/SlicerApp/Testing/Python/DICOMReaders.py) | 按官方摘要下载 deidentifiedMRHead 的一组 130 层 MR。逆序重打包只改变路径与顺序 |
| [HL7 FHIR R4](https://hl7.org/fhir/R4/diagnosticreport-example.json.html)、[CDA](https://github.com/HL7/CDA-core-2.0/blob/master/examples/sampleCCD.xml) 与 [CDA 示例](https://github.com/HL7/CDA-core-sd/blob/master/input/examples/clinicaldocument-example.xml) | 标准示例文书。文字版 PDF 从 FHIR 的 presentedForm 字段提取，渲染为扫描版后测试本机 OCR。示例不属于 MIMIC 患者 |
| [libvips](https://github.com/libvips/libvips/blob/master/test/test-suite/images/CMU-1-Small-Region.svs)、[OpenSlide](https://github.com/openslide/openslide-python/blob/main/tests/fixtures/small.svs)、[Kitware](https://data.kitware.com/#folder/5afd931d8d777f15ebe1b0ec) | 两份 Aperio SVS 和两份 Hamamatsu NDPI，核对缩略图、图块和层级 |
| [scikit-image 图像库](https://scikit-image.org/docs/stable/api/skimage.data.html)、[原始来源说明](https://gitlab.com/scikit-image/data/-/blob/master/README.md)、[官方摘要](https://github.com/scikit-image/scikit-image/blob/v0.25.2/skimage/data/_registry.py) | 眼底、免疫组化、显微图像、10 页灰度图及两份微型 TIFF 格式测试文件 |

## 22 种输入的核对口径

| 类型 | 覆盖情况 |
|---|---|
| CSV、TSV、CSV.GZ、TSV.GZ、XLS、XLSX、ZIP | 原表导入另测。转换表每组覆盖 275 条就诊和 1,000 条数值检验，逐行核对就诊、项目、单位、结果。单院 CSV 的日期统一前移 73,048 天以适配既有日期校验，另外检查 2 条单位只有空格的记录会被拦截。原生研究表没有做这次前移 |
| TXT、XML、JSON、PDF | 9 份文书。CDA 正文、FHIR 报告、提取文本和文字版 PDF、扫描版 PDF 均能入库。脱敏前，文字版读取 1,163 个字符，扫描版 OCR 生成 712 个字符。字符数不能用作识别准确率 |
| DCM、DICOM、IMA | 18 份有效 pydicom 文件共 98 帧、1 份西门子拼接图及 130 份 Slicer 原片。复用 3 帧验证扩展名副本和 PACS 索引，共检查 232 帧次。覆盖 CT、MR、US、CR、NM 和 RTDOSE 的像素读取与显示，含 9 种传输语法。`.dicom` 后缀用大端 DICOM 副本验证。`.ima` 同时测试了原始拼接图和隐式 VR 副本。未验证非 DICOM 的早期私有 IMA 文件 |
| SVS、NDPI、TIF、TIFF、PNG、JPG、JPEG、SVG | 17 份切片与图像文件。原生图像之外，从 SVS 裁出同一区域生成 5 种编码副本，MR 灰度网格生成静态 SVG。普通多页 TIFF 逐页读取，浮点 RGB 样本按 0 至 1 映射到 8 位预览。原件保留 |

### 关联、异常和发布

- MIMIC 的 admissions、patients、services、diagnoses_icd、d_icd_diagnoses、labevents、d_labitems 使用原始表头。107,727 条检验中有 79,307 条同时匹配患者与住院号，28,420 条缺住院号，只保留在加密原件中。按住院号、项目编号、单位和数值（含空值）逐项比对，再从双审下载包重复核对。100 名患者均未跨训练、验证、测试集。
- 不向上传的记录套用示例诊断、风险等级或科研入组结果。原表缺异常标志时显示“未提供”。无直接就诊号且命中多次就诊的时间窗时，保留待关联项。
- 异常的 JPEG-lossy.dcm、CCD.xml 和无效 PDF 作为反例整批拒绝，不能产生残留批次。只有索引的影像没有原始像素，不能用样例补齐。
- 扫描文书保留原始文件，去标识文字可在质量校验中核对。校对不得破坏已有日期或占位符。系统阻止跨事件提交、过期修订和重复核对。未核对的扫描件排除在发布范围外。
- 已知身份、日期和路径特征见 scripts/public_workflow.py 的 MARKERS。核查去标识正文和每个导出条目不能保证未知格式无信息残留。原页和像素仍按敏感内容处理，仅限有权限的人员在受控环境核对。
- 软件验收账号仅验证权限、流程和文件回读。专题病程验证按[专题库指南](oncology.md)另行执行。

### 本机边界

科研上传单批实际展开上限 128 MiB。普通图像单页最多 5,000 万像素，普通 TIFF 最多 512 页。DICOM 像素解码每帧上限 64 MiB、每批 512 MiB。不能把动态帧当作空间切片。PDF 上限 250 页，每份最多识别 12 页无文字层页面。超出范围需拆分或另做专门适配。未测试医院典型的多 GB 整张切片直接上传。

本轮验证读取、保存、回读和权限流程。未验证医院真实设备和数据库、院内网络、生产并发、像素隐私清除、放射治疗剂量、模型能力或临床准确性。公开文件需按各自来源条款使用。含密钥的备份包须妥善保管，解析库和导出文件也需要受控存储。
