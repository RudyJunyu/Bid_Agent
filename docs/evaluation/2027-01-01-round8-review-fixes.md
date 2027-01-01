# 第八轮复核修复：硬门禁去假绿、验收脚本规范化与三阶段质量独立报告（2027-01-01）

> **第十轮再勘误（2027-01-01）**　第九轮对上述五类问题的修复经独立复核与变体实测并未彻底闭合（如 `须提供` 改分类后 `is_mandatory=false`、单人直接 `review_status='rejected'`、省略主语耗时变体与非响应指标借值、旧审批＋新正文及人工指标自相矛盾混用均曾再次漏过）。第五~九轮报告保留作演进记录，当前正式门禁契约与实测结果以[第十轮专项重构验收报告](2027-01-01-round10-gate-and-acceptance-refactor.md)、[闭环说明](../implementation/bid-pipeline.md)和[验证记录](../verification.md)为准。

## 0. 结论先行（先说清楚通过什么、没通过什么）

- **复核基线**：上一外部复核报告针对本地提交 `2f08962`（第 7 次提交，16 文件 `+1130/-64`，21 项旧回归全过）指出的 P0/P1/P2 问题与质量短板。本轮在**保留 `2f08962` 且不回退、不改写前 7 个本地提交**的基础上继续修复，最终形成 1 个聚焦的新本地提交（未推送，不含 AI 署名）。
- **工程与硬门禁缺陷：已修复并有回归测试**。复核复现的“★ 故障响应 2 小时被包装完成 1 小时承诺零 force 放行”、脚本批量 `accepted` 冒充“业务负责人书面复核”、汇总跨轮次混用 `formal_status_before_approve`、伪评分章节/`7.1分` 伪分值、评分行 `【待补充】` 仍能标 `responded`、非★强制 `responded` 行缺材料可放行/可风险接受绕过、正式导出与草稿无区分、Word 双编号/管道残留/目录页码偏移等问题均已修复。
- **业务验收结论：明确不宣称通过，且撤回上一轮的“人工复核完成 / 人工接受”定性**。
  - 本轮所有三样例运行 `human_review_completed = False`、`business_acceptance_passed = False`。
  - 在公开样例、虚构夹具资产、无真实业务负责人逐条人工复核的条件下，产品非 force 硬门禁现在会**如实把不合格成稿拦下**（审批 HTTP 400、`check` 400、`export_mode='formal'` 导出 400），而不是靠外部脚本补写正文、自动 `accepted`、批量确认要求去刷出“3/3 零 force 通过”。
  - **三阶段质量严格独立报告**：`ai_original`（AI/初始原始成稿）、`script_adjusted`（脚本补正后，默认未执行）与 `human_reviewed`（真实人工复核后，无人值守运行恒为未执行）分开给出，绝不把脚本行为写成人工复核（见第 5 节）。
- **本轮验证边界（务必先读）**：
  - 本轮**没有调用付费 LLM 重新生成三份完整模型初稿**（用户另一模型账号额度耗尽，且未授权支出 API 额度）。因此涉及“真实 LLM 成稿正文”的复验，是将第 7 轮隔离库副本中已生成的 AI 正文按 `section_key` / `score:` 身份映射迁移到本轮规则生成的干净目录上测量（第 5.2 节），并在每次运行前用 SQLite `backup` 重新拷贝隔离副本，**原证据库 SHA-256 全程不变**。这不是全新 LLM 端到端重跑，`generation_mode` 已在产物中如实区分（`llm` / `rule_offline`）。
  - 未做真实人工逐条复核与逐页肉眼校对；PostgreSQL 实库集成测试未开启（4 项 skipped）；未做真实浏览器多用户点击验收。

---

## 1. 复核问题与修复对照总表

| 复核编号 / 问题 | 根因 | 本轮修复 | 验证证据 |
| --- | --- | --- | --- |
| **P1 量化同单位跨主语误放行**（`★故障响应时间不超过2小时` 配 `包装完成不超过1小时` 零 force 走通审批/导出） | `core/clause_substance.py` 单条件分支“找不到主语且单条件时按同单位+界限宽松兜底”，把包装/配送/午餐休息等所有按小时计的指标都借给故障响应 | 删除单条件单位宽松兜底；改为非泛词主语重叠（`_NON_DISCRIMINATIVE_SUBJECT_BIGRAMS` 仅 `故障`）或同包号标签绑定；带包号标签的值只给同包号；带非包号主语（包装/配送/午餐休息/故障修复）的值绝不借给别的主语；仅真正无主语值可结合 ACTUAL/单条件界限进入候选 | 单元参数化 7 例全中；HTTP 端到端：写入 `包装完成不超过1小时` 标 `responded` **400**；先标 `responded` 再改坏正文后，审查出高风险，审批 `force=False/True` 均 400、`decide(accepted)` 400、`check` `force_skip_high_risk=True/False` 均 400、正式导出 `force_skip_gate=True/False` 均 400；正例 `故障响应不超过2小时，实际故障修复时间8小时` 零 force 走完审批→check→正式 Word 导出成功 |
| **非★强制缺材料假闭环**（`responded` 且 `is_mandatory=1` 缺材料行 13/9/13 可通过；`missing_materials=[]` 可清除） | 缺材料标签存于客户端可写的 `missing_materials_json`；`require_non_star_mandatory_materials` 未接入导出预检；`_AUTO_MISSING_PREFIXES` 漏了“关联资产仅有元数据未上传附件：” | 新增 `core/material_gaps.py` 与 `services/material_readiness.py`：每次读取/门禁从当前项目已关联企业资产（`usable`、`review_status=approved/enabled/validity_status=valid`、有附件版本、`material_coverage` 与包号范围）实时重算权威缺口 `authoritative_material_gaps` 并合并进 `missing_materials`；接入 `repositories/reviews.py` `_check_stars`（覆盖 `approve_run`、`decide_finding`、`check`）与 `services/bid_export.py` `validate_export`（位于 `force_skip_gate` 分支**之前**） | HTTP 测试：PATCH `missing_materials=[]` 后 `authoritative_material_gaps` 与 `missing_materials` 仍非空；`decide(accepted)` 400、`approve(force=True/False)` 400、`check(force_skip_high_risk=True)` 400、`export(force_skip_gate=True/False)` 400；链接带附件的可用 ISO9001 资产后权威缺口自动变为 `[]` |
| **P0-1 / P0-2 / P1-2 脚本冒充人工复核、自动接受高风险** | `.work/final_zero_force_finalize.py:286` 循环对 `open_high` 发 `decision_status='accepted'`，notes 编造“业务负责人书面复核”；`.work/run_three_sample_acceptance.py` 批量 `POST /review` 成 `confirmed`、写 `response_summary='人工复核：...'`、PATCH 正文块后标 `responded`；03 的 `score_coverage:high` 与 `rejection_alignment:high` 2 条脚本 `accepted` 被报告写成“人工接受/人工处置” | 正式验收逻辑入库到 `scripts/run_three_sample_acceptance.py` 与 `scripts/acceptance_report.py`：默认不批量确认要求（保留抽取 `draft/conflict` 原状）、不补写正文（`--allow-script-body-edits` 显式开启且仅调用产品规则成章接口、单列 `script_adjusted`）、**默认零 `/decide` 调用**（`--simulate-risk-decisions` 显式开启才模拟，notes 固定以 `【自动化脚本模拟风险接受，非人工复核】` 开头，计数 `simulated_risk_decision_count`）。`human_reviewed` 阶段要求 `actor_kind='human_user'` 且必须有 `reviewer`/`attestation`/`reviewed_at` 凭据。`.work/` 两个旧补正脚本顶部加默认拦截守卫（直接运行即退出并指向正式脚本），原文件保留供审计 | 13 项脚本单元测试全过；默认离线三样例全新实跑（第 5.1 节）确认脚本未做任何风险接受，`simulated_risk_decision_count=0`；`review_distinction` 显式输出“未开 force / 接口正常 / 高风险是否真解决 / 是否真实人工复核”四布尔值 |
| **P0-3 / P2 汇总跨轮次数据混用**（`final_acceptance_summary.json` 残留旧轮 `star_before_approve`：`star_responded_valid: 19, star_total: 20` 且预算项 `non_substantive_clause`，同时写审批成功） | `.work/final_zero_force_finalize.py` 收尾更新了正文/响应/审批/导出，但漏刷 `trace['formal_status_before_approve']` 与第一轮 `final_run_open_high_before_decisions`；`.work/finalize_acceptance_metrics.py:61-64` 又把旧 `star_before_approve` 原样摘进汇总 | 新增 `build_acceptance_summary` + `validate_summary_consistency`：当前字段必须全部绑定同一 `pipeline_run_id` / `snapshot_id` / `content_hash` / `bid_version_id` / `compliance_run_id` / `captured_at`；`star_total`、`star_responded_valid`、`star_pending_titles` 必须等于由 `star_items` 逐条重算的结果（带 `formal_body_problem` 的行绝不可 `is_valid=True`）；拒绝顶层遗留 `star_before_approve`/`formal_status_before_approve`（历史信息只能进 `history` 数组）；不覆盖已带冲突 `snapshot_id` 的旧 `formal_status`；写盘一律临时文件 + `os.replace` 原子替换 | 对旧 `final_acceptance_summary.json` 跑 `python scripts/acceptance_report.py --check ...` 返回 exit 2、7 条错误（含精确点名 03 `19/20` + `non_substantive_clause` + `approve HTTP 200`）；只读重算生成 `reverified_consistent_summary.json` 后 `--check` 返回 `valid: true, error_count: 0`；重算前后 3 个原库 SHA-256 **全部不变** |
| **伪评分与伪分值、评分覆盖误报**（`7.1`→`7.1分`、`2.1`→`2.1分`；伪章节进目录；03 评分覆盖 5/9 误报高风险） | `_category_for_section` 按关键词计数把整段章节粗块（`7.1`、`前言`、`第四章 评标办法（综合评分法）` 等）标为 `category='scoring'` 且 `field_key=None, normalized_value=None`；外部脚本又批量把它们确认成 `confirmed`；标题分值回退允许裸数字 `parse_score_value`；包号评分项章节标题缺 `（第X包）` 导致 `section_allows_scope` 拒绝，而无包号伪评分是 `SCOPE_UNRESTRICTED` 反而全部“覆盖成功” | 新增 `is_structured_scoring_item`（`field_key` 以 `score:` 开头，或有显式 `分` 值的 `normalized_value` / 标题）；`scoring_matrix_from_requirements` 与 `rebuild_matrix`、`_list_for_bid_conn(include_orphans=False)` 统一过滤；`parse_score_value` 标题/标准回退改 `allow_bare=False`（默认签名保持兼容）；`build_aligned_outline` 为无包号 token 的单包评分项标题补 `（第2包）`；新增 `apply_identity_score_mappings` 用持久化 `field_key_mapping`/`requirement_mapping` 补全身份映射（带 `section_conflicts_scope` 跨包冲突保护），接入 `scoring_coverage_check`（`CheckContext` 新增 `score_coverage`） | 01/02/03 干净目录评分章节数变为 **8 / 15 / 4**（与真 `score:` 项一致，伪评分章节 **0**）；旧库只读重算披露排除的非结构化评分候选数 **14 / 12 / 5**；三样本 `score_coverage_findings` 全部为 **`[]`**（03 原“评分覆盖检查”误报消除） |
| **评分项区块与材料硬门禁盲区**（评分行 100% `responded` 但区块有效率 39.66%、材料完整率 36.21%，`【待补充】` 不拦） | `update_response` 与 `_apply_body_validity` 对 `scoring` 跳过实质/区块正文校验；`require_formal_response_bodies` 跳过 `scoring`；`response_matrix_check` 开头对 `scoring` 直接 `continue` | `_apply_body_validity` 与 `update_response` 对评分行统一 `clause_required=True`（`clause_response_problem` 对评分行查自身区块存在、实质内容、无占位，不套普通条款数值规则）；`require_formal_response_bodies` 增查评分 `responded` 行；`response_matrix_check` 对评分行：`responded` 且 `formal_body_problem` 发 `response_matrix` `high`；有评分材料缺口发 `required_materials` `high` | HTTP 测试：评分自身块带 `【待补充】` 标 `responded` **400**；先标 `responded` 再改正文引入占位→审查出 `response_matrix` `high`→审批/`decide(accepted)` 均 **400**。设计区分：评分**正文缺/占位**是硬门禁不可接受；评分**材料缺口**是失分风险，产 `required_materials` `high` 供人工 `decide(accepted)` 书面承担（单元测试验证该区分） |
| **草稿 / 正式导出无区分、正式导出占位** | 导出只有一种模式，占位/空章在 `force_skip_gate=True` 下可导出 | `ExportBody.export_mode: Literal['formal','draft'] = 'formal'`，全链路经 `export_jobs`（`options_json` 持久化，**无新增数据库迁移**）传到 `export_docx`/`build_bid_docx`。`formal`：无效豁免、`require_star_responses`、`require_formal_response_bodies`、`require_non_star_mandatory_materials`、模板内章节空正文/未消除占位检查全部在 `force_skip_gate` 之前，导出后再经 `inspect_docx_structure` 查 `placeholder_count > 0`；`draft`：早退预览（不查审批/闸门/星标材料），强制 `options['force_skip_gate']=False`，文件名追加 `-draft`，封面加红色警示段与 `（草稿预览·非正式）` 副标题，正文保留可见 `【待补充】`、剥离 HTML 内部注释标记，`checklist` 记录 `export_mode`/`draft_preview`。前端 `#exportMode` 下拉框同步支持 | HTTP/Worker 测试：含 `【待补充】` 与空正文时正式导出 `force_skip_gate=True` 仍 **400**；草稿导出未经审批直接 202→Worker `succeeded`，任务 `options.export_mode='draft'`、`force_skip_gate=False`，文件名含 `draft`、封面含 `草稿预览文件`、正文保留 `【待补充】` 且无 HTML 注释；非法 `export_mode` 返回 **422** |
| **Word 双编号、伪评分标题、层级错挂/跳级、管道表格残留 40 段** | ① 章节标题 `3.4 详细评审` 未清洗直接配 Word 自动编号；正文标题 `### 1. 3.4 详细评审` 叠两层编号且只剥一层；纯数字 `2.4` 剥后仍是裸数字；`[强制] 2.申请人...` 标签挡住编号剥离；② 目录过滤或 `level` 1→3 跳级导致层级错乱；③ PDF/MinerU 把整张表拍平成一行 `prose | H1 | H2 | | --- | --- | | ...` 并夹页脚，`_is_table_start` 认不出直接原样当普通段落 | `_clean_heading_title` 改最多 5 轮循环剥离（支持 `第X章/节` 前缀、尾冒号、`专项响应：` 标签，保留 `3.3 V 电源` 等单位保护）；章节标题与正文标题统一经清洗，纯数字结果输出 `条款 N`；缺失材料子项改为非 Heading 的加粗 Normal 段落（先洗标题再拼 `[强制]`）；重名正文首标题不限 H1 跳过重复；章节层级用 `level_stack` 映射为连续级别；`docx_markdown.py` 新增 `_expand_flattened_pipe_lines`（识别 `---` 连续 token 段 K=列数、步长切行、去跨页重复表头、剥 `《...》 第 X 页 共 Y 页` 页脚；无分隔横线或不可信表头时降级为无竖线纯文本；不动代码围栏与正常多行表） | 对上一轮 3 份正式 Word 抽出的 **15 段**真实残留样本回放：**0 竖线/`---` 残留**，其中 4 段可靠还原为原生表格。两组 Word COM 实测（第 6 节）：管道段落 **0**、`| --- |` 分隔行 **0**、带原始数字前缀的 Heading 段落 **0**、HTML 标记残留 **0**、暗标身份泄漏 **0** |
| **Word 页码偏移 11–15 页** | 旧 TOC 域缓存只有一行“目录将在 Word 中更新域后生成”，刷新后膨胀成几十上百段，正文后移 11–15 页；且 `目录` 自身用 Heading 1 被收进目录 | 重写为预填真实 1–2 级条目的 `TOC \o "1-2" \h \z \u` 域（外层 `fldChar` 跨缓存条目段，首段 `begin`+`instrText`+`separate`，末段末尾 `end`，每条独立 `<w:p>` 配内置样式 `TOC1`/`TOC2` 与内嵌 `PAGEREF` 域）；`目录` 标题改 Normal 样式不进目录；使用可见书签 `BidSecBookmark*`（不用 Word 会特殊处理的 `_` 隐藏书签）；settings 去重写 `w:updateFields=true`；关键修复：样式用标准 OOXML 小写内置名 `<w:name w:val="toc 1"/>`、`w:styleId="TOC1"`，缓存条目文本带与 Word 刷新后逐字符一致的自动编号前缀（`1 `、`1.2 `） | 本机 Microsoft Word COM 独立实例打开→`Repaginate()`→`Fields.Update()`+`TablesOfContents.Update()`+`Repaginate()`→导出 PDF：两组 6 个文件**页码偏移全部 0**（详见第 6 节表格；旧版为 +11～+15 页） |

---

## 2. 正式脚本与规范化验收命令

### 2.1 新增入库脚本（Git 跟踪，无硬编码盘符，UTF-8，跨平台 `pathlib`）

1. **`scripts/run_three_sample_acceptance.py`**（端到端运行器，父进程编排 + 每样例独立子进程隔离 SQLite）：
   - 默认离线规则成章（`--no-llm` 默认，`--use-llm` 显式开启才从 `.env` 读 LLM Key 调付费模型；`LLM_API_KEY` 离线时强制置空）；
   - 默认开启显式标注的虚构测试夹具资产（`--fixture-assets` 默认 True，资产编号 `PRESET-`、标题/备注/metadata 全写明“虚构测试夹具”，可用 `--no-fixture-assets` 裸测真实材料缺口）；
   - 不批量 `/review` 确认要求、默认不脚本补正文、默认不接受任何风险；
   - **AI 原始成稿阶段在成章刚结束即做 SQLite `backup` 冻结快照**（存到 `<work-dir>/snapshots/<slug>-ai-original.db`），后续即使开启脚本补写也不会污染 `ai_original`；
   - 正式导出（`export_mode='formal'`、`force_skip_gate=False`）存 `export-<tpl>.docx`；草稿预览（`export_mode='draft'`、`preview_only=True`）单独存 `draft-<tpl>.docx`（不匹配官方 `export-*.docx` glob，绝不混淆）。

   运行示例（默认离线，不消耗模型额度）：
   ```bash
   python scripts/run_three_sample_acceptance.py \
     --work-dir .work/three_sample_acceptance_official_offline --clean

   # 显式跑真实 LLM 首稿（需在 .env 配 LLM_API_KEY）
   python scripts/run_three_sample_acceptance.py \
     --work-dir .work/three_sample_acceptance_llm --use-llm --clean
   ```

2. **`scripts/acceptance_report.py`**（单快照汇总、一致性校验、三阶段质量构造、只读重算与人工快照采集）：
   - `--check <summary.json>`：校验汇总一致性；旧格式或跨轮次混用返回 exit 2 并列出具体错误；
   - `--from-run-dir <运行目录>`：对既有目录 `samples/<slug>/result.json` + `db_runs/<slug>/storage/data/bid_agent.db` 做**只读**重算（SQLite `mode=ro` + `PRAGMA temp_store = MEMORY`，不创建任何表/索引/临时文件，不调 LLM，原目录原文件不动），输出原子写入的新汇总（默认 `reverified_consistent_summary.json`）；
   - `--capture-human-snapshot --db <path> --reviewer <姓名> --attestation <复核声明> [--project-id ... --bid-version-id ...]`：供真实业务负责人在产品界面完成复核后采集 `human_reviewed` 快照。缺少任一项凭据直接报错，脚本不能伪造。

   复核者可立即运行的验证命令：
   ```bash
   # 1) 检验旧混轮次汇总：预期退出码 2，输出 7 条错误（含 03 19/20 non_substantive_clause 与 approve 200 矛盾）
   python scripts/acceptance_report.py --check .work/three_sample_acceptance/final_acceptance_summary.json

   # 2) 对旧运行目录只读重算出新的一致汇总（不覆盖原文件）
   python scripts/acceptance_report.py \
     --from-run-dir .work/three_sample_acceptance \
     --out .work/three_sample_acceptance/reverified_consistent_summary.json

   # 3) 检验新汇总：预期退出码 0，valid=true, error_count=0
   python scripts/acceptance_report.py \
     --check .work/three_sample_acceptance/reverified_consistent_summary.json
   ```

### 2.2 其他支撑改动与兼容说明

- `scripts/eval_quality_metrics.py`：
  - `evaluate_sample` 只读连接加 `PRAGMA temp_store = MEMORY`（纯内存排序，不改变锁模式，避免受限 Temp 目录下只读查询因 SQLite 排序临时文件报 `unable to open database file`）；既有 `tests/test_eval_quality_metrics.py` **79 项全部通过**。
  - `scoring_rule_stats` **签名与分母保持不变**（保护既有单元测试），新增“仅结构化评分项”口径放在 `acceptance_report.compute_structured_scoring_metrics` 里单列（调用同一个 `eqm.scoring_rule_stats` 对过滤后的 `structured` 子集计算），并显式给出 `raw_scoring_candidate_count` 与 `excluded_unstructured_scoring_candidates`。
- 原有 6 个测试文件只**补齐前置正文条件，不放宽任何断言**：`test_scoring_requirements.py`、`test_bid_pipeline.py`、`test_section_history_and_jobs.py`、`test_formal_response_contract.py`、`test_clause_conflict_and_ordinary_response.py`、`test_requirement_review_gate_regressions.py`（原测试依赖“空正文也能标 responded / 空章节也能正式导出”的漏洞，在新硬门禁下先补齐测试目标所需的章节正文，再测审批哈希、版本历史、导出权限等原本目标）。
- `.work/` 本地旧文件处置（`.work` 本身 gitignored 不入库）：
  - `run_three_sample_acceptance.py`、`final_zero_force_finalize.py` 保留原内容供复核审计，顶部加默认退出守卫（只有显式设置 `BID_ACCEPT_ACKNOWLEDGE_SIMULATED_HUMAN=I_UNDERSTAND_NOT_HUMAN_REVIEW` 才允许作为历史复现运行），直接运行退出码非 0 并打印指向新脚本的中文提示；
  - `finalize_acceptance_metrics.py` 改为只读重算包装器（调用 `reevaluate_existing_run_dir`，只写 `reverified_consistent_summary.json`，不再覆盖历史 `final_acceptance_summary.json`）。
- `.work/pytest_runner.py`（上一轮为绕沙箱虚拟文件系统加的 `EXCLUSIVE` 锁补丁启动器）本轮停用且未提交：前台普通 pytest 在真实文件系统下 4 线程并发 `BEGIN IMMEDIATE` 与队列原子认领测试全部正常，加 `EXCLUSIVE` 反而会让并发认领测试报 `database is locked`。

---

## 3. 自动化与静态验证结果

| 检查项 | 命令 / 方式 | 结果 |
| --- | --- | --- |
| 后端全量 pytest（最终提交前最终代码快照，SQLite WAL，前台执行，清空 `DATABASE_URL`/`BID_TEST_DATABASE_URL` 与 LLM Key，重定向 `TMP/TEMP` 并指定全新独立 `--basetemp`） | `python -m pytest -q` | **582 passed, 4 skipped, 1 warning in 138.30s**（exit 0；较上一轮 550 净增 32 项新专项测试；4 skipped 为未配置 `BID_TEST_DATABASE_URL` 的 PG 实库集成用例；1 warning 为 Starlette/httpx 弃用提示） |
| 新增专项回归测试（3 个新文件） | `tests/test_round8_quantity_and_material_gates.py`（11 项）、`tests/test_round8_scoring_export_word.py`（8 项）、`tests/test_round8_acceptance_scripts.py`（13 项） | **32 项全部通过** |
| Python 静态检查 | `python -m ruff check backend tests scripts` | **All checks passed!**（exit 0） |
| 前端 JS 语法检查 | 6 个 `frontend/web/*.js`、`frontend/desktop/*.js` 逐一 `node --check` | 6/6 通过（fail=0） |
| 工作台矩阵 DOM 测试 | `node tests/workspace_matrix_dom.test.mjs` | `{"ok":true,"patches":17}`，exit 0 |
| Git 空白检查与忽略规则 | `git diff --check`；`git check-ignore .work/...` | `git diff --check` exit 0；`.work` 全部被 gitignore 忽略，不混入提交 |

> 已在上述最终代码快照（含最后的正文纯数字小标题 `条款 N` 处理与只读重算 `review_distinction` 边界展示）完整执行全量 `pytest`、`ruff`、`node --check`、`node tests/workspace_matrix_dom.test.mjs` 与 `git diff --check`，结果同步记录于 `docs/verification.md` 与 `docs/改动说明.md`。

---

## 4. 正式脚本默认离线全新基线（零外部脚本补正、零风险接受、零批量确认）

运行方式：`python scripts/run_three_sample_acceptance.py --work-dir .work/three_sample_acceptance_official_offline --clean`
- 每个 slug 全新隔离库（SQLite），默认开启 20 项**显式虚构**夹具资产（已上传附件、解析成功并确认为测试可用）；要求保留规则抽取默认 `review_status`（不调用 `/review` 批量确认，`review_status` 分布留存在 `history`）；使用产品规则成章（`generation_mode='rule_offline'`）。
- 结果汇总文件：`.work/three_sample_acceptance_official_offline/final_acceptance_summary.json`（`schema_version='acceptance-summary/v8'`，`pipeline_run_id='run-9ff067a600c3'`，`consistency_valid: true`）。

| 指标 | 01-anyang-service | 02-anhui-goods | 03-customs-docx |
| --- | --- | --- | --- |
| 生成模式 `generation_mode` | `rule_offline`（非 LLM） | `rule_offline`（非 LLM） | `rule_offline`（非 LLM） |
| 初始/最终审查 `open_high` | 15 | 36 | 34 |
| `open_high` 按检查项分布（最终 run） | `mandatory_req_check:1`、`response_matrix:1`、`required_materials:13` | `response_matrix:25`、`required_materials:11` | `response_matrix:20`、`required_materials:14` |
| 当前快照 `formal_status` ★ `responded_valid/total` | **0 / 1**（行保持 `drafted`，未被脚本强标 `responded`） | **0 / 25**（行保持 `drafted`） | **0 / 20**（行保持 `drafted`） |
| 非★强制材料缺口行数（当前快照口径） | 13 | 11 | 14 |
| 未用 `force`（审计与任务 options 扫描无 `force:true` 等） | **true** | **true** | **true** |
| 接口非 force 全链路（审批→check→正式导出）正常走通 | **false**（审批 400 / check 400 / 正式导出 400） | **false**（400 / 400 / 400） | **false**（400 / 400 / 400） |
| 高风险已真实解决 | **false**（15/36/34 项 open_high 原样保留，未做模拟接受） | **false**（36 项保留） | **false**（34 项保留） |
| 真实人工复核完成 | **false** | **false** | **false** |
| 负向验证：存在 open_high 时非 force 审批被拦截 | HTTP 400（符合预期） | HTTP 400（符合预期） | HTTP 400（符合预期） |
| `ai_original` 阶段（此处为离线规则成章原始稿，冻结快照采集） | 已采集（`performed=True`，`generation_mode='rule_offline'`），原始 `open_high=15`、正文占位 0 | 已采集（`rule_offline`），原始 `open_high=36`、正文占位 0 | 已采集（`rule_offline`），原始 `open_high=34`、正文占位 0 |
| `script_adjusted` 阶段 | `performed=false, metrics=null`（未执行脚本补写） | 同左 | 同左 |
| `human_reviewed` 阶段 | `performed=false, metrics=null` | 同左 | 同左 |
| 正式导出 `export_mode='formal'`（`full` / `dark_technical`） | 创建即被门禁 400 拦截（未产出正式文件） | 400 / 400（未产出正式文件） | 400 / 400（未产出正式文件） |
| 草稿预览 `export_mode='draft'`（独立保存） | 成功，含草稿警示、0 占位、0 管道段落、0 数字前缀标题 | 成功，0 占位、0 管道段落、0 数字前缀标题 | 成功，0 占位、0 管道段落、0 数字前缀标题 |
| 仅结构化评分项数（`score:` 项） / 伪评分候选排除 | 8 / 0（原始抽取本轮非冲突评分候选 8 条全为 `score:`） | 14 / 0 | 4 / 0（另有 5 条要求处于 `conflict` 不进入候选） |
| 结构化评分项：自身区块有效率 / 正文材料完整率 / 证据充分率 | 100% / 100% / 0%（评分行全部 `drafted`，证据未闭环） | 100% / 50% / 0% | 100% / 25% / 0% |

**这张表说明了什么**：去掉外部脚本的“补写正文 + 全标 responded + 自动 accepted + 批量 confirmed”后，产品默认管线产出的条款远未达到正式交付状态。修复前这些问题被脚本和放宽的门禁藏住了；修复后系统**诚实地在审批/正式导出环节拦下**，同时提供带明显草稿水印与保留 `【待补充】` 提示的 `draft` 预览通道供编制人员查看和继续修改。这才是“硬门禁绕不过”的真实含义。

---

## 5. 三阶段质量独立报告（复核要求的核心口径）

复核要求将 **AI 原始成稿质量 / 脚本补正后质量 / 真实人工复核后质量** 三者独立统计，并区分“未用 force / 接口正常 / 高风险真解决 / 真实人工复核”。本轮通过不同来源的数据分别给出，**明确标注每种来源能代表什么、不能代表什么**：

### 5.1 来源 A：正式脚本默认离线全新运行（`generation_mode='rule_offline'`）

- 可复现命令：`python scripts/run_three_sample_acceptance.py --work-dir .work/three_sample_acceptance_official_offline --clean`。
- **三阶段状态**：
  - 初始原始成稿（离线规则成章，非 LLM）：已冻结库快照并采集（见第 4 节表）。
  - `script_adjusted`：`performed=false`（未开启 `--allow-script-body-edits`），`metrics=null`。
  - `human_reviewed`：`performed=false`（无真实人工复核），`metrics=null`；`human_review_completed=false`，`business_acceptance_passed=false`。

### 5.2 来源 B：第 7 轮真实 LLM 库副本 → 干净目录重建并迁移已有 AI 正文（不调 LLM）

- **目的**：验证本轮新规则处理“上一轮真实 LLM 写出的正文”时，伪评分章节/伪标题/管道残留/目录页码偏移与评分覆盖误报是否消除，以及硬门禁是否如实拦截残余缺陷。
- **方法（严格披露）**：
  1. 每次运行前从原证据库（`.work/three_sample_acceptance/db_runs/<slug>/storage/data/bid_agent.db`）用 SQLite `backup` 重新复制到独立隔离目录 `.work/round8_word_verify/<slug>/`（绝不改原库）；
  2. 用本轮 `bid_outline.outline_from_requirements(..., save=True, require_gate=False)` 生成**全新 `bid_version_id` 的干净目录**（其中评分章节只来自结构化 `score:` 项）；
  3. 把旧库已有正文按非 `score_` 的 `section_key` 以及 `score:` `field_key`（经新旧 `score_coverage.field_key_mapping` 转换）迁移到新目录（`save_section(mark_generate_gate=False)`），**未调用 LLM、未调用外部正文改写模板、未把任何响应行改标 `responded`**。新标书版本的响应行保持初始默认状态。
- **实测结果**：

| 指标 | 01 | 02 | 03 |
| --- | --- | --- | --- |
| 干净目录总章节数 / 其中 `score_` 评分章节数 | **14 / 8** | **24 / 15** | **12 / 4** |
| 迁移的非空正文章数 | 14 | 23（另 1 章旧库正文即为空） | 12 |
| 伪评分章节（如 `（7.1分）`、`（0.5分）`） | **0** | **0** | **0** |
| 包号评分章节标题示例 | 评分项与包号匹配 | 评分项与包号匹配 | 已出现 `投标人业绩（第2包）（5分）` 等带包号标题 |
| `score_coverage` 审查发现 `score_coverage_findings` | **`[]`**（旧误报消除） | **`[]`** | **`[]`**（旧轮 5/9“评分覆盖检查”高风险误报不再产生） |
| 草稿 DOCX 内 `【待补充】` 处数 | **50**（旧 AI 正文残留原样展示，未隐瞒） | **21** | **7** |
| 草稿 DOCX 管道竖线段落 / 管道分隔行 | **0 / 0**（旧轮正式导出 01 有 19 段管道残留） | **0 / 0**（旧轮 21 段清零） | **0 / 0** |
| 带原始数字编号前缀的 Heading 段落（如 `1.1 3.4...`、`2.4`） | **0** | **0** | **0** |
| TOC 缓存条目（`TOC 1` / `TOC 2`） | 12 + 14 = **26** | 12 + 24 = **36** | 12 + 10 = **22** |
| HTML 注释 / 内部 `evidence-bind` 标记残留 | **false**（0 泄漏） | **false** | **false** |
| 非 force 审批实测结果 | **阻断**：`1 条★要求未正式响应、缺少正文或材料：★服务所涉货物材料设施的不接受负偏差...` | **阻断**：`25 条★要求未正式响应、缺少正文或材料...` | **阻断**：`20 条★要求未正式响应、缺少正文或材料...` |
| 正式导出预检 `validate_export(export_mode='formal')` | **阻断**（同上述 ★ 未闭环原因） | **阻断** | **阻断** |
| 本复验对应的三阶段归类 | 因复用了上一轮“已经受过旧外部脚本补写”的正文，**不能冒充纯 `ai_original`**，也不能冒充 `human_reviewed`；在报告中作为“干净目录重建 + 历史 LLM/脚本正文只读迁移”的独立复验列示 | 同左 | 同左 |

- **补充口径说明**：探针脚本中 `non_star_material_accept_attempt` 曾打印 `ACCEPTED` 的记录经核查选错了目标——它挑中的是一条 `response_status='drafted'`（尚未标正式响应）的非★材料提示发现；按产品契约，非★材料硬门禁（`require_non_star_mandatory_materials`）与正文硬门禁一致地作用于**声称正式响应（`responded`）且 `is_mandatory=True`** 的行，未标 `responded` 的非★行允许走人工 `accepted` 风险承担。对 `responded` 非★强制材料缺口的 `decide(accepted)` 阻断，已由 `tests/test_round8_quantity_and_material_gates.py` 在真实 HTTP 链路用确定性断言验证（返回 400 且错误文案含 `非★强制要求正式响应缺少证明材料`）。
  - 边界透明说明：非★ `drafted` 行的材料提示仍可通过产品 `/decide` 接口被人工 `accepted`（这是产品设计允许的非强制条款风险承担通道，记录 `decided_by`/`notes`/时间并留审计）。所以**脚本如果自动调用该接口，仍然可以把非★ `drafted` 风险提示的 `open_high` 清零**——这正是为什么不能以“open_high=0 + HTTP 200”宣称人工复核完成，而必须依靠本轮新增的 `simulated_risk_decision_count`、默认零自动决策和 `human_reviewed` 凭据机制。

### 5.3 来源 C：对上一轮旧运行目录的只读重算（`--from-run-dir`）

- 原库上一轮正文已混有旧外部脚本改写与自动 `accepted` 决策，因此**无法从当前数据库状态无损反推出未受污染的纯 `ai_original`**：
  - `quality_stages.ai_original.performed = false`，`metrics = null`，`reason` 明确写明原因；
  - 当前库里留存正文的实测指标归入 `script_adjusted`（`performed = true, actor_kind = 'script'`），`provenance` 注明“历史脚本补正留存正文的当前只读重算，本轮未做任何补写”；
  - `human_reviewed.performed = false`；`review_distinction` 四个字段中前三个为 `null`（只读重算未新发起审批，且库内 `open_high=0` 是旧脚本历史 `accepted` 所致，不能据此认定高风险真解决），`real_human_review_completed=false`。
- 当前同一快照重算的 `formal_status`：01 **1/1**、02 **25/25**、03 **20/20**（旧库里最终落盘时的响应状态与逐条 `star_items` 完全一致，预算条款在最终落盘时已被后续轮次改写；旧汇总里残留的 `19/20` 是更早一轮未刷新的 `formal_status_before_approve`——通过对比 `history.prior_formal_status_before_approve` 与当前 `formal_status` 可直接验证 P0-3 根因）。
- 结构化评分口径下非结构化伪评分候选排除数：01 **14**、02 **12**、03 **5**（共 31 个旧库非结构化 `category='scoring'` 候选被剔除出评分项统计）。

### 5.4 若要获得真实“LLM `ai_original`”与“真实 `human_reviewed`”应怎么操作

1. **真实 LLM `ai_original`**：在 `.env` 配好有效 `LLM_API_KEY` 后运行 `python scripts/run_three_sample_acceptance.py --use-llm --work-dir .work/three_sample_llm --clean`。脚本会在成章 worker 刚结束、任何脚本干预或人工 PATCH 之前自动做 `sqlite3.backup` 冻结快照（`<work-dir>/snapshots/<slug>-ai-original.db`），并记录 `generation_mode='llm'`。剩余 `ai_original` 指标即为纯模型首稿（含当时抽取默认状态）的真实指标。
2. **真实 `human_reviewed`**：业务负责人在产品界面（`workspace.html`）逐条核对招标要求、上传并确认**真实企业资质/合同/人员附件**、修改正文消除 `【待补充】`、处理或书面接受残余失分风险、完成审批与 check 后，由该负责人本人运行：
   ```bash
   python scripts/acceptance_report.py --capture-human-snapshot \
     --db <其项目隔离库路径> --reviewer "真实姓名" \
     --attestation "已逐条核对全部★/强制条款响应正文与企业证明材料原件" \
     --sample-dir <对应样例目录> --out human_stage.json
   ```
   该命令只读采集数据库与已导出产物，生成带 `reviewer`/`attestation`/`reviewed_at`/`content_hash` 的 `human_reviewed` 条目；未通过界面真实操作时该阶段永远保持 `performed=false`。

---

## 6. Word COM 真实渲染页码与 PDF 验证

测试方式：本机安装版 Microsoft Word（`New-Object -ComObject Word.Application`，`Visible=$false`，`DisplayAlerts=0`）。每次复制 DOCX 到独立渲染副本，用全新 `Word.Application` 实例打开，先 `$doc.Repaginate()` 再读取 `ComputeStatistics(2)`（总页数）与第一个样式为 `Heading 1`/`标题 1` 段落的 `Range.Information(3)`（`wdActiveEndPageNumber`），随后执行 `Fields.Update()` + 循环 `TablesOfContents.Item(i).Update()` + `Repaginate()`，再读页数与首 H1 页码，并 `ExportAsFixedFormat(pdf, 17)` 导出 PDF。关闭时仅清理本次新产生的 `WINWORD` PID，不动用户原有进程。

### 6.1 第 7 轮真实 LLM 正文迁移干净目录的草稿（最终代码生成）

| 样例 | 刷新域前页数 → 后页数 | 总页数变化 | 正文首 H1 页码 前 → 后 | **正文页码偏移** | PDF 导出 |
| --- | --- | --- | --- | --- | --- |
| 01（LLM 正文迁移版） | 284 → 284 | **0** | 3 → 3 | **0**（上一轮为 +15 页） | 成功 |
| 02（LLM 正文迁移版） | 295 → 295 | **0** | 3 → 3 | **0**（上一轮为 +15 页） | 成功 |
| 03（LLM 正文迁移版） | 190 → 190 | **0** | 3 → 3 | **0**（上一轮为 +11 页） | 成功 |

### 6.2 正式脚本全新离线规则成章草稿（最终代码生成）

| 样例 | 刷新域前页数 → 后页数 | 总页数变化 | 正文首 H1 页码 前 → 后 | **正文页码偏移** | PDF 导出 |
| --- | --- | --- | --- | --- | --- |
| 01（离线全新） | 276 → 276 | **0** | 4 → 4 | **0** | 成功 |
| 02（离线全新） | 305 → 305 | **0** | 4 → 4 | **0** | 成功 |
| 03（离线全新） | 199 → 199 | **0** | 3 → 3 | **0** | 成功 |

**关于目录域 Range 段落数 `Paragraphs.Count` 多 1 的透明说明**：Word 刷新后 `TablesOfContents.Range` 会把末尾域结束符所在的空段落一并包含进 Range（例如 38→39、48→49、36→37），因此该 API 返回值会 +1；但按非空目录行统计、按目录分页块统计、以及**正文首章与全篇总页数实测**均完全一致（总页数变化 0、首章页码偏移 0），证明不是上一轮那种目录膨胀。

**TOC 页码偏移修复的关键因果链（备查）**：
1. 第一轮改缓存条目时只把条目数补对，刷新后仍 +1 页。逐段检查发现：Word 刷新目录时会把标题的**自动编号文本**写进目录项（如 `'1 封面与投标函\t5'`、`'1.2 信息补充说明\t8'`），而缓存没写 `'1 '`/`'1.2 '` 前缀，导致临界长度标题多折行；
2. 加上编号前缀后仍 +1 页，逐段 dump 样式发现：我们用 `doc.styles.add_style('TOC 1')` 创建的样式 `w:name` 是**大写 `'TOC 1'`**，而 OOXML 内置目录样式的规范名是**小写 `'toc 1'`**（`w:styleId="TOC1"`）。Word 刷新时不把大写名自定义样式当内置样式，自己新建了一个 `name='toc 1'` 的样式并继承了我们给 `Normal` 设置的 **1.5 倍行距**，导致 26 条目录从 1 页变 2 页；
3. 改为直接写入标准内置样式 XML（`w:styleId="TOC1"`、`w:name w:val="toc 1"`、显式单倍行距 `w:line="240" w:lineRule="auto"`、`space_after=40`、右对齐点引导线制表位），缓存段落与刷新后段落共用同一内置样式定义，同时写入 `1 ` 编号前缀缓存文本，页码偏移随即归零。

**残余排版说明**：章节本身的层级连续性已由 `level_stack` 保证（`1→3→3→1→2` 输出为 `1→2→2→1→2`）；正文 Markdown 自带的 `###` 若直接放在一级章节下，按产品既有测试 `test_markdown_h4_to_h6_map_to_real_word_levels_with_fallback` 规定的“Markdown 级别映射（保留 H4–H6 映射）”契约仍映射为 `Heading 3`。本轮未为迎合跳级外观而推翻该既有契约。人工逐页肉眼排版校对仍未执行。

---

## 7. 仍然存在、并未被“假绿”掩盖的业务与质量短板

这些问题本轮**没有被宣称已解决**，只是现在不再被外部脚本或放宽的门禁掩盖：

1. **真实企业材料仍然缺失（最大业务风险）**：公开样例 + 虚构夹具并不等于真实企业投标。只要项目没有关联覆盖对应资质/合同/证明的有效附件资产，非★强制项材料缺口就会真实存在（默认离线全新运行仍有 13/11/14 行缺口；LLM 正文迁移副本在未人工标 `responded` 时也有大量资格/废标/材料风险）。
2. **证据充分率与材料完整率靠门禁无法凭空变好**：本轮提升的是“缺材料/带占位不能再冒充已完成正式响应”的真实性。评分项证据充分率、强制条款证据充分率在缺乏真实企业资产与逐条绑定的情况下依然很低（离线基线结构化评分证据充分率为 0%，与上一轮 0% 证据充分现实一致，上一轮只是把这些行强标成 `responded` 让表面响应率显得高）。要真正提高证据充分率，需要用户上传真实企业资产库、核对资产字段并改进生成证据绑定质量。
3. **`【待补充】` 残余占位仍来自生成层能力**：第 7 轮历史 LLM 正文里本就有未填的人名/参数等（50/21/7 处），本轮正确地把它们显示在草稿里并阻止它们进入正式文件；消除这些占位需要真实项目信息或人工填写，不能靠导出脚本偷偷删掉占位字符串（产品也没有删字符串假装完整，而是正式导出直接阻断）。离线全新规则成章正文占位为 0 是因为规则成章不编造事实、未映射内容默认不冒充分条款 `responded`，其对应条款正文实质响应率本身也未达正式要求（见第 4 节 `open_high`）。
4. **废标对齐规则的部分概括偏差仍未专项重构**：上一轮提到的 `rejection_alignment` 把「投标报价超出预算（任一投标人即无效）」概括为「投标报价均超过采购预算」的标题概括/跨章报价核对问题，属于抽取与跨章语义匹配改进项，本轮未重写该规则（在新默认运行里对应项如实作为风险呈现，不再被脚本自动 `accepted` 掩盖）。
5. **抽取噪声与目录对齐粒度**：默认不批量确认要求时，部分被粗分类为章/节标题的抽取项仍会以非评分要求身份进入目录对齐，增加通用章节数量（非评分章节数多于精简基线）；评分项本身已通过 `is_structured_scoring_item` 保证干净（8/14/4 个真 `score:` 项），后续可在抽取去噪与目录合并策略上继续收敛，但不属于本次门禁真实性范畴。
6. **在线预览时的脚本测试与脚本代码定位**：`.work` 下旧脚本即便加守卫，物理文件仍留在本地工作区（gitignored）；在干净 clone 中不存在 `.work` 脚本，正式验收只依赖已入库的 `scripts/run_three_sample_acceptance.py` 与 `scripts/acceptance_report.py`。
7. **迁移后旧 `bid_sections` 伪评分行清理策略**：`outline_from_requirements` 新建目录已不含伪评分章节，`rebuild_matrix` 与活跃矩阵列表已过滤伪评分行；但对**历史已存在的旧标书版本**（如第 7 轮直接生成的 `bid_version`），其 `bid_sections` 表里旧的 `score_*` 伪评分章节行不会被自动物理删除（保留历史可追溯），只会在**新建目录/新版本**时消失。若用户希望旧版本立刻清除伪评分章节，可在工作台重新生成目录（生成新标书版本）后迁移已确认正文，或使用矩阵的孤儿/非活跃标记。本轮测试与离线复验均通过新建干净标书版本验证，未对原库旧版本做删除操作。

---

## 8. 验证缺口清单（未执行项）

- **未调用付费 LLM 重新生成三份模型首稿**：`--use-llm` 路径在 `run_three_sample_acceptance.py` 中已实现（含冻结 `ai_original` 快照），但本轮未实跑（额度与成本授权原因）。
- **未执行真实人工复核**：`human_review_completed` 全为 `False`；`human_reviewed` 采集入口已实现并有凭据校验单测，但未由真实业务负责人签字操作。
- **未跑 PostgreSQL 实库测试与数据库迁移验证**：`BID_TEST_DATABASE_URL` 未设置，4 项 PG 测试 skipped。本轮代码无新增表、无新增列（`export_mode` 存于既有 `jobs.options_json` 与导出参数），SQLite platform 仍为 v15 / PostgreSQL Alembic 仍为 `b08_0007`。
- **未做真实浏览器多角色点击与权限切换验证**：接口链路使用 FastAPI `TestClient`（`BID_AUTH_ENABLED=false` 本地管理员）与 Worker 执行器。
- **未在 macOS / Linux 实机执行测试与脚本**：脚本与产品改动均使用 `pathlib`、相对仓库根路径与显式 UTF-8，无盘符硬编码，但跨平台实机运行未验证。
- **未做 Word/PDF 人工逐页排版校对**：仅做了结构 XML 断言、python-docx 文本检查与 Word COM 页码/PDF 导出验证。
