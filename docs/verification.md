# 0.3.0 验证记录

## 2027-01-01 17:16 第十轮正式投标门禁与验收可信度专项重构

完整证据、反例正例对照与机制说明见 [第十轮专项重构验收报告](evaluation/2027-01-01-round10-gate-and-acceptance-refactor.md)。本轮在第九轮未提交代码（基线 HEAD `6f8cb4a`）之上做底层机制重构，SQLite schema 升至 **platform v16**，PostgreSQL Alembic 升至 **`b08_0008`**（新增 `requirement_rejection_requests` 表与 `requirement_items.rejection_request_id`）。

- **双库全量 pytest（最终代码快照实测）**：
  - SQLite（显式清空 `DATABASE_URL`、未设 `BID_TEST_DATABASE_URL`、`LLM_API_KEY`／`MINERU_API_TOKEN` 关闭，`--basetemp` 指向 `.work` 子目录）：`python -m pytest -q --tb=short` 结果为 **667 passed, 4 skipped, 1 warning in 181.52s**（exit 0；4 项 skipped 均为 PostgreSQL 迁移／离线迁库专属用例；1 warning 为既有 Starlette/httpx 弃用警告）。
  - 一次性隔离 PostgreSQL 17（本地镜像 `postgres:17-alpine` ID `a77aa70e6414` 启动独立容器，超级用户 `bidtest_admin` 具备 `CREATEDB`／`CREATEROLE`，`BID_TEST_DATABASE_URL` 指向该容器空库，`finally` 中强制 `docker rm -f` 清理，未触碰宿主机既有容器）：**671 passed, 1 warning in 210.87s**（**0 failed、0 skipped**，exit 0；包含 SQLite 跳过的 4 项 PG 迁移与 v16 → PG 离线 transfer 校验、Alembic 链 `b08_0007 → b08_0008` 断言以及全部 62 项新增第十轮测试）。
- **静态与前端**：`ruff check backend tests scripts` 输出 `All checks passed!`（exit 0）；`frontend/web` 与 `frontend/desktop` 共 6 个 `.js` 文件逐个 `node --check` 全部通过；`node tests/workspace_matrix_dom.test.mjs` 输出 `{"ok":true,"patches":17}`（exit 0）；`git diff --check` 退出码 0；变更与新增 Markdown 相对链接检查 **176 个 0 失效**。
- **新增与恢复的永久回归**：新增 `tests/test_round10_formal_gate_and_acceptance_regressions.py`（62 项，覆盖材料证明义务正反边界、保护项与普通驳回理由/权限/双人独立审批/自批 403/撤审批重开 check/裸 `rejected` 不豁免、量化全部正反例单元与端到端正式 DOCX、汇总跨版本混用与人工指标/时间一致性、独立 SQLite 快照库上的合并 CLI 与 `--verify-db`）。`test_scoring_requirements.py` 中 `test_rebuild_preserves_manual_fields_on_mapped_response_rows` 从 `True→True` 恒真断言恢复为在非资格行上做 `False→True→False` 双向重建保留断言。
- **三样例全新隔离库离线验收**（`--no-llm --fixture-assets --clean --work-dir .work/round10-offline`，未调付费 LLM，虚构测试夹具资产）：退出码 0。三份样例最终未关闭高风险依次 **15 / 36 / 34**（★ 正式有效响应 0/1、0/25、0/20），非 force 审批均 400、check 均 400，完整标与暗标正式导出共 **6 次全部 HTTP 400 拦截**，草稿预览共 **6 份全部 `succeeded` 并下载成功**（`draft-full.docx`／`draft-dark_technical.docx`）。脚本补写正文 0 次、模拟风险接受 0 次、`human_reviewed.performed=false`，`pipeline_zero_force_passed`／`human_review_completed`／`business_acceptance_passed` 三个标志全为 `false`。汇总 `--check` 为 **0 错误**，`--check --verify-db`（对三份隔离 SQLite 库 `mode=ro` 实时重算核验）同样 **0 错误、`db_verified=true`**。
- **独立变体复核**：仓库外脚本在全新临时目录与隔离 SQLite 库上对**未写入回归测试字符串**的变体（安全生产许可证`出具`/technical、财务审计报告`随附`/commercial、3C 含`必须`标题降级、直接 SQL 伪造无凭据 `rejected`、双人批准驳回 ★ 后恢复正式 Word 导出、新指标对 `设备巡检vs维修`／省略主语`但一般需要30小时`／单位换算`120分钟`正例／`与`连接联合正例、付款条款与“不要求提交”改写免除措辞）实测 **11/11 通过**。
- **真实业务验收仍未通过（未覆盖项）**：未调用付费 LLM 重新生成三份模型首稿（本轮为离线规则成章 `rule_offline`），仍使用预设虚构夹具资产而非真实企业材料；未执行真实业务负责人人工签字复核、浏览器多角色人工点击、Word COM/逐页目录刷新与版式校对；未在 macOS/Linux 实机运行；未执行生产 PostgreSQL 切流。`--verify-db` 面向隔离 SQLite 快照库，PostgreSQL 库可用纯 JSON `--check`。自然语言规则仍需人工兜底复核。

> **对下方第九轮记录的勘误说明**：下方 `2027-01-01 15:50` 条目的测试数字、三样例数值及五个字面反例在当时代码上属实，但“三个问题均已修复”的完整性结论经外部与本地独立变体复核不成立；本轮已在保留第九轮未提交改动的基础上完成底层收口。历史记录保留不删改。

## 2027-01-01 15:50 第九轮复核修复

基线为 `6f8cb4a`。修复前的定向检查有 11 个失败、1 个通过，包含五个原始反例及人工快照字段拆分。回归沿用第八轮 HTTP、Worker 及汇总测试夹具。双库最终套件比第八轮净增 23 个用例。

| 反例 | 当前验证 |
| --- | --- |
| ISO9001 强制资格行缺件，同时 PATCH `is_mandatory=false`、`responded`、空缺件列表 | 降级 400。保持强制时缺件仍拦风险接受、审批、检查与正式导出，关联有效附件后缺口解除。历史 false 与来源标记另有单测。 |
| 投诉响应 1 小时代替故障响应 2 小时 | 直接标正式响应 400。先标后改正文时，审批、风险接受、检查、正式导出全部被拦。 |
| 故障响应承诺 2 小时，实际耗时 8 小时 | 同上。另测实测 180 分钟、实际花了 8 小时和独立修复时长正例。 |
| 第 1 包故障排查 1 小时代替同包故障响应 | 同上。包 1 与第 1 包等价，包 2 和包 11 均不能代用。 |
| 人工记录引用其他版本、快照和内容且有 10 条未关高风险 | 构建汇总拒绝写出，已生成汇总复检报错。另测项目、审查批次、审批摘要、风险数分别异常。SQLite 真实测试库中分次读取不变状态得到相同 ID，编辑正文后 ID 和内容摘要均改变。 |

- `python -m pytest -q -rs --tb=short` 在 SQLite 上 **605 passed, 4 skipped**（143.72 秒），在独立临时 PostgreSQL 17 空库上 **609 passed**（163.01 秒），包括 SQLite 环境跳过的四项迁移测试。均有一条 Starlette/httpx 弃用警告。临时容器已清理。
- `ruff check backend tests scripts`、6 个 JS 文件逐个 `node --check`、`node tests/workspace_matrix_dom.test.mjs`（17 次 PATCH）通过。旧版矛盾汇总复检检出 7 处错误，第八轮无人值守汇总为 0 处。
- 在新目录运行 `python scripts/run_three_sample_acceptance.py --no-llm --fixture-assets --work-dir <新目录>`，再用 `python scripts/acceptance_report.py --check <新目录>/final_acceptance_summary.json` 校验，错误数为 0。三个样例未关闭高风险依次 **15 / 36 / 34**。审批和 check 均返回 400，完整标与暗标正式导出共 6 次均返回 400，6 份草稿均成功生成。脚本补写正文与模拟风险决策均为 0。样例 03 解析时 docx2python 提示跳过注释标签、中文编号回退，未做 Word 逐页核验。
- **业务验收未通过**。本轮使用虚构夹具资产和离线规则成章，未调用付费模型，未执行真实企业材料核验、人工签字、浏览器多角色或跨平台实机验收。快照一致性检查通过只说明汇总字段自洽。

## 2027-01-01 07:29 第八轮复核修复（硬门禁去假绿、验收脚本规范化、Word 页码归零）

> **对下方 `2027-01-01 02:40` 条目的勘误更正**：该条目及对应报告中“人工补正/人工处置/人工接受”的措辞经外部独立复核证实为**自动化外部脚本模拟操作**（`final_zero_force_finalize.py` 循环调用 `decide(accepted)` 并在 notes 写“业务负责人书面复核”，03 的 `rejection_alignment:high` 与 `score_coverage:high` 2 条即为脚本自动接受；正文补写与 `PATCH responded`、批量确认要求同样来自脚本）。当时所记“三份零 force 通过”不能视为高风险真实解决或真实人工复核完成；最终落盘的旧 `final_acceptance_summary.json` 还残留旧轮 `star_before_approve`（03 为 19/20 且预算项 `non_substantive_clause`）与新一轮审批成功混用。历史原文保留不删改，最新结论以下方本轮记录和 [第八轮复核修复验收报告](evaluation/2027-01-01-round8-review-fixes.md) 为准。

- **自动化与静态检查（最终代码快照实测）**：
  - 前台全量 pytest（清空 `DATABASE_URL`/`BID_TEST_DATABASE_URL`/`LLM_API_KEY`/`MINERU_API_TOKEN`，重定向 `TMP/TEMP` 到 `.work/pytest-tmp` 并用全新 `--basetemp` 子目录，不加任何 `EXCLUSIVE` 补丁）：`python -m pytest -q` **582 passed、4 skipped、1 warning in 138.30s**（exit 0；较上一轮 550 净增 32 项新专项测试；4 skipped 均为未设 `BID_TEST_DATABASE_URL` 的 PostgreSQL 集成用例；1 warning 为 Starlette/httpx 弃用警告）。
  - `ruff check backend tests scripts`：All checks passed!（exit 0）；6 个前端 JS `node --check`：全部 exit 0；`node tests/workspace_matrix_dom.test.mjs`：`{"ok":true,"patches":17}`（exit 0）；`git diff --check`：exit 0；根目录无遗留 `tmp*` 临时目录。
- **关键功能回归覆盖（3 个新测试文件，32 项）**：
  - 量化主语 5 个复核案例与正例；包装 1 小时冒充故障响应 2 小时在「标 responded」「先标后改正文→审查→审批（含 `force=True`）→`decide(accepted)`→check（含 `force_skip_high_risk=True`）→正式导出（含 `force_skip_gate=True`）」全链 400 拦截；`故障响应2h+故障修复8h` 正例零 force 走完审批/check/正式 Word 导出并下载校验正文。
  - 非★强制材料缺口：客户端 `missing_materials=[]` 清不掉服务端权威缺口，`approve`/`decide(accepted)`/`check`/正式导出即使带 force 参数也全部 400，链接带附件的可用资产后权威缺口清零；非强制、驳回、评分项豁免及合法 `waived` 豁免规则验证。
  - 伪评分过滤（即使 `review_status='confirmed'` 的 `7.1` 等无字段无分值粗块也排除）、无 `7.1分` 伪标题、单包 `（第2包）` 标题标签与跨包冲突保护的身份映射覆盖；评分行自身区块占位写入 400 与事后改正文触发 `response_matrix` `high` 阻断审批/accepted；评分材料缺口产 `required_materials` `high` 且不适用非★硬材料门禁（可人工承担失分）。
  - `export_mode='draft'` 未经审批即可经 `POST /export-jobs` + Worker 执行成功（任务 `options_json` 记录 `export_mode='draft'`、`force_skip_gate=False`、文件名含 `draft`、封面有草稿警示、保留 `【待补充】` 无 HTML 注释），正式导出即使 `force_skip_gate=True` 也拦占位与空正文，非法 `export_mode` 422。
  - Word 叠层编号 `1. 3.4` 剥离、纯数字章节与正文小标题显示 `条款 N`、章节层级 `1,3,3,1,2→1,2,2,1,2` 连续、拍平管道行还原原生表且无竖线/页脚残留、TOC 域为 `1-2` 且缓存条目数等于 1–2 级标题数、内置样式 `w:styleId="TOC1"` 且 `w:name="toc 1"`、`BidSecBookmark` 与 `updateFields` 存在。
  - 脚本单测：角色冒充拒绝、人工凭据必填、`performed=False` 禁带残留 `metrics`、默认零风险决策计划、模拟决策 notes 明确标注非人工、技术管线全绿但 `human_review_completed=false` 且 `business_acceptance_passed=false`、跨轮次 `snapshot_id`/`compliance_run_id`/`bid_version_id`/`star_items` 篡改全部被拒绝、旧格式 `19/20` 矛盾精确检出、原子写与 CLI 退出码。
- **三样例实测（严格区分数据来源，不宣称正式业务验收通过）**：
  - **正式脚本默认离线全新运行**（`scripts/run_three_sample_acceptance.py`，`generation_mode='rule_offline'`，不调用 LLM，20 项显式虚构夹具资产，保留要求抽取默认 `review_status`，零脚本正文补写、零模拟风险决策）：汇总 `.work/three_sample_acceptance_official_offline/final_acceptance_summary.json` 通过一致性校验（`pipeline_run_id='run-9ff067a600c3'`）。三样本初始=最终 `open_high` 15/36/34（含 `required_materials` 13/11/14 高风险，未被脚本 accepted），`force` 审计 `verified=true`（未用 force），但接口非 force 审批/check/正式导出全部 HTTP 400（`all_high_risks_genuinely_resolved=false`、`api_flow_completed_normally=false`、`real_human_review_completed=false`）。草稿 `export_mode='draft'` 独立导出成功，占位 0、管道段落 0、数字前缀 Heading 0、暗标泄漏 0。`ai_original`（此处如实标为离线规则原始稿）冻结采集，`script_adjusted.performed=false`，`human_reviewed.performed=false`。
  - **第 7 轮真实 LLM 库副本迁移干净目录**（只在每次由 `backup` 重拷的隔离副本操作，不调 LLM、不把行改标 `responded`）：干净目录章节 14/24/12（评分章节 8/15/4，伪评分章节 0），`score_coverage` 发现均为 `[]`（03 原 `5/9` 误报消除），Word 管道段落与数字前缀 Heading 均为 0；草稿保留旧正文原有的 50/21/7 处 `【待补充】`；非 force 审批与正式导出预检均被 ★/材料硬门禁如实阻断。
  - **旧运行目录只读重算**：`python scripts/acceptance_report.py --check .work/three_sample_acceptance/final_acceptance_summary.json` 返回 **exit 2、7 条错误**（含 `03-customs-docx 跨轮次字段混用矛盾：star_before_approve 记录 19/20 ... formal_body_problem=non_substantive_clause ... 同一汇总却写 approve_zero_force HTTP 200`）。`--from-run-dir` 只读生成 `.work/three_sample_acceptance/reverified_consistent_summary.json`（当前快照 `star_items` 重算为 1/1、25/25、20/20，历史字段只放 `history`；旧库正文含历史脚本干预故 `ai_original.performed=false`、`script_adjusted` 标历史补正来源、`human_reviewed.performed=false`；`review_distinction` 前三项为 `null` 表示无法据此确认；非结构化伪评分候选排除 14/12/5）；`--check` 返回 **`valid: true, error_count: 0`**（exit 0）。重算前后 3 个原库 `bid_agent.db` SHA-256 逐一比对**完全不变**。
- **Word COM 渲染验证（最终代码）**：两组共 6 份 DOCX 在独立 `Word.Application` 中打开并先 `Repaginate()`，`Fields.Update()`+`TablesOfContents.Update()`+`Repaginate()` 后页数变化与正文首 H1 页码偏移**全部为 0**：LLM 正文迁移草稿 `284→284 / 295→295 / 190→190`（首 H1 均 `3→3`），离线全新草稿 `276→276 / 305→305 / 199→199`（首 H1 `4→4`/`4→4`/`3→3`），6 份 PDF 均导出成功，仅清理本次新启 Word 进程。（`TablesOfContents.Range.Paragraphs.Count` 显示 +1 为 Word 域结束符空段计入 Range 的正常现象，非空目录行与分页均一致。）
- **未覆盖 / 边界**：未调用付费 LLM 重跑三份模型新首稿（`--use-llm` 已实现但未实跑）；未执行真实业务负责人人工复核与逐页肉眼排版校对；未设 `BID_TEST_DATABASE_URL` 跑 PostgreSQL 实库与迁移（无新增表/列，SQLite 仍 v15 / PG `b08_0007`）；接口测试基于 `TestClient` 本地管理员未做浏览器多角色点击；未在 macOS/Linux 实机执行；虚构夹具资产非真实企业资质业绩，公开样例仅供评测。`AGENTS.md` 已同步「开发前阅读」表，长期约定无变化。


## 2027-01-01 02:40 GPT 复核缺陷修复与三样例零 force 全链路验收（最终 v3 代码）

- **报告与范围**：[GPT 复核缺陷修复与三样例零 force 全链路验收](evaluation/2027-01-01-gpt-review-acceptance.md)。修复量化达标值掩盖冲突值（含局部窗口冒号/编号边界、日历年份与时刻分钟过滤、含以上/回溯窗口保护）、普通非 ★ 条款被套话或无关正文放行及 `response_matrix_check` 前移拦截「标 responded 后改坏正文」、写入 PATCH 与矩阵列表 `requirement_text` 拼接及 `clause_parts` 去重一致性；去掉 `test_formal_response_contract.py` 的 `or True` 恒真断言；正式收回早前口头汇报把 A2（含 2 小时达标承诺与 7×24 值班措施）称为「无实质套话」的夸大表述。
- **自动化与数据库实测（最终 v3 代码）**：
  - SQLite 全量（清空 `DATABASE_URL`/`BID_TEST_DATABASE_URL`）：`python -m pytest -q --tb=short` **550 passed、4 skipped、1 warning in 144.61s**（exit 0；跳过项为未设 `BID_TEST_DATABASE_URL` 的 4 项 PG 集成测试，警告为 Starlette/httpx 弃用提示）。
  - 隔离 PostgreSQL：一次性 `postgres:17-alpine` 容器 `bid-pg-verify-gpt3`（绑定 `127.0.0.1:61873` 随机空闲端口）设 `BID_TEST_DATABASE_URL` 全量 **554 passed、1 warning in 155.50s**（exit 0，0 failed、0 skipped；多出的 4 项即上述 PG 专属用例）。结束后 `docker rm -fv` 删除该临时容器；用户原有约 21 个运行容器未做任何 `down`/重启/prune。
  - 静态与前端：`ruff check backend tests scripts` 全过；6 个前端 JS `node --check` 全过；`node tests/workspace_matrix_dom.test.mjs` 输出 `{"ok":true,"patches":17}`；默认 Compose 与 `compose.yaml + compose.postgres.yaml` 合并 `config --quiet` 均 exit 0。
  - GPT 原例复测：★ 与去 ★ 两组下 `1小时` 与 A2 均 `formal_body_problem=None` 通过，`8小时`、笼统「完全响应」、「承诺 2 小时实际 8 小时」、环保包装无关正文均返回 `non_substantive_clause` 拒绝；新增 4 项端到端用例验证「先标 responded 再改坏正文→审查 high→零 force 审批/check/导出与 `decide(accepted)` 均被拦截→改正后恢复」。
- **三样例零 force 业务链（公开样例仅供评测＋25 项 `PRESET-` 预设虚构资产全部 `usable`＋真实 `.env` LLM `deepseek-ai/DeepSeek-V4.1-Flash`）**：
  - 首次 LLM 全量成章 28/28、36/36、17/17 全 `llm_generate` 成功（0 规则兜底填空章）；随后经多轮人工/规则补正与 2 处最终定点人工块改写，最新版本含 `manual` 3／7／6 章（`manual_revision_ratio` 0.3594／0.2165／0.2670），**最终导出不是纯首轮 LLM 零修改产物**。
  - 分轮负向拦截证据：首轮 03 缺 4 条 ★ 时零 force 审批/check/导出全 **400** 且对缺 ★ 项 `decide(accepted)` 也 **400**；reverify2 中 01/02 非 ★ `responded` 坏正文触发 `response_matrix:high` 致零 force 审批 **400**；03 最终轮 `use_llm=False` 审查 run（`rr_ce99d6e8a8934e329fb7f2970f4de96e`）有 2 条非硬门禁 open_high（`rejection_alignment:high`、`score_coverage:high`），零 force `approve` 先实测 **HTTP 400**（「仍有 2 条高风险／严重发现未处理，不能批准」），再以书面说明 `decide(accepted)` 两条（HTTP 200）后放行。
  - 最终零 force 结果：三份新建 `use_llm=False` 审查 run 零 force `approve` 均 **HTTP 200 `approved`**，`stages/check`（`force_skip_high_risk=False`）均 **HTTP 200**（`project_stages` 中 `requirements`/`outline`/`check` 均 `passed`），`full` 与 `dark_technical` 导出任务全部 `succeeded`、下载 HTTP 200；正式导出后未再建审查 run。只读扫描三份隔离库 `audit_logs` 与 `jobs.options_json`，`force:true`／`force_skip_high_risk:true`／`force_skip_gate:true` 计数均为 **0**。
- **官方指标与导出深度核查**（统一在最终导出后调用 `scripts/eval_quality_metrics.py` 的 `evaluate_sample` 重算）：
  - 黄金 43 条：召回率 1.0、完整率 1.0、联合完全匹配率／标记一致率／包号归属准确率均 1.0；候选 50 条、总准确率 **0.86**（03 **0.7083**，多 7 个假阳性）；来源偏移匹配率聚合 **0.6047**（03 DOCX 为 **0.0**）。
  - 强制源文条款 50 条：正式响应率与条款自身响应块有效率均 **1.0**、`star_check_findings` 全 0，但证据充分率仅 **0.58**（01 **0.0**、02 1.0、03 **0.1667**），21 条仍需人工核验证据。
  - 评分规则 58 条：`responded` 比例 1.0，但条款区块有效率仅 **0.3966**、正文及材料完整率仅 **0.3621**（硬门禁跳过 `scoring`）。
  - 章节与占位：81 章正文共 **102** 处 `【待补充】`，整章有效率仅 **0.3929／0.4444／0.4706**；Word 导出占位 `full` 61/29/12、`dark_technical` 47/13/7，暗标 26 个身份词泄漏三份均 **0**；宽口径 `unevidenced_facts` 为 0 但严格证据口径未绑定率 **0.3873**，聚合重复段落率 **0.1686**。
  - 缺材料风险：`require_star_responses` 只强制 ★ 检查 `missing_materials`，`require_formal_response_bodies` 不查缺材料——最终库中 `responded` 且 `is_mandatory=1` 但缺材料的行仍有 01 **13**、02 **9**、03 **13** 行并通过零 force（本轮未改 `waivers.py` 既有契约）。
  - 导出完整度：81/81 章首/中/尾分散探针与末行在 `export-full.docx` 中 **100% 命中（末行截断 0）**；HTML 注释／`#` 标题／`evidence-bind` 内部标记残留均为 0，原生表格 6/8/8 且含重复表头与 `w:updateFields`。01/02 分别有 19/21 处 `| --- |` 管道符残留段落（段首拼接来自 `.work` 测试修补脚本，非产品后端代码；管道片段源自 PDF 源文表格文本）。
  - Word COM 真实渲染（每份独立 `Word.Application` 只读打开 `.work` 副本、更新全部域与 TOC、重分页并导出 PDF，不改原始导出）：三份全部成功，TOC 域各 1 个，刷新前→刷新后页数 **326→341、319→334、211→222**（不刷新域直接打印目录页码会偏 11–15 页），PDF 大小 1,307,005／1,372,451／988,482 字节。TOC 实测文本证实存在多级编号与原文条款号叠加（`1.1.1 3.4 详细评审` 挂在 `1 封面与投标函` 下）、层级跳号与目录过长（01 正文第 18 页才开始），正文另有 `7.1（7.1分）` 等伪评分标题；渲染前后 `WINWORD` 进程均为 0。
- **未覆盖／限制**：**未做人工逐页肉眼翻阅 Word/PDF 检查全部排版细节**；未做真实多用户浏览器逐项点击（接口走 `TestClient` HTTP＋Worker 执行器，`BID_AUTH_ENABLED=false`）；样例全为公开案例仅供评测、企业与资质全为预设虚构夹具；零 force 通过不等于可直接正式投标。`AGENTS.md` 已同步「开发前阅读」报告入口，长期约定无变化。

## 2026-12-31 19:40 审查修复第 8 批（前端契约、矩阵活跃口径、错误脱敏、脚本与跨库实测）

- **修复范围**：工作台精抽请求体／审查 force 与豁免理由／审查与导出标的 `document_version_id`／批量闸门展示／矩阵留痕徽标，旧分析页 NDJSON 容错与知识库 HTTP 状态与 `db_path` 泄漏；矩阵 `summary`／`missing_materials`／`warnings` 与导出、审查、投标分析统一只算 `is_active_for_generation` 活跃行（默认 `rows` 保留 `is_orphan` 留痕追溯，`include_orphans=false` 纯活跃行，快照只算自身）；`_exception_traceback_tail` 默认脱敏、`json_repair` 字符串感知括号栈与截断恢复、`score_coverage` 真实映射覆盖率、`prompts.py` 8 个被覆盖旧函数清理、SerpApi 死脚本与依赖移除、`score_clauses` 一对一与 `must_contain_all`／显式 `categories`、`smoke_test.py` 认证闭环、`export_db_schema_excel.py` 双库与 `--force` 保护、`test_connection()` 诚实鉴权语义、`table_exists` 按连接判型、PG overlay Cookie 与 Nginx Host 端口、ruff `F811`。详见 [改动说明](改动说明.md)。
- **自动化与数据库实测**：
  - SQLite 全量 `pytest -q -p no:warnings --tb=short` **538 passed、4 skipped**（4 项为 `test_postgres_migration.py` 未设 `BID_TEST_DATABASE_URL` 的跳过）。
  - 隔离一次性 `postgres:17-alpine` 容器（`bid-pg-verify-8`，`127.0.0.1:55433`，非超级用户 `bid_test` 具 `CREATEDB`／`CREATEROLE` 并拥有空库 `bid_test_ci`）设 `BID_TEST_DATABASE_URL` 全量 **542 passed、0 failed、0 skipped**；`test_runtime_role_can_write_business_but_not_schema` 实测 `provision_runtime` 后 owner 新建表与序列自动具备运行时 DML／`nextval` 权限，`CREATE/DROP TABLE` 与 `alembic_version` 写均 `ProgrammingError` 拒绝；PG 测试中发现并修复 `table_exists` 在全局 PG 时对显式 SQLite 连接误查 `information_schema` 的缺陷。验证后已 `docker rm -fv bid-pg-verify-8` 删除该隔离容器。
  - `ruff check backend tests scripts`（含 `F811`）全过；`node --check` 前端全部脚本通过；`node tests/workspace_matrix_dom.test.mjs` 为 `{"ok":true,"patches":17}`；默认与 PG overlay `docker compose ... config --quiet` 均通过。
- **隔离 Compose 与 Worker 真实消费**：独立项目 `bid_agent_verify8`、独立 `verify8` 镜像 tag、`runtime` target、端口 `127.0.0.1:18088`、认证开启＋预设虚构强口令、独立 SQLite 卷并清空 `DATABASE_URL` 与容器内真实 Key：三服务 healthy；`smoke_test.py` 带凭据（经环境变量传入）12 项 PASS 退出 0、无凭据模式验证 401 后退出 0；匿名 `/api/v1/projects` 401、OpenAPI `servers=[{'url':'/api'}]`。经 Nginx `/api` 上传纯预设虚构条款 DOCX 创建解析任务，状态 `queued → succeeded`（事件 `queued/running/progress×3/succeeded` 由独立 Worker 容器执行），`parser_version='bid-parser-v2'`、`parse_method='docx2python'`、2 个 section、预设标记与条款命中。完成后 `down -v` 清理该隔离项目全部容器／卷／网络并移除 `verify8` tag，用户原有 21 个运行容器与 `:local` 镜像 tag 完好。
- **真实 `.env` Key 受控测试（临时隔离目录、不改 `.env`、不打印密钥、不消耗 MinerU 解析额度）**：`draft_section_with_llm`（`deepseek-ai/DeepSeek-V4.1-Flash`）对 3 条预设条款输出 1499 字、3 个原 `###` 标题、3 个精确 `evidence-bind requirement_id` 标记（ID 一一对应）、0 处 `【待补充】`、`has_substantive_content=True`，1 次调用（total 8604 tokens 含思考）。MinerU `test_connection` 用真实 token 只读探活返回 `ok=True` 及清晰中文成功说明，`get_public_config` 不泄露 token；假 token 实测 MinerU 返回 HTTP 401 `msgCode=A0202`。
- **未覆盖／限制**：未重跑三样例离线全链路大基线与正式质量指标签字（历史 `docs/evaluation/` 不改）；未做真实浏览器逐项点击与 Word 人工验收；S3 真实桶与真实外部 OIDC IdP 未联调；MinerU 未创建真实解析任务；PostgreSQL 通过测试与权限隔离不代表多主机高并发切流验收。所有业务夹具均为预设虚构数据。`AGENTS.md` 已检查无需更新。

## 2026-12-20 23:13 第七轮复核修复（审批可靠性、评测口径与迁移）

- **修复范围**：统一正文实质性校验（新增 `core/body_validity.py`），占位正文在正式响应写入、普通审批、检查闸门与导出预检均被阻断，强制条款校验自身响应区块；偏离编辑人与确认人独立持久化（SQLite v15／Alembic `b08_0007`），重建矩阵与普通备注不再改变偏离审批身份；量化条件按指标主体逐条绑定并识别否定／复述，证据版本按摘要／正文各自时间校验且缺版本 marker 转人工核实；工作台矩阵拆分章节映射率、草稿覆盖率、正式响应率、证据充分率与待闭环计数；Word 标题按完整行业单位与边界清理编号。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **424 passed、4 skipped、1 warning**（跳过为未配置独立 PostgreSQL 测试库的 4 项集成测试；1 条 Starlette/httpx 弃用警告）；`ruff check backend tests scripts`、6 个前端 JS `node --check`、`docker compose config --quiet`、`git diff --check` 通过。
- **报告**：[第七轮复核修复](evaluation/2026-12-20-round7-review-fixes.md)。
- **未覆盖／限制**：未运行 PostgreSQL 实际迁移与集成回归（`b08_0007` 仅本地 SQLite 验证）、未调用真实模型、未重跑三份样例离线验收、未做真实浏览器逐项操作及 Word 人工排版／目录刷新验收；评分项针对性成章（0/30）未在本轮改善。`AGENTS.md` 已同步本轮报告入口与 Schema 版本。

## 2026-12-20 02:35 第六轮复核修复与隔离回放

- **修复范围**：修正评分实质评测把分值当数值条件的口径错误并新增模板复述识别；无 marker 旧正文／摘要按章节更新时间和资产版本创建时间判旧版本；商业条款“合同／业绩”证明材料缺项改为显式触发词并与资产匹配结果一致；豁免偏离改为编辑与审批分离（`confirm_deviation` 单独提交、审批人区别于最后修改人、编辑清空确认）；Word 标题保护补充英寸／万平方米／万套及“5.1 前交付”等边界；统一单条响应与矩阵的 `section_has_body`；离线脚本复制时清理旧审批记录并实测 `decide_finding`／`approve_run`／`stage_gates.mark_stage` 三类 ★ 阻断。
- **修正后复算与回放**：[第六轮复核修复报告](evaluation/2026-12-20-round6-review-fixes.md)。第三、四、五、六轮条款实质响应分别为 31/43、0/43、34/43、34/43（每轮另列 7／0／7／7 条模板复述不计实质）；评分独立响应 17/30 而模板复述 17/30、实质仍 0/30；正式响应与证据充分均 0。第六轮三份样例三次矩阵行数 135／121／91 稳定，03 假“业绩／合同证明”缺项清零，58 条发现全 open（47 条高风险或严重），三项 ★ 强制阻断均命中且审查记录保持 pending、0 条决定事件，三份正式导出全部阻断。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **413 passed、4 skipped、1 warning**（跳过为未配置独立 PostgreSQL 测试库的 4 项集成测试；1 条 Starlette/httpx 弃用警告）；`ruff check backend tests scripts`、6 个前端 JS `node --check`、`git diff --check` 通过。
- **未覆盖／限制**：未调用真实模型、未外发样例、未接真实企业资料、未跑 PostgreSQL 集成回归、未做浏览器逐项点击及 Word 人工排版／目录刷新验收；不改数据库结构、不切生产。`AGENTS.md` 已同步新增本轮报告入口。

## 2026-12-20 第五轮离线验收

- 全量 SQLite pytest 406 passed、4 skipped（未配置独立 PostgreSQL 测试库），一条 Starlette/httpx 弃用警告。ruff check backend tests scripts 通过，前端 6 个 JS 逐一 node --check 通过。
- [第五轮报告](evaluation/2026-12-20-round5-offline-acceptance.md) 记录三份样例重建及两份历史基线复算。矩阵稳定、独立响应 42/43、规则实质响应 40/43（后按复核口径更正为 34/43，见上节）、正式响应及证据充分均 0/43。三份审查均待批准，未自动关闭任何发现，正式导出校验均阻断。12 份本地结构草稿不作为交付验收。
- 第四轮“非强制通过”曾依赖脚本处理 86 条告警，不能视为人工验收。本轮未调用模型、未外发样例、未接真实企业库、未做浏览器或 Word 人工检查。


## 2026-12-19 16:27：P1/P2 复核修复与规则成章三样例离线闭环

- **P1/P2 修复**：统一 `package_scope.py` 作用域并接入需求、矩阵、评分覆盖、人工绑定、证据检索与成章（支持中文数字／`包5`／`第5标段`／多包列表／范围／通用／`unknown`）；指标改为源文条款一一对应，拆分正文有效／条款实际响应／证据关联／证据有效／证据充分／人工核实，重复／错包／孤立／冲突／历史版本分别统计；严格证据采用 token 边界与有效资产版本／有效期／适用范围过滤，豁免需业务依据并细分证据未命中类型。回归见 `tests/test_eval_quality_metrics.py`、`tests/test_mandatory_clause_chain.py`、`tests/test_retrieval_and_evidence.py`、`tests/test_score_coverage.py`。
- **规则成章与证据引用**：新增 `core/proof_materials.py` 统一证明材料规则与资产匹配；`evidence_section.py` 按 ★/▲ 条款和评分项生成逐条响应要点、待补材料、已匹配资产附件引文（每资产最多 3 条）并清理 HTML 注释标记；修复旧显式空 `manual_fields_json='[]'` 的 legacy 章节链接保护；评分作用域可自动映射但显式跨包仍拦截；无证据时保护既有正文。Word 导出 Heading 1–3 使用自动编号并清理 Markdown 手工标题编号。
- **隔离副本复验**：从 `round2-clausecheck2` 复制到 `.tmp-e2e/quality-20261218/round3-final`，三样例连续三次重建矩阵、按条款／评分章节规则重生成并导出（`force_skip_gate=True`，离线非生产）。结果：占位符 **168→60**；强制条款入库／矩阵 43/43；宽松响应 **7/43→43/43**（全部草稿）；正式响应 **0/43**；正文有效 **1→43**；证据关联／有效／充分仍 0；评分草稿 30/30、正文及材料完整 **2/30→26/30**；重复段落比例 **0.0844→0.0508**；暗标泄漏 0；严格证据未命中 **134/397→266/642**（分类错误 180、文本匹配失败 32、真实缺证 31、证据未关联 15、待人工核实 8，口径敏感，仅作人工排查清单）。三份 DOCX 结构检查封面／TOC 域／缺失附录／页码／表格／Markdown 与身份泄漏通过。详见 [2026-12-19 第三轮质量验收](evaluation/2026-12-19-round3-quality-acceptance.md)。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **372 passed、4 skipped、1 warning**（跳过项为需显式测试库的 PostgreSQL 集成测试；1 条 Starlette/httpx 弃用警告）；`ruff check backend tests scripts` 通过；`node --check` 全部前端脚本通过；`node tests/workspace_matrix_dom.test.mjs` 输出 `{"ok":true,"patches":17}`。
- **未覆盖／限制**：未调用真实模型、未外发样例、未做真实浏览器逐项点击与 Word 人工验收、未运行一次性隔离 PostgreSQL 集成回归；SQLite v15／`b08_0007`／生产切流继续暂缓。正式响应与人工确认由业务完成，未自动确认草稿、未批量豁免、未截断百分比。

## 2026-12-18 00:05：导出快照并发一致性修复与缺失材料分册过滤修复

- **P0 导出快照一致性**：新增 `repositories/export_snapshots.py`，在单个事务内读取标书、要求清单与响应矩阵源数据；`transaction(repeatable_read=True)` 在 PostgreSQL 使用 `REPEATABLE READ`，SQLite 显式 `BEGIN` 固定 WAL 读快照。`approval_content.build_export_snapshot` 对该快照计算内容摘要；Worker `export_docx` 在导出前只构建一次快照，`validate_export` 与 Word 渲染（矩阵行、缺失材料、评分索引、偏离表、清单统计）共用同一快照，校验后不再调用 `response_matrix.get_matrix` 重读数据库。回归 `test_export_renders_from_validated_snapshot_despite_concurrent_score_change` 在 `validate_export` 返回后立即将评分要求由 20 分改为 77 分（同时确认数据库已为 77 分），Worker 生成的 DOCX 仅含 20 分、不含 77 分。
- **P1 缺失材料分册过滤**：`response_matrix.missing_materials_list` 输出统一增加 `requirement_category`（保留 `category` 兼容）、`section_key`、`section_id`；`_scope_missing_materials` 现在能按 `requirement_category` 与评分章节 `section_key` 过滤。回归 `test_scoped_missing_materials_keep_requirement_category_and_section_key` 验证完整标书保留全部 5 类缺失条目，技术标／暗标保留技术与非技术评分缺失项并排除商务／资格项，商务标保留资格／商务及商务评分缺失项并排除技术项。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **237 passed、4 skipped**；隔离 `postgres:17-alpine` 容器（`127.0.0.1:15434`，非超级用户 `bid_test` 具 `CREATEDB`／`CREATEROLE` 并拥有空库 `bid_test_ci`，未触碰既有容器／业务库）设置 `BID_TEST_DATABASE_URL` 运行全量 pytest **241 passed**（含可重复读快照读取、Alembic `b08_0006` 与离线迁库校验），验证后已移除隔离容器；`ruff check backend tests scripts`、`node --check frontend/web/*.js frontend/desktop/*.js`、`node tests/workspace_matrix_dom.test.mjs`（17 次 PATCH）、`git diff --check`、`docker compose config --quiet` 通过。
- **未覆盖／限制**：本轮未重跑真实模型三样例、真实浏览器验收与生产容量验证；真实模型三样例技术链路与强制审批口径沿用 2026-12-17 21:35 记录。导出快照只覆盖当前摘要业务源，后续若新增影响对外 Word 的内容源需同步加入 `approval_content.py` 并继续从快照读取。

## 2026-12-17 23:35：第四轮综合复核修复（3 个 P0、4 个 P1）

- **P0-1 评分身份人工确认**：`scoring_requirements._match_humans_to_payloads` 改为多阶段一对一匹配：先按规范 `field_key` 精确匹配全部 payload，再兼容唯一 legacy `group|title` 身份，最后仅对不带 `score:` 规范身份的旧人工项按唯一标题匹配；已被匹配的人工项不会被另一项占用，两个不同规范 `field_key` 的评分项不会因同名合并。回归 `test_human_review_of_same_title_scoring_item_never_merges_other_identity` 参数化确认第二项、确认第一项、驳回第一项，验证第二次同步幂等、矩阵行数／分值／评分分析总分保持 15 分（或驳回后 10 分）。
- **P0-2 审批内容一致性**：新增 `services/approval_content.py` 计算 canonical JSON SHA-256，覆盖标书元数据／目录、章节标题与正文、最新抽取器要求清单（含 `review_status`、`normalized_value`、评分标准与证据）及响应矩阵（含偏离字段，排除时间戳）；审批时写入 `compliance_runs.content_hash`，导出前重新计算并比对，普通导出不再允许审批后修改要求分值、审核状态、重新抽取新增要求等行为。回归 `test_requirement_change_after_approval_is_rejected_by_content_hash` 走完整 API→审批→修改 20 分→77 分→导出 400→重新批准→Worker 生成 DOCX 评分索引为 77 分，并验证重新抽取新增要求同样阻断；内容不变保存不误报。
- **P0-3 偏离状态与分册隔离**：SQLite v14／Alembic `b08_0006` 为 `requirement_responses` 增加 `deviation_status`（默认 `pending_review`）／`deviation_description`／`deviation_confirmed_by`／`deviation_confirmed_at`，并新增响应 PATCH 字段与变更审批撤销；重建矩阵保留人工偏离结论。Word 偏离表只依据 `deviation_status` 输出无偏离／正偏离／负偏离／待核对，不再把 `responded`／`waived` 判为无偏离，不导出 `notes`／`response_summary`；模板按技术标（技术评分与技术偏离）、商务标（资格／商务／报价及对应偏离）、完整标书（全部类别）隔离评分索引、矩阵与偏离表。回归 `test_deviation_tables_use_explicit_fields_and_subvolume_scope`、`test_deviation_status_is_independent_and_matrix_change_revokes_approval` 覆盖上述语义与备注不泄漏。
- **P1-1 矩阵草稿三方合并**：`matrix-patch.js` 记录 `{values, baseValues, baseUpdatedAt, serverValues, serverUpdatedAt, conflicts}`；刷新时比较本地草稿、旧服务器快照与新服务器行，不同字段自动合并，同字段双方修改进入冲突并保持旧基准；用户点击「采用服务器」或「保留本地」后才更新保存基准；冲突期间禁用控件与保存按钮。DOM 回归 `tests/workspace_matrix_dom.test.mjs` 覆盖刷新携带旧草稿、同字段冲突阻断保存、两种解决路径及保存携带新 `expected_updated_at`。
- **P1-2 条款规则误报控制**：`analysis/clause_rules.py` 实际为 **22 条**规则（8 条资格＋14 条废标），收窄通用触发词并加入 occurrence 级上下文本地判断与否定排除；三组对抗输入（项目取消作废标／合同第二十二条／已完成签署盖章）不再生成对应误报。新增 `docs/samples/golden/clause-rule-negatives.json` 7 条负样本与 `scripts/eval_requirement_recall.py::evaluate_clause_rule_negatives`，回归 `test_clause_rules_negative_samples_keep_precision_and_drop_false_promises` 断言规则数 22、负样本零误报、精确率 1.0；旧三样例 golden 复评资格 01 4/4、02 3/3、03 5/5，废标 01 3/3、02 8/8、03 9/9 保持不变。评测按 case 是否命中禁用规则统计，旧 golden 的召回允许一标题命中多个目标，不等于逐条件结构化准确率。
- **P1-3 歧义评分项人工核对**：`build_scoring_payloads` 对 `identity_conflict` 直接写入 `review_status='conflict'`；歧义项不进入目录 score 章节、响应矩阵与已确认总分，`bid_analysis.scoring_analysis` 增加 `estimated_total_score`／`confirmed_total_score`／`pending_review_items`／`pending_review_total_score`、`pending_review_scoring` 及 `scoring_identity_conflict_pending_review` 警告；人工确认后才进入矩阵与已确认总分。回归 `test_identity_conflict_scoring_items_require_human_review_before_generation` 覆盖 0/15 确认前后状态与单项确认后 5/15 暂估总分。
- **P1-4 Markdown 转 Word 与格式清理**：新增 `infrastructure/docx_markdown.py`，渲染标题层级、加粗／斜体／代码、无序／有序列表、引用、代码块与 Markdown 表格，清理 HTML 注释与 `[[page:...]]` 内部页码标记；TOC 只保留 Word 域不再追加静态章节清单；`inspect_docx_structure` 增加 `markdown_leak_count`／`markdown_leaks`。回归 `test_markdown_body_is_rendered_to_word_and_internal_markers_removed` 验证无 `##`／`**`／注释／页码标记泄漏、真实表格与列表样式、标题不重复。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **235 passed、4 skipped**（跳过项为需显式测试库的 PostgreSQL 集成测试）；隔离 `postgres:17-alpine` 容器（`127.0.0.1:15434`，非超级用户 `bid_test` 具 `CREATEDB`／`CREATEROLE` 并拥有空库 `bid_test_ci`，未触碰既有容器／业务库）设置 `BID_TEST_DATABASE_URL` 运行全量 pytest **239 passed**（含 Alembic `b08_0006` 与离线迁库校验），验证后已移除隔离容器；`ruff check backend tests scripts`、`node --check frontend/web/*.js frontend/desktop/*.js`、`node tests/workspace_matrix_dom.test.mjs`（17 次 PATCH 通过）、`git diff --check`、`docker compose config --quiet` 通过。
- **未覆盖／限制**：本轮未重新跑真实模型三样例与真实浏览器点击验收；第三轮真实模型验收使用过 `force=True`／`force_skip_high_risk=True`，仅证明真实模型生成／Worker／DOCX 技术链路，不等于正常处理全部高风险发现后的业务审批闭环；正式投标文件质量（占位符数量、审查噪声）仍待后续降低；`.tmp-e2e/` 临时脚本与产物继续不提交。

## 2026-12-17 21:35：第三轮资格／废标召回、正式 Word 与真实浏览器／真实模型验收

- **资格／废标条款召回**：新增 `analysis/clause_rules.py`（22 条规则）并接入 `requirement_extract.extract_requirements_from_parsed`，规则／混合抽取均附带证据位置与原文；解析块缺少物理页码时 `page` 为空，不代表每条候选都有页码。规则-only 与真实运行产物复评三样例 golden：资格 **01 4/4、02 3/3、03 5/5**，废标 **01 3/3、02 8/8、03 9/9**；该召回指标允许同一要求命中多个 golden 目标，不直接等于逐条件结构化准确率；新增回归 `test_statutory_qualification_and_rejection_clauses_are_recalled_with_evidence` 验证法定资格／废标条款召回并携带 `block_id`／引文。
- **正式 Word 交付**：`export_templates` 为 full／technical／commercial 启用 `include_deviation_tables`／`include_scoring_index`；`docx_export` 写入 Word TOC 域（`TOC \o "1-3" \h \z \u` 与 `w:updateFields`）、Table Grid 表头加粗及 `w:tblHeader` 重复表头、评分索引表、商务／技术偏离表与全量响应矩阵（取消 80 行截断）；`inspect_docx_structure` 增加 `table_count`／`has_toc_field`／`placeholder_count`。回归 `test_full_export_contains_tables_toc_field_and_all_matrix_rows` 以 85 行矩阵验证末行存在、4 张表、矩阵表 86 行与 TOC 域。
- **真实 Chrome 多标签页与刷新乱序验收**：隔离 API＋Worker＋静态代理栈（`.tmp-e2e/browser-acceptance`，SQLite 独立库与存储），真实 Chrome headless 双标签共享 cookie，通过 CDP 拦截响应延迟旧 GET。结果：`tab1Saved=true`、`multiTabConflictBlocked=true`（409 与错误提示，服务端保持标签页 A 值）、`reloadShowsLatest=true`（页面刷新丢弃被拒草稿后显示最新服务端值）、`staleGetIgnored=true`（新 GET 显示新值后释放旧响应，1 秒后仍为新值）；截图 `conflict.png`／`after-stale-get.png` 留在 `.tmp-e2e/browser-acceptance/`。
- **真实模型三样例全流程重跑**：使用仓库 `.env` 配置的真实模型与 `.tmp-e2e/after-fixes-20261217/run_baseline.py`，三样例 `01-anyang-service`／`02-anhui-goods`／`03-customs-docx` 均 `ok=true`，总耗时 399.0／426.5／367.2 秒；规格抽取 162／127／94 项（含 canonical 评分项 22／27／13），三份导出均 4 张表、`has_toc_field=true`，字节 101629／98231／75986，占位符 147／215／184；汇总与对比见该目录 `summary.json`／`comparison.json`。旧基线首轮 01 审查失败 500 在新代码重跑中未复现（三样例审批与导出门禁均 200；验收脚本使用 `force=True` 与 `force_skip_high_risk=True`，仅证明真实模型生成链路，不代表正常处理全部高风险发现后的业务审批通过）。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **226 passed、4 skipped**（第三轮新增 2 项回归）；隔离 `postgres:17-alpine`（`127.0.0.1:15434`，`bid_test` 具 `CREATEDB`／`CREATEROLE` 空库 `bid_test_ci`，验证后移除）运行全量 pytest **230 passed**；`ruff check backend tests scripts`、`node --check frontend/web/*.js frontend/desktop/*.js`、`git diff --check`、`docker compose config --quiet` 通过。
- **未覆盖／限制**：占位符未下降（生成策略未变）；真实运行审查仍含 `mandatory_req_check`／`cross_section_consistency` 噪声；Word 目录页码需 Word 更新域；`.tmp-e2e/` 验收脚本未入库；本轮未做生产切流或提交推送。

## 2026-12-17 21:00：综合审查六项问题修复（P0×3、P1×3）

- **P0-1 审批与矩阵一致性**：`responses.update_response`／`replace_matrix` 检测章节、状态、强制标记、摘要、缺失材料、备注变化后，同事务调用 `reviews.revoke_approved_runs_for_bid(change='matrix')` 与 `reopen_check_stage(reason_code='matrix_changed')` 并写审计；回归 `test_response_matrix_change_revokes_approval_and_blocks_export` 验证审批后改回 `uncovered` → 审批 `pending`、check 重开、导出 400；未变重建不撤审批；新增行重建同样撤审批。
- **P0-2 Worker 租约**：`section_jobs` 最终写入透传 `lease_token`，`bids.update_section` 事务内校验任务 `running`、租约令牌与有效期，失效抛 `SectionLeaseLostConflict` 并放弃写入；回归 `test_cancelled_job_cannot_write_section_after_generation`、`test_expired_lease_job_cannot_write_section_after_recovery`、`test_stale_worker_cannot_write_section_after_job_reclaimed` 覆盖取消、租约过期恢复、被重新认领三类场景。
- **P0-3 评分身份**：`scoring_table` 识别评分维度／条款号列与裸数字分值，身份加入维度、条款号与同键序号，歧义同名项分别保留并标记 `identity_conflict`／`review_note`；`scoring_requirements` 升级 `field_key` 并复用旧草稿；回归覆盖同标题不同维度 2 项合计 15 分、歧义同名保留、重复同名合并、条款号区分及 legacy 草稿复用。
- **P1-4 证据串章**：`list_for_section` 移除 LIKE 标题包含匹配，改按 `section_id` 精确 → 唯一 `section_key` → 无歧义标题归一化精确的优先级过滤；`evidence_section` 检索回退仅排除人工绑定到其他章节的要求；回归覆盖相似章节标题（「技术方案」与「售后技术方案」）互不串章且人工改绑生效。
- **P1-5 资产主数据**：仅最新附件版本的确认字段同步主数据并记录 `master_field_sources`；历史附件确认只留校对记录（`master_synced=false`）；上传第 2+ 附件版本使已审核资产转 `pending_review`；回归覆盖 V1 过期 → 上传 V2 待审 → 改 V1 不生效 → 确认 V2 字段生效但需重新启用。
- **P1-6 矩阵刷新与乐观锁**：`workspace.js` 按项目／标书版本维护加载令牌，丢弃过期 GET 响应与错误，保存成功及重建成功后使旧刷新失效；PATCH 携带行 `updated_at`，后端 `update_response` 不一致返回 409；回归 `workspace_matrix_dom.test.mjs` 挂起旧 GET 在两次保存后晚到不覆盖界面，`test_response_matrix_patch_optimistic_lock_rejects_stale_version` 验证过期令牌 409、旧值未被覆盖、兼容无令牌请求及刷新后成功写入。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **224 passed、4 skipped**（较修复前 210 passed 增加 14 项回归）；之后启动本机 Docker Desktop，在隔离 `postgres:17-alpine` 容器（`127.0.0.1:15433`，非超级用户 `bid_test` 具备 `CREATEDB`／`CREATEROLE` 并拥有空库 `bid_test_ci`，未触碰既有容器／业务库）上以 `BID_TEST_DATABASE_URL` 运行全量 pytest **228 passed**（含 4 项原跳过的 PostgreSQL 集成测试，覆盖 Alembic `b08_0005` 与离线迁库校验）；验证后已移除隔离容器。`ruff check backend tests scripts`、`node --check frontend/web/*.js`、`git diff --check`、`docker compose config --quiet` 通过。未执行：真实浏览器多标签页／多人编辑验收、真实模型三样例全链路重跑；第三轮（资格／废标条款召回、正式 Word 完整交付）未开始。

## 2026-12-17 20:31：同行保存互斥与刷新后按钮禁用

- **行级保存互斥**：`workspace.js` 保存入口检查 `matrixSaves.has(saveKey)`，同一响应行已有挂起 PATCH 时拒绝重复提交并提示正在保存；矩阵刷新期间保留 `matrixSaves` 状态，新渲染的保存按钮初始禁用并带 `data-response-id`，`syncMatrixSaveButtons` 在保存开始／失败／结束及刷新后同步启用状态。
- **并发场景验证**：提交 `first` 并挂起请求后刷新矩阵，新按钮禁用；对刷新后的按钮触发保存不会发出第二个 PATCH；保存期间继续输入 `second` 不被拒绝；首个请求完成后服务端仍为 `first`、界面保留 `second` 草稿且按钮恢复可用，再次点击保存才提交 `second` 并更新服务端。
- **回归测试**：扩展 `tests/workspace_matrix_dom.test.mjs` 并发场景并通过 `test_workspace_matrix_dom_state_contract` 纳入 pytest；DOM 模拟测试输出 `{"ok":true,"patches":13}`。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **210 passed、4 skipped**；`ruff check backend tests scripts`、`node --check frontend/web/{workspace,matrix-patch,app,api,legacy-session}.js`、`node --check tests/workspace_matrix_dom.test.mjs`、`git diff --check` 通过。PostgreSQL 集成因本机 Docker Desktop 引擎未运行仍阻断未执行；真实浏览器点击与真实模型全链路未执行；`.tmp-e2e/` 保持未跟踪。按约定提交推送。

## 2026-12-17 20:21：保存期字段级差异重算与撤销/交叉编辑保护

- **以服务端返回值为新基准重算**：`workspace.js` 保存前记录提交字段值、请求期间实时输入与触及字段；PATCH 成功后按返回 `row` 为新基准，仅用请求期间触及字段的当前输入值重算草稿，未触及的已提交字段不再残留，并同步更新当前行对象基线。
- **保存期间改回原值**：挂起保存备注期间把备注改回提交前原值，响应后草稿重算为 `{notes: 原值}`，刷新后界面保留撤销结果，二次保存正确提交原值。
- **保存期间交叉编辑 + 他人更新**：挂起保存备注期间编辑摘要，PATCH 返回后模拟其他人更新服务器备注；刷新后界面显示其他人的备注与期间编辑的摘要，草稿仅含 `{summary: ...}`，二次保存请求体只包含摘要，服务器备注保持其他人的值。
- **回归测试**：`tests/workspace_matrix_dom.test.mjs` 扩展上述两段场景并通过 `test_workspace_matrix_dom_state_contract` 纳入 pytest；DOM 模拟测试输出 `{"ok":true,"patches":11}`。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **210 passed、4 skipped**；`ruff check backend tests scripts`、`node --check frontend/web/{workspace,matrix-patch,app,api,legacy-session}.js`、`node --check tests/workspace_matrix_dom.test.mjs`、`git diff --check` 通过。PostgreSQL 集成因本机 Docker Desktop 引擎未运行仍阻断未执行；真实浏览器点击与真实模型全链路未执行；`.tmp-e2e/` 保持未跟踪。按约定提交推送。

## 2026-12-17 20:04：矩阵字段级草稿合并与保存期间编辑保护

- **字段级草稿**：`matrix-patch.js` 的 `matrixRowDraft` 只保存发生变化的字段，`workspace.js` 通过 `matrixValuesWithDraft` 将字段级草稿叠加到最新服务端行值上；新增 `matrixDraftEquals` 用于比较提交时的草稿快照与当前草稿。
- **后台刷新不覆盖摘要且不误写**：仅修改备注后服务端更新摘要，刷新矩阵后界面显示服务端新摘要且备注草稿保留；保存请求体只包含 `{notes: ...}`，不再携带旧摘要，服务器新摘要保持不变。
- **保存请求期间继续编辑**：挂起 PATCH 请求期间继续输入，请求返回后若当前草稿与提交快照不同则保留草稿，刷新矩阵后恢复后续输入；二次保存只提交后续输入，完成后再清除草稿。
- **回归测试**：扩展 `tests/workspace_matrix_dom.test.mjs` 两段场景并通过 `test_workspace_matrix_dom_state_contract` 纳入 pytest；DOM 模拟测试输出 `{"ok":true,"patches":7}`。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **210 passed、4 skipped**；`ruff check backend tests scripts`、`node --check frontend/web/{workspace,matrix-patch,app,api,legacy-session}.js`、`node --check tests/workspace_matrix_dom.test.mjs`、`git diff --check` 通过。PostgreSQL 集成因本机 Docker Desktop 引擎未运行仍阻断未执行；真实浏览器点击与真实模型全链路未执行；`.tmp-e2e/` 保持未跟踪。按约定验证后提交并推送。

## 2026-12-17 19:02：工作台矩阵逐行草稿与跨标书版本隔离

- **逐行草稿与版本隔离**：移除全局 `matrixDirty`，`matrix-patch.js` 新增 `MatrixDraftStore` 按项目／标书版本／响应行保存草稿；`workspace.js` 的 `renderMatrix` 始终以草稿优先回填每行控件，保存成功只清除当前行草稿并刷新其余行保留，后台刷新不覆盖草稿，输入恢复原值自动清除草稿，空差量保存不发请求且不残留脏标记。
- **版本切换与旧事件防护**：切换标书版本立即清空当前矩阵状态与 DOM 再加载目标版本，新目标只展示当前版本响应；切换前捕获的旧保存按钮再次触发时校验项目、标书版本与行 `bid_version_id`，不发送 PATCH 并提示“已阻止保存旧版响应行”；切走版本时保留未保存草稿并提示，切回恢复；重建矩阵存在草稿时先 `confirm`，成功后清理该版本草稿。
- **保存失败保留**：PATCH 失败时草稿与输入保留，按钮恢复可用可再次提交。
- **新增／扩展回归**：`tests/workspace_matrix_dom.test.mjs` 通过 Node 模拟 DOM 加载真实 `workspace.js` 模块，覆盖恢复原值无请求、三行编辑保存一行保留另两行、后台刷新、保存失败重试、A→B 只显示 B、旧保存拦截、未保存草稿跨版本隔离与切回恢复；`tests/test_scoring_requirements.py` 增加 `test_workspace_matrix_dom_state_contract` 调用该脚本。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **210 passed、4 skipped**；`ruff check backend tests scripts`、`node --check frontend/web/{workspace,matrix-patch,app,api,legacy-session}.js`、`node --check tests/workspace_matrix_dom.test.mjs` 通过。PostgreSQL 集成因本机 Docker Desktop 引擎未运行仍阻断未执行；真实浏览器点击与真实模型全链路未执行；`.tmp-e2e/` 保持未跟踪未提交。

## 2026-12-17 18:40：v13 历史响应首次编辑、工作台差量 PATCH 与摘要／备注独立保护

- **升级后首次编辑兼容**：`responses.update_response` 查询后统一 `dict(row)`，修复 SQLite v12→v13 升级后旧行 `manual_fields_json IS NULL` 在未重建矩阵时直接 PATCH 触发 `AttributeError: 'sqlite3.Row' object has no attribute 'get'`；新增模拟历史行直接 PATCH 备注回归，确认 200 且摘要／状态／章节保持不变。
- **工作台差量 PATCH**：新增纯函数模块 `frontend/web/matrix-patch.js`，`workspace.js` 保存响应矩阵时只提交变化字段；仅移动章节只发送 `section_id`／`clear_section`，状态按目标章节正文自动重算为 `mapped` 并补「章节正文待补充」；后端仅当 `response_status` 值实际变化时才记为人工覆盖，未变状态组合体不再阻止重算。
- **响应摘要与备注独立**：矩阵行拆分「响应摘要」与「备注」两个独立输入框，各自差量提交；仅移动章节时两者保持原值，仅改备注时 `manual_fields` 仅含 `notes`，未锁定 `response_status`／`section_id`，后续重建随实际正文更新状态。
- **新增／扩展回归**：`test_patch_legacy_response_after_v13_upgrade_without_matrix_rebuild`、`test_workspace_diff_patch_move_preserves_summary_and_notes`、`test_unchanged_status_in_legacy_workspace_body_still_recomputes`、`test_notes_only_patch_does_not_lock_status_or_section`、`test_workspace_matrix_patch_body_contract`（Node 实际执行 `matrix-patch.js` 校验差量请求体）。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **209 passed、4 skipped**；`ruff check backend tests scripts`、`node --check frontend/web/{workspace,matrix-patch,app,api,legacy-session}.js` 通过。PostgreSQL `b08_0004`→`b08_0005` 旧记录编辑验证因本机 Docker Desktop 引擎未连接（`docker info` 失败）阻断未执行；浏览器点击与真实模型全链路未执行；`.tmp-e2e/` 保持未跟踪未提交。

## 2026-12-17 14:10：历史映射纠错、人工章节状态重算与连续抽取结构化草稿保护

- **章节映射来源与纠错**：`requirement_responses.manual_fields_json` 显式记录人工修改字段，API 行新增 `section_link_source`／`section_group_conflict`／`section_link_warning`，矩阵响应新增 `warnings`；矩阵重建先确定最终章节再重算状态，旧版无来源的跨包错误映射（`manual_fields_json IS NULL` 且章节与要求包组冲突）自动纠正为身份映射章节；人工指定的跨包冲突保留并告警；`bid_analysis._resolve_section` 忽略包组冲突的行内章节并按 `field_key`／`requirement_mapping` 解析。
- **人工移动章节后的状态重算**：`response_matrix` 先确定最终生效章节（含人工移动／清空），再按该章节实际正文计算 `response_status` 与 `missing_materials`；`PATCH /v1/requirement-responses/{id}` 仅移动章节时对自动状态立即重算，重建矩阵复用同一逻辑，消除“关联章节无正文却返回 drafted”的不一致。
- **连续抽取保护结构化评分草稿**：`resolve_scoring_items` 把未被新评分表 payload 覆盖的 `score:` 结构化草稿保留为 `conflict`（保留原 id、`raw_text`、`normalized_value`、`source_refs`），`requirement_items.review_note` 记录待核对原因并在评分分析未匹配明细与前端展示。
- **Schema／迁移**：SQLite platform v13 与 Alembic `b08_0005` 追加 `requirement_responses.manual_fields_json`、`requirement_items.review_note`；`postgres_transfer` 源库门槛升至 v13。
- **新增／扩展回归**：`test_rebuild_corrects_legacy_cross_package_mapping_and_warns_manual_conflict`、`test_manual_section_move_recomputes_status_and_missing_materials`、`test_consecutive_reextract_preserves_uncovered_canonical_scoring_drafts`、`test_sqlite_v13_migration_adds_response_manual_fields_and_review_note`。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **204 passed、4 skipped**；`ruff check backend tests scripts`、`node --check frontend/web/{workspace,app,api,legacy-session}.js` 通过。未执行 PostgreSQL 集成（4 skipped 原样，`b08_0005` 尚未在 PostgreSQL 容器验证）、真实模型三样例重跑与浏览器点击验收；`.tmp-e2e/` 保持未跟踪未提交。

## 2026-12-17 13:43：评分主链路一致性与数据保护（复核三轮）

- **多包章节精确绑定与成章隔离**：`score_coverage` 在目录 `score_coverage_json` 持久化 `field_key_mapping`／`requirement_mapping`／`scoring_sections`；`response_matrix` 与 `bid_analysis` 优先按身份映射解析章节，标题回退增加包号 token 并禁止跨包匹配。`evidence_section` 的包专属评分章节只接受同包组评分项，第1/2包业绩分别绑定自身 `section_id`，成章证据与正文互不串包；检索回退同样按包组过滤并排除无包组旧评分项。
- **响应矩阵人工字段保护**：`responses.replace_matrix` 在保留状态之外，进一步保护所有状态下的非空人工备注、非自动响应摘要、既有 `section_id`、`is_mandatory` 与自定义缺失材料（自动缺口与人工列表合并）；过期历史行的留存判定使用同一人工内容识别。
- **历史响应与生效要求隔离**：新增 `score_coverage.is_active_for_generation`，统一排除 `rejected` 与评分 `conflict` 参与目录、矩阵生成和成章证据；历史响应仍在矩阵中保留，但 `collect_evidence` 的直接关联与检索回退都不再纳入被驳回／待核对项。
- **统一分值解析**：新增共享 `parse_score_value`／`format_score`（显式 `None` 判定，支持纯数字、带“分”、0 分与小数），评分分析、目录标题、响应矩阵、材料缺口、评分覆盖与成章证据统一生效分值和展示；目录标题对 0 分保留“（0分）”。
- **重新抽取保护旧评分候选**：`requirement_extract.extract_and_store` 改经 `resolve_extraction_items` 读取并合并已持久化评分草稿（含响应关联保护），仅解析出业绩评分表时旧 `价格分` 草稿保留原 id 并标记 `conflict` 待人工核对，不再静默删除。
- **新增/扩展回归**：`tests/test_scoring_requirements.py` 新增 6 条（跨包评分覆盖、统一分值解析与目录标题、8／0分／8.5分跨模块一致、mapped 行人工字段保护、驳回／conflict 证据隔离含检索回退、直接重新抽取保旧候选），既有双包集成测试加强具体章节 id／身份映射／成章证据与正文断言。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **200 passed、4 skipped**；`ruff check backend tests scripts`、`node --check frontend/web/{workspace,app,api}.js` 通过。未执行 PostgreSQL 集成（4 skipped 原样）、真实模型三样例重跑、浏览器点击验收与真实业务基线刷新；`.tmp-e2e/` 保持未跟踪未提交。

## 2026-12-17 13:18：数据保护与人工审核一致性修复（复核二轮）

- **目录预览只读与历史响应保护**：`outline/from-requirements` 在 `save=false` 时改用纯内存 `preview_scoring_items`，不调用评分同步、不改要求项、不创建新标书版本；`save=true` 同步时 `replace_drafts` 对仍被 `requirement_responses` 引用的旧评分草稿不级联删除，转为 `conflict` 保留原 id 与响应；`responses.replace_matrix` 对不在新目标中但含人工内容（`responded`/`waived`/`missing_material`、备注、响应摘要）的历史响应不删除。新增回归覆盖“旧标书人工 responded＋备注 → 预览 save=false 无变化 → save=true 升级保留旧项为待核对 → 重建旧标书矩阵人工响应仍在”。
- **人工驳回与人工确认分值一致**：`bid_analysis._match_table_requirement` 匹配包含 `rejected` 项保留身份，活动评分分析与材料缺口排除驳回项，并新增 `rejected_requirement_scoring`／`summary.rejected_items`；已确认评分项优先使用 `normalized_value` 的人工分值，评分行返回 `original_max_score`／`original_score_text`／`score_source`／`human_adjusted`／`human_confirmed_value`，前端显示“人工确认 X 分（原表 Y 分）”。
- **部分解析保留旧评分候选**：`merge_scoring_items` 与 `sync_scoring_requirements` 对未覆盖旧评分候选或受响应保护草稿标记 `conflict` 保留；自动评分目录/矩阵排除 `conflict`；评分分析与材料缺口返回 `legacy_scoring_pending_review` 警告，未匹配评分项明细补充原文与来源引用；前端标签显示“待核对”。
- **新增/扩展回归**：`tests/test_scoring_requirements.py` 新增 3 条（预览只读与跨版本人工响应保留、驳回与改分一致、部分解析保留旧候选项且含 `merge_scoring_items` 断言）。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **194 passed、4 skipped**；`ruff check backend tests scripts`、`node --check frontend/web/{workspace,app,api}.js` 通过。未执行 PostgreSQL 集成（4 skipped 原样）、真实模型三样例重跑、浏览器点击验收与真实基线评测刷新；`.tmp-e2e/` 保持未跟踪未提交。

## 2026-12-17 12:51：复核问题修复（多包评分身份、主链路接入、跨章节与评测）

- **多包评分与解析补齐**：`scoring_table.py` 跨页截断行 `pending_row` 合并使安徽评分表由 12 项 170 分补齐为 **13 项 200 分**（第1包 8 项 100 分含价格分 30，第2包 5 项 100 分）；安阳 8 项 100、海关 9 项 100 分。新增 `services/scoring_requirements.py` 以 `field_key=score:{group}:{hash}` 作为独立身份，多包同名标题带 `（第X包）` 展示后缀；抽取落库、目录规划、响应矩阵、评分覆盖、材料缺口与证据成章接入主链路，人工已审核项保留；`scoring_analysis` 新增分组小计、完整性警告与未匹配要求评分项，`material_gaps` 按独立 `id` 去重并透传警告，前端展示提示。
- **跨章节与审查降噪**：`cross_section_consistency_check` 仅报告不同章节之间的归一化冲突，金额/期限/编号归一、姓名边界识别、忽略占位符与换行截断；`pricing_check` 只比较报价语境金额并输出去重值明细；`selfcheck_list` 资格/废标检查改为存在性判断，消除草稿要求固定 medium 噪声。对三份基线旧章节重跑跨章节与报价检查均为 0 条；原审查误报用例改为自动化回归。
- **评测升级**：`score_scoring` 支持严格一对一、分值准确率与分包准确率；`eval_layered_baseline.py` 新增 `scoring_table` 层（召回、分值、包组、证明材料覆盖、golden 总分/分组完整性）；安徽 golden 校准为 13 项 200 分（拆第1/第2包价格分 30 并补包组），海关 9 项补第2包组。快照解析块复评：安徽解析表 **13/13 召回、13/13 分值、13/13 分包** 且两组合计 100/100；海关 **9/9、9/9、9/9**；`docs/evaluation/2026-12-17-layered-eval.json` 已刷新含 `scoring_table` 层。
- **新增/扩展回归**：`tests/test_scoring_table.py`（跨页价格分 1 项）；`tests/test_scoring_requirements.py`（抽取合并、多包目录/矩阵/分析/缺口隔离、成章含评分标准、未匹配提示 3 项）；`tests/test_cross_section_check.py`（同章多值不报、金额/期限归一、姓名边界、真实冲突仍报、占位/换行前缀、`pricing_check`、`selfcheck_list`）；`tests/test_eval_scoring.py`（一对一/分值/分包/解析表层/golden 校准 4 项）。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **191 passed、4 skipped**；`ruff check backend tests scripts`、`node --check frontend/web/{workspace,app,api}.js` 通过；隔离基线库分析 API 三端点仍 200（旧库只读，展示未匹配旧要求项与分组小计）。PostgreSQL 集成测试本轮未跑（4 skipped 原样保留），真实模型三样例、浏览器点击验收未重跑；旧标书需重建目录/矩阵才会把历史评分项替换为 canonical 评分项。

## 2026-12-17 02:09：第八轮资产管理迁移兼容状态同步与幂等修复

- **迁移兼容状态同步**：SQLite v11→v12 `_ensure_asset_state_columns` 与 PostgreSQL `b08_0004` 在回填 `review_status`／`enabled`／`validity_status` 时同步写入兼容 `status` 投影；旧库 `active` 且已过期或非法日期的证书迁移后直接为 `status=expired`、`usable=false`，不再残留在启用列表筛选条件中。
- **已升级数据库幂等纠正**：SQLite 启动初始化检测到三列已存在时执行 `_sync_asset_status_projection` 条件更新；`assets._refresh_all_expired` 在到期候选更新后追加一次组织范围兼容状态投影修复，列表按 `status=active`／`status=expired` 筛选前即恢复一致；PostgreSQL 已运行旧版 `b08_0004` 的数据库也通过运行时刷新修复。
- **新增／扩展回归**：v11→v12 回填用例增加 `active + 2020-01-01` 旧行断言迁移后 `status=expired`，非法日期 `active` 旧行断言 `status=expired`，并模拟旧版 v12 遗留错位行再次初始化后纠正；新增 `test_list_repairs_legacy_expired_status_projection` 验证手工把过期资产 `status` 改回 `active` 后启用列表不命中、过期列表命中且 `usable=false`。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **165 passed、4 skipped**；隔离 `postgres:17-alpine` 容器（`127.0.0.1:15433`，非超级用户 `bid_test` 具备 `CREATEDB`／`CREATEROLE` 并拥有空库 `bid_test_ci`，未触碰既有容器／业务库）设置 `BID_TEST_DATABASE_URL` 全量 **169 passed**；验证后已移除隔离容器。`ruff check backend tests scripts`、`node --check frontend/web/{workspace,app,api,legacy-session}.js`、`git diff --check` 通过。
- **未覆盖／限制**：未重跑真实模型、真实 OCR／MinerU 与浏览器点击验收；组织级刷新调用次数仍为每次项目资产列表／证据查询触发，未做大规模锁等待压测；非法未来日期仍由单资产读取／更新路径纠正。

## 2026-12-17 01:20：第七轮资产状态维度独立联动与过期语义统一

- **状态维度独立**：`_resolve_asset_state` 中标记 `status=expired` 仅将 `validity_status` 设为 `expired`，保留 `review_status`／`enabled`；停用仅将 `enabled=False`，草稿／待审核仅更新 `review_status`，不再隐式改写其他维度；`status=active` 保留显式审核通过／启用动作。`_is_usable` 统一由 `review_status=approved`、`enabled`、`validity_status=valid` 与合法未过期日期共同决定。
- **创建／更新语义统一**：创建时显式 `status=expired` 不再因未来到期日变成 `active`／`valid`，统一初始化为 `validity_status=expired`；更新路径维持人工过期标记优先。
- **自然过期刷新收窄**：`_refresh_all_expired` 从“读取组织全部带日期资产＋Python 逐行判断”改为单条条件 `UPDATE`，仅处理 `validity_status!='expired'` 且到期日早于当前 UTC+8 业务日期的候选行，同时同步兼容 `status` 投影；远期有效资产不受影响。
- **新增回归**：草稿标记过期保留 `draft`／`enabled=false`，仅补未来日期仍不可用，显式启用后可用；创建与更新 `expired + 2030-01-01` 返回一致；自然过期回归增加远期有效资产不被误刷新断言。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **164 passed、4 skipped**；隔离 `postgres:17-alpine` 容器（`127.0.0.1:15433`，非超级用户 `bid_test` 具备 `CREATEDB`／`CREATEROLE` 并拥有空库 `bid_test_ci`，未触碰既有容器／业务库）设置 `BID_TEST_DATABASE_URL` 全量 **168 passed**；验证后已移除隔离容器。`ruff check backend tests scripts`、`node --check frontend/web/{workspace,app,api,legacy-session}.js`、`git diff --check` 通过。
- **未覆盖／限制**：未重跑真实模型、真实 OCR／MinerU 与浏览器点击验收；`list_for_project` 仍会触发一次条件刷新语句（所在写事务未变），大规模资产量／高并发锁等待尚未压测；非法未来日期由单资产读取／更新路径纠正。

## 2026-12-17 01:10：第六轮状态一致性与证据查询优化

- **人工过期标记与自然过期状态统一**：`_resolve_asset_state` 仅在到期日实际变化、显式 `status=active` 恢复或 `status=expired` 标记时重算 `validity_status`，普通编辑／重复相同到期日／停用／草稿／待审核切换保留人工过期标记；`_refresh_expired`、`_refresh_all_expired` 及 SQLite v12／PostgreSQL `b08_0004` 回填统一按业务日期维护所有状态的 `validity_status`，同时保留 `review_status`、`enabled` 与兼容 `status` 投影，不再把草稿／待审核投影成 `expired`。
- **成章证据按章节查询**：新增 `responses.list_for_section` 按 `section_id`／`section_key`／标题包含关系查询关联矩阵行，`collect_evidence` 不再调用全量 `list_for_bid`，标题匹配与检索回退逻辑保持不变。
- **新增／扩展回归**：新增人工过期后仅改标题、重复相同日期、停用仍过期及显式恢复／真实改期可恢复；模拟业务日期跨过到期日后验证 `disabled`／`draft`／`pending_review` 的 `validity_status=expired` 且审核／启停状态不变；SQLite v11→v12 回填用例扩展覆盖停用／草稿／待审核／非法日期旧行；批量生成性能用例断言不调用 `list_for_bid` 且每章调用 `list_for_section`。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **162 passed、4 skipped**；隔离 `postgres:17-alpine` 容器（`127.0.0.1:15433`，非超级用户 `bid_test` 具备 `CREATEDB`／`CREATEROLE` 并拥有空库 `bid_test_ci`，未触碰既有容器／业务库）设置 `BID_TEST_DATABASE_URL` 全量 **166 passed**（含 `b08_0004` 回填与 SQLite v12→PostgreSQL 离线迁库校验）；验证后已移除隔离容器。`ruff check backend tests scripts`、`node --check frontend/web/{workspace,app,api,legacy-session}.js`、`git diff --check` 通过。
- **未覆盖／限制**：未重跑真实模型、真实 OCR／MinerU 与浏览器点击验收；`b08_0004` 回填逻辑为原地修正（尚未生产切流），已运行旧版 v12 的 SQLite 由下一次 GET／列表刷正在线纠正，无需重建表。

## 2026-12-17 00:58：第五轮后续优化（资产状态拆分／章节快照查询／跳过原因）

- **资产状态维度拆分**：SQLite platform v12／Alembic `b08_0004` 为 `enterprise_assets` 增加 `review_status`、`enabled`、`validity_status` 并回填；`status` 保持兼容投影。无到期日期过期资产可停用且保留 `validity_status=expired`，再次启用仍需合法未过期日期；附件字段确认同步三维度；新增 `test_sqlite_v11_asset_state_migration_backfills_dimensions` 验证旧库回填与幂等，原有过期／清空日期／组合状态回归复跑通过。
- **章节快照按章查询**：`responses.list_response_snapshots` 仅查轻量字段并支持 `section_id`；批量任务计划阶段一次取全量，执行阶段每章仅查询当前章节。新增 `test_batch_generation_queries_response_snapshots_per_section` 断言执行期间查询均带章节条件且覆盖全部目标章节。
- **跳过原因细分与展示**：完整快照冲突细分 `response_changed`／`response_unlinked`／`response_added`／`human_finalized`，写入事务冲突携带对应原因；前端任务摘要与批量章节状态展示中文原因统计。新增 `test_batch_overwrite_reports_new_linked_response_as_response_added`；原有人工响应变化、退出终态、解除关联与生成期间冲突回归同步断言新原因。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **160 passed、4 skipped**；隔离 `postgres:17-alpine` 容器（`127.0.0.1:15433`，非超级用户 `bid_test` 具备 `CREATEDB`／`CREATEROLE` 并拥有空库 `bid_test_ci`，未触碰既有容器／业务库）设置 `BID_TEST_DATABASE_URL` 全量 **164 passed**（含 `b08_0004` 升级、SQLite v12→PostgreSQL 离线迁库逐列校验）；验证后已移除隔离容器。`ruff check backend tests scripts`、`node --check frontend/web/{workspace,app,api,legacy-session}.js`、`git diff --check` 通过。
- **未覆盖／限制**：未重跑真实模型、真实 OCR／MinerU 与浏览器点击验收（前端仅语法检查，跳过原因展示未做浏览器验收）；历史脏资产若已丢失过期依据无法回填还原；`status` 继续作为兼容投影保留。

## 2026-12-17 00:45：第四轮审查边界问题回归

- **修复范围**：① 无到期日期的 `expired` 资产在未提供合法且未过期到期日期前，不允许把状态改为 `expired` 以外的值（含 disabled／draft／pending_review／active），防止先停用丢失唯一过期标记后再启用；编辑其他字段或保持 expired 不受影响，提供合法未来日期可恢复或先停用再启用；② 批量生成计划目标新增 `planned_response_snapshots`，保存章节全部关联响应行（不限状态）的 `id/response_status/updated_at`；`overwrite=true` 新任务执行前预检与最终写入事务均要求当前完整快照与计划一致，同一响应退出终态（如改为 missing_material）、解除关联、删除、更新或新增关联行都按 `human_finalized` 跳过；旧任务继续按 `allowed_human_finalized_snapshots`／`allowed_human_finalized_ids` 兼容。
- **新增回归**（5 条）：`test_enterprise_assets.py` 1 条（无到期日期过期资产直接启用与停用均 400，编辑标题保持 expired 不可用，携带合法未来日期转 disabled 后可再启用）；`test_section_history_and_jobs.py` 4 条（排队后 responded→missing_material 或解除章节关联均跳过且正文为空；生成期间上述两种变化均在写入事务被拦截）。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **157 passed、4 skipped**；在隔离 `postgres:17-alpine` 容器（`127.0.0.1:15433`，非超级用户 `bid_test` 具备 `CREATEDB`／`CREATEROLE` 并拥有空库 `bid_test_ci`，未触碰既有容器／业务库）上设置 `BID_TEST_DATABASE_URL` 运行全量 pytest **161 passed**（含 4 项 PostgreSQL 集成测试）；验证后已移除隔离容器。`ruff check backend tests scripts`、`node --check frontend/web/{workspace,app,api,legacy-session}.js`、`git diff --check` 通过。
- **未覆盖／环境限制**：未重跑真实模型、真实 OCR／MinerU 与浏览器验收（本轮无前端、模型或迁移改动）；本轮为短期状态约束，尚未拆分资产启停与有效期判断模型；历史已停用且清空到期日的存量资产仍无法还原原始过期依据；`overwrite=true` 完整响应快照对任何关联响应行更新（含备注等刷新 `updated_at`）保守跳过。

## 2026-12-17 00:24：第三轮审查边界问题回归

- **修复范围**：① 过期资产基于原始状态约束有效期，原到期日非空时禁止通过 `clear_expires_on` 或 `expires_on=""` 清空（无论目标状态，含 disabled／draft），避免停用后再启用绕过校验；保留过期日期停用后再次启用仍要求合法未过期日期；② 批量生成计划目标保存人工终态响应快照 `allowed_human_finalized_snapshots`（`id/response_status/updated_at`），执行前与写入事务核对状态及更新时间，同 ID 决策变更或记录更新均按 `human_finalized` 跳过，旧任务继续按 id 列表兼容；③ MinerU 锚点记录首个命中文本块下标，非首页页首块未匹配时在上一页游标与锚点之间插入未知页边界，未匹配前序内容不再归到上一页。
- **新增回归**（5 条）：`test_enterprise_assets.py` 1 条（过期资产清空＋停用、空字符串清空均 400，停用后直接启用仍 400，合法未来日期恢复）；`test_section_history_and_jobs.py` 2 条（排队后同一响应 responded→waived 记 `human_finalized`、生成期间同一响应行决策变化被写入事务拦截）；`test_platform_capabilities.py` 1 条（部分匹配页页首未知边界与第 2 页标记位置）；`test_asset_parsing.py` 1 条（部分匹配页全链路字段／证据块页码为 `None`）；同时将第一轮“清空过期资产到期日返回 200”的旧断言更新为 400 拒绝并保留原日期。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **152 passed、4 skipped**；在隔离 `postgres:17-alpine` 容器（`127.0.0.1:15433`，非超级用户 `bid_test` 具备 `CREATEDB`／`CREATEROLE` 并拥有空库 `bid_test_ci`，未触碰既有容器／业务库）上设置 `BID_TEST_DATABASE_URL` 运行全量 pytest **156 passed**（含 4 项 PostgreSQL 集成测试）；验证后已移除隔离容器。`ruff check backend tests scripts`、`node --check frontend/web/{workspace,app,api,legacy-session}.js`、`git diff --check` 通过。
- **未覆盖／环境限制**：未重跑真实模型、真实 OCR／MinerU 与浏览器验收（本轮无前端、模型或迁移改动）；历史上已被旧版本清空到期日的存量资产无法恢复原始过期依据，本轮仅阻止新的清空操作丢失依据。

## 2026-12-17 00:10：第二轮审查边界问题回归

- **修复范围**：① `get_section_state` 改为单条 SQL 同时读取章节正文与 `MAX(version)`，关闭两次查询之间的并发快照窗口（`get_bid_version` 的章节也附带 `version_no`）；② 过期资产基于数据库原始状态校验，`clear_expires_on=true` 与 `status=active` 组合、仅 `status=active` 或使用过去日期均无法激活过期证书（400），合法未来日期才能恢复；③ 批量生成计划时固化 `planned_version`，`overwrite=true` 排队期间的人工编辑在 Worker 写入时以 `SectionVersionConflict` 跳过（`section_changed`）；④ 计划时记录 `human_finalized_at_plan` 与 `allowed_human_finalized_ids`，显式覆盖仅放行计划快照已存在的人工终态响应行 id，排队后新增的人工确认仍按 `human_finalized` 跳过；⑤ MinerU 未能锚定的页插入 `<!-- page:unknown -->` 边界，下游字段抽取、证据切块与章节 `page_start/page_end` 遇到该边界重置为未知，不再继承上一页。
- **新增回归**（7 条）：`test_section_history_and_jobs.py` 3 条（`get_section_state` 单语句快照断言、`overwrite=true` 排队期间人工编辑保护、计划前已人工响应章节显式覆盖放行与生成期间新增人工确认拦截）；`test_enterprise_assets.py` 1 条（过期资产组合更新与无有效日期激活拦截，非过期资产清空到期日保持 active）；`test_platform_capabilities.py` 1 条（未匹配页输出未知页边界）；`test_asset_parsing.py` 2 条（未知边界后字段／切块页码为 `None`；MinerU 未匹配页全链路进入资产字段与证据块页码为 `None`）。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **147 passed、4 skipped**；在隔离 `postgres:17-alpine` 容器（`127.0.0.1:15433`，非超级用户 `bid_test` 具备 `CREATEDB`／`CREATEROLE` 并拥有空库 `bid_test_ci`，未触碰既有容器／业务库）上设置 `BID_TEST_DATABASE_URL` 运行全量 pytest **151 passed**（含 4 项 PostgreSQL 集成测试）；验证后已移除隔离容器。`ruff check backend tests scripts`、`node --check frontend/web/{workspace,app,api,legacy-session}.js`、`git diff --check` 通过。
- **未覆盖／环境限制**：未重跑真实模型、真实 OCR／MinerU 与浏览器验收（本轮无前端、模型或迁移改动，HTTP 行为由 TestClient 覆盖）；`docs/samples/README.md` 行尾双空格为 Markdown 硬换行，保留不改。

## 2026-12-16 23:25：审查问题专项修复回归

- **修复范围**：① 成章写入在事务内校验章节历史版本号（`SectionVersionConflict`），批量任务记 `section_changed` 跳过，单章接口 409；② 资产 `issued_on/expires_on` 严格校验 `YYYY-MM-DD`，无法确定有效期时 `expired` 不会恢复 `active` 且 `usable=false`（兼容历史脏数据）；③ 批量任务每章执行前与最终写入事务内重新检查 `responded/waived`（`human_finalized`）；④ 幂等重放先按项目＋幂等键查已有任务并核对 `options.request`，完成后重放返回原任务、异参 409，`request_hash` 不再依赖随状态变化的 targets；⑤ MinerU 页码改为连续多文本块联合匹配，歧义或低置信度页保留未标记。
- **新增回归**（9 条）：`test_section_history_and_jobs.py` 5 条（生成期间人工保存不覆盖且记 `section_changed`、单章接口冲突 409、排队后与生成中人工确认均跳过 `human_finalized`、完成后同键重放返回原任务且异参 409、Worker 租约丢失恢复后不重复写已生成章节）；`test_asset_parsing.py` 1 条（过期证书确认未知／非法到期日 400，清空到期日仍 `expired/usable=false`，合法未来日期可恢复）；`test_enterprise_assets.py` 1 条（创建／更新非法到期日 400 与历史脏数据不可用）；`test_platform_capabilities.py` 2 条（目录与正文重复标题不串页、单块歧义页保持未标记）。
- **自动化结果**：SQLite 全量 `python -m pytest -q` **140 passed、4 skipped**；启动 Docker Desktop 后，在隔离 `postgres:17-alpine` 容器（`127.0.0.1:15433`，非超级用户 `bid_test` 具备 `CREATEDB`／`CREATEROLE` 并拥有空库 `bid_test_ci`，未触碰既有容器／业务库）上设置 `BID_TEST_DATABASE_URL` 运行全量 pytest **144 passed**（含 4 项原跳过 PostgreSQL 集成测试）；验证后已移除隔离容器。`ruff check backend tests scripts`、`node --check frontend/web/{workspace,app,api,legacy-session}.js`、`git diff --check` 通过。
- **未覆盖／环境限制**：未重跑真实模型、真实 OCR／MinerU 与浏览器验收（本轮无前端、模型或迁移改动，HTTP 行为由 TestClient 覆盖）；上一轮审查提到的 `docs/samples/README.md` 行尾双空格为 Markdown 硬换行，保留不改。

## 2026-12-16 23:04：MinerU 结果包页级元数据补齐与扫描件页码复验

- **改动**：`backend/bid_agent/infrastructure/mineru.py` 下载并解压 MinerU 结果包后读取 `*_content_list.json`（兼容 `*_content_list_v2.json`）的 `page_idx` 与文本块，向 `full.md` 注入 `<!-- page:N -->` 物理页码标记（1-based；页首为标题时标记置于标题行之后，避免被切到上一章节）；`mineru_parse_document` 等函数新增可选 `page_number_offset`，`mineru_parallel_pages` 按页段起点偏移标记绝对页码。`backend/bid_agent/parsing/normalize.py` 的 `preprocess_bid_markdown` 在清理页眉页脚后，若页正文以 Markdown 标题开头，将页码标记保留在该标题之后，保证章节切分与块页码正确。缺失或损坏的 `content_list` 仍按原 Markdown 返回。
- **新增回归**：`tests/test_platform_capabilities.py` 3 项（content_list 页码注入且不被正文提前出现的同名词误导、v2 格式与 `page_number_offset` 及 `output_dir`、损坏 content_list 回退原文）；`tests/test_section_split.py` 1 项（预处理后页码标记留在标题所在章节，章节 `page_start/page_end` 为 1/2）；`tests/test_asset_parsing.py` 1 项（MinerU 标题后页码标记经章节切分进入资产字段 `source_refs.page=2` 与证据块 p.1／p.2）。SQLite 全量 `python -m pytest -q` 为 **131 passed、4 skipped**；`ruff check backend tests scripts` 通过。
- **真实 MinerU 扫描件复验**：复用 `.tmp-e2e/mineru-scan-20261216/run_scan_e2e.py` 的隔离 API＋Worker＋2 页纯图片 PDF（文本层 `[0, 0]`，`parse_method=mineru_vlm`）。本机 fake-ip DNS 仍阻断 MinerU CDN 下载，仅在验收 Worker 子进程外挂临时 DoH CONNECT 代理；任务 **12.1 秒成功**，5 个字段（证书编号 `CN-SCAN-ISO9001-2026-0099`、持证单位、颁发机构、发证日期 `2025-01-01`、有效期至 `2028-12-31`）的 `source_refs.page` 全部由 `null` 变为 **2**，结果 warnings 不再包含“部分解析器未提供准确物理页码”，确认块页码与标题分类均正确。验收后隔离 API／Worker／代理已退出，未改动业务库。
- **未覆盖／限制**：页码注入依赖按页取首个可匹配文本行与 Markdown 行做精确／前缀匹配；若某页在 `content_list` 中无文本（纯图页）或全部文本无法匹配，则该页不注入标记，后续能匹配的页仍可定位；未对复杂跨页表格、公式块与 `page_ranges` 直接调用（非并行）做真实页码复验；验收用 DoH 代理与临时脚本不提交，正式环境仍依赖正常 DNS 或可访问 MinerU 的网络。

## 2026-12-16 21:38：资产解析工作台浏览器验收、真实模型附件成章与扫描件 MinerU 验证

- **真实浏览器验收**：在 `.tmp-e2e/browser-20261216/` 启动隔离 API＋Worker＋静态/`/api` 反向代理（单用户模式），使用内置浏览器打开 `workspace.html`（视口 471×678）：进入「企业资产」填写标题、选择有效状态并上传 2 页 PDF 附件，点击「创建并关联到本项目」后提示已提交解析，卡片先显示「附件解析：解析中」/「解析中…」；轮询后变为「已解析 · 解析器 bid-parser-v2 · 方式 pdfplumber · 字段 0/5 已确认 · 证据块 2」，5 个字段均展示 p.2 摘录。逐项点击确认后字段计数依次变为 1/5…5/5，输入框禁用；对「颁发机构」点击「忽略」显示「已忽略」且计数回到 4/5，再点「确认」恢复 5/5；点击「重新解析附件」显示排队中并禁用按钮，完成后仍保留 5/5 已确认人工值、证据块变为 3（2 条原文块＋1 条 confirmed_field 块）。切到「正文与矩阵」选择「资格证明文件」点击「证据约束生成」，编辑器正文出现 `附件 v1`、`附件证据（p.2）`、`编号 CN-BROWSER-ISO9001-2026-0077` 以及确认字段块，且 `证书编号` 未被清洁为【待补充】。浏览器控制台唯一 error 为资源 404（未定位到业务 API 错误）。
- **真实模型复跑附件证据成章**：在 `.tmp-e2e/real-llm-asset-20261216/` 隔离环境走真实 API＋Worker＋真实模型：PDF 附件 5 字段解析成功（p.2）并逐项确认、同步资产主数据；同时保留一份过期安全生产许可证作为泄漏对照。批量生成 4 章（`use_llm=true`，`planned=4 generated=4 skipped=0 failed=0`）耗时 **43.9 秒**，`expired_cert_leaked=false`、`usable_cert_present=true`、`attachment_label_present=true`、`attachment_quote_page_present=true`；模型生成的「资格证明文件」正文以表格原样保留附件证书编号 `CN-LLM-E2E-ISO9001-2026-0088`、持证单位、机构、发证日期、有效期与认证范围，并注明「依据附件证据 p.2」，同时区分附件封面 p.1 说明；版本来源 `llm_generate`、任务幂等重放同任务与生成后默认跳过校验通过。
- **扫描件 PDF 的 MinerU VLM 验证**：在 `.tmp-e2e/mineru-scan-20261216/` 生成 2 页纯图片 PDF（pdfplumber 文本层字数 `[0, 0]`），以 `parse_method=mineru_vlm` 提交 `asset_parse`。未加代理时两次分别失败于 `mineru.net` 连接超时与 `cdn-mineru.openxlab.org.cn` 下载 SSL EOF（本机 fake-ip DNS 将域名解析到 198.18.0.0/16）；仅在隔离验收脚本的 Worker 子进程外挂验证用本地 DoH CONNECT 代理后，任务 **22 秒成功**并抽出 5 个字段（证书编号 `CN-SCAN-ISO9001-2026-0099`、持证单位、颁发机构、发证日期 `2025-01-01`、有效期至 `2028-12-31`）。但 MinerU 输出块无 `page_start` 且 Markdown 无页码标记，`source_refs.page` 为 `null`，不能定位物理页码；这属于当前 MinerU 解析适配器限制，不是资产字段抽取故障。
- **未覆盖／新限制**：真实模型生成正文仍保留 32 个【待补充】（主要是材料未提供的业绩、人员等事实，属证据不足而非编号被误清）；MinerU 扫描件页码定位待解析适配器提供页码元数据后补齐；验收用 DoH 代理只存在于临时脚本，不代表正式网络环境无需正常 DNS；本次未改业务代码与数据库。

## 2026-12-16 21:15：企业资产附件解析、字段确认与证据引用

- **数据迁移**：SQLite platform v11 新增 `enterprise_asset_parses`、`enterprise_asset_fields`，并在主事务外重建 `jobs`（保留旧 job 行；`document_version_id` 可空；末尾新增 `asset_version_id` FK；重建索引并执行 `foreign_key_check`）。PostgreSQL 新增 Alembic revision `b08_0003`（`down_revision=b08_0002`），`SCHEMA_REVISION=b08_0003`，`postgres_transfer` 源库版本门槛升到 v11。旧 job 行、旧标题／文档解析回归仍通过。
- **新增回归**：`tests/test_asset_parsing.py` 6 项，覆盖：解析任务入队／幂等重放同任务／同版本换幂等键 409；DOCX 解析 5 字段（证书编号、持证主体、颁发机构、发证日期、有效期至）及日期规范化与 `source_refs`；人工确认同步资产主数据；检索命中且需 `asset_version_id`、未关联项目不可检索；成章引用附件证据含 `证书编号：CN-ASSET-2026-0088` 与 `附件 v1` 且不再被清洁为【待补充】；过期资产块不可检索且确认过期日期使资产过期不可用；同版本重解析保留已确认人工值；无权限确认 Forbidden；Worker 分发 `asset_parse`；SQLite v10→v11 重建保留旧 job 行且外键检查通过；块内 `<!-- page:N -->` 标记驱动字段页码与证据块切分。
- **自动化结果**：SQLite 全量 `python -m pytest -q` 为 **126 passed、4 skipped**；隔离 PostgreSQL 17 容器（非超级用户 `bid_test` 拥有全新空库）全量 **130 passed**，包含 `b08_0001`→`b08_0003` 升级、SQLite v11→PostgreSQL 离线迁库逐列校验、运行角色权限；`ruff check backend tests scripts`、`node --check frontend/web/workspace.js`（及 `app.js`）、`git diff --check` 通过。验证后已删除隔离容器，未触碰既有容器与业务库。
- **真实 API＋Worker 端到端验收**：在 `.tmp-e2e/asset-parse-20261216/` 隔离 SQLite 与对象存储上启动真实 `uvicorn` API 与 `python -m bid_agent.worker`，`BID_AUTH_ENABLED=true`，通过 `/auth/login`＋CSRF 调用 API。上传 2 页文本 PDF 证书附件（第 1 页封面、第 2 页证书字段）并关联项目：创建解析任务返回 202（`kind=asset_parse`，同幂等键重放同任务，换 key 返回 409）；Worker 2.5 秒完成（`parse_method=pdfplumber`，`parser_version=bid-parser-v2`，5 个字段，2 个证据块），字段原值、日期规范化值（`2025-01-01`／`2028-12-31`）与 `source_refs` 页码均为 p.2；逐项确认 5 字段后资产证书编号／主体／颁发机构／日期／有效期同步、状态 `active` 且 `usable=true`，项目资产 `parse_status=parsed`、`field_confirmed_count=5`；目录与响应矩阵重建后规则成章，正文含 `附件 v1`、`附件证据（p.2）` 及 `证书编号：CN-E2E-ISO9001-2026-888`，`asset_quote_count=3`。脚本与结果在未跟踪临时目录，不提交。
- **验收发现并已修复的问题**：① 章节级 block 跨页时 `page_start` 只有首页，已改为跟踪块内 `<!-- page:N -->` 标记，字段与证据块均定位到真实页码；② `compose_section_body` 末段无条件把 `证书编号：...` 替换为【待补充】，误伤证据原文与确认字段，已改为按证据语料调用 `scrub_unsupported_facts`，只清洗语料外赋值，并新增回归断言。③ 2 页样例最初每页文本不足 80 字，`parse_method=auto` 按预检走 MinerU 且本机 DNS 无法下载结果包而失败；补足文本层后走本地 pdfplumber，说明短文本 PDF 的自动判定限制。
- **未覆盖**：工作台新增的解析状态／按钮／字段确认交互未做真实浏览器点击验收（仅静态 JS 语法检查与 API 端到端验证）；MinerU 扫描件 PDF 解析与 OCR 字段抽取质量未评测；真实模型成章引用资产附件证据未在本轮重跑（规则成章链路已验证，模型路径仍复用同一证据语料与清洗函数）。

## 2026-12-16 20:57：成章提示词保留已有事实复验

- **改动**：`draft_section_with_llm` 系统提示明确要求材料中已有的证书编号、人员姓名、金额、电话、身份证、日期等事实必须原样沿用，不得改写、删减或写成【待补充】；只有确实没有的信息才写【待补充】。
- **自动化回归**：`tests/test_retrieval_and_evidence.py` 新增提示词断言用例；该文件 `pytest -q` 为 **5 passed**。
- **真实模型复验**：在与 20:52 记录相同的隔离环境与样例（`.tmp-e2e/real-llm-20261216-promptfix/`）重跑 4 章批量生成，任务 `succeeded`，耗时 **27.1 秒**，`generated=4, skipped=0, failed=0`；幂等重放同一任务、默认范围重跑返回 400、过期资产未泄漏均保持通过。有效证书编号 `CN-TEST-ISO9001-2026-001` 在「资格证明文件」正文中出现 3 次（响应内容、可用企业材料、响应小结），不再被写成【待补充】；4 章占位总数从 49 降到 34，正文长度分别为 1389／356／1629／336 字。
- **未覆盖**：工作台浏览器点击验收与 `use_llm=true`＋`overwrite=true` 组合仍未覆盖。

## 2026-12-16 20:52：真实模型批量章节生成验收

- **环境**：隔离 SQLite（`.tmp-e2e/real-llm-20261216/storage`）与独立对象存储，启动真实 `uvicorn` API 和 `python -m bid_agent.worker` Worker 进程，`BID_AUTH_ENABLED=true`；通过真实 `/auth/login`＋CSRF 会话调用 API；模型使用 `.env` 的硅基流动 `deepseek-ai/DeepSeek-V4.1-Flash`。未触碰 `storage/`、PostgreSQL 或既有容器。
- **样例**：1 个 DOCX、9 条已确认要求（资格 3／商务 1／技术 3／评分 2）、2 个关联资产（1 个有效 ISO 9001 证书、1 个已过期安全生产许可证）；目录 8 章；批量任务选 4 章（资格证明文件、商务响应、技术响应与实施方案、技术方案完整性（20.0分）），`use_llm=true`、`scope=empty_or_mapped`。
- **结果**：任务 `succeeded`，耗时 36.2 秒；`planned=4, generated=4, skipped=0, failed=0`；Worker 日志 4 次真实模型 HTTP 200 调用；8 条 `section_generating` 进度事件带逐章 message（每章「正在生成」「已处理」各一条）。幂等键重放返回同一任务；任务完成后按默认范围再提交返回 400（已有实质正文 4 章）。4 个章节版本均为 v1、`change_source=llm_generate`、`job_id` 指向该任务；生成正文长度分别为 1998／336／707／540 字，占位合计 49 处；过期资产编号未出现在任何正文中，有效证书编号出现在「资格证明文件」正文的附件索引中。
- **真实模型质量观察**：有效证书编号 `CN-TEST-ISO9001-2026-001` 没有保留在「3.1 可用企业材料」的证书编号处，而被模型写成【待补充】，随后才在附件索引中出现；当前系统提示对「材料已有编号应原样沿用」强调不足，存在过度保守丢失已有证据的问题（未发生编造）。商务响应、技术方案完整性等章节占位较多，符合当前证据只含要求元数据、未解析资产附件正文的现状。
- **未覆盖**：未做工作台浏览器点击验收（批量生成按钮、历史对比与恢复 UI）；未在 `.env` 指向的 PostgreSQL 实例上重跑；未验证 `use_llm=true` 与 `overwrite=true` 组合（仅规则路径有自动化覆盖）。
- **复现材料**：验收脚本、隔离库与生成结果位于 `.tmp-e2e/real-llm-20261216/`（未跟踪临时目录，不提交）。

## 2026-12-16 16:07：PostgreSQL b08_0002 与全量回归复核

- 本机 Docker 引擎可用（Docker 29.9.3）。未触碰既有容器或业务库，单独启动隔离 `postgres:17-alpine` 容器（`127.0.0.1:15433`），创建非超级用户 `bid_test`（`CREATEDB`／`CREATEROLE`）及其拥有的空库 `bid_test_ci`。
- 首次运行 **122 passed、1 failed**：新增 `test_sqlite_v10_migration_is_idempotent_and_backfills_history` 在 PostgreSQL 测试模式下未固定 SQLite 上下文，`init_platform_schema(path)` 实际走了 PostgreSQL。已在该用例内 monkeypatch `db_connection.DATABASE_URL=''`，使其无论套件运行在哪种数据库模式都操作临时 SQLite 文件。
- 重建空测试库后，PostgreSQL 全量 `python -m pytest -q` 为 **123 passed**，包含此前跳过的 4 项真实 PostgreSQL 集成测试：Alembic `b08_0001`→`b08_0002` 升级、SQLite v10→PostgreSQL 离线迁移 dry-run／apply 逐列校验、损坏对象／未停写／非空库拒绝、运行时角色可写业务表但不可改 schema。确认 `b08_0002` 在 PostgreSQL 17 上可执行，`bid_section_versions` 列顺序与 SQLite v10 一致。
- 注意事项：PostgreSQL 测试夹具要求每次运行使用该测试角色拥有的**全新空库**；同一库重复执行会因上一轮测试数据残留（如 `writer_ops`）触发唯一约束失败，不是产品缺陷。测试完成后已删除隔离容器。
- 未覆盖：工作台批量生成／历史对比／恢复仍未经浏览器点击验收；真实 LLM 批量生成未调用。

## 2026-12-16 15:54：章节历史版本与批量生成任务

- **数据迁移**：SQLite `platform_migrations` 升至 v10（新增 `bid_section_versions`，对已有正文的章节回填 `version=1`、`change_source=migration_backfill`）；PostgreSQL 新增 Alembic revision `b08_0002`（`down_revision=b08_0001`），`SCHEMA_REVISION=b08_0002`，`postgres_transfer` 源库版本门槛改为 v10。迁移幂等与非法 `change_source` 被 CHECK 约束拒绝由单测覆盖。
- **新增回归**（`tests/test_section_history_and_jobs.py` 11 项）：保存章节生成版本、重复保存不产生版本；恢复历史版本生成新版本并撤回审查批准／重新打开 check，重复恢复无变更；viewer 只读、恢复被拒、跨项目与错配版本 404；批量生成跳过已有实质正文与人工 `responded` 行（占位草稿可作为空章节生成）；幂等键重放复用任务、同标书活动任务冲突返回 409；单章异常被隔离并在结果中记录，后续批次只补空章节；`overwrite=true`＋`use_llm=true` 覆盖生成且版本来源为 `llm_generate`；逐章取消返回 `cancelling` 并可由既有 fail 路径收口为 `cancelled`；Worker 分发 `section_generation`；Alembic head 与 `SCHEMA_REVISION` 一致；导出 DOCX 只含当前正文、不含历史快照。
- **结果**：SQLite 全量 `python -m pytest -q` 为 **119 passed、4 skipped**（2026-12-16）。4 个跳过项仍为需 `BID_TEST_DATABASE_URL` 的真实 PostgreSQL 集成测试；本机 Docker 引擎不可用，**未在 PostgreSQL 上实际执行 b08_0002 迁移**。`ruff check backend tests scripts` 通过；`node --check frontend/web/*.js` 通过。
- **未覆盖**：未用真实浏览器点击验证工作台新增的批量生成按钮、章节历史抽屉、版本对比与恢复交互；未调用真实 LLM 做批量章节生成（模型路径通过 monkeypatch 覆盖）；未在 PostgreSQL 集成环境重跑全量 119 项。
- **已知限制**：`jobs.document_version_id` 仍为 NOT NULL，章节生成任务绑定标书版本关联的招标文档版本，未关联文档版本的标书版本会被 400 拒绝；同一标书版本同一时间只允许一个活动生成任务；`overwrite=true` 的批量任务重试／重跑会重新覆盖全部目标章节；批量生成结果只记录章节版本与占位数量，不自动重跑失败章节，需再提交一批（空章节会自然被再次选中）。

## 2026-12-16 14:56：LLM 用量统计补齐与 MinerU 下载重试

- `LLM_Invoke` 的 `think_json`、`athink`、`athink_json` 现调用 `_record_usage`；流式路径（`think`／`athink`／`astream`）逐块取 `usage` 并跳过 `choices` 为空的尾块。
- `mineru._download_markdown_from_zip` 改为通过 `_download_bytes` 下载：`requests.RequestException` 与 429／500／502／503／504 退避重试，最多 3 次；404 等客户端错误立即失败。
- 新增测试：`test_llm_usage_is_recorded_for_json_and_async_calls`、`test_llm_async_stream_tolerates_usage_only_chunk`、`test_mineru_download_retries_transient_failures`、`test_mineru_download_does_not_retry_client_errors`。
- 结果：SQLite 全量 **108 passed、4 skipped**；`ruff check backend tests scripts` 通过。
- 未覆盖：未重跑真实 MinerU 下载（本机代理 fake-ip DNS 阻断），未单独验证流式调用在真实供应商下返回 usage 的行为。

## 2026-12-15 01:00：真实全链路走通（解析→精抽→目录→成章→审查→导出）

- 环境：本机隔离 SQLite（`BID_STORAGE_DIR=.tmp-e2e`）、`uvicorn` 单进程 API + 数据库轮询 Worker，`BID_AUTH_ENABLED=false`，使用 `.env` 真实模型凭据。
- **MinerU 解析**：上传 `02-anhui-shuili-wenxianxitong.pdf` 后任务进入 `parsing`，最终 `failed`/`parse_failed`，原因是下载结果包时 `cdn-mineru.openxlab.org.cn` SSL EOF——即本机代理 fake-ip DNS 导致，与上一节单次调用结论一致；容器与正常 DNS 环境不触发。为继续验证业务链，改用本地可解析的 DOCX。
- **链路结果**（海关总署包2 DOCX，173 KB）：解析成功 → 规则抽取 50 条 → LLM 精抽任务 `succeeded`（82 秒，最终 67 条要求）→ 要求闸门通过 → 目录生成（10 章、`bid_99c522...`）→ 前两章由模型真实撰写（首章 4699 字，其余因已有正文按 `overwrite` 规则拒绝覆盖）→ 响应矩阵重建 → 合规审查 `compliance-v3` 产出 34 条发现（32 条高风险）→ 备注强制批准 → 备注强制通过检查闸门 → 导出任务 `202` 排队并由 Worker 执行 `succeeded`。
- **导出产物**：`bid_99c5225f9abd4737b85293246e760acb-full.docx`，45,066 字节，SHA-256 `23ba0cc4…1e721`，`PK` 文件头；python-docx 读出 677 个非空段落、10 章标题，89 处「待补充」占位（未起草的 8 章与证据缺口）。
- **观察**：`athink`（异步）未累加 token 用量，图片分析与异步精抽的成本统计会显示 0；闸门在「有高风险发现」与「已批准」同时存在时，仍要求显式 `force_skip_high_risk` + 备注才能通过，行为与实现一致。
- **未覆盖**：未跑 MinerU 扫描件 OCR 模式；导出未开启 `convert_pdf`；其余 8 章未起草，导出内容含占位符，不能视为可投付成品。

## 2026-12-15 00:45：真实 LLM／MinerU／OCR 联调

- **LLM**：用 `.env` 的硅基流动凭据调用 `deepseek-ai/DeepSeek-V4.1-Flash`，一次极短请求返回“可用”，用量 67 token（prompt 35／completion 32），说明密钥、地址、模型名与网络均有效。
- **MinerU**：用 `mineru_parse_document_file` 真实上传 `docs/samples/02-anhui-shuili-wenxianxitong.pdf`，批次状态 `done`，结果包 8.18 MB，`full.md` 为带多级标题、表格标记的完整中文 Markdown，项目概况、预算、包号等正文识别正确。
- **OCR**：本机 venv 原缺 OCR 引擎；按 `requirements/full.lock` 安装 `rapidocr-onnxruntime==1.4.4`、`onnxruntime==1.31.1`、`numpy==1.26.4`、`opencv-python==4.11.0.86`、`protobuf==7.36.2`。对样例 PDF 第 1 页渲染图执行 `_ocr_image`，4.0 秒识别 147 字，标题、项目名称、项目编号 `2024BFAHZ01300`、采购人与代理机构均正确。
- **图片分析链路**：两份样例（DOCX／PDF）均为纯文本件，`extract_document_images` 返回 0，模块按预期早退；另单独用 OCR 文本调用 `_annotate_image`，模型备注准确还原封面页用途与关键字段。
- **环境差异**：本机 DNS 将 `cdn-mineru.openxlab.org.cn` 解析到代理 fake-ip `198.18.0.59`，导致项目内 `requests` 下载结果包 SSL EOF；改用 `--resolve` 指向真实移动 CDN 地址后下载成功。容器／正常 DNS 环境无此问题，属本机网络配置，不是代码缺陷。
- **未覆盖**：未对扫描件执行 MinerU OCR 模式解析（`is_ocr=True`）；未跑完整「上传→解析→精抽→审查→导出」付费链路；`EMBEDDING_API_KEY` 为空，向量检索仍走本地实现。
- 安装 OCR 依赖后 SQLite 全量仍为 **104 passed、4 skipped**。

## 2026-12-15 00:10：本机 PostgreSQL 全量回归 108 passed

- 在隔离栈上临时发布 `127.0.0.1:15432`，创建 `CREATEDB`／`CREATEROLE` 的非超级用户 `bid_test`，并新建其拥有的空库 `bid_test_ci`（不是业务库）。
- `BID_TEST_DATABASE_URL` 指向该空库后，全量 `python -m pytest -q` 为 **108 passed**，与 CI 的 `postgres` job 一致；SQLite 仍为 **104 passed、4 skipped**。
- 过程中修掉一处测试缺陷：`test_runtime_role_can_write_business_but_not_schema` 的清理用 `DROP OWNED BY 应用角色`，要求当前角色是该角色成员。CI 的测试账号恰好是超级用户所以一直通过；非超级用户测试账号会报 `permission denied to drop objects`。现改为先 `GRANT ... TO CURRENT_USER`、再 `DROP OWNED`、`REVOKE`、`DROP ROLE`，使文档声明的 CREATEDB／CREATEROLE 角色即可跑通。
- 另一处使用陷阱：把 `BID_TEST_DATABASE_URL` 指向业务库会因 `alembic_version` 权限失败；夹具需要由测试角色拥有的空库，因为它会自己执行 `upgrade()`。已写入 `AGENTS.md`。

## 2026-12-14 23:55：本机 Docker + PostgreSQL 全栈实测

- 开启虚拟化后在本机以 `docker compose -p bid-agent-localverify -f compose.yaml -f compose.postgres.yaml` 启动隔离栈（端口 `18089`，独立数据卷），未触碰既有项目与数据卷。
- 结果：`postgres`、`api`、`worker`、`web` 全部 **healthy**，一次性 `migrate` 容器 **Exited 0**；`/api/ready` 返回 `{"status":"ready","database":"postgresql"}`，`/api/health` 返回 ok，`GET /` 200 并加载 `workspace.js`。
- 期间发现：仅用 `compose.yaml`（不带 PostgreSQL overlay）启动时 api 会因 `.env` 里的 `DATABASE_URL` 指向 `postgres` 主机而反复重启。这是本机环境与部署方式不一致，不是代码缺陷；按 README/部署手册同时带上 overlay 即正常。
- 未覆盖：本地未跑 PostgreSQL 回归测试（测试依赖宿主可达的测试库与 CREATEDB 角色，本轮由 CI 的 `postgres` job 承担）；未做浏览器点击、未调用真实 LLM／MinerU。

## 2026-12-14 23:39：CI web 容器健康检查修复

- 运行 `49321545141`：`postgres` **success**，确认 `ON CONFLICT (id) DO NOTHING` 修复了 PostgreSQL 语法失败；`test` 的 pytest、Ruff、JS 语法、Compose config 均通过，仅 `docker compose up --wait` 失败。
- 失败日志显示 api 与 worker 已 healthy，`container bid-agent-web-1 is unhealthy`。根因是 CI 用的 `nginx:1.31.3`（Debian 变体）缺少 `wget`，而 `compose.yaml` 默认摘要对应 `1.31.3-alpine`。
- 已把 CI 的 `NGINX_IMAGE` 改为 `docker.io/library/nginx:1.31.3-alpine`，并给前端健康检查加上 `curl` 回退。带该环境变量的 `docker compose config --quiet` 与 `git diff --check` 通过。
- 未在本机构建容器（虚拟化未开启），容器级复验依赖后续 GitHub Actions。
- **远端复验通过**：运行 `49324548365`（提交 `37774f1`）结论为 **success**，`postgres` 与 `test` 两个 job 全绿；`test` 的容器步骤 `docker compose up -d --build --wait` 成功，`/healthz` 与 `/api/ready` 探活均返回成功。

## 2026-12-14 23:24：GitHub Actions 数据库语法与镜像来源修复

- 远端运行 `49318468307` 中，PostgreSQL 日志为 **1 failed、107 passed**：`test_workspace_analysis_reuses_identity_and_replaces_legacy_read_model` 在 `source_documents` 插入处报 `INSERT OR IGNORE` 语法错误。已改为双方兼容的 `ON CONFLICT (id) DO NOTHING`。
- 同一运行的 Docker 步骤已在 pytest、Ruff、JS 语法和 Compose config 通过后，因 `m.daocloud.io` 拉取 Python 基础镜像 TLS 握手超时失败；不是应用健康检查失败。CI 现在显式使用 Docker Hub 官方 Python／Nginx 镜像，部署默认镜像源不变。
- 修复后本地全量 SQLite 为 **104 passed、4 skipped**；Ruff、Web JavaScript `node --check`、带 CI 镜像环境变量的 `docker compose config --quiet`、`git diff --check` 通过。
- 本机 Docker Linux 引擎不可用，未在本地重建镜像或运行 PostgreSQL；两项远端检查需由后续推送实际复验。

## 2026-12-14 20:12：统一分析／后台任务、检索与工作台重构

- 全量 `python -m pytest -q`：**104 passed、4 skipped**；跳过项仍为真实 PostgreSQL 集成测试。新增回归覆盖工作台项目身份与重复分析、统一同步／流式分析编排、结构化单模块降级、图片任务取消、精抽数据库生命周期、导出双重闸门、旧解析幂等摘要兼容、批量检索与索引内容摘要、模型正文日志开关，以及短 DOCX 连续章节保留。
- `ruff check backend tests scripts`、全部 Web／Electron JavaScript `node --check`、`docker compose config --quiet` 均通过。
- 浏览器使用隔离 SQLite 数据目录、独立 API／Worker 和合成 DOCX 实际操作：创建项目、上传、`docx2python` 解析、SSE 事件、查看 5 个规范化章节、规则抽取 6 条要求、逐条确认、证据跳回原文、通过要求闸门、生成 20 章节／100% 评分覆盖目录、运行并批准本地审查、通过后续闸门、提交 202 导出任务并看到成功事件和导出记录。470×678 视口无页面横向溢出，要求证据／编辑区默认收起，浏览器无 JavaScript 运行错误；测试未通过闸门时出现的 400 是预期业务响应。
- 浏览器验收曾复现短 DOCX 只保留前言的问题，定位为连续有正文章节被误判为目录空壳；修复后 `tests/test_section_split.py` **15 passed**，同一文件重新解析恢复资格、商务、技术和评分四章正文，规则抽取由 0 条恢复为 6 条。
- 隔离预览进程、端口、合成文档与数据目录在验收后已清理，未使用或删除既有业务项目数据。
- **未覆盖**：真实 MinerU／LLM／OCR 调用、PostgreSQL 下本轮新增用例、真实 LibreOffice PDF 转换、Docker 镜像重建与容器级 Worker 强杀恢复、生产容量／RTO 和业务签字。本轮浏览器验证不是这些外部能力的上线许可。

## 2026-12-09 17:20：队列改造——移除 Redis／Celery，改数据库轮询 Worker

- `python -m pytest -q`（`BID_AUTH_ENABLED=false`、不指向 PostgreSQL）：**92 passed、4 skipped**；新增 `tests/test_worker_lifecycle.py` 7 项覆盖认领、续租、硬超时、取消、子进程异常退出、失去租约与停机释放。
- SQLite 全量由改造前的 65 passed 增至 92 passed；PostgreSQL 全量仍是改造前的 69 passed，认领并发用例尚未在 PostgreSQL 重跑。
- `ruff check backend tests scripts`、`python -m compileall`、`docker compose config --quiet` 均通过。
- 未覆盖：容器重建后的端到端解析、真实 Worker 强杀后的恢复演练、PostgreSQL 下的同一套认领并发用例。
- 本文件 2026-12-09 之前的 Redis／Celery 相关记录（含“真实队列”“Redis 故障恢复”）属历史验证，对应组件已在本次移除，不再代表当前部署形态。

## 2026-12-01 16:49：闸门、抽取、登录与工作台编辑

`BID_AUTH_ENABLED=false` 下全量 `python -m pytest -q` 为 85 passed、4 skipped。覆盖未批准版本不能导出、占位正文不算已起草、再抽取保留矩阵状态、「是否」模板不再判成否、单点登录不绑定本地密码、无项目身份不能创建企业资产、S3 哈希不一致拒绝缓存、MinerU 401 不算探活成功、精抽不重复启动。`ruff check` 与 `node --check frontend/web/workspace.js frontend/web/api.js` 通过。没有浏览器点击，没有重建容器，没有对真实 S3、OIDC 或 LibreOffice 做联调。

## 2026-12-01 00:48：S3、向量、模板、OIDC、容器内 PDF

`tests/test_platform_capabilities.py`、`test_retrieval_and_evidence.py`、`test_export_templates.py` 共 10 项通过。重建后的 api 容器里 `soffice` 为 LibreOffice 25.2.3.2。未配置 S3 和 OIDC，因此仍走本地对象目录和账号密码。Windows 上从 Python 连接 `docker_engine` 管道仍是 permission denied；脚本会再试另一条管道，交互终端里的 `docker` 命令本身是通的。

## 2026-12-01 00:31：个人安装的运行目标与成章开关

`tests/test_operator_and_generation.py` 4 项通过：恢复点默认 24 小时、恢复时间默认 2 小时，非法值不覆盖已保存选项；材料外的编号、姓名、金额会被换成【待补充】；管理员可重置密码并停用／恢复账号。api／worker／dispatcher／web 已重建为 healthy。没有做生产库切换。对象存储仍是本地卷。

## 2026-12-01 00:20：Flash 精抽与批准绑定补洞

安阳版本用默认精抽（硅基流动 `DeepSeek V4.1 Flash`，请求未再写死厂商）得到 `b07-hybrid-v1` 143 条。必填项仍是概览 9/9（证据 100%）、资格 4/4、废标 3/3。

只改标题、以及批准后变更审查发现，都会把批准打回 pending 并重开 check，导出返回 400。相关 pytest 2 项通过。api／worker／dispatcher／web 已重建为 healthy。

## 2026-12-01 00:14：默认模型改到硅基流动的 DeepSeek V4.1 Flash

展示名 `DeepSeek V4.1 Flash` 在硅基流动上解析为 `deepseek-ai/DeepSeek-V4.1-Flash`，地址 `https://api.siliconflow.cn/v1`。重建 api、worker、dispatcher、web 后，容器环境与该解析一致，一次短对话返回 200，回复 `OK`。已发布的 `/workspace.js` 精抽请求厂商为 `siliconflow`。`tests/test_api.py::test_model_selection_does_not_mutate_environment` 通过。没有重跑整份安阳精抽。

## 2026-12-01 00:10：安阳精抽 401 是厂商不匹配

同一把 `LLM_API_KEY` 请求 `https://api.deepseek.com` 与 `/v1` 的模型列表、对话接口均为 401。容器内没有 HTTP 代理，密钥字符形态正常。同一密钥请求 `https://api.siliconflow.cn/v1/models` 返回 200，账号下有 `deepseek-ai/DeepSeek-V4.1-Flash` 与 `deepseek-ai/DeepSeek-V4-Pro`。工作台精抽请求写死 `llm_vendor=deepseek`，因此会打到 DeepSeek 官方并被拒绝。

改用硅基流动的 `DeepSeek-V4-Pro` 对安阳版本 `dv_ba82450d859646aa9a98021a682409f0` 做 `b07-hybrid-v1`：142 条。黄金标注必填项为概览 9/9（证据 100%）、资格 4/4、废标 3/3。可选的合同期限仍未命中，与既有混合快照一致。

## 2026-11-30 23:51：重建容器后复核正文变更与批准

`docker compose -p bid-agent -f compose.yaml -f compose.postgres.yaml up -d --build --wait` 成功。api、worker、dispatcher、web 已换成含「正文变更使批准失效」的镜像；postgres 与 redis 未重建。`/api/ready` 仍为 `postgresql`，六个常驻服务 healthy，migrate 退出。

对安阳验收项目 `prj_baf62ce856734a9aa3ca558dbd218558` 的技术章节追加一句正文：`approvals_revoked=1`，`check_reopened=true`，审查批准从 approved 回到 pending，check 闸门不再通过，导出返回 400，原因是合规审查闸门未通过。该项目现在需要重新批准并再次通过 check 才能导出。没有调用付费模型。

## 2026-11-30 20:31：安阳样例在已运行的 PostgreSQL 栈上验收

Docker Desktop 启动后，本仓库 Compose 项目 `bid-agent`（`compose.yaml` + `compose.postgres.yaml`）六个服务为 healthy。网页入口 `http://127.0.0.1:8080`，`/api/health` 为 ok，`/api/ready` 为 `postgresql`。api 与 worker 里 `LLM_API_KEY`、`LLM_MODEL_ID`、`LLM_BASE_URL`、`MINERU_API_TOKEN` 均有值；没有打印密钥。运行中的 API 镜像是 `bid-agent-api:local`，创建于 2026-11-18，不含同日稍后才写入工作区的「正文变更使批准失效」改动。

样例为 `docs/samples/01-anyang-zhengwu-yunwei.pdf`。上传、自动解析成功（248 个章节，Markdown 约 10 万字），规则抽取 `b07-rule-v2` 共 131 条。对照黄金标注：概览 9/9、资格 4/4、废标 3/3。随后确认条目、通过要求闸门、生成目录（20 个章节，评分项 14）、保存技术章节、重建响应矩阵（117 行）、规则审查（74 条发现，高风险已带备注关闭）、批准、通过 check、导出 DOCX（41203 字节，文件头为 ZIP）。项目 `prj_baf62ce856734a9aa3ca558dbd218558`。没有调用付费 LLM，没有做浏览器点击。其余 5 份样例没有黄金标注，本轮没有逐份重跑。

Windows 上用 Python 子进程执行 `docker info` 仍然是 `permission denied`（管道 `dockerDesktopLinuxEngine`）。同一终端里直接执行 `docker info` 可以得到 29.9.3。因此没有用 `scripts/backup_data.py` 做会停服务的备份。

## 2026-11-30 15:57：审查批准与章节正文绑定

不依赖 Docker。改正文后，同一标书版本已批准的审查任务回到 pending，check 闸门重新打开；未重新批准不能再通过 check，也不能导出。原文再保存不失效。重新批准并再次通过 check 后，导出 DOCX 含改后正文。审计日志有 `review.approval_revoked`。

本机 `.env` 里 `BID_AUTH_ENABLED=true`，直接 `pytest` 会 401。设置 `BID_AUTH_ENABLED=false` 后：`tests/test_bid_pipeline.py`、`tests/test_export_templates.py`、`tests/test_retrieval_and_evidence.py` 共 **11 passed**。上述改动文件 `ruff check` 通过，`node --check frontend/web/workspace.js` 通过。没有跑全量 pytest，没有启动 Compose，没有浏览器点击。

下方 2026-11-18 记录里的「审查批准与后续正文修改的绑定问题」指的是当时那一轮没有改；本节之后，该绑定已有回归。生产切流、业务签字、Windows 备份脚本访问 Docker 命名管道仍未做。

## 2026-11-18 19:21：PostgreSQL 切流实现与独立恢复验收

本节是当前增量结果；下方 2026-11-02／11-06 记录保留为历史。没有迁移用户生产数据，也没有发布远程服务。仓库当前无 `.env` 或本地业务数据库，实际生产源库、目标部署与维护窗口仍待明确。

| 当前检查 | 结果与范围 |
|---|---|
| PostgreSQL 全量 pytest | **69 passed**，Python 3.11.16，独立 PostgreSQL 17；同一套业务回归覆盖新旧业务、事务、任务与权限 |
| SQLite 全量 pytest | **65 passed、4 skipped**；跳过的 4 项为真实 PostgreSQL 迁移／账号权限测试 |
| 离线迁移 | 临时独立库验证 dry-run 回滚、正式导入、全部业务表行数／摘要、原件哈希、FTS 重建、事件序列继续递增、源库字节不变 |
| 失败边界 | 非空目标、缺少停写声明、损坏原件、字段漂移拒绝；已插入数据随事务回滚；既有报告拒绝覆盖；断连报告不宣称已回滚 |
| 应用账号 | 业务写入成功；public 建表／Alembic 修改失败；正常再次授权成功；已有 DDL 或版本表写权限时拒绝复用；实际 API 环境中 owner URL／密码为空 |
| 搜索契约 | 知识库、项目、企业资产英文关键词大小写检索保持一致；旧分片 PostgreSQL 走 pg_trgm 与既有关键词评分 |
| 最终容器与 HTTP 链路 | Python 3.12 后端镜像重建；六个常驻服务 healthy，migrate 退出 0；登录、上传、幂等解析、真实 Redis／Celery 消费、要求确认、目录／正文、矩阵、审查、DOCX 下载及正文检查通过 |
| Linux 备份脚本 | `backup_data.py` 在 Linux helper 中实际停止演练业务服务，dump + storage + manifest，恢复此前服务；`drill_recovery.py --expect-db` 验证 3 个文件哈希及 dump 标识通过 |
| 备份实际恢复 | 将脚本产物恢复至第三个独立项目／新数据库／新卷；重新授权应用账号并启动全栈；`verify_postgres_rollout.py --verify-state` 验证原件 SHA-256、导出 SHA-256、解析结果 ID 与 DOCX 正文一致 |
| 静态与部署配置 | Ruff、前端／Electron 全部 JS `node --check`、默认与 PostgreSQL overlay 的 Compose config 通过 |

独立环境：回归数据库容器 `bid-agent-pg-verify-20261118`（本机 55438）；端到端 `bid-agent-pg-rollout-20261118`（18097）；此前直接 PowerShell 恢复演练 `bid-agent-pg-restore-20261118`（18098）；脚本产物恢复 `bid-agent-pg-script-restore-20261118`（18099）。仅合成文档，关闭 LLM／MinerU，不调用付费模型。交付时保留 18097 演练服务运行，其余上述测试环境已停服、保留数据卷。测试角色需要 CREATEDB／CREATEROLE，禁止使用生产库。复现入口均已加入仓库；本地 `.work` 环境文件、ID 状态与备份不是交付依赖，重跑应使用自己的独立项目和测试配置。

后端最终构建基于 Python 3.12 镜像摘要 `sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b`；PostgreSQL 镜像固定摘要见 `compose.postgres.yaml`。测试仍有 1 条既有 Starlette／httpx 弃用提示。GitHub Actions 新增 PostgreSQL job，本次未运行远程 CI。

**未覆盖／阻断**：真实业务数据迁移、3 个脱敏项目人工验收、生产容量／锁等待／RTO 指标、HTTPS／监控告警／异地备份签字未完成；本轮未重做浏览器 UI 验收。Windows Python 子进程访问 Docker 命名管道仍被拒绝，本机备份脚本全程执行未通过；Linux 脚本和 Windows 直接 PowerShell 同等流程通过。审查批准与后续正文修改的绑定问题属于另一个上线缺口，本轮未改动。没有把小规模恢复成功当作整产品上线许可。

操作步骤与回滚界限见 [B08](implementation/b08-postgres.md)。

---

日期：2026-11-02。以下结果在本次 B01–B06 改造提交前取得，未发布远程服务。Docker 联调使用独立 Compose 项目 `bid-agent-verify`、本机端口 18089 和独立命名卷，样本均为合成文档。本轮新增及修改的测试文件、冒烟和流程验证脚本按要求保留在本地，不包含在本次提交中；34 项结果对应本地完整测试集。

## 已通过的检查

| 验证 | 结果与实际范围 |
|---|---|
| Python 3.12 回归 | **34 passed**；隔离临时 SQLite，不访问用户数据、不调用付费模型 |
| 旧接口兼容 | 原 25 条业务路由仍在 OpenAPI；原项目、知识库、检索、生成回归通过 |
| 新原件与版本 | 字节级下载、SHA-256、重复内容复用、v1／v2 不覆盖、跨项目关系拒绝 |
| 文件边界 | 无效格式、空文件、超限、存储路径穿越、原件缺失与哈希不一致 |
| 任务事务 | 幂等提交、同键不同请求冲突、outbox 插入失败整体回滚 |
| 执行与事件 | 本地 DOCX／PDF 统一结构、重复投递不重复执行、游标补读、终态 SSE |
| 故障单元测试 | 旧租约不能覆盖新尝试、取消／重试、重试上限、超时错误脱敏、发布租约过期和消息丢失补偿 |
| 权限单元测试 | owner／viewer／陌生用户，下载／任务／事件权限，CSRF、旧接口不可绕过、退出后 401 |
| Docker 构建 | 默认 Python 3.12 后端镜像成功；固定 DaoCloud Nginx 摘要前端镜像成功 |
| Compose 运行 | api／web／redis／worker／dispatcher **全部 healthy**；非 root、只读根文件系统、命名卷条件下运行 |
| HTTP 与 Nginx | 首页、新旧 JS／CSS、健康检查、认证状态、OpenAPI 通过；`nginx -t` 通过 |
| 真实队列 | `verify_workflow.py` 通过 HTTP → SQLite outbox → Redis → Celery → 结果落库，幂等返回同一任务，单次尝试完成 |
| 容器重建 | 对五个服务执行 `--force-recreate` 后，原件哈希、版本记录、解析结果 ID 与正文仍一致 |
| Redis 故障 | 停止测试 Redis 后提交解析仍返回 202，状态 queued；启动 Redis 后自动完成，无需重新提交 |
| Worker 故障 | 12,000 段合成 DOCX 进入 running 后 SIGKILL Worker；启动后等待 60 秒租约恢复，**attempts=2**，有 recovered 事件、完整末段和唯一最终结果 |
| 浏览器完整流程 | Chrome／Playwright 操作创建项目、上传 v1／v2、下载比对哈希、刷新恢复历史、查看结果、Markdown 下载、旧工具交接；无 JS 页面异常 |
| 窄屏 | 390×844 视口下项目／版本正常显示，无横向溢出 |
| Docker 登录页面 | 认证启动创建管理员；管理员登录、创建用户／项目成员、viewer 禁用写操作和旧工具、退出后 401 |
| 冷备份 | `backup_data.py` 停止 web／dispatcher／worker／api，复制后恢复此前服务；逐文件 SHA-256、SQLite integrity_check、2 个版本及 2 条结果验证通过 |
| 静态检查 | Ruff 配置项 F821／F822／F823／E9、所有 Web／Electron JS 的 `node --check`、Compose 配置与 `git diff --check` 通过 |

pytest 有一条 Starlette 关于未来 TestClient 推荐 `httpx2` 的弃用提示，不影响 34 项通过结果。当前测试依赖仍用 httpx。

## 构建记录与镜像

最终默认前端镜像已经统一更新为以下 DaoCloud 固定摘要，实际 Nginx **1.31.3**：

```text
m.daocloud.io/docker.io/library/nginx@sha256:4a73073bd557c65b759505da037898b61f1be6cbcc3c2c3aeac22d2a470c1752
```

后端基于 `m.daocloud.io/docker.io/library/python:3.12-slim`，本次构建解析到：

```text
sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159
```

Redis 使用 `m.daocloud.io/docker.io/library/redis:7-alpine`。应用镜像为 `bid-agent-api:local` 与 `bid-agent-web:local`；API／Worker／Dispatcher 共用后端镜像，避免重复构建同一标签。

最初 Nginx 1.28 镜像层持续停滞，已停止该构建并切换为已有 DaoCloud 固定摘要。Python 包索引曾短暂返回无可用版本，之后又遇到读取超时；确认依赖存在后，为构建加入 pip 缓存挂载、120 秒超时与 5 次重试，后端成功构建。上述失败属于排错记录，不是最终部署仍被阻塞。

## README 页面与终端

- `docs/images/workspace-overview.png`：1440×1100 的真实工作台截图，包含演示项目、版本列表、已完成任务。
- `docs/images/workspace-result.png`：实际解析结果区域截图，展开各章节；并非设计效果图。
- 页面截图使用“智慧园区运维服务采购”合成 DOCX：第一版部署周期 30 日，第二版 45 日；下载与结果验证使用同一文件。
- Windows／Linux 启动脚本增加 READY 横幅，只有 Compose 健康等待成功后打印，地址从实际端口映射读取。Windows 实际运行成功，Linux 脚本通过容器内 `sh -n` 检查；`.gitattributes` 保持 shell 脚本 LF 行尾。
- 本机 8080 端口无法绑定，已将本机 `.env` 的 `BID_HTTP_PORT` 设为 18089。最终默认项目 `bid-agent` 的五个服务全部 healthy，启动脚本退出码 0，READY 横幅显示 `http://127.0.0.1:18089/`。README 摘录此次输出，省略动态列；新部署模板仍默认 8080。
- 独立 `bid-agent-verify` 验证容器已关闭，测试数据卷保留；当前运行的是默认 `bid-agent` 项目。截图为前述独立测试环境中的合成示例，默认项目不会自动导入这些演示数据。

## 本地验收命令记录

以下保留本轮实际使用的命令，其中测试和验证脚本的本轮改动未提交。新检出版本请按实施说明使用页面及容器健康检查验收，不能直接据此复现全部 34 项本地测试。

```bash
python -m pytest -q
ruff check backend tests scripts
docker compose config --quiet
docker compose up -d --build --wait --wait-timeout 180
python scripts/smoke_test.py
python scripts/verify_workflow.py
docker compose exec web nginx -t
docker compose ps
```

容器重建持久化：

```bash
python scripts/verify_workflow.py --keep-project --state-file .work/workflow-state.json
docker compose up -d --force-recreate --wait --wait-timeout 180
python scripts/verify_workflow.py --verify-state .work/workflow-state.json
```

本地 `verify_workflow.py` 仅依赖 Python 标准库。启用认证时通过环境变量 `BID_VERIFY_USERNAME`／`BID_VERIFY_PASSWORD` 使用测试管理员。默认脚本会删除自己的项目记录；验证状态文件时需保留该项目。故障注入仅在独立测试部署执行，不能直接对正在使用的业务服务停机。

## B07 样例召回（2026-11-03）

在默认 Compose（`127.0.0.1:8080`，五服务 healthy）上，对既有项目「安阳政务信息化运维」已成功解析版本 `dv_ebbbf68f3e8049b78161c121e07b50d8`（job `job_abbd92d378944561984dc74d3c5931f4`，本地 pdfplumber）执行：

```bash
curl -sS -X POST "http://127.0.0.1:8080/api/v1/document-versions/dv_ebbbf68f3e8049b78161c121e07b50d8/requirements/extract" \
  -H 'Content-Type: application/json' -d '{}'
python scripts/eval_requirement_recall.py \
  --golden docs/samples/golden/01-anyang-zhengwu-yunwei.json \
  --base-url http://127.0.0.1:8080 \
  --version-id dv_ebbbf68f3e8049b78161c121e07b50d8
```

结果快照见 [samples/golden/01-anyang-zhengwu-yunwei.recall.json](samples/golden/01-anyang-zhengwu-yunwei.recall.json)（`b07-rule-v2`）：

| 指标 | 结果 |
|---|---|
| 草稿条数 | 137（overview 14／qualification 22／rejection 16／technical 60／scoring 15／commercial 10） |
| 概览必填召回 | **9/9（100%）**；命中条证据率 **100%** |
| 资格条款召回 | **4/4（100%）**（「信用中国」跨 qualification＋rejection 检索） |
| 废标条款召回 | **3/3（100%）** |
| v2 修复点 | 下一行「时间：」写入开标／截标时刻；联合体等短值用标签线索挂证据；列表默认按当前 `EXTRACTOR_VERSION` 过滤 |
| 仍存缺口 | technical 草稿噪声偏大；可选「合同期限」字段不稳定；仅安阳单样本 |

这是**单样本规则抽取草稿验收**，不能替代方案中 ≥98% 资格／废标目标或多样本业务签字。

### 工作台要求清单 UI（同日）

重建 `bid-agent-web:local` 后，在 `http://127.0.0.1:8080/workspace.html`：

- 安阳项目已解析版本出现「要求清单」按钮；查看成功任务后自动加载 137 条（概览默认 14）。
- 「抽取／刷新」、六类页签、跳原文、确认／驳回可用；实测将「项目名称」确认为 `confirmed`（API 复核）。
- 截图：`docs/images/workspace-requirements.png`。

### B07 LLM 精抽联调（2026-11-03 14:50）

配置硅基流动 `LLM_API_KEY` 后，对同一安阳版本执行 `use_llm=true`（模型 `Qwen/Qwen3-8B`）：

- 约 **84s** 完成；落库 `extractor_version=b07-hybrid-v1`，137 条。
- 黄金召回：概览 9/9、资格 4/4、废标 3/3（与 rule-v2 同档）；快照见 `docs/samples/golden/01-anyang-zhengwu-yunwei.hybrid.recall.json`。
- 实现注意：避免 SiliconFlow `json_schema` 长挂起，精抽改为普通 chat JSON；`LLM_TIMEOUT=300`。

### 投标闭环骨架（2026-11-03 23:53）

单元／API（隔离临时库，无外部模型）：

- `test_json_repair`：fence／think 标签／正文内嵌 JSON。
- `test_score_coverage`：评分矩阵行与目录覆盖率。
- `test_bid_pipeline`：未开闸门拒建目录；开 requirements → 保存 `bid_version` → 审查 findings → 开 check → 导出 DOCX（PK 头）并鉴权下载；MinerU 状态只读。

未覆盖：真实业务样例端到端截图、LibreOffice PDF、LLM 审查实调、工作台浏览器回归。

### B11 章节正文保存（2026-11-04 23:47）

- `test_bid_pipeline` 扩展：保存目录后 outline 闸门自动通过；`PATCH` 章节正文后 `GET` 可恢复；可选通过 generate；导出 DOCX 含正文锚点文本。
- `test_section_seed_placeholder_and_reject_overwrite`：空章填入【待补充】；无 overwrite 时拒覆盖。
- 未覆盖：工作台浏览器回归截图、章级历史快照、LLM 成章。

### B13 响应矩阵（2026-11-04 23:55）

- 全链路：重建矩阵 → PATCH 为 responded → 审查 → 导出；DOCX 含「缺失材料与待办清单」。
- `test_response_matrix_preserves_manual_status`：waived 在重建后保留。
- 未覆盖：工作台矩阵面板浏览器截图、一对多章节映射、企业材料自动匹配。

### B15 审查审批（2026-11-05 00:15）

- 全链路：开放高风险时 check 闸门 400 → 逐条带备注闭环 → 批准审查任务 → 通过 check → 导出；审计日志含 `review.*`。
- `test_high_risk_decision_requires_notes_and_blocks_check`：豁免无备注 400；`force_skip_high_risk` + 备注可强制通过。
- 未覆盖：工作台审批浏览器截图、多级会签、跨项目审计检索。

### B09 企业资产（2026-11-05 00:20）

- `test_expired_asset_not_usable_and_flagged_in_review`：过期自动 `expired`／`usable=false`；有效资产可上传版本并关联；`usable_only` 过滤；审查发现含过期标题。
- `test_usable_only_list_excludes_draft_and_disabled`：草稿／停用不进入可用列表。
- 未覆盖：工作台资产面板截图、多组织隔离、资产全文／向量检索。

### B14 导出模板（2026-11-05 00:24）

- `test_builtin_templates_and_section_filter`：技术／商务分册章节过滤。
- `test_docx_structure_has_toc_page_numbers_and_dark_cover`：暗标封面隐藏投标人；含目录／页码／缺项附录。
- `test_export_templates_api_and_template_export`：模板列表与 PDF 能力探测。
- 未覆盖：LibreOffice 实转 PDF（环境依赖）、人工视觉黄金样本签字、自定义模板上传。

### B10／B12 检索与证据成章（2026-11-05 00:35）

- `test_search_requires_project_access_and_returns_hits`：重建索引 → 搜索命中 → Recall@K=1.0（自洽用例）。
- `test_generate_section_from_evidence_marks_placeholders`：规则成章正文含【待补充】／不编造声明。
- 未覆盖：持久向量索引、人工标注多样本评测集业务签字、LLM 成章、工作台检索 UI 截图。

### B16／B08 骨架（2026-11-05 00:35）

- 脚本就位：`drill_recovery.py`（备份清单哈希）、`drill_capacity.py`（健康延迟）、`sqlite_inventory.py`；文档见 `docs/operations/drills.md`、`docs/implementation/b08-postgres.md`、`deploy/postgres/schema_v1.sql`。
- 未覆盖：独立环境完整切流恢复、生产 RTO／容量目标签字、Alembic 生产迁移与 PostgreSQL 写路径切换。

### 解析降噪五件套（2026-11-06 00:25）

- `test_section_split`：页脚预处理、TOC 去重、前附表行不切章、表格 meta 注释 roundtrip。
- `test_parse_strategy`：表密 PDF 在 Docling 可用／不可用时的 auto 路由。
- `test_parse_version_blocks`：`bid-parser-v2` 产出 `type=table` 且保留 bbox；`title_path`→`section_path`。
- 全量 `pytest` **51 passed**；`ruff` 通过。
- 未覆盖：Compose 重建后对安徽样例重跑的浏览器截图；MinerU 版面 JSON→章节 bbox；跨页复杂表人工视觉签字。

### 解析降噪收口（2026-11-06 00:39）

- 增补：点线 TOC、前附表退出「二、」、行内「前附表」不进附件模式、子树权重去重、文中连续空章栈（含尾随第八章）抑制。
- 全量 `pytest` **54 passed**；`ruff` 通过。
- Compose 重建后安徽样例 `job_58e63c16…`：sections **169**；章序 第一…第八无重复；采购需求前附表 **156** 字且保留「二、货物需求」；页脚 **0**；table blocks **62**。对比 v1（292／页脚98）与 v2 首跑（61／前附表吞 4.7 万字）。
- 未覆盖：浏览器截图；MinerU 章节 bbox。

## 尚未验证／未实施（更新于 2026-12-16）

- 真实 MinerU／LLM／OCR 基础调用与「解析→精抽→目录→成章→审查→导出」全链路已于 2026-12-15 走通，但扫描件 MinerU OCR 模式（`is_ocr=True`）、扫描件识别质量、复杂跨页表格和真实业务样本验收仍未完成；本机代理 fake-ip DNS 会阻断 MinerU CDN 下载，正常 DNS／容器环境尚未复验真实 PDF 的 MinerU 下载。
- full 镜像内的 Docling／Chroma／Embedding／Reranker 推理及模型下载未实测；宿主机 venv 按 `requirements/full.lock` 安装依赖后，RapidOCR 对样例 PDF 首页识别已验证，不等于 full 镜像推理验收。
- 章节级 ParsedDocument 仍通常无 bbox；表格块在 pdfplumber `find_tables` 路径可带框，不等于复杂跨页表已验收。
- 冷备副本可通过 `drill_recovery` 校验清单哈希；完整导入新卷切流与生产恢复／容量目标仍未签字。
- PostgreSQL 正式生产切流、S3 真实桶、独立 PDF Worker、完整标书协同编辑仍属后续。B08／B10／B12／B16 均为草稿骨架或 SQLite 先行能力，不等于方案级全部验收完成。同步模板化 DOCX、闸门、章节、矩阵、审查、资产、关键词检索与证据成章已有 API 回归，不等于人工视觉黄金样本、多级会签、多租户隔离与业务签字。B07 规则／hybrid 精抽、要求清单 UI 与安阳单样本召回已有记录，不等于方案级字段验收完成。旧分析长请求仍未迁入可恢复后台任务；LLM 精抽与导出已于 2026-12-14 迁入数据库任务并由同一 Worker 执行，但容器级 Worker 强杀恢复未做。
- 账号找回／重置、成员撤销、统一业务审计、企业级多租户与生产安全加固尚未完成；单点登录已有可开关的 OIDC 实现，但尚未用真实身份提供商联调。独立账号管理页面仍未提供，成员权限分配走接口。
- Electron 安装包未构建。GitHub Actions 已执行并通过（2026-12-15 运行 `49351618742` 的 `postgres` 与 `test` 均绿；之后新增回归仅在本地通过，最新推送结果以工作流页面为准）。CI 保留仓库原有回归、静态检查、Compose 启动和直接 HTTP 健康检查，不依赖未提交的验证脚本。
- `b08_0003` 与 SQLite platform v11 已于 2026-12-16 在隔离 PostgreSQL 17 容器上复核（PostgreSQL 全量 130 passed，SQLite 当时 126 passed、4 skipped；此后新增解析回归后 SQLite 为 131 passed、4 skipped；2026-12-16 专项修复后 SQLite 为 140 passed、4 skipped，并在隔离 PostgreSQL 17 容器上复跑全量 **144 passed**（含 4 项 PostgreSQL 集成测试）；2026-12-17 第二轮边界加固后 SQLite 为 **147 passed、4 skipped**，隔离 PostgreSQL 17 容器全量 **151 passed**；第三轮边界加固后 SQLite 为 **152 passed、4 skipped**，隔离 PostgreSQL 17 容器全量 **156 passed**；第四轮边界加固后 SQLite 为 **157 passed、4 skipped**，隔离 PostgreSQL 17 容器全量 **161 passed**；第五轮资产状态拆分与查询／原因优化后 SQLite 为 **160 passed、4 skipped**，隔离 PostgreSQL 17 容器全量 **164 passed**；第六轮状态一致性与证据收集按章查询修复后 SQLite 为 **162 passed、4 skipped**，隔离 PostgreSQL 17 容器全量 **166 passed**；第七轮资产维度独立联动、过期语义统一与条件刷新后 SQLite 为 **164 passed、4 skipped**，隔离 PostgreSQL 17 容器全量 **168 passed**；第八轮迁移兼容状态同步与幂等投影修复后 SQLite 为 **165 passed、4 skipped**，隔离 PostgreSQL 17 容器全量 **169 passed**）。真实模型批量章节生成已于 2026-12-16 在隔离 SQLite＋真实 API／Worker 上跑通（4 章 36.2 秒，版本来源 `llm_generate` 正确；后续已收紧提示词保留材料已有证书编号并复跑，证书编号出现 3 次）。企业资产 PDF 附件解析／字段确认／规则与真实模型成章引用已于 2026-12-16 在隔离 API＋Worker 上跑通（PDF 第 2 页 5 字段；真实模型 4 章 43.9 秒，资格章节原样保留附件证书编号并引用 p.2，过期证书未泄漏）；资产解析工作台新增交互已完成真实浏览器点击验收；纯图片扫描 PDF 经 MinerU VLM 成功抽取 5 字段，补读结果包 `content_list` 页级元数据后 5 个字段与证据块均已定位到真实物理页码 p.2（验收临时脚本使用本机 DoH 代理绕过 fake-ip DNS 的 CDN 下载阻断）。章节版本与批量生成的前端浏览器点击验收、真实模型引用附件证据后的全章人工质检与 OCR 质量评测仍未完成。仍需保留生产切流、容量与人工验收缺口。

## 三样例业务基线与投标分析视图（2026-12-17 12:08）

- 隔离环境（Windows 11 本机、隔离 SQLite + 对象目录、`.env` 中 `DATABASE_URL` 置空）用真实模型 `DeepSeek V4.1 Flash` 跑完三份样例全链路：安阳服务 PDF（20 章全生成，455.1s，21 次 LLM 调用 95,898 tokens）、安徽货物 PDF（20 章，448.1s，21 次 103,666 tokens）、海关咨询 DOCX（10 章，238.9s，11 次 54,540 tokens）；三份导出 DOCX 成功，占位 120/119/84，三份 tables=0 且无 TOC 域。
- 基线暴露并修复：SQLite 大查询临时文件报 `unable to open database file`（`db_connection.py` 增加 `PRAGMA temp_store=MEMORY`）；样例 1 主流程审查创建 500 后经 `recover_sample.py` 在隔离库补跑审查与导出；LLM usage 统计误记已按 53 条 `[llm usage]` 行重算。
- 新增 `services/scoring_table.py`（规则评分表解析，支持 PDF pipe 表与 DOCX 扁平文本、多包分组、tiers/proofs）：安阳 8 项 100 分、安徽 12 项 170 分（第1包价格分页碎片未捕获）、海关 9 项 100 分；与 golden `scoring_items` 对齐安徽 12/12、海关 9/9。
- 新增只读分析 API `GET /v1/bid-versions/{id}/scoring-analysis|risk-checklist|material-gaps` 与前端「投标分析」视图；隔离库经真实 HTTP 登录端到端验证三样例均 200（安阳 8 项/风险 45/缺口 43，安徽 12/28/38，海关 9/30/30）；`node --check frontend/web/{workspace,app,api}.js` 通过。未做浏览器点击/截图验收，复现步骤见基线报告 §7。
- `compliance-v4` 新增 `cross_section_consistency`（章节 ≥2 且至少两章有正文生效），安阳样例实测报出 1 条 medium（项目名称 2 种写法）；安徽/海关审查仍为旧 `compliance-v3`，期间审查发现不可横向比较。
- 新增 `scripts/eval_layered_baseline.py`、`tests/test_scoring_table.py`、`tests/test_cross_section_check.py`、`tests/test_bid_analysis.py`；新增安徽/海关 golden 并给三份 golden 加 `baseline_slug`；`eval_layered_baseline.py` 实跑生成 `docs/evaluation/2026-12-17-layered-eval.json`；完整报告 `docs/evaluation/2026-12-17-baseline.md`。
- 全量检查：`pytest -q` **177 passed、4 skipped**；`ruff check backend tests scripts` 通过；`node --check` 通过。
- 跳过／阻断：PostgreSQL 全套回归与生产切流、恢复演练（无隔离 PG 实例，按路线留作真实试用门槛）；成章规划与 Word 模板填充（按基线失败分布延后）；扫描件 OCR、真实脱敏企业材料、检索 Recall@K 评测、人工修改量统计、浏览器界面验收（无 Playwright）。

## 真实业务质量验收（一）：质量修复与三样例非强制闭环（2026-12-18 01:50）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md)；运行产物在未跟踪目录 `.tmp-e2e/quality-20261218/`。

- 环境：Windows 11 本机、隔离 SQLite＋对象目录（不触碰默认库）、真实模型 `DeepSeek V4.1 Flash`、开启登录认证；三份样例共用模拟资产（6 可用＋1 过期）。
- 本轮代码修复：`mandatory_star_check` 仅对技术／商务／评分要求、跳过驳回／冲突与内部标题前缀并区分章节级粗要求与真 ★／▲ 缺失；`cross_section_consistency` 跳过日期起始年与业绩表上下文；`evidence_section` 规则拼装去样板占位、LLM 提示仅对真实缺失事实写 `【待补充】` 且不复制多份填空模板；暗标模板按投标人名称与可用资产主体／证书编号脱敏并统计泄漏；Word 表格单元格与缺失材料附录清理 HTML 注释／页标记。
- 首轮三样例全链路（01 476.2s／14 章／30,352 字；02 664.0s／19 章／27,794 字；03 329.7s／15 章／19,275 字）正文 `【待补充】` 合计 **309**（前序基线 546，-43.4%；分样例 163／91／55），占位密度 5.37／3.27／2.85 每千字；首轮审查发现 6 条（1/4/1，前序 12 条；前三项修复后仅剩 02 的 3 条章节级粗要求误报，脚本以 `waived` 带理由处理）；过期资产发现通过删除项目资产关联＋`fixed` 关闭后，三份样例 **`approve`（force=false）与 `check`（force=false）均 200**，四模板（full／technical／commercial／dark_technical）共 12 份导出全部成功且 `force_skip_gate=0`。
- 分册隔离：按 `Heading` 样式比对，三份样例的 technical／commercial／dark_technical 无被排除顶级章节标题泄漏；暗标三份均检测 7 个身份词、`identity_leak_count=0`。
- 发现并修复：首轮 01／02 的 full／technical／commercial 导出残留 PDF 解析器注释（`html_comments` 90/50/40 与 94/38/56）；修复后样例 01 二次重跑四模板 `markdown_leak_count=0`、文本扫描无 `<!--`／`[[page`。
- 样例 01 收紧提示词二次重跑（589.3s，14 章／43,019 字）：正文占位 163 → **63**（1.46/千字），其中「运维方案（15分）」102 → 7；导出占位 full/tech/comm/dark 为 63/21/53/21；首轮审查仅 `expired_asset`，非强制审批／闸门 200/200，暗标 0 泄漏。02／03 未在新提示词下重跑。
- 离线复算：以三份样例已保存数据库运行当前 `checks.py`，`mandatory_star_check=0`、`cross_section_consistency=0`。
- 自动化检查：SQLite 全量 `pytest -q` **243 passed、4 skipped**；`ruff check backend tests scripts`、`node --check frontend/web/workspace.js`、`git diff --check` 通过。
- 未覆盖：PostgreSQL 全量回归与生产切流；真实浏览器／Word 人工视觉验收；真实企业材料与人工逐字修改量统计；02／03 在新提示词与最新校验代码下的完整重跑；扫描件 OCR。

## 真实业务质量验收（二）：复核边界修复与三样例统一重跑（2026-12-18 02:36）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 8 节；运行目录 `.tmp-e2e/quality-20261218/round2/`，指标明细 `round2/quality-metrics.json`。

- 修复复核发现的 2 个 P0＋2 个 P1：`draft_section_with_llm` 拒绝空输出／纯空白／纯 Markdown／仅标题／仅占位符并保留原文与版本（批量计 `failed`）；暗标脱敏改为容忍空格、换行、Markdown 标记的弹性匹配，覆盖封面标题、正文、表格、目录回退、缺失材料附录与文档属性，`inspect_docx_structure` 扫描正文／表格／页眉页脚／文档属性及 `docProps/app.xml`，残留泄漏时在 `build_bid_docx` 与 `bid_export.export_docx` 双重阻断，身份词扩展为项目资产（含停用／过期）＋组织资产库主体／证书编号；`mandatory_star_check` 支持 `1. ★…`、`（一）★…`、`3.2.1 ▲…`、`| 12 | ★ | … |` 等编号前缀并保留符号说明表过滤；`cross_section_consistency_check` 按章节类型（封面／投标函强制参与）、同行显式业绩标签与表头识别历史业绩，不再因下一行出现「业绩证明见附件」跳过真实冲突。
- 额外修复：`clean_internal_markup` 清理未闭合 `<!--…` 与孤立 `-->` 残片（round2 首跑 02 样例 full／commercial 各 2 处注释泄漏），并用最新代码从 round2 数据库重导出 02 四模板，最终 12 份导出 `markdown_leak_count=0`。
- 三样例最新代码统一重跑（真实模型 `DeepSeek V4.1 Flash`、隔离 SQLite、开启认证）：01 571.7s／14 章／37,354 字；02 610.4s／19 章／42,732 字；03 612.8s／15 章／38,504 字；正文 `【待补充】` 合计 **168**（44／57／67；首轮 309，密度 1.42/千字）；三份首轮审查发现均仅 1 条 `expired_asset`（02 的 3 条 mandatory 噪声未再出现），均 `force=false` 审批 / check 返回 200/200；12 份导出 `force_skip_gate=0`、`markdown_leak_count=0`；分册按 `Heading` 比对无跨册泄漏；暗标 8 个身份词 0 泄漏；以 round2 数据库离线复算 `mandatory_star_check=0`、`cross_section_consistency_check=0`。
- 新增离线质量指标脚本 `scripts/eval_quality_metrics.py`（含 4 项单测）：第一轮 → 本轮：必填事实缺失率 18.18% → 17.65%（4/22 → 3/17）；强制要求有效响应率 100% → 100%；无证据事实 39 → 50（每万字 5.04 → 4.22）；重复段落比例 3.36% → 0.46%；空／无效章节 0 → 0；暗标泄漏 0 → 0；自动化流程人工修改比例 0%。
- 自动化检查：SQLite 全量 `pytest -q` **264 passed、4 skipped**；`ruff check backend tests scripts`、`node --check frontend/web/*.js frontend/desktop/*.js`、`git diff --check` 通过。
- 未覆盖：真实企业材料与人工逐字修改量对照；Word 人工视觉与业务内容终审；暗标自然语言变体（简称／曾用名／图片／文本框）与模板页眉自带的身份信息（当前阻断而非自动脱敏）；PostgreSQL 全量回归、真实浏览器与扫描件 OCR。

## 真实业务质量验收（三）：复核二轮五个问题修复（2026-12-18 12:55）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 9 节；复算明细 `quality-metrics-fixed.json`（两轮目录各一份，未入库）。

- **P0-1**：`checks._is_mandatory_marker_item` 不再把 `scoring` 评分规则（「★项条款响应情况（第2包）」）当作具体强制条款；`scripts/eval_quality_metrics.py` 分列 `mandatory_clause_response`（逐条矩阵状态＋文本检查）、`scoring_rules`、`mandatory_clause_extraction`；分母为 0 显示「未检出／无法评估」且 `rate=null`。复算两轮：强制条款总数 0（三样例均未检出），评分规则 30/30，源文 ★／▲ 条款候选 38 条、逐条抽取 0 条、逐条覆盖率 0%、文本命中 22/38（57.89%）；旧 100% 指标作废。
- **P0-2**：`_docx_identity_texts` 遍历 DOCX 包内全部 `/word/*.xml`（默认／首页／偶数页页眉页脚及脚注／尾注／批注／词汇表）并读取 alt-text 属性；回归覆盖普通页眉＋首页页眉页脚＋偶数页页眉页脚 5 处泄漏全部检出。
- **P0-3**：`evidence_section._has_effective_content` 与 `draft_section_with_llm` 共用 `clean_internal_markup`，HTML 注释（含多行）清理后判空并拒绝覆盖，回归验证 `<!--内部备注-->` 输出抛 `ValueError`。
- **P1-1**：新增 `repositories.assets.list_identity_fields()`（无分页）；`_collect_dark_identity_terms` 全量取身份词，身份查询失败抛 `ValueError` 阻断暗标导出；补 510＋条资产与阻断回归。
- **P1-2**：`clean_internal_markup` 有限清理已知截断内部标记，不再跨行吞正文（`前段。 <!--page:20 后段必须保留。` 保留后段），新增 `find_truncated_internal_markers`／`find_internal_markup_residue`；回归覆盖截断标记、孤立结尾与未知未闭合注释残留检测。
- 自动化检查：SQLite 全量 `pytest -q` **274 passed、4 skipped**；`ruff check backend tests scripts`、逐文件 `node --check frontend/web/*.js frontend/desktop/*.js` 通过。
- 未覆盖：未重新调用真实模型、未运行 PostgreSQL 全量回归与 Word 人工验收；条款级 ★／▲ 抽取仍未实现（覆盖率 0%），真实投标交付仍不建议放行。

## 真实业务质量验收（四）：复核三轮四个问题修复（2026-12-18 15:56）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 10 节；复算明细 `quality-metrics-round2-fix.json`（两轮目录各一份，未入库）。

- **P0-1 暗标图片替代文字**：`_docx_identity_texts` 统一扫描 `/word/` 下全部 `.xml`（含 `document.xml`），图片替代文字按属性本地名识别 `descr`／`title`／`alt`（兼容无命名空间）；XML 解析失败、未扫描嵌入 Office 包及扫描函数异常均抛 `ValueError` 阻断暗标导出，不再静默忽略。回归构造正文文本、正文图片替代文字、普通页眉文本／图片替代文字、首页页眉、偶数页页脚共 6 处全部检出，并验证异常阻断 `inspect_docx_structure` 与暗标 `build_bid_docx`。
- **P0-2 HTML 注释空输出保护**：`clean_internal_markup` 单次扫描整体删除完整注释（含 `<!--page:20 内部备注-->`、`<!-- table 内部备注 -->`），已知截断标记仅删除 token 保留正文，未知未闭合 `<!--` 保留给残留检测；`_has_effective_content`、`render_markdown_body`、`_clean_cell` 接入残留阻断；`inspect_docx_structure` 增加 `internal_markup_residue` 统计。回归验证 4 类仅注释／未闭合输出全部拒绝写入。
- **P1-1 抽取覆盖率假阳性**：源文候选按完整规范化条款精确去重（不再前 6 字合并）；逐条覆盖率改为文本匹配成功数 ÷ 源文候选数并新增 `matched_clause_count`。回归验证无关条款覆盖率 0%、共享前缀的两条要求保留且单条命中为 50%。
- **P1-2 评分状态拆分**：`scoring_rule_stats` 拆分草稿覆盖、正式响应、豁免、证据充分率，并传入关联章节与缺失材料。第二轮复算：草稿覆盖 30/30（100%）、正式响应 0/30（0%）、豁免 0/30（0%）、证据充分 2/30（6.67%，分样例 1/8、1/13、0/9）；第一轮证据充分 8/30（26.67%）。
- **两轮指标复算**：常规指标不变（第一轮→第二轮正文 77,421→118,590、占位 309→168、密度 3.99→1.42、必填缺失 18.18%→17.65%、无证据事实 39→50、重复率 3.36%→0.46%、暗标泄漏 0→0）；强制条款均「未检出／无法评估」；源文 ★／▲ 候选由旧口径 38 条修正为 64 条（01/02/03＝1/48/15），逐条抽取 0、匹配覆盖率 0/64（0%）、文本命中 36/64（56.25%）。
- **自动化检查**：SQLite 全量 `pytest -q` **279 passed、4 skipped**；`ruff check backend tests scripts`、逐文件 `node --check frontend/web/*.js frontend/desktop/*.js`、`git diff --check` 通过。
- **未覆盖**：未重新调用真实模型、未运行 PostgreSQL 全量回归与 Word 人工验收；条款级 ★／▲ 抽取落库与来源文档／包号／页码／条款编号映射尚未实现，真实投标交付仍不建议放行；暗标扫描不做图片 OCR 视觉识别，嵌入 Office 包按 fail-closed 阻断。

## 真实业务质量验收（五）：复核四轮五个问题修复（2026-12-18 22:50）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 11 节；本轮只做代码修复、回归测试与两轮已有产物复算，未重新调用真实模型。

- **P0-1 特殊完整注释与标题残留**：`_is_truncated_marker_span()` 仅把标记后换行、独立成行的 `:数字` 页尾当作截断残片，`<!--page:20 内部备注:123-->` 按完整注释整体删除；`draft_section_with_llm()` 拒绝该输出。`docx_export` 封面／章节／大纲／缺失材料标题与表格统一清理并抛错阻断未闭合残留，保存前 `_assert_no_internal_markup_residue()` 扫描全部 `/word/*.xml` 文本与属性做终检。
- **P0-2 暗标嵌入对象与批注／修订作者**：新增 `_assert_safe_docx_package()` 检查原始 OPC zip 的 `embeddings` 路径、扩展名、`[Content_Types].xml` 内容类型与 `.rels` 关系类型（含孤立 zip 条目），`_docx_identity_texts()` 复核包内关系／部件并扫描全部 XML 属性值；构造孤立 `word/embeddings/oleObject1.bin`、OLE 内容类型、外部 `oleObject` 关系均阻断；批注 `w:author` 与修订 `w:ins w:author` 两处泄漏均检出。
- **P1-1／P1-2 条款口径**：取消 `_clause_after_text()` 与去重键 120 字截断，编号剥离仅接受显式分隔符且保护 `10年`／`120日历天`；`source_mandatory_clauses()` 保留来源行号／偏移，`clause_extraction_stats()` 改为最高分候选＋一对一最大匹配，独立统计 `matched_clause_count`／`itemized_coverage_rate` 与宽松的 `text_hit_count`／`text_coverage_rate`。构造前缀包含两条源条款仅抽较长一条：匹配 1/2（50%）、文本命中 2/2（100%）；重复抽取同一较长条款仍只映射 1 条。
- **P1-3 证据充分率更名**：`scoring_rule_stats()` 原 `evidence_sufficient`／`evidence_sufficiency_rate` 改为 `content_material_complete`／`content_material_completeness_rate`（正文及材料完整率），排除 `uncovered`，并注明不等同证据充分；构造 `uncovered`＋泛泛正文＋空缺失列表现为 0/1（0%）。
- **两轮复算**：候选总数仍为 64（01/02/03＝1/48/15），25 条候选文本变化（02 23 条、03 2 条，`120日历天` 已恢复）；常规指标与 `text_hit` 36/64 不变；评分规则正文及材料完整第一轮 8/30（26.67%）、第二轮 2/30（6.67%，分样例 1/8、1/13、0/9），全部评分行仍为 `drafted`、正式响应 0/30、豁免 0/30。
- **自动化检查**：SQLite 全量 `pytest -q` **285 passed、4 skipped**；`ruff check backend tests scripts`、逐文件 `node --check frontend/web/*.js frontend/desktop/*.js`、`git diff --check` 通过。
- **未覆盖**：未重新调用真实模型、未运行 PostgreSQL 全量回归与 Word 人工验收；条款级 ★／▲ 抽取落库与来源文档／包号／页码／条款编号映射尚未实现，逐条覆盖率仍为 0/64；数据库尚无逐条证据引用／来源／评分规则关联，证据充分性仍无法度量，真实投标仍不建议放行。

## 真实业务质量验收（六）：复核五轮六个问题修复（2026-12-18 23:18）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 12 节；本轮只做代码修复、回归测试与两轮已有产物复算，未重新调用真实模型。

- **P0 多行完整注释绕过空输出保护**：`docx_markdown` 拆分宽松解析清理与严格模型／导出清理：新增 `clean_internal_markup_strict()`，闭合的多行注释（如 `<!-- table 内部批注\n:123-->`）整体删除，未闭合标记留给残留检测；`draft_section_with_llm()`／`_has_effective_content()`／正文与封面／章节／大纲／缺失材料标题统一走严格清理，来源表格单元格保留截断恢复但完整注释仍整体删除。构造多行注释回归验证成章拒绝、标题与正文不残留。
- **P1 暗标属性误报**：`_xml_part_identity_texts()` 仅扫描身份语义属性（`author`／`initials`／`lastModifiedBy`／`descr`／`title`／`alt`、对象 `name`），排除 `val`／`pos`／`usb1`／`tint`／`rsid` 等格式数据；`docProps/app.xml` 只扫描 `Company`／`Manager`／`Template`／`HyperlinkBase`／`TitlesOfParts`，跳过固定 `HeadingPairs` 标签；正常文档与空白暗标以 `1000`／`IT`／`AI` 检查泄漏数为 0。
- **P1 同行／跨行条款边界与原始坐标**：`source_mandatory_clauses()` 以同行下一有效 ★／▲ 或表格 `|` 为边界并剥离下一标记前编号，句末后同行未标记编号项切分；`_clause_after_text()` 去掉 90 字限制，改按句末标点／空行／下一结构项判断续行；新增 `clean_internal_markup_with_map()`，`offset`／`line` 映射回原始 Markdown；真实两轮 55/55 候选可回查原文且 0 条含后续标记。
- **P2 关系目标与孤立 XML**：`_raw_docx_package_identity_texts()` 扫描全部 `.rels` 的外部／超链接目标和 python-docx 未暴露的孤立 XML；构造超链接目标与孤立 `word/orphan.xml` 的 `author` 均检出。
- **两轮复算**：源文 ★／▲ 候选由 64 调整为 55（01/02/03＝1/37/17），可回查率 55/55，逐条抽取 0、独立映射覆盖率 0/55（0%），文本命中 30/55（54.55%，分样例 1/1、17/37、12/17）；评分规则正文及材料完整仍为第一轮 8/30（26.67%）、第二轮 2/30（6.67%）；其余常规指标与暗标泄漏 0 不变；两轮 24 份已导出 DOCX 均通过 `inspect_docx_structure` 包预检与解析（暗标模板泄漏计数 0）。
- **自动化检查**：SQLite 全量 `pytest -q` **291 passed、4 skipped**；`ruff check backend tests scripts`、逐文件 `node --check frontend/web/*.js frontend/desktop/*.js`、`git diff --check` 通过。
- **未覆盖**：未重新调用真实模型、未运行 PostgreSQL 全量回归与 Word 人工验收；条款级 ★／▲ 抽取落库与来源文档／包号／页码／条款编号映射仍未实现，逐条覆盖率仍为 0/55；真实证据充分率仍无法度量，真实投标仍不建议放行。

## 真实业务质量验收（七）：复核六轮切分问题修复与条款黄金基准（2026-12-19 00:35）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 13 节；本轮只做代码修复、回归测试、黄金标注与两轮已有产物复算，未重新调用真实模型。

- **P1-1 多级编号污染**：`source_mandatory_clauses()` 的多级编号正则支持 `1.1.31图书`、`1.4 资源典藏`、`3.4 支持` 这类点号数字紧接中文或带空格的编号，并支持 `*4、`／`＊` 前导标记；真实 02 第 1570 行 `1.1.30★… 1.1.31图书…` 只保留 1.1.30，两轮 02 长前缀包含对 11 → 0。
- **P1-2 跨页截断**：新增正文流扫描，剥离 Markdown 表格单元格并把 page／table／mineru 注释作为软断点折叠；02 第 1118–1128 行「…标识的检」＋「测报告扫描件。」与第 2130 行「允许每」＋「日取消预约的次数……」均完整愈合；无软标记表格与真实空行仍保留段落边界。
- **P1-3 独立标记列表格漏检**：新增 `_scan_table_clauses()` 结构化表格扫描，区分同单元格标记＋要求、独立标记列（左／右相邻）、图例／符号表整表跳过、货物名称列产品标签跳过；构造 `| 序号 | 标记 | 技术要求 |`／`| 1 | ★ | 必须提供原厂授权书 |` 现返回 1 条「必须提供原厂授权书」。
- **P2 暗标图表文本漏扫**：`docx_export` 新增 `_collect_chart_string_texts()`，扫描 `c:tx`／`c:strCache`／`c:strLit`／`c:multiLvlStrCache` 上下文的 `c:v` 文本，跳过 `c:numCache`；构造 `c:ser/c:tx/c:v=ExampleCompany` 与 `c:strCache` 两处均计入泄漏（`identity_leak_count=2`），数字身份词 `1000` 不误报。
- **Golden Dataset 与指标**：新增 `docs/samples/golden/{01-anyang-zhengwu-yunwei,02-anhui-wenxianxitong,03-customs-shujuzhili}.clauses.json`（1／25／17 条，共 43 条；含 27 条排除标记与 25 条重复解析标记映射）。`scripts/eval_quality_metrics.py` 按 `baseline_slug` 自动加载 golden，输出 `golden_clause_extraction`（`precision`／`recall`／`completeness_rate`／假阳性与未召回明细）；两轮复算：01＝1/1 完全一致，02 候选 26、命中 25、完全一致 25、1 个假阳性（第 1439 行 ▲ 产品名正文列交错，准确率 0.9615、召回 1.0、完整率 1.0），03＝17/17 完全一致；合计准确率 **0.9773（43/44）**、召回率 **1.0（43/43）**、完整率 **1.0（43/43）**。
- **候选与常规指标**：第二轮源文候选由 55 调整为 44（01/02/03＝1/26/17），44/44 回查原文 ★／▲；`text_hit` 26/44（59.09%，分样例 1/1、13/26、12/17）；强制条款逐条响应仍为「未检出／无法评估」、逐条抽取 0；评分规则草稿覆盖 30/30、正式响应 0/30、豁免 0/30、正文及材料完整 2/30（第一轮 8/30）；常规指标与暗标泄漏 0 不变。
- **自动化检查**：SQLite 全量 `pytest -q` **298 passed、4 skipped**（较上轮 291 增加 7 项：4 个 P1 回归、1 个图表暗标回归、2 个 golden 指标／数据校验回归）；`ruff check backend tests scripts`、逐文件 `node --check frontend/web/*.js frontend/desktop/*.js`、`git diff --check` 通过。
- **未实现／未覆盖**：条款级落库及来源文档／包号／页码／条款编号业务关联仍未实现（golden 已预留 `clause_no`／`package`／`page`／`source_offset` 字段作为下一阶段 v15／`b08_0007` 设计基线），逐条 ★／▲ 响应覆盖率仍为 0/44；未重新调用真实模型、未运行 PostgreSQL 全量回归与 Word 人工验收；真实投标仍不建议放行。

## 真实业务质量验收（八）：复核七轮 3 个 P1／2 个 P2／1 个 P3 修复（2026-12-19 00:56）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 14 节；本轮只做代码修复、回归测试、文档更正与两轮已有产物复算，未重新调用真实模型。

- **P1-1 跨包同文条款去重**：`source_mandatory_clauses()` 只在同一来源区域（偏移差 ≤2000、页码兼容、已知包号一致）内将表格候选与正文候选合并；表格候选之间仅不同表格块且 `row_context` 相同的重复解析副本合并，同表不同行永不合并；新增 `table_start`／`row_index`／`column_index`／`row_context`／`package`（表头包号列）。构造 `| 包号 | 标记 | 技术要求 |` 第 1／2 包同文行返回 2 条，`offset` 不同、`package` 为第1包／第2包；真实 02 候选仍为 26。
- **P1-2 小数参数误切**：新增 `_dotted_number_is_clause_number()`，三段及以上点号编号仍识别，两段编号排除计量单位（`秒`／`个百分点`／`倍`／`米`／`寸`／`个月`／`个工作日` 等）与 0 开头小数；跨行、跨页与句末同行反例均保留 `1.5秒`／`99.9个百分点`，真实 `2.31可自定义…` 与 `1.1.31图书…` 边界仍生效。
- **P1-3 反向标记列漏抽**：`_scan_table_clauses()` 优先按表头识别技术要求列，再从相邻清空列回退并跳过 `无`／`/`／`—`／纯数字／名称列／元数据表头列；构造 `| 序号 | 技术要求 | 标记 | 备注 |`＋`| 1 | 必须提供原厂授权书 | ★ | 无 |` 返回 1 条「必须提供原厂授权书」。
- **P2-1 Golden 归一化与阈值**：`_strip_html_tags()` 只清理显式 HTML 标签／注释，`<10ms`／`>100Mbps` 比较参数保留；候选新增 `plain_text` 在压缩前剥离标签；截断阈值改为 `len(candidate)*5 >= len(golden)*3` 且 ≥6 字，6/11＝54.55% 不命中。
- **P2-2 星号编号换行**：`_NEXT_CLAUSE_LINE_RE` 与新增 `_INLINE_STAR_ITEM_RE` 同步识别 `*4、`／`＊4、`，换行与同行四种变体均只返回「必须提供授权书」。
- **P3 与来源偏移指标**：§13.3 排除标记数字 40 更正为 27（0＋15＋12），测试固化 0／15／12；`golden_clause_stats()`／`aggregate()` 新增 `source_offset_checked_count`／`source_offset_matched_count`／`source_offset_match_rate`，`matched_items` 增加偏移匹配标记，CLI 输出 `offset=匹配/检查`。
- **两轮复算**：第一轮与第二轮一致，源文候选 44（01/02/03＝1/26/17），43 条 golden 全部命中且完全一致，唯一假阳性仍为 02 第 1439 行 ▲，来源偏移 43/43（100%）；`text_hit` 26/44（59.09%）；评分规则草稿覆盖 30/30、正式响应 0/30、豁免 0/30、正文及材料完整第一轮 8/30／第二轮 2/30；常规指标与暗标泄漏 0 不变。
- **自动化检查**：SQLite 全量 `pytest -q` **304 passed、4 skipped**（较上轮 298 增加 6 项回归）；`ruff check backend tests scripts`、`git diff --check` 通过。
- **未实现／未覆盖**：暂缓 SQLite v15／`b08_0007` 条款落库，逐条 ★／▲ 响应覆盖率仍为 0/44；未重新调用真实模型、未运行 PostgreSQL 全量回归与 Word 人工验收；小数参数依赖单位词表，同页紧邻且行上下文完全相同的独立分表无法仅凭文本区分；真实投标仍不建议放行。

## 真实业务质量验收（九）：复核八轮 3 个 P1／1 个 P2 修复（2026-12-19 01:19）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 15 节；本轮只做代码修复、回归测试与两轮已有产物复算，未重新调用真实模型、未运行 PostgreSQL 与 Word 人工验收。

- **P1-1 正文吞掉多包表格**：`source_mandatory_clauses()` 正文—表格去重改为一条正文最多吸收一条表格候选（`consumed_prose`），被吸收表格的已知 `package` 回填给正文；构造正文＋第 1／2 包同文表格行返回 2 条、包号第1包／第2包，单包重复解析仍合并为 1 条，真实 02 候选仍为 26。
- **P1-2 计量单位误伤真实编号**：易作词首的单字符单位（`安`／`年`／`月`／`日`／`元`／`度` 等）只在后接标点／空白／测量后缀（`以上`／`以内`／`内` 等）时算计量单位；`2.31安全要求…`、`。2.31安装调试…`、`2.31年度…`、`2.32元数据…` 均切回「必须提供授权书」；`1.5秒。`、`99.9个百分点以上。`、`1.5年。`、`2.5秒。` 仍完整保留。
- **P1-3 复合表头错抽／漏抽**：新增 `_requirement_header_score()` 区分名称列（`参数名称`）、元数据列、泛要求词与显式要求短语，`技术参数说明` 含要求关键词优先于 `说明`；构造 `| 参数名称 | 标记 | 技术要求 |` 抽「必须低于10ms」，`| 标记 | 技术参数说明 |` 抽「必须提供原厂授权书」，`| 参数 | 标记 | 技术要求 |` 同距离优先 `技术要求`。
- **P2 Golden 同文偏移歧义**：`golden_clause_stats()` 配对排序在文本质量相同后优先 `offset_aligned`；同文 Golden 偏移 10／50、仅偏移 50 候选时匹配 G2、G1 未匹配，来源偏移 1/1（100%），双候选时 2/2。
- **两轮复算**：第一轮与第二轮一致，源文候选 44（01/02/03＝1/26/17），43 条 Golden 全部命中且完全一致，唯一假阳性仍为 02 第 1439 行 ▲，来源偏移 43/43（100%）；`text_hit` 26/44（59.09%）；评分规则草稿覆盖 30/30、正式响应 0/30、豁免 0/30、正文及材料完整第一轮 8/30／第二轮 2/30；常规指标与暗标泄漏 0 不变。
- **自动化检查**：SQLite 全量 `pytest -q` **308 passed、4 skipped**（较上轮 304 增加 4 项回归，专项 32 passed）；`ruff check backend tests scripts`、`git diff --check` 通过。
- **未实现／未覆盖**：暂缓 SQLite v15／`b08_0007` 条款落库与 02 第 1439 行假阳性治理，逐条 ★／▲ 响应覆盖率仍为 0/44；未重新调用真实模型、未运行 PostgreSQL 全量回归与 Word 人工验收；单字符单位后接非测量后缀词（如「1.5度电」）与混合语义新表头仍可能受启发式边界限制；真实投标仍不建议放行。

## 真实业务质量验收（十）：复核九轮 3 个 P1／2 个 P2 修复（2026-12-19 02:07）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 16 节；本轮只做代码修复、回归测试、文档同步与两轮已有产物复算，未重新调用真实模型、未运行 PostgreSQL 与 Word 人工验收。

- **P1-1 跨包行顺序丢失技术要求**：`source_mandatory_clauses()` 改为「表格解析副本去重 → 正文—表格全局质量排序一对一匹配 → 合并并按偏移排序」；匹配按完全一致 > 包含、已知包号一致、文本重合比例、偏移距离排序，且保留更完整文本（表格更长时保留表格候选并吸收短正文）。正文 `★…有效授权证明。`＋第1包长文本（含「及第三方检测报告」）／第2包短文本现保留 2 条，各包实质要求完整；交换表格行顺序结果一致；仅长表格行时保留完整表格文本。
- **P1-2 ★／▲ 标记错误合并**：正文—表格匹配与表格重复解析去重均要求 `marker` 完全一致；正文 ★＋第1包 ▲／第2包 ★ 表格现为第1包 ▲、第2包 ★；仅 ▲ 表格与 ★ 正文不合并。
- **P1-3 带单位技术表头漏抽**：新增 `_strip_header_annotations()`／`_header_label()`，先移除表头括号注解再判定语义；`| 标记 | 技术要求（单位：ms） |`＋`| ★ | 响应时间必须低于10ms |` 现返回「响应时间必须低于10ms」，`技术参数(单位:mm)` 同样生效，`单位（万元）` 仍按元数据处理。
- **P2-1 正文＋重复表格副本重复计数**：先 `_dedupe_table_occurrences()` 合并重复解析副本（同 marker、同 `row_context`、同来源区域、文本重叠，保留更长文本），再与正文一对一匹配；两个重复表格／正文＋一个表格／正文＋两个重复表格均返回 1 条。
- **P2-2 多字符计量单位吞编号**：多字符单位须满足后续边界／测量后缀，弱后缀 `内＋文本` 结合前句是否期待数值与编号连续性判断；`2.31像素要求不低于百万。`、`2.31工作日内须提供服务。` 换行／同行变体均只返回「必须提供授权书」，真实 `1.5秒。`、`99.9个百分点以上。`、`1.5年。`、`2.5秒。` 与「屏幕分辨率不低于 2.31像素。」保持完整。
- **两轮复算**：第一轮与第二轮一致，源文候选 44（01/02/03＝1/26/17），43 条 Golden 全部命中且完全一致，来源偏移 43/43（100%），唯一假阳性仍为 02 第 1439 行 ▲；`text_hit` 26/44（59.09%）；评分规则草稿覆盖 30/30、正式响应 0/30、豁免 0/30、正文及材料完整第一轮 8/30／第二轮 2/30；常规指标与暗标泄漏 0 不变。
- **自动化检查**：SQLite 全量 `pytest -q` **313 passed、4 skipped**（较上轮 308 增加 5 项回归，专项 37 passed）；`ruff check backend tests scripts`、`git diff --check` 通过。
- **未实现／未覆盖**：暂缓 SQLite v15／`b08_0007` 条款落库与 02 第 1439 行假阳性治理，逐条 ★／▲ 响应覆盖率仍为 0/44；未重新调用真实模型、未运行 PostgreSQL 全量回归与 Word 人工验收；跨表远距离同文行不合并，特殊单位／语序仍可能受启发式边界限制；真实投标仍不建议放行。

## 真实业务质量验收（十一）：复核十轮 2 个 P1／2 个 P2 修复与第 1439 行假阳性治理（2026-12-19 02:27）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 17 节；复算明细 `quality-metrics-review10.json`（两轮目录各一份，未入库）；本轮只做代码修复、回归测试、文档同步与两轮已有产物复算，未重新调用真实模型。

- **P1-1 长正文跨包错误归属**：新增 `_prose_package_context()` 识别正文标记同行前缀或紧邻上一行的明确包号并写回 `package`；`_merge_prose_and_table_candidates()` 对无包号正文同质量命中多个不同包表格行判为歧义，表格已覆盖全文时只丢弃重复正文且不回填包号，正文更长时保留无包号正文且不改写表格，禁止仅凭偏移距离赋包号。构造 `第1包：★…授权证明及第三方检测报告。`＋第1／2包同文短表格行，交换行顺序均稳定输出第1包长条款、第2包短条款；无包号长正文＋两包短表格行两种顺序均为无包号长正文＋第1包／第2包各一条短条款。
- **P1-2 重复表格覆盖同表独立条款**：`_dedupe_table_occurrences()` 改为完全一致优先、包含关系次之的全局排序并查集一对一匹配，同表行永不互相合并；同一表格含短／长包含关系两行并整体重复 2／3 份，单表与重复、短在前与长在前均稳定保留短条款、长条款各 1 条，不再出现长条款重复或短条款被覆盖。
- **P2-1 真实参数截断**：`_VALUE_EXPECTING_TAIL_RE` 增加期限表达（`应在／须在／需在／应当／必须／需要／应于／须于／需于` 等）并收窄弱语义尾巴；`_starts_measurement_unit()` 的多字符单位统一以「非弱后缀边界，否则前文明确期待数值且编号不连续」判定；`★设备应在\n1.5个工作日内完成安装。`、`★投标人须在\n1.5工作日内完成安装。`、`★屏幕要求不低于\n1.5英寸显示屏。` 均完整保留参数，`2.31像素要求不低于百万。`、`2.31工作日内须提供服务。` 仍切为「必须提供授权书」。
- **P2-2 空格绕过编号保护**：`_WEAK_MEASUREMENT_FOLLOW_RE` 的 `内` 后前瞻兼容普通空格、全角空格与制表符；新增 `_INLINE_DOTTED_ITEM_RE` 使同行空格分隔的点号编号经 `_is_inline_item_start()` 确认后切分。`★必须提供授权书 2.31工作日内 须提供服务。` 的普通空格／制表符／全角空格变体均只返回「必须提供授权书」。
- **02 第 1439 行 ▲ 假阳性治理**：新增 `_table_name_column_marker_labels()`／`_prose_marker_is_flow_product_label()`，跳过正文流行首同标记＋短片段匹配同页邻近（≤3000 字符）表头货物名称列产品标签前缀的列交错副本；02 第 1439 行 ▲（`▲文献管理系统升级`）不再输出候选，01／03 不变，真实正文条款正例仍保留。
- **两轮复算**：第一轮与第二轮一致，源文候选 43（01/02/03＝1/25/17），43 条 Golden 全部命中且完全一致、假阳性 0、假阴性 0，准确率／召回率／完整率均 1.0，来源偏移 43/43（100%）；`text_hit` 26/43（60.47%）；强制条款逐条响应仍「未检出／无法评估」、逐条抽取 0；评分规则草稿覆盖 30/30、正式响应 0/30、豁免 0/30、正文及材料完整第一轮 8/30／第二轮 2/30；其余常规指标与暗标泄漏 0 与上一轮完全一致。
- **自动化检查**：SQLite 全量 `pytest -q` **319 passed、4 skipped**（较上轮 313 增加 6 项回归，专项 `tests/test_eval_quality_metrics.py` 43 passed）；`ruff check backend tests scripts`、`git diff --check` 通过（未改前端脚本）。
- **未实现／未覆盖**：暂缓 SQLite v15／`b08_0007` 条款落库，逐条 ★／▲ 响应覆盖率仍为 0/43；未重新调用真实模型、未运行 PostgreSQL 全量回归与 Word 人工验收；正文包号识别限于同行尾部或紧邻上一行，多包歧义且正文更长时保留无包号候选；跨表远距离同文行不合并，特殊单位／语序与无对应表格块的极端列交错仍可能受启发式边界限制；真实投标仍不建议放行。

## 真实业务质量验收（十二）：复核十一轮 3 个 P1／2 个 P2 修复（2026-12-19 13:16）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 18 节；复算明细 `quality-metrics-review11.json`（两轮目录各一份，未入库）；本轮只做代码修复、回归测试、文档同步与两轮已有产物复算，未重新调用真实模型。

- **P1-1 真实样例包号归属与 Golden 指标**：`golden_clause_stats()`／`aggregate()` 新增包号检查／识别／归属正确数及识别率、归属准确率，标记检查／一致数与一致率，文本＋标记＋包号联合完全匹配数与匹配率，`matched_items` 增加对应明细，CLI 输出 `pkg=… rec=… marker=… joint=…`；`_normalize_package_token()` 只规范化捕获到的包号表达并新增章节标题／单包项目名／表格单元格／同行前缀包号上下文与 `package_candidates`。两轮真实样例包号归属由 0/42 变为 42/42（02 第1包 10 条、第2包 15 条，03 第2包 17 条），标记一致 43/43，联合完全匹配 43/43。
- **P1-2 产品名称过滤误删真实条款**：`_prose_marker_is_flow_product_label()` 要求严格产品名前缀片段＋后续编号列表交错证据，并保护以「必须／应／需／支持／提供／配备」等开头的独立正文；`▲服务器 必须支持双电源热插拔。` 配同页 `| ▲服务器 | 普通技术要求 |` 现保留「服务器必须支持双电源热插拔」，02 第 1439 行列交错副本仍被过滤。
- **P1-3 同行小数规格与参数区间被截断**：`_VALUE_EXPECTING_TAIL_RE` 增加配置／设备规格类表达，`_preceding_continues_number()` 通过 `_preceding_number_is_list_item()`／`_dotted_number_follows_value_unit()` 限定为显式列表编号；`★应配备 1.5英寸显示屏。`、`★设备应配备 1.5英寸显示屏。`、`★设备应在1.4小时至 1.5小时内完成安装。` 及空格变体现分别完整保留「应配备1.5英寸显示屏」「设备应配备1.5英寸显示屏」「设备应在1.4小时至1.5小时内完成安装」。
- **P2-1 包号规范化误取标题设备数量**：`第一包：3台服务器` 标题现归属第1包而非第3包；`第1包、第2包：★…` 保留 `package=None` 与 `package_candidates=['第1包','第2包']`；`项目名称：…（包2）` 识别为第2包，预算行「其中包1…包2…」不触发单包归属；同页延迟整页表格副本与正文包号冲突时保留较早继承包号。
- **P2-2 单位与「内」之间空白绕过**：`_WEAK_MEASUREMENT_FOLLOW_RE` 允许 `内` 前存在空白；`★必须提供授权书 2.31工作日 内须提供服务。` 现只输出「必须提供授权书」。
- **两轮复算**：第一轮与第二轮一致，源文候选 43（01/02/03＝1/25/17），43 条 Golden 全部命中且完全一致、无假阳性与假阴性，准确率／召回率／完整率均 1.0，来源偏移 43/43（100%），包号识别 42/42（100%）、包号归属 42/42（100%）、标记一致 43/43（100%）、联合完全匹配 43/43（100%）；`text_hit` 26/43（60.47%）；强制条款逐条响应仍「未检出／无法评估」、逐条抽取 0；评分规则草稿覆盖 30/30、正式响应 0/30、豁免 0/30、正文及材料完整第一轮 8/30／第二轮 2/30；其余常规指标与暗标泄漏 0 不变。
- **自动化检查**：SQLite 全量 `pytest -q` **325 passed、4 skipped**（较上轮 319 增加 6 项回归，专项 `tests/test_eval_quality_metrics.py` 49 passed）；`ruff check backend tests scripts`、`git diff --check` 通过（仅换行符提示）。
- **未实现／未覆盖**：仍暂缓 SQLite v15／`b08_0007` 条款落库，逐条 ★／▲ 响应覆盖率仍为 0/43；未重新调用真实模型、未运行 PostgreSQL 全量回归与 Word 人工验收；章节包号继承依赖明确 `第X包…：`／单包项目名表达，其他包号写法仍可能漏识别，多包并列保留 `package=None` 与 `package_candidates` 供人工确认；产品名称过滤、配置类前文期待表达与同页延迟副本合并仍为启发式；真实投标仍不建议放行。

## 真实业务质量验收（十三）：复核十一轮验收核对、独立标注样本与端到端计划（2026-12-19 13:27）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 19 节；本轮不修改条款抽取逻辑，只增加独立标注审计夹具与脚本并核对口径、skip 清单和验收计划。**结论：仍不能判定端到端或条款落库验收通过，继续暂缓 SQLite v15／`b08_0007`。**

- **`text_hit 26/43` 与 Golden 43/43**：前者检查 active `requirement_items`（排除 `rejected`／`conflict`）拼接文本是否包含每条源文条款前 16 字，不校验标记与包号；后者只比较离线 `source_mandatory_clauses()` 候选与 Golden 的文本／标记／包号／来源偏移。17 条失配＝02 安徽 12 条（10 条上游需求抽取未包含，行 1179／1550／1700／1766／1936／2002／2109／2116／2130／2228；2 条仅存于 `scoring/conflict`，行 1954／2032）＋03 海关 5 条（3 条上游改写／重组，行 143／228／465；2 条上游未抽取，行 139／552）；这 17 条不会进入响应矩阵或逐条 ★／▲ 覆盖，`text_hit` 不等于逐条命中／响应。
- **4 个 skipped 测试**：全部在 `tests/test_postgres_migration.py`（模块级 `skipif(not db_connection.is_postgres())`，未设 `BID_TEST_DATABASE_URL` 走默认 SQLite）：`test_dry_run_apply_checksums_sequence_and_nonempty_refusal`（70）、`test_corrupt_object_or_unstopped_writers_cannot_migrate`（89）、`test_column_drift_rolls_back_partial_import`（100）、`test_runtime_role_can_write_business_but_not_schema`（110）；PostgreSQL 方言、迁移校验与回滚、运行时角色权限隔离均未实测，不能标为 PostgreSQL 已通过。复现：`.venv\Scripts\python.exe -m pytest -rs -q --tb=no` 输出 `325 passed, 4 skipped`；设置独立空库的 `BID_TEST_DATABASE_URL`（角色需 CREATEDB／CREATEROLE，严禁指向生产）后运行 `pytest tests/test_postgres_migration.py -q` 与全量 `pytest -q`。
- **独立标注样本**：新增冻结夹具 `tests/fixtures/heldout_clause_extraction_20261219.json` 与只读审计脚本 `scripts/audit_heldout_clause_cases.py`（15 个 case、18 条期望条款，覆盖单包文档、跨标题／跨页表格、包标题切换、通用章节继承终止、同行／表格多包并列、标题设备数量、表格包号列覆盖、设备规格与参数区间、编号／空白边界、产品名交错过滤正反例）；运行结果 **14/15 case 通过，文本 18/18、标记 18/18、包号 17/18、联合完全匹配 17/18、误报 0、漏报 0**。新增 **P1 缺口 H04**：`第2包 软件平台：` 后接 `第四部分 通用商务条款（不区分包号）`，条款仍继承 `第2包`（`package_source='inherited'`），期望 `None`；真实文件通用商务／合同／附件章节可能被错误归属上一包，建议落库前修复并补回归。
- **未运行项与授权**：真实模型端到端、隔离 PostgreSQL 回归、Word 人工验收均未运行；真实模型调用或外发样例须先取得用户明确授权。退出条件见报告第 19.4 节：真实模型端到端须 Golden 43/43＋heldout 15/15（含 H04）、`text_hit` 43/43、逐条强制条款可识别且有响应／证据、暗标泄漏 0；隔离 PostgreSQL 须 4/4 且全量 0 失败 0 跳过；Word 人工检查表 P1／P2 为 0；任一未过不得宣称落库或端到端验收通过。
- **本轮检查**：`ruff check backend tests scripts`、`git diff --check` 通过（仅 LF/CRLF 提示）；本轮重跑 SQLite 全量 `python -m pytest -q` **325 passed、4 skipped**（64.37s，1 warning），`pytest -rs -q --tb=no` 确认 4 个 skipped 为上述 PostgreSQL 测试；未调用真实模型、未外发样例、未修改抽取代码。

## 真实业务质量验收（十四）：复核十二轮包号作用域、条款入链与独立样本回归（2026-12-19 14:02）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 20 节；本轮修复包号作用域与继承、独立样本自动回归、强制条款进入需求库／响应矩阵、角色词误替换与无证据事实语料口径，并同步三阶段验收顺序。**结论：包号作用域、回归与 43/43 条款入矩阵已可复现，但逐条响应仅 7/43（16%）、占位符 168、评分正式响应 0/30，真实模型／PostgreSQL／Word 验收未运行，仍不能判定端到端或落库验收通过；继续暂缓 SQLite v15／`b08_0007`。**

- **包号作用范围与继承（P1）**：`scripts/eval_quality_metrics.py` 统一四层上下文：`_document_package_context()` 只认显式项目名单包初始作用域；`_package_heading_context()` 支持标题前导包号列表／范围与尾部括号包号且仅在标题行后生效；`_package_index()` 通过 `_general_scope_heading()` 识别通用章节并重置继承；`_package_cell_context()` 识别表格「所有包／全部标包／通用／不分包／不区分包号」并保护 `general` 不被继承回填；`_parse_package_number()` 支持中文数字；范围与并列表达输出 `package=None` 与 `package_candidates`。复核六场景全部符合预期：通用商务章节 `None`；`## 技术参数（包2）` 前文无包号后文第2包；第1包后切换第2包；表格「所有包」显式通用；「第十一包 软件平台：」得第11包；`第1包至第3包：★…` 得三候选、`package_source='prefix'`。
- **独立样本自动回归**：原 `heldout_clause_extraction_20261219.json` 转为 `tests/fixtures/clause_extraction_regression.json`（15 case、18 期望条款）并由 `tests/test_clause_extraction_regression.py` 参数化接入 pytest；新增子进程测试确认脚本任一 case 失败默认退出码 1、仅 `--allow-mismatch` 返回 0。`scripts/audit_heldout_clause_cases.py` 默认 fixture 指向回归夹具，旧 `--fail-on-mismatch` 参数已移除。第一批复跑 **15/15、18/18 联合匹配、误报／漏报 0**。第二批独立样本 `tests/fixtures/heldout_clause_extraction_batch2.json`（B01–B10、10 case、24 期望）复跑 **10/10、24/24、误报／漏报 0**，保持独立未并入 pytest。
- **强制条款接入业务链路（P1）**：新增共享扫描模块 `backend/bid_agent/analysis/mandatory_clauses.py`，离线评估与生产抽取共用；`schemas/requirements.py` 的 `SourceRef` 新增可选 `line／offset／marker／package／package_candidates／package_source／kind`，复用既有 `source_refs_json`，无新 DB 列／迁移；`services/requirement_extract.py` 逐条生成 `field_key=clause:…` 强制条款需求项，重复出现追加 `#2`，写入来源引用与追踪字段；`requirement_llm_refine.py`、`score_coverage.py`、`repositories/responses.py`、`response_matrix.py` 支持 `clause:` 分组、矩阵包号隔离及行级追踪字段 `requirement_marker／requirement_package／requirement_package_candidates／requirement_source_line／requirement_source_offset`。新增 `tests/test_mandatory_clause_chain.py` 两项测试（抽取字段与身份键；API 抽取→requirements stage→outline→rebuild matrix 5 条 clause 行全为 mandatory 且追踪字段齐全）。
- **真实样例与隔离副本复验**：只读调用生产 `extract_requirements_from_parsed` 处理 round2 三份 parsed markdown，01／02／03 分别得 1／25／17 条、共 **43 条**强制条款需求，与 Golden 精确比对文本 43/43、标记 43/43、包号 43/43。隔离干净基线副本 `.tmp-e2e/quality-20261218/round2-clausecheck2/`（复制 round2 后删除 `requirement_items` 与 `requirement_responses` 再抽取并重建矩阵；原库未修改）得到矩阵 clause 行 1／25／17 全部 mandatory，`mandatory_clause_extraction` **43/43（覆盖率 1.0）**，`mandatory_clause_response` 为 **7/43（16.28%）**（01 0/1、02 2/25、03 5/17），36 条缺失因旧章节正文未重新生成、未响应对应条款。指标见副本 `quality-metrics-after-reextract.json`。
- **混合历史库已知限制**：复制 round2 后保留原混合版本需求草稿（`b07-rule-v2` 与 `b07-hybrid-v1` 并存）直接重抽取，`rebuild_matrix` 调用 `sync_scoring_requirements()` 后 clause 行消失、矩阵 clause 为 0，并把旧非 scoring 草稿变为 `conflict`；干净需求基线副本无此问题，混合版本历史库重抽问题尚未修复，原 round2 数据库未修改。
- **成章质量与指标口径**：第二轮占位符 168 分布 01／02／03＝44／57／67；评分规则 30 条全部 `drafted`、正式响应 0/30、正文及材料完整 2/30（01 1/8、02 1/13、03 0/9），因旧真实模型产物未重跑，本轮未改变。修复 `evidence_section.py` `_PERSON_ROLE` 无分隔符时把普通角色表述误替换为 `【待补充】`，新增停用词保护与回归；`draft_section_with_llm` 提示禁止编造材料中没有的量化承诺。`scripts/eval_quality_metrics.py` 的 `evaluate_sample()` 扩展读取 `enterprise_assets` 更多字段、`enterprise_asset_parses.result_json` 与 requirements `source_refs` 引文，两轮 `unevidenced_facts` 复算由旧 39／50 变为 **0／0**（属语料覆盖修正，token substring 匹配较粗，不等同人工核实全部事实）。两轮复算文件为 `quality-metrics-after-clausechain.json/.txt` 与 `round2/quality-metrics-after-clausechain.json/.txt`。
- **三阶段验收顺序**：报告第 20.5 节明确「阶段一 隔离环境开发验证（不新增 DB 列，复用 `source_refs_json`）→ 阶段二 数据库迁移评审与隔离集成验收（一次性 PostgreSQL、获授权后真实模型端到端、Word 人工）→ 阶段三 生产启用」；逐条响应可先在隔离环境验证，不等待 v15／`b08_0007`。当前阶段一进行中、阶段二／三未开始；真实模型调用／样例外发须先取得用户明确授权，未运行项不得标通过。
- **自动化检查**：SQLite 全量 `python -m pytest -q` **348 passed、4 skipped**（58.57s，1 warning；较上轮 325 增加 23 项）；4 个 skipped 仍为 `tests/test_postgres_migration.py`（70／89／100／110 行，未设置 `BID_TEST_DATABASE_URL`）；`ruff check backend tests scripts`、`git diff --check`（仅 LF/CRLF 提示）、逐文件 `node --check frontend/web/*.js frontend/desktop/*.js` 通过；两批独立样本复跑结果见上。
- **未运行／未覆盖**：真实模型端到端（未调用、未获授权）、隔离 PostgreSQL 回归（4 skipped）、Word 人工验收、生产切流均未运行；SQLite v15／`b08_0007` 继续暂缓；真实投标仍不建议放行。P1 待办：36/43 逐条响应缺失、混合版本历史库重抽 clause 行丢失、占位符 168／评分正式响应 0/30／正文及材料完整 2/30、真实模型／PostgreSQL／Word 验收未运行。

## 真实业务质量验收（十五）：复核十三轮包号作用域、指标拆分、严格证据与混合历史库重抽（2026-12-19 14:38）

详见 [2026-12-18 质量验收报告](evaluation/2026-12-18-quality-acceptance.md) 第 21 节；隔离复验明细 `round2-clausecheck2/quality-metrics-scope-evidence.json/.txt`、`round2-clausecheck2/clause-gap-attribution.json`、`round2-mixed-recheck/mixed-recheck-report.json`；本轮未调用真实模型、未外发样例、未修改原始 round2 数据库。

- **P1 多包条款身份与跨包匹配**：新增 `backend/bid_agent/core/package_scope.py`，统一 `single／multi／general／unknown` 四类作用域；`field_key` 分别为 `clause:第N包:…`、`clause:multi:第1包,第2包:…`、`clause:general:…`、`clause:unknown:…`，候选包集合规范化排序后进入身份；`response_matrix.py`、`repositories/responses.py`、`score_coverage.py`、`bid_analysis.py`、`evidence_section.py` 使用同一作用域规则匹配章节与判断冲突，未确定行新增 `section_link_pending_scope`／`requirement_scope*` 与待人工确认 warning；`analysis/mandatory_clauses.py` 补 `_section_is_general()` 使通用章节下正文／表格得到 `package_source='general'`。回归覆盖复核 3 类跨包场景、通用优先公共章节、未确定不自动绑定、同正文四作用域不同身份与候选顺序不变。
- **P1 强制条款响应指标拆分**：`scripts/eval_quality_metrics.py` 的 `mandatory_clause_stats()` 以固定 `source_clause_total` 为分母（冲突／掉行不缩小分母），保留宽松 `responded/rate` 兼容字段并新增源文抽取、需求入库、矩阵覆盖、宽松响应、正式响应（`responded`）、有效豁免（`waived`）、正文且证据充分（`content_evidence_*`）指标。干净基线副本复算：源文抽取 43/43、需求入库 43/43、矩阵覆盖 43/43、宽松响应 **7/43（16.28%）**、正式响应 **0/43**、有效豁免 **0/43**、正文且证据充分 **0/43**；7 条宽松命中的实际状态全为 `drafted`（02 两条所在章节 8423 字含 7 占位符，03 五条所在章节 3110 字含 4 占位符）。36 条缺失全部为 `drafted`：35 条章节正文含 `【待补充】`、1 条旧正文未含新条款文本、4 条另有 missing_materials；按章节分布技术响应 32／商务响应 4。明细见 `clause-gap-attribution.json`。
- **P1 严格证据来源检查**：保留宽松 `unevidenced_facts`（三样例复算均 0）；新增 `classify_fact_type()`／`strict_evidence_fact_stats()` 与 `strict_evidence_facts`，按招标原文／有效企业资质资产／人员业绩与历史合同／产品检测资料／经确认响应五桶限定来源，排除非 active 或 expired／invalid 资产。三样例严格未命中 **130/397（32.75%）**（01 42/135、02 36/116、03 52/146），分类型为企业资质 17/83、人员业绩 18/107、招标要求 14/94、技术参数 31/31、服务承诺 50/50；修复 `履约` 宽泛关键词误分类并补 `合同金额` 等招标词。该指标为启发式 token 检查，不等同人工事实核实；宽松 0 不能解释为全部事实已被证据支持。
- **P1 存量混合版本库重抽修复**：`repositories/requirements.py` 的 `_select_latest_extractor()` 忽略 conflict 壳行、在 active 行中选最新版本；`replace_drafts()` 按 `confirmed/rejected > draft > conflict` 选既有行，人工确认行保留 id 与状态并迁移版本，未命中人工审核行保留，被响应引用的旧草稿转 conflict 并迁移、未被引用草稿清理。隔离副本 `.tmp-e2e/quality-20261218/round2-mixed-recheck/`（自历史失败混合副本复制，原库未改）重抽取后：三样例 clause 需求 1／25／17，连续 3 次 `rebuild_matrix` 矩阵 clause 行稳定 1／25／17 且每次唯一 requirement 数相同；副本报告 `mixed-recheck-report.json`。新增 `test_reextract_after_hybrid_and_mixed_conflict_keeps_matrix_rows_stable` 覆盖规则→混合→人工确认／响应→再次规则重抽→连续 3 次重建矩阵。
- **审计脚本 UTF-8**：`scripts/audit_heldout_clause_cases.py` 入口配置 stdout UTF-8，Windows 子进程读取审计输出的解码警告消失。
- **自动化检查**：SQLite 全量 `python -m pytest -q` **354 passed、4 skipped、1 warning**（较上轮 348 增加 6 项回归）；4 个 skipped 仍为 `tests/test_postgres_migration.py` 70／89／100／110 行（未设置 `BID_TEST_DATABASE_URL` 走默认 SQLite）；专项三文件 **77 passed、1 warning**（仅 Starlette／httpx 弃用）；第一批独立样本审计 15/15、18/18，第二批 10/10、24/24，误报／漏报 0；`ruff check backend tests scripts`、`git diff --check` 退出码 0（仅 LF/CRLF 提示）。
- **未运行／未覆盖**：真实模型端到端（未调用、未获授权）、隔离 PostgreSQL 回归（4 skipped）、Word 人工验收、生产切流均未运行；SQLite v15／`b08_0007` 继续暂缓。P1 待办：正式响应 0/43、36/43 缺失（35 条占位符＋1 条旧正文未逐条响应）、占位符 168、评分正式响应 0/30、正文及材料完整 2/30、未授权验收项。真实投标仍不建议放行。

## 真实业务质量验收（十六）：GPT 复核七项确定性规则修复、新口径复算与全链路重跑（2026-12-20 01:08）

详见 [第四轮质量验收报告](evaluation/2026-12-20-round4-quality-acceptance.md)；隔离产物 `.tmp-e2e/quality-20261218/round4-final/`（`quality-metrics-round4.json/.txt` 为全链路新基线，`quality-metrics-round3-recomputed.json` 为归档 `round3-final` 新口径复算，`summary.json` 为三样例全链路运行摘要，未入库）。**披露：全链路重跑调用了本机 `.env` 已配置 LLM（既有 `run_quality.py` 写死 `use_llm: True`），模型调用行数 15／20／16，tokens 94,472／91,083／79,959；三份公开招标样例文本经该接口发送。归档复算与自动化测试未调用模型。**

- **七项修复与回归**：① 企业资产跨包／跨型号／授权主体隔离（`core/asset_applicability.py`，接入资产匹配、矩阵字段、证据成章）；② 评测证据充分性改为条款块与显式 marker 绑定，否定备注与其他条款附件不采信，校验资产最新版本；③ `core/proof_materials.py` 拆分 ISO9001／ISO14001／ISO45001／ITSS／安全生产许可证／经营许可证等规则，支持 `all_of`／`any_of`、等级冲突与模板排除；④ `core/waivers.py` 下沉为共享规则并接入响应写入（400）、合规检查（`waiver_validation`）、检查闸门与正式导出（强制跳过也阻断）；⑤ 评测拆分章节正文有效、条款块有效、条款独立响应、条款实质响应、证据充分率，评分材料完整要求本条款自身响应；⑥ 包号解析支持共享单位列表与范围、超 200 包输出 `范围待确认`、收紧单独“通用”误判、屏蔽“分包一年”；⑦ Word 标题清理保留 `2.4GHz`／`3.5mm`／`2026.12` 等参数与日期。
- **归档 `round3-final` 新口径复算**：宽松响应与章节正文有效仍 43/43，但条款块有效／独立响应／实质响应均 **10/43（23.26%）**（01 1/1、02 3/25、03 6/17）；证据充分仍 0/43；评分正文及材料完整由 26/30 降为 **24/30**（条款块／独立响应 28/30，实质响应 1/30）；严格证据未命中 266/642 不变；重复段落 0.0508；Golden 抽取全 1.0。
- **全链路 `round4-final` 重跑（2026-12-20 00:31–01:07）**：三份均 `ok=true`，解析 `bid-parser-v2/pdfplumber`，14／19／15 共 48 章节；批准与检查闸门均 `force=False` 通过；每份导出四模板共 12 份 DOCX，`dark_technical` 身份词泄漏 0、含 TOC 域。指标：占位符 **149**（46／60／43）；章节正文有效 **7/48**；条款入库与矩阵行 43/43、宽松／正式／条款独立／实质响应均 **0/43**，证据充分 0；评分草稿覆盖 30/30、正文及材料完整／独立响应／实质响应 **1/30**；严格证据未命中 **348/924（37.66%）**；重复段落 0.0067；Golden 抽取 43/43 全 1.0。条款 0/43 原因：01 唯一条款作用域收紧为 `clause:unknown` 待确认；02／03 包号条款当前不会自动绑定到无包号作用域标题的章节，全部 `uncovered`，需人工绑定或按包号建章。
- **自动化检查**：SQLite 全量 `pytest -q` **397 passed、4 skipped、1 warning**（较上轮 372 增加 25 项：`test_asset_applicability.py` 5、`test_proof_materials.py` 11、`test_package_scope_boundaries.py` 11、`test_waiver_enforcement.py` 3、`test_eval_quality_metrics.py` 新增 6；另既有用例 3 处裸 `waived` 调整后通过）；4 个 skipped 仍为 `tests/test_postgres_migration.py`（未设置 `BID_TEST_DATABASE_URL`）；`ruff check backend tests scripts` 通过；前端 6 个 JS 逐文件 `node --check` 通过。
- **未运行／未覆盖**：未接入真实企业资料库试点（GPT 建议第 8 步）；未运行隔离 PostgreSQL 全量回归（4 skipped）；未做 Word 人工排版验收；未改 SQLite／Alembic schema，未切生产。三份样例草稿均不可作为正式投标文件；下一轮优先处理包号条款自动绑定／按包号建章、提示词逐条响应与证据 marker、旧稿合并与占位符治理。
