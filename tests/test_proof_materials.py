"""P1-3 shared proof-material identity, combination and grade rules."""
from bid_agent.core.proof_materials import (
    asset_matches_material,
    required_materials_for_text,
)


def _labels(text: str) -> list[str]:
    return [spec['label'] for spec in required_materials_for_text(text)]


def _asset(title: str, *, metadata: dict | None = None, issuer: str = '') -> dict:
    return {
        'title': title,
        'category': 'certificate',
        'issuer': issuer,
        'metadata_json': metadata or {},
        'text': title,
    }


def test_iso_certificates_are_distinct_and_require_all_when_linked_with_he():
    specs = required_materials_for_text('须同时提供 ISO9001 和 ISO14001 认证证书')
    assert len(specs) == 2
    assert {spec['key'] for spec in specs} == {'iso9001', 'iso14001'}
    iso9001_only = _asset('ISO9001 质量管理体系认证证书')
    assert [asset_matches_material(iso9001_only, spec) for spec in specs] == [True, False]
    # Whitespace / suffix variation still matches the same standard only.
    variant = _asset('ISO 14001:2015 环境管理体系认证证书')
    assert [asset_matches_material(variant, spec) for spec in specs] == [False, True]
    merged = _asset('ISO9001 与 ISO14001 双体系认证证书')
    assert [asset_matches_material(merged, spec) for spec in specs] == [True, True]
    # Boundary: ISO90012 is not ISO9001.
    assert asset_matches_material(_asset('ISO90012 证书'), specs[0]) is False


def test_three_system_certification_requires_each_standard_separately():
    specs = required_materials_for_text('须具备 ISO 三体系认证')
    assert {spec['key'] for spec in specs} == {'iso9001', 'iso14001', 'iso45001'}
    assert all(spec['combination'] == 'all_of' for spec in specs)


def test_or_connector_builds_any_of_group():
    specs = required_materials_for_text('提供 ISO9001 或 ISO14001 认证证书')
    assert len(specs) == 1
    spec = specs[0]
    assert spec['combination'] == 'any_of'
    assert {option['key'] for option in spec['options']} == {'iso9001', 'iso14001'}
    assert asset_matches_material(_asset('ISO14001 环境管理体系认证证书'), spec) is True
    assert asset_matches_material(_asset('安全生产许可证'), spec) is False

    generic = required_materials_for_text('提供有效的体系认证证书')
    assert len(generic) == 1
    assert generic[0]['combination'] == 'any_of'
    assert {option['key'] for option in generic[0]['options']} == {
        'iso9001', 'iso14001', 'iso45001',
    }


def test_itss_safety_license_and_business_license_never_merge():
    labels = _labels('须提供 ITSS、安全生产许可证和经营许可证')
    assert 'ITSS 信息技术服务标准资质' in labels
    assert '安全生产许可证' in labels
    assert '经营许可证' in labels
    assert len(labels) == 3
    itss = _asset('ITSS 信息技术服务标准符合性评估证书')
    safety = _asset('安全生产许可证（2026）')
    business = _asset('经营许可证')
    assert asset_matches_material(itss, required_materials_for_text('须具备 ITSS 资质')[0]) is True
    assert asset_matches_material(itss, required_materials_for_text('须具备安全生产许可证')[0]) is False
    assert asset_matches_material(safety, required_materials_for_text('须具备安全生产许可证')[0]) is True
    assert asset_matches_material(business, required_materials_for_text('须具备经营许可证')[0]) is True


def test_legal_rep_authorization_does_not_demand_manufacturer_authorization():
    assert _labels('提供法定代表人授权书') == ['法定代表人授权书']
    assert _labels('须提供厂家授权书') == ['原厂授权书']
    labels = _labels('提供法定代表人授权书和原厂授权书')
    assert labels == ['法定代表人授权书', '原厂授权书']


def test_grade_conflicts_block_matching():
    spec = required_materials_for_text('须具备二级资质证书')[0]
    assert spec['required_grades'] == ['二级']
    assert asset_matches_material(_asset('一级资质证书'), spec) is False
    assert asset_matches_material(_asset('二级资质证书'), spec) is True
    # Asset without any grade token stays unknown, not a hard conflict.
    assert asset_matches_material(_asset('电子与智能化工程专业承包资质证书'), spec) is True


def test_template_assets_never_satisfy_material_demand():
    spec = required_materials_for_text('须提供功能截图证明')[0]
    template = {**_asset('功能截图证明 模板'), 'category': 'template'}
    template['metadata_json'] = {'template': True}
    assert asset_matches_material(template, spec) is False
    assert asset_matches_material(_asset('系统功能截图证明'), spec) is True