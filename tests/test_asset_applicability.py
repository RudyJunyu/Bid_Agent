"""P1-1 enterprise assets must not cross package / product model / authorizer."""
from bid_agent.core.asset_applicability import asset_applicability, asset_scope_info
from bid_agent.core.package_scope import requirement_scope
from bid_agent.core.proof_materials import required_materials_for_text
from bid_agent.services import enterprise_assets, evidence_section, response_matrix


def _asset(asset_id: str, title: str, **extra) -> dict:
    return {
        'id': asset_id,
        'title': title,
        'category': 'qualification',
        'status': 'active',
        'validity_status': 'valid',
        'usable': True,
        'issuer': extra.pop('issuer', ''),
        'metadata_json': extra.pop('metadata_json', {}),
        **extra,
    }


def _package_clause_requirement(package: str = '第1包') -> dict:
    return {
        'id': 'req_auth',
        'category': 'commercial',
        'field_key': f'clause:{package}:★:auth',
        'title': '★须提供厂家授权书',
        'normalized_value': '须提供厂家授权书并加盖公章',
        'raw_text': f'{package}须提供厂家授权书',
        'source_refs': [{'package': package, 'marker': '★'}],
    }


def test_asset_scope_info_reads_metadata_first_then_title():
    from_metadata = _asset(
        'a1', '厂家授权书', metadata_json={'applicable_packages': ['第2包', '第3包']},
    )
    info = asset_scope_info(from_metadata)
    assert info['scope'] == 'multi'
    assert info['packages'] == ['第2包', '第3包']
    assert info['source'] == 'metadata'

    from_title = asset_scope_info(_asset('a2', '第2包厂家授权书'))
    assert from_title['scope'] == 'single'
    assert from_title['packages'] == ['第2包']

    general = asset_scope_info(_asset('a3', '通用技术方案'))
    assert general['scope'] == 'general'
    unknown = asset_scope_info(_asset('a4', '厂家授权书'))
    assert unknown['scope'] == 'unknown'


def test_cross_package_authorization_is_rejected():
    scope = requirement_scope(_package_clause_requirement('第1包'))
    second_package = _asset(
        'a2', '第2包厂家授权书', issuer='甲厂',
        metadata_json={'package_scope': '第2包', 'authorizer': '甲厂'},
    )
    first_package = _asset(
        'a1', '第1包厂家授权书', issuer='甲厂',
        metadata_json={'package_scope': '第1包', 'authorizer': '甲厂'},
    )
    verdict = asset_applicability(
        second_package, requirement_text='须提供厂家授权书', scope_info=scope,
    )
    assert verdict['applicable'] is False
    assert verdict['reason'] == 'package_scope_mismatch'
    assert asset_applicability(
        first_package, requirement_text='须提供厂家授权书', scope_info=scope,
    )['applicable'] is True
    # Assets without any declared package remain usable (unknown is not a conflict).
    untagged = _asset('a3', '厂家授权书（甲厂）', issuer='甲厂')
    assert asset_applicability(
        untagged, requirement_text='须提供厂家授权书', scope_info=scope,
    )['applicable'] is True


def test_cross_model_and_authorizer_are_rejected():
    model_verdict = asset_applicability(
        _asset('m_b', 'B200 设备检测报告', metadata_json={'model': 'B200'}),
        requirement_text='投标产品型号为 A100 的须提供检测报告',
    )
    assert model_verdict['applicable'] is False
    assert model_verdict['reason'] == 'product_model_mismatch'
    assert asset_applicability(
        _asset('m_a', 'A100 设备检测报告', metadata_json={'model': 'A100'}),
        requirement_text='投标产品型号为 A100 的须提供检测报告',
    )['applicable'] is True

    subject_verdict = asset_applicability(
        _asset('s1', '原厂授权书（乙厂）', issuer='乙厂', metadata_json={'authorizer': '乙厂'}),
        requirement_text='须提供华为技术有限公司授权书',
    )
    assert subject_verdict['applicable'] is False
    assert subject_verdict['reason'] == 'authorization_subject_mismatch'
    huawei = _asset('s2', '华为技术有限公司授权书', issuer='华为技术有限公司')
    assert asset_applicability(
        huawei, requirement_text='须提供华为技术有限公司授权书',
    )['applicable'] is True
    # Generic requirement ("原厂授权书" without naming a manufacturer) accepts any original letter.
    assert asset_applicability(
        huawei, requirement_text='须提供原厂授权书',
    )['applicable'] is True


def test_asset_matching_and_response_matrix_filter_cross_package_asset():
    requirement = _package_clause_requirement('第1包')
    third_package = _asset('a2', '第2包厂家授权书', issuer='甲厂')
    first_package = _asset('a1', '第1包厂家授权书', issuer='甲厂')

    only_wrong = enterprise_assets.match_assets_for_requirement(requirement, [third_package])
    assert only_wrong == []

    matched = enterprise_assets.match_assets_for_requirement(
        requirement, [third_package, first_package],
    )
    assert [item['id'] for item in matched] == ['a1']

    # Reviewer counterexample: 第2包授权书 must not satisfy 第1包的要求.
    wrong_pkg = response_matrix._compute_response_fields(
        requirement, None, usable_assets=[third_package], expired_assets=[],
    )
    assert '第2包厂家授权书' not in wrong_pkg['response_summary']
    assert wrong_pkg['proof_materials'] == [{'label': '原厂授权书', 'matched': False}]
    assert any('待补证明材料：原厂授权书' in item for item in wrong_pkg['missing_materials'])

    right_pkg = response_matrix._compute_response_fields(
        requirement, None, usable_assets=[third_package, first_package], expired_assets=[],
    )
    assert '第1包厂家授权书' in right_pkg['response_summary']
    assert '第2包厂家授权书' not in right_pkg['response_summary']
    assert right_pkg['proof_materials'] == [{'label': '原厂授权书', 'matched': True}]
    assert not any('待补证明材料' in item for item in right_pkg['missing_materials'])


def test_evidence_section_material_support_respects_package_scope():
    text = '须提供厂家授权书'
    specs = required_materials_for_text(text)
    third_package = _asset('a2', '第2包厂家授权书', issuer='甲厂')
    first_package = _asset('a1', '第1包厂家授权书', issuer='甲厂')
    scope = requirement_scope(_package_clause_requirement('第1包'))

    supported = evidence_section._assets_supporting_text(
        text, specs, [third_package, first_package], scope_info=scope,
    )
    assert [item['id'] for item in supported] == ['a1']
    assert supported[0]['matched_material'] == '原厂授权书'

def test_package_filters_before_section_appendix_and_model_input(monkeypatch):
    from bid_agent.services import evidence_section as service

    section = {'id': 's', 'title': '第1包商务响应'}
    row = {
        'section_id': 's', 'section_link_source': 'manual', 'requirement_item_id': 'r',
        'requirement_field_key': 'clause:第1包:★:auth', 'requirement_title': '★须提供厂家授权书',
        'requirement_category': 'commercial', 'requirement_source_refs': [{'package': '第1包', 'marker': '★'}],
        'requirement_raw_text': '须提供厂家授权书', 'requirement_value': '须提供厂家授权书',
        'response_status': 'mapped',
    }
    monkeypatch.setattr(service.responses, 'list_for_section', lambda *a, **kw: [row])
    monkeypatch.setattr(service.assets, 'list_for_project', lambda *a, **kw: [_asset('a', '第2包厂家授权书')])
    for title in ('第1包商务响应', '商务响应'):
        section['title'] = title
        data = service.collect_evidence('p', None, bid={'id': 'b', 'sections': [section]}, section=section)
        assert data['items'] and not data['assets']
        assert '第2包' not in service.compose_section_body(title, data)


def test_contract_terms_do_not_trigger_false_performance_proof_missing():
    contract_terms = [
        '★是否收取履约保证金是签订合同后10个工作日内供应商须按海关要求的格式交付',
        '采购人或采购机构追加采购数量的权利',
        '履约保证金',
        '付款办法：合同签订后支付合同金额的30%',
        '甲方、乙方合同权利与义务',
        '★自合同签订12个月内完成项目主要建设',
    ]
    for index, title in enumerate(contract_terms):
        item = {'id': f'c{index}', 'category': 'commercial', 'title': title, 'raw_text': title}
        result = response_matrix._compute_response_fields(
            item, None, usable_assets=[], expired_assets=[],
        )
        assert not any(
            '业绩／合同证明' in material for material in result['missing_materials']
        ), (title, result['missing_materials'])

    explicit = {
        'id': 'perf', 'category': 'commercial', 'title': '须提供类似项目业绩合同扫描件',
        'raw_text': '提供类似项目业绩合同扫描件并加盖公章',
    }
    result = response_matrix._compute_response_fields(
        explicit, None, usable_assets=[], expired_assets=[],
    )
    assert any('业绩／合同证明' in material for material in result['missing_materials'])
    assert response_matrix._infer_missing(
        explicit, status='mapped', has_body=False, has_matches=True,
    ) == ['章节正文待补充']


def test_material_coverage_needs_each_package():
    from bid_agent.services.response_matrix import _compute_response_fields

    item = {'title': '第1、2包须提供厂家授权书', 'category': 'scoring'}
    assets = [_asset('a', '第1包厂家授权书'), _asset('b', '第2包厂家授权书')]
    for count in (1, 2):
        result = _compute_response_fields(item, {'body_markdown': '本项目已提供厂家授权书。'},
                                          usable_assets=assets[:count], expired_assets=[])
        assert result['proof_materials'][0]['matched'] is (count == 2)
