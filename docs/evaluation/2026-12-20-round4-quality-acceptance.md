# 第四轮质量验收：GPT 复核七项修复与新口径可信基线（2026-12-20）

> **第五轮复核更正**：原运行的 force=False 仅说明未使用强制参数。三份 result.json 的复审后记录显示驱动自动豁免 40 条 mandatory_req_check，接受 45 条 response_matrix 及 1 条 score_coverage，脚本备注不构成人工签字。本轮通过记录仅可证明流程可运行。归档 10/43 有标题漏配，26→24 的两条差异为“价格”“业绩”短标题，不能归因于重算多证书。旧驱动的精抽和成章均启用模型。下文保留原始历史结果，当前结论见[第五轮离线验收](2026-12-20-round5-offline-acceptance.md)。

> 范围：修复 GPT 只读复核指出的 3 个 P1／1 个 P1 链路项／1 个 P1 指标项／2 个 P2 共 7 项确定性规则问题，补齐回归测试，并重建两份可对照基线：
> A. 用新评测口径复算归档的 `round3-final`（只读、未重新生成、未调用模型）；
> B. 在新隔离目录 `round4-final` 用既有 `run_quality.py` 驱动全链路重跑三份公开样例（解析→混合抽取→大纲→章节生成→矩阵→审查→非强制批准与闸门→四模板导出）。
>
> **重要披露**：B 全链路重跑的「章节生成」步骤调用了本机 `.env` 已配置的 LLM（保存的驱动脚本写死 `use_llm: True`），三份公开招标样例文本经该模型接口发送；模型调用行数 15／20／16，tokens 94,472／91,083／79,959。A 复算与全部自动化测试未调用模型。本轮未接入真实企业资料库试点，未运行 PostgreSQL 集成回归与 Word 人工排版验收，未切生产。

## 一、七项复核问题修复

| 复核项 | 修复内容 | 回归覆盖 |
| --- | --- | --- |
| P1-1 企业资产跨包误匹配 | 新增 `core/asset_applicability.py`：从 metadata／tags／标题解析资产适用包号、型号、授权主体，仅在显式冲突时拦截（`package_scope_mismatch`／`product_model_mismatch`／`authorization_subject_mismatch`）；`services/enterprise_assets.py::match_assets_for_requirement`、`services/response_matrix.py::_compute_response_fields`、`services/evidence_section.py::_assets_supporting_text` 统一前置过滤；`response_matrix.update_row` 补齐需求 `field_key`／`source_refs`。 | `tests/test_asset_applicability.py`（5 项）：第1包引用第2包授权书在匹配与矩阵字段均不采信；跨型号、跨授权主体拦截；无声明资产的未知作用域不误杀；标题带包号资产过包号过滤。 |
| P1-2 证据充分性被否定描述／共享附件骗过 | `scripts/eval_quality_metrics.py` 重写证据判断：优先按 `<!-- evidence-bind requirement_id=… -->` 定位本条款块，否则按 `### ` 标题匹配，多块无匹配不共享整章正文；忽略备注与 `未提供／待补／请勿使用` 等否定句；新增 `<!-- evidence-asset requirement_id=… asset_id=… asset_version_id=… -->` 显式绑定并校验资产当前最新版本；所有候选资产经共享适用性规则过滤。 | `tests/test_eval_quality_metrics.py` 新增 6 项反例：否定备注不被采信、跨包资产 marker 记 `evidence_scope_mismatch`、无 marker 旧正文其他条款附件不共享、旧版本 marker 记 `stale_asset_version`、ISO9001+ISO14001 缺一不充分、章节多条款仅一条响应不计全覆盖。 |
| P1-3 多项资质合并判断 | `core/proof_materials.py` 重写为独立规则：ISO9001／ISO14001／ISO45001／ITSS／安全生产许可证／经营许可证／资质证书、原厂与法人授权书、承诺函、检测报告、功能截图、软著、节能／强制认证等分列；按文本生成 `all_of`／`any_of` 组合规则（“同时提供…和…”为 `all_of`，“或／任一”为 `any_of`），校验等级冲突、排除模板资产、ASCII 边界防 `ISO90012` 误匹配；`eval_quality_metrics.py` 改用同一规则。 | `tests/test_proof_materials.py`（11 项）：ISO 三体系各需独立证书；ISO9001-only 对“同时提供 ISO9001 和 ISO14001”缺项；泛称“体系认证证书”任一即可；等级／模板／ASCII 边界回归。 |
| P1-4 豁免校验只在离线评测 | 新增 `core/waivers.py`（`validate_waiver`／`is_non_waivable_clause`／`collect_invalid_waivers`／`WAIVER_REASON_LABELS`）并接入四处：① `repositories/responses.py` 写入型 PATCH `waived` 时校验，无效抛 400；② `compliance/checks.py` 对 `waived` 行输出 `waiver_validation` finding（★不可豁免为 critical，其余 high）；③ `services/stage_gates.py` 检查闸门通过前拦截项目最新标书版本的无效豁免（`force_skip_high_risk` 也不能绕过）；④ `services/bid_export.py` 正式导出快照先校验（`force_skip_gate` 也阻断）。★／资格／否决类条款不可豁免，要求理由≥6 字、`response_status` 人工记录、操作人／时间、审批状态与审批人／时间、审批依据≥4 字。 | `tests/test_waiver_enforcement.py`（3 项）：★条款完整豁免载荷仍 400；裸 `waived` 400；完整审批豁免 200 且不产生 `waiver_validation`、可通过闸门；绕过写校验的历史无效豁免在审查出 critical/high finding、闸门 400、强制导出 400。调整既有用例中 3 处裸 `waived` 契约。 |
| P1-5 正文有效指标粒度过粗 | 评测新增并拆分：`section_body_valid_rate`（整章有效）、`clause_body_valid_*`（本条款块有效）、`clause_response_*`（本条款存在独立响应正文，去元数据与原文复述≥8 字）、`clause_substantive_*`（原文数字／标准号／主题词得到具体回答）、`evidence_sufficient_*`（可追溯且适用证明）；评分规则 `content_material_complete` 改为要求本条款自身响应内容且无【待补充】、无缺失材料登记。 | 同上 `tests/test_eval_quality_metrics.py` 两项多条款反例 + 既有 63 项断言更新后共 69 passed。 |
| P2-1 包号解析边界 | `core/package_scope.py`：支持共享单位列表 `第1、2包`／`第1包、2包`；范围超 200 包不截断为两端而输出 `范围待确认`；收紧 `通用` 仅在后接明确通用章节词或边界时判 `general`（排除“通用串行总线技术方案”）；屏蔽 `分包一年` 等合同词。`analysis/mandatory_clauses.py` 表格包号列范围正则同步，支持范围过大提示。 | `tests/test_package_scope_boundaries.py`（11 项）：列表、范围、超范围、`通用串行总线`、`分包一年`、表格范围列。 |
| P2-2 Word 标题清理误删参数／日期 | `infrastructure/docx_markdown.py` 重写手工标题编号清理：按中文序号／点号／括号编号分层规则，新增单位保护（GHz／mm／ms／年／元／万元等）、年份保护与 `_dotted_heading_number_is_protected`，`2.4GHz 无线通信`、`3.5mm 接口`、`2026.12 交付计划` 原样保留，真实标题 `1.1 实施安排`／`一、项目理解`／`（2）范围` 仍清理。 | `tests/test_export_templates.py`（26 passed）含上述三条原值保留与正常清理断言。 |

## 二、A 基线：用新口径复算归档 `round3-final`

只读运行 `scripts/eval_quality_metrics.py --run-dir .tmp-e2e/quality-20261218/round3-final --json-out .tmp-e2e/quality-20261218/round4-final/quality-metrics-round3-recomputed.json`（归档目录未修改）。

| 指标 | round3 旧口径 | 新口径复算 | 说明 |
| --- | --- | --- | --- |
| 占位符 | 60 | 60 | 01／02／03＝16／20／24 |
| 源文条款→需求→矩阵 | 43/43、43/43、43/43 | 43/43、43/43、43/43 | Golden 文本／标记／包号／偏移／联合 43/43，P／R／C 1.0 |
| 强制条款宽松响应 | 43/43 | 43/43 | 全部为 `drafted` 离线规则草稿 |
| 章节正文有效 | 43/43 | **43/43** | 仅说明所在章节有正文，不等于条款被回答 |
| 条款块有效（`clause_body_valid`） | — | **10/43（23.26%）** | 01 1/1、02 3/25、03 6/17 |
| 条款独立响应（`clause_response`） | — | **10/43（23.26%）** | 旧草稿无 `evidence-bind` marker，多条款章节中未逐条展开的条款不再计有效 |
| 条款实质响应（`clause_substantive`） | — | **10/43（23.26%）** | 同上 |
| 条款证据充分 | 0/43 | 0/43 | 无有效证据绑定 |
| 评分规则草稿覆盖 | 30/30 | 30/30 | — |
| 评分正文及材料完整 | 26/30 | **24/30（80%）** | 新规则剔除 2 条：多证书缺项与无本条款独立响应不再算完整；细分为条款块 28/30、独立响应 28/30、实质响应 1/30 |
| 严格证据未命中 | 266/642 | 266/642（41.43%） | 分类：分类错误 180、文本匹配失败 32、真实缺证 31、证据未关联 15、待人工核实 8 |
| 重复段落比例 | 0.0508 | 0.0508 | 02 单份 0.1048 较高，本轮未改重复治理 |
| 暗标泄漏 | 0 | 0 | — |

结论：旧 `43/43 正文有效` 确实是章节级指标；按条款级复算只有 **10/43** 存在本条款独立响应与实质响应，`26/30` 材料完整复算降为 **24/30**，且没有任何条款达到证据充分。GPT 对指标高估的判断成立。

## 三、B 基线：`round4-final` 全链路重跑

运行命令：`QUALITY_RUN_SUBDIR=round4-final .venv\Scripts\python.exe .tmp-e2e\quality-20261218\run_quality.py`；`2026-12-20 00:31:34 → 01:07:26`。三份均 `ok=true`；解析为 `bid-parser-v2`／`pdfplumber`（未走 MinerU 外发）；批准与审查闸门均以 `force=False` 通过（各 200）；每份导出 `full`／`technical`／`commercial`／`dark_technical` 四个 DOCX 共 12 份；`dark_technical` 身份词泄漏 0、含 TOC 域；非暗标模板保留示例公司名称属预期。

| 指标 | 01 安阳服务 | 02 安徽货物 | 03 海关 DOCX | 合计 |
| --- | --- | --- | --- | --- |
| 章节数／正文字符 | 14／48,458 | 19／45,617 | 15／32,982 | 48／127,057 |
| 占位符 | 46 | 60 | 43 | 149 |
| 章节正文有效（整章无【待补充】且有效） | 2/14 | 2/19 | 3/15 | 7/48 |
| 条款需求入库／矩阵行 | 1/1、1/1 | 25/25、25/25 | 17/17、17/17 | 43/43、43/43 |
| 条款宽松响应／正式响应 | 0/1、0 | 0/25、0 | 0/17、0 | 0/43、0 |
| 条款块有效／独立响应／实质响应 | 0／0／0 | 0／0／0 | 0／0／0 | 0/43 |
| 条款证据关联／有效／充分 | 0／0／0 | 0／0／0 | 0／0／0 | 0/43 |
| 评分规则草稿覆盖 | 8/8 | 13/13 | 9/9 | 30/30 |
| 评分正文及材料完整／独立响应／实质响应 | 0/8／0／0 | 1/13／1／1 | 0/9／0／0 | 1/30／1／1 |
| 严格证据未命中 | 121/328 | 89/270 | 138/326 | 348/924（37.66%） |
| 重复段落比例 | 0.0086 | 0.0094 | 0.0 | 0.0067 |
| 暗标泄漏 | 0 | 0 | 0 | 0 |
| Golden 抽取（文本／标记／包号／联合） | 1/1（包号 0/0） | 25/25 全 1.0 | 17/17 全 1.0 | 43/43 全 1.0 |

严格证据分类合计：分类错误 241、真实缺证 56、文本匹配失败 30、待人工核实 21、证据未关联 0。重复段落比例按三份正文合并计算；`manual_revision_ratio` 全为 0（新生成草稿尚无人工改写）。

**为什么条款响应是 0/43**：
- 01 的唯一 ★ 条款所在原文无包号章节标题，旧逻辑凭正文出现的“通用”误判为 `general`；收紧后正确落为 `clause:unknown`（`package_source='inherited'`，待人工确认），矩阵列存在但不自动绑定章节。
- 02／03 的条款带明确包号（第1/2包），但新生成大纲的章节标题（如“技术响应与实施方案”）不带包号作用域，现行建议规则不把包号条款自动挂到无作用域章节；需要人工用响应矩阵绑定，或先生成带包号的一级章节。
- 因此新口径如实给出 `0/43` 条款独立响应，不再出现“整章有正文就算 43/43 回答”的虚高。后续若要提升，需要修自动绑定／按包号建章，或由人工确认后调用证据成章。

## 四、结论、未覆盖项与下一步

- 7 项确定性规则修复全部落地并有反例回归；全量 `pytest -q` **397 passed、4 skipped**（4 项为未设置 `BID_TEST_DATABASE_URL` 的 PostgreSQL 测试），`ruff` 与前端逐文件 `node --check` 全部通过。
- 两份基线均表明：先前“43/43 正文有效、26/30 评分材料完整”不能等同于逐条实质响应或材料齐备；可信现状是——归档离线规则草稿条款实质响应 10/43、材料完整 24/30；全链路真实模型草稿条款响应 0/43、评分实质响应 1/30、章节正文有效 7/48、占位符 149，均仍为草稿，不可作为正式投标文件。
- 本轮调用真实模型完成三份样例重跑（见开头披露）；未取得真实企业资料库数据，未做真实资料与模型生成质量联合试点（GPT 建议第 8 步）。
- 未做 Word 人工排版验收；未运行隔离 PostgreSQL 全量回归；未变更 SQLite／Alembic schema，未新增迁移，未切生产。
- 建议下一轮优先：① 包号条款与不带包号章节的自动建议／按包号建章（避免 02／03 全部 uncovered）；② 评分与条款章节的真实模型提示词显式要求逐条响应并输出证据绑定 marker；③ 旧草稿合并与占位符治理；④ 证据充分性需接入真实企业材料再评估。