"""Regression tests for rule-based scoring-table extraction."""
from bid_agent.services.scoring_table import (
    extract_proof_requirements,
    parse_tiers,
    scoring_items_from_blocks,
)
from bid_agent.services.scoring_requirements import scoring_field_key


def _table(text, *, bid="b1", page="39", path=("第四章 评标办法（综合评分法）", "2.2")):
    return {"id": bid, "type": "table", "text": text, "page": page, "section_path": list(path)}


def _text(text, *, bid="t1", path=("第四章 评标办法（综合评分法）",)):
    return {"id": bid, "type": "section", "text": text, "page": None, "section_path": list(path)}


def test_cross_page_truncated_price_row_merges_following_fragment():
    blocks = [
        _text('第1 包：', bid='p1'),
        _table('\n'.join([
            '| 类别 | 评分内容 | 评分标准 | 分值范围 |',
            '| --- | --- | --- | --- |',
            '|  | 价格分 | 价格分统一采用低价优先法，即满足招标文件要求且投标价格最 |  |',
        ]), bid='t1', page='66'),
        _table('\n'.join([
            '| （30分） | 低的投标报价为评标基准价，其价格分为满分30 分。其他投标人 的价格分统一按照下列公式计算： 投标报价得分＝（评标基准价/投标报价）×30％×100 |',
            '| --- | --- |',
        ]), bid='t2', page='67'),
    ]
    items = scoring_items_from_blocks(blocks)
    assert [(entry['group'], entry['title'], entry['max_score']) for entry in items] == [
        ('第1包', '价格分', 30.0),
    ]
    assert '评标基准价' in items[0]['criteria_raw']
    assert items[0]['dimension'] == '价格'


def test_pipe_table_extracts_subitems_and_continuation():
    main = "\n".join([
        "| 条款 号 | 评分因素 | 评分标准 |",
        "| --- | --- | --- |",
        "| 2.2.1 | 分值构成 （总分 100 分） | 价格：30分 服务：36分 履约能力：34分 |",
        "| 2.2.2.1 | 价格 | 有效投标报价（扣除经评审合格的“价格扣除”）等于评标基准值得 30分。 |",
        "| 2.2.2.3 | 履约能力 | 业绩（25分） 每提供 1 个得 5 分，最多得 25 分。 |",
        "|  |  | 服务承诺 （8分） | 承诺积极配合采购人工作的，得4分。提供承诺函 |",
        "| 2.2.2.2 | 服务 | 运维方案（15分） 每个运维项目得2.5分；本项最高得15分。 安全运维保障（5分） 每提供一项得1分，本项最高得5分。 |",
    ])
    cont = "\n".join([
        "|  |  | ⑤安全培训保障； 每提供一项得1分，本项最高得5分，不提供不得分。 |  |",
        "| --- | --- | --- | --- |",
        "|  |  | 技术支持能力（9分） 每有一个项目得1.5分，最多得9分。提供证明材料。 |  |",
    ])
    items = scoring_items_from_blocks([_table(main), _table(cont, bid="b2", page="40")])
    by_title = {item["title"]: item for item in items}
    assert set(by_title) == {"价格", "运维方案", "安全运维保障", "服务承诺", "业绩", "技术支持能力"}
    assert by_title["价格"]["max_score"] == 30
    assert by_title["运维方案"]["dimension"] == "服务"
    assert by_title["业绩"]["dimension"] == "履约能力"
    assert "⑤安全培训保障" in by_title["安全运维保障"]["criteria_raw"]
    assert by_title["服务承诺"]["max_score"] == 8
    assert by_title["服务承诺"]["dimension"] in {"服务", "履约能力"}
    assert sum(item["max_score"] for item in items) == 92
    assert len({item["group"] for item in items}) == 1
    # 价格折扣不应被误判为扣分项
    assert all(tier["kind"] == "gain" for tier in by_title["价格"]["tiers"])
    assert len(by_title["运维方案"]["tiers"]) >= 2


def test_pipe_table_multi_package_groups():
    first = "\n".join([
        "| 类别 | 评分内容 | 评分标准 | 分值范围 |",
        "| --- | --- | --- | --- |",
        "| 技术资信分 （70 分） | 技术参 数及要 求 | 每满足一项得3分，满分30分。 | 0-30分 |",
        "|  | 业绩 | 每提供一个得1分，满分6分。提供合同扫描件。 | 0-6分 |",
    ])
    second = "\n".join([
        "| 类别 | 评分内容 | 评分标准 | 分值范围 |",
        "| --- | --- | --- | --- |",
        "| 技术资信分 （70 分） | 业绩 | 每提供一个得1分，满分6分。 | 0-6分 |",
        "| 价格分 （30 分） | 价格分统一采用低价优先法，满分30分。 |  |  |",
    ])
    blocks = [
        _text("第1 包：", bid="p1"),
        _table(first, bid="t1", page="64"),
        _text("第2 包：", bid="p2"),
        _table(second, bid="t2", page="67"),
    ]
    items = scoring_items_from_blocks(blocks)
    assert [item["title"] for item in items] == ["技术参数及要求", "业绩", "业绩", "价格分"]
    assert [item["max_score"] for item in items] == [30, 6, 6, 30]
    groups = [item["group"] for item in items]
    assert groups[0] == groups[1] == "第1包"
    assert groups[2] == groups[3] == "第2包"
    assert items[0]["dimension"] == "技术资信分（70分）"
    assert items[1]["dimension"] == "技术资信分（70分）"


def test_docx_flat_scoring_text():
    flat = "\n".join([
        "包2",
        "详细评审标准",
        "评审办法:综合评分法",
        "主客观项",
        "评审因素",
        "评分标准说明",
        "分值范围",
        "价格分",
        "价格评审",
        "采用低价优先法计算，价格得分=(评标基准价／投标报价)×10%×100。",
        "区间打分(0-10)",
        "商务部分",
        "综合实力",
        "1.投标人具有ISO20000证书得0.5分，否则不得分。",
        "2.投标人具有ISO27001证书得0.5分，否则不得分。",
        "勾选打分(0;0.5;1)",
        "培训方案",
        "培训方案内容科学周密，得5分；",
        "培训方案内容完整，得3分；",
        "未提供培训方案内容，得0分。",
        "服务方案",
        "服务方案内容科学周密，得5分；",
        "未提供服务方案内容，得0分。",
        "注：1.评分分值精确到小数点后一位。",
    ])
    block = {"id": "flat", "type": "section", "text": flat, "page": None, "section_path": ["第六部分"]}
    items = scoring_items_from_blocks([block])
    assert [(item["title"], item["max_score"]) for item in items] == [
        ("价格评审", 10),
        ("综合实力", 1),
        ("培训方案", 5),
        ("服务方案", 5),
    ]
    assert items[0]["group"] == "第2包"
    assert items[1]["dimension"] == "商务部分"
    assert items[0]["max_score"] + items[1]["max_score"] == 11


def test_non_scoring_chapter_tables_are_ignored():
    body = "\n".join([
        "| 考核项 | 考核标准 | 分值 |",
        "| --- | --- | --- |",
        "| 工单考评 | 按工单及时率考评 | 0.5分 |",
        "| 制度考评 | 制度执行情况 | 5分 |",
    ])
    block = {"id": "k1", "type": "table", "text": body, "page": "66", "section_path": ["第五章 考核办法"]}
    assert scoring_items_from_blocks([block]) == []


def test_tiers_and_proofs():
    tiers = parse_tiers("完全满足得46分，每有一项不满足扣2.3分。提供证书复印件。", 46)
    kinds = {tier["kind"] for tier in tiers}
    assert "deduct" in kinds
    tiers_ok = parse_tiers("价格最低的投标报价得30分。", 30)
    assert tiers_ok and tiers_ok[0]["score"] == 30 and tiers_ok[0]["kind"] == "gain"
    proofs = extract_proof_requirements("投标文件中提供证书扫描件并加盖公章。")
    assert proofs and "证书" in proofs[0]
    fallback = extract_proof_requirements("类似项目业绩合同")
    assert fallback


def test_same_title_in_different_dimensions_stays_distinct():
    table = "\n".join([
        "| 评分维度 | 评分项 | 分值 | 评分标准 |",
        "| --- | --- | --- | --- |",
        "| 履约能力 | 业绩 | 5 | 企业业绩 |",
        "| 服务 | 业绩 | 10 | 项目经理个人业绩 |",
    ])
    items = scoring_items_from_blocks([_table(table)])
    assert [
        (item["dimension"], item["title"], item["max_score"], item["criteria_raw"])
        for item in items
    ] == [
        ("履约能力", "业绩", 5.0, "企业业绩"),
        ("服务", "业绩", 10.0, "项目经理个人业绩"),
    ]
    assert sum(item["max_score"] for item in items) == 15
    assert len({scoring_field_key(item) for item in items}) == 2
    assert not any(item["identity_conflict"] for item in items)


def test_ambiguous_same_identity_items_are_kept_and_flagged():
    table = "\n".join([
        "| 评分维度 | 评分项 | 分值 | 评分标准 |",
        "| --- | --- | --- | --- |",
        "| 履约能力 | 业绩 | 5 | 企业类似项目业绩 |",
        "| 履约能力 | 业绩 | 10 | 项目经理个人业绩 |",
    ])
    items = scoring_items_from_blocks([_table(table)])
    assert [(item["max_score"], item["criteria_raw"]) for item in items] == [
        (5.0, "企业类似项目业绩"),
        (10.0, "项目经理个人业绩"),
    ]
    assert [item["occurrence"] for item in items] == [1, 2]
    assert all(item["identity_conflict"] for item in items)
    assert all(item["review_note"] for item in items)
    assert len({scoring_field_key(item) for item in items}) == 2


def test_repeated_identical_scoring_row_is_merged():
    table = "\n".join([
        "| 评分维度 | 评分项 | 分值 | 评分标准 |",
        "| --- | --- | --- | --- |",
        "| 服务 | 业绩 | 10 | 项目经理个人业绩 |",
        "| 服务 | 业绩 | 10 | 项目经理个人业绩 |",
    ])
    items = scoring_items_from_blocks([_table(table)])
    assert [(item["title"], item["max_score"]) for item in items] == [("业绩", 10.0)]
    assert not items[0]["identity_conflict"]


def test_clause_number_keeps_same_title_items_apart():
    table = "\n".join([
        "| 条款号 | 评分因素 | 评分标准 | 分值 |",
        "| --- | --- | --- | --- |",
        "| 2.2.2.3 | 业绩 | 企业业绩每提供1个得5分 | 5 |",
        "| 2.2.2.4 | 业绩 | 项目经理业绩每提供1个得5分 | 5 |",
    ])
    items = scoring_items_from_blocks([_table(table)])
    assert [(item["clause"], item["criteria_raw"]) for item in items] == [
        ("2.2.2.3", "企业业绩每提供1个得5分"),
        ("2.2.2.4", "项目经理业绩每提供1个得5分"),
    ]
    assert len({scoring_field_key(item) for item in items}) == 2