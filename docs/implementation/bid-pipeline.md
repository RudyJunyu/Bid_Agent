# 投标闭环骨架：闸门／目录／章节／矩阵／资产／检索／成章／审查／导出

版本：2026-11-18，审查闸门补充于 2026-11-30，导出与占位正文补充于 2026-12-01，统一后台任务补充于 2026-12-14，LLM 用量统计与 MinerU 下载重试补充于 2026-12-16，章节版本与批量生成、企业资产附件解析、并发与幂等加固补充于 2026-12-16，第二轮并发与未知页边界加固补充于 2026-12-17，第三轮有效期清除、人工响应快照与部分匹配页首边界加固补充于 2026-12-17，第四轮无到期日过期资产状态切换与完整人工响应快照加固补充于 2026-12-17，第五轮资产审核／启停／有效期维度拆分、按章轻量响应快照查询与跳过原因细分补充于 2026-12-17，第六轮人工过期标记保护、全状态有效期刷新与成章证据按章节查询补充于 2026-12-17，第七轮资产维度独立联动、创建／更新过期语义统一与自然过期条件刷新补充于 2026-12-17，第八轮迁移兼容状态同步与已升级数据库幂等投影修复补充于 2026-12-17，真实三样例基线、评分表结构化解析、投标分析三视图与跨章节一致性检查补充于 2026-12-17，复核修复轮（评分项独立身份与主链路接入、跨页评分补齐、跨章节降噪与评测升级）补充于 2026-12-17。在 0.3.0（B01–B07 草案）之上，工作台具备「要求确认 → 企业资产 → 目录 → 章节／证据成章 → 响应矩阵 → 审查审批 → 模板化 DOCX／可选 PDF」闭环骨架。支持 SQLite platform v13 与 PostgreSQL Alembic `b08_0005`；生产切流按 [B08](b08-postgres.md) 执行。2026-11-30 起，章节正文实际变化会使该标书版本的审查批准失效，并重新打开 check。没有审查批准的标书版本不能导出。只含【待补充】的占位正文不算已起草，强制项不会因此被审查跳过。2026-12-14 起，LLM 精抽与导出统一进入数据库任务，由同一 Worker 执行。2026-12-16 起，`LLM_Invoke` 的同步／异步与 JSON 调用均累加 token 用量（含流式 usage 块）；MinerU 结果包下载对连接错误、SSL EOF 与 429／5xx 最多重试 3 次，4xx 客户端错误不重试；MinerU 页码标记按页内连续文本块联合匹配，歧义或低置信度页不注入数字标记并保留未知页边界。同日章节每次实际变化写入不可变 `bid_section_versions` 快照，支持历史查看、对比与新版本恢复；批量章节生成作为 `section_generation` 数据库任务由同一 Worker 逐章执行，默认跳过已有实质正文和人工 responded／waived 章节，计划快照固化章节版本号、允许覆盖的人工终态响应行 id 与响应快照，并在排队后／生成期间／最终写入重新校验人工状态、完整关联响应快照与章节版本号（避免覆盖人工编辑）；同幂等键重放先返回原任务（含已完成）再规划新任务。企业资产附件解析作为 `asset_parse` 数据库任务由同一 Worker 执行，抽取结构化字段供人工确认，并将解析文本与已确认字段切块进入项目证据库（过期／停用资产块不可检索、不可成章）；资产证书日期字段严格校验 `YYYY-MM-DD`，无法确定有效期时不会把 `expired` 恢复为 `active`，过期资产基于原始状态校验且 `clear_expires_on` 与 `status=active` 组合也需提供合法未过期日期；无有效到期日期的 `expired` 资产在第五轮拆分状态模型后通过 `validity_status=expired` 保留过期依据：允许停用但再次启用仍需合法未过期日期；`status` 作为兼容投影保留，API 同时返回 `review_status`／`enabled`／`validity_status`。批量章节跳过原因细分 `response_changed`／`response_unlinked`／`response_added`／`human_finalized`，执行阶段按章节查询轻量响应快照；第六轮进一步将 `collect_evidence` 的响应读取改为按章节 `list_for_section`（保留标题匹配与检索回退），不再读取完整响应矩阵。`validity_status` 按业务日期统一维护所有审核／启停状态，普通编辑与停用保留人工过期标记，SQLite v12／`b08_0004` 回填同步按日期与非法值计算并保留 `review_status`／`enabled`；第七轮明确 `status=expired` 仅将 `validity_status` 设为 `expired`、不改审核与启停维度，创建与更新传入 `expired` 语义一致，`usable` 统一校验 `review_status=approved`、`enabled` 与 `validity_status=valid`，组织级自然过期刷新改为单条条件 `UPDATE` 仅处理已到期且尚未标记过期的候选资产，并在其后对组织内兼容 `status` 与三维度不一致的遗留行执行幂等投影修复（不修改 `updated_at`）。2026-12-17 基线后新增：确定性评分表解析 `services/scoring_table.py`（PDF pipe 表块 + DOCX 扁平文本，多包 `group`、`tiers`／`proofs`，非评标章表格与非评分表块忽略；复核轮补齐跨页截断行 `pending_row` 合并），`services/scoring_requirements.py` 将解析评分表规范化为独立要求项（`field_key=score:{group}:{hash}`，多包同名标题追加 `（第X包）` 展示后缀），在 `requirement_extract.extract_and_store` 落库及 `bid_outline.outline_from_requirements`／`response_matrix.rebuild_matrix` 前幂等同步（保留人工审核项，旧标书需重建目录/矩阵替换历史评分项）；`score_coverage` 分离 `normalized_value`（分值）与 `raw_text`（评分标准）并把 `field_key` 带入评分矩阵；`evidence_section` 成章时把评分标准并入要求摘录与资产匹配。`services/bid_analysis.py` 的 `scoring_analysis` 以评分表项为主源（`source=parsed_table`，无表回退 `requirements`），每行拥有稳定 `id=scoring:{field_key}`，优先按 `field_key` 匹配要求项（标题回退要求唯一且包组不冲突），输出 `summary.groups` 分组小计、`summary.warnings`（如分组总分不足）与 `unmatched_requirement_scoring` 明细；`material_gaps` 按独立 `id` 去重并透传 `warnings`／`group_totals`。新增只读三视图接口（评分分析／资格与废标风险清单／材料缺口，无新表/迁移）；合规检查升级 `compliance-v4`，`cross_section_consistency` 仅在跨章节存在不同归一值时报告（金额按元、期限按年月/天、编号忽略大小写与空白、姓名 2–4 字边界识别、忽略占位符与换行前缀截断），`pricing_check` 仅比较明确报价语境金额并输出不同值明细，`selfcheck_list` 资格/废标改为存在性判断；分层评测新增 `scoring_table` 层并升级 scoring 一对一/分值/分包准确率。复核二轮（数据保护与人工审核一致性）：目录预览 `save=false` 改为纯内存解析不发生产库写入；评分同步与 `replace_drafts` 保护仍被 `requirement_responses` 引用的旧评分草稿（转 `conflict` 待人工核对，不级联删除人工响应），`responses.replace_matrix` 保留不在新矩阵目标内但含人工内容的历史响应；旧评分候选未被评分表覆盖时保留为 `conflict`，不进入自动目录/矩阵；`bid_analysis` 匹配包含 `rejected` 项、活动分析与材料缺口排除驳回项并返回 `rejected_requirement_scoring`，已确认评分项采用人工 `normalized_value` 分值并返回 `original_max_score`/`score_source`/`human_adjusted`，未匹配项与材料缺口附 `legacy_scoring_pending_review` 警告。复核三轮（评分主链路一致性）：目录 `score_coverage_json` 持久化 `field_key_mapping`／`requirement_mapping`／`scoring_sections`，响应矩阵与评分分析优先按身份映射解析章节，标题回退加入包号 token 并禁止跨包；`evidence_section` 按包组隔离评分证据并过滤 `rejected`／评分 `conflict`（直接关联与检索回退）；`responses.replace_matrix` 保护所有状态下的人工备注、非自动摘要、既有 `section_id`、`is_mandatory` 与自定义缺失材料；评分值统一由 `parse_score_value`／`format_score` 以 `None` 判定解析（兼容纯数字、0 分、小数），分析／目录／矩阵／成章共用；`requirement_extract.extract_and_store` 通过 `resolve_extraction_items` 合并既有评分候选，直接重新抽取不会丢失未覆盖旧项。复核四轮（历史映射纠错与人工调整一致性）：`requirement_responses.manual_fields_json` 显式记录人工修改字段，行响应新增 `section_link_source`／`section_group_conflict`／`section_link_warning`，矩阵响应新增 `warnings`；`response_matrix` 先确定最终生效章节（人工保留、自动跟随新建议、无来源旧行仅在明确跨包冲突时纠正），再按该章节正文计算 `response_status`/`missing_materials`，`PATCH` 仅移动章节时对自动状态同步重算；`bid_analysis._resolve_section` 忽略包组冲突的行内章节并按身份映射解析；评分同步／抽取中未被新 payload 覆盖的 `score:` 结构化草稿保留为 `conflict` 并写入 `requirement_items.review_note`，保留原始 `raw_text`／`normalized_value`／`source_refs`；SQLite platform v13／Alembic `b08_0005` 追加上述两列。复核五轮（请求契约与升级兼容）：`responses.update_response` 读取响应行后统一转为 `dict`，修复 SQLite v12→v13 升级后旧行 `manual_fields_json IS NULL` 未重建矩阵直接 PATCH 触发 `sqlite3.Row` 无 `.get()` 的 500；仅当 `response_status` 值实际变化时才记入 `manual_fields_json` 并阻止自动重算；工作台通过 `frontend/web/matrix-patch.js` 的 `buildMatrixPatch` 仅提交变化字段，仅移动章节时只发送 `section_id`／`clear_section`，并将「响应摘要」与「备注」拆为独立输入框分别差量提交，未修改字段不再锁定人工来源或互相覆盖。复核六轮（多行编辑与版本隔离）：`matrix-patch.js` 的 `MatrixDraftStore` 按项目／标书版本／响应行保存未提交草稿，`renderMatrix` 以草稿优先回填控件，保存成功只清除当前行并刷新、后台刷新与保存失败均保留草稿；切换标书版本立即清空旧矩阵视图与状态并提示保留旧版本草稿，保存前校验项目、标书版本与响应行 `bid_version_id` 拦截旧保存事件。复核七轮（字段级草稿与保存期间编辑）：`matrixRowDraft` 仅保存发生变化的字段，渲染以最新服务端行值叠加字段级草稿，后台刷新摘要后仅保存备注不会回写旧摘要；保存返回后仅当当前草稿仍等于提交快照（`matrixDraftEquals`）时才清除，保留请求期间的新输入并在刷新后恢复。复核八轮（保存期字段级差异重算）：保存前记录提交值、请求期间实时输入与触及字段；PATCH 成功后以返回行值为新基准，仅按请求期间触及字段重算草稿，未触及的已提交字段不再残留；保存期间把备注改回提交前原值会保留为相对新基准的草稿，保存备注期间交叉编辑摘要不会在他人更新备注后被旧提交值覆盖，二次保存只提交期间编辑的字段。复核九轮（同行并发保存）：`matrixSaves` 同时作为行级保存互斥，矩阵渲染依据 `matrixSaves.has(saveKey)` 禁用对应行保存按钮并用 `syncMatrixSaveButtons` 同步状态，保存入口拒绝重复请求，刷新或旧按钮事件也不会在挂起期间发起第二个 PATCH；保存期间仍可继续编辑并在首个请求完成后提交后续差异。

## 1. 能力与落点

| 能力 | 落点 | 说明 |
|---|---|---|
| 阶段闸门 | `services/stage_gates.py` | check 受高风险未闭环拦截 |
| 评分对齐目录／章节 | `bid_outline`／`bid_sections` | 目录自动 outline；正文就地保存 |
| 响应矩阵（B13） | `response_matrix`／`requirement_responses` | 可提示可用／过期企业资产 |
| 企业资产（B09） | `enterprise_assets`／`repositories/asset_parsing.py`／`services/asset_parsing.py` | 过期不可用于生成；附件版本可异步解析、抽取 9 类字段并人工确认；确认字段同步主数据并生成证据块 |
| 企业资产附件解析 | `services/asset_parse_jobs.py` | `kind=asset_parse`；复用 `parse_version`／`ParsedDocument`；结果写 `enterprise_asset_parses`，字段写 `enterprise_asset_fields`；阶段 `asset_verifying/asset_parsing/asset_normalizing/asset_extracting/asset_saving` |
| 证据检索（B10） | `evidence_search`／`index_versions` | 项目内关键词；Recall@K；企业资产按附件版本切块，已确认字段单独成块，过期／停用不可检索 |
| 证据成章（B12） | `evidence_section` | `collect_evidence`／`compose_section_body`／`generate_from_evidence` 分层；规则拼装或可选模型改写；可用资产附带最多 3 条附件证据引用（正文显示前 2 条）；无依据标【待补充】；直接关联与检索回退均过滤 `rejected`／评分 `conflict` 并按包组隔离评分证据 |
| 章节版本（B11） | `bid_section_versions`／`repositories/bids.py`／`services/bid_sections.py` | 每次标题或正文实际变化写入不可变快照；列表／详情／恢复；恢复生成新版本并沿用批准失效逻辑 |
| 章节批量生成 | `services/section_jobs.py` | `kind=section_generation`；排队时确定 targets／skipped；逐章进度、单章失败隔离、结果汇总 |
| 审查审批（B15） | `compliance_*`／`audit_logs` | 高风险必填备注；任务批准。标题或正文变化、发现状态变更后，该标书版本的批准失效，check 需重新通过；`compliance-v4` 含跨章节一致性检查（仅跨章冲突触发、金额/期限归一化、姓名边界识别） |
| 评分表结构化解析 | `services/scoring_table.py`／`services/scoring_requirements.py` | 从解析表块确定性抽评分项（title／criteria／score／dimension／group／tiers／proofs）；多包分组；跨页 `pending_row` 合并与页碎片续行拼接；无打分列按“名称（N分）”子项拆分；规范化 `field_key` 要求项并同步进目录/矩阵/成章；目录持久化 `field_key_mapping`／`requirement_mapping`；预览只读，旧候选与关联响应草稿保护为 `conflict` 待核对；直接重新抽取复用同一合并规则 |
| 投标分析三视图 | `services/bid_analysis.py`／`api/routes/analysis.py` | 只读组合、无新表：`scoring-analysis`（评分表为主源、稳定评分行 id、分组小计/完整性 warnings/未匹配旧评分项/驳回记录、人工确认分值优先并保留原表分值）、`risk-checklist`（qualification+rejection 条款 + 资产匹配）、`material-gaps`（按独立 id 去重、透传评分警告并排除驳回项） |
| 导出模板（B14） | `export_templates`／`docx_export`／`pdf_convert` | full／technical／commercial／dark_technical；页码／目录／附录；可选 LibreOffice PDF；始终导出当前已保存正文 |
| 统一后台任务 | `repositories/jobs.py`／`refine_jobs.py`／`export_jobs.py`／`section_jobs.py`／`asset_parse_jobs.py` | `kind=parse/requirement_refine/export/section_generation/asset_parse`；精抽、导出、章节批量生成与附件解析返回 202；非解析结果存成功任务事件；导出排队前与执行前均校验闸门 |
| 运维演练（B16） | `scripts/drill_*`、`docs/operations/drills.md` | 备份哈希／健康延迟探测，非生产 RTO 签字 |
| MinerU 状态 | `/v1/integrations/mineru` | 只读／探活 |

## 2. 本轮后置

- B08 真实生产数据切流、容量验收与业务签字（运行与迁移工具已落地）
- 外置向量数据库与生产级混合检索、独立 PDF Worker、自定义 `.dotx`
- 黄金样本人工视觉签字；前端进一步模块化（不等于必须更换框架）

## 3. 工作台流程

1. 解析 → 抽取／确认要求 → 企业资产（可上传附件并提交解析，人工确认结构化字段）
2. 生成目录 → 编辑或「证据约束生成」章节 → 重建响应矩阵
3. （可选）重建索引／检索评测
4. 审查 → 批准 → 通过 check
5. 选择导出模板 → 提交 202 导出任务 → 在任务中心跟踪进度 → 完成后从导出记录下载 DOCX／可选 PDF

## 4. 检索与成章 API

```http
POST /api/v1/projects/{id}/indexes/rebuild
POST /api/v1/projects/{id}/search
{"query":"质量管理体系认证","limit":10}
POST /api/v1/projects/{id}/retrieval-eval
{"k":10,"cases":[{"query":"...","relevant_ids":["req:..."]}]}
POST /api/v1/bid-sections/{id}/generate-from-evidence
{"overwrite":true,"mark_generate_gate":true,"use_llm":false}
GET  /api/v1/bid-sections/{id}/versions
GET  /api/v1/bid-section-versions/{version_id}
POST /api/v1/bid-sections/{id}/restore-version/{version_id}
POST /api/v1/bid-versions/{id}/section-generation-jobs
Idempotency-Key: <request key>
{"section_ids":[],"scope":"empty_or_mapped","overwrite":false,"use_llm":false,"mark_generate_gate":true}
POST /api/v1/projects/{project_id}/assets/{asset_id}/parse-jobs
Idempotency-Key: <request key>
{"version_id":"eav_...","parse_method":"auto"}
GET  /api/v1/enterprise-asset-versions/{version_id}/fields
PATCH /api/v1/enterprise-asset-fields/{field_id}
{"value":"...","status":"confirmed"}
```

## 5. 精抽、导出、章节与资产解析任务协议

- `POST /v1/document-versions/{id}/requirements/extract` 在 `use_llm=true` 时返回数据库任务的 `queued/running` 状态；同一文档版本的活动精抽会复用，不再创建私有线程或本机 JSON 状态文件。
- `POST /v1/projects/{id}/export-jobs` 成功排队返回 202 与 `{job}`。请求可携带 `document_version_id` 和 `request_id`，服务会校验标书、文档版本与项目归属。
- 导出在排队前同步校验闸门，失败仍直接返回 400；Worker 执行前再次校验，防止排队期间正文或审批变化绕过检查。
- `POST /v1/bid-versions/{id}/section-generation-jobs` 返回 202 与 `{job}`，必须携带 `Idempotency-Key`。排队时把 `targets` 与 `skipped` 固化进任务选项：`targets` 每项包含 `overwrite`、计划时章节版本号 `planned_version`、`human_finalized_at_plan`、计划时已存在的人工终态响应行 id 列表 `allowed_human_finalized_ids` 及响应快照 `allowed_human_finalized_snapshots`（`id`／`response_status`／`updated_at`），以及章节全部关联响应行（不限状态）的完整快照 `planned_response_snapshots`；默认 `scope=empty_or_mapped` 只生成空章节或仅占位章节，跳过已有实质正文（`has_body`）与人工 `responded/waived` 关联章节（`human_finalized`）；只有显式 `overwrite=true`（通常配合 `scope=all`）才允许覆盖。`use_llm=true` 在排队前检查 `LLM_API_KEY`。同一标书版本存在其他活动生成任务时返回 409；相同幂等键先按项目＋幂等键查询已有任务并核对 `options.request` 原始参数，返回原任务（任务完成后重放仍返回原任务），同键不同参数返回 409；新任务的 `request_hash` 使用稳定请求参数而非随状态变化的 targets。
- 章节生成由 Worker 逐章执行，进度阶段为 `section_generating`（事件带逐章 message），每章仍走现有租约／心跳／硬超时／协作取消状态机。单章异常被隔离并记入结果 `failed`；结果包含 `generated`、`skipped`、`failed` 与 `summary`。每章执行前重新检查人工 `responded/waived`：`overwrite=true` 新任务要求当前章节全部关联响应行完整快照与计划 `planned_response_snapshots` 一致，退出终态、记录更新、解除关联、删除或新增关联行都会跳过（`human_finalized`）；上一版本已入队任务继续按终态快照 `allowed_human_finalized_snapshots` 核对，更旧任务缺少快照字段时按原 id 列表兼容；非覆盖任务仍只拦截当前人工终态行。最终写入事务内通过 `protect_human_finalized` 并结合完整快照／终态快照再次核对拦截；成章前以计划时 `planned_version` 作为基线版本（旧任务缺少该字段时在执行开始时通过单条 SQL 的 `get_section_state` 同时读取正文与版本号），写入事务内用 `expected_version` 乐观锁校验，排队或生成期间被人工修改则抛 `SectionVersionConflict` 并记为跳过（`section_changed`）；单章 `generate-from-evidence` 接口遇版本冲突返回 409。部分失败的任务仍可为 `succeeded`，后续批次会自动只挑仍未写的空章节；`overwrite=true` 的批次重跑会重新覆盖目标章节。
- `GET /v1/jobs/{id}/result` 对解析任务读取 `parsed_documents`，对精抽／导出／章节生成／资产附件解析任务读取成功事件中的小型结果；下载仍走原有鉴权导出记录接口。
- 章节版本：`update_section` 在标题或正文实际变化时于同一事务追加 `bid_section_versions`（`change_source=manual/rule_generate/llm_generate/restore/seed_placeholder/migration_backfill`），相同内容重复保存不产生版本。恢复历史版本通过现有保存链写入新版本，不物理回滚；同样会撤回该标书版本的审查批准并重新打开 check。现有 v9 有正文的章节在升级 SQLite platform v10／Alembic `b08_0002` 时补一条 `version=1` 的 `migration_backfill` 快照；DOCX 导出始终读取 `bid_sections` 当前正文，不读历史快照或任务中间态。
- 企业资产附件解析：`POST /v1/projects/{project_id}/assets/{asset_id}/parse-jobs` 必须携带 `Idempotency-Key`，返回 202 与 `{job}`；body 可选 `version_id`（缺省取最新附件版本）与 `parse_method`（默认 `auto`，校验 `ParseOptions`）。资产须先关联当前项目，否则 404；无附件版本 400；同一资产版本有活动解析任务时以新幂等键提交返回 409；相同幂等键重放返回同一任务。`jobs` 表 `document_version_id` 可为空并新增 `asset_version_id`，SQLite platform v11／Alembic `b08_0003` 迁移重建 SQLite jobs 表时保留全部旧行；平台 v12／`b08_0004` 为 `enterprise_assets` 追加审核、启停、有效期三列并按旧状态同步回填 `status` 兼容投影（原 `active` 但已过期或日期非法者迁移即为 `expired`），已升级库通过 SQLite 启动投影修复与资产刷新时的组织级幂等条件更新纠正遗留错位行。
- Worker 执行 `asset_parse`：校验原件 SHA-256 后复用 `parse_version`，将解析进度映射为 `asset_verifying/asset_parsing/asset_normalizing/asset_extracting/asset_saving`；规则抽取 9 类字段（证书编号、颁发机构、发证日期、有效期至、持证主体、人员姓名、合同金额、合同相对方、合同/服务期限），日期规范化为 `YYYY-MM-DD`，每个字段保存 `source_refs`（原文摘录、页码、章节路径、块 ID）；PDF 块文本中的 `<!-- page:N -->` 页码标记用于定位真实物理页码（DOCX 通常无页码；MinerU 结果包读取 `content_list` 的 `page_idx` 注入页码标记，按页内连续文本块联合匹配，多块页至少连续命中两块、单块页须唯一定位，歧义或低置信度页不注入数字标记并插入 `<!-- page:unknown -->` 边界，非首页若从第 2 个及之后文本块才开始命中，则在上一页游标与锚点之间的未匹配前序内容同样按未知页边界处理；下游字段抽取、证据切块与章节 `page_start/page_end` 遇到该边界重置为未知，不继承上一页）。解析结果写入 `enterprise_asset_parses`（每版本一条，重解析 upsert，仅刷新待确认字段，不覆盖已确认／已忽略人工值），字段写入 `enterprise_asset_fields`。
- `GET /v1/enterprise-asset-versions/{version_id}/fields` 返回版本、解析信息与字段列表；`PATCH /v1/enterprise-asset-fields/{field_id}` 接受 `{value?, status?}`（`suggested/confirmed/rejected`），需项目写权限；确认时同步资产主数据（证书编号／颁发机构／签发日／到期日，持证主体或姓名写 `subject_name`，金额／相对方／期限写入 `metadata.confirmed_fields`）并同步有效期维度（按到期日与人工标记重算 `validity_status`；审核／启停维度保持不变），同时写审计 `asset.field_confirmed`／`asset.field_updated`。资产创建／更新及确认 `issued_on`／`expires_on` 严格校验 `YYYY-MM-DD` 真实日历日期（非法返回 400）；`expired` 仅在存在合法且未过期日期时才可恢复 `active`，缺失或不可解析到期日保持 `validity_status=expired` 且 `usable=false`、`expired=true`（兼容历史脏数据）；更新时若数据库原状态为已过期（含原到期日非法／已过期），目标状态为 `active` 时必须提供合法且未过期的日期，且原到期日非空时禁止通过 `clear_expires_on=true` 或 `expires_on=""` 清空到期日（无论目标状态，避免先停用清空再启用绕过校验）；普通未过期资产可正常清空到期日并保持 active。状态维度联动规则：普通字段编辑／重复相同到期日／停用／草稿／待审核保持审核、启停、有效期各自原值；标记 `status=expired` 无论创建还是更新都只将 `validity_status` 置为 `expired`，保留原有 `review_status` 与 `enabled`（创建时无历史维度则初始化为已审核、已启用）；修改到期日保留审核／启停按新日期重算有效期；`status=active` 为显式审核通过／启用动作（按业务规则启用，仍要求合法未过期日期）；`usable` 统一为 `review_status=approved` 且 `enabled` 且 `validity_status=valid` 且到期日合法未过期。原始状态为 `expired` 且原到期日为空时，未提供合法且未过期日期前不能恢复 `active`（其他字段、标记过期与停用可编辑；停用保留 `validity_status=expired`，再次启用仍被拦截），携带合法未来日期后可恢复或先停用再启用。
- 检索与成章：资产最新版本有解析结果时，`evidence_search` 使用解析文本按约 800 字切块（保留 `asset_version_id`／版本／`source_kind`／页码／摘录），已确认字段另生成 `confirmed_field` 块；未解析时回退元数据块。过期／停用资产块标记 `usable=false`，检索与成章均过滤。`evidence_section.collect_evidence` 通过 `_attach_asset_quotes` 最多取 24 条检索命中，为可用资产附加最多 3 条附件证据引用（`asset_quote_count` 计入 `evidence_summary`）；`_compose_markdown` 输出 `附件 v{n}` 与最多 2 条 `附件证据（p.x）：...`，并在规则／模型成章汇合处用证据语料调用 `scrub_unsupported_facts`，保留原文中已有证书编号等事实、只清洗语料外赋值。按章读取响应行时过滤 `rejected` 与评分 `conflict`（历史行保留在矩阵中但不进入生成）；包专属评分章节只接受同 `group` 评分项，检索回退同样按包组隔离并排除无包组旧评分项；评分要求摘录按统一 `parse_score_value`／`format_score` 展示生效分值。

## 5.1 投标分析三视图 API（2026-12-17）

只读组合视图，不新增数据库表或迁移；需项目读权限。

```http
GET /v1/bid-versions/{id}/scoring-analysis
GET /v1/bid-versions/{id}/risk-checklist
GET /v1/bid-versions/{id}/material-gaps
```

- `scoring-analysis`：有评分表时 `summary.source='parsed_table'`，项 `id` 为 `scoring:{field_key}`（未匹配要求时）或对应 requirement id；无评分表时回退 `requirements`。每项含 `title`、`criteria_raw`、`max_score`、`original_max_score`、`original_score_text`、`score_source`（`parsed_table`／`human_confirmed`／`requirement`）、`human_adjusted`、`dimension`、`group`、`tiers`、`proof_requirements`、`matched_requirement_item_id`、`section_id/title`、`gap_status`（`missing_material`／`unlinked`／`section_empty`／`no_evidence`／`drafted`）、`review_status`、`page`。`summary` 附 `requirement_scoring_items`、`table_scoring_items`、`rejected_items`、`group_count`；顶层附 `unmatched_requirement_scoring` 与 `rejected_requirement_scoring`。
- `risk-checklist`：汇总 `qualification` 与 `rejection` 要求，按企业资产匹配情况给出 `matched`／`expired`／`pending`；`summary` 含 `by_category`、`by_status`、`open_items`、`matched_items`。
- `material-gaps`：按 `priority`（high／medium）、`category`、`status` 聚合缺口；评分缺口优先取评分表项；`asset_gap_count` 为过期／缺失资产提示数。
- 上下文加载：`_load_context` 通过 `jobs.latest_version_job(version_id, user, kind='parse')` 与 `jobs.get_result` 读取最新解析 `blocks`，异常时降级为空列表（分析仍基于要求与章节运行）。
- 前端：`frontend/web/workspace.{html,css,js}` 的「投标分析」视图，摘要显示来源、评分表张数、总项数／可识别分值／已映射／已起草／待处理，项内附 `group`、`dimension` 标签。

## 6. 验证

见 [verification](../verification.md) 与 `tests/test_retrieval_and_evidence.py`、`tests/test_export_templates.py`、`tests/test_bid_pipeline.py`、`tests/test_section_history_and_jobs.py`、`tests/test_asset_parsing.py`、`tests/test_scoring_table.py`、`tests/test_scoring_requirements.py`、`tests/test_bid_analysis.py`、`tests/test_cross_section_check.py`、`tests/test_eval_scoring.py`。真实三样例基线与分层评测见 [2026-12-17 基线报告](../evaluation/2026-12-17-baseline.md)（复核修复轮结果见 §9）。
