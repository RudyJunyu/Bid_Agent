# 项目架构梳理

第十轮补充（2027-01-01，收口第九轮未闭合漏洞）：材料硬门禁改由 `core/material_obligations.py` 与 `services/material_readiness.py` 产出的结构化 `unmatched_proof_materials`（明确证明义务）驱动，与客户端可改 `is_mandatory` 和解耦，并与普通资产匹配提示（`asset_hint`）、明确免除义务（`exempt`）三分离；要求驳回分普通项（非空 `review_note`）与保护项双人独立审批（新表 `requirement_rejection_requests`，SQLite platform v16／PG `b08_0008`），获批或普通驳回变更在同一事务撤销已有 run 批准并重开 `check`，裸 `review_status='rejected'` 无凭据不豁免；量化校验在 `core/clause_substance.py` 改为结构化 `(obj, action, pkgs)` 描述子、包号精确相等与承前省略主语继承（删除第九轮双字重叠与“故障”特判）；验收汇总 schema 升为 `acceptance-summary/v9`，`build` 与 `validate` 共用 `_pipeline_facts`，补齐人工 `metrics.formal_status` 内部一致性、`reviewed_at` 时序约束、正式合并 CLI `--merge-human-snapshot` 与 `--check --verify-db`（面向隔离 SQLite 快照库的 `mode=ro` 重算核验）。路由与仓储边界不变（路由只做参数/鉴权/HTTP 适配，新表读写均在 `repositories/requirements.py`）。详见[投标闭环](../implementation/bid-pipeline.md)与[第十轮专项重构验收报告](../evaluation/2027-01-01-round10-gate-and-acceptance-refactor.md)。

第九轮补充（2027-01-01，部分结论已由上方第十轮勘误收口）曾将原始要求的强制性判断集中到 `core/waivers.py::is_source_mandatory`，并尝试量化特判与人工快照绑定。第九轮改动引入 `is_source_mandatory` 函数集中判定这一层保留，但其关键词表、量化特判和汇总校验不足以闭合外部变体绕过。

第五轮补充（2026-12-20）：目录与矩阵共用 `score_coverage.clause_chapter` 定位按包子章节。审查决定与批准在事务中读取要求和矩阵，检查闸门核对项目最新标书，正式导出核对待导出的快照。三处共用 `core/waivers.py` 的 ★ 正式响应判定。离线入口 `scripts/offline_quality.py` 只向新建副本写入，直接渲染草稿，不生成生产导出记录。参见[第五轮验收](../evaluation/2026-12-20-round5-offline-acceptance.md)。

更新至 0.3.0：在工程重组和 Docker 基础上落地 B01–B06。详细数据模型、状态机和接口见 [实施说明](../implementation/b01-b06.md)。

## 1. 原工程情况

原根目录有 22 个 Python 文件，业务 API、解析、Prompt、SQLite、模型访问和 Agent 示例混放。`bid_parser_api.py` 约 1,818 行，`bid_database.py` 约 2,806 行，Electron `renderer.js` 约 3,581 行。没有测试目录、Dockerfile、Compose 或 CI。

原运行方式是 Windows 脚本安装 Python 和 npm 依赖，再由 Electron 寻找并启动本机 FastAPI。数据库相对 Python 文件定位，Chroma 相对工作目录定位，目录移动会改变数据位置。原 `.chroma` 数据和迁移 ZIP 已进入版本管理。

业务并非从零开始：已有文档分章节、规则抽取、模型抽取、审查、SQLite 知识库、FTS 与可选向量检索，以及目录／章节草稿生成。但“有表”“有按钮”“有接口”不等于完整业务闭环。

## 2. 本次实际运行架构

```mermaid
flowchart LR
  Browser[浏览器 / Electron] --> Nginx[Nginx web :8080]
  Nginx --> Web[文档工作台 / 原分析工具]
  Nginx -->|/api| API[FastAPI api]
  API --> Repos[Repository]
  Repos --> Connection[统一 db_connection]
  Connection --> DB[(SQLite WAL 或 PostgreSQL / 任务 / outbox)]
  API --> Originals[(原件持久卷)]
  DB --> Worker[worker：数据库轮询认领]
  Worker --> Originals
  Worker -->|结果 / 状态 / 事件| DB
  Worker --> Tasks[解析 / 要求精抽 / DOCX 与可选 PDF 导出 / 章节批量生成]
  API --> Legacy[旧分析 / 知识库 / 检索 / 标书工具]
  Legacy --> DB
  Legacy --> Models[可选 LLM / Chroma / 本地模型]
```

只有 `web` 发布宿主机端口。浏览器默认请求当前站点 `/api`，部署到服务器后不会误连浏览器所在机器的 8000 端口。Nginx 禁用响应缓冲，并保留长请求读取超时，以支持原有 NDJSON 流。

FastAPI 使用单进程，Worker 是独立进程且同一时间只跑一个后台任务进程。默认 SQLite，设置 DATABASE_URL 可切换 PostgreSQL。后者由 Alembic 显式升级，启动仅核验版本，写事务使用 advisory lock 保持串行语义；schema owner 与应用账号分离。完整版本地向量索引仍为 Chroma PersistentClient，项目证据检索另使用可重建的持久哈希向量；原件仍为单机对象卷，不能据此宣称多主机扩容已验收。

## 3. 各层职责与边界

| 目录 | 当前职责 | 后续约束 |
|---|---|---|
| `api/routes` | 参数、HTTP 返回、文档上传、项目与知识库入口、只读投标分析三视图（`analysis.py`） | 新业务规则进入 service；路由不写新 SQL |
| `schemas` | Pydantic 请求／响应 | 输入上限、业务枚举、版本兼容集中定义 |
| `services` | 统一分析引擎、后台任务编排、证据检索与投标闭环、评分表结构化解析与规范化同步（`scoring_table.py`／`scoring_requirements.py`）、投标分析三视图（`bid_analysis.py`）、权威材料缺口纯计算（`material_readiness.py`）与评分身份覆盖（`score_coverage.py`） | HTTP 只负责协议适配；解析／精抽／导出／章节生成共用数据库任务 |
| `repositories` | 项目、知识库、权限、版本、任务和 outbox 数据访问 | 经 db_connection 统一选择 SQLite／PostgreSQL，禁止业务旁路直连 |
| `parsing` | 文档格式识别、PDF／Word 解析、图像信息 | 产出统一 ParsedDocument，不直接调用页面逻辑 |
| `analysis` | 规则候选、Prompt、JSON Schema、清洗、预筛 | 证据引用与业务字段分开，不将推测写成事实 |
| `rag` | 章节召回、关键词／向量融合、重排 | 查询必须携带项目／租户范围；索引允许重建 |
| `generation` | 规则目录、证据上下文、章节初稿 | 后续加版本、待补材料、响应矩阵及导出 |
| `review` | 关键词覆盖、原文对照、溯源评分 | 评分是辅助信号，不表示法律或投标合规结论 |
| `infrastructure` | 数据库连接／迁移／离线导入、对象存储、LLM／MinerU、Word 渲染（`docx_export.py`／`docx_markdown.py` 负责编号/层级/管道表清洗与预写缓存 TOC） | SDK 和外部协议不外溢到领域模型 |
| `core` | 项目路径、环境变量、模型名称映射、正文实质与量化主语判定（`body_validity`／`clause_substance`）、材料缺口与豁免/硬门禁规则（`material_gaps`／`waivers`） | 不保留请求级全局可变模型配置；核心纯规则不直接依赖 HTTP 路由 |
| `agents` | 顺序 Plan-and-Solve 示例 | 目前不负责主业务流程，不宣称已接入主链路 |
| `frontend/web` | 阶段式文档工作台 + 原分析界面；共享认证状态 | 原生 JS 统一项目／请求代次状态，SSE 为主、活动任务轮询兜底 |
| `frontend/desktop` | 可选网页窗口 | 无本地 Python 拉起、无 Node 渲染权限 |

这是模块化单体的持续收敛，而非严格领域隔离。`services/analysis_engine.py` 已统一旧同步分析、上传流式分析与编辑后流式分析；`documents.py` 只保留 HTTP／上传／NDJSON 适配。`database.py` 仍同时包含旧业务建表、数据访问和清洗，解析器文件也仍承担多种格式，后续拆分须先固定回归契约，避免用目录搬迁代替职责解耦。

补充边界（2027-01-01 第八轮）：权威材料缺口以 `services/material_readiness.py` 纯计算为准，由 `repositories/responses.py` 读取时挂载到 `authoritative_material_gaps` 与 `missing_materials`，供审批、`check` 与导出共享，路由与前端不再作为缺材料事实源。正式验收脚本入库至 `scripts/run_three_sample_acceptance.py` 与 `scripts/acceptance_report.py`（只编排公开 HTTP API 与 Worker 执行器，不直接写业务库；只读重算使用 `mode=ro`），`human_review_completed` 与 `business_acceptance_passed` 在技术上与脚本模拟行为隔离。

## 4. 实际数据链路

### 文档工作台（默认入口）

1. 校验登录和项目权限，保存原件到对象目录；版本元数据进入选定数据库。
2. 创建解析任务与 outbox 记录，HTTP 返回 202；Worker 按数据库状态认领。
3. Worker 校验原件哈希，解析并规范化为 ParsedDocument；状态、结果与事件持久化。
4. 页面优先通过 SSE 接收任务事件，断流时仅对活动任务做低频轮询；任务进入终态后再刷新相关业务链。可按版本下载原件、查看结果与 Markdown，成功结果可交接给管理员旧工具。
5. 未认领任务由 Worker 直接轮询 `jobs` 表认领（`outbox` 仅作同事务审计账本）；恢复扫描只处理租约过期的 `running`／`cancelling` 任务（空闲只读预检不开写事务，`cancelling` 过期收尾为 `cancelled`）；新版本不会覆盖旧结果。
6. B07 要求清单抽取／确认后，经 `project_stages` 闸门进入目录、章节、资产、检索、矩阵、审查审批及导出，详见 [bid-pipeline](../implementation/bid-pipeline.md)。章节正文每次实际变化写入 `bid_section_versions` 不可变快照，可查看历史、行级对比并以新版本恢复；批量章节生成作为 `section_generation` 数据库任务由 Worker 逐章执行（默认跳过已有实质正文和人工 responded／waived 章节），单章失败隔离并汇总结果。企业资产附件解析作为 `asset_parse` 数据库任务由同一 Worker 执行：复用统一解析管线，结果写入 `enterprise_asset_parses`，按标签规则抽取证书／业绩字段写入 `enterprise_asset_fields` 并保留原文摘录、章节路径与页码；人工确认字段同步资产主数据并按约 800 字切块进入项目证据库（已确认字段另生成 `confirmed_field` 块），过期／停用资产块不参与检索与成章；成章时可用资产可附带最多两条附件证据摘录。B08 已具备双库运行、逐表校验迁移和独立恢复验证（当前 SQLite v16／Alembic `b08_0008`；企业资产拆分审核／启停／有效期维度，批量成章按章读取轻量响应快照并细分跳过原因，响应行显式记录人工字段来源，评分冲突保留待核对原因），正式生产切流与 B16 容量签字仍未执行。2026-12-17 起，`scoring_table.py` 从解析表块／扁平文本确定性抽取评分项（跨页截断行合并），`scoring_requirements.py` 以 `field_key` 独立身份同步为要求项并接入抽取落库、目录规划、响应矩阵、评分覆盖、材料缺口与证据成章，`bid_analysis.py` 提供评分分析、资格与废标风险清单、材料缺口三视图（只读组合，无新表），审查升级 `compliance-v4` 增加跨章节一致性检查（跨章冲突判定、金额/期限归一、姓名边界与占位符过滤）；复核二轮增加预览只读、评分升级时关联人工响应与未匹配旧候选的 `conflict` 待核对保护、驳回项身份保持以及人工确认分值优先展示；复核三轮增加目录评分身份映射（`field_key_mapping`／`requirement_mapping`）贯通响应矩阵与评分分析、包组隔离的成章证据、生成路径过滤 `rejected`／评分 `conflict`、响应矩阵全状态人工字段保护、统一分值解析（纯数字／0 分／小数）与直接重新抽取的旧候选合并保护；复核四轮增加显式人工字段来源（`manual_fields_json`）与章节链接来源（`manual`/`auto`/`legacy`）、历史跨包错误映射重建纠正、人工跨包冲突保留告警、最终章节确定后的响应状态／缺失材料重算，以及连续部分抽取时未覆盖结构化评分草稿转为 `conflict` 并记录 `review_note` 保留原始证据；复核五轮增加历史响应首次 PATCH 兼容（统一转 `dict` 读取）、工作台矩阵差量 PATCH（`matrix-patch.js` 仅提交变化字段、未变状态不阻止章节移动重算）与响应摘要／备注独立输入和独立保护；复核六轮将工作台矩阵编辑状态改为 `MatrixDraftStore` 按项目／标书版本／响应行隔离草稿，移除全局脏标记，切换版本即清空旧矩阵视图并拦截旧保存事件，保存／后台刷新与失败重试均保留其他行及当前行未提交输入；复核七轮将草稿细化为字段级差异（仅保存变化字段，渲染时叠加到最新服务端行值），保存返回仅在草稿未再变化时清除，保留请求期间继续编辑的内容；复核八轮按 PATCH 返回的新服务端行值重算保存期字段级差异，仅保留请求期间触及字段的当前输入，解决保存期间改回原值丢失与交叉编辑后覆盖他人更新的问题；复核九轮增加同行保存互斥，刷新矩阵时按 `matrixSaves` 同步禁用保存按钮并在保存入口拦截重复请求，首个请求完成前不允许再次提交但保留期间编辑；复核十轮（综合审查修复）增加矩阵内容变化同事务撤销审批并重开 check（未变重建不撤审批）、章节批量生成最终写入事务校验 Worker 租约、评分身份纳入维度／条款号／occurrence 并保留歧义同名项、按章证据严格按人工 `section_id` 匹配并取消标题包含匹配、历史附件字段仅留痕不同步主数据且新附件版本需重审、矩阵加载令牌丢弃过期刷新并支持响应行 `expected_updated_at` 乐观锁；首轮真实三样例基线报告见 [2026-12-17-baseline](../evaluation/2026-12-17-baseline.md)。第三轮增加 `analysis/clause_rules.py`（22 条资格／废标确定性规则候选并接入规则／混合抽取，带证据位置；解析块缺少物理页码时页码为空），正式 Word 导出补充 Word TOC 域、评分索引表、商务／技术偏离表与全量响应矩阵（取消 80 行截断）；真实 Chrome 双标签并发／刷新乱序与三样例真实模型全流程重跑均已验收，详见 [verification](../verification.md)。第四轮综合复核增加：同名评分项人工确认精确身份匹配（禁止跨规范 key 标题占用）；`approval_content` 内容摘要绑定审批并阻断审批后的要求／评分／章节／矩阵／偏离变化导出；响应行 `deviation_status`／`deviation_description`／确认独立建模，Word 偏离表按偏离字段输出且内部备注不导出，模板按技术标／商务标／完整标书隔离评分索引、矩阵与偏离表；矩阵草稿三方比较与同字段冲突显式解决；条款规则上下文／否定条件与负样本精确率评测；歧义评分项进入 `conflict` 待人工核对并区分暂估／已确认总分；`docx_markdown.py` 原生渲染 Markdown 标题／加粗／列表／表格并清理内部标记与重复静态目录；SQLite v14／`b08_0006` 追加 `compliance_runs.content_hash` 及偏离字段。2026-12-18 增补：`repositories/export_snapshots.py` 以单个可重复读事务读取标书／要求／响应快照，审批摘要计算与 Word 渲染统一复用该快照；`missing_materials_list` 输出 `requirement_category`／`section_key` 修复分册缺失材料过滤。2026-12-18 质量验收修复轮：`mandatory_star_check` 仅对技术／商务／评分要求生效并区分章节级粗要求与真 ★／▲ 缺失，`cross_section_consistency` 忽略日期起始年与业绩表上下文；`evidence_section` 规则拼装去样板占位、LLM 提示仅对真实缺失事实写 `【待补充】`；暗标模板按投标人名称与可用资产主体／证书编号脱敏，`inspect_docx_structure` 统计身份词泄漏；Word 表格与缺失材料附录清理内部 HTML 注释／页标记。三样例非强制审批闭环与质量验收结果见 [2026-12-18 质量验收报告](../evaluation/2026-12-18-quality-acceptance.md)。复核后修复：`draft_section_with_llm` 清洗后无实质正文时拒绝写入并保留原章节与版本；暗标身份词弹性匹配空格／换行／Markdown 变体并覆盖封面、文档属性与页眉页脚扫描，残留泄漏阻断导出，词表扩展为项目（含停用／过期）与组织资产库；`mandatory_star_check` 支持编号／表格前缀的 ★／▲；`cross_section_consistency_check` 按章节类型与同行标签／表头识别历史业绩；`clean_internal_markup` 清理未闭合或孤立注释残片。离线质量指标由 `scripts/eval_quality_metrics.py` 汇总（必填事实缺失率、强制条款逐条响应与 ★／▲ 条款抽取覆盖率、评分规则统计、无证据事实、重复段落、空章节、暗标泄漏、人工修改比例）；复核二轮修复评分规则与具体强制条款分离（分母为 0 显示「未检出／无法评估」）、暗标扫描覆盖 DOCX 包内全部页眉页脚等 XML 部件、空输出校验与导出共用内部标记清理、组织资产身份字段无分页查询及失败阻断暗标导出、截断内部标记有限清理与残留检测。复核三轮：暗标统一扫描正文与全部 `/word/*.xml` 并按本地属性名识别 `descr`／`title`／`alt` 图片替代文字（扫描失败阻断导出）；完整 HTML 注释整体清理、截断标记仅删除 token 保留后续正文，残留检测接入成章校验与导出渲染；★／▲ 源文候选改为完整条款精确去重、抽取覆盖率改为逐条文本匹配成功数（新增 `matched_clause_count`）；评分规则拆分草稿覆盖／正式响应／豁免／证据充分率，不再把 `drafted` 计入正式响应。复核四轮：截断注释判定仅接受换行后独立成行的 `:数字` 页尾，完整特殊注释整体清除，`docx_export` 对封面／章节／大纲／缺失材料标题与表格统一清理并做保存前全文残留终检；暗标扫描增加原始 OPC 包 `embeddings` 路径／内容类型／关系类型预检与全部 XML 属性检查（批注／修订作者等）；离线质量指标取消条款 120 字截断与数字误删、改为来源定位＋一对一独立条款映射，并将证据充分率更名为正文及材料完整率（排除 `uncovered`，不等同证据充分）。复核五轮：新增 `clean_internal_markup_strict()` 分离模型输出／正式导出严格清理与原件解析宽松恢复，多行完整注释整体删除、未闭合标记阻断；暗标扫描改用身份语义属性白名单并限制 `app.xml` 身份字段，排除字体／主题／颜色／坐标等格式属性误报，同时补充 `.rels` 外部／超链接目标与孤立 XML 身份扫描；★／▲ 候选按同行下一有效标记／表格单元格与跨行结构续行切分，来源 `offset`／`line` 通过清理位置映射回原始 Markdown。复核六轮：`source_mandatory_clauses()` 改为正文流＋表格单元格两遍扫描，支持 `1.1.31图书` 多级编号、跨页软断点续文（page／table／mineru 注释折叠并剥离重复 Markdown 表格）、独立标记列／反向列／图例与产品名标签区分，去重改为正文全保留＋表格重叠丢弃并新增 `kind`／`page` 元数据；`docx_export` 补充图表 `c:tx`／`c:strCache`／`c:strLit`／`c:multiLvlStrCache` 文本暗标扫描；新增 `docs/samples/golden/*.clauses.json` 三份条款黄金标注（43 条）并由 `eval_quality_metrics.py` 计算准确率／召回率／完整率，条款级落库与来源／包号／页码／条款编号业务关联留待下一阶段。第七轮复核统一正文与强制条款响应区块有效性（`core/body_validity.py`），占位正文在正式响应写入、普通审批、检查闸门与导出预检均被阻断；响应行独立持久化偏离编辑人／时间与确认人／时间，矩阵重建与普通备注不改变审批身份；评测脚本量化条件按指标主体绑定并识别否定／复述，证据版本按摘要／正文各自时间校验且缺版本转人工核实；工作台矩阵拆分草稿覆盖与正式闭环统计；Word 标题按完整单位词与边界保留技术参数。2027-01-01 起正文实质校验覆盖全部非评分要求（不再限于 ★／强制标记），同一量化条件的达标承诺不能掩盖同条款内的冲突数值，`responded` 后正文被改出矛盾或无关内容会在审查阶段形成高风险发现并在零 `force` 下阻断审批、检查闸门与导出（同属 `_check_stars` 的 `require_formal_response_bodies` 也使此类正文问题无法被 `decide(accepted)` 绕过；`missing_materials` 仅在 `require_star_responses` 对 ★ 条款强制检查）。同日 v3 补充：冒号不再切断量化局部窗口左边界（保留冒号前指标主语）、窗口两端按 `[★▲]`／`其中`／`第X包`／多级编号截断，日历年份（`19xx/20xx年`）与时刻分钟（`时` 后／`HH:MM` 后的 `分`）不抽为量化值，`含以上`／回溯窗口方向区分；`clause_parts` 最大非冗余去重且 `_apply_body_validity` 与 `update_response` 统一用换行拼接 `requirement_text`。三样例预设虚构资产零 `force` 验收与未覆盖风险见 [2027-01-01 验收报告](../evaluation/2027-01-01-gpt-review-acceptance.md)。

### 保留的旧分析入口

以下仍是旧 `/bid-documents/*` 路径的处理逻辑；它没有自动获得新任务系统的恢复能力。认证启用后这些接口仅管理员使用。

1. 旧上传接口仍使用临时原件，结束后删除。需要版本与原件下载时先从新文档工作台上传。
2. 解析策略读取样本页判断原生、扫描或混合 PDF；按策略走 pdfplumber、MinerU 或可选解析器。
3. 文本转 Markdown，重建标题与章节，补充表格、图像与层级信息。
4. 同步分析、上传流式分析和编辑后流式分析统一进入 `services/analysis_engine.py`，依次执行项目画像、资格预筛、结构化／普通模块抽取、局部降级、清洗、图片分析、质量报告和落库。
5. 轻量模型可预筛资格和废标片段；主模型执行专项抽取。Markdown 为默认，强结构化模式为选项。
6. 清洗重复条目、金额日期信息和模块输出，形成选定数据库记录。
7. 分片进入 SQLite FTS 或 PostgreSQL pg_trgm 派生表；启用向量时另写 Chroma，`chunk_embeddings` 也走选定数据库。向量失败可回退关键词检索。
8. 从项目条款和分片生成目录及章节草稿；浏览器编辑后可导出 Markdown。

原 NDJSON 消息包含 `status`、`parsed`、`field_delta`／`field_done`、`done`／`error` 等实际代码定义的事件。它不是持久消息队列；浏览器断线后暂不支持从已确认偏移恢复。详见代码与 API 清单，不把 HTTP 流视为后台任务系统。

## 5. 本次兼容与行为变化

| 项目 | 处理 |
|---|---|
| 原有业务接口路径 | 保留，测试检查原 25 个业务路由；健康检查保留并新增 `/ready` |
| Docker 对外路径 | `/api/` + 原接口；例如 `/api/projects` |
| ASGI 入口 | `bid_parser_api:app` 改为 `bid_agent.main:app` |
| 原 Python import | 全部改为 `bid_agent.*` 包路径，不保留根目录兼容空壳 |
| 数据路径 | 环境变量统一控制，不随命令工作目录变化 |
| 模型选择 | 改为每次请求解析并传给客户端，不修改全局环境 |
| 生命周期 | 启动初始化数据库改用 FastAPI lifespan |
| CORS | 默认同源，跨源通过明确列表开启 |
| 文件限制 | 默认 50 MiB；空文件返回 422，超限返回 413 |
| 服务器文件路径 | 默认关闭本地路径读取／任意 output_dir；仅可信本机可显式打开 |
| 向量默认值 | 基础版关闭，需要完整依赖与配置后开启 |
| Electron | 连接 Docker 网页，无后端自启动职责 |
| 已有索引 | 原样移动到 `storage/chroma`，不自动写入 Docker 卷 |

服务器文件路径默认关闭是有意的接口行为收紧；HTTP(S) 文件地址仍走现有远程解析流程。公开服务前仍需补远程地址域名限制、配额、解析隔离和鉴权。

## 6. 后续分层目标

依赖方向目标：`HTTP / Worker → Application Service → Domain / Repository Protocol → Infrastructure 实现`。

PostgreSQL 与 Alembic 已经接入统一基础设施入口（详见 [B08](../implementation/b08-postgres.md)）；后续继续拆分旧业务清洗与数据访问，再按容量结果优化锁粒度。解析器统一接口，Workflow 输出标准事件，由 HTTP 和任务 Worker 共用。

前端当前保留静态页面与原生 JS，不为重构名义引入新的打包框架。工作台按业务阶段展示单一面板，项目切换和异步请求使用代次保护，要求证据与编辑区按需展开；后续如继续拆分模块，应保持现有 API、权限和任务事件契约可回归。

详细旧文件到新模块路径见 [module-mapping.json](module-mapping.json)。原 `infrastructure/search.py` 是未接入主业务的历史 SerpApi 脚本，已从代码、`requirements/full.in`／`full.lock` 与本映射中移除。LLM JSON 解析统一走 `infrastructure/json_repair.py`（字符串／转义感知括号栈、截断闭合与尾逗号确定性修复，所有候选先经 `json.loads` 严格验证）；流式错误事件返回脱敏后的异常摘要（`analysis_workflow._exception_traceback_tail` 隐藏密钥与服务器目录），完整脱敏堆栈只写服务端日志，仅当显式设置 `BID_DEBUG_ERRORS=true` 时附带不含目录与源码行的 `basename:line` 帧信息。实施先后顺序和完成定义见 [完整实施方案](../project-completion-plan.md)。
