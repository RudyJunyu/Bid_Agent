"""Rule-based structured field extraction and evidence chunking for asset attachments."""
from __future__ import annotations

import re
from datetime import date

FIELD_DEFS: tuple[tuple[str, str, re.Pattern], ...] = (
    ('certificate_no', '证书编号', re.compile(r'(?:证书编号|许可证编号|证书号|注册号)\s*[:：]\s*(.+)')),
    ('issuer', '颁发机构', re.compile(r'(?:颁发机构|发证机关|发证机构|认证机构|颁发单位)\s*[:：]\s*(.+)')),
    ('issued_on', '发证日期', re.compile(r'(?:发证日期|颁发日期|签发日期|首次发证日期)\s*[:：]\s*(.+)')),
    ('expires_on', '有效期至', re.compile(r'(?:有效期至|有效期截止日期|有效期限至|到期日期|截止日期)\s*[:：]\s*(.+)')),
    ('holder', '持证主体', re.compile(r'(?:持证单位|持证主体|单位名称|公司名称|组织名称|受证单位)\s*[:：]\s*(.+)')),
    ('person_name', '人员姓名', re.compile(r'(?:姓名|持证人姓名|项目经理)\s*[:：]\s*(.+)')),
    ('contract_amount', '合同金额', re.compile(r'(?:合同金额|合同总价|合同价款|中标金额)\s*[:：]\s*(.+)')),
    ('counterparty', '合同相对方', re.compile(r'(?:合同相对方|采购人|发包人|甲方|合作单位|业主单位)\s*[:：]\s*(.+)')),
    ('performance_period', '合同/服务期限', re.compile(r'(?:服务期限|合同期限|履约期限|项目周期|合同工期)\s*[:：]\s*(.+)')),
)
DATE_FIELDS = {'issued_on', 'expires_on'}
_PAGE_MARKER = re.compile(r'<!--\s*page:(\d+)\s*-->', re.IGNORECASE)
_UNKNOWN_PAGE_MARKER = re.compile(r'<!--\s*page:unknown\s*-->', re.IGNORECASE)
_LINE_PREFIX = re.compile(r'^\s*(?:[-*+]\s+|\d+[.、)]\s*)?')
_BOLD = re.compile(r'\*\*(.+?)\*\*')
_NEXT_LABEL = re.compile(r'\s+(?=[\u4e00-\u9fffA-Za-z]{2,10}\s*[:：])')


def _clean_value(raw: str) -> str:
    value = _LINE_PREFIX.sub('', str(raw or '')).strip()
    value = value.replace('|', ' ').strip()
    value = _BOLD.sub(r'\1', value)
    value = _NEXT_LABEL.split(value, maxsplit=1)[0]
    value = re.split(r'[；;]', value, maxsplit=1)[0]
    value = value.strip(' \t。，,、:：')
    return value[:160].strip()


def normalize_date(raw: str) -> str | None:
    match = re.search(r'(\d{4})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})\s*日?', str(raw or ''))
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat()
    except ValueError:
        return None


def extract_asset_fields(parsed: dict | object) -> list[dict]:
    """Extract labelled certificate/performance fields with the exact source line attached."""
    if isinstance(parsed, dict):
        blocks = parsed.get('blocks') or []
    else:
        blocks = getattr(parsed, 'blocks', []) or []
    fields: list[dict] = []
    seen: set[str] = set()
    for raw_block in blocks:
        block = raw_block if isinstance(raw_block, dict) else raw_block.model_dump(mode='json')
        text = str(block.get('text') or '')
        current_page = block.get('page')
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if _UNKNOWN_PAGE_MARKER.fullmatch(line):
                current_page = None
                continue
            marker = _PAGE_MARKER.fullmatch(line)
            if marker:
                current_page = int(marker.group(1))
                continue
            # Support simple markdown table rows: | 证书编号 | CN-001 |
            table_cells = None
            if line.startswith('|') and line.endswith('|'):
                cells = [cell.strip() for cell in line.strip('|').split('|')]
                if len(cells) >= 2 and not all(set(cell) <= {'-', ':'} for cell in cells):
                    table_cells = cells
            for field_key, label, pattern in FIELD_DEFS:
                if field_key in seen:
                    continue
                value = ''
                match_text = line
                if table_cells:
                    label_only = pattern.pattern.split(r'\s*[:：]', 1)[0]
                    for index, cell in enumerate(table_cells[:-1]):
                        if re.fullmatch(label_only, cell.strip()):
                            value = _clean_value(table_cells[index + 1])
                            match_text = f'{cell.strip()}：{table_cells[index + 1].strip()}'
                            break
                if not value:
                    match = pattern.search(line)
                    if not match:
                        continue
                    value = _clean_value(match.group(1))
                if field_key in DATE_FIELDS:
                    value = normalize_date(value) or value
                if not value:
                    continue
                fields.append({
                    'field_key': field_key,
                    'label': label,
                    'value': value,
                    'source_refs': [{
                        'quote': match_text[:500],
                        'page': current_page,
                        'section_path': block.get('section_path') or [],
                        'block_id': block.get('id'),
                    }],
                })
                seen.add(field_key)
                break
    return fields


def _split_block_with_pages(text: str, default_page, limit: int = 800) -> list[tuple[str, object]]:
    """Split a parsed block on page markers so each chunk keeps a real physical page."""
    parts: list[tuple[str, object]] = []
    current = ''
    part_page = default_page
    current_page = default_page
    for raw_line in str(text or '').splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _UNKNOWN_PAGE_MARKER.fullmatch(line):
            if current:
                parts.append((current, part_page))
                current = ''
            current_page = None
            continue
        marker = _PAGE_MARKER.fullmatch(line)
        if marker:
            if current:
                parts.append((current, part_page))
                current = ''
            current_page = int(marker.group(1))
            continue
        if current and len(current) + len(line) + 1 > limit:
            parts.append((current, part_page))
            current = ''
        if current:
            current = f'{current}\n{line}'
        else:
            current = line
            part_page = current_page
    if current:
        parts.append((current, part_page))
    return parts


def split_block_text(text: str, limit: int = 800) -> list[str]:
    return [part for part, _page in _split_block_with_pages(text, None, limit)]


def build_asset_chunks(asset: dict, version: dict, parsed: dict | object,
                       confirmed_fields: list[dict] | None = None) -> list[dict]:
    """Turn one parsed asset version into project-retrieval evidence chunks."""
    if isinstance(parsed, dict):
        blocks = parsed.get('blocks') or []
    else:
        blocks = getattr(parsed, 'blocks', []) or []
    asset_id = asset['id']
    version_id = version['id']
    version_no = int(version.get('version') or 1)
    usable = bool(asset.get('usable'))
    title = asset.get('title') or '资产'
    chunks: list[dict] = []
    for index, raw_block in enumerate(blocks):
        block = raw_block if isinstance(raw_block, dict) else raw_block.model_dump(mode='json')
        block_id = block.get('id') or f'block{index}'
        parts = _split_block_with_pages(block.get('text') or '', block.get('page'))
        for part_index, (part, part_page) in enumerate(parts):
            chunks.append({
                'id': f'asset:{asset_id}:v{version_no}:{block_id}:{part_index}',
                'source_type': 'enterprise_asset',
                'source_id': asset_id,
                'asset_id': asset_id,
                'asset_version_id': version_id,
                'asset_version': version_no,
                'source_kind': block.get('type') or 'section',
                'title': f'{title}（附件 v{version_no}）',
                'text': f'{title}\n{part}',
                'quote': part[:800],
                'page': part_page,
                'section_path': block.get('section_path') or [],
                'usable': usable,
            })
    confirmed = [
        field for field in (confirmed_fields or [])
        if field.get('status') == 'confirmed' and field.get('value')
    ]
    if confirmed:
        lines = [f'{field.get("label") or field.get("field_key")}：{field["value"]}' for field in confirmed]
        quote = '\n'.join(lines)[:800]
        chunks.append({
            'id': f'assetfield:{asset_id}:{version_id}',
            'source_type': 'enterprise_asset',
            'source_id': asset_id,
            'asset_id': asset_id,
            'asset_version_id': version_id,
            'asset_version': version_no,
            'source_kind': 'confirmed_field',
            'title': f'{title}（已确认字段 v{version_no}）',
            'text': f'{title}\n{quote}',
            'quote': quote,
            'page': None,
            'section_path': [],
            'usable': usable,
        })
    if not chunks:
        chunks.append({
            'id': f'asset:{asset_id}',
            'source_type': 'enterprise_asset',
            'source_id': asset_id,
            'asset_id': asset_id,
            'asset_version_id': version_id,
            'asset_version': version_no,
            'source_kind': 'metadata',
            'title': title,
            'text': ' '.join(str(part or '') for part in (
                title, asset.get('subject_name'), asset.get('certificate_no'),
                asset.get('issuer'), ' '.join(asset.get('tags') or []),
            )),
            'quote': '',
            'page': None,
            'section_path': [],
            'usable': usable,
        })
    return chunks