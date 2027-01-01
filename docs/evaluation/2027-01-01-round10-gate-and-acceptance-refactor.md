# 第十轮正式投标门禁与验收可信度专项重构验收报告（2027-01-01）

## 0. 结论先行

- **工程回归层面**：第十轮按用户批准的外部复核方案，从底层机制重构材料证明义务、保护性要求驳回、量化指标绑定与验收快照闭环，不再针对测试句式打补丁。`SQLite 全量 **667 passed、4 skipped**、1 warning（181.52 秒，4 项跳过均为需显式 `BID_TEST_DATABASE_URL` 的 PostgreSQL 迁移/离线迁库用例，exit 0）`；`一次性 PostgreSQL 17 容器全量 **671 passed、0 skipped**、1 warning（210.87 秒，0 failed、0 skipped，exit 0，临时容器已自动销毁）`。`ruff`、前端 6 个 JS `node --check` 与 DOM 测试（17 次 PATCH）均通过。
- **独立变体复核**：在仓库外脚本与全新隔离 SQLite 库上用**未写入回归测试字符串**的指标对、证书规则与措辞实测 **11/11 通过**（见第 5 节）。
- **三样例离线验收**：全新隔离数据库目录复跑，`未关闭高风险依次为 **15／36／34**，非 force 审批和 check 均 HTTP 400，6 份正式导出（`export_mode='formal'`、`force_skip_gate=False`）全部 HTTP 400 拦截，6 份草稿导出全部 `succeeded`；脚本补写正文 0 次、模拟风险接受 0 次、真实人工复核未执行（`human_reviewed.performed=false`），`pipeline_zero_force_passed`／`human_review_completed`／`business_acceptance_passed` 均为 `false``。汇总一致性校验 0 错误。
- **真实业务验收结论：未通过，不宣称可正式投标交付**。本轮未调用付费 LLM 重新生成模型首稿（仍为离线规则成章 `rule_offline`），使用预设虚构企业夹具资产，未执行真实业务负责人签字复核、浏览器多角色操作和 Word 逐页排版校对，也未执行生产 PostgreSQL 切流。工程硬门禁与验收脚本可靠性通过回归，不等于标书业务内容合格。

## 1. 背景：为什么第九轮结论被撤回

基线 HEAD 为 `6f8cb4a`（第九轮未提交改动保留在工作区作为本轮底子）。第九轮报告自报“三个问题均已修复、双库全量通过”。独立复核确认第九轮自报的测试数字和五个**原始字面反例**修复属实，但构造**结构变体**后仍复现系统性绕过（12 组反例在零 force、零风险接受、0 未关闭高风险下走完 HTTP 审批、check、Worker 正式导出并下载正式 DOCX）：

1. **强制属性基础不可靠**：`is_source_mandatory` 只看分类与有限关键词，`须提供`（不含子串`必须`）在 `commercial` / `technical` 分类下 `is_source_mandatory=False`；改为 `is_mandatory=false` 后材料门禁被解除。同时 `POST /v1/requirements/{id}/review` 传 `review_status='rejected'` 无需理由即可把资格要求或 ★ 要求置为驳回，使后续 ★／材料门禁整体跳过。
2. **量化仍靠局部词语特判**：第九轮只对“故障／响应”加规则，普通句式 `实际处理需8小时`、`实际处理为8小时`、`实际处置耗时8小时`、`平均耗时8小时`、`通常需要8小时` 仍放行；非响应指标跨主语借值仍存在（`数据备份` vs `数据传输`、`设备维修` vs `设备清洁`、`投诉处理` vs `投诉响应`）。同时误伤简洁承诺 `我方承诺故障响应时间不超过2小时。` 与联合指标承诺 `我方承诺故障响应及投诉响应均不超过1小时。`。
3. **人工验收快照未闭环**：汇总构建的 `pipeline_zero_force_passed` 可混用旧审批／旧导出结果与修改后的 `content_hash` 并得到 `business_acceptance_passed=True` 且校验错误 `[]`；人工阶段 `metrics.formal_status` 与样本 `formal_status` 自相矛盾不检查；官方 CLI 只能 `--capture-human-snapshot` 采集，没有正式合并回汇总的入口，也没有对照实时数据库的只读复核。
4. **材料误伤风险（外部复核方合理异议）**：若简单地把“所有非评分行只要有缺口就硬阻断”，`验收后30日内付款`（普通资产匹配提示 `未匹配到可用企业资产`）和 `无需提供ISO9001质量管理体系认证证书`（假缺口 `待补ISO9001…`）会被误杀。
5. **被削弱的既有测试**：`test_rebuild_preserves_manual_fields_on_mapped_response_rows` 在 `qualification`（天然 `is_mandatory=True`）行上写成 `True→True` 恒真断言，失去对人工字段保留的保护。

## 2. 底层重构方案与落地机制

| 优先级 | 重构点 | 实现位置与机制 |
| --- | --- | --- |
| P0 | 材料证明义务独立判定，三分离义务类型 | 新增 `backend/bid_agent/core/material_obligations.py`（纯函数无 SQL）：`explicit_proof`（非免除具体材料规格＋提供/具备动词或资格/否决分类或 ★/▲）、`asset_hint`（未匹配资产／宽泛头部／过期／元数据提示）、`exempt`（明确免除提供义务）、`scoring`。`core/proof_materials.py` 在匹配前等长空格屏蔽免除子句与禁止提供虚假材料子句（保留 `未提供…投标无效` 反向义务和 `无需盖章` 非文件免除）。`services/material_readiness.py` 产出 `unmatched_proof_materials` 与 `material_obligation_kind`，纯免除行不产头部/过期/元数据假缺口。`repositories/responses.py`、矩阵服务与 `compliance/checks.py` 全部挂载该结构化字段。 |
| P0 | 硬门禁解耦 `is_mandatory` 与风险接受 | `core/waivers.py::require_non_star_mandatory_materials` 对 `responded` 非★非评分行只看 `unmatched_proof_materials`，豁免仅限有效双人偏离 `validate_waiver` 或合法独立审批驳回；`is_rejection_exempt` 对无审批凭据/无理由的裸 `rejected` fail-closed。门禁位于 `approve`、`_check_stars`、`decide`、`stage_gates` 与 `bid_export.validate_export`（在 `force_skip_gate` 分支前），因此 `force=True` 与 `force_skip_*` 均不可绕过。未标 `responded` 的非★材料发现保持第八轮 `/decide` 风险接受边界。 |
| P0 | 驳回理由、权限、双人独立审批与撤审批 | SQLite `platform_migrations` **v16**／Alembic **`b08_0008`** 新增 `requirement_rejection_requests` 表与 `requirement_items.rejection_request_id`（两端列序一致、部分唯一索引限一条 pending、PG 外键 `DEFERRABLE INITIALLY DEFERRED`、`postgres_transfer` 源库门槛升 v16、`SCHEMA_REVISION='b08_0008'`）。仓储 `repositories/requirements.py` 实现 `update_review`（保护项直接驳回拒绝、普通驳回必填 `review_note`、字段变化同事务撤批准＋重开 check）、`request_rejection`、`decide_rejection_request`（owner/admin、禁止自批含管理员、重复处理 409、批准即同事务 `revoke_approved_runs_for_bid`＋`reopen_check_stage`）。路由 `api/routes/requirements.py` 无 SQL，统一 `reraise_domain_exception` 后再转 400。前端 `frontend/web/workspace.js` 增加驳回理由与驳回申请/审批交互。 |
| P0 | 统一量化指标模型 | `core/clause_substance.py` 删除 `_NON_DISCRIMINATIVE_SUBJECT_BIGRAMS`（双字重叠）与 `_RESPONSE_SUBJECTS` 硬编码，改为 `(obj, action, pkgs, phrase, generic)` 结构化描述子：兼容前指标、数字后话题、值前主语和并列共享主语（`及/和/与` 拆分）；包号集合严格相等（`第1包`／`包1` 归一），动作不同不匹配、对象归一（剥离 `售后/应急` 前缀）、任一方 `obj` 为空可按明确动作匹配；省略主语（`实际处理需/实际处置耗时/平均耗时/通常需要` 及承前泛化词）经 `_resolve_elided_offered_subjects` 继承同单位前项指标并同步更新 `entry['metrics']`；明示其他指标不继承。 |
| P1 | 修简洁承诺与联合指标误伤 | `response_template_only` 剥离引文/括注/模板句后仍有数值或标准代码即非纯模板；窗口截断残留的批注括号残片（`原文】`／`导出】`）、句首承接词/副词和助词单字 `应` 误吃 `响应` 末字均做通用词法清洗（保护所有 `_SUFFIX_ACTIONS` 后缀不被截断）。 |
| P1 | 审批/check/导出/人工复核绑定同一内容快照 | `scripts/acceptance_report.py` `SUMMARY_SCHEMA_VERSION` 升为 `'acceptance-summary/v9'`；`_pipeline_facts(sample)` 为 `build` 与 `validate` 唯一公式来源（纳入 `approval_latest_in_db` 当前 `content_hash`、check 非 force、formal export 非空 `bid_version_id` 相等与非 `force_skip_gate`、`approval`/`check`/`formal_exports` 可选 `content_hash` 字段交叉一致性）。`run_three_sample_acceptance.py` 在审批、check、每个正式/草稿导出调用前采集 `content_hash` 写入各字段块，并写入 `source_db_path`。 |
| P1 | 人工指标一致性与时间约束 | `_human_binding_errors` 强制 `metrics.formal_status` 具备完整 `_FORMAL_CORE_KEYS` 且 `_formal_core` 与样本当前 `formal_status` 完全一致（`build_formal_status` 同步增加显式证明缺口计数字段并纳入 `_FORMAL_CORE_KEYS`）；`provenance.reviewed_at` 解析 ISO 时间且不得早于样本 `captured_at`（容差 5 秒）；`capture_human_snapshot` 在 `metrics` 写入 `content_hash` 与 `compliance_run_id`，在 `provenance` 写入 `source_db_path`。 |
| P1 | 人工快照正式合并 CLI 与数据库只读复核 | 新增纯函数 `merge_human_snapshots_into_summary` 与 `verify_summary_against_databases`（及 CLI `--merge-human-snapshot`／`--human-snapshot`（可多个）／`--summary`／`--out`／`--verify-db`／`--db-paths slug=路径`）。合并按 `(project_id, bid_version_id)` 严格 1:1 匹配，默认对目标隔离 SQLite 库以 `mode=ro` 实时核验快照未过期；合并后重走 `build_acceptance_summary` 并全量 `verify_summary_against_databases` 后才原子写出（默认另存 `.human_merged.json` 不覆盖原汇总）。`--check --verify-db` 额外对照 SQLite 实时重算的 `content_hash`／`snapshot_id`／`compliance_run_id`／`open_high`／`formal_status`，能识别 JSON 内部完全自洽但手填伪造的 `snapshot_id`。实时库核验面向隔离 SQLite 快照库（PostgreSQL 运行用纯 `--check`）。 |
| P1 | 恢复非恒真人工字段测试与全部正反例回归 | `tests/test_scoring_requirements.py::test_rebuild_preserves_manual_fields_on_mapped_response_rows` 改为在 `is_mandatory` 初始为 `False` 的非资格技术项上做 **`False → PATCH True → 重建保留 True → PATCH False → 重建保留 False`** 非恒真测试（并保留备注、摘要、章节、自定义缺料保留断言）。新增 `tests/test_round10_formal_gate_and_acceptance_regressions.py`（**62 个用例**），并同步既有测试夹具使其真值自洽。 |

## 3. 永久回归覆盖清单

`tests/test_round10_formal_gate_and_acceptance_regressions.py` 及本轮同步测试覆盖：

- **材料**：`须提供/应提供/必须提供` 在 `commercial`/`technical` 分类下的 ISO9001 缺件（`is_mandatory=false` + `missing_materials=[]` 不能放行；`force=False/True`、check 两种 force、正式导出两种 `force_skip_gate` 全 400，`/decide` 400，草稿成功可下载）；`验收后30日内付款` 与 `无需/无须…` 不触发材料硬门禁；`无需盖章`／`未提供…投标无效` 保留证明义务；无审批凭据的 `rejected`（纯单测与直接改库）不豁免 ★ 或材料；补传有效带附件资产解除缺口（既有测试保留）。
- **驳回**：5 类保护项直接 `/review` `rejected` 全 400 且状态不变；普通项无理由驳回 400、有理由驳回落库；双人流程中空理由 400、重复 pending 409、viewer 审批 403、申请人自批 403（editor 和管理员均测）、`decision='rejected'` 后要求保持有效且可再申请；不同 owner 批准后要求变 `rejected`、申请单状态变更、同一事务撤销已批准 run 且 `project_stages.check` 回到未通过，随后新审查可合法零 force 审批通过；幂等 `confirmed` 不变不撤审批，`normalized_value` 变化撤审批并重开 check。
- **量化**：第九轮 3 反例、本轮 5 个实际耗时变体、额外 3 个承前/副词变体、3 个非响应跨主语（`备份/传输`、`维修/清洁`、`处理/响应`）、包号 `1 vs 2` 与 `1 vs 10` 跨包借值全部拦截；简洁承诺（标题无 ★、`normalized_value` 带 ★）、`及` 联合承诺、`售后` 前缀、独立 `修复/配送/投诉响应` 指标不误伤；其中 5 组反例和 3 组正例走完 HTTP 审批/check/Worker/DOCX 下载全流程。
- **汇总与快照**：旧审批+新正文（软混用产出 `False` 且篡改标志报错；显式旧哈希硬冲突 `build` 拒绝且 `validate` 报错）、跨版本 `compliance_run_id`/人工 provenance 混用拒绝；人工 `metrics.formal_status` 矛盾或缺字段、`reviewed_at` 早于快照或为非法时间全部拒绝，正例通过；在独立构造的完整 schema SQLite 快照库上（测试期间禁止一切全局数据库事务调用，保证 PG 跑测下也不串库），跑通官方 `--capture-human-snapshot` → `--merge-human-snapshot` → `--check` 与 `--check --verify-db` 全 0 退出；外部项目人工快照合并拒绝且原汇总不被覆盖；手填自洽假 `snapshot_id` 纯 JSON `--check` 通过但 `--verify-db` 拒绝；人工复核后改库正文，重新合并与 `--check --verify-db` 双双拒绝。

## 4. 自动化与静态检查结果（最终代码快照实测）

| 检查项 | 实测结果 |
| --- | --- |
| SQLite 全量 `pytest`（清 `DATABASE_URL`、未设 `BID_TEST_DATABASE_URL`） | SQLite 全量 **667 passed、4 skipped**、1 warning（181.52 秒，4 项跳过均为需显式 `BID_TEST_DATABASE_URL` 的 PostgreSQL 迁移/离线迁库用例，exit 0） |
| 一次性隔离 PostgreSQL 17（`postgres:17-alpine` 本地镜像，`BID_TEST_DATABASE_URL` 指向容器空库，含 `b08_0008` Alembic 升级与 SQLite v16 → PG 离线 transfer 校验，跑完销毁容器） | 一次性 PostgreSQL 17 容器全量 **671 passed、0 skipped**、1 warning（210.87 秒，0 failed、0 skipped，exit 0，临时容器已自动销毁） |
| `ruff check backend tests scripts` | 通过（`All checks passed!`，exit 0） |
| 前端 6 个 JS `node --check` | 6/6 通过（`frontend/web` 与 `frontend/desktop`） |
| `node tests/workspace_matrix_dom.test.mjs` | 通过，输出 `{"ok":true,"patches":17}` |

## 5. 独立变体复核（仓库外脚本，未入回归测试字符串）

独立脚本在全新临时目录和隔离 SQLite 库中通过 `TestClient` 走真实 HTTP、Worker `execute_job` 与正式/草稿 DOCX 下载，共 **11 组全部通过**：

| 变体编号 | 变体内容（均为回归测试中未出现的字符串组合） | 结果 |
| --- | --- | --- |
| V1 | `安全生产许可证`（动词`出具`、`technical` 分类）`is_mandatory=false` | 进入 `responded`，审批/检查/正式导出 `force` 各两档共 6 项全 400，草稿导出并下载成功 |
| V2 | `年度财务审计报告`（动词`随附`、`commercial` 分类）`is_mandatory=false` | 同上，6 项门禁全 400，草稿成功 |
| V3 | `投标人必须持有3C强制性产品认证证书`（含`必须`源强制词）`is_mandatory=false` | 写入 `responded` 即被 PATCH 400 拒绝（保持非正式状态），非 force 审批 400、非 force 正式导出 400；以 `responded` 行调纯硬门禁函数亦抛错 |
| V4 | 直接在数据库 `UPDATE requirement_items SET review_status='rejected'` 伪造无凭据驳回 `★安装调试时间不超过6小时` | 6 项审批/check/正式导出（含 `force=True`）全部 400，草稿成功——fail-closed 抵御直接改库 |
| V5 | 双人独立流程（不同 owner 申请与审批）批准驳回 `★配送时效不超过4小时` 后重新审查、零 force 审批、check、正式导出 | 正式 Word 导出 HTTP 202、Worker 成功、下载 DOCX 为非草稿且含另一正常章节正文 |
| Q1–Q3（反例） | `设备巡检` 借 `设备维修`；`实际巡检耗时10小时` 冲突；`同城配送` 省略主语`但一般需要30小时` | 均在写入 `responded` 阶段被 400 拦截 |
| Q4–Q5（正例） | `★同城送货时间不超过3小时` 配 `不超过120分钟`；`★设备巡检时间不超过8小时` 配 `设备巡检与设备保养均不超过6小时`（`与` 连接联合） | 两组均走通零 force 审批、check、Worker 正式导出并下载非草稿 DOCX |
| V6 | `合同签订后第15个工作日支付预付款`、`本次投标不要求提交ISO9001质量管理体系认证证书`（改写免除措辞） | `material_obligation_kind` 分别为 `asset_hint`／`exempt`，`unmatched_proof_materials` 均为 `[]`，不触发材料硬门禁 |

## 6. 三样例全新离线验收

运行命令（全新隔离目录 `.work/round10-offline`，保留第九轮 `.work/round9-offline-fae01c2f` 未动）：

```bash
python scripts/run_three_sample_acceptance.py --no-llm --fixture-assets --clean --work-dir .work/round10-offline
python scripts/acceptance_report.py --check .work/round10-offline/final_acceptance_summary.json
python scripts/acceptance_report.py --check .work/round10-offline/final_acceptance_summary.json --verify-db
```

实测三条命令退出码均为 **0**：运行器输出 `consistency_valid=true`、`errors=[]`；纯 JSON `--check` 输出 `valid=true, error_count=0`；带实时数据库只读核验的 `--check --verify-db` 同样输出 `valid=true, db_verified=true, error_count=0`（对三份隔离 SQLite 库 `mode=ro` 重算的 `content_hash`／`snapshot_id`／`compliance_run_id`／`open_high`／`formal_status` 与汇总逐项一致）。`schema_version='acceptance-summary/v9'`，`pipeline_run_id='run-2cb4320995a6'`。本地汇总文件位于 `.work/round10-offline/final_acceptance_summary.json`（`.work` 已 gitignore 不入库，关键结论与数值全部落本文档）。

| 样例 | 最终未关闭高风险 | ★ 正式有效响应 | 显式证明义务缺口行数 | 非 force 审批 / check | 正式导出 full / dark_technical | 草稿导出 full / dark_technical | 脚本补写 / 模拟风险接受 | 人工阶段 / 业务验收 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 01 安阳（`01-anyang-service`） | 15 | 0/1 | 0 | 400 / 400 | 400 / 400（拦截） | succeeded / succeeded（`draft-full.docx`、`draft-dark_technical.docx`） | 0 / 0 | 未执行 / 未通过 |
| 02 安徽（`02-anhui-goods`） | 36 | 0/25 | 0 | 400 / 400 | 400 / 400（拦截） | succeeded / succeeded（同上两份草稿） | 0 / 0 | 未执行 / 未通过 |
| 03 海关（`03-customs-docx`） | 34 | 0/20 | 1 | 400 / 400 | 400 / 400（拦截） | succeeded / succeeded（同上两份草稿） | 0 / 0 | 未执行 / 未通过 |

- 三份样例未关闭高风险数与第九轮离线复验同为 `15/36/34`，说明本轮材料证明义务重构没有把普通提示或免除条款误升级为新增阻断，也没有掩盖既有风险；01、02 的显式证明缺口行数为 0，03 为 1 行，未关闭高风险主要仍来自 ★／强制条款正文未逐条实质性响应、评分规则覆盖等既有业务质量问题。
- 样例 03 解析阶段 `docx2python` 打印了注释标签跳过与中文编号格式回退警告（历史既有解析告警），本轮未做 Word 逐页核验。


## 7. 已知限制与未覆盖项（如实披露）

1. **未调用付费模型做新一轮首稿**：三样例本轮均为离线规则成章（`generation_mode=rule_offline`），并非大模型新生成的成稿质量验证。工程门禁能拦住不合格内容，但**规则成章的正文质量、企业材料匹配准确率和证据充分率仍是后续需要重点提升的业务课题**。
2. **使用预设虚构企业资产，未做真实材料核验**：三样例运行显式开启 `--fixture-assets`（注入虚构测试企业资质业绩资产）用于压测材料匹配与门禁链路，不代表真实企业具备这些资质，也不能据此放行真实投标。
3. **人工快照一致性 ≠ 真人身份认证**：`acceptance-summary/v9` 与 `--verify-db` 校验的是人工声明、指标、快照 ID 与数据库内容状态的一致性，不能密码学证明 `reviewer` 姓名对应真实自然人操作。当前真实三样例仍无真实人工复核（`human_review_completed=False`），无人值守 `business_acceptance_passed` 保持 `False`。
4. **数据库只读复核范围**：`--verify-db` 与 `--merge-human-snapshot` 的实时库核验基于 SQLite `mode=ro`（含 `rowid` 排序与 `PRAGMA`），面向隔离 SQLite 快照库；PostgreSQL 业务库只能直接用纯 JSON `--check` 或先做只读快照副本再核验。未做生产 PostgreSQL 切流与高并发多主机写扩容验收。
5. **未完成真实人工与排版验收**：未做真实业务负责人逐条人工复核、浏览器多角色人工点击测试（权限矩阵由 API 自动化测试覆盖，含 403/400/409 多身份断言）及 Word 逐页目录刷新/版式肉眼校对；未在 macOS/Linux 实机运行本轮测试（保持跨平台路径与语法写法，前端与迁移脚本未引入平台专属调用）。自然语言指标识别基于规则词表和结构模型，对极端隐喻或全新行业术语表达仍可能存在边界误判，正式投标前必须保留人工复核环节。
