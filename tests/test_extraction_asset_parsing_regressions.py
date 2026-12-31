"""Regressions for rule yes/no polarity, project category, weak clause triggers,
zero-attachment asset false greens, DOCX global dedup/OCR, and flat scoring tables.

All enterprise names, licences and personnel in fixtures are fictional presets
（预设虚构夹具，不代表任何真实公司或资质）.
"""
from __future__ import annotations

import asyncio
import io
import json

import pytest
from docx import Document

from bid_agent.analysis.clause_rules import (
    CLAUSE_RULES,
    extract_clause_candidates,
)
from bid_agent.analysis.rule_extractor import (
    _infer_project_category_and_period,
    _yes_no_from_text,
    extract_rule_project_profile,
)
from bid_agent.core.proof_materials import has_evidence_attachment
from bid_agent.infrastructure.database import _to_bool_int
from bid_agent.parsing import document_parser as dp
from bid_agent.parsing import image_analysis as ia
from bid_agent.services import document_parser as svc_parser
from bid_agent.services.scoring_table import scoring_items_from_blocks

from test_bid_analysis import _seed_asset, _seed_project


def _docx_bytes_from_lines(title: str, lines: list[str]) -> bytes:
    document = Document()
    document.add_heading(title, level=1)
    for line in lines:
        document.add_paragraph(line)
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


# ---------------------------------------------------------------------------
# 1. Yes/no polarity & project category
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    'text,expected_sme,expected_blind,expected_agent,expected_jv',
    [
        (
            '本项目不专门面向中小企业采购，所有供应商均可参加。\n'
            '本项目技术标不采用暗标评审方式。\n'
            '本项目不接受代理商投标。\n'
            '本项目不接受联合体投标。',
            '否', '否', '否', '否',
        ),
        (
            '本项目专门面向中小微企业采购。\n'
            '本项目技术标采用暗标评审，投标人不得在封面出现单位名称。\n'
            '非制造商投标的，代理商须提供制造商授权书，否则不得投标。\n'
            '本项目接受联合体投标。',
            '是', '是', '是', '是',
        ),
        (
            '供应商资质证照不得伪造，封面格式要求详见附件。',
            '未提及', '未提及', '未提及', '未提及',
        ),
    ],
)
def test_yes_no_fields_ignore_unrelated_negations(
    text, expected_sme, expected_blind, expected_agent, expected_jv,
):
    section = dp.BidDocumentSection(
        index=1, title='招标公告', level=1, content=text, markdown=text,
    )
    profile = extract_rule_project_profile([section])
    assert profile['是否专门面向中小微企业采购'] == expected_sme
    assert profile['是否为暗标'] == expected_blind
    assert profile['是否允许代理商投标'] == expected_agent
    assert profile['是否允许联合体投标'] == expected_jv


def test_yes_no_and_bool_int_preserve_false_and_unmentioned():
    assert _yes_no_from_text('本项目不接受联合体投标', ('联合体投标', '接受联合体')) == '否'
    assert _yes_no_from_text('招标公告没有这项说明', ('联合体投标', '接受联合体')) == '未提及'
    assert _to_bool_int('否') == 0
    assert _to_bool_int('不专门面向中小企业') == 0
    assert _to_bool_int('非专门面向中小企业') == 0
    assert _to_bool_int('不采用暗标评审') == 0
    assert _to_bool_int('是') == 1
    assert _to_bool_int('专门面向中小企业') == 1
    assert _to_bool_int('未提及') is None
    assert _to_bool_int('') is None


def test_project_category_prefers_procurement_object_over_after_sales_service():
    text = '采购一批医疗器械设备，投标人须提供完善的售后服务内容和售后服务要求，施工安装由厂家负责。'
    assert _infer_project_category_and_period(text).startswith('货物类')
    assert _infer_project_category_and_period('项目类别：工程类，包含电梯设备采购。').startswith('工程类')
    assert _infer_project_category_and_period('本项目为信息系统运维服务采购，提供7×24小时服务内容。').startswith('服务类')
    assert _infer_project_category_and_period('采购一批办公设备。') .startswith('货物类')


# ---------------------------------------------------------------------------
# 2. Weak clause trigger guards (positives and negatives)
# ---------------------------------------------------------------------------

def _hit_rule_ids(text: str) -> set[str]:
    from types import SimpleNamespace
    block = SimpleNamespace(
        id='b1', text=text, section_index=1, section_path=['测试章节'], page=1,
    )
    return {item['rule_id'] for item in extract_clause_candidates([block], [])}


def test_clause_rules_keep_count_and_filter_false_triggers():
    assert len(CLAUSE_RULES) == 22

    # Negative traps: mention trigger words without the substantive obligation.
    negatives = [
        '注：无标识项参数不视为实质性条款，允许偏离。',
        '附录说明：无标识项参数不作为废标依据，允许负偏离。',
        '页脚资料来源：信用中国网站（本段仅为网址图例）。',
        '名词解释：重大违法记录的定义见本章附表。',
        '供应商获取了招标文件后可在系统内下载图纸附件。',
    ]
    for text in negatives:
        assert _hit_rule_ids(text) == set(), text

    # Positive clauses must still be extracted.
    positives = [
        ('unmarked_params_fail', '无标识项参数不满足招标文件技术要求的，按无效投标处理。'),
        ('credit_china_restriction', '招标人将通过“信用中国”网站查询投标人信用记录，列入失信被执行人名单的拒绝其投标。'),
        ('no_major_violation_record', '投标人参加采购活动前三年内，在经营活动中无重大违法记录，须提供书面声明。'),
        ('independent_legal_financial', '投标人须依法获取了招标文件，且在法律上和财务上独立于招标人。'),
    ]
    for expected_id, text in positives:
        assert expected_id in _hit_rule_ids(text), (expected_id, text, _hit_rule_ids(text))


# ---------------------------------------------------------------------------
# 3. Zero-attachment assets must never produce false green coverage
# ---------------------------------------------------------------------------

def test_zero_attachment_asset_is_not_green_anywhere(client):
    project_id, bid_id = _seed_project(client)
    asset = _seed_asset(
        client, project_id,
        category='qualification', title='营业执照（仅元数据预设条目）',
        tags=['营业执照', '法人'], with_file=False,
    )
    # Asset itself is still a valid master-data record (usable stays True by design),
    # but it has no attachment version.
    assert asset['usable'] is True
    assert not has_evidence_attachment(asset)

    # 1) Risk checklist must not show matched and must surface missing attachment.
    risk = client.get(f'/v1/bid-versions/{bid_id}/risk-checklist').json()
    license_row = next(row for row in risk['items'] if row['title'] == '营业执照')
    assert license_row['status'] == 'missing'
    assert license_row['matched_assets'] == []
    assert license_row['metadata_only_assets']
    assert any('未上传附件' in item for item in license_row['missing_materials'])

    # 2) Material gaps include the missing attachment item.
    gaps = client.get(f'/v1/bid-versions/{bid_id}/material-gaps').json()
    assert any('营业执照' in (gap.get('title') or '') or '营业执照' in (gap.get('detail') or '') for gap in gaps['gaps']), gaps['gaps'][:3]

    # 3) Matrix rebuild records missing proof material instead of proof_materials matched=True.
    matrix = client.post(f'/v1/bid-versions/{bid_id}/response-matrix/rebuild')
    assert matrix.status_code == 200, matrix.text
    rows = client.get(f'/v1/bid-versions/{bid_id}/response-matrix').json()['rows']
    license_matrix = next(row for row in rows if row.get('requirement_title') == '营业执照' or '营业执照' in json.dumps(row, ensure_ascii=False))
    proofs = license_matrix.get('proof_materials') or []
    if isinstance(proofs, str):
        proofs = json.loads(proofs)
    assert all(not p.get('matched') for p in proofs)

    # 4) Uploading a real attachment flips the checklist row to matched.
    _seed_asset_upload_existing(client, asset['id'], '营业执照副本扫描件（预设虚构材料）')
    risk_after = client.get(f'/v1/bid-versions/{bid_id}/risk-checklist').json()
    row_after = next(row for row in risk_after['items'] if row['title'] == '营业执照')
    assert row_after['status'] == 'matched', row_after
    assert row_after['matched_assets']


def _seed_asset_upload_existing(client, asset_id: str, text: str):
    data = _docx_bytes_from_lines('资产证明', [text])
    resp = client.post(
        f'/v1/enterprise-assets/{asset_id}/versions',
        files={'file': ('proof.docx', data, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 4. DOCX repeated lines, OCR on long docs, image_ref/id, and OCR quality score
# ---------------------------------------------------------------------------

def test_docx_repeated_clauses_across_chapters_are_all_preserved(tmp_path):
    repeated = [f'★技术参数第{i}项：设备连续运行时间不低于720小时。' for i in range(30)]
    doc = Document()
    doc.add_heading('第一章 技术要求', level=1)
    for line in repeated:
        doc.add_paragraph(line)
    doc.add_heading('第二章 采购需求', level=1)
    for line in repeated:
        doc.add_paragraph(line)
    path = tmp_path / 'two_chapters.docx'
    doc.save(str(path))

    text = dp._parse_docx_with_docx2python(str(path), include_image_ocr=False)
    for i in range(30):
        assert text.count(f'★技术参数第{i}项：设备连续运行时间不低于720小时。') == 2, i


def test_docx_long_document_still_runs_image_ocr_when_requested(tmp_path, monkeypatch):
    filler = '本章节为预设测试正文，用于构造超过一千五百字符的长文档以验证图片OCR分支不被提前返回跳过。' * 45
    path = tmp_path / 'long_with_image.docx'
    doc = Document()
    doc.add_heading('第一章 长正文', level=1)
    doc.add_paragraph(filler)
    doc.save(str(path))
    assert len(filler) > 1500

    called = []

    def fake_ocr(_path):
        called.append(str(_path))
        return '### 图片 1\n\n预设识别出的技术参数：电压220V。'

    monkeypatch.setattr(dp, '_extract_docx_images_ocr_fast', fake_ocr)
    result = dp._parse_docx_with_docx2python(str(path), include_image_ocr=True)
    assert called == [str(path)]
    assert '预设识别出的技术参数：电压220V' in result


def test_parse_version_uses_section_metadata_ocr_chars(tmp_path, monkeypatch):
    big_md = '## 第一章 技术规格\n' + ('设备支持双电源冗余与远程监控管理，满足机房连续运行要求。' * 80)
    section = dp.BidDocumentSection(
        index=1, title='第一章 技术规格', level=1,
        content=big_md, markdown=big_md,
        metadata={'images': [{'image_id': 'img_a', 'ocr_text': '预设OCR参数 ' * 30}]},
    )
    extra_md = '## 第二章 商务要求\n' + ('交货期与售后服务承诺均满足招标文件要求。' * 30)
    extra = dp.BidDocumentSection(
        index=2, title='第二章 商务要求', level=1, content=extra_md, markdown=extra_md,
    )

    class _Opts:
        parse_method = 'docx2python'
        def model_dump(self):
            return {'parse_method': 'docx2python', 'include_image_ocr': False}

    monkeypatch.setattr(svc_parser, 'inspect_document_profile', lambda _p: {
        'recommended_parse_method': 'docx2python', 'image_count': 1,
    })
    monkeypatch.setattr(svc_parser, 'resolve_parse_method', lambda _p, m: (m, {}))
    monkeypatch.setattr(svc_parser, 'parse_bid_document', lambda **_kw: [section, extra])

    import hashlib
    payload = b'preset-binary'
    file_path = tmp_path / 'src.docx'
    file_path.write_bytes(payload)
    version = {'id': 'ver-1', 'sha256': hashlib.sha256(payload).hexdigest()}
    parsed = svc_parser.parse_version(version, file_path, _Opts())  # type: ignore[arg-type]
    assert parsed.quality['score'] == 100
    assert not any('OCR 文字量较少' in w for w in parsed.quality.get('warnings', []))

    # With zero recognized OCR characters the 15-point image penalty applies again.
    section.metadata = {'images': [{'image_id': 'img_a', 'ocr_text': ''}]}
    parsed_no_ocr = svc_parser.parse_version(version, file_path, _Opts())  # type: ignore[arg-type]
    assert parsed_no_ocr.quality['score'] == 85


def test_image_analysis_ids_and_refs_survive_tempdir_cleanup(tmp_path, monkeypatch):
    # 1x1 PNG bytes (minimal valid PNG header + IDAT) via PIL
    from PIL import Image
    img = Image.new('RGB', (8, 8), color=(255, 255, 255))
    doc = Document()
    doc.add_heading('图片测试', level=1)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    doc.add_picture(buf)
    path = tmp_path / 'with_img.docx'
    doc.save(str(path))

    monkeypatch.setattr(ia, '_ocr_image', lambda _p: '预设OCR文字')

    class _LLM:
        async def athink(self, *_args, **_kwargs):
            return '预设备注'

    items = asyncio.run(ia.analyze_document_images(str(path), _LLM(), context='预设上下文'))
    assert len(items) == 1
    item = items[0]
    assert item.image_id.startswith('img_') and len(item.image_id) == 16
    assert item.image_ref == item.file_name
    assert '/tmp/' not in item.image_ref and 'Temp' not in item.image_ref
    assert item.image_data_url.startswith('data:image/')


# ---------------------------------------------------------------------------
# 5. Flat scoring table fallbacks
# ---------------------------------------------------------------------------

def test_flat_scoring_with_inline_header_and_sequence():
    flat = '\n'.join([
        '第三章 评标办法',
        '序号 评审因素 分值 评分标准',
        '1',
        '技术方案',
        '20',
        '方案完整可行得20分，基本可行得10分，未提供不得分。',
        '2',
        '售后服务方案',
        '15分',
        '响应及时、服务网点完善得15分。',
        '注：以上分值合计35分。',
    ])
    items = scoring_items_from_blocks([
        {'id': 'flat-inline', 'type': 'section', 'text': flat, 'page': None, 'section_path': ['评标办法']},
    ])
    assert [(i['title'], i['max_score']) for i in items] == [
        ('技术方案', 20.0), ('售后服务方案', 15.0),
    ]
    assert '方案完整可行' in items[0]['criteria_raw']
    assert '响应及时' in items[1]['criteria_raw']


def test_flat_scoring_inline_header_without_sequence_and_paren_score():
    flat = '\n'.join([
        '评审因素 分值 评分标准',
        '价格评审',
        '10分',
        '满足招标要求且报价最低者为评标基准价得10分。',
        '实施团队（8分）',
        '团队人员配置合理、经验丰富得8分。',
    ])
    items = scoring_items_from_blocks([
        {'id': 'flat-no-seq', 'type': 'section', 'text': flat, 'page': None, 'section_path': ['第六部分']},
    ])
    assert [(i['title'], i['max_score']) for i in items] == [
        ('价格评审', 10.0), ('实施团队', 8.0),
    ]


def test_inline_pipe_table_inside_section_block_is_parsed():
    block = {
        'id': 'inline-pipe', 'type': 'section',
        'text': '\n'.join([
            '评标办法前附表（由正文段落带出的表格）',
            '评审因素 | 分值 | 评分标准',
            '实施方案 | 12 | 方案详实可行得12分，一般得6分。',
            '培训计划 | 8 | 培训计划完整得8分。',
        ]),
        'page': None, 'section_path': ['评标办法'],
    }
    items = scoring_items_from_blocks([block])
    assert [(i['title'], i['max_score']) for i in items] == [
        ('实施方案', 12), ('培训计划', 8),
    ]
