# B10：项目内证据检索与索引版本

更新：2026-12-31（只读检索与写权限索引重建分离）。项目内关键词与持久哈希向量融合检索支持 Recall@K 评测；不宣称外置向量数据库或生产级语义检索已经验收。

## 能力

| 能力 | 落点 |
|---|---|
| 索引版本 | `index_versions`（`platform_migrations` v9），`corpus_stats` 含语料 SHA-256 |
| 语料 | 每个文档版本最新抽取器的非驳回要求项、最新一份标书版本的章节、关联企业资产（含已确认资产字段块，排除过期／停用资产） |
| 检索 | `POST /v1/projects/{id}/search`；必须有项目读 ACL（`viewer` 可用），纯只读不持久化索引版本 |
| 评测 | `POST /v1/projects/{id}/retrieval-eval`；样例见 `docs/samples/retrieval` |
| 重建 | `POST /v1/projects/{id}/indexes/rebuild`；需项目写 ACL（`viewer` 返回 403），显式创建并持久化新索引版本与哈希向量文件 |
| 持久向量 | `services/vector_index.py`，按索引版本原子写入数据目录 |

## 当前实现

- 要求语料通过 `list_latest_for_project` 一次查询后按版本选择最新抽取器结果；标书章节通过 `list_recent_sections` 批量读取，避免逐版本详情查询。
- 索引版本与规范化语料的 SHA-256 绑定。检索／评测为纯只读操作：语料与最新持久索引一致时复用该索引（`index_version_id` 有值、`index_stale=false`）；语料变化、尚未建索引或持久向量文件缺失时不写 `index_versions`、不写向量文件，改为在内存中计算当前语料向量，返回 `index_version_id=null`、`index_stale=true` 与 `index_status`（`ready`／`stale`／`not_built`），由有写权限成员显式重建。
- 单次搜索构建一次项目语料；一次 Recall@K 评测共享同一语料、索引版本和向量集合，不为每个案例重复查询数据库。
- chunk id 约定为 `req:`／`sec:`／`asset:`；`review_status='rejected'` 的要求项与过期／不可用企业资产不参与命中。

## 限制

- 每次独立搜索仍会按项目现算语料，不是常驻搜索服务；批量查询消除了 N+1，但不等于已做大规模容量验收。
- 向量是本地持久化的哈希向量（非语义 embedding），主要用于与关键词结果融合，不是外置语义向量库。
- 章节语料只覆盖最新一份标书版本（`version_limit=1`），避免历史旧稿混入当前证据；需要历史版本时必须显式指定版本策略，不能默认全库无界加载。
- 跨项目命中必须为空或 403；评测集需人工填写 `relevant_ids`。
