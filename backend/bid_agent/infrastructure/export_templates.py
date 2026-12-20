"""Built-in DOCX export templates for bid packages (B14 draft)."""
from __future__ import annotations

from typing import Any

TEMPLATE_VERSION = 'export-template-v2'

TEMPLATES: dict[str, dict[str, Any]] = {
    'full': {
        'id': 'full',
        'label': '完整投标文件',
        'description': '封面、目录、全部章节、响应矩阵摘要与缺失材料附录。',
        'include_toc': True,
        'include_page_numbers': True,
        'include_matrix_appendix': True,
        'include_missing_appendix': True,
        'include_deviation_tables': True,
        'include_scoring_index': True,
        'section_keys': None,  # all
        'matrix_categories': None,
        'deviation_categories': (
            'qualification', 'commercial', 'pricing', 'technical', 'rejection',
        ),
        'scoring_index_scoped': False,
        'dark_bid': False,
    },
    'technical': {
        'id': 'technical',
        'label': '技术标',
        'description': '封面、目录、技术与评分相关章节；适合技术标分册。',
        'include_toc': True,
        'include_page_numbers': True,
        'include_matrix_appendix': True,
        'include_missing_appendix': True,
        'include_deviation_tables': True,
        'include_scoring_index': True,
        'section_keys': {'cover', 'technical', 'other'},
        'section_key_prefixes': ('score_',),
        'matrix_categories': {'technical', 'scoring'},
        'deviation_categories': ('technical',),
        'scoring_index_scoped': True,
        'dark_bid': False,
    },
    'commercial': {
        'id': 'commercial',
        'label': '商务标',
        'description': '封面、目录、资格／商务／报价章节。',
        'include_toc': True,
        'include_page_numbers': True,
        'include_matrix_appendix': True,
        'include_missing_appendix': True,
        'include_deviation_tables': True,
        'include_scoring_index': True,
        'section_keys': {'cover', 'qualification', 'commercial', 'pricing', 'other'},
        'section_key_prefixes': ('score_',),
        'matrix_categories': {'qualification', 'commercial', 'pricing', 'rejection', 'scoring'},
        'deviation_categories': ('qualification', 'commercial', 'pricing', 'rejection'),
        'scoring_index_scoped': True,
        'dark_bid': False,
    },
    'dark_technical': {
        'id': 'dark_technical',
        'label': '暗标技术标',
        'description': '技术标分册；封面隐藏投标人名称，避免暗标标识泄露。',
        'include_toc': True,
        'include_page_numbers': True,
        'include_matrix_appendix': False,
        'include_missing_appendix': True,
        'include_deviation_tables': False,
        'include_scoring_index': False,
        'section_keys': {'cover', 'technical', 'other'},
        'section_key_prefixes': ('score_',),
        'matrix_categories': {'technical', 'scoring'},
        'deviation_categories': (),
        'scoring_index_scoped': True,
        'dark_bid': True,
    },
}


def list_templates() -> list[dict]:
    builtin = [
        {
            'id': item['id'],
            'label': item['label'],
            'description': item['description'],
            'template_version': TEMPLATE_VERSION,
            'dark_bid': bool(item.get('dark_bid')),
            'custom': False,
        }
        for item in TEMPLATES.values()
    ]
    from bid_agent.services.custom_templates import list_custom
    return builtin + list_custom()


def get_template(template_id: str | None) -> dict[str, Any]:
    key = (template_id or 'full').strip() or 'full'
    if key in TEMPLATES:
        return {**TEMPLATES[key], 'template_version': TEMPLATE_VERSION}
    from bid_agent.services.custom_templates import get_custom
    custom = get_custom(key)
    if custom:
        return custom
    raise ValueError(f'未知导出模板：{key}；可选：{", ".join(TEMPLATES)} 或已上传的自定义模板')


def filter_sections(sections: list[dict], template: dict[str, Any]) -> list[dict]:
    """Filter sections by template scope, attaching scoring children to parents.

    ``score_*`` children do not encode their parent chapter in the key, so they
    follow the most recent top-level chapter (sections arrive in sort order).
    This keeps commercial scoring sections out of the technical volume and vice
    versa.
    """
    allowed = template.get('section_keys')
    prefixes = tuple(template.get('section_key_prefixes') or ())
    if allowed is None:
        return list(sections)
    result = []
    current_parent = ''
    for section in sorted(
        sections,
        key=lambda item: int(item.get('sort_order') or 0),
    ):
        key = str(section.get('section_key') or '')
        level = int(section.get('level') or 1)
        if level == 1 and key:
            current_parent = key
        if key in allowed:
            result.append(section)
        elif level == 2 and current_parent in allowed and key.startswith(f'{current_parent}_clauses_'):
            result.append(section)
        elif any(key.startswith(prefix) for prefix in prefixes) and current_parent in allowed:
            result.append(section)
    return result
