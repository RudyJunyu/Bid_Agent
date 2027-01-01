# B07 草稿：结构化要求与证据 ID

版本：草稿；日期：2026-11-03，后台任务补充于 2026-12-14。规则优先六类抽取、人工确认与工作台清单已具备；可选 **LLM 精抽**（默认按服务端 `LLM_BASE_URL`／`LLM_MODEL_ID` 模型配置）用于补全／纠正低置信字段，仍强制证据可定位。

第五轮补充：离线评测优先使用本条款唯一的 evidence-bind，存在绑定时不借用其他区块；旧标题按生成器的 48 字截断规则定位，重复标题保留歧义。旧版本 evidence-asset 与现行版本冲突时，摘要不能恢复该证据。适用范围、量化条件及材料覆盖仍须人工核实，详见[第五轮报告](../evaluation/2026-12-20-round5-offline-acceptance.md)。

## 1. 目标

对已成功解析的文档版本，生成可保存的要求清单：

- 六类：`overview` / `qualification` / `rejection` / `commercial` / `technical` / `scoring`
- 每条含 `raw_text`、`normalized_value`、`confidence`、`review_status`、`source_refs`
- `source_refs` 尽量指向解析 `block_id`、章节路径和页码

验收口径（草稿级）：重要概览字段能抽到，且至少一部分条目带有可定位证据。

## 2. 代码落点

| 部分 | 文件 |
|---|---|
| Schema | `backend/bid_agent/schemas/requirements.py` |
| 规则抽取 | `backend/bid_agent/services/requirement_extract.py`（`b07-rule-v2`） |
| LLM 精抽 | `backend/bid_agent/services/requirement_llm_refine.py`（`b07-hybrid-v1`） |
| 精抽任务 | `backend/bid_agent/services/refine_jobs.py`；统一 `jobs`／Worker |
| 仓储 | `backend/bid_agent/repositories/requirements.py` |
| 表结构 | `requirement_items`（platform migration v2） |
| API | `backend/bid_agent/api/routes/requirements.py` |

## 3. API

```http
POST /api/v1/document-versions/{version_id}/requirements/extract
Content-Type: application/json

{
  "job_id": "job_...",
  "use_llm": true,
  "llm_vendor": "siliconflow",
  "llm_model": "DeepSeek V4.1 Flash"
}
```

`use_llm=false`（默认）只跑规则。精抽需配置 `LLM_API_KEY`（或厂商专用 Key）；默认模型取服务端 `LLM_MODEL_ID`（模板默认硅基流动 `deepseek-ai/DeepSeek-V4.1-Flash`），地址取 `LLM_BASE_URL`（模板默认 `https://api.siliconflow.cn/v1`），工作台不再写死 `llm_vendor`／`llm_model`。2026-12-14 起，`use_llm=true` 返回数据库任务的 `queued/running` 状态和任务 ID，同一版本的活动精抽会复用；页面通过统一任务事件跟踪，完成后刷新要求清单。

2026-12-31 LLM 客户端与预筛契约补充：
- `think`／`think_json`／`athink`／`athink_json`／`astream` 全部支持 `LLM_FALLBACK_MODELS` 备用模型降级，且只对瞬时连接/超时/429/5xx、响应格式（`response_format`）不支持，以及模型不存在/私有/未开通类 400 错误降级；401/403 鉴权错误与普通参数 400 直接抛出。流式仅在连接建立阶段降级，流中途不换模型。
- 流式请求携带 `stream_options={"include_usage": true}`（服务端不支持时同模型去掉该参数重试一次），只记录最后一个非空 usage 块并按一次调用记账（兼容 `choices=[]` 仅 usage 尾块，多 chunk 累计 usage 不重复累加）。内容日志仅写 logger，默认不打印正文到 stdout（`LLM_LOG_CONTENT=true` 开启）。
- 厂商 API Key 按 `LLM_<VENDOR>_API_KEY` → `<VENDOR>_API_KEY` → `LLM_API_KEY` 顺序解析（`core/model_config.resolve_llm_api_key`）。资格预筛模型经 `resolve_prefilter_model` 校验与厂商匹配，不再把硅基流动的 `Qwen/...` 模型发给 DeepSeek 等其它厂商端点；预筛失败返回 `[]` 兼容旧调用，同时写 warning 日志、回调 `on_error` 并在分析结果 `qualification_prefilter_error` 与流式 `status` 事件中显式提示。
- `analysis_workflow` 结构化任务与 `requirement_llm_refine` 仅在确认格式不支持/瞬时错误/方法缺失时回退 plain JSON 或 `think`，401/403 与非格式 4xx 立即失败，不再盲目多打一次请求。

```http
GET /api/v1/document-versions/{version_id}/requirements?category=overview
GET /api/v1/document-versions/{version_id}/requirements?extractor_version=all
```

列表默认取该版本**最近一次**抽取器版本（`updated_at` 最新）；历史版本仍保留。已 `confirmed` 的条目不会被同版本重抽覆盖。传 `extractor_version=all` 可看全部。

```http
POST /api/v1/requirements/{item_id}/review
Content-Type: application/json

{"review_status": "confirmed", "normalized_value": "可选修正值", "review_note": "驳回时必填非空理由"}
```

- 直接设 `review_status='rejected'`：保护项（资格/否决分类、★/▲、含证明义务条款、不可豁免条款及含 `必须/应当/须提供/不得/严禁` 文本的非评分项）一律 **400**，必须走下方独立驳回申请；普通项（含评分项）缺非空 `review_note` 返回 400。
- `review_status` 或 `normalized_value` 实际变化在同一事务撤销该文档版本下已批准的审查 run 并重开 `check` 阶段灯；内容不变的幂等保存不撤审批。
- 保护项双人独立驳回（SQLite platform v16 / PG `b08_0008` 表 `requirement_rejection_requests`）：

```http
POST /api/v1/requirements/{item_id}/rejection-requests
{"reason": "驳回理由（必填非空）"}

POST /api/v1/requirement-rejection-requests/{request_id}/decide
{"decision": "approved", "note": "审批意见"}  // decision 也可为 rejected

GET /api/v1/document-versions/{version_id}/requirement-rejection-requests
```

审批人必须是项目 owner 或全局管理员且不能是申请人本人（自批 403，editor/viewer 非 owner 403）；批准驳回后才写入 `review_status='rejected'`、`rejection_request_id` 与合并理由，并在同一事务撤销已有批准、重开 check。`public_item` 与矩阵行返回 `requires_rejection_approval`、`rejection_approved`、`pending_rejection`、`requirement_review_note` 等字段。未获批的裸 `review_status='rejected'` 不能豁免 ★／材料门禁。

重新抽取只会替换同一 `extractor_version` 下仍为 `draft` 的条目，**不会覆盖**已 `confirmed` 的人工确认。

## 4. 已知限制

- LLM 精抽仅覆盖概览补强与部分条款候选；技术参数表／复杂评分仍噪声大。
- LLM 输出无原文证据（quote 找不到）会被丢弃，不落库。
- 证据定位依赖 block 文本包含关系，页码来自解析元数据。
- 章节过碎时，同一类条款可能偏多，需人工筛选确认。

## 5. 样例召回（安阳，2026-11-03）

对已成功解析版本 `dv_ebbbf68f3e8049b78161c121e07b50d8` 跑抽取，对照 [golden/01-anyang…](../samples/golden/01-anyang-zhengwu-yunwei.json)：

| 版本 | 概览必填 | 资格 | 废标 | 备注 |
|---|---|---|---|---|
| `b07-rule-v1`（修复前） | 7/9 | 4/4 | 3/3 | 开标／截标仅标题；联合体无证据 |
| `b07-rule-v2` | **9/9（100%）**，证据 100% | 4/4 | 3/3 | 下一行「时间：」写入时刻；短值用标签线索找证据 |
| `b07-hybrid-v1`（硅基流动 Qwen3-8B，约 84s） | **9/9（100%）**，证据 100% | 4/4 | 3/3 | 与规则同档召回；条款候选有增补但仍与规则池合并约 137 条 |

快照：[golden recall](../samples/golden/01-anyang-zhengwu-yunwei.recall.json)、[hybrid recall](../samples/golden/01-anyang-zhengwu-yunwei.hybrid.recall.json)。  
评测：`python scripts/eval_requirement_recall.py --golden docs/samples/golden/01-anyang-zhengwu-yunwei.json --base-url http://127.0.0.1:8080 --version-id <dv_id>`。自 2026-12-31 起，`score_clauses`（资格／废标条款召回）改为一对一匹配（按 `items` 原始下标 `used` 去重，支持可选 `must_contain_all` 全部命中约束，候选按命中 `must_contain_any` 词数与证据完备度择优，返回 `one_to_one: true`）；未显式声明 `categories` 的 spec 只在默认类别池检索，显式 `categories` 仍跨声明池匹配。上方 2026-11-03 表格与历史基线报告保留当时口径不改。

## 6. 工作台（2026-12-14）

文档工作台将「要求清单」作为独立阶段；从文档版本或成功解析结果进入后加载最近抽取器草稿：

- 「抽取／刷新」；可勾选「LLM 精抽（默认服务端模型）」（缺省按服务端 `LLM_BASE_URL`／`LLM_MODEL_ID` 解析）；异步精抽在任务中心显示进度与失败原因
- 分类筛选；证据与编辑区默认收起，展开后可改 `normalized_value` 并确认／驳回／恢复草稿（普通项驳回弹窗填写理由并随 `review_note` 提交；保护项展示「提交驳回申请」理由输入与待审批申请卡，项目 owner／管理员可在卡片上批准或拒绝驳回申请）
- 「跳到原文」切换到解析结果阶段，按 `section_index`／路径／摘录定位章节并高亮

## 7. 下一步

1. 技术类草稿降噪与复杂评分抽取评测。
2. 真实 PostgreSQL 与 LLM 基础联调已于 2026-12-15 完成（见 [verification](../verification.md)）；下一步补充更多业务样本，重点覆盖技术类密集条款与复杂评分。
