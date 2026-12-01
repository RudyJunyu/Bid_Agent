# 投标闭环骨架：闸门／目录／章节／矩阵／资产／检索／成章／审查／导出

版本：2026-11-18，审查闸门补充于 2026-11-30，导出与占位正文补充于 2026-12-01。在 0.3.0（B01–B07 草案）之上，工作台具备「要求确认 → 企业资产 → 目录 → 章节／证据成章 → 响应矩阵 → 审查审批 → 模板化 DOCX／可选 PDF」闭环骨架。支持 SQLite platform v9 与 PostgreSQL Alembic `b08_0001`；生产切流按 [B08](b08-postgres.md) 执行。2026-11-30 起，章节正文实际变化会使该标书版本的审查批准失效，并重新打开 check。没有审查批准的标书版本不能导出。只含【待补充】的占位正文不算已起草，强制项不会因此被审查跳过。

## 1. 能力与落点

| 能力 | 落点 | 说明 |
|---|---|---|
| 阶段闸门 | `services/stage_gates.py` | check 受高风险未闭环拦截 |
| 评分对齐目录／章节 | `bid_outline`／`bid_sections` | 目录自动 outline；正文就地保存 |
| 响应矩阵（B13） | `response_matrix`／`requirement_responses` | 可提示可用／过期企业资产 |
| 企业资产（B09） | `enterprise_assets` 等 | 过期不可用于生成 |
| 证据检索（B10） | `evidence_search`／`index_versions` | 项目内关键词；Recall@K |
| 证据成章（B12） | `evidence_section` | 规则拼装；无依据标【待补充】；暂关 LLM |
| 审查审批（B15） | `compliance_*`／`audit_logs` | 高风险必填备注；任务批准。标题或正文变化、发现状态变更后，该标书版本的批准失效，check 需重新通过 |
| 导出模板（B14） | `export_templates`／`docx_export`／`pdf_convert` | full／technical／commercial／dark_technical；页码／目录／附录；可选 LibreOffice PDF |
| 运维演练（B16） | `scripts/drill_*`、`docs/operations/drills.md` | 备份哈希／健康延迟探测，非生产 RTO 签字 |
| MinerU 状态 | `/v1/integrations/mineru` | 只读／探活 |

## 2. 本轮后置

- B08 真实生产数据切流、容量验收与业务签字（运行与迁移工具已落地）
- 向量／混合检索持久索引、独立 PDF Worker、自定义 `.dotx`
- 黄金样本人工视觉签字；前端框架重写

## 3. 工作台流程

1. 解析 → 抽取／确认要求 → 企业资产
2. 生成目录 → 编辑或「证据约束生成」章节 → 重建响应矩阵
3. （可选）重建索引／检索评测
4. 审查 → 批准 → 通过 check
5. 选择导出模板 → 导出 DOCX（可选转 PDF）

## 4. 检索与成章 API

```http
POST /api/v1/projects/{id}/indexes/rebuild
POST /api/v1/projects/{id}/search
{"query":"质量管理体系认证","limit":10}
POST /api/v1/projects/{id}/retrieval-eval
{"k":10,"cases":[{"query":"...","relevant_ids":["req:..."]}]}
POST /api/v1/bid-sections/{id}/generate-from-evidence
{"overwrite":true,"mark_generate_gate":true,"use_llm":false}
```

## 5. 验证

见 [verification](../verification.md) 与 `tests/test_retrieval_and_evidence.py`、`tests/test_export_templates.py`、`tests/test_bid_pipeline.py`。
