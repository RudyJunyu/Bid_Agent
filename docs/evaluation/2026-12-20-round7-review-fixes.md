# 第七轮复核修复与回归验证（2026-12-20）

**结论：针对已推送 `b00a64c` 只读复核发现的 2 个 P0、3 个 P1、2 个 P2 与维护项，代码与回归测试已修复并通过本地 SQLite 全量测试。** 本轮没有调用真实模型、没有重跑三份样例离线验收、没有执行 PostgreSQL 实际迁移回归、浏览器逐项操作与 Word 人工排版验收；评分项针对性成章改善（0/30）仍未开始。

## 本轮修复

| 优先级 | 复核问题 | 修复 | 回归验证 |
| --- | --- | --- | --- |
| P0 | 占位正文可通过普通审批及正式导出预检 | 新增 `core/body_validity.py` 统一正文与条款区块有效性规则；正式响应写入、审查审批、检查闸门、导出预检共用 `formal_body_problem`；强制条款还必须存在自身非占位响应区块 | `test_round7_regressions.py`、`test_bid_pipeline.py` 新增占位正文全链路阻断与条款区块隔离用例 |
| P0 | 矩阵重建／普通备注改变 `updated_by`，豁免失效或原编辑人自证 | 独立持久化 `deviation_edited_by/at` 与 `deviation_confirmed_by/at`；仅偏离结论或说明变化才刷新编辑人并清空确认；重建矩阵和普通备注只更新普通行级 `updated_by`；SQLite v15／Alembic `b08_0007` | `test_waiver_enforcement.py` 新增两人流程、重建矩阵、备注编辑与自证拦截用例 |
| P1 | 多量化条件共享同一响应值、否定承诺仍算实质响应 | `eval_quality_metrics.py` 按指标主体逐条绑定量化条件，识别否定与招标原文复述，修复中文逗号被误当千分位导致响应段未拆分；三个已知反例全部拦截 | `test_eval_quality_metrics.py` 新增主体绑定、否定、复述用例 |
| P1 | 证据版本校验存在时间取错与缺版本 marker 漏洞 | 摘要与正文分别按 `row.updated_at`／`section.updated_at` 校验；存在附件版本的资产必须绑定明确版本，缺版本 marker 转 `pending_manual_review`（`marker_missing_asset_version`）；输出 `unverified_asset_ids` | `test_eval_quality_metrics.py` 新增摘要晚于章节、缺版本 marker 与软 stale 恢复用例 |
| P2 | 工作台 100% 覆盖率与强制告警矛盾 | `response_matrix.summarize` 拆分章节映射率、草稿覆盖率、正式响应率、证据充分率、强制待闭环数与高风险未处理数；`workspace.js` 分开展示，保留旧 `coverage_rate` 兼容 | 矩阵摘要与前端 DOM 契约回归覆盖新字段 |
| P2 | Word 标题参数误删及编号残留 | `docx_markdown.py` 改用完整行业单位词与 ASCII/CJK 边界识别，保留 `1.5 MPa 设计压力`，剥离 `1.1 安全管理`、`1.2 安装调试`、`1.3 人力资源`、`1.4 日常巡检` 编号 | `test_export_templates.py` 新增行业单位与普通标题回归 |
| 维护 | 第六轮报告仍写“未提交 Git”；第三轮报告 EOF 多余空行 | 更新第六轮报告 Git 状态并链接本轮记录；清理第三轮报告末尾空行；同步更新 `AGENTS.md`、验证记录、架构、部署与迁移文档 | `git diff --check` 通过 |

## 行为变化要点

- **正式响应**：仅写标题、HTML 注释、模板引导语、残留占位标记或元数据行的章节不能形成 `responded`；`seed-placeholder` 生成的占位章节会被写入校验、普通审批、检查闸门和导出预检共同阻断，强制参数不能绕过。
- **偏离审批**：重建矩阵或补充普通备注不再改变偏离编辑人；原编辑人不能确认自己提交的偏离；偏离说明变化后需要另一名有权限人员重新确认。当前为 `waived` 的行若要修改偏离说明，需要同时显式改回非豁免状态再重新确认。
- **评测口径**：量化条件按主体匹配（如“响应≤2小时，修复≤6小时”不能用同一个 `1小时` 同时满足两个条件）；否定承诺和仅复述招标原文不计实质响应。第六轮 34/43 实质响应仍属于规则评测结果，存在高估风险，本轮只修正规则与回归，未重跑样例归档复算。
- **证据版本**：摘要与正文分别校验各自时间；无版本 marker 不再自动视为充分，转入人工核实。
- **矩阵统计**：草稿覆盖与正式闭环分开显示，避免把 `drafted` 误读为已闭环。
- **Schema**：SQLite `platform_migrations` v15 新增 `requirement_responses.deviation_edited_by`／`deviation_edited_at` 并按需回填；PostgreSQL 新增 Alembic `b08_0007`，`SCHEMA_REVISION=b08_0007`，离线迁移源库门槛为 v15。

## 自动化回归

- SQLite 全量 `.\.venv\Scripts\python.exe -m pytest -q`：**424 passed、4 skipped、1 warning**（4 条跳过为未配置独立 PostgreSQL 测试库的集成测试，1 条 Starlette/httpx 弃用警告）。
- `ruff check backend tests scripts` 通过。
- `node --check frontend/web/workspace.js frontend/web/app.js frontend/web/api.js frontend/web/legacy-session.js frontend/web/matrix-patch.js frontend/desktop/main.js` 通过。
- `docker compose config --quiet`、`git diff --check` 通过。

## 未执行／已知限制

- 未运行 PostgreSQL 实际迁移与集成回归（`BID_TEST_DATABASE_URL` 未配置，本机未启动隔离 PostgreSQL 容器）；`b08_0007` 仅通过 SQLite 迁移与结构断言验证。
- 未调用真实模型、未外发样例、未重跑三份样例全链路离线验收；评分项针对性成章仍停在 0/30 基线。
- 未做真实浏览器逐项操作、Word 人工排版与目录刷新验收。
- 工作台新增统计字段只完成 DOM／后端回归与语法检查，未做真实浏览器点击。