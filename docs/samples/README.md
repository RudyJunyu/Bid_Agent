# 解析样例招标文件

本目录存放公开可获取的政府采购招标文件，供后续解析、抽取、评测使用。  
文件均来自政府公开渠道或示范文本发布页，**仅作软件验证与算法评测，不用于投标或商业转售**。

## 文件清单

| 文件 | 类型 | 页数约 | 项目 | 来源 |
|---|---|---|---|---|
| `01-anyang-zhengwu-yunwei.pdf` | 服务／运维 | 94 | 安阳市政务大数据中心第二批市本级政务信息化运维 | [河南省政府采购网公开 PDF](https://zfcg.henan.gov.cn/cmsweb35rc67w/anyang/rootfiles/2026/08/10/eb2d3b5ab3e44c179d2d347cfa8fdfd7.pdf) |
| `02-anhui-shuili-wenxianxitong.pdf` | 货物 | 100 | 安徽水利水电职业技术学院文献管理系统升级和读者服务设备升级 | [示范／公开文本 CDN](https://zhengxin-pub.cdn.bcebos.com/tender/a64b9ebddacff5045b8ede62f8e2d3ba/%E6%8B%9B%E6%A0%87%E6%96%87%E4%BB%B6%E6%AD%A3%E6%96%87.pdf) |
| `03-anhui-shuiwu-duanxin.pdf` | 服务 | 75 | 国家税务总局安徽省税务局短信服务项目 | [安徽税务局公开下载](https://anhui.chinatax.gov.cn/module/download/downfile.jsp?classid=0&filename=239d3f11b89340de936900d0a00e1830.pdf) |
| `04-dongbei-daxue-yunxing-tuoguan.pdf` | 服务 | 较大 | 东北大学浑南校区运行保障与服务托管项目 | [中国政府采购网 OSS](http://download.ccgp.gov.cn/oss/download?uuid=1A7E52A21C3FF680A7D56CBD85D8A6) |
| `05-beijing-zhengwuyun-zuyong.pdf` | 服务／云资源 | 138 | 北京市住建委综合事务中心 2026 年度市级政务云租用 | [北京市公共资源交易中心](https://ggzyfw.beijing.gov.cn/cmsbj/u/cms/cn.gov.bjggzyfw.www/202609/0215485278eq.pdf) |
| `06-shenzhen-xiaofang-yunwei.pdf` | 服务／运维 | 114 | 深圳市消防救援支队 2024 年度信息化运维服务 | [中国政府采购网 OSS](http://download.ccgp.gov.cn/oss/download?uuid=BF7F16B2D956CCCC77816754C70118) |
| `海关总署2025年数据治理咨询及实施服务采购项目(CG2025-BJ-GK-FW-017-包2)招标文件.docx` | 服务／咨询（DOCX） | — | 海关总署 2025 年数据治理咨询及实施服务采购项目（包2：智能助手） | [中国海关政府采购网招标公告（2025-10-20）](http://hgcg.customs.gov.cn/portalweb/bid/detail?id=e303457ec62ac3bfb354d3b4bd5be2e7) |

覆盖场景：政务信息化运维、货物类设备、短信服务、物业／运行托管、云资源租用、数据治理咨询（DOCX）。  
便于后续对照 B07 六类要求（概览、资格、废标、商务、技术、评分）做样本标注。

## 使用建议

1. 优先用工作台上传并解析：原生 PDF 文本层样本与扫描件策略均可测。
2. 评测时独立建项目，勿与生产数据混用。
3. 标注证据时记录文件名、章节／页码；本目录文件版权归原发布单位，引用请保留来源链接。
4. 若需补充 DOCX／扫描件样本，另放入本目录并更新本表。

## B10 检索评测样例

见 [retrieval/](retrieval/README.md)：先重建索引，再按 `req:`／`sec:`／`asset:` chunk id 填写 `relevant_ids` 跑 Recall@K。

## B07 黄金标注

| 标注 | 说明 |
|---|---|
| [golden/01-anyang-zhengwu-yunwei.json](golden/01-anyang-zhengwu-yunwei.json) | 安阳样例概览／资格／废标黄金字段（`baseline_slug`: `01-anyang-service`；无 scoring_items） |
| [golden/01-anyang-zhengwu-yunwei.recall.json](golden/01-anyang-zhengwu-yunwei.recall.json) | `b07-rule-v2` 召回快照（概览 9/9） |
| [golden/01-anyang-zhengwu-yunwei.hybrid.recall.json](golden/01-anyang-zhengwu-yunwei.hybrid.recall.json) | `b07-hybrid-v1`（硅基流动）召回快照（概览 9/9） |
| [golden/02-anhui-wenxianxitong.json](golden/02-anhui-wenxianxitong.json) | 安徽样例概览（8 含 optional `project_category`）／资格 3／废标 8／评分项 13（`baseline_slug`: `02-anhui-goods`；评分项带 `group`：第1包 8 项 100 分含价格分 30、第2包 5 项 100 分，总 200） |
| [golden/03-customs-shujuzhili.json](golden/03-customs-shujuzhili.json) | 海关总署 DOCX 样例概览 9／资格 5／废标 9／评分项 9（`baseline_slug`: `03-customs-docx`；评分项均带 `group`: 第2包，总 100） |

### 条款黄金标注（`clause-golden-v1`）

供 `scripts/eval_quality_metrics.py` 按 `baseline_slug` 自动加载，计算 ★／▲ 条款抽取的准确率（完全一致候选 ÷ 全部候选）、召回率（命中 golden ÷ golden 总数）与完整率（完全一致 ÷ golden 总数）；匹配前剥离 HTML 标签、空白与标点。

| 标注 | 说明 |
|---|---|
| [golden/01-anyang-zhengwu-yunwei.clauses.json](golden/01-anyang-zhengwu-yunwei.clauses.json) | 1 条正文 ★ 条款（2.7.1，第 20 页）；0 条排除标记 |
| [golden/02-anhui-wenxianxitong.clauses.json](golden/02-anhui-wenxianxitong.clauses.json) | 25 条（第1包 10＋第2包 15，含跨页 1.1.30 相邻条款与第 2 包 15 条）；15 条排除标记（图例／评分说明／引用／产品名标签）；25 条整页重复解析表格标记映射到条款 id |
| [golden/03-customs-shujuzhili.clauses.json](golden/03-customs-shujuzhili.clauses.json) | 17 条（前附表 8＋投标文件组成 4＋项目需求 3＋▲整体质量要求 1＋★人员资格 1）；12 条排除标记；DOCX 无页码标记，`page=null` |

每份文件含 `clauses`（`id`／`clause_no`／`package`／`page`／`marker`／`source_line`／`source_offset`／`text`／`note`）、`excluded_markers` 与 `duplicate_source_occurrences`；行号／偏移已按解析 Markdown 校验 `markdown[offset] == marker`。2026-12-19 复核六轮结果：01 1/1、02 25/26 精确（1 个 ▲ 产品名正文列交错假阳性）、03 17/17，合计准确率 43/44（97.73%）、召回率 1.0、完整率 1.0。

```bash
# 规则抽取：
curl -sS -X POST "http://127.0.0.1:8080/api/v1/document-versions/<version_id>/requirements/extract" \
  -H 'Content-Type: application/json' -d '{}'
# LLM 精抽（需 LLM_API_KEY；返回 202 与数据库任务 queued/running，完成后在任务中心跟踪或重新查询要求清单）：
curl -sS -X POST "http://127.0.0.1:8080/api/v1/document-versions/<version_id>/requirements/extract" \
  -H 'Content-Type: application/json' \
  -d '{"use_llm":true,"llm_vendor":"siliconflow","llm_model":"DeepSeek V4.1 Flash"}'
python scripts/eval_requirement_recall.py \
  --golden docs/samples/golden/01-anyang-zhengwu-yunwei.json \
  --base-url http://127.0.0.1:8080 \
  --version-id <version_id>
```

下载日期：2026-11-02（PDF 样例）。DOCX 样例 2026-12-12 入库；页数随 Word 排版变化，故页数栏不填。

## 分层评测（基线目录）

`scripts/eval_layered_baseline.py` 读取一次完整基线运行目录，按 parse／scoring_table（从 `parsed-blocks.json` 或运行目录 `blocks/<slug>.json` 调用 `scoring_items_from_blocks`）／extract（规则与 hybrid）／golden 召回（overview／qualification／rejection／scoring，一对一且校验分值与包组）／generate（章节数、占位、耗时）／review／export（表格、TOC、占位）／runtime 分层输出 JSON。三份 golden 通过 `baseline_slug` 与基线子目录对应：

```bash
python scripts/eval_layered_baseline.py \
  --run-dir .tmp-e2e/baseline-20261217 \
  --golden-dir docs/samples/golden \
  --json-out docs/evaluation/2026-12-17-layered-eval.json
```

2026-12-17 基线结果与失败清单见 [2026-12-17 基线报告](../evaluation/2026-12-17-baseline.md)，原始指标见 [2026-12-17-layered-eval.json](../evaluation/2026-12-17-layered-eval.json)（已由复核修复轮脚本刷新，包含 `scoring_table` 层）。`eval_requirement_recall.py` 的 `scoring_items` 评测强制一对一，并额外输出 `score_accuracy` 与 `group_accuracy`；安徽解析评分表 13/13 且分值/分包均 13/13，海关 9/9 且分值/分包均 9/9。2026-12-31 起，资格／废标 `qualification_clauses`／`rejection_clauses` 的 `score_clauses` 也强制一对一（不再多条目标重复吃同一抽取项抬召回），支持可选 `must_contain_all` 全部命中约束；未声明 `categories` 只在默认类别池匹配，显式 `categories`（如 `credit_china_restriction` 声明 `qualification`＋`rejection`）按声明池跨池检索。`docs/evaluation/` 下历史报告保留原口径结论不改。
