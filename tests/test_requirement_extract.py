from bid_agent.parsing.document_parser import BidDocumentSection
from bid_agent.schemas.documents import ParsedBlock
from bid_agent.services.requirement_extract import extract_requirements_from_parsed


def test_extract_overview_and_category_clauses_with_evidence():
    sections = [
        BidDocumentSection(
            index=1, title='第一章 招标公告', level=1,
            content='项目名称：安阳市政务信息化运维项目\n项目编号：安财招标采购-2026-23\n预算金额：7293656元\n采购人：安阳市政务大数据中心\n采购方式：公开招标',
            markdown='## 第一章 招标公告\n项目名称：安阳市政务信息化运维项目\n项目编号：安财招标采购-2026-23\n预算金额：7293656元\n采购人：安阳市政务大数据中心\n采购方式：公开招标',
            metadata={'title_path': ['第一章 招标公告'], 'page_start': 3},
        ),
        BidDocumentSection(
            index=2, title='2.申请人的资格要求：', level=2,
            content='投标人须具备独立法人资格。',
            markdown='## 2.申请人的资格要求：\n投标人须具备独立法人资格。',
            metadata={'title_path': ['第一章 招标公告', '2.申请人的资格要求：'], 'page_start': 4},
        ),
        BidDocumentSection(
            index=3, title='废标条款', level=2,
            content='有弄虚作假行为的，作废标处理。',
            markdown='## 废标条款\n有弄虚作假行为的，作废标处理。',
            metadata={'title_path': ['第三章 投标人须知', '废标条款'], 'page_start': 20},
        ),
        BidDocumentSection(
            index=4, title='第四章 评标办法（综合评分法）', level=1,
            content='技术部分 40 分，商务部分 20 分，价格 40 分。',
            markdown='## 第四章 评标办法（综合评分法）\n技术部分 40 分，商务部分 20 分，价格 40 分。',
            metadata={'title_path': ['第四章 评标办法（综合评分法）'], 'page_start': 50},
        ),
    ]
    blocks = [
        ParsedBlock(
            id='block_overview', type='section', text=sections[0].markdown,
            section_index=1, section_path=['第一章 招标公告'], page=3,
        ),
        ParsedBlock(
            id='block_qual', type='section', text=sections[1].markdown,
            section_index=2, section_path=['第一章 招标公告', '2.申请人的资格要求：'], page=4,
        ),
    ]
    items = extract_requirements_from_parsed(
        project_id='prj_demo',
        document_version_id='dv_demo',
        job_id='job_demo',
        parsed={'sections': sections, 'blocks': blocks},
    )
    categories = {item.category for item in items}
    assert 'overview' in categories
    assert 'qualification' in categories
    assert 'rejection' in categories
    assert 'scoring' in categories
    overview = [item for item in items if item.category == 'overview']
    assert any('安财招标采购-2026-23' in (item.normalized_value or '') for item in overview)
    assert any(item.source_refs and item.source_refs[0].block_id for item in overview)


def test_statutory_qualification_and_rejection_clauses_are_recalled_with_evidence():
    blocks = [
        ParsedBlock(
            id='block_qual',
            type='section',
            text=(
                '投标人资格要求：符合《中华人民共和国政府采购法》第二十二条规定；'
                '开标日通过“信用中国”网站查询未被列入失信被执行人；'
                '供应商参加政府采购活动前三年内无重大违法记录；'
                '本项目不接受联合体投标，不接受进口产品投标。'
            ),
            section_index=1,
            section_path=['第一章 招标公告'],
            page=3,
        ),
        ParsedBlock(
            id='block_rej',
            type='section',
            text=(
                '投标无效条款：（1）投标文件未按照招标文件规定要求签署、盖章的；'
                '（2）不具备招标文件中规定的资格要求的；'
                '（3）报价超过招标文件规定的预算金额或者最高限价的；'
                '（4）投标文件含有采购人不能接受的附加条件的；'
                '（5）投标报价均超过了采购预算，采购人不能支付的；'
                '（6）有效投标人不足三家作废标处理。'
            ),
            section_index=2,
            section_path=['第二章 投标人须知'],
            page=8,
        ),
    ]
    items = extract_requirements_from_parsed(
        project_id='prj_demo',
        document_version_id='dv_demo',
        job_id=None,
        parsed={'sections': [], 'blocks': blocks},
    )
    qualification_blob = '\n'.join(
        f'{item.title}\n{item.raw_text}' for item in items if item.category == 'qualification'
    )
    rejection_blob = '\n'.join(
        f'{item.title}\n{item.raw_text}' for item in items if item.category == 'rejection'
    )
    for needle in ('第二十二条', '信用中国', '无重大违法记录', '不接受联合体', '不接受进口产品'):
        assert needle in qualification_blob
    for needle in (
        '签署、盖章',
        '不具备招标文件中规定的资格要求',
        '预算金额或者最高限价',
        '采购人不能接受的附加条件',
        '均超过了采购预算',
        '不足三家',
    ):
        assert needle in rejection_blob
    clause_items = [
        item for item in items
        if item.category in {'qualification', 'rejection'}
        and item.source_refs
        and item.source_refs[0].block_id
    ]
    assert len(clause_items) >= 8


def test_clause_rules_negative_samples_keep_precision_and_drop_false_promises():
    import json
    import sys
    from pathlib import Path

    from bid_agent.analysis.clause_rules import CLAUSE_RULES, extract_clause_candidates

    assert len(CLAUSE_RULES) == 22
    root = Path(__file__).resolve().parents[1]
    golden = json.loads(
        (root / 'docs/samples/golden/clause-rule-negatives.json').read_text(encoding='utf-8')
    )
    cases = golden['cases']
    for case in cases:
        block = ParsedBlock(
            id=f"neg_{case['id']}",
            type='section',
            text=case['text'],
            section_index=1,
            section_path=['负样本'],
            page=1,
        )
        hits = {item['rule_id'] for item in extract_clause_candidates([block], [])}
        assert not (hits & set(case['forbidden_rules'])), (case['id'], hits)
    scripts_dir = str(root / 'scripts')
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from eval_requirement_recall import evaluate_clause_rule_negatives

    metrics = evaluate_clause_rule_negatives(cases)
    assert metrics['cases'] == len(cases)
    assert metrics['false_positive_cases'] == 0
    assert metrics['false_positive_rate'] == 0.0
    assert metrics['precision'] == 1.0
