"""B14 export templates and DOCX structure checklist."""
import base64
import io
import re
import zipfile

import pytest
from docx import Document
from docx.oxml.ns import qn

from bid_agent.infrastructure.docx_export import build_bid_docx, inspect_docx_structure
from bid_agent.infrastructure.export_templates import filter_sections, get_template, list_templates
from bid_agent.services.response_matrix import missing_materials_list


def test_builtin_templates_and_section_filter():
    templates = {item['id'] for item in list_templates()}
    assert {'full', 'technical', 'commercial', 'dark_technical'} <= templates
    sections = [
        {'section_key': 'cover', 'title': '封面', 'level': 1, 'sort_order': 0, 'body_markdown': ''},
        {'section_key': 'technical', 'title': '技术', 'level': 1, 'sort_order': 1, 'body_markdown': '方案'},
        {'section_key': 'score_1', 'title': '评分1', 'level': 2, 'sort_order': 2, 'body_markdown': ''},
        {'section_key': 'commercial', 'title': '商务', 'level': 1, 'sort_order': 3, 'body_markdown': ''},
        {'section_key': 'pricing', 'title': '报价', 'level': 1, 'sort_order': 4, 'body_markdown': ''},
    ]
    technical = filter_sections(sections, get_template('technical'))
    keys = {item['section_key'] for item in technical}
    assert 'technical' in keys and 'score_1' in keys
    assert 'pricing' not in keys
    commercial = filter_sections(sections, get_template('commercial'))
    assert {item['section_key'] for item in commercial} == {'cover', 'commercial', 'pricing'}


def test_docx_structure_has_toc_page_numbers_and_dark_cover():
    sections = [
        {
            'section_key': 'technical',
            'title': '技术方案',
            'level': 1,
            'sort_order': 0,
            'body_markdown': '响应正文【验收锚点】',
        },
    ]
    missing = [{
        'requirement_title': '★响应时间',
        'requirement_category': 'technical',
        'is_mandatory': True,
        'response_status': 'uncovered',
        'materials': ['待映射响应章节'],
    }]
    content = build_bid_docx(
        project_name='黄金样本项目',
        sections=sections,
        cover={'title': '黄金样本项目', 'bidder_name': '应被隐藏的公司'},
        missing_materials=missing,
        matrix_rows=[{
            'requirement_title': '技术方案完整性',
            'requirement_category': 'technical',
            'section_title': '技术方案',
            'response_status': 'drafted',
            'is_mandatory': True,
        }],
        template_id='dark_technical',
    )
    structure = inspect_docx_structure(content)
    assert structure['has_cover_marker']
    assert structure['has_toc']
    assert structure['has_toc_field']
    assert structure['has_page_numbers']
    assert structure['has_missing_appendix']
    assert structure['heading_count'] >= 2

    doc = Document(io.BytesIO(content))
    text = '\n'.join(p.text for p in doc.paragraphs)
    assert '暗标' in text
    assert '应被隐藏的公司' not in text
    assert '验收锚点' in text
    assert '缺失材料与待办清单' in text


def test_full_export_contains_tables_toc_field_and_all_matrix_rows():
    sections = [{
        'section_key': 'technical',
        'title': '技术方案',
        'level': 1,
        'sort_order': 0,
        'body_markdown': '技术响应正文',
    }]
    matrix_rows = []
    for index in range(1, 86):
        if index == 1:
            category = 'scoring'
            title = '评分项：实施能力'
        elif index % 2 == 0:
            category = 'technical'
            title = f'技术要求 {index}'
        else:
            category = 'commercial'
            title = f'商务要求 {index}'
        matrix_rows.append({
            'requirement_title': title,
            'requirement_category': category,
            'requirement_raw_text': f'具体要求 {index}',
            'requirement_value': '10分' if category == 'scoring' else '',
            'section_title': '技术方案',
            'response_status': 'drafted',
            'response_summary': '已响应',
            'is_mandatory': True,
        })
    content = build_bid_docx(
        project_name='完整导出测试',
        sections=sections,
        matrix_rows=matrix_rows,
        template_id='full',
    )
    structure = inspect_docx_structure(content)
    assert structure['has_toc_field'] is True
    # 评分索引表、商务偏离表、技术偏离表、响应矩阵摘要四张表。
    assert structure['table_count'] >= 4

    doc = Document(io.BytesIO(content))
    text = '\n'.join(p.text for p in doc.paragraphs)
    assert '评分索引表' in text
    assert '商务偏离表' in text
    assert '技术偏离表' in text
    assert '响应矩阵摘要' in text
    all_cells = [
        cell.text
        for table in doc.tables
        for row in table.rows
        for cell in row.cells
    ]
    # 超过旧 80 行截断上限的条目也必须进入导出结果。
    assert any('商务要求 85' in cell for cell in all_cells)
    assert any('技术要求 84' in cell for cell in all_cells)
    matrix_table = next(
        table for table in doc.tables
        if [cell.text for cell in table.rows[0].cells][:3] == ['序号', '约束', '类别']
    )
    assert len(matrix_table.rows) == 1 + len(matrix_rows)


def test_export_templates_api_and_template_export(client):
    # Lightweight API smoke: templates listing does not require a project.
    listed = client.get('/v1/export-templates')
    assert listed.status_code == 200
    payload = listed.json()
    assert payload['template_version']
    assert any(item['id'] == 'full' for item in payload['templates'])
    assert 'pdf_converter_available' in payload


def test_markdown_body_is_rendered_to_word_and_internal_markers_removed():
    sections = [{
        'section_key': 'technical',
        'title': '技术方案',
        'level': 1,
        'sort_order': 0,
        'body_markdown': '\n'.join([
            '# 技术方案',
            '## 一、实施方案',
            '**加粗重点**与普通文字',
            '- 列表项一',
            '- 列表项二',
            '1. 编号项一',
            '| 指标 | 响应 |',
            '| --- | --- |',
            '| 并发 | **100** |',
            '<!-- page:12 -->',
            '正文结尾 [[page:13]]',
        ]),
    }]
    content = build_bid_docx(
        project_name='Markdown 渲染测试',
        sections=sections,
        template_id='technical',
    )
    structure = inspect_docx_structure(content)
    assert structure['has_toc_field'] is True
    assert structure['placeholder_count'] == 0
    assert structure['markdown_leak_count'] == 0
    assert structure['table_count'] == 1

    doc = Document(io.BytesIO(content))
    texts = [paragraph.text for paragraph in doc.paragraphs]
    combined = '\n'.join(texts)
    assert '##' not in combined
    assert '**' not in combined
    assert '<!--' not in combined
    assert 'page:12' not in combined
    assert '[[page:13]]' not in combined
    # 目录只保留真实 Word TOC 域，不再追加重复的静态章节清单。
    assert sum(1 for text in texts if text.strip() == '技术方案') == 1
    # Hand-written heading numbers are removed because Word applies automatic
    # 1 / 1.1 / 1.1.1 numbering to Heading 1-3 after export.
    assert any(text.strip() == '实施方案' for text in texts)
    assert not any(text.strip() == '一、实施方案' for text in texts)
    bold_paragraph = next(paragraph for paragraph in doc.paragraphs if '加粗重点' in paragraph.text)
    assert any(run.bold and '加粗重点' in run.text for run in bold_paragraph.runs)
    bullet = next(paragraph for paragraph in doc.paragraphs if paragraph.text == '列表项一')
    assert bullet.style.name.startswith('List Bullet')
    numbered = next(paragraph for paragraph in doc.paragraphs if paragraph.text == '编号项一')
    assert numbered.style.name.startswith('List Number')
    assert len(doc.tables) == 1
    assert [cell.text for cell in doc.tables[0].rows[0].cells] == ['指标', '响应']
    assert [cell.text for cell in doc.tables[0].rows[1].cells] == ['并发', '100']
    assert doc.tables[0].rows[1].cells[1].paragraphs[0].runs[0].bold is True


def test_deviation_tables_use_explicit_fields_and_subvolume_scope():
    sections = [
        {'section_key': 'technical', 'title': '技术方案', 'level': 1, 'sort_order': 1, 'body_markdown': ''},
        {'section_key': 'score_1', 'title': '技术评分项', 'level': 2, 'sort_order': 2, 'body_markdown': ''},
        {'section_key': 'commercial', 'title': '商务响应', 'level': 1, 'sort_order': 3, 'body_markdown': ''},
        {'section_key': 'score_2', 'title': '商务评分项', 'level': 2, 'sort_order': 4, 'body_markdown': ''},
        {'section_key': 'pricing', 'title': '报价文件', 'level': 1, 'sort_order': 5, 'body_markdown': ''},
    ]
    matrix_rows = [
        {
            'requirement_category': 'technical',
            'requirement_title': '技术要求A',
            'requirement_raw_text': '系统可用性不低于99.9%',
            'requirement_value': '',
            'section_key': 'technical',
            'section_title': '技术方案',
            'response_status': 'waived',
            'response_summary': '响应摘要不应替代偏离结论',
            'notes': '内部备注：无法满足，报价为12345元，状态为豁免',
            'deviation_status': 'pending_review',
            'deviation_description': '',
            'is_mandatory': True,
        },
        {
            'requirement_category': 'technical',
            'requirement_title': '技术要求B',
            'requirement_raw_text': '交付周期不超过30日',
            'requirement_value': '',
            'section_key': 'technical',
            'section_title': '技术方案',
            'response_status': 'responded',
            'response_summary': '',
            'notes': '内部核价未结束，有负偏离',
            'deviation_status': 'negative',
            'deviation_description': '交付周期晚5个工作日，负偏离',
            'deviation_confirmed_by': 'u_reviewer',
            'is_mandatory': True,
        },
        {
            'requirement_category': 'commercial',
            'requirement_title': '商务要求A',
            'requirement_raw_text': '报价最高限价100万元',
            'requirement_value': '',
            'section_key': 'commercial',
            'section_title': '商务响应',
            'response_status': 'responded',
            'response_summary': '已按商务要求响应',
            'notes': '内部报价核价12345元，不对外',
            'deviation_status': 'pending_review',
            'deviation_description': '',
            'is_mandatory': True,
        },
        {
            'requirement_category': 'qualification',
            'requirement_title': '资格要求A',
            'requirement_raw_text': '具备独立法人资格',
            'requirement_value': '',
            'section_key': 'commercial',
            'section_title': '商务响应',
            'response_status': 'responded',
            'notes': '内部资格备注不应导出',
            'deviation_status': 'no_deviation',
            'deviation_description': '已提供营业执照，无偏离',
            'is_mandatory': True,
        },
        {
            'requirement_category': 'scoring',
            'requirement_title': '技术评分A',
            'requirement_raw_text': '技术评分标准A',
            'requirement_value': '5分',
            'section_key': 'score_1',
            'section_title': '技术评分项',
            'response_status': 'drafted',
            'deviation_status': 'pending_review',
        },
        {
            'requirement_category': 'scoring',
            'requirement_title': '商务评分B',
            'requirement_raw_text': '商务评分标准B',
            'requirement_value': '10分',
            'section_key': 'score_2',
            'section_title': '商务评分项',
            'response_status': 'drafted',
            'deviation_status': 'pending_review',
        },
    ]
    technical = build_bid_docx(
        project_name='分册隔离测试',
        sections=sections,
        matrix_rows=matrix_rows,
        template_id='technical',
    )
    technical_doc = Document(io.BytesIO(technical))
    technical_text = '\n'.join(p.text for p in technical_doc.paragraphs)
    technical_cells = [
        cell.text
        for table in technical_doc.tables
        for row in table.rows
        for cell in row.cells
    ]
    technical_all = '\n'.join([technical_text, *technical_cells])
    assert '技术偏离表' in technical_text
    assert '商务偏离表' not in technical_text
    assert '技术评分A' in technical_all
    assert '商务评分B' not in technical_all
    assert '报价最高限价100万元' not in technical_all
    assert '内部报价核价12345元' not in technical_all
    assert '内部备注：无法满足' not in technical_all
    assert '内部核价未结束' not in technical_all
    assert '报价为12345元' not in technical_all
    deviation_table = next(
        table for table in technical_doc.tables
        if table.rows[0].cells[0].text == '序号'
        and [cell.text for cell in table.rows[0].cells][4:6] == ['响应状态', '偏离状态']
    )
    assert [cell.text for cell in deviation_table.rows[0].cells] == [
        '序号', '招标要求', '具体内容', '响应章节', '响应状态', '偏离状态', '偏离说明',
    ]
    technical_row_a = deviation_table.rows[1].cells
    assert technical_row_a[4].text == '豁免'
    assert technical_row_a[5].text == '待核对'
    assert technical_row_a[6].text == '待核对'
    assert '无偏离' not in [cell.text for cell in technical_row_a]
    technical_row_b = deviation_table.rows[2].cells
    assert technical_row_b[4].text == '已响应'
    assert technical_row_b[5].text == '负偏离'
    assert technical_row_b[6].text == '交付周期晚5个工作日，负偏离'

    commercial = build_bid_docx(
        project_name='分册隔离测试',
        sections=sections,
        matrix_rows=matrix_rows,
        template_id='commercial',
    )
    commercial_doc = Document(io.BytesIO(commercial))
    commercial_text = '\n'.join(p.text for p in commercial_doc.paragraphs)
    commercial_cells = [
        cell.text
        for table in commercial_doc.tables
        for row in table.rows
        for cell in row.cells
    ]
    commercial_all = '\n'.join([commercial_text, *commercial_cells])
    assert '商务偏离表' in commercial_text
    assert '技术偏离表' not in commercial_text
    assert '资格与废标偏离表' in commercial_text
    assert '资格要求A' in commercial_all
    assert '内部资格备注不应导出' not in commercial_all
    assert '具备独立法人资格' not in technical_all
    assert '内部资格备注不应导出' not in technical_all
    assert '报价最高限价100万元' in commercial_all
    assert '内部报价核价12345元' not in commercial_all
    assert '商务评分B' in commercial_all
    assert '技术评分A' not in commercial_all
    assert '交付周期晚5个工作日' not in commercial_all
    assert '内部核价未结束' not in commercial_all
    assert '系统可用性不低于99.9%' not in commercial_all

    full = build_bid_docx(
        project_name='分册隔离测试',
        sections=sections,
        matrix_rows=matrix_rows,
        template_id='full',
    )
    full_doc = Document(io.BytesIO(full))
    full_text = '\n'.join(p.text for p in full_doc.paragraphs)
    full_cells = [
        cell.text
        for table in full_doc.tables
        for row in table.rows
        for cell in row.cells
    ]
    full_all = '\n'.join([full_text, *full_cells])
    assert '商务偏离表' in full_text
    assert '技术偏离表' in full_text
    assert '资格与废标偏离表' in full_text
    assert '报价最高限价100万元' in full_all
    assert '系统可用性不低于99.9%' in full_all
    # 资格与废标偏离表也保留在完整标书中。
    assert '具备独立法人资格' in full_all
    assert '内部备注' not in full_all
    assert '内部核价未结束' not in full_all
    assert '内部报价核价12345元' not in full_all


def test_scoped_missing_materials_keep_requirement_category_and_section_key():
    sections = [
        {'section_key': 'technical', 'title': '技术方案', 'level': 1, 'sort_order': 1, 'body_markdown': ''},
        {'section_key': 'score_1', 'title': '技术评分项', 'level': 2, 'sort_order': 2, 'body_markdown': ''},
        {'section_key': 'commercial', 'title': '商务响应', 'level': 1, 'sort_order': 3, 'body_markdown': ''},
        {'section_key': 'score_2', 'title': '商务评分项', 'level': 2, 'sort_order': 4, 'body_markdown': ''},
    ]
    matrix_rows = [
        {'id': 'r1', 'requirement_item_id': 'q1', 'requirement_category': 'technical',
         'requirement_title': '技术缺失材料条目', 'section_id': 's1', 'section_key': 'technical',
         'section_title': '技术方案', 'response_status': 'missing_material',
         'missing_materials': ['技术补充材料'], 'is_mandatory': True},
        {'id': 'r2', 'requirement_item_id': 'q2', 'requirement_category': 'scoring',
         'requirement_title': '技术评分缺失材料条目', 'section_id': 's2', 'section_key': 'score_1',
         'section_title': '技术评分项', 'response_status': 'missing_material',
         'missing_materials': ['技术评分补充材料'], 'is_mandatory': True},
        {'id': 'r3', 'requirement_item_id': 'q3', 'requirement_category': 'commercial',
         'requirement_title': '商务缺失材料条目', 'section_id': 's3', 'section_key': 'commercial',
         'section_title': '商务响应', 'response_status': 'missing_material',
         'missing_materials': ['商务补充材料'], 'is_mandatory': True},
        {'id': 'r4', 'requirement_item_id': 'q4', 'requirement_category': 'qualification',
         'requirement_title': '资格缺失材料条目', 'section_id': 's3', 'section_key': 'commercial',
         'section_title': '商务响应', 'response_status': 'missing_material',
         'missing_materials': ['资格补充材料'], 'is_mandatory': True},
        {'id': 'r5', 'requirement_item_id': 'q5', 'requirement_category': 'scoring',
         'requirement_title': '商务评分缺失材料条目', 'section_id': 's4', 'section_key': 'score_2',
         'section_title': '商务评分项', 'response_status': 'missing_material',
         'missing_materials': ['商务评分补充材料'], 'is_mandatory': True},
    ]
    missing = missing_materials_list(matrix_rows)
    assert len(missing) == 5
    for item in missing:
        assert item['requirement_category']
        assert item['section_key']
    by_title = {item['requirement_title']: item for item in missing}
    assert by_title['技术评分缺失材料条目']['requirement_category'] == 'scoring'
    assert by_title['技术评分缺失材料条目']['section_key'] == 'score_1'
    assert by_title['商务评分缺失材料条目']['section_key'] == 'score_2'

    def rendered(template_id):
        content = build_bid_docx(
            project_name='缺失材料分册测试',
            sections=sections,
            missing_materials=missing,
            template_id=template_id,
        )
        structure = inspect_docx_structure(content)
        doc = Document(io.BytesIO(content))
        text = '\n'.join(paragraph.text for paragraph in doc.paragraphs)
        return structure, text

    technical_structure, technical_text = rendered('technical')
    assert technical_structure['has_missing_appendix'] is True
    assert '技术缺失材料条目' in technical_text
    assert '技术评分缺失材料条目' in technical_text
    for excluded in ('商务缺失材料条目', '资格缺失材料条目', '商务评分缺失材料条目'):
        assert excluded not in technical_text

    commercial_structure, commercial_text = rendered('commercial')
    assert commercial_structure['has_missing_appendix'] is True
    assert '商务缺失材料条目' in commercial_text
    assert '资格缺失材料条目' in commercial_text
    assert '商务评分缺失材料条目' in commercial_text
    for excluded in ('技术缺失材料条目', '技术评分缺失材料条目'):
        assert excluded not in commercial_text

    dark_structure, dark_text = rendered('dark_technical')
    assert dark_structure['has_missing_appendix'] is True
    assert '技术缺失材料条目' in dark_text
    assert '技术评分缺失材料条目' in dark_text
    assert '商务缺失材料条目' not in dark_text

    full_structure, full_text = rendered('full')
    assert full_structure['has_missing_appendix'] is True
    for included in (
        '技术缺失材料条目', '技术评分缺失材料条目', '商务缺失材料条目',
        '资格缺失材料条目', '商务评分缺失材料条目',
    ):
        assert included in full_text


def test_dark_technical_redacts_bidder_and_asset_identity_in_body_and_appendix():
    sections = [{
        'section_key': 'technical',
        'title': '技术方案（示例科技有限公司）',
        'level': 1,
        'sort_order': 0,
        'body_markdown': (
            '持证单位：示例科技有限公司；项目经理：张三。\n\n'
            '| 项目 | 内容 |\n| --- | --- |\n'
            '| 证书编号 | CN-BASE-ISO9001-2026-001 |\n'
        ),
    }]
    missing = [{
        'requirement_title': '张三的 PMP 证书',
        'requirement_category': 'technical',
        'is_mandatory': True,
        'response_status': 'mapped',
        'materials': ['示例科技有限公司社保材料'],
    }]
    terms = ['示例科技有限公司', '张三', 'CN-BASE-ISO9001-2026-001']
    content = build_bid_docx(
        project_name='某项目',
        sections=sections,
        cover={'title': '某项目', 'bidder_name': '示例科技有限公司'},
        missing_materials=missing,
        template_id='dark_technical',
        identity_terms=terms,
    )
    structure = inspect_docx_structure(content, forbidden_terms=terms)
    assert structure['identity_terms_checked'] == 3
    assert structure['identity_leak_count'] == 0
    assert structure['identity_leaks'] == {}

    doc = Document(io.BytesIO(content))
    text = '\n'.join(p.text for p in doc.paragraphs)
    cells = '\n'.join(cell.text for table in doc.tables for row in table.rows for cell in row.cells)
    combined = f'{text}\n{cells}'
    assert '示例科技有限公司' not in combined
    assert '张三' not in combined
    assert 'CN-BASE-ISO9001-2026-001' not in combined
    assert '（暗标隐去）' in combined

    full = build_bid_docx(
        project_name='某项目',
        sections=sections,
        cover={'title': '某项目', 'bidder_name': '示例科技有限公司'},
        template_id='full',
    )
    full_structure = inspect_docx_structure(full, forbidden_terms=['示例科技有限公司'])
    assert full_structure['identity_leak_count'] >= 1


def test_export_tables_strip_internal_html_comments_and_page_markers():
    sections = [{
        'section_key': 'technical',
        'title': '技术方案',
        'level': 1,
        'sort_order': 0,
        'body_markdown': '正文',
    }]
    matrix_rows = [{
        'requirement_title': '技术参数 <!-- page:3 -->',
        'requirement_category': 'technical',
        'requirement_raw_text': (
            '要求内容 <!-- table page=8 bbox=1 --> [[page:9]] 具体指标 '
            ':20-->完成 <!-- page:81'
        ),
        'requirement_value': '',
        'section_title': '技术方案',
        'response_status': 'drafted',
        'is_mandatory': True,
        'deviation_status': 'pending_review',
        'deviation_description': '说明 <!-- page:4 -->',
    }]
    missing = [{
        'requirement_title': '待补条款 <!-- page:5 -->',
        'requirement_category': 'technical',
        'is_mandatory': True,
        'response_status': 'mapped',
        'materials': ['材料 <!-- page:6 -->'],
    }]
    content = build_bid_docx(
        project_name='项目',
        sections=sections,
        matrix_rows=matrix_rows,
        missing_materials=missing,
        template_id='full',
    )
    structure = inspect_docx_structure(content)
    assert structure['markdown_leak_count'] == 0
    doc = Document(io.BytesIO(content))
    all_text = '\n'.join(p.text for p in doc.paragraphs)
    all_text += '\n' + '\n'.join(
        cell.text for table in doc.tables for row in table.rows for cell in row.cells
    )
    assert '<!--' not in all_text
    assert '-->' not in all_text
    assert '[[page' not in all_text
    assert '要求内容' in all_text
    assert '具体指标' in all_text


def test_dark_export_redacts_cover_title_and_spaced_markdown_variants():
    sections = [{
        'section_key': 'technical',
        'title': '技术方案（甲乙科技有限公司）',
        'level': 1,
        'sort_order': 0,
        'body_markdown': (
            '投标人为甲乙**科技**有限公司，协作单位为甲乙科技 有限公司。\n\n'
            '另一处：甲乙科技\n有限公司承接实施。\n'
        ),
    }]
    terms = ['甲乙科技有限公司']
    content = build_bid_docx(
        project_name='某项目',
        sections=sections,
        cover={'title': '甲乙科技有限公司投标文件', 'bidder_name': '甲乙科技有限公司'},
        template_id='dark_technical',
        identity_terms=terms,
    )
    structure = inspect_docx_structure(content, forbidden_terms=terms)
    assert structure['identity_terms_checked'] == 1
    assert structure['identity_leak_count'] == 0
    assert structure['identity_leaks'] == {}

    doc = Document(io.BytesIO(content))
    all_texts = [paragraph.text for paragraph in doc.paragraphs]
    all_texts += [
        cell.text for table in doc.tables for row in table.rows for cell in row.cells
    ]
    all_texts += [
        paragraph.text
        for section in doc.sections
        for story in (section.header, section.footer)
        for paragraph in story.paragraphs
    ]
    core = doc.core_properties
    all_texts += [
        str(getattr(core, attr) or '')
        for attr in (
            'title', 'subject', 'author', 'last_modified_by', 'keywords',
            'category', 'comments', 'content_status', 'identifier', 'language',
        )
    ]
    joined = '\n'.join(all_texts)
    compact = re.sub(r'[\s*_`~]+', '', joined)
    assert '甲乙科技有限公司' not in compact
    assert '（暗标隐去）' in joined
    assert '投标文件' in joined
    assert '暗标隐去' in (core.title or '')

    # Detection catches spaced and Markdown-split variants in non-dark files.
    full = build_bid_docx(
        project_name='某项目',
        sections=sections,
        cover={'title': '甲乙科技有限公司投标文件', 'bidder_name': '甲乙科技有限公司'},
        template_id='full',
        identity_terms=terms,
    )
    full_structure = inspect_docx_structure(full, forbidden_terms=terms)
    assert full_structure['identity_leak_count'] >= 4
    assert full_structure['identity_leaks']['甲乙科技有限公司'] >= 4

    # Document properties are part of the leak scan.
    manual = Document()
    manual.add_paragraph('无关正文')
    manual.core_properties.title = '甲乙科技有限公司'
    manual.core_properties.author = '甲乙科技有限公司'
    buffer = io.BytesIO()
    manual.save(buffer)
    manual_structure = inspect_docx_structure(buffer.getvalue(), forbidden_terms=terms)
    assert manual_structure['identity_leak_count'] == 2


def test_dark_identity_terms_include_expired_and_unlinked_assets(monkeypatch):
    from bid_agent.core.identity import Principal
    from bid_agent.services import bid_export

    user = Principal('local', '__local__', True)
    monkeypatch.setattr(
        bid_export.asset_repo,
        'list_for_project',
        lambda project_id, user, **kwargs: [
            {'subject_name': '停用公司', 'certificate_no': 'OLD-001'},
        ],
    )
    monkeypatch.setattr(
        bid_export.asset_repo,
        'list_identity_fields',
        lambda user: [
            {'subject_name': '历史公司', 'certificate_no': None},
            {'subject_name': '停用公司', 'certificate_no': 'OLD-001'},
        ],
    )
    monkeypatch.setattr(bid_export.asset_repo, 'list_dark_identity_extra', lambda user: [])
    terms = bid_export._collect_dark_identity_terms('p1', user, '投标公司')
    assert terms == ['投标公司', '停用公司', 'OLD-001', '历史公司']


def test_dark_identity_terms_cover_all_assets_without_page_truncation(monkeypatch):
    from bid_agent.core.identity import Principal
    from bid_agent.services import bid_export

    user = Principal('local', '__local__', True)
    org_assets = [
        {'subject_name': f'历史公司{i:04d}', 'certificate_no': f'CERT-{i:04d}'}
        for i in range(520)
    ]
    monkeypatch.setattr(
        bid_export.asset_repo, 'list_for_project', lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(
        bid_export.asset_repo, 'list_identity_fields', lambda user: org_assets,
    )
    terms = bid_export._collect_dark_identity_terms('p1', user, '投标公司')
    assert '历史公司0000' in terms
    assert 'CERT-0000' in terms
    assert '历史公司0519' in terms
    assert 'CERT-0519' in terms


def test_dark_identity_lookup_failure_blocks_export(monkeypatch):
    from bid_agent.core.identity import Principal
    from bid_agent.services import bid_export

    user = Principal('local', '__local__', True)
    monkeypatch.setattr(
        bid_export.asset_repo, 'list_for_project', lambda *args, **kwargs: [],
    )

    def fail(user):
        raise RuntimeError('asset store unavailable')

    monkeypatch.setattr(bid_export.asset_repo, 'list_identity_fields', fail)
    with pytest.raises(ValueError, match='阻断暗标导出'):
        bid_export._collect_dark_identity_terms('p1', user, '投标公司')


def test_docx_identity_scan_covers_first_page_and_even_page_headers_footers():
    term = '暗标测试科技有限公司'
    doc = Document()
    doc.add_paragraph('正文内容')
    section = doc.sections[0]
    section.different_first_page_header_footer = True
    section.odd_and_even_pages_header_footer = True
    section.header.paragraphs[0].text = f'普通页眉 {term}'
    section.first_page_header.paragraphs[0].text = f'首页页眉 {term}'
    section.even_page_header.paragraphs[0].text = f'偶数页眉 {term}'
    section.first_page_footer.paragraphs[0].text = f'首页页脚 {term}'
    section.even_page_footer.paragraphs[0].text = f'偶数页脚 {term}'
    stream = io.BytesIO()
    doc.save(stream)
    structure = inspect_docx_structure(stream.getvalue(), forbidden_terms=[term])
    assert structure['identity_leak_count'] == 5
    assert structure['identity_leaks'][term] == 5


def test_internal_markup_cleanup_keeps_prose_after_truncated_comment():
    from bid_agent.infrastructure.docx_markdown import (
        clean_internal_markup,
        find_internal_markup_residue,
        find_truncated_internal_markers,
    )

    raw = '前段。 <!--page:20 后段必须保留。'
    assert find_truncated_internal_markers(raw) == ['<!--page:20']
    cleaned = clean_internal_markup(raw)
    assert '前段。' in cleaned
    assert '后段必须保留。' in cleaned
    assert '<!--' not in cleaned
    assert find_internal_markup_residue(cleaned) == []

    table_raw = '前段。<!-- table page=25 bbox=84.60,548.04 后段'
    table_cleaned = clean_internal_markup(table_raw)
    assert '前段。' in table_cleaned
    assert '后段' in table_cleaned
    assert '<!--' not in table_cleaned

    unknown = '前段。 <!--内部备注'
    assert '前段。' in clean_internal_markup(unknown)
    assert find_internal_markup_residue(unknown) == ['<!--']

    truncated_with_later_end = '前段。 <!-- page:81\n中间正文保留\n:20-->后段保留'
    combined = clean_internal_markup(truncated_with_later_end)
    assert '中间正文保留' in combined
    assert '后段保留' in combined
    assert '<!--' not in combined


def test_docx_identity_scan_covers_img_alt_text_and_document_xml():
    term = '图片替代文字测试有限公司'
    png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
    )
    doc = Document()
    doc.add_paragraph(f'正文 {term}')
    body_run = doc.add_paragraph().add_run()
    body_run.add_picture(io.BytesIO(png))
    body_doc_pr = body_run._r.find('.//' + qn('wp:docPr'))
    body_doc_pr.set('descr', term)

    section = doc.sections[0]
    section.different_first_page_header_footer = True
    section.odd_and_even_pages_header_footer = True
    section.header.paragraphs[0].text = f'普通页眉 {term}'
    section.first_page_header.paragraphs[0].text = f'首页页眉 {term}'
    section.even_page_footer.paragraphs[0].text = f'偶数页页脚 {term}'
    header_run = section.header.add_paragraph().add_run()
    header_run.add_picture(io.BytesIO(png))
    header_doc_pr = header_run._r.find('.//' + qn('wp:docPr'))
    header_doc_pr.set('title', term)

    stream = io.BytesIO()
    doc.save(stream)
    structure = inspect_docx_structure(stream.getvalue(), forbidden_terms=[term])
    assert structure['identity_leaks'][term] >= 6
    # Body text, body image alt text, default header text/alt text and
    # first-page/even-page stories are all included in the scan.
    assert structure['identity_leak_count'] >= 6

    # Attribute matching is namespace/name agnostic (un-namespaced descr/title).
    from bid_agent.infrastructure import docx_export

    texts = docx_export._docx_identity_texts(doc)
    assert any(term in text for text in texts)


def test_docx_identity_scan_failure_blocks_dark_export(monkeypatch):
    from bid_agent.infrastructure import docx_export

    doc = Document()
    doc.add_paragraph('正文内容')
    stream = io.BytesIO()
    doc.save(stream)
    with monkeypatch.context() as patch:
        def fail(part, partname='XML'):
            raise ValueError(f'无法解析 DOCX XML 部件 {partname}，暗标扫描已阻断')

        patch.setattr(docx_export, '_xml_part_identity_texts', fail)
        with pytest.raises(ValueError, match='暗标扫描已阻断'):
            docx_export.inspect_docx_structure(stream.getvalue(), forbidden_terms=['测试公司'])

    # build_bid_docx post-save dark scan also propagates scan errors.
    def fail_dark_scan(doc, terms, **kwargs):
        raise ValueError('暗标扫描失败，已阻断导出')

    monkeypatch.setattr(docx_export, '_docx_identity_leaks', fail_dark_scan)
    with pytest.raises(ValueError, match='暗标扫描失败'):
        docx_export.build_bid_docx(
            project_name='项目',
            sections=[{
                'section_key': 'technical', 'title': '技术方案', 'level': 1,
                'sort_order': 0, 'body_markdown': '正文内容',
            }],
            template_id='dark_technical',
            identity_terms=['测试公司'],
        )


def test_specific_html_comments_and_residue_are_rejected_by_section_draft():
    from bid_agent.infrastructure.docx_markdown import (
        clean_internal_markup,
        find_internal_markup_residue,
        find_truncated_internal_markers,
        render_markdown_body,
    )
    from bid_agent.services import evidence_section

    comment_only_inputs = [
        '<!--内部备注-->',
        '<!--page:20 内部备注-->',
        '<!--page:20 内部备注:123-->',
        '<!-- table 内部备注 -->',
        '<!--内部备注',
    ]
    for raw in comment_only_inputs:
        assert evidence_section._has_effective_content(raw) is False

        class CommentLLM:
            def think(self, messages, **kwargs):
                return raw

        with pytest.raises(ValueError, match='模型返回空内容或无效正文'):
            evidence_section.draft_section_with_llm(
                '技术方案', {'items': [], 'assets': []}, CommentLLM(),
            )

    assert clean_internal_markup('<!--page:20 内部备注-->') == ''
    assert clean_internal_markup('<!--page:20 内部备注:123-->') == ''
    assert find_truncated_internal_markers('<!--page:20 内部备注:123-->') == []
    assert clean_internal_markup('<!-- table 内部备注 -->') == ''
    truncated = clean_internal_markup('前段。 <!--page:20 后段必须保留。')
    assert '前段。' in truncated and '后段必须保留。' in truncated
    assert '<!--' not in truncated
    assert find_internal_markup_residue('<!--内部备注') == ['<!--']
    assert find_internal_markup_residue('前段。 <!--page:20 后段必须保留。') == []

    # Unclosed unknown markup blocks rendering / export instead of leaking raw tags.
    doc = Document()
    with pytest.raises(ValueError, match='内部标记'):
        render_markdown_body(doc, '前段。 <!--内部备注')


def test_export_blocks_internal_markup_residue_in_titles_outline_and_tables():
    from bid_agent.infrastructure import docx_export

    sections = [{
        'section_key': 'technical', 'title': '技术方案', 'level': 1,
        'sort_order': 0, 'body_markdown': '正文内容',
    }]
    # Complete special-format comments in titles are removed, not leaked.
    content = build_bid_docx(
        project_name='项目',
        sections=[{
            **sections[0],
            'title': '技术方案<!--page:20 内部备注:123-->',
        }],
        template_id='full',
    )
    structure = inspect_docx_structure(content)
    assert structure['markdown_leak_count'] == 0
    doc = Document(io.BytesIO(content))
    assert any(paragraph.text == '技术方案' for paragraph in doc.paragraphs)

    bad_title = [{**sections[0], 'title': '技术方案<!--未闭合'}]
    with pytest.raises(ValueError, match='章节标题包含未清理的内部标记'):
        build_bid_docx(project_name='项目', sections=bad_title, template_id='full')
    with pytest.raises(ValueError, match='封面标题包含未清理的内部标记'):
        build_bid_docx(
            project_name='项目',
            cover={'title': '项目<!--未闭合', 'bidder_name': '某公司'},
            sections=sections,
            template_id='full',
        )
    with pytest.raises(ValueError, match='章节标题包含未清理的内部标记'):
        build_bid_docx(
            project_name='项目',
            outline_tree={'chapters': [{
                'title': '第1章<!--未闭合', 'body_markdown': '正文',
            }]},
            template_id='full',
        )
    with pytest.raises(ValueError, match='缺失材料标题包含未清理的内部标记'):
        build_bid_docx(
            project_name='项目',
            sections=sections,
            missing_materials=[{
                'requirement_title': '待补<!--未闭合',
                'requirement_category': 'technical',
                'is_mandatory': True,
                'response_status': 'mapped',
            }],
            template_id='full',
        )
    with pytest.raises(ValueError, match='表格单元格包含未清理的内部标记'):
        build_bid_docx(
            project_name='项目',
            sections=sections,
            matrix_rows=[{
                'requirement_title': '要求<!--未闭合',
                'requirement_category': 'technical',
                'section_title': '技术方案',
                'response_status': 'drafted',
            }],
            template_id='full',
        )

    # The final pre-save gate also catches residue introduced by any other path.
    leftover = Document()
    leftover.add_heading('标题 <!--残留', level=1)
    with pytest.raises(ValueError, match='导出前检测到未清理的内部标记'):
        docx_export._assert_no_internal_markup_residue(leftover)


def _rewrite_docx_zip(
    content: bytes,
    edits: dict[str, bytes | str] | None = None,
    additions: dict[str, bytes | str] | None = None,
) -> bytes:
    edits = edits or {}
    additions = additions or {}
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as source, zipfile.ZipFile(
        output, 'w', zipfile.ZIP_DEFLATED,
    ) as target:
        existing = {info.filename for info in source.infolist()}
        for info in source.infolist():
            target.writestr(info.filename, edits.get(info.filename, source.read(info.filename)))
        for name, data in additions.items():
            if name not in existing:
                target.writestr(name, data)
    return output.getvalue()


def test_dark_scan_blocks_embedded_objects_by_path_content_type_and_relationship():
    term = '嵌入对象测试有限公司'
    doc = Document()
    doc.add_paragraph('正文内容')
    stream = io.BytesIO()
    doc.save(stream)
    base = stream.getvalue()
    source = zipfile.ZipFile(io.BytesIO(base))
    content_types = source.read('[Content_Types].xml').decode('utf-8')
    rels = source.read('word/_rels/document.xml.rels').decode('utf-8')

    # 1) Embeddings directory only (orphan zip entry, no relationship).
    by_path = _rewrite_docx_zip(base, additions={
        'word/embeddings/oleObject1.bin': b'OLE object bytes',
    })
    with pytest.raises(ValueError, match='嵌入对象'):
        inspect_docx_structure(by_path, forbidden_terms=[term])

    # 2) Embedded OOXML content type on a non-embeddings path.
    by_content_type = _rewrite_docx_zip(
        base,
        edits={
            '[Content_Types].xml': content_types.replace(
                '</Types>',
                '<Override PartName="/word/media/object.dat" '
                'ContentType="application/vnd.openxmlformats-officedocument.oleObject"/>'
                '</Types>',
            ),
        },
        additions={'word/media/object.dat': b'OLE object bytes'},
    )
    with pytest.raises(ValueError, match='嵌入对象'):
        inspect_docx_structure(by_content_type, forbidden_terms=[term])

    # 3) Embedded OLE relationship type (external target, no local part).
    by_relationship = _rewrite_docx_zip(
        base,
        edits={
            'word/_rels/document.xml.rels': rels.replace(
                '</Relationships>',
                '<Relationship Id="rId99" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject" '
                'Target="https://example.com/ole" TargetMode="External"/>'
                '</Relationships>',
            ),
        },
    )
    with pytest.raises(ValueError, match='嵌入对象'):
        inspect_docx_structure(by_relationship, forbidden_terms=[term])


def test_dark_scan_covers_comment_author_and_revision_author_attributes():
    term = '批注作者测试有限公司'
    doc = Document()
    doc.add_paragraph('正文内容')
    stream = io.BytesIO()
    doc.save(stream)
    base = stream.getvalue()
    source = zipfile.ZipFile(io.BytesIO(base))
    content_types = source.read('[Content_Types].xml').decode('utf-8')
    rels = source.read('word/_rels/document.xml.rels').decode('utf-8')
    document_xml = source.read('word/document.xml').decode('utf-8')

    comments = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:comment w:id="0" w:author="{term}" w:initials="AB">'
        '<w:p><w:r><w:t>普通批注内容</w:t></w:r></w:p></w:comment></w:comments>'
    )
    revision = (
        f'<w:ins w:id="1" w:author="{term}" w:date="2026-01-01T00:00:00Z">'
        '<w:r><w:t>修订新增文字</w:t></w:r></w:ins>'
    )
    combined = _rewrite_docx_zip(
        base,
        edits={
            '[Content_Types].xml': content_types.replace(
                '</Types>',
                '<Override PartName="/word/comments.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
                '</Types>',
            ),
            'word/_rels/document.xml.rels': rels.replace(
                '</Relationships>',
                '<Relationship Id="rId98" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" '
                'Target="comments.xml"/></Relationships>',
            ),
            'word/document.xml': document_xml.replace(
                '</w:body>', revision + '</w:body>',
            ),
        },
        additions={'word/comments.xml': comments},
    )
    structure = inspect_docx_structure(combined, forbidden_terms=[term])
    assert structure['identity_leak_count'] == 2
    assert structure['identity_leaks'][term] == 2


def test_strict_markup_cleanup_blocks_multiline_comments_but_keeps_parser_recovery():
    from bid_agent.infrastructure.docx_markdown import (
        clean_internal_markup,
        clean_internal_markup_strict,
        find_internal_markup_residue,
        find_internal_markup_tokens,
        render_markdown_body,
    )
    from bid_agent.services import evidence_section

    multiline_comment = '<!-- table 内部批注\n:123-->'
    # Parser-side cleanup keeps its truncation recovery semantics for source text.
    assert find_internal_markup_residue('前段。 <!--page:20 后段必须保留。') == []
    # Strict cleanup (model output / formal export) removes the complete comment
    # as a whole instead of recovering a synthetic "内部批注" body.
    assert clean_internal_markup_strict(multiline_comment) == ''
    assert clean_internal_markup_strict(f'甲{multiline_comment}乙') == '甲乙'
    assert evidence_section._has_effective_content(multiline_comment) is False

    class MultilineCommentLLM:
        def think(self, messages, **kwargs):
            return multiline_comment

    with pytest.raises(ValueError, match='模型返回空内容或无效正文'):
        evidence_section.draft_section_with_llm(
            '技术方案', {'items': [], 'assets': []}, MultilineCommentLLM(),
        )

    # Unclosed markers are left for residue checks instead of salvaging prose.
    assert clean_internal_markup_strict('前段。 <!--page:20 后段必须保留。') == (
        '前段。 <!--page:20 后段必须保留。'
    )
    assert find_internal_markup_tokens(clean_internal_markup_strict(
        '前段。 <!--page:20 后段必须保留。'
    ))
    doc = Document()
    rendered = render_markdown_body(doc, f'{multiline_comment}后段')
    assert rendered >= 1
    assert '后段' in '\n'.join(p.text for p in doc.paragraphs)
    assert '内部批注' not in '\n'.join(p.text for p in doc.paragraphs)
    with pytest.raises(ValueError, match='内部标记'):
        render_markdown_body(Document(), '前段。 <!--page:20 后段必须保留。')

    content = build_bid_docx(
        project_name='项目',
        sections=[{
            'section_key': 'technical',
            'title': f'技术方案{multiline_comment}',
            'level': 1,
            'sort_order': 0,
            'body_markdown': f'正文{multiline_comment}内容',
        }],
        template_id='full',
    )
    doc = Document(io.BytesIO(content))
    combined = '\n'.join(p.text for p in doc.paragraphs)
    assert '内部批注' not in combined
    assert '技术方案' in combined
    assert '正文内容' in combined
    with pytest.raises(ValueError, match='章节标题包含未清理的内部标记'):
        build_bid_docx(
            project_name='项目',
            sections=[{
                'section_key': 'technical',
                'title': '技术方案<!--page:20 未闭合',
                'level': 1,
                'sort_order': 0,
                'body_markdown': '正文',
            }],
            template_id='full',
        )


def test_dark_scan_does_not_match_formatting_attributes_for_short_terms():
    from bid_agent.infrastructure import docx_export

    doc = Document()
    doc.add_paragraph('正文内容')
    stream = io.BytesIO()
    doc.save(stream)
    structure = inspect_docx_structure(
        stream.getvalue(), forbidden_terms=['1000', 'IT', 'AI'],
    )
    assert structure['identity_leak_count'] == 0
    assert structure['identity_leaks'] == {}

    content = build_bid_docx(
        project_name='正常暗标',
        sections=[],
        template_id='dark_technical',
        identity_terms=['1000', 'IT', 'AI'],
    )
    structure = inspect_docx_structure(
        content, forbidden_terms=['1000', 'IT', 'AI'],
    )
    assert structure['identity_leak_count'] == 0

    # Short terms still match real identity-semantic attributes such as object names.
    root = docx_export.ElementTree.fromstring(
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
        '<w:body><wp:docPr id="1" name="AI图片对象"/></w:body></w:document>'
    )
    assert docx_export._xml_root_identity_attribute_texts(root) == ['AI图片对象']


def test_dark_scan_covers_relationship_targets_and_orphan_xml_identity():
    term = '关系与孤立部件测试有限公司'
    doc = Document()
    doc.add_paragraph('正文内容')
    stream = io.BytesIO()
    doc.save(stream)
    base = stream.getvalue()
    source = zipfile.ZipFile(io.BytesIO(base))
    rels = source.read('word/_rels/document.xml.rels').decode('utf-8')

    with_hyperlink = _rewrite_docx_zip(
        base,
        edits={
            'word/_rels/document.xml.rels': rels.replace(
                '</Relationships>',
                '<Relationship Id="rId97" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
                f'Target="https://example.com/profile?company={term}" TargetMode="External"/>'
                '</Relationships>',
            ),
        },
    )
    structure = inspect_docx_structure(with_hyperlink, forbidden_terms=[term])
    assert structure['identity_leak_count'] >= 1
    assert structure['identity_leaks'][term] >= 1

    orphan_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:comment w:id="0" w:author="{term}">'
        '<w:p><w:r><w:t>孤立部件批注</w:t></w:r></w:p></w:comment></w:comments>'
    )
    with_orphan = _rewrite_docx_zip(
        base, additions={'word/orphan.xml': orphan_xml},
    )
    structure = inspect_docx_structure(with_orphan, forbidden_terms=[term])
    assert structure['identity_leak_count'] == 1
    assert structure['identity_leaks'][term] == 1


def test_dark_scan_covers_chart_series_names_and_string_caches():
    term = 'ExampleCompany'
    doc = Document()
    doc.add_paragraph('正文内容')
    stream = io.BytesIO()
    doc.save(stream)
    base = stream.getvalue()
    chart_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">'
        '<c:chart><c:plotArea><c:barChart><c:ser>'
        f'<c:tx><c:v>{term}</c:v></c:tx>'
        '<c:cat><c:strRef><c:f>Sheet1!$A$1:$A$2</c:f><c:strCache>'
        f'<c:ptCount val="2"/><c:pt idx="0"><c:v>{term} 类别</c:v></c:pt>'
        '</c:strCache></c:strRef></c:cat>'
        '<c:val><c:numRef><c:f>Sheet1!$B$1:$B$2</c:f><c:numCache>'
        '<c:ptCount val="1"/><c:pt idx="0"><c:v>1000</c:v></c:pt>'
        '</c:numCache></c:numRef></c:val>'
        '</c:ser></c:barChart></c:plotArea></c:chart></c:chartSpace>'
    )
    with_chart = _rewrite_docx_zip(
        base, additions={'word/charts/chart1.xml': chart_xml},
    )
    structure = inspect_docx_structure(with_chart, forbidden_terms=[term])
    assert structure['identity_leaks'].get(term, 0) == 2

    # Numeric chart caches are data, not chart labels: short numeric terms
    # must not false-positive on formatted values such as 1000.
    numeric_structure = inspect_docx_structure(with_chart, forbidden_terms=['1000'])
    assert numeric_structure['identity_leak_count'] == 0


def test_markdown_heading_numbering_is_normalized_for_word_auto_numbers():
    from bid_agent.infrastructure.docx_markdown import render_markdown_body

    content = build_bid_docx(
        project_name='编号规范化样例',
        sections=[{
            'section_key': 'technical',
            'title': '技术方案',
            'level': 1,
            'sort_order': 0,
            'body_markdown': (
                '## 一、项目理解\n\n正文一。\n\n'
                '### （一）需求分析\n\n正文二。\n\n'
                '#### 1.1 实施安排\n\n正文三。\n'
            ),
        }],
        template_id='full',
    )
    doc = Document(io.BytesIO(content))
    heading_texts = [p.text for p in doc.paragraphs if p.style.name.startswith('Heading')]
    assert '项目理解' in heading_texts
    assert '需求分析' in heading_texts
    assert '实施安排' in heading_texts
    assert all(
        not re.match(r'^(?:[一二三四五六七八九十]+、|[（(][一二三四五六七八九十]+[)）]|\d+\.\d+\s)', text)
        for text in heading_texts
    )
    # The renderer helper itself also strips a top-level manual prefix.
    doc2 = Document()
    render_markdown_body(doc2, '## （二）售后服务')
    assert doc2.paragraphs[-1].text == '售后服务'


def test_package_chapters_follow_volume_and_unknown_stays_pending():
    from bid_agent.infrastructure.export_templates import filter_sections, get_template
    from bid_agent.services.response_matrix import _suggest_section
    from bid_agent.services.score_coverage import build_aligned_outline

    items = [
        {'title': '★响应', 'category': category, 'field_key': f'clause:{group}:★:k'}
        for group, category in [('第1包', 'technical'), ('第2包', 'commercial'), ('unknown', 'technical')]
    ]
    sections = build_aligned_outline(project_name='测试', scoring_rows=[], clause_items=items)['sections']
    keys = {s['section_key']: s for s in sections}
    tech, business, unknown = [_suggest_section(i, sections, keys, {}) for i in items]
    assert unknown is None
    for name in ('technical', 'dark_technical', 'commercial', 'full'):
        volume = filter_sections(sections, get_template(name))
        assert (tech in volume) == (name != 'commercial')
        assert (business in volume) == (name in {'commercial', 'full'})


def test_round5_numbering_and_spaced_voltage():
    from bid_agent.infrastructure.docx_markdown import _clean_heading_title

    assert _clean_heading_title('3.3 V 电源') == '3.3 V 电源'
    assert _clean_heading_title('1.1 人员配备') == '人员配备'
    assert _clean_heading_title('1.2 项目理解') == '项目理解'


def test_round6_heading_units_and_deadline_bounds():
    from bid_agent.infrastructure.docx_markdown import _clean_heading_title

    assert _clean_heading_title('3.5 英寸 显示屏') == '3.5 英寸 显示屏'
    assert _clean_heading_title('2.5万套 交付计划') == '2.5万套 交付计划'
    assert _clean_heading_title('5.1 前交付') == '5.1 前交付'
    assert _clean_heading_title('5.1 后完成验收') == '5.1 后完成验收'
    assert _clean_heading_title('3.3 V 电源') == '3.3 V 电源'
    assert _clean_heading_title('1.1 人员配备') == '人员配备'
    assert _clean_heading_title('1.2 项目实施') == '项目实施'
    assert _clean_heading_title('1.1 系统架构') == '系统架构'


def test_round7_heading_units_boundary_preserves_values_and_strips_numbers():
    from bid_agent.infrastructure.docx_markdown import _clean_heading_title

    # Technical values with complete unit tokens keep their numbers.
    assert _clean_heading_title('2.4 GHz 无线通信') == '2.4 GHz 无线通信'
    assert _clean_heading_title('3.3 V 电源') == '3.3 V 电源'
    assert _clean_heading_title('1.5 MPa 设计压力') == '1.5 MPa 设计压力'
    assert _clean_heading_title('2.5 GPa 弹性模量') == '2.5 GPa 弹性模量'
    assert _clean_heading_title('3.0 m³/h 循环流量') == '3.0 m³/h 循环流量'
    assert _clean_heading_title('1.2 kN 荷载') == '1.2 kN 荷载'
    # Ordinary Chinese headings whose first character is also a unit (安/人/日)
    # still drop the chapter number.
    assert _clean_heading_title('1.1 安全管理') == '安全管理'
    assert _clean_heading_title('1.2 安装调试') == '安装调试'
    assert _clean_heading_title('1.3 人力资源') == '人力资源'
    assert _clean_heading_title('1.4 日常巡检') == '日常巡检'
    assert _clean_heading_title('1.2 项目实施') == '项目实施'
