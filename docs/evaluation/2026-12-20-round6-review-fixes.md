# 第六轮复核修复离线验证（2026-12-20）

**结论：复核发现的问题已修复并完成隔离离线回放；工程回放完成，业务审批仍未通过。** 本轮不新增模型调用、不修改数据库结构、不切换生产环境。三份新标书均为 `pending`，58 条发现全部 `open`（47 条高风险或严重），正式导出校验三份全部阻断。

## 本轮修复

| 复核问题 | 修复 | 边界与结果 |
| --- | --- | --- |
| 评分实质响应被评分分值卡死 | `eval_quality_metrics._quantities(..., ignore_score_points=True)` 在 `category='scoring'` 时忽略 `X分` 权重；`_clause_substance` 传入条款类别 | “质保期不少于3年”配“承诺质保3年”回归可通过，不再因正文没有复述 `25分` 而结构性失败 |
| 规则模板回复被关键词复述高估为实质响应 | 新增 `_response_template_only` 与 `clause_template_only` 字段，剔除引号内原标题复述、已知模板句、纯泛词后无实际承诺即判为模板；三项统计分别输出 `clause_response_*`、`clause_template_only_*`、`clause_substantive_*` | 规则正文必须包含具体承诺、指标或交付物才计实质；实测 43 条中 7 条为模板复述，不再计入实质 |
| 商业条款只要含“合同”就误报“业绩／合同证明” | `response_matrix._requires_performance_contract_proof` 仅认显式业绩／合同证明材料词；`_infer_missing` 与 `_compute_response_fields` 共用，已匹配资产不再追加缺失 | 03 的履约保证金、追加采购数量、付款、合同签订期限等不再产生假缺项；显式“类似项目业绩合同扫描件”仍登记待补 |
| 无 marker 旧正文重新绑定新版本资产 | `eval_quality_metrics` 读取 `bid_sections.updated_at` 与 `enterprise_asset_versions.created_at`；摘要／旧正文引用若早于当前资产版本创建时间，记 `stale_asset_version` | 显式 `evidence-asset` 当前版本 marker 不受影响；旧测试表缺少时间列时自动按 `NULL` 兼容 |
| 豁免确认由同一用户自证 | 偏离状态／说明编辑只保存“待审批”，清空旧确认；新增 `confirm_deviation` 单独 PATCH 字段，确认人与最后修改人必须不同，且不能夹带其他修改；前端增加独立“确认偏离审批”按钮 | 校验新增 `approval_separate_from_editor`，偏离状态仅接受 `no_deviation`／`positive`／`negative`；PATCH 仍整体校验，无效豁免仍 400 |
| Word 标题清理仍有单位与日期边界 | 扩展 `_HEADING_VALUE_UNIT_RE`（英寸、英尺、平方米／立方米、万套／万台／万件、千瓦时、mAh／Wh 等）；新增 `5.1 前交付`／`后完成` 相对期限保护 | `1.1 人员配备`、`1.2 项目理解`、`3.3 V 电源` 及普通编号仍按原规则清理 |
| 单条响应与矩阵 `section_has_body` 口径不一致 | 抽出 `responses._section_body_has_content`，去掉 HTML 注释与 `【待补充】`、忽略标题行，矩阵列表与单条 GET／PATCH 共用 | 仅注释、标题或占位符的章节在两端都为空 |
| 归档复用旧审批记录；离线脚本未实测 ★ 阻断 | `offline_quality.prepare` 复制副本后清空历史 `compliance_runs`／`compliance_findings`／`compliance_decision_events`；`replay` 实际调用 `decide_finding`、`approve_run`、`stage_gates.mark_stage` 强制路径并断言均被 ★ 阻断、审查记录未被改写 | 本次清理旧记录：运行 6 条、发现 193 条、决定事件 175 条；round6 副本仅剩新 3 条 pending run、58 条 open 发现、0 条决定事件 |

## 同口径复算与第六轮回放

使用修正后的评测脚本只读复算第三、四、五轮归档，并用 `scripts/offline_quality.py` 从第四轮归档复制全新副本回放第六轮：

```sh
python scripts/eval_quality_metrics.py --run-dir .tmp-e2e/quality-20261218/round3-final --json-out .tmp-e2e/quality-20261218/round3-recheck-review-fixes.json
python scripts/eval_quality_metrics.py --run-dir .tmp-e2e/quality-20261218/round4-final --json-out .tmp-e2e/quality-20261218/round4-recheck-review-fixes.json
python scripts/eval_quality_metrics.py --run-dir .tmp-e2e/quality-20261218/round5-verified --json-out .tmp-e2e/quality-20261218/round5-recheck-review-fixes.json
python scripts/offline_quality.py --source .tmp-e2e/quality-20261218/round4-final --output .tmp-e2e/quality-20261218/round6-verified
```

| 指标 | 第三轮复算 | 第四轮复算 | 第五轮复算 | 第六轮回放 |
| --- | ---: | ---: | ---: | ---: |
| 章节有效 | 37/48 | 7/48 | 52/53 | 52/53 |
| 正文占位符 | 60 | 149 | 1 | 1 |
| 条款入库与矩阵 | 43/43 | 43/43 | 43/43 | 43/43 |
| 条款独立响应 | 39/43 | 0/43 | 42/43 | 42/43 |
| 条款模板复述 | 7/43 | 0/43 | 7/43 | 7/43 |
| 条款实质响应 | 31/43 | 0/43 | 34/43 | 34/43 |
| 条款正式响应、证据充分 | 均 0/43 | 均 0/43 | 均 0/43 | 均 0/43 |
| 评分独立响应 | 17/30 | 0/30 | 17/30 | 17/30 |
| 评分模板复述 | 17/30 | 0/30 | 17/30 | 17/30 |
| 评分正文及材料完整 | 14/30 | 0/30 | 14/30 | 14/30 |
| 评分实质响应 | 0/30 | 0/30 | 0/30 | 0/30 |
| 严格证据未命中 | 266/642 | 348/924 | 396/797 | 396/797 |
| 重复段落比例 | 0.0508 | 0.0067 | 0.0598 | 0.0598 |

评分实质响应仍为 0/30，但原因不再是分值口径不可通过：17 条有独立响应块的评分项**全部**是“实施/运维服务方案模板、报价约束模板、认证要求模板”等规则套话，13 条没有独立响应块，0 条包含针对得分条件的具体方案或可核验承诺。本轮只修正评测口径，没有为拉高指标伪造评分回答；评分生成质量仍是下一轮首要工作。

## 第六轮逐样例结果

| 样例 | 三次矩阵行数 | 条款入库／矩阵 | 独立／模板／实质 | 评分独立／模板／材料完整 | 严格未命中 | 高风险或严重 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 01 安阳服务 | 135 / 135 / 135 | 1/1 | 0 / 0 / 0 | 8 / 8 / 7 | 120/238 | 2 |
| 02 安徽货物 | 121 / 121 / 121 | 25/25 | 25 / 2 / 23 | 7 / 7 / 5 | 113/243 | 25 |
| 03 海关 DOCX | 91 / 91 / 91 | 17/17 | 17 / 5 / 11 | 2 / 2 / 2 | 163/316 | 20 |

- 03 不再出现任何由普通“合同”字样触发的 `业绩／合同证明` 假缺项；两轮中“履约保证金”“合同签订12个月”两条 ★ 的商业缺项已清空。正式导出仍报告 03 有 19 条 ★ 未闭环：14 条仍为 `drafted`（非正式 `responded`）、2 条未映射章节、3 条确有未补证明材料（节能认证、承诺函、项目负责人经历）。
- 三份样例的目录域、页码与暗标结构检查通过，12 份 DOCX 仍为本地检查草稿；暗标身份泄漏 0、内部证据标记泄漏 0。
- 三份样例均通过三类强制阻断实测：直接接受★审查发现、强制批准审查任务、强制通过检查闸门均返回包含“★”的阻断错误，且审查任务保持 `pending`、全部发现保持 `open`、未写入决定事件。
- 严格证据未命中 396/797（49.69%），其中分类错误 320、真实缺证 37、文本匹配失败 33、待人工核实 6；分类仍仅作人工排查参考。

## 自动化回归

SQLite 全量 `pytest`：**413 passed、4 skipped、1 warning**（4 条跳过为未配置独立 PostgreSQL 测试库的集成测试，1 条 Starlette/httpx 弃用警告）。`ruff check backend tests scripts` 通过；6 个前端 JS 文件 `node --check` 通过；`git diff --check` 无空白错误。

未执行：PostgreSQL 集成回归、真实模型调用、真实企业资料联合验证、浏览器逐项点击验收、Word 人工排版及目录刷新验收。该轮代码与文档改动已随本轮修复提交推送；后续第七轮复核修复见[第七轮复核修复](2026-12-20-round7-review-fixes.md)。