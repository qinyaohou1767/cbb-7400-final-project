# CBB7400 Final Project 组内交接文档

**更新日期：2026-12-02（America/New_York）**  
**项目：Development and Evaluation of a FHIR Clinical Data Quality and Interoperability Auditor**

本文件供组员接手开发、整理报告与准备展示。项目根目录是包含本文件、`auditor/` 和
`experiment-prep/` 的目录；将整个文件夹复制到自己的电脑即可，命令均从该目录运行。
当前版本以本节和[第 17 节](#current-version-log)为准。
第 2–16 节保留原交接记录，里面的“当前”、十规则实验数字、旧源码摘要及临时路径属于历史版本。

## 1．组员先读：最新状态与下一步

### 1.1 已完成什么

- **软件原型：** Python 标准库实现的本地 Web/CLI 审计器，支持 **13 类规则**，输出定位、解释、复核建议和 FHIR `OperationOutcome`。网页接受不超过 50 MiB 的 Bundle。
- **新增三类检查：** 明确为 laboratory 类别但缺失可用 LOINC 的 Observation；有强时间/上下文和完全相同临床内容的重复候选；LOINC 2339-0、UCUM mg/dL 的精确负值血糖。三类均为项目数据质量 warning，需复核，不自动修改。
- **规则范围：** 负值血糖是非负浓度语义检查，不是正常值范围或一般临床异常检测；重复告警不等于可以删除记录；LOINC 检查只验证编码存在。完整范围见[规则政策](auditor/data/observation-rule-policy.json)及 [README](README.md)。
- **数据与真值：** 冻结 Synthea FHIR R4，112 位合成患者，development 20 / test 80 / reserve 12。原始数据与历史标签未覆盖；新增三类各有开发 5 例、正式 25 例，合计 **65/325** 个开发/正式变体。每例从原始 Bundle 的新副本生成，同一患者可贡献不同类别变体，不能把变体数当作独立患者数。没有使用 reserve 进行本轮分析。
- **统一版本：** 当前代码已重做检测、全部原始控制的背景告警统计、自动修复核对及独立性能测量，保存源码/政策/数据摘要。FHIR JSON 使用 Decimal 保留小数精度，拒绝 NaN/Infinity。
- **验证与演示：** 56 项发现式测试及 1 项修复 CLI 精度回归通过，共 **57 项**；其中 9 项为 HTTP 回归，不另加计为 66 项。另有 **14 个完整演示 Bundle HTTP 上传**通过，即 13 类各一例加 1 份原始控制。

### 1.2 报告应采用的结果

| 指标 | Development | Test |
|---|---:|---:|
| 注错变体数 | 65 | 325 |
| 检测 TP / FP / FN | 65 / 0 / 0 | 325 / 0 / 0 |
| Precision / Recall / F1 | 1.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 |
| 自动修复尝试并精确恢复 | 5 / 5 | 25 / 25 |
| 修复覆盖率（尝试 / 全部变体） | 5/65 = 7.69% | 25/325 = 7.69% |
| 未尝试自动修复、保留人工复核 | 60 | 300 |
| 原始控制中的背景重复候选 | 7，涉及 1/20 份 Bundle | 21，涉及 3/80 份 Bundle |

上述检测分数来自**受控注错与配对原始控制扣除**，不等于真实临床数据上的 100% 准确率。
正式集此前已用于项目实验，本轮是版本回归与新增受控错误评估，不是未见过的临床外部验证。

28 项背景告警已做 Codex/LLM 辅助源记录复核：均为重叠综合/基础代谢面板中的共享结果，
临床来源意图仍待确认。它们不计作注错实验的 FP，也没有被标为已确认错误或真实误报；
这项复核不是临床专家裁决。自动修复仅覆盖有本地 Encounter 与 DiagnosticReport 一致证据的
断开患者引用，未发生失败或不精确恢复；20/80 份原始控制均未应用修复。

独立审计性能（平均 / p95，ms）：small **8.502 / 26.210**，medium **21.323 / 37.120**，
large **419.987 / 587.607**。计时包括 Decimal 解析、审计、OperationOutcome 构造与序列化，
不包括磁盘、ZIP、浏览器或官方 Java Validator；详见第 17.5 节及[性能记录](experiment-prep/current-version/benchmark/summary.json)。

**十三规则版官方 HL7 整份验证：** 325 个正式变体修复前后通过数为 **200/325（61.54%） → 200/325（61.54%）**，通过率变化 **0.00 个百分点**。
25 个实际修复案例为 **25/25（100.00%） → 25/25（100.00%）**。通过标准为无 `error` / `fatal`，与上表的注错检测及精确恢复指标含义不同。历史十规则版的通过数为 125/250 → 125/250。
配置、逐类结果和原始诊断见第 17.7 节及[新版 HL7 汇总](experiment-prep/current-version/hl7/summary.json)。

### 1.3 组员如何启动和演示

核心运行需要 Python 3.8 或更新版本，无需安装第三方 Python 包。先进入自己解压后的项目目录：

```bash
cd "/path/to/cbb 7400 final project"  # 替换为自己的实际目录
python3 --version
python3 -B auditor/web_app.py --port 8765
```

组员可自行在浏览器打开 http://127.0.0.1:8765/，上传 `demo/` 中某个规则类别 JSON，
查看定位和解释，再下载 OperationOutcome。服务保持运行；结束时在终端按 Ctrl+C。
本轮最终验收按用户选择只使用本地代码和 HTTP，未对最终完整源码快照重跑浏览器应用；
代理后续若需要操作应用，应先征得用户许可。

推荐展示材料：

| 演示文件 | 预期现象 |
|---|---|
| [demo/original.json](demo/original.json) | 无审计告警；OperationOutcome 仍含一条 information issue |
| [demo/missing_observation_loinc.json](demo/missing_observation_loinc.json) | 一项缺失 LOINC 的项目 warning |
| [demo/duplicate_observation.json](demo/duplicate_observation.json) | 一项重复候选 warning，需要来源复核 |
| [demo/implausible_observation_value.json](demo/implausible_observation_value.json) | 一项负值血糖 warning，不是一般异常模型 |
| [demo/broken_patient_reference.json](demo/broken_patient_reference.json) | 一项断开患者引用；CLI 可展示有证据的修复 |
| [demo/manifest.json](demo/manifest.json) | 13 类演示的病例来源、摘要、预期定位与发现 |

`demo/*-outcome.json` 是预期导出结果，不作为上传 Bundle。所有演示均来自开发患者，
每个注错演示恰有一项预期告警。CLI 演示可用：

```bash
python3 -B auditor/fhir_auditor.py demo/missing_observation_loinc.json
python3 -B auditor/fhir_auditor.py demo/missing_observation_loinc.json --format operation-outcome
python3 -B auditor/fhir_repair.py demo/broken_patient_reference.json --output /tmp/cbb7400-group-repaired.json
python3 -B auditor/fhir_auditor.py /tmp/cbb7400-group-repaired.json
```

修复输出文件必须是新文件；已存在时换一个文件名，不会覆盖。查看修复 CLI 的
`applied`、`declined`、`failed` 和证据，不能只凭告警消失断言修复正确。

快速验证命令如下；HTTP 测试需要允许绑定本机临时端口：

```bash
python3 -B -m unittest discover -s auditor
python3 -B auditor/reproduction/test_precision_io.py
```

完整研究复现命令见第 17.2、17.5 节和 README；使用新输出目录，开发通过后再跑正式集。
整份 Bundle 的注错/修复精度核对可能耗时数十分钟，读结果或准备演示时无需重跑整轮。
新版官方验证的复现命令见第 17.7 节。需要另行准备 Java、Validator JAR、US Core 和 package cache，交接目录只保存验证证据和三份本地补充定义。

### 1.4 从哪里取证据

| 需要的信息 | 最新文件 |
|---|---|
| 十三规则评估与官方验证汇总、版本和证据 SHA-256 | [current-version/summary.json](experiment-prep/current-version/summary.json) |
| 逐类/逐案检测、原始背景统计 | [development-results.json](experiment-prep/current-version/development-results.json)、[test-results.json](experiment-prep/current-version/test-results.json) |
| 新三类注错真值 | [development-cases.jsonl](experiment-prep/current-version/development-cases.jsonl)、[test-cases.jsonl](experiment-prep/current-version/test-cases.jsonl)；只含新 15/75 例，旧 50/250 例标签保留原位置 |
| 修复覆盖、精确恢复、修改轨迹 | [development-repair-results.json](experiment-prep/current-version/development-repair-results.json)、[test-repair-results.json](experiment-prep/current-version/test-repair-results.json) |
| 原始背景重复候选的证据复核 | [background-review.json](experiment-prep/current-version/background-review.json) |
| 报告采用的独立 mean / p95 与原始测量 | [benchmark/summary.json](experiment-prep/current-version/benchmark/summary.json)、[timings.jsonl](experiment-prep/current-version/benchmark/timings.jsonl) |
| 测试、HTTP 与复现核对记录 | [verification.json](experiment-prep/current-version/verification.json)、[web-regression.json](experiment-prep/current-version/web-regression.json)、[demo-http-regression.json](experiment-prep/current-version/demo-http-regression.json)、[reproduction-verification.json](experiment-prep/current-version/reproduction-verification.json) |
| 十三规则版官方整份验证 | [汇总](experiment-prep/current-version/hl7/summary.json)、[逐案结果](experiment-prep/current-version/hl7/test-results.json)、[完整硬错误诊断](experiment-prep/current-version/hl7/compact-diagnostics.txt.gz)、[验证器日志](experiment-prep/current-version/hl7/validator-logs.txt.gz) |
| 历史官方完整验证（十类规则） | [precision-hl7-test-summary.json](experiment-prep/experiment-8/precision-hl7/precision-hl7-test-summary.json) |
| 代码、规则与使用说明 | [auditor/fhir_auditor.py](auditor/fhir_auditor.py)、[auditor/observation_rules.py](auditor/observation_rules.py)、[README.md](README.md) |

完整文件夹应一起移交，至少保留 `auditor/`（含 `data/`、`web/`、`reproduction/`）、
`experiment-prep/`、`demo/`、README、本文件、原始 Abstract 与课程要求。演示和核心审计
不依赖原机器 `/tmp` 文件，也不需要第三方 Java 验证器。

### 1.5 接下来由组内认领的提交工作

以下是待完成任务，**没有替组员分配姓名、认定贡献或设置截止日期**。组内可据实际工作认领：

| 优先级 | 任务 | 完成标准 | 负责人 |
|---|---|---|---|
| 1 | 两页最终报告 | 按课程要求写 Introduction、Methods、Results、Discussion、Future work、Contributions；采用本节指标和限定范围，区分背景告警与注错 FP | 待组内认领 |
| 2 | 10 分钟展示与排练 | 讲清 FHIR/LOINC/UCUM/RxNorm、注错真值、检测/修复/性能结果和局限，安排可离线演示及时间分配 | 待组内认领 |
| 3 | 实际贡献说明 | 每位成员确认自己完成的开发、实验、复核、写作或展示工作，再写入最终材料 | 各成员确认 |
| 4 | 代码与材料提交整理 | 按课程允许的 repository/notebook 形式组织代码，附启动与复现说明、合成数据来源和结果版本；移交后核对文件可访问 | 待组内认领 |

十三规则版的核心实验已完成。可选的后续研究包括对 28 项背景重复候选作临床裁决、
使用 12 位保留患者作补充验证、在独立临床数据上验证，以及比较纯规则、纯模型和混合式异常检测。
最终源码的完整浏览器回归属于软件验收。Web 自动修复属于功能扩展。
报告格式与评分细节见第 2.2 节及原始 [Final Project Instructions.docx](<Final Project Instructions.docx>)。

---

> **历史归档边界：以下第 2–16 节来自原十规则交接快照。** 数据来源和方法说明仍可参考，
> 但旧数量、旧性能/通过率、当时未完成的计划及旧临时依赖路径不能替代上面的最新结果。
> 原工作区 `/Users/phoebep/Documents/CBB7400/final project` 仅保留为来源说明；
> 当前文档中的文件链接已改为相对项目根目录，便于组员迁移。详细续作日志保留在第 17 节。

## 2．课程目标与交付要求

### 2.1 项目要解决的问题

FHIR 规定数据的表示和交换方式，但接收的记录仍可能存在缺失编码、不相容单位、断开引用、错误必填字段和时间矛盾。项目通过确定性规则识别部分问题，并解释告警的位置、原因和复核建议。

系统使用 FHIR R4 表示资源，使用 LOINC 标识实验室检查，使用 UCUM 描述单位，使用 RxNorm 描述药物。Patient 主要作为引用目标参与当前规则，Observation、MedicationRequest 和 Encounter 有专门的检查逻辑。

### 2.2 原始需求文件

- `Abstract.pdf` 是 proposal。文件中包含两份措辞不同、内容接近的方案文本，两份都提到约 10–15 条规则、Web 界面、注错、真值和定量评估。
- `Final Project Instructions.docx` 是已更新的课程要求，明确需要软件原型、两页报告和 10 分钟展示。报告包含 Introduction、Methods、Results、Discussion、Future work、Contributions。
- 报告格式为 Arial 或 Times New Roman、11 号、单倍行距、1 英寸或更小页边距。
- 课程要求允许以 GitHub repository 或 notebook 提交代码。评分权重为展示 40%、报告 40%、代码 20%，强调与课程概念的联系。
- 目前目录内尚无完成的最终报告或展示文件。组员的实际贡献应由各成员确认后填写。

### 2.3 项目评价目标

1. 检测正确性，包括整体和逐类别的 precision、recall、F1。
2. 原始合成数据上的背景告警率及人工复核。
3. 不同规模 Bundle 的平均运行时间和 p95。
4. Web 上传、诊断展示和 OperationOutcome 导出的可用性。
5. 有可靠证据时自动修复的覆盖率与精确修复率。
6. 独立 FHIR 验证器对修复前后整份 Bundle 的判定。
7. Proposal 中可选的异常检测及 rule-only/model-only/hybrid 对比，当前尚未开展。

## 3．系统组成与数据流

```text
Synthea 冻结 ZIP
  ├─ patient_split.json 固定患者归属和原始文件哈希
  ├─ 原始 Bundle → 命令行或本地网页 → audit_bundle
  │                                      ├─ Finding 列表
  │                                      └─ OperationOutcome
  └─ 冻结注错标签 → 原始 Bundle 的独立副本 → 受控变体
                                          ├─ 检测评分
                                          └─ repair_bundle
                                               ├─ 修改记录与证据
                                               ├─ 转人工复核原因
                                               └─ 完整官方 HL7 Validator 复核
```

核心运行时使用 Python 标准库。网页服务使用 `http.server`，页面为 HTML/CSS/JavaScript。当前代码没有训练任务，Mac CPU 足以运行，不需要 GPU。官方 Java Validator 的完整验证显著慢于本地规则审计，在 8 GB Mac 上会受到 JVM 堆和并发数影响。

## 4．数据、划分和真值

### 4.1 冻结数据源

原始样本 ZIP 位于 `experiment-prep/synthea-r4.zip`，大小 39,299,320 字节，FHIR 版本 4.0.1。

```text
SHA-256
171d47ce7583069da5b86d2b9c9511d02c6c2dd8d368c8caddf91e7c82779c89
```

原始下载地址如下。复现当前结果时使用已保存的 ZIP 和校验和，因为 latest 下载内容可能变化。

- https://synthetichealth.github.io/downloads.html
- https://synthetichealth.github.io/synthea-sample-data/downloads/latest/synthea_sample_data_fhir_latest.zip

ZIP 包含 112 份有 Patient 的 transaction Bundle，还有两份补充 batch Bundle，分别包含医院和执业人员资料。补充文件没有 Patient，因此没有进入患者划分。

### 4.2 划分协议

`patient_split.json` 为权威划分记录。以 Patient.id 为单位，seed=7400，按下列字符串的 SHA-256 排序，再以 Patient.id 破同分。

```text
cbb7400|7400|patient-split|<Patient.id>
```

排序第 1–20 位为 development，第 21–100 位为 test，第 101–112 位为 reserve。原始文件和所有衍生变体继承患者的归属。当前正式集已经在实验中使用过，应在报告中如实记录规则开发与测试的版本顺序。后续新增规则先使用开发集，保留集可用于预先约定的新验证，现有正式成绩对应各次历史规则版本。

### 4.3 基础三类变体

- `development_cases.jsonl` 包含 15 例，5 位开发患者各产生三类独立变体。
- `test_cases.jsonl` 包含 75 例，25 位正式患者各产生三类独立变体。
- 选择限定在满足条件的 LOINC 2339-0 葡萄糖 Observation，原始为 final、UCUM mg/dL、患者 UUID 引用可解析。
- 三类注错分别为 status 改成 completed、subject UUID 改成不存在的 UUID、单位 code 和 unit 同时从 mg/dL 改成 cm。
- 单位注错改两个字段，但计为一项语义错误。
- `development-01` 到 `development-05` 各有原始文件和三个变体，合计 20 个 JSON，便于演示和手工核对。
- 本次交接重新按 Decimal 精度核对了这 15 份保存的变体，变化位置均与标签一致。

### 4.4 扩展七类变体

`experiment-7/` 下的 development/test JSONL 分别有 35/175 例，每类别 5/25 例。RxNorm 两类同时覆盖内嵌药物概念和 Medication 引用形式，正式集分别为 inline 13 例、reference 12 例。

扩展规则按 seed=7400 的确定性排序选例。每类选择不同患者，不同类别之间允许同一患者再次出现。实验 7 正式案例共覆盖 72 位原始患者。合并实验 3 与实验 7 后，实验 8 的正式变体覆盖 75 位患者，开发变体覆盖 17 位患者。原始控制检查覆盖的是全部 80/20 位患者。

### 4.5 真值字段

每行 JSONL 为一个案例，重要字段包括：

| 字段 | 用途 |
|---|---|
| case_id、control_id、split、patient_id | 案例身份、配对控制和患者归属 |
| source_bundle、source_bundle_sha256 | 原始 ZIP member 及校验和 |
| observation 或 target_resource | 目标 entry_index、full_url、resource_id 等 |
| changes | 每项操作的 op、path、before、value |
| expected_issue | 预期类别、primary_json_pointer、severity、issue_code 等 |

JSON Pointer 从零开始，例如 `/entry/351/resource/subject/reference`。应用修改前检查 before 是否与原始值一致。每个变体从全新的原始 Bundle 生成，避免前一个错误累积到下一个变体。

## 5．历史十类规则及当时的实际范围

| 类别标识 | 当前检查 | 严重性 |
|---|---|---|
| invalid_observation_status | 已存在的 Observation.status 是否属于 R4 允许值 | error |
| broken_patient_reference | transaction 中患者型 subject 的本地 UUID 是否缺少目标 entry | error |
| incompatible_observation_unit | LOINC 2339-0 与常见 UCUM 长度单位的冲突 | warning |
| missing_medication_rxnorm | 药物概念中没有可用的 RxNorm coding | warning |
| unknown_medication_rxcui | RxCUI 不在冻结的现用和历史概念快照中 | warning |
| broken_medication_reference | 药物 UUID 或 contained 引用缺少本地目标 | error |
| wrong_medication_reference_target | 药物引用解析到非 Medication 资源 | error |
| missing_encounter_status | Encounter 缺少 status，且没有相应 primitive 扩展 | error |
| missing_encounter_class | Encounter.class 缺失或为空对象 | error |
| reversed_encounter_period | 可可靠比较的开始与结束时间顺序相反 | error |

范围细节应保留在报告的 Methods 和 Limitations 中：

- Observation status 规则检查已提供的字段，当前没有单独覆盖缺失 Observation.status 的规则。
- 单位规则限定 LOINC 2339-0 及代码中的长度单位集合，尚未实现通用 LOINC–UCUM 兼容矩阵和数值换算。
- 断开患者引用规则限定 transaction、患者型 subject 和 UUID URN，外部 URL、条件引用等有独立语义。
- MedicationRequest 支持内嵌 medicationCodeableConcept、Bundle 内的 Medication 和 contained Medication，也处理部分可解析的 REST 相对引用。外部无法解析或歧义引用会跳过有关检查。
- 多个处方引用同一 Medication 时会去重检查药物概念。
- 重复 fullUrl 会影响引用唯一性，当前没有专门的重复 Observation 规则。
- Encounter 的时间比较考虑时区、秒内小数及部分日期，不能确定顺序时跳过。
- 自建审计器输出的严重性属于项目规则政策，可能与官方 Validator 的严重性不同。
- 没有告警仅表示支持的规则没有发现问题。

RxNorm 快照为 NLM 02-Nov-2026 版本，810,968 个现用和历史 RxCUI，来源为 `allstatus.json?status=ALL`。成员关系通过不代表药物适应症、剂量正确，也不代表该概念当前仍活跃。来源、API 版本、NLM 归属说明和已验证的注错控制码 999999999 均在 `auditor/data/rxnorm-source.json`。

## 6．实验与已有结果

### 6.1 实验 1–2

完成冻结数据、划分、注错协议和基础开发示例。早期开发验证中的 `hl7-targeted-outcomes.json.gz` 为提取后的目标 Bundle 结果。早期完整 Bundle 验证没有产生完整的 OperationOutcome 集，这一点在 `development-validation/summary.json` 中明确记录。

### 6.2 实验 3

基础三规则在 75 个正式变体上得到 TP=75、FP=0、FN=0，precision、recall、F1 均为 1.0。三类各为 TP=25、FP=0、FN=0。

评分以类别、目标资源 fullUrl 和 JSON Pointer 匹配。先扣除原始控制中已有的发现，再匹配新告警。一个预期告警最多匹配一次，多余新告警计为 FP。缺失预期告警计为 FN。

这组结果证明了已覆盖的三种确定性注错能被检出。实验设计没有系统覆盖临床真实数据中的所有错误形态。

### 6.3 实验 4

使用当时的三规则审计器检查正式集全部 80 份原始 Bundle。

| 指标 | 结果 |
|---|---:|
| 全类型资源 | 112,858 |
| 受审 Observation | 42,977 |
| 葡萄糖单位规则适用 Observation | 786 |
| 总告警 | 0 |
| 每 100 个受审 Observation 的告警 | 0 |

没有待逐条人工复核的告警。该结果属于旧三规则版本，尚未单独重做最新完整规则版本的背景告警实验。原始合成数据也可能有支持范围之外的问题。

### 6.4 实验 5

在 Apple M2、8 核、8 GB 内存、arm64、CPython 3.9.6 的 Mac 上运行。原记录 OS 为 27.2.1，接交流电。

从正式集 80 份原始 Bundle 按资源数、字节数、患者 ID 排序，small 取第 1–5，medium 取第 38–42，large 取第 76–80。每份预热 3 次，计时 10 次。每档有 50 个独立计时。

计时包含 JSON 解析、audit_bundle、构建及序列化 OperationOutcome，排除磁盘读取、ZIP 解压、进程启动、浏览器和外部验证器。预热完成后，每轮以 seed=7400 打乱 fixture 顺序。p95 使用 inclusive 线性插值。

| 档位 | 资源数范围 | 原始文件字节范围 | 平均 ms | p95 ms |
|---|---:|---:|---:|---:|
| small | 196–338 | 538,828–1,118,008 | 3.478 | 5.150 |
| medium | 700–720 | 2,201,114–2,838,834 | 9.961 | 11.870 |
| large | 5,924–11,472 | 16,840,530–32,225,968 | 151.341 | 207.431 |

原始计时在 `experiment-5-timings.jsonl`。本实验对应历史三规则版，最新十规则与 Decimal 解析版本的性能需要另测。审计器运行时间和官方 Java Validator 的整份验证时间属于不同操作。

### 6.5 实验 6

本地 Web 原型已实现，使用 `127.0.0.1:8765`，文件上限为 50 MiB。

已记录 22 个成功上传和下载案例，包括基础开发示例、混合错误和大型原始 Bundle。无效 JSON 返回 400，非 Bundle 返回 422。页面在 390 px 宽度下的恢复和告警/下载显示已检查，无 page error 或 off-origin request 记录。

下载的 OperationOutcome 与独立 CLI 输出进行了比较，也检查过下载文档的官方 FHIR 合规性。无告警时 OperationOutcome 会有一条 information issue，因此 issue_count=1 可能表示没有审计告警。

这批浏览器测试对应当时版本，新增 MedicationRequest/Encounter 规则和 Decimal 修改后的完整 Web 回归仍需补做。当前网页提供审计和 OperationOutcome 导出，自动修复通过 CLI/API 函数提供，尚未集成网页修复按钮。

### 6.6 实验 7

在开发集 35 例验证后，正式集 175 例取得 TP=175、FP=0、FN=0，整体及七类逐类别的 precision、recall、F1 均为 1.0。病例表示方式、原始患者数及背景告警统计保存在结果 JSON 内。

与实验 3 合计为 250 个受控正式注错案例。这些检测成绩来自当时冻结版本，最新精度修复版本完成了字段及修复一致性核对，尚未把全部独立检测指标作为新的实验 3/7 版本重新归档。

### 6.7 实验 8 自动修复

修复器只能读取待修复 Bundle。原始 ZIP 和真值只由评估器用于评分。

仅当下列证据能唯一解析且一致时，修复断开的 Observation 患者引用：

1. Observation 自身 fullUrl 唯一，相关 subject 元数据符合策略，且没有 focus。
2. Observation.encounter 能唯一解析到本地 Encounter。
3. Encounter.subject 能唯一解析到本地 Patient。
4. 至少一份状态为 final、amended、corrected 或 appended 的 DiagnosticReport，通过 result 指向该 Observation。
5. 所有这样的报告都指向同一个 Encounter 和 Patient。

修复只替换 subject.reference。修复器重新运行项目审计器，若出现新的发现或目标发现仍存在，会回退到原 Bundle。原始输入对象使用深拷贝保护。applied、declined、failed 记录修改、拒绝自动修复的原因及回退。

| 集合 | 变体数 | 尝试修复 | 覆盖率 | 精确恢复 | 精确修复率 |
|---|---:|---:|---:|---:|---:|
| development | 50 | 5 | 10% | 5 | 100% |
| test | 250 | 25 | 10% | 25 | 100% |

覆盖率为尝试数/全部变体数。精确修复率为恢复整份原始 JSON 数据的成功数/尝试数。对于未尝试的类别，精确修复率分母为 0，应记为不适用。

精确比较忽略 JSON 的缩进和键顺序，同时保留小数精度。正式集 225 例转人工复核，失败回退数 0，观察到的误修数 0。全部 20/80 份原始控制中没有修复活动。其他九类错误目前均无自动修复策略。

### 6.8 实验 8 官方整份验证最终结果

官方 Java Validator 7.0.8，FHIR R4 4.0.1，US Core 6.1.0，离线术语模式，加载两份本地 Synthea 扩展定义与 ISO 4217 R4 快照。

| 集合 | 修复前通过 | 修复后通过 |
|---|---:|---:|
| 开发集原始 Bundle | 20/20 | 不适用 |
| 开发集变体 | 25/50 | 25/50 |
| 正式集变体 | 125/250 | 125/250 |
| 正式集实际修复案例 | 25/25 | 25/25 |

250 个正式配对案例需要验证 275 份不同输入。未修改的 225 个案例前后复用相同内容的结果。最终全部输入完整跑完，没有使用截断诊断判定最终通过。

正式集逐类通过情况如下，修复前后相同：

| 类别 | 通过/总数 |
|---|---:|
| invalid_observation_status | 0/25 |
| broken_patient_reference | 25/25 |
| incompatible_observation_unit | 25/25 |
| missing_medication_rxnorm | 25/25 |
| unknown_medication_rxcui | 25/25 |
| broken_medication_reference | 25/25 |
| wrong_medication_reference_target | 0/25 |
| missing_encounter_status | 0/25 |
| missing_encounter_class | 0/25 |
| reversed_encounter_period | 0/25 |

官方通过标准为没有 error/fatal。断开的 UUID 属于 warning。缺失 RxNorm 和未知 RxCUI 也受到当前 profile 和离线术语覆盖的影响。因此官方通过率衡量本配置下的整份合规判定，项目告警率和精确修复衡量其他目标。当前数据没有显示官方整份通过率因自动修复而提高。

仍失败的 125 例来自五类保留错误：

| 具体案例 | JSON Pointer | 官方诊断要点 |
|---|---|---|
| test-01-status | /entry/7324/resource/status | completed 不属于 ObservationStatus |
| test-wrong_medication_reference_target-01 | /entry/1289/resource/medicationReference/reference | 引用解析到 Patient，要求 Medication |
| test-missing_encounter_status-01 | /entry/314/resource/status | 必填字段最小基数为 1，实际为 0 |
| test-missing_encounter_class-01 | /entry/220/resource/class | 必填字段最小基数为 1，实际为 0 |
| test-reversed_encounter_period-01 | /entry/601/resource/period/end | period 的 per-1 时间顺序约束失败 |

最终 summary 保存全部 125 例及原始硬错误文本。部分无效字段会导致其他资源的 profile 引用匹配连带报错，故诊断条数可能超过错误案例数。

## 7．验证基线修正与小数精度问题

### 7.1 两项缺失依赖

早期 GoFHIR Validator 把 transaction 中合法的条件引用，例如 Practitioner?identifier=…，报成引用格式错误。官方 HL7 Validator 的开发对照接受这一写法。该差异是更换独立验证器的原因。

第一次官方复跑仍报告 Synthea DALY/QALY 扩展缺失和 USD 的术语定义缺失。对同一份开发原始 Bundle dev-04 的完整对照如下：

| 加载设置 | 硬错误数 |
|---|---:|
| 旧官方配置 | 3,276 |
| 仅扩展定义 | 2,872 |
| 仅货币定义 | 404 |
| 两项都加载 | 0 |

加载扩展定义也消除了 Patient profile 不能匹配的连带错误。

`definitions/` 中两份 StructureDefinition 是根据 Synthea 冻结导出代码构造的本地验证定义，限制在 Patient 上使用 decimal。它们应标为项目提供的验证依赖。

货币 CodeSystem 是从 FHIR R4 2019-11-01 发布的 currencies 值集展开中转录的 182 代码快照，URL 为 urn:iso:std:iso:4217。开发集只观察到 USD。此快照覆盖的是该 R4 版本的代码集合。

正反控制验证了 USD 被接受、ZZZ 被拒绝、小数扩展被接受、字符串扩展被拒绝。

依赖来源：

- https://github.com/synthetichealth/synthea/blob/0857400/src/main/java/org/mitre/synthea/export/FhirR4.java
- https://github.com/synthetichealth/synthea/blob/0857400/src/main/resources/synthea.properties
- https://hl7.org/fhir/R4/valueset-currencies.html
- https://hl7.org/fhir/us/core/STU6.1/

20 份原始开发 Bundle 补齐依赖后均无硬错误，仍有 91,058 条 warning，包含重复诊断。主要涉及离线术语核验、UCUM、BCP 47、缺少 narrative 或 performer 等。后续若接入完整术语服务，需要为验证设置另建版本并重新记录结果。

### 7.2 小数精度修复

旧流程的 json.loads/json.dumps 会把 136.80 写为 136.8。对开发集的检查发现，20 份原始文件有 16,148 个金额表示发生小数位变化，其中 Claim 4,160 处，ExplanationOfBenefit 11,988 处，所检查的数值大小相等。

现已新增 `fhir_json.py`，使用 Decimal 解析，并按 Decimal 表示输出。已接入 load_bundle、基础和扩展变体生成、自动修复 CLI、实验 8 输入序列化和旧官方复核脚本的 Bundle 读写。

核对时比较 Decimal.as_tuple，而不是仅比较浮点数值相等。50 个开发变体、250 个正式变体都确认注错仅改变 changes 中指定路径，修复仅改变 applied 中指定路径，并验证序列化后的文件。高精度数字、尾随零、指数和负零另有 CLI 回归测试。

单独的原始基线验证直接使用 ZIP member 原始字节，保留原始表示。

### 7.3 性能与配置修正

大 Bundle 的官方验证曾在重复诊断合并上耗时很长。旧参数 -show-message-ids 在 7.0.8 会转换为 -verbose，增加 profile 跟踪。

最终实验 8 命令省去了这个参数，使用 -level errors 输出硬错误。开发集对照确认完整通过判定与详细输出相同。最终所有输入均完整验证。正式复跑的后段使用两个进程、每进程 1600m 堆，早期已完成批次使用 2100m，验证语义配置一致。runtime 字段记录后段配置。

这些性能现象应作为复现注意事项，不宜把整轮排查耗时直接作为审计器 benchmark。

## 8．代码入口和本地使用

### 8.1 基础环境

已验证的核心环境为 Python 3.9.6。审计器与网页使用标准库和已保存的 RxNorm gzip，无第三方 Python 运行依赖。官方验证另需 Java，本机验证过 OpenJDK 20.0.2 arm64。

```bash
cd "/path/to/cbb 7400 final project"  # 替换为实际解压目录
python3 --version
java -version
python3 -B -m unittest discover -s auditor
python3 -B auditor/reproduction/test_precision_io.py
```

第一组发现 18 项测试，精度 CLI 回归另为 1 项。本次交接已实际运行并通过。

### 8.2 审计、导出和网页

```bash
python3 -B auditor/fhir_auditor.py experiment-prep/development-01/invalid-status.json
python3 -B auditor/fhir_auditor.py experiment-prep/development-01/invalid-status.json --format operation-outcome
python3 -B auditor/web_app.py --port 8765
```

打开 http://127.0.0.1:8765/ 。服务器需在终端持续运行。端口冲突可选择其他端口。API 提供 GET /api/config 和 POST /api/audit，后者接收 application/json。更详细的 Finding 数据使用项目 JSON 输出，FHIR 系统可使用 OperationOutcome。

### 8.3 自动修复

```bash
REPAIR_RUN=$(mktemp -d /tmp/cbb7400-repair.XXXXXX)
python3 -B auditor/fhir_repair.py \
  experiment-prep/development-01/broken-patient-reference.json \
  --output "$REPAIR_RUN/repaired.json"
python3 -B auditor/fhir_auditor.py "$REPAIR_RUN/repaired.json"
```

修复 CLI 输出修改与证据记录，结果另存为新文件。输出文件已经存在时会报错，避免覆盖。没有可靠证据时可能输出未改变的 Bundle，应检查 applied、declined、failed。

Python 调用入口为 audit_bundle(bundle)、to_operation_outcome(findings)、repair_bundle(bundle)。FHIR 数据用 fhir_json.loads/dumps 读写，普通配置及报告仍可使用标准 json。

## 9．官方验证器准备

JAR 和第三方 package cache 体积较大，交接包保存其位置、版本和摘要。当前机器路径如下，/tmp 可能被系统清理。

| 依赖 | 本机路径 |
|---|---|
| 官方 JAR | /tmp/cbb7400-validator.UBRFPf/validator_cli.jar |
| US Core 6.1.0 tgz | /tmp/cbb7400-e8-hl7/us-core-6.1.0.tgz |
| Java user.home / package cache 根 | /tmp/cbb7400-validator.UBRFPf/java-home |
| 本地补充定义 | auditor/reproduction/definitions/ |
| 最终完整诊断与中间输入 | /tmp/cbb7400-precision-hl7-final/ |

关键摘要：

```text
validator_cli.jar 7.0.8
c7c901a978bf9edc8511ffc957cdfa64bda72c500c6461cfe97a254d97759407

US Core 6.1.0 package.tgz
2a2604f037d10e43f76b1a9a9b34053682e9c74f2448a159f31302652005aae5
```

官方来源：

- https://github.com/hapifhir/org.hl7.fhir.core/releases/tag/7.0.8
- https://github.com/hapifhir/org.hl7.fhir.core/releases/download/7.0.8/validator_cli.jar
- https://hl7.org/fhir/us/core/STU6.1/package.tgz
- https://hl7.org/fhir/validator/

下载依赖可使用下列示例。下载后核对摘要再运行。

```bash
FHIR_TOOLS_DIR="$PWD/local-validator-tools"
mkdir -p "$FHIR_TOOLS_DIR/cache-home"
curl -fL https://github.com/hapifhir/org.hl7.fhir.core/releases/download/7.0.8/validator_cli.jar \
  -o "$FHIR_TOOLS_DIR/validator_cli.jar"
curl -fL https://hl7.org/fhir/us/core/STU6.1/package.tgz \
  -o "$FHIR_TOOLS_DIR/us-core-6.1.0.tgz"
shasum -a 256 "$FHIR_TOOLS_DIR/validator_cli.jar" "$FHIR_TOOLS_DIR/us-core-6.1.0.tgz"
```

新机器先在可联网的环境加载 R4 和 US Core 的依赖。下面是缓存准备示例，随后才能使用最终离线参数。

```bash
java -Xmx1600m "-Duser.home=$FHIR_TOOLS_DIR/cache-home" \
  -jar "$FHIR_TOOLS_DIR/validator_cli.jar" \
  -version 4.0.1 -tx n/a \
  -ig "$FHIR_TOOLS_DIR/us-core-6.1.0.tgz" \
  -ig auditor/reproduction/definitions \
  -output "$FHIR_TOOLS_DIR/cache-warmup-outcome.json" \
  experiment-prep/development-01/original.json
```

当前缓存加载过的 package 包括 hl7.fhir.r4.core#4.0.1、hl7.fhir.xver-extensions#0.1.0、hl7.terminology.r4#6.2.0、hl7.fhir.uv.extensions.r4#5.2.0、hl7.terminology#7.5.0、hl7.terminology.r5#7.5.0、hl7.fhir.uv.extensions#5.4.1，以及 US Core 6.1.0 的依赖。其余加载版本见原始验证日志及 US Core package.json。新机器自动下载的默认包可能与旧缓存不同，应保存新日志、记录实际版本，若有差异将其作为新验证环境。

本地文件名参数 --java-home 沿用了历史命名，它对应 Java 的 user.home，用来定位 .fhir/packages。它和运行 java 可执行程序的 JDK 安装目录是两个路径。

最终实验 8 的语义参数为：

```text
-version 4.0.1
-tx n/a
-no-http-access
-disable-default-resource-fetcher
-level errors
-ig <US Core 6.1.0 tgz>
-ig <本地补充定义目录>
```

官方工具的错误级别、加载的 profile 和术语依赖会影响通过率，应随结果一起引用。

## 10．复现命令与历史脚本注意事项

### 10.1 当前推荐入口

`auditor/reproduction/run_hl7.py` 是本次交接添加的路径配置入口。它调用已保存的基线和最终实验 8 脚本，使用指定项目、验证器和缓存路径。已通过 --help、开发集 --prepare-only 和核心单元测试。完整官方实验的已完成证据来自被打包的同一组底层脚本，本次文档交接没有再运行一次整轮 Java 任务。

下面的例子使用本机现有缓存。新机器将三个依赖参数替换为第 9 节准备的路径。

```bash
HANDOFF_RUN=$(mktemp -d /tmp/cbb7400-handoff.XXXXXX)
python3 -B auditor/reproduction/run_hl7.py experiment8 \
  --split development \
  --validator /tmp/cbb7400-validator.UBRFPf/validator_cli.jar \
  --us-core /tmp/cbb7400-e8-hl7/us-core-6.1.0.tgz \
  --java-home /tmp/cbb7400-validator.UBRFPf/java-home \
  --output-dir "$HANDOFF_RUN/results" --scratch "$HANDOFF_RUN/scratch" \
  --prepare-only
```

此命令检查冻结 ZIP、标签、患者归属、原始字段、注错字段、修复字段和小数精度，并准备开发输入，不启动 Java。

先运行开发集完整验证，再使用同一个输出目录和配置运行正式集：

```bash
python3 -B auditor/reproduction/run_hl7.py experiment8 \
  --split development \
  --validator /tmp/cbb7400-validator.UBRFPf/validator_cli.jar \
  --us-core /tmp/cbb7400-e8-hl7/us-core-6.1.0.tgz \
  --java-home /tmp/cbb7400-validator.UBRFPf/java-home \
  --output-dir "$HANDOFF_RUN/results" --scratch "$HANDOFF_RUN/scratch" \
  --workers 2 --heap-mb 1600

python3 -B auditor/reproduction/run_hl7.py experiment8 \
  --split test \
  --validator /tmp/cbb7400-validator.UBRFPf/validator_cli.jar \
  --us-core /tmp/cbb7400-e8-hl7/us-core-6.1.0.tgz \
  --java-home /tmp/cbb7400-validator.UBRFPf/java-home \
  --output-dir "$HANDOFF_RUN/results" --scratch "$HANDOFF_RUN/scratch" \
  --workers 2 --heap-mb 1600
```

正式入口要求同目录已有开发结果，且源代码/定义摘要与其配置一致。输出保存在新目录，已归档的历史结果可继续用于对照。临时 scratch 包含输入、官方日志、完整硬错误输出和已完成批次的 checkpoint。相同输入和配置可复用 checkpoint。根目录、磁盘空间和进程资源足够时再启动，超大 Bundle 可能耗时数分钟。

重新验证 20 份开发原始 Bundle 可使用 baseline 子命令：

```bash
python3 -B auditor/reproduction/run_hl7.py baseline \
  --validator /tmp/cbb7400-validator.UBRFPf/validator_cli.jar \
  --us-core /tmp/cbb7400-e8-hl7/us-core-6.1.0.tgz \
  --java-home /tmp/cbb7400-validator.UBRFPf/java-home \
  --output-dir "$HANDOFF_RUN/baseline" --workers 2 --heap-mb 1600
```

baseline 使用详细诊断输出，其通过标准仍为无 error/fatal。目录 definitions 中的文件不参与注错或修复，只供独立验证器解释数据。

### 10.2 检测实验入口

基础检测评分直接打印 JSON：

```bash
python3 -B auditor/evaluate.py --split development > "$HANDOFF_RUN/development-detection.json"
python3 -B auditor/evaluate.py --split test > "$HANDOFF_RUN/test-detection.json"
```

实验 7 的生成与评分会写文件，使用新的输出目录：

```bash
python3 -B auditor/evaluate_experiment_7.py --split development \
  --output-dir "$HANDOFF_RUN/experiment-7"
python3 -B auditor/evaluate_experiment_7.py --split test \
  --output-dir "$HANDOFF_RUN/experiment-7"
```

当前 source_hashes 会与旧结果不同，这是小数精度修复和代码版本变化的结果。保留新旧文件，用明确版本说明报告。

### 10.3 需要识别的历史入口

- `evaluate_development.py` 是 evaluate.py 的兼容入口。
- `evaluate_experiment_8.py` 最初针对 GoFHIR，内部 load_cases 会比较实验 7 的旧源代码摘要。当前代码经历精度修复，该比较可能报“source differs from experiment 7”。这是版本校验，不能通过随意改旧结果哈希来绕过。最终官方复现使用第 10.1 节入口，它校验冻结数据与标签并记录当前代码摘要。
- `revalidate_experiment_8_hl7.py` 保存第一次官方复跑流程，仍有旧源摘要检查，且使用缺少补充定义的旧配置。它也提供最终流程复用的 compact 输出解析函数。
- `reproduction/rerun_precision_hl7.py` 是最终底层流程的原样归档，保留了原工作区的绝对路径和当时默认内存值。迁移机器时通过 run_hl7.py 配置路径。
- `reproduction/validate_development_baseline.py` 提供原始开发基线与正反控制。
- `reproduction/summarize_precision_results.py` 是完整诊断二次汇总的归档脚本，内部 ROOT/SCRATCH 指向原运行目录。用于新输出时调整这两个位置，或根据新结果单独汇总。最终已保存 summary 可直接阅读。
- 独立复现新规则时，不把新生成标签悄悄覆盖到冻结 JSONL 中。给新实验标注版本和数据使用顺序即可。

## 11．结果版本的读取顺序

| 记录 | 版本与用途 |
|---|---|
| experiment-prep/test-results.json | 实验 3 原始基础检测结果 |
| experiment-prep/experiment-7/*-results.json | 实验 7 原始扩展检测结果 |
| experiment-8/development-results.json、test-results.json | 最初自动修复评分及 GoFHIR 验证，保留覆盖率和修复记录 |
| experiment-8/hl7-*-results.json | 第一次官方复跑，缺少补充定义，多数仅有足够失败证据的截断诊断，属于历史排查 |
| experiment-8/precision-hl7/development-baseline-results.json | 补齐依赖后 20 个原始开发 Bundle 的完整基线 |
| experiment-8/precision-hl7/precision-*-checks.json | 最新 Decimal 字段与修复检查 |
| experiment-8/precision-hl7/precision-hl7-*-results.json | 最新完整官方逐案结果及代码摘要 |
| experiment-8/precision-hl7/precision-hl7-*-summary.json | 最新通过率、逐类统计与所有失败案例 |

早期文件中的整份 0% 通过率应与旧配置一起解释。最终实验 8 应引用 precision-hl7 目录中的 50% 正式变体通过率和 100% 实际修复子集通过率。

完整官方原始文本与 JVM 日志主要在 /tmp，系统可能清理。项目内已保存最新逐案判定、摘要、输入摘要以及全部失败案例诊断文本。要研究所有 warning，需要重新启用详细输出，并保存新结果。

## 12．原交接计划与验收点（历史；续作状态见第 1、17 节）

### 12.1 优先完成剩余核心规则

1. 缺失 LOINC  
   先定义哪些 Observation 必须有 LOINC，区分实验室结果与问卷等资源。开发集建立正反案例，再独立注错和评分。
2. 重复 Observation  
   明确“同一测量重复”与“合法重复检查”的区别。选择患者、代码、时间、标本或 encounter 等证据，记录去重判断的适用范围。
3. 临床数值合理性  
   选择有可靠依据的少量检查项目和单位。区分极端但可能真实的结果与结构上矛盾的数据，记录阈值来源和人工复核策略。

这些项目是 proposal 中尚未实现的主要检查。增加三类规则后，数量可达到 13 类，但完成标准应包括规则定义、开发反例、注错真值、逐类指标与限制。

### 12.2 统一最终版本

- 最新十规则版重做全部原始开发/正式 Bundle 的背景告警评估。
- 用当前 Decimal 读写与规则版本归档新的实验 3/7 检测成绩。
- 重做 small/medium/large benchmark，并保留原始计时和代码摘要。
- 给 MedicationRequest、Encounter 和新增规则补做网页端到端测试。
- 若要在网页提供自动修复，补充变更预览、证据展示和修复后下载的测试。
- 将最后采用的源码、数据、依赖和结果版本整理为一组可对应的报告引用。
- 更改规则后记录开发过程和测试访问情况，避免把既有正式集当成完全未见过的验证数据。

### 12.3 课程提交材料

- 两页报告中纳入问题、方法、范围限定、已验证指标、失败案例、运行时间和局限。
- 报告明确自动修复覆盖率 10%，并解释官方通过率没有变化的原因。
- 准备 10 分钟展示和可离线运行的演示文件。
- 每位组员确认自己的实际贡献。
- 代码提交可用 repository 或 notebook，当前目录尚未整理成最终发布包。
- 异常检测模型及 rule-only/model-only/hybrid 属于后续可选工作，目前没有模型训练或相关比较结果。

## 13．给新 LLM 的执行约定

1. 先确认项目根路径、当前文件、已有结果和源代码摘要，区分当前代码与历史实验。
2. 从开发集与已保存小案例开始，通过后再运行明确授权的评估。
3. 输入 Bundle 使用 fhir_json 读写，字段比较保留 Decimal 精度。
4. 对注错前值、患者归属、源 Bundle 摘要和期望变化路径做断言。
5. 修复器只使用待修复 Bundle 中的证据，真值留在评估器。
6. 精确修复检查整份数据恢复，不能仅凭告警消失计为成功。
7. 记录所有外部验证参数、包版本、代码版本及判断阈值。
8. 原始合成数据、项目规则告警、官方 FHIR error 和 warning 各有明确语义，报告应按对应指标表述。
9. 未取得完整诊断的通过判定应视为待完成。最终本轮数据已完整跑完。
10. 项目中的现成结果可用于核对，新的研究结论需要对应新运行证据。

## 14．原交接新增与验证范围（历史）

为便于迁移，本次把原先位于聊天工作目录中的小型复现代码、三份本地定义和原始基线证据收进项目，并新增路径可配置的 run_hl7.py。第三方 JAR 和约 GB 级 package cache 继续按第 9 节安装。

本次交接实际验证了：

- 审计器目录的 18 项单元测试通过。
- 项目内可迁移的 CLI 精度回归测试通过。
- 新路径入口 --help 可运行。
- 新入口 --prepare-only 在全部 50 个开发变体上完成字段及小数精度检查。
- 保存的基础 15 份开发变体变化位置与标签一致，并保留 Decimal 精度。

原样归档的实验脚本哈希与最终结果中记录的脚本相同。新增路径入口本身尚未重跑整轮 250 例 Java 校验，底层完整运行已有最终结果支撑。迁移后首次正式复现应仍按开发 → 正式的顺序执行。

## 15．完整文件用途清单

下表枚举当前项目内持久文件，忽略 __pycache__ 等自动生成缓存。development-01 至 development-05 的每个文件均单列。源码行号随后续编辑可能变化，按文件和函数名称定位更稳定。

| 文件 | 目的与作用 |
|---|---|
| [Abstract.pdf](<Abstract.pdf>) | Proposal，保存项目目标、预期规则、实验指标和可选范围。 |
| [Final Project Instructions.docx](<Final Project Instructions.docx>) | 更新后的课程提交要求、报告格式、展示和评分标准。 |
| [HANDOFF.md](<HANDOFF.md>) | 本交接文档，给组员和 LLM 的入口。 |
| [auditor/data/rxnorm-rxcuis.txt.gz](<auditor/data/rxnorm-rxcuis.txt.gz>) | 810,968 个现用和历史 RxCUI 的离线集合，运行时加载并缓存。 |
| [auditor/data/rxnorm-source.json](<auditor/data/rxnorm-source.json>) | RxNorm 来源、版本、词表摘要、NLM 归属说明和注错控制码证据。 |
| [auditor/evaluate.py](<auditor/evaluate.py>) | 基础三类的标签验证、变体生成、配对控制扣除和 precision/recall/F1 评分，JSON 输出到 stdout。 |
| [auditor/evaluate_development.py](<auditor/evaluate_development.py>) | 旧开发评估命令的兼容入口，委托 evaluate.py。 |
| [auditor/evaluate_experiment_7.py](<auditor/evaluate_experiment_7.py>) | 确定性选择和生成扩展七类案例，校验源数据和词表并评分。 |
| [auditor/evaluate_experiment_8.py](<auditor/evaluate_experiment_8.py>) | 最初 GoFHIR 自动修复评估流程，含原始控制、覆盖率和精确修复评分，以及旧摘要校验。 |
| [auditor/fhir_auditor.py](<auditor/fhir_auditor.py>) | 核心十类规则、Finding 表示、引用索引、RxNorm 和 Encounter 检查、OperationOutcome 转换及审计 CLI。 |
| [auditor/fhir_json.py](<auditor/fhir_json.py>) | 使用 Decimal 的 FHIR JSON 读写，保留小数精度。 |
| [auditor/fhir_repair.py](<auditor/fhir_repair.py>) | 有本地交叉证据时修复 Observation 患者引用，记录证据并执行修复后检查与回退，提供 CLI。 |
| [auditor/reproduction/definitions/disability-adjusted-life-years.json](<auditor/reproduction/definitions/disability-adjusted-life-years.json>) | 本地 Synthea DALY 扩展 StructureDefinition，Patient 上 decimal 型。 |
| [auditor/reproduction/definitions/iso4217-r4-offline.json](<auditor/reproduction/definitions/iso4217-r4-offline.json>) | 本地 ISO 4217 CodeSystem，来自 FHIR R4 2019-11-01 182 个货币代码的快照。 |
| [auditor/reproduction/definitions/quality-adjusted-life-years.json](<auditor/reproduction/definitions/quality-adjusted-life-years.json>) | 本地 Synthea QALY 扩展 StructureDefinition，Patient 上 decimal 型。 |
| [auditor/reproduction/rerun_precision_hl7.py](<auditor/reproduction/rerun_precision_hl7.py>) | 原样归档的最终实验 8 底层流程，Decimal 字段核对、官方完整验证、checkpoint 和结果输出。 |
| [auditor/reproduction/run_hl7.py](<auditor/reproduction/run_hl7.py>) | 本次新增的可迁移复现入口，配置项目、JAR、缓存、输出、scratch、并发和 JVM 堆。 |
| [auditor/reproduction/summarize_precision_results.py](<auditor/reproduction/summarize_precision_results.py>) | 原样归档的二次复算脚本，从官方文本提取全部硬错误并核对逐案与总体统计，路径见第 10.3 节。 |
| [auditor/reproduction/test_precision_io.py](<auditor/reproduction/test_precision_io.py>) | 可迁移的修复 CLI 精度回归测试，覆盖尾随零、高精度、指数与负零。 |
| [auditor/reproduction/validate_development_baseline.py](<auditor/reproduction/validate_development_baseline.py>) | 原样归档的 20 原始开发 Bundle 基线流程和货币/扩展正反控制。 |
| [auditor/revalidate_experiment_8_hl7.py](<auditor/revalidate_experiment_8_hl7.py>) | 早期官方验证实验流程和 compact 解析器，旧主流程缺少后来补齐的依赖，解析函数被最终脚本复用。 |
| [auditor/test_evaluate.py](<auditor/test_evaluate.py>) | 检测匹配、重复/额外发现和评分相关的回归测试。 |
| [auditor/test_fhir_repair.py](<auditor/test_fhir_repair.py>) | 修复证据、冲突和歧义时转人工、输入保护、其他发现保留及失败回退测试。 |
| [auditor/test_medication_encounter.py](<auditor/test_medication_encounter.py>) | 药物引用、RxNorm、Encounter 字段和时间比较的回归测试。 |
| [auditor/web/app.js](<auditor/web/app.js>) | 网页状态、上传请求、告警渲染和 OperationOutcome 下载逻辑。 |
| [auditor/web/index.html](<auditor/web/index.html>) | 网页结构、文件选择、结果展示和下载入口。 |
| [auditor/web/styles.css](<auditor/web/styles.css>) | 网页视觉样式与响应式布局。 |
| [auditor/web_app.py](<auditor/web_app.py>) | 本地 HTTP 服务、静态文件、上传与审计 API、50 MiB 限制和错误响应。 |
| [experiment-prep/development-01/broken-patient-reference.json](<experiment-prep/development-01/broken-patient-reference.json>) | 该患者的断开患者引用单类别注错完整 Bundle。 |
| [experiment-prep/development-01/incompatible-unit.json](<experiment-prep/development-01/incompatible-unit.json>) | 该患者的葡萄糖单位单类别注错完整 Bundle，同时修改 unit 和 code。 |
| [experiment-prep/development-01/invalid-status.json](<experiment-prep/development-01/invalid-status.json>) | 该患者的 status 单类别注错完整 Bundle。 |
| [experiment-prep/development-01/original.json](<experiment-prep/development-01/original.json>) | 该开发患者的原始完整 Bundle，配对控制和演示输入。 |
| [experiment-prep/development-02/broken-patient-reference.json](<experiment-prep/development-02/broken-patient-reference.json>) | 该患者的断开患者引用单类别注错完整 Bundle。 |
| [experiment-prep/development-02/incompatible-unit.json](<experiment-prep/development-02/incompatible-unit.json>) | 该患者的葡萄糖单位单类别注错完整 Bundle，同时修改 unit 和 code。 |
| [experiment-prep/development-02/invalid-status.json](<experiment-prep/development-02/invalid-status.json>) | 该患者的 status 单类别注错完整 Bundle。 |
| [experiment-prep/development-02/original.json](<experiment-prep/development-02/original.json>) | 该开发患者的原始完整 Bundle，配对控制和演示输入。 |
| [experiment-prep/development-03/broken-patient-reference.json](<experiment-prep/development-03/broken-patient-reference.json>) | 该患者的断开患者引用单类别注错完整 Bundle。 |
| [experiment-prep/development-03/incompatible-unit.json](<experiment-prep/development-03/incompatible-unit.json>) | 该患者的葡萄糖单位单类别注错完整 Bundle，同时修改 unit 和 code。 |
| [experiment-prep/development-03/invalid-status.json](<experiment-prep/development-03/invalid-status.json>) | 该患者的 status 单类别注错完整 Bundle。 |
| [experiment-prep/development-03/original.json](<experiment-prep/development-03/original.json>) | 该开发患者的原始完整 Bundle，配对控制和演示输入。 |
| [experiment-prep/development-04/broken-patient-reference.json](<experiment-prep/development-04/broken-patient-reference.json>) | 该患者的断开患者引用单类别注错完整 Bundle。 |
| [experiment-prep/development-04/incompatible-unit.json](<experiment-prep/development-04/incompatible-unit.json>) | 该患者的葡萄糖单位单类别注错完整 Bundle，同时修改 unit 和 code。 |
| [experiment-prep/development-04/invalid-status.json](<experiment-prep/development-04/invalid-status.json>) | 该患者的 status 单类别注错完整 Bundle。 |
| [experiment-prep/development-04/original.json](<experiment-prep/development-04/original.json>) | 该开发患者的原始完整 Bundle，配对控制和演示输入。 |
| [experiment-prep/development-05/broken-patient-reference.json](<experiment-prep/development-05/broken-patient-reference.json>) | 该患者的断开患者引用单类别注错完整 Bundle。 |
| [experiment-prep/development-05/incompatible-unit.json](<experiment-prep/development-05/incompatible-unit.json>) | 该患者的葡萄糖单位单类别注错完整 Bundle，同时修改 unit 和 code。 |
| [experiment-prep/development-05/invalid-status.json](<experiment-prep/development-05/invalid-status.json>) | 该患者的 status 单类别注错完整 Bundle。 |
| [experiment-prep/development-05/original.json](<experiment-prep/development-05/original.json>) | 该开发患者的原始完整 Bundle，配对控制和演示输入。 |
| [experiment-prep/development-validation/auditor-results.json](<experiment-prep/development-validation/auditor-results.json>) | 早期基础三规则开发评估结果。 |
| [experiment-prep/development-validation/hl7-targeted-outcomes.json.gz](<experiment-prep/development-validation/hl7-targeted-outcomes.json.gz>) | 早期目标提取 Bundle 的官方 OperationOutcome 压缩记录。 |
| [experiment-prep/development-validation/summary.json](<experiment-prep/development-validation/summary.json>) | 实验 1–3 的早期开发验证总结，明确早期完整 Bundle 验证未产生完整结果集。 |
| [experiment-prep/development_cases.jsonl](<experiment-prep/development_cases.jsonl>) | 基础三类开发真值，15 例，每行含修改前值、修改路径和期望发现。 |
| [experiment-prep/experiment-4-alert-review.json](<experiment-prep/experiment-4-alert-review.json>) | 80 个原始正式 Bundle 的旧三规则告警统计与人工复核框架，当前告警为 0。 |
| [experiment-prep/experiment-5-summary.json](<experiment-prep/experiment-5-summary.json>) | 旧三规则性能实验的环境、分档、协议、平均/p95 和原始计时摘要。 |
| [experiment-prep/experiment-5-timings.jsonl](<experiment-prep/experiment-5-timings.jsonl>) | 150 个计时样本的逐次原始记录。 |
| [experiment-prep/experiment-6-web-test.json](<experiment-prep/experiment-6-web-test.json>) | 浏览器上传、显示、下载、无效输入、移动布局和下载 OperationOutcome 验证证据。 |
| [experiment-prep/experiment-7/development-cases.jsonl](<experiment-prep/experiment-7/development-cases.jsonl>) | 扩展七类 development 真值，35 例。 |
| [experiment-prep/experiment-7/development-results.json](<experiment-prep/experiment-7/development-results.json>) | 实验 7 development 检测成绩、逐案结果、inline/reference 分布及摘要。 |
| [experiment-prep/experiment-7/test-cases.jsonl](<experiment-prep/experiment-7/test-cases.jsonl>) | 扩展七类 test 真值，175 例。 |
| [experiment-prep/experiment-7/test-results.json](<experiment-prep/experiment-7/test-results.json>) | 实验 7 test 检测成绩、逐案结果、inline/reference 分布及摘要。 |
| [experiment-prep/experiment-8/development-results.json](<experiment-prep/experiment-8/development-results.json>) | 初始实验 8 development 自动修复评分和 GoFHIR 验证结果，属于旧验证配置。 |
| [experiment-prep/experiment-8/hl7-development-results.json](<experiment-prep/experiment-8/hl7-development-results.json>) | 第一次官方 development 复核，保留依赖缺失和部分截断诊断的历史证据。 |
| [experiment-prep/experiment-8/hl7-test-results.json](<experiment-prep/experiment-8/hl7-test-results.json>) | 第一次官方 test 复核，保留依赖缺失和部分截断诊断的历史证据。 |
| [experiment-prep/experiment-8/precision-hl7/baseline-code-audit.json](<experiment-prep/experiment-8/precision-hl7/baseline-code-audit.json>) | 原始样本依赖对照的 3276/2872/404/0 硬错误计数和旧 JSON 精度问题检查记录。 |
| [experiment-prep/experiment-8/precision-hl7/development-baseline-results.json](<experiment-prep/experiment-8/precision-hl7/development-baseline-results.json>) | 补齐依赖后的 20 份原始开发 Bundle 完整结果及正反控制，20/20 通过。 |
| [experiment-prep/experiment-8/precision-hl7/precision-development-checks.json](<experiment-prep/experiment-8/precision-hl7/precision-development-checks.json>) | 最终 development 注错/修复路径与 Decimal 精度一致性检查，每例列出 injected_paths 与 repaired_paths。 |
| [experiment-prep/experiment-8/precision-hl7/precision-hl7-development-results.json](<experiment-prep/experiment-8/precision-hl7/precision-hl7-development-results.json>) | 最终完整官方 development 逐案判定、硬错误统计、源代码摘要、通过率和实际修复子集结果。 |
| [experiment-prep/experiment-8/precision-hl7/precision-hl7-development-summary.json](<experiment-prep/experiment-8/precision-hl7/precision-hl7-development-summary.json>) | 最终 development 指标、逐类结果及全部失败案例的官方硬错误文本，优先用于阅读。 |
| [experiment-prep/experiment-8/precision-hl7/precision-hl7-test-results.json](<experiment-prep/experiment-8/precision-hl7/precision-hl7-test-results.json>) | 最终完整官方 test 逐案判定、硬错误统计、源代码摘要、通过率和实际修复子集结果。 |
| [experiment-prep/experiment-8/precision-hl7/precision-hl7-test-summary.json](<experiment-prep/experiment-8/precision-hl7/precision-hl7-test-summary.json>) | 最终 test 指标、逐类结果及全部失败案例的官方硬错误文本，优先用于阅读。 |
| [experiment-prep/experiment-8/precision-hl7/precision-test-checks.json](<experiment-prep/experiment-8/precision-hl7/precision-test-checks.json>) | 最终 test 注错/修复路径与 Decimal 精度一致性检查，每例列出 injected_paths 与 repaired_paths。 |
| [experiment-prep/experiment-8/precision-hl7/test_precision_io.py](<experiment-prep/experiment-8/precision-hl7/test_precision_io.py>) | 当时精度回归测试的原样归档，保留原绝对路径。迁移后用 auditor/reproduction 下的可迁移测试。 |
| [experiment-prep/experiment-8/test-results.json](<experiment-prep/experiment-8/test-results.json>) | 初始实验 8 test 自动修复评分和 GoFHIR 验证结果，属于旧验证配置。 |
| [experiment-prep/patient_split.json](<experiment-prep/patient_split.json>) | 患者归属、原始 member 摘要、划分算法、基础案例选择协议和标签摘要。 |
| [experiment-prep/synthea-r4.zip](<experiment-prep/synthea-r4.zip>) | 冻结原始 Synthea FHIR R4 数据，所有源 Bundle 与变体的来源。 |
| [experiment-prep/test-results.json](<experiment-prep/test-results.json>) | 实验 3 原始正式检测成绩，保存逐案 TP/FP/FN 证据和源码摘要。 |
| [experiment-prep/test_cases.jsonl](<experiment-prep/test_cases.jsonl>) | 基础三类正式真值，75 例。 |

## 16．原交接文件核对（历史快照）

此处 77 个文件与摘要对应原十规则交接，不是当前完整目录清单。当前源码摘要见
`experiment-prep/current-version/verification.json`；最新结果摘要见同目录 `summary.json`。

本清单覆盖 77 个持久文件，包括本文件。代码、真值和结果均已逐项关联用途。自动生成缓存不作为交接内容。

最新关键结果的 SHA-256 如下，用于传输后检查文件完整性。

| 文件 | SHA-256 |
|---|---|
| `experiment-prep/synthea-r4.zip` | `171d47ce7583069da5b86d2b9c9511d02c6c2dd8d368c8caddf91e7c82779c89` |
| `experiment-prep/patient_split.json` | `113022d955126a3a4854511d2d3f05fd179f6980ffe5ce493a52aca902f2ca19` |
| `auditor/fhir_json.py` | `dfbed3798f6a29e818486381699a42c70ade2ed085492c6bca3d946bff43d987` |
| `auditor/reproduction/rerun_precision_hl7.py` | `f3bf74b4f691d0ef5dd501c0959d272df07ee2fd4e4d1af2b2186f665f631abf` |
| `experiment-prep/experiment-8/precision-hl7/precision-hl7-test-summary.json` | `6e637191d0b6537da1fac30b791f9c7d15755bb52ab6c2ff56ad66ec98bf842e` |

<a id="current-version-log"></a>

## 17．2026-12-02 续作：十三类规则与统一版本评估

本节记录在 `/Users/michaelhou/Desktop/cbb 7400 final project` 的续作。第 2–16 节的
实验数字、源码摘要和路径属于上一版交接快照；没有覆盖任何历史真值或结果。

### 17.1 本次实现

补齐第 12.1 节提出的三类检查，统一为 `warning` / `project-data-quality`，不自动修复：

| 类别 | 确切范围与限制 |
|---|---|
| `missing_observation_loinc` | 仅检查明确编码为 HL7 `laboratory` 类别的 Observation 是否有非空 LOINC coding；不推断问卷/生命体征为实验室项目，也不验证 LOINC 词表成员关系。 |
| `duplicate_observation` | 已确认状态、精确到秒且带时区的有效时间、subject 引用、encounter 或 specimen 引用及结果均存在时，比较完整临床内容；只忽略 id/meta/text。每个后续相同项告警一次。history Bundle 不适用。不同时间、结果、状态或临床标识不合并；相同时间的合法重测仍可能告警，因此只作复核候选。 |
| `implausible_observation_value` | 仅 final/amended/corrected、LOINC 2339-0、UCUM mg/dL、无 comparator 的有限数值小于 0。下限来自质量浓度的物理语义推论，不是引用的临床正常值阈值；不覆盖正数极值、mmol/L 或一般异常检测。 |

规则实现位于 `auditor/observation_rules.py`，核心入口仍为
`auditor/fhir_auditor.py`。HL7 R4 与 LOINC 官方来源、政策版本和边界写在
`auditor/data/observation-rule-policy.json`。新增正反例覆盖合法重测、非实验室类别、
比较符、部分日期、小数精度、history 以及无效 status 的容错。

网页已增加三类中文说明。`web_app.py` 改用 Decimal 解析，避免审计前丢失数值精度；
基础 `evaluate.py` 的原始控制解析和已保存开发变体比较也修复为保留小数精度。
共享 JSON 入口拒绝 JSON 标准以外的 NaN/Infinity。

### 17.2 统一评估与复现

新增 `auditor/evaluate_current.py`。先开发，再在完全相同的源码/政策/数据摘要下运行正式集：

```bash
python3 -B auditor/evaluate_current.py --split development --output-dir /tmp/cbb7400-study --benchmark
python3 -B auditor/evaluate_current.py --split test --output-dir /tmp/cbb7400-study --benchmark
python3 -B auditor/evaluate_current_repair.py --split development --output-dir /tmp/cbb7400-study
python3 -B auditor/evaluate_current_repair.py --split test --output-dir /tmp/cbb7400-study
```

新规则分别确定性选择 5/25 位患者，生成 15/75 个新独立变体；旧 50/250 个真值保持冻结。
统一检测评估因此为 65/325 个变体，覆盖 13 类。全部 20/80 个原始控制另行统计背景告警。
没有读取 reserve 患者。正式集在历史工作中已经使用过，这次属于版本回归与受控注错评估，
不能描述为首次接触的临床外部验证。

每个变体核对源文件哈希、患者与目标身份、修改前字段；序列化后比较 Decimal 表示；
反向撤销已记录修改后必须恢复完整原始数据。检测先扣除原始控制中的同位置告警，
按类别、fullUrl 与 JSON Pointer 匹配一次，额外新发现计入该注错实验的 FP。
这些 FP 与原始数据中的背景告警是不同指标。

`auditor/evaluate_current_repair.py` 独立检查输入不变、修改轨迹、小数精度和整份原始恢复。
验收还要求预期患者引用修复全部恢复，其他类别不扩大自动修复范围。
它不运行 Java Validator。

`auditor/benchmark_current.py` 可在其他评估完成后单独复测正式集性能，避免同时进行
注错/修复评分造成项目内计算竞争。每档 5 份原始文件，每份 3 次预热、10 次计时，
保留逐次值；50 次测量不是 50 位独立患者。包括 Decimal 解析、审计、OperationOutcome
构造与序列化，排除磁盘、ZIP、浏览器和 Java。操作系统及其他后台应用负载未控制。

### 17.3 验证、演示与文件入口

- `python3 -B -m unittest discover -s auditor`：56 项通过；额外修复 CLI 精度回归 1 项通过，共 57 项。
- `experiment-prep/current-version/verification.json`：上述检查与最终源码文件摘要。
- `experiment-prep/current-version/web-regression.json`：9 项真实 HTTP 回归通过，包括十三类规则、无效输入、文件大小限制及 Decimal 传递。
- `experiment-prep/current-version/demo-http-regression.json`：13 个真实演示变体和 1 份原始控制全部通过 HTTP 上传，发现及 OperationOutcome 与保存的预期内容一致。
- `demo/`：按开发真值为每类选取较小的完整 Bundle，共 13 份；各有预期 OperationOutcome，并提供原始控制和 manifest。每个变体恰有一项预期告警；原始演示控制无告警。
- `auditor/export_demo.py`：从成功的开发评估重建演示文件；不使用正式或保留患者。
- `README.md`：当前机器可直接执行的启动、测试与复现说明。

用户选择只继续本地代码与 HTTP 测试，因此最终版本没有重跑浏览器应用。
较早的 headless Chrome 试验通过桌面/390px、上传、恢复和 Blob 内容对照，但在最终文字
调整之前，不作为当前完整源码快照的浏览器验收证据。浏览器工具保留在
`auditor/browser_regression.py`，之后使用应用前应先征得用户许可。

十三规则版 325 个正式变体的独立官方验证已完成，见第 17.7 节。临床外部数据验证、一般数值异常检测、最终两页课程报告、
10 分钟展示和各成员确认的贡献说明仍待完成。

### 17.4 最新检测与背景告警结果

| 集合 | 旧类别变体 | 新三类变体 | 总 TP / 变体 | FP | FN | precision / recall / F1 |
|---|---:|---:|---:|---:|---:|---|
| development | 50 | 15 | 65 / 65 | 0 | 0 | 1.0 / 1.0 / 1.0 |
| test | 250 | 75 | 325 / 325 | 0 | 0 | 1.0 / 1.0 / 1.0 |

13 类均为开发 5/5、正式 25/25；分类严重性/issue code/kind 无不一致。
原始控制的结果如下，不能与注错实验的 FP 混为一谈：

| 集合 | 原始 Bundle | 资源数 | Observation | 背景告警 | 有告警 Bundle | 每 100 资源告警 |
|---|---:|---:|---:|---:|---:|---:|
| development | 20 | 22,103 | 7,399 | 7 | 1 | 0.03167 |
| test | 80 | 112,858 | 42,977 | 21 | 3 | 0.01861 |

28 项均为重复候选，已逐条作 Codex/LLM 辅助的源记录证据复核，非临床专家裁决。
它们分成四组，每组七项共享分析物；同一患者、encounter、时间与结果完全一致，
但分别被综合/基础代谢 DiagnosticReport 引用。各组两份面板的肌酐结果不同，因此
不是整份面板完全重复。没有标本/独立测量标识可确认共享结果的来源意图。
结论为“重叠面板的共享结果，来源待确认”，不标为已确认错误或 FP，也不建议自动删除。
证据及全部逐项复核见 `experiment-prep/current-version/background-review.json`。

### 17.5 独立性能记录

报告采用 `experiment-prep/current-version/benchmark/summary.json` 与同目录
`timings.jsonl`，不采用检测任务内嵌的计时。复现命令：

```bash
python3 -B auditor/benchmark_current.py --study-dir /tmp/cbb7400-study --output-dir /tmp/cbb7400-benchmark
```

| 档位 | 资源数范围 | 平均 ms | p95 ms |
|---|---:|---:|---:|
| small | 196–338 | 8.502 | 26.210 |
| medium | 700–720 | 21.323 | 37.120 |
| large | 5,924–11,472 | 419.987 | 587.607 |

本次独立计时时，检测、HTTP 与背景复核任务均已结束；唯一仍在计算的修复评估工作进程
在计时期间临时 SIGSTOP，并在 finally 中 SIGCONT 恢复。该执行记录保存在
`benchmark/execution-context.json`。因此项目评估进程没有并发计算，但其他系统/应用负载
未控制。当前 Python 为 3.8.10；完整 OS/CPU/内存元数据保存在 summary 中，不沿用旧机器规格。

另新增可迁移的 `auditor/reproduction/review_current_background.py` 和
`auditor/reproduction/check_demo_http.py`，重跑到临时目录后逐项核对原始证据，
全部 28 项复核和 14 个 HTTP 案例一致；见 `reproduction-verification.json`。

### 17.6 最新自动修复结果与本轮收尾

| 集合 | 变体 | 尝试/应用 | 覆盖率 | 完整精确恢复 | 精确修复率 | 人工复核案例 | 失败/误修 |
|---|---:|---:|---:|---:|---:|---:|---|
| development | 65 | 5 / 5 | 7.69% | 5 | 100% | 60 | 0 / 0 |
| test | 325 | 25 / 25 | 7.69% | 25 | 100% | 300 | 0 / 0 |

全部预期断开患者引用案例均精确恢复原始整份 JSON，保留 Decimal 表示；
修改位置与 applied 轨迹完全一致，输入对象未被改动。其余十二类未扩大自动修复范围。
20/80 份原始控制均没有应用修复或失败回退，输入与输出未改变。
覆盖率从旧研究的 10% 变为 7.69%，原因是增加了 15/75 个仅告警的新类别案例，
可修复案例数仍为 5/25。正式集的官方独立通过率见第 17.7 节。

结果位于 `development-repair-results.json` / `test-repair-results.json`。
`experiment-prep/current-version/summary.json` 汇总本轮检测、背景告警、修复、性能及验证范围，
并提供各证据文件摘要。离线评估包含大量整份序列化/精度/字段比对，耗时可达数十分钟，
不能把这个耗时当作单次审计性能。最终代码与研究证据已对应，后续主要交付为课程报告、
展示和成员确认的贡献说明。

### 17.7 十三规则版正式集官方 HL7 整份验证

使用官方 HL7 Java Validator 7.0.8、FHIR R4 4.0.1、US Core 6.1.0、本地术语缓存及三份补充定义
（Synthea DALY、QALY 与 ISO 4217 R4 快照）。沿用第 9 节的离线和 `-level errors` 设置，
整份 Bundle 无 `error` / `fatal` 即计为通过。实际加载的包版本与 SHA-256 见验证汇总。

基于冻结真值验证了全部 325 份修复前变体，以及 25 份修改后的 Bundle，共 **350 份完整输入**。
其中 275 份输入沿用旧实验已生成的 JSON，在核对 SHA-256、冻结改动和小数精度后重新提交给验证器。
另外 300 个案例的修复前后 JSON 字节相同，配对统计复用同一份官方结果。全部输入均有完整的诊断记录。

| 正式测试范围 | 修复前通过 | 修复后通过 |
|---|---:|---:|
| 全部十三类变体 | 200/325（61.54%） | 200/325（61.54%） |
| 实际修复患者引用的案例 | 25/25（100.00%） | 25/25（100.00%） |
| 无自动修复的案例 | 175/300（58.33%） | 175/300（58.33%） |

整体通过率变化 **0.00 个百分点**。通过状态由失败转为通过的有 0 个，
由通过转为失败的有 0 个。
自动修复的精确恢复率衡量能否恢复原始数据，官方通过率衡量该验证配置下的 FHIR 合规判定。

| 新增规则类别 | 修复前通过 | 修复后通过 |
|---|---:|---:|
| 实验室 Observation 缺失 LOINC | 25/25（100.00%） | 25/25（100.00%） |
| 重复 Observation 候选 | 25/25（100.00%） | 25/25（100.00%） |
| 负值血糖 | 25/25（100.00%） | 25/25（100.00%） |

其余十类的逐类分数、全部 325 个配对判定、输入摘要和原始诊断均归档在
[`experiment-prep/current-version/hl7/`](experiment-prep/current-version/hl7/)。详细 warning 需另用相应级别运行。

从项目根目录运行。将 `FHIR_TOOLS_DIR` 指向按第 9 节准备的验证依赖目录，使用新的输出目录。

```bash
HL7_RUN=$(mktemp -d /tmp/cbb7400-hl7.XXXXXX)
python3 -B auditor/reproduction/validate_current_hl7.py \
  --validator "$FHIR_TOOLS_DIR/validator_cli.jar" \
  --us-core "$FHIR_TOOLS_DIR/us-core-6.1.0.tgz" \
  --java-home "$FHIR_TOOLS_DIR/cache-home" \
  --output-dir "$HL7_RUN/results" --scratch "$HL7_RUN/scratch"
```
