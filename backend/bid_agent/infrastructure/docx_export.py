"""Programmatic DOCX export for bid outlines and section bodies."""
from __future__ import annotations

import io
import re
import zipfile
from typing import Any
from urllib.parse import unquote
from xml.etree import ElementTree

from bid_agent.infrastructure.docx_markdown import (
    _clean_heading_title,
    clean_internal_markup_strict,
    find_internal_markup_residue,
    find_internal_markup_tokens,
    inline_plain_text,
    render_markdown_body,
)
from bid_agent.infrastructure.export_templates import filter_sections, get_template

_DEVIATION_STATUS_LABELS = {
    'pending_review': '待核对',
    'no_deviation': '无偏离',
    'positive': '正偏离',
    'negative': '负偏离',
}

_DARK_REDACTION = '（暗标隐去）'
_IDENTITY_GAP = r'[\s\u3000\u200b\u200c\u200d*_`~]*'
_W_NS = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
_A_NS = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
_C_NS = '{http://schemas.openxmlformats.org/drawingml/2006/chart}'
_XML_PARAGRAPH_TAGS = {f'{_W_NS}p', f'{_A_NS}p'}
_XML_TEXT_LOCAL_NAMES = {'t', 'instrText', 'delText'}
# Chart series names and category/value string caches live in ``c:v`` leaves
# (directly under ``c:tx`` or inside ``c:strCache`` / ``c:strLit``).  Numeric
# caches (``c:numCache``) are deliberately excluded so formatting-like numbers
# such as ``1000`` cannot match short identity terms.
_XML_CHART_STRING_CONTEXT_TAGS = {
    f'{_C_NS}tx', f'{_C_NS}strCache', f'{_C_NS}strLit',
    f'{_C_NS}multiLvlStrCache',
}
# Identity-bearing attributes only. Formatting data such as font signatures,
# theme positions, colours, RSIDs and proofing settings must not be scanned:
# short identity terms (e.g. "1000", "IT", "AI") otherwise match normal Word
# font/theme configuration and block unrelated dark-bid exports.
_XML_IDENTITY_ATTRIBUTE_NAMES = {
    'author', 'initials', 'lastmodifiedby',
    'descr', 'title', 'alt',
}
_XML_OBJECT_NAME_TAGS = {'docpr', 'cnvpr'}
_APP_PROPERTY_IDENTITY_TAGS = {
    'company', 'manager', 'hyperlinkbase', 'template', 'titlesofparts',
}
_EMBEDDED_PACKAGE_SUFFIXES = ('.docx', '.xlsx', '.pptx')
_EMBEDDED_PART_PATH_RE = re.compile(r'(?:^|/)embeddings/', re.IGNORECASE)
_EMBEDDED_RELATION_SUFFIXES = (
    '/oleobject',
    '/package',
    '/afchunk',
    '/control',
    '/vbaproject',
    '/subdocument',
    '/attachedtemplate',
)
_EMBEDDED_CONTENT_TYPE_RE = re.compile(
    r'(?:oleobject|vbaproject|vnd\.ms-office|macroenabled|activex)'
    r'|^application/(?:msword|vnd\.ms-excel|vnd\.ms-powerpoint)$'
    r'|^application/vnd\.openxmlformats-officedocument\.'
    r'(?:wordprocessingml\.(?:document|template)'
    r'|spreadsheetml\.(?:sheet|template)'
    r'|presentationml\.(?:presentation|slideshow|template))$',
    re.IGNORECASE,
)


def _dark_identity_terms(cover_data: dict, extra_terms: Any = None) -> list[str]:
    """Identity terms hidden from dark-bid exports (bidder and asset subjects)."""
    terms: list[str] = []
    candidates = [cover_data.get('bidder_name'), *(extra_terms or ())]
    for value in candidates:
        text = str(value or '').strip()
        if len(text) >= 2 and text not in terms:
            terms.append(text)
    return sorted(terms, key=len, reverse=True)


def _identity_pattern(term: str) -> re.Pattern[str] | None:
    """Match a term even when spaced or split by Markdown emphasis markers."""
    chars = [re.escape(char) for char in str(term or '') if not char.isspace()]
    if len(chars) < 2:
        return None
    return re.compile(_IDENTITY_GAP.join(chars), re.IGNORECASE)


def _redact_identity(text: Any, terms: list[str]) -> str:
    result = str(text or '')
    for term in terms:
        pattern = _identity_pattern(term)
        if pattern is not None:
            result = pattern.sub(_DARK_REDACTION, result)
    return result


def _xml_local_name(tag: str) -> str:
    return tag.rsplit('}', 1)[-1] if '}' in tag else tag


def _collect_xml_paragraph_texts(node: Any, texts: list[str], buffer: list[str]) -> None:
    """Collect paragraph text, keeping nested paragraphs (textboxes) separate."""
    for child in node:
        tag = str(child.tag or '')
        if tag in _XML_PARAGRAPH_TAGS:
            if buffer:
                joined = ''.join(buffer).strip()
                if joined:
                    texts.append(joined)
                buffer.clear()
            child_buffer: list[str] = []
            _collect_xml_paragraph_texts(child, texts, child_buffer)
            joined = ''.join(child_buffer).strip()
            if joined:
                texts.append(joined)
            continue
        if _xml_local_name(tag) in _XML_TEXT_LOCAL_NAMES and child.text:
            buffer.append(child.text)
        _collect_xml_paragraph_texts(child, texts, buffer)


def _xml_root_from_blob(blob: bytes, partname: str = 'XML') -> ElementTree.Element | None:
    if not blob:
        return None
    try:
        return ElementTree.fromstring(blob)
    except ElementTree.ParseError as exc:
        raise ValueError(f'无法解析 DOCX XML 部件 {partname}，暗标扫描已阻断') from exc


def _xml_part_root(part: Any, partname: str = 'XML') -> ElementTree.Element | None:
    return _xml_root_from_blob(getattr(part, 'blob', b'') or b'', partname)


def _xml_root_all_texts(root: ElementTree.Element) -> list[str]:
    """Extract element text and every attribute value from an XML root."""
    texts: list[str] = []
    for node in root.iter():
        if node.text and node.text.strip():
            texts.append(node.text.strip())
        if node.tail and node.tail.strip():
            texts.append(node.tail.strip())
        for value in node.attrib.values():
            if value and value.strip():
                texts.append(value.strip())
    return texts


def _xml_part_all_texts(part: Any, partname: str = 'XML') -> list[str]:
    """Extract element text and every attribute value from an XML part."""
    root = _xml_part_root(part, partname)
    if root is None:
        return []
    return _xml_root_all_texts(root)


def _xml_blob_all_texts(blob: bytes, partname: str = 'XML') -> list[str]:
    root = _xml_root_from_blob(blob, partname)
    if root is None:
        return []
    return _xml_root_all_texts(root)


def _xml_root_identity_attribute_texts(root: ElementTree.Element) -> list[str]:
    """Collect only attributes that can carry author/alt/object identity data."""
    texts: list[str] = []
    for node in root.iter():
        tag_local = _xml_local_name(str(node.tag)).lower()
        for key, value in node.attrib.items():
            if not value or not value.strip():
                continue
            attr_local = _xml_local_name(str(key)).lower()
            if attr_local in _XML_IDENTITY_ATTRIBUTE_NAMES or (
                attr_local == 'name' and tag_local in _XML_OBJECT_NAME_TAGS
            ):
                texts.append(value.strip())
    return texts


def _collect_chart_string_texts(
    node: Any,
    texts: list[str],
    in_string_context: bool = False,
) -> None:
    """Collect chart series names and string caches (``c:tx`` / ``c:strCache``)."""
    for child in node:
        tag = str(child.tag or '')
        local = _xml_local_name(tag)
        if tag == f'{_C_NS}v' and in_string_context:
            if child.text and child.text.strip():
                texts.append(child.text.strip())
        next_context = in_string_context or tag in _XML_CHART_STRING_CONTEXT_TAGS
        _collect_chart_string_texts(child, texts, next_context)


def _xml_root_identity_texts(root: ElementTree.Element) -> list[str]:
    """Extract visible text plus identity-semantic attributes from an XML root."""
    texts: list[str] = []
    _collect_xml_paragraph_texts(root, texts, [])
    _collect_chart_string_texts(root, texts)
    texts.extend(_xml_root_identity_attribute_texts(root))
    return texts


def _xml_part_identity_texts(part: Any, partname: str = 'XML') -> list[str]:
    """Extract visible text and identity attributes from an OOXML part.

    Word stores image alternative text in un-namespaced ``descr`` / ``title``
    attributes, while comments and tracked revisions store identities in
    ``author`` / ``initials`` attributes.  Only identity-semantic attributes
    are scanned so formatting values (font signatures, theme coordinates,
    colours, RSIDs) cannot trigger false positives for short identity terms.
    Parse failures raise so dark-bid scans fail closed.
    """
    root = _xml_part_root(part, partname)
    if root is None:
        return []
    return _xml_root_identity_texts(root)


def _xml_root_app_property_texts(root: ElementTree.Element) -> list[str]:
    """Extract identity-bearing fields from docProps/app.xml.

    Extended properties include fixed structural labels such as ``Title`` in
    ``HeadingPairs``; scanning every text node would make short terms like
    ``IT`` match normal template metadata.  Company/Manager/Template/
    HyperlinkBase and TitlesOfParts are user/template identity fields.
    """
    texts: list[str] = []
    for node in root.iter():
        local = _xml_local_name(str(node.tag)).lower()
        if local not in _APP_PROPERTY_IDENTITY_TAGS:
            continue
        text = ''.join(node.itertext()).strip()
        if text:
            texts.append(text)
    return texts


def _xml_part_app_property_texts(part: Any, partname: str = 'XML') -> list[str]:
    root = _xml_part_root(part, partname)
    if root is None:
        return []
    return _xml_root_app_property_texts(root)


def _xml_blob_app_property_texts(blob: bytes, partname: str = 'XML') -> list[str]:
    root = _xml_root_from_blob(blob, partname)
    if root is None:
        return []
    return _xml_root_app_property_texts(root)


def _xml_blob_identity_texts(blob: bytes, partname: str = 'XML') -> list[str]:
    root = _xml_root_from_blob(blob, partname)
    if root is None:
        return []
    return _xml_root_identity_texts(root)


def _is_embedded_relationship_type(rel_type: str) -> bool:
    normalized = str(rel_type or '').strip().lower()
    return any(normalized.endswith(suffix) for suffix in _EMBEDDED_RELATION_SUFFIXES)


def _is_embedded_part(partname: str, content_type: str = '') -> bool:
    normalized = str(partname or '').replace('\\', '/')
    if _EMBEDDED_PART_PATH_RE.search(normalized):
        return True
    if normalized.lower().endswith(_EMBEDDED_PACKAGE_SUFFIXES):
        return True
    return bool(_EMBEDDED_CONTENT_TYPE_RE.search(str(content_type or '').strip()))


def _iter_package_relationships(doc: Any):
    package = doc.part.package
    containers = [package, *list(package.iter_parts())]
    for container in containers:
        rels = getattr(container, 'rels', None)
        if not rels:
            continue
        for rel in rels.values():
            yield rel


def _assert_safe_docx_package(content: bytes) -> None:
    """Fail closed on embedded objects in the raw OPC zip package.

    Checks part paths (``*/embeddings/*``), package content types and
    relationship types, including orphan zip entries that python-docx drops
    when opening the package.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = [
                info.filename for info in archive.infolist() if not info.is_dir()
            ]
            embedded: list[str] = []
            for name in names:
                normalized = '/' + name.replace('\\', '/').lstrip('/')
                if _is_embedded_part(normalized):
                    embedded.append(name)
            name_set = set(names)
            content_type_map: dict[str, str] = {}
            default_types: dict[str, str] = {}
            if '[Content_Types].xml' in name_set:
                try:
                    types_root = ElementTree.fromstring(
                        archive.read('[Content_Types].xml')
                    )
                except ElementTree.ParseError as exc:
                    raise ValueError(
                        '无法解析 DOCX [Content_Types].xml，暗标扫描已阻断'
                    ) from exc
                for node in types_root:
                    local = _xml_local_name(str(node.tag))
                    content_type = str(node.attrib.get('ContentType') or '')
                    if local == 'Default':
                        key = str(node.attrib.get('Extension') or '').lower()
                        if key:
                            default_types[key] = content_type
                    elif local == 'Override':
                        key = str(node.attrib.get('PartName') or '').lstrip('/').lower()
                        if key:
                            content_type_map[key] = content_type
            for name in names:
                if name == '[Content_Types].xml':
                    continue
                key = name.lstrip('/').lower()
                content_type = content_type_map.get(key)
                if content_type is None and '.' in key:
                    content_type = default_types.get(key.rsplit('.', 1)[-1], '')
                if content_type and _EMBEDDED_CONTENT_TYPE_RE.search(content_type):
                    embedded.append(f'{name} ({content_type})')
            for name in names:
                if not name.lower().endswith('.rels'):
                    continue
                try:
                    rels_root = ElementTree.fromstring(archive.read(name))
                except ElementTree.ParseError as exc:
                    raise ValueError(
                        f'无法解析 DOCX 关系部件 {name}，暗标扫描已阻断'
                    ) from exc
                for node in rels_root:
                    if _xml_local_name(str(node.tag)) != 'Relationship':
                        continue
                    rel_type = str(node.attrib.get('Type') or '')
                    if _is_embedded_relationship_type(rel_type):
                        target = str(node.attrib.get('Target') or '')
                        embedded.append(f'{name}:{rel_type}:{target}')
            if embedded:
                details = '、'.join(sorted(set(embedded))[:5])
                raise ValueError(
                    f'DOCX 包含未扫描的嵌入对象（{details}），暗标扫描已阻断'
                )
    except zipfile.BadZipFile as exc:
        raise ValueError('无法解析 DOCX 压缩包，暗标扫描已阻断') from exc


def _raw_docx_package_identity_texts(
    content: bytes,
    known_parts: set[str] | None = None,
) -> list[str]:
    """Scan raw zip entries python-docx does not expose as package parts.

    Covers relationship targets (including external hyperlinks) from every
    ``.rels`` file and orphan XML entries such as ``word/orphan.xml`` that are
    present in the archive but unreachable from the package root.  Parts that
    python-docx already exposes are skipped to avoid double-counting leaks.
    """
    known = known_parts or set()
    texts: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                name = info.filename
                key = name.replace('\\', '/').lstrip('/').lower()
                if key.endswith('.rels'):
                    try:
                        root = ElementTree.fromstring(archive.read(info))
                    except ElementTree.ParseError as exc:
                        raise ValueError(
                            f'无法解析 DOCX 关系部件 {name}，暗标扫描已阻断'
                        ) from exc
                    for node in root:
                        if _xml_local_name(str(node.tag)) != 'Relationship':
                            continue
                        rel_type = str(node.attrib.get('Type') or '')
                        target_mode = str(node.attrib.get('TargetMode') or '').lower()
                        # Internal part paths such as stylesWithEffects.xml or
                        # itemProps1.xml contain short substrings like "IT";
                        # only external/hyperlink targets are identity-bearing.
                        if target_mode != 'external' and 'hyperlink' not in rel_type.lower():
                            continue
                        target = str(node.attrib.get('Target') or '').strip()
                        if target:
                            texts.append(target)
                            decoded = unquote(target)
                            if decoded != target:
                                texts.append(decoded)
                    continue
                if not key.endswith('.xml'):
                    continue
                if key == '[content_types].xml' or key in known:
                    continue
                blob = archive.read(info)
                if key.startswith('docprops/') and key.endswith('app.xml'):
                    texts.extend(_xml_blob_app_property_texts(blob, name))
                elif key.startswith('word/'):
                    texts.extend(_xml_blob_identity_texts(blob, name))
                else:
                    texts.extend(_xml_blob_all_texts(blob, name))
    except zipfile.BadZipFile as exc:
        raise ValueError('无法解析 DOCX 压缩包，暗标扫描已阻断') from exc
    return texts


def _docx_identity_texts(doc: Any, *, content: bytes | None = None) -> list[str]:
    """Collect every place a dark-bid identity could survive in a DOCX."""
    texts: list[str] = []
    core = doc.core_properties
    for attr in (
        'title', 'subject', 'author', 'last_modified_by', 'keywords', 'category',
        'comments', 'content_status', 'identifier', 'language', 'version',
    ):
        value = getattr(core, attr, None)
        if value:
            texts.append(str(value))
    for rel in _iter_package_relationships(doc):
        rel_type = str(getattr(rel, 'reltype', '') or '')
        if _is_embedded_relationship_type(rel_type):
            target = str(getattr(rel, 'target_ref', '') or '')
            raise ValueError(
                f'DOCX 包含未扫描的嵌入对象关系（{rel_type}：{target}），暗标扫描已阻断'
            )
    scanned_document = False
    known_parts: set[str] = set()
    for part in doc.part.package.iter_parts():
        partname = str(part.partname)
        known_parts.add(partname.replace('\\', '/').lstrip('/').lower())
        content_type = str(getattr(part, 'content_type', '') or '')
        if _is_embedded_part(partname, content_type):
            raise ValueError(
                f'DOCX 包含未扫描的嵌入对象 {partname}，暗标扫描已阻断'
            )
        if partname.startswith('/docProps/') and partname.endswith('.xml'):
            if partname.endswith('/core.xml'):
                continue
            if partname.lower() == '/docprops/app.xml':
                texts.extend(_xml_part_app_property_texts(part, partname))
            else:
                texts.extend(_xml_part_all_texts(part, partname))
        elif partname.startswith('/word/') and partname.endswith('.xml'):
            if partname == '/word/document.xml':
                scanned_document = True
            texts.extend(_xml_part_identity_texts(part, partname))
        elif partname.endswith('.xml'):
            texts.extend(_xml_part_all_texts(part, partname))
    if content is not None:
        texts.extend(_raw_docx_package_identity_texts(content, known_parts))
    if not scanned_document:
        # Fallback for unusual packages lacking a standard document part.
        texts.extend(p.text for p in doc.paragraphs if p.text and p.text.strip())
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    if cell.text and cell.text.strip():
                        texts.append(cell.text)
    return texts


def _docx_identity_leaks(
    doc: Any,
    terms: list[str],
    *,
    content: bytes | None = None,
) -> dict[str, int]:
    texts = _docx_identity_texts(doc, content=content)
    leaks: dict[str, int] = {}
    for term in terms:
        pattern = _identity_pattern(term)
        if pattern is None:
            continue
        count = sum(len(pattern.findall(text)) for text in texts)
        if count:
            leaks[term] = count
    return leaks


def _clean_export_text(
    value: Any,
    *,
    label: str,
    recover_truncated: bool = False,
) -> str:
    """Clean internal markup from export text and block residue."""
    text = clean_internal_markup_strict(
        str(value or ''), recover_truncated=recover_truncated,
    )
    residue = find_internal_markup_tokens(text)
    if residue:
        raise ValueError(
            f'{label}包含未清理的内部标记（{", ".join(sorted(set(residue)))}），已阻断导出'
        )
    return text


def _assert_no_internal_markup_residue(doc: Any) -> None:
    """Final gate: no visible Word XML text may contain internal markup."""
    residues: list[str] = []
    for part in doc.part.package.iter_parts():
        partname = str(part.partname)
        if not (partname.startswith('/word/') and partname.endswith('.xml')):
            continue
        for text in _xml_part_identity_texts(part, partname):
            tokens = find_internal_markup_tokens(text)
            if tokens:
                residues.extend(tokens)
    if residues:
        raise ValueError(
            f'DOCX 导出前检测到未清理的内部标记（{", ".join(sorted(set(residues)))}），已阻断导出'
        )


def _configure_heading_numbering(doc: Any) -> None:
    """Attach Word multilevel numbering (1 / 1.1 / ...) to Heading 1-6.

    Templates that already define heading numbering are left untouched.  The
    visible numbering lives in Word's numbering part; paragraph text (and thus
    the structure inspection / TOC field) is unchanged.
    """
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    styles: dict[int, Any] = {}
    style_ids: dict[int, str] = {}
    for level in range(1, 7):
        style_name = f'Heading {level}'
        if style_name not in doc.styles:
            continue
        style = doc.styles[style_name]
        ppr = style.element.pPr
        if ppr is not None and ppr.find(qn('w:numPr')) is not None:
            return
        styles[level] = style
        style_ids[level] = style.style_id or f'Heading{level}'
    if not styles:
        return
    try:
        numbering = doc.part.numbering_part.element
    except Exception:  # noqa: BLE001 — template without numbering part
        return
    existing_abstract = [
        int(el.get(qn('w:abstractNumId')))
        for el in numbering.findall(qn('w:abstractNum'))
        if el.get(qn('w:abstractNumId'), '').isdigit()
    ]
    abstract_id = max(existing_abstract) + 1 if existing_abstract else 0
    abstract = OxmlElement('w:abstractNum')
    abstract.set(qn('w:abstractNumId'), str(abstract_id))
    multi = OxmlElement('w:multiLevelType')
    multi.set(qn('w:val'), 'multilevel')
    abstract.append(multi)
    for ilvl in range(6):
        if ilvl + 1 not in styles:
            continue
        lvl = OxmlElement('w:lvl')
        lvl.set(qn('w:ilvl'), str(ilvl))
        start = OxmlElement('w:start')
        start.set(qn('w:val'), '1')
        lvl.append(start)
        fmt = OxmlElement('w:numFmt')
        fmt.set(qn('w:val'), 'decimal')
        lvl.append(fmt)
        pstyle = OxmlElement('w:pStyle')
        pstyle.set(qn('w:val'), style_ids[ilvl + 1])
        lvl.append(pstyle)
        level_text = OxmlElement('w:lvlText')
        level_text.set(qn('w:val'), '.'.join(f'%{index + 1}' for index in range(ilvl + 1)))
        lvl.append(level_text)
        jc = OxmlElement('w:lvlJc')
        jc.set(qn('w:val'), 'left')
        lvl.append(jc)
        suff = OxmlElement('w:suff')
        suff.set(qn('w:val'), 'space')
        lvl.append(suff)
        lvl_ppr = OxmlElement('w:pPr')
        ind = OxmlElement('w:ind')
        ind.set(qn('w:left'), '0')
        ind.set(qn('w:hanging'), '0')
        lvl_ppr.append(ind)
        lvl.append(lvl_ppr)
        abstract.append(lvl)
    first_num = numbering.find(qn('w:num'))
    if first_num is not None:
        first_num.addprevious(abstract)
    else:
        numbering.append(abstract)
    existing_nums = [
        int(el.get(qn('w:numId')))
        for el in numbering.findall(qn('w:num'))
        if el.get(qn('w:numId'), '').isdigit()
    ]
    num_id = max(existing_nums) + 1 if existing_nums else 1
    num = OxmlElement('w:num')
    num.set(qn('w:numId'), str(num_id))
    abstract_ref = OxmlElement('w:abstractNumId')
    abstract_ref.set(qn('w:val'), str(abstract_id))
    num.append(abstract_ref)
    numbering.append(num)

    later_tags = {
        'suppressLineNumbers', 'pBdr', 'shd', 'tabs', 'suppressAutoHyphens',
        'kinsoku', 'wordWrap', 'overflowPunct', 'topLinePunct', 'autoSpaceDE',
        'autoSpaceDN', 'bidi', 'adjustRightInd', 'snapToGrid', 'spacing', 'ind',
        'contextualSpacing', 'mirrorIndents', 'suppressOverlap', 'jc',
        'textDirection', 'textAlignment', 'textboxTightWrap', 'outlineLvl',
        'divId', 'cnfStyle', 'rPr', 'sectPr', 'pPrChange',
    }
    for level, style in styles.items():
        ppr = style.element.get_or_add_pPr()
        num_pr = OxmlElement('w:numPr')
        ilvl_el = OxmlElement('w:ilvl')
        ilvl_el.set(qn('w:val'), str(level - 1))
        num_pr.append(ilvl_el)
        num_id_el = OxmlElement('w:numId')
        num_id_el.set(qn('w:val'), str(num_id))
        num_pr.append(num_id_el)
        insert_before = None
        for child in ppr:
            local = str(child.tag).rsplit('}', 1)[-1]
            if local in later_tags:
                insert_before = child
                break
        if insert_before is not None:
            insert_before.addprevious(num_pr)
        else:
            ppr.append(num_pr)


def _suppress_heading_numbering(paragraph: Any) -> None:
    """Keep the 目录 heading outside the automatic chapter numbering."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    ppr = paragraph._p.get_or_add_pPr()
    num_pr = OxmlElement('w:numPr')
    ilvl = OxmlElement('w:ilvl')
    ilvl.set(qn('w:val'), '0')
    num_id = OxmlElement('w:numId')
    num_id.set(qn('w:val'), '0')
    num_pr.append(ilvl)
    num_pr.append(num_id)
    pstyle = ppr.find(qn('w:pStyle'))
    if pstyle is not None:
        pstyle.addnext(num_pr)
    else:
        ppr.insert(0, num_pr)


def _export_heading_text(value: str) -> str:
    """Strip source numbering / trailing colons so Word auto-numbering never doubles."""
    raw = inline_plain_text(str(value or '')).strip()
    text = _clean_heading_title(raw).strip()
    stripped_colon = re.sub(r'[：:]\s*$', '', text).strip()
    result = stripped_colon or text
    # Pure clause-number titles (e.g. "2.4" / "7.1") would otherwise read like a
    # second chapter number next to Word's automatic numbering.
    if re.fullmatch(r'\d+(?:\.\d+)*', result):
        result = f'条款 {result}'
    return result



def build_bid_docx(
    *,
    project_name: str,
    outline_tree: dict | list | None = None,
    sections: list[dict] | None = None,
    cover: dict | None = None,
    missing_materials: list[dict] | None = None,
    matrix_rows: list[dict] | None = None,
    template_id: str | None = 'full',
    identity_terms: list[str] | None = None,
    export_mode: str = 'formal',
) -> bytes:
    if export_mode not in {'formal', 'draft'}:
        raise ValueError('export_mode 必须是 formal（正式导出）或 draft（草稿预览）')
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    template = get_template(template_id)
    source_key = template.get('source_key')
    if source_key:
        from bid_agent.infrastructure.object_store import object_store
        doc = Document(str(object_store.path(source_key)))
        if not template.get('keep_template_body'):
            # Shell templates contribute page setup, styles, numbering and headers/footers,
            # not their sample body text (which would otherwise precede the exported cover).
            body_element = doc.element.body
            for child in list(body_element):
                if child.tag != qn('w:sectPr'):
                    body_element.remove(child)
    else:
        doc = Document()
    for section in doc.sections:
        section.top_margin = Cm(2.54)
        section.bottom_margin = Cm(2.54)
        section.left_margin = Cm(3.18)
        section.right_margin = Cm(2.54)
        if template.get('include_page_numbers'):
            _add_page_number(section.footer)

    normal = doc.styles['Normal']
    normal.font.name = 'Times New Roman'
    normal.font.size = Pt(12)
    if normal.element.rPr is not None and normal.element.rPr.rFonts is not None:
        normal.element.rPr.rFonts.set(qn('w:eastAsia'), '宋体')
    pf = normal.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE

    for level in range(1, 7):
        style_name = f'Heading {level}'
        if style_name in doc.styles:
            style = doc.styles[style_name]
            style.font.bold = True
            style.font.color.rgb = RGBColor(0, 0, 0)
            style.font.size = Pt(max(11, 16 - level))
            style.font.name = '黑体'
            if style.element.rPr is not None and style.element.rPr.rFonts is not None:
                style.element.rPr.rFonts.set(qn('w:eastAsia'), '黑体')
    _configure_heading_numbering(doc)

    cover_data = cover or {}
    dark_terms = _dark_identity_terms(cover_data, identity_terms) if template.get('dark_bid') else []
    title = _clean_export_text(
        cover_data.get('title') or project_name or '投标文件', label='封面标题',
    )
    if dark_terms:
        title = _redact_identity(title, dark_terms)
    if template.get('dark_bid'):
        bidder = '（暗标：不填写投标人名称）'
        subtitle = f'{template.get("label") or "技术标"}' + ('（暗标·草稿预览）' if export_mode == 'draft' else '（暗标）')
    else:
        bidder = cover_data.get('bidder_name') or '（填写投标人名称）'
        subtitle = (f'{template.get("label") or "投 标 文 件"}（草稿预览·非正式）'
                    if export_mode == 'draft' else template.get('label') or '投 标 文 件')
    for text, size, bold in (
        (title, 22, True),
        (subtitle, 18, True),
        ('', 12, False),
        (f'投标人：{bidder}', 14, False),
        (f'导出模板：{template["id"]} / {template["template_version"]}', 10, False),
    ):
        para = doc.add_paragraph()
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = para.add_run(text)
        run.bold = bold
        run.font.size = Pt(size)
        run.font.name = '黑体'
        run.element.rPr.rFonts.set(qn('w:eastAsia'), '黑体')
    if export_mode == 'draft':
        warn = doc.add_paragraph()
        warn.alignment = WD_ALIGN_PARAGRAPH.CENTER
        wrun = warn.add_run('草稿预览文件：可能包含未解决占位符或未闭环条款，禁止直接作为正式投标文件提交。')
        wrun.bold = True
        wrun.font.size = Pt(12)
        wrun.font.color.rgb = RGBColor(0xC0, 0x00, 0x00)
        wrun.font.name = '黑体'
        wrun.element.rPr.rFonts.set(qn('w:eastAsia'), '黑体')
    doc.add_page_break()

    selected = filter_sections(sections or [], template)
    toc_anchor = None
    if template.get('include_toc'):
        toc_anchor = _append_toc(doc, selected, outline_tree if not selected else None)
        doc.add_page_break()

    written_keys: set[str] = set()
    if selected:
        level_stack: list[tuple[int, int]] = []
        for section in sorted(selected, key=lambda item: int(item.get('sort_order') or 0)):
            raw_level = min(max(int(section.get('level') or 1), 1), 9)
            while level_stack and level_stack[-1][0] >= raw_level:
                level_stack.pop()
            # Continuous hierarchy: never skip levels (e.g. 1 -> 3 becomes 1 -> 2),
            # and template-filtered parents do not leave orphaned deep levels.
            level = 1 if not level_stack else min(3, level_stack[-1][1] + 1)
            level_stack.append((raw_level, level))
            section_title = _redact_identity(
                _export_heading_text(_clean_export_text(section.get('title') or '章节', label='章节标题')),
                dark_terms,
            )
            doc.add_heading(inline_plain_text(section_title), level=level)
            body = clean_internal_markup_strict(section.get('body_markdown')).strip()
            if dark_terms:
                body = _redact_identity(body, dark_terms)
            rendered = (
                render_markdown_body(
                    doc, body, section_title=section_title, base_heading_level=level,
                )
                if body else 0
            )
            if rendered == 0:
                doc.add_paragraph('【待补充】')
            written_keys.add(str(section.get('section_key') or ''))
    elif not sections:
        chapters = []
        if isinstance(outline_tree, dict):
            chapters = outline_tree.get('chapters') or []
        elif isinstance(outline_tree, list):
            chapters = outline_tree
        _add_tree(doc, chapters, written_keys, redact_terms=dark_terms)

    scoped_rows = _scope_matrix_rows(matrix_rows or [], selected, template)
    scoped_missing = _scope_missing_materials(missing_materials or [], selected, template)
    if scoped_rows:
        if template.get('include_scoring_index'):
            _append_scoring_index(doc, scoped_rows)
        if template.get('include_deviation_tables'):
            deviation_categories = set(template.get('deviation_categories') or ())
            commercial_categories = tuple(
                sorted(deviation_categories & {'commercial', 'pricing'})
            )
            if commercial_categories and _has_category_rows(scoped_rows, commercial_categories):
                _append_deviation_table(
                    doc, scoped_rows, commercial_categories, '商务偏离表',
                )
            if (
                'technical' in deviation_categories
                and _has_category_rows(scoped_rows, ('technical',))
            ):
                _append_deviation_table(
                    doc, scoped_rows, ('technical',), '技术偏离表',
                )
            qualification_categories = tuple(
                sorted(deviation_categories & {'qualification', 'rejection'})
            )
            if (
                qualification_categories
                and _has_category_rows(scoped_rows, qualification_categories)
            ):
                _append_deviation_table(
                    doc, scoped_rows, qualification_categories, '资格与废标偏离表',
                )
    if template.get('include_matrix_appendix') and scoped_rows:
        _append_matrix(doc, scoped_rows)
    if template.get('include_missing_appendix') and scoped_missing:
        _append_missing_materials(doc, scoped_missing, redact_terms=dark_terms)

    if toc_anchor is not None:
        _finalize_toc(doc, toc_anchor)

    core = doc.core_properties
    core.title = title
    core.subject = f'Bid Agent export ({template["id"]}, {export_mode})'
    core.comments = f'template={template["id"]};version={template["template_version"]};mode={export_mode}'
    if template.get('dark_bid'):
        core.author = ''
        core.last_modified_by = ''
        core.keywords = ''
        core.category = ''
        core.content_status = ''
        core.identifier = ''
        core.language = ''

    _assert_no_internal_markup_residue(doc)
    buffer = io.BytesIO()
    doc.save(buffer)
    content = buffer.getvalue()
    if dark_terms:
        from docx import Document
        _assert_safe_docx_package(content)
        saved_doc = Document(io.BytesIO(content))
        leaks = _docx_identity_leaks(saved_doc, dark_terms, content=content)
        if leaks:
            raise ValueError(
                f'暗标导出检测到投标人身份信息泄漏（{sum(leaks.values())} 处），已阻断导出；'
                '请检查正文、封面、页眉页脚或文档属性'
            )
    return content


def _has_category_rows(rows: list[dict], categories: tuple[str, ...]) -> bool:
    category_set = set(categories)
    return any(str(row.get('requirement_category') or '') in category_set for row in rows)


def _row_in_template_scope(
    row: dict,
    selected: list[dict],
    template: dict[str, Any],
) -> bool:
    categories = template.get('matrix_categories')
    if categories is None:
        return True
    category = str(row.get('requirement_category') or '')
    if category not in set(categories):
        return False
    if category != 'scoring' or not template.get('scoring_index_scoped'):
        return True
    selected_keys = {
        str(section.get('section_key') or '')
        for section in selected
        if section.get('section_key')
    }
    section_key = str(row.get('section_key') or '')
    if section_key:
        return section_key in selected_keys
    section_title = str(row.get('section_title') or '').strip()
    if not section_title or section_title == '未映射':
        return False
    selected_titles = {
        inline_plain_text(section.get('title') or '').strip()
        for section in selected
        if section.get('title')
    }
    return section_title in selected_titles


def _scope_matrix_rows(
    matrix_rows: list[dict],
    selected: list[dict],
    template: dict[str, Any],
) -> list[dict]:
    if template.get('matrix_categories') is None:
        return list(matrix_rows)
    return [
        row for row in matrix_rows
        if _row_in_template_scope(row, selected, template)
    ]


def _scope_missing_materials(
    missing_materials: list[dict],
    selected: list[dict],
    template: dict[str, Any],
) -> list[dict]:
    if template.get('matrix_categories') is None:
        return list(missing_materials)
    return [
        item for item in missing_materials
        if _row_in_template_scope(item, selected, template)
    ]


def inspect_docx_structure(
    content: bytes,
    forbidden_terms: list[str] | None = None,
) -> dict[str, Any]:
    """Lightweight golden-structure checks for exported DOCX bytes."""
    from docx import Document

    from docx.oxml.ns import qn

    _assert_safe_docx_package(content)
    doc = Document(io.BytesIO(content))
    headings = [
        p.text.strip() for p in doc.paragraphs
        if p.style and str(p.style.name).startswith('Heading')
    ]
    texts = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    has_footer_page = False
    for section in doc.sections:
        footer_xml = section.footer._element.xml
        if 'PAGE' in footer_xml or 'w:fldChar' in footer_xml:
            has_footer_page = True
            break
    has_toc_field = any(
        'TOC' in (node.text or '')
        for node in doc.element.body.iter(qn('w:instrText'))
    )
    table_texts = [
        cell.text
        for table in doc.tables
        for row in table.rows
        for cell in row.cells
    ]
    all_texts = [*texts, *table_texts]
    placeholder_count = sum(text.count('【待补充】') for text in all_texts)
    markdown_leaks = {
        'bold_markers': sum(text.count('**') for text in all_texts),
        'heading_markers': sum(
            sum(1 for line in text.splitlines() if line.lstrip().startswith('##'))
            for text in all_texts
        ),
        'html_comments': sum(
            text.count('<!--') + text.count('-->') for text in all_texts
        ),
        'internal_markup_residue': sum(
            len(find_internal_markup_residue(text)) for text in all_texts
        ),
    }
    terms = [str(term).strip() for term in (forbidden_terms or []) if str(term or '').strip()]
    identity_leaks = _docx_identity_leaks(doc, terms, content=content)
    return {
        'heading_count': len(headings),
        'paragraph_count': len(texts),
        'table_count': len(doc.tables),
        'has_cover_marker': any('投标' in text for text in texts[:8]),
        'has_toc': any(text == '目录' or text.startswith('目录') for text in texts[:30]),
        'has_toc_field': has_toc_field,
        'has_missing_appendix': any('缺失材料' in text for text in texts),
        'has_page_numbers': has_footer_page,
        'placeholder_count': placeholder_count,
        'markdown_leak_count': sum(markdown_leaks.values()),
        'markdown_leaks': markdown_leaks,
        'identity_terms_checked': len(terms),
        'identity_leak_count': sum(identity_leaks.values()),
        'identity_leaks': identity_leaks,
        'headings_sample': headings[:12],
    }


def _append_toc(doc: Any, sections: list[dict], outline_tree: dict | list | None) -> Any:
    # 目录 title uses Normal with direct bold formatting (not Heading 1) so the
    # TOC field does not list the TOC itself.  The anchor paragraph marks where
    # the cached TOC field paragraphs will be inserted once headings exist.
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Pt

    toc_heading = doc.add_paragraph()
    toc_heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = toc_heading.add_run('目录')
    run.bold = True
    run.font.size = Pt(16)
    run.font.name = '黑体'
    if run.element.rPr is not None and run.element.rPr.rFonts is not None:
        run.element.rPr.rFonts.set(qn('w:eastAsia'), '黑体')
    return doc.add_paragraph()


_STATUS_LABELS = {
    'uncovered': '未覆盖',
    'mapped': '已映射',
    'drafted': '有草稿',
    'responded': '已响应',
    'waived': '豁免',
    'missing_material': '缺材料',
}


def _status_label(status: Any) -> str:
    code = str(status or '').strip()
    return _STATUS_LABELS.get(code, code)


def _deviation_label(row: dict) -> str:
    status = str(row.get('deviation_status') or 'pending_review').strip()
    return _DEVIATION_STATUS_LABELS.get(status, '待核对')


def _deviation_description(row: dict) -> str:
    description = _clean_cell(row.get('deviation_description'))
    if description:
        return description
    status = str(row.get('deviation_status') or 'pending_review').strip()
    return '待核对' if status not in _DEVIATION_STATUS_LABELS or status == 'pending_review' else ''


def _clean_cell(value: Any) -> str:
    text = _clean_export_text(value, label='表格单元格', recover_truncated=True)
    text = text.replace('\r', ' ').replace('\n', ' ')
    return ' '.join(text.split())


def _add_table(doc: Any, headers: list[str], rows: list[list[Any]]) -> Any:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    table = doc.add_table(rows=1, cols=len(headers))
    try:
        table.style = 'Table Grid'
    except Exception:
        pass
    header_cells = table.rows[0].cells
    for index, header in enumerate(headers):
        cell = header_cells[index]
        cell.text = ''
        run = cell.paragraphs[0].add_run(str(header))
        run.bold = True
    tr_pr = table.rows[0]._tr.get_or_add_trPr()
    header_flag = OxmlElement('w:tblHeader')
    header_flag.set(qn('w:val'), 'true')
    tr_pr.append(header_flag)
    for row_values in rows:
        cells = table.add_row().cells
        for index, value in enumerate(row_values[: len(headers)]):
            cells[index].text = _clean_cell(value)
    return table


def _append_scoring_index(doc: Any, matrix_rows: list[dict]) -> None:
    scoring_rows = [
        row for row in matrix_rows
        if str(row.get('requirement_category') or '') == 'scoring'
    ]
    doc.add_page_break()
    doc.add_heading('评分索引表', level=1)
    doc.add_paragraph(f'评分项与响应章节对应关系（共 {len(scoring_rows)} 项，导出时快照）。')
    rows = []
    for index, row in enumerate(scoring_rows, start=1):
        rows.append([
            index,
            inline_plain_text(row.get('requirement_title') or ''),
            inline_plain_text(row.get('requirement_raw_text') or ''),
            row.get('requirement_value') or row.get('normalized_value') or '',
            inline_plain_text(row.get('section_title') or '未映射'),
            _status_label(row.get('response_status')),
        ])
    _add_table(doc, ['序号', '评分项', '评分标准', '分值', '响应章节', '响应状态'], rows)


def _append_deviation_table(
    doc: Any,
    matrix_rows: list[dict],
    categories: tuple[str, ...],
    heading: str,
) -> None:
    category_set = set(categories)
    category_rows = [
        row for row in matrix_rows
        if str(row.get('requirement_category') or '') in category_set
    ]
    doc.add_page_break()
    doc.add_heading(heading, level=1)
    doc.add_paragraph(f'招标要求与响应情况对照（共 {len(category_rows)} 项，导出时快照）。')
    doc.add_paragraph(
        '偏离结论以「偏离状态」为准；响应状态仅为编制进度，不构成无偏离承诺；对外偏离说明以独立确认字段为准。'
    )
    rows = []
    for index, row in enumerate(category_rows, start=1):
        rows.append([
            index,
            inline_plain_text(row.get('requirement_title') or ''),
            inline_plain_text(row.get('requirement_raw_text') or ''),
            inline_plain_text(row.get('section_title') or '未映射'),
            _status_label(row.get('response_status')),
            _deviation_label(row),
            inline_plain_text(_deviation_description(row)),
        ])
    _add_table(
        doc,
        ['序号', '招标要求', '具体内容', '响应章节', '响应状态', '偏离状态', '偏离说明'],
        rows,
    )


def _append_matrix(doc: Any, matrix_rows: list[dict]) -> None:
    doc.add_page_break()
    doc.add_heading('响应矩阵摘要', level=1)
    doc.add_paragraph(f'要求—章节—状态一览（共 {len(matrix_rows)} 条，导出时快照）。')
    rows = []
    for index, row in enumerate(matrix_rows, start=1):
        rows.append([
            index,
            '强制' if row.get('is_mandatory') else '普通',
            row.get('requirement_category') or '',
            inline_plain_text(row.get('requirement_title') or ''),
            inline_plain_text(row.get('section_title') or '未映射'),
            _status_label(row.get('response_status')),
        ])
    _add_table(doc, ['序号', '约束', '类别', '要求', '关联章节', '响应状态'], rows)


def _ensure_toc_styles(doc: Any, content_width_emu: int) -> dict[int, Any]:
    """Ensure built-in TOC 1 / TOC 2 styles exist with compact deterministic layout.

    Built-in OOXML style names are lowercase (``toc 1`` / ``toc 2``) with styleIds
    ``TOC1`` / ``TOC2``.  Both cached entries and Word-refreshed TOC entries bind
    to these exact styles, so line heights and wrapping do not change on refresh.
    """
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls, qn

    width_twips = int(round(content_width_emu / 635))
    result: dict[int, Any] = {}
    specs = (
        (1, 'TOC1', 'toc 1', 0),
        (2, 'TOC2', 'toc 2', 420),
    )
    for level, style_id, builtin_name, indent_twips in specs:
        existing = None
        for style_el in doc.styles.element.findall(qn('w:style')):
            if style_el.get(qn('w:styleId')) == style_id:
                existing = style_el
                break
            name_el = style_el.find(qn('w:name'))
            if name_el is not None and name_el.get(qn('w:val')) == builtin_name:
                existing = style_el
                break
        if existing is not None:
            # Point it at the canonical built-in styleId/name Word expects.
            existing.set(qn('w:styleId'), style_id)
            name_el = existing.find(qn('w:name'))
            if name_el is not None:
                name_el.set(qn('w:val'), builtin_name)
            old_ppr = existing.find(qn('w:pPr'))
            if old_ppr is not None:
                existing.remove(old_ppr)
            ppr = parse_xml(
                f'<w:pPr {nsdecls("w")}>'
                f'<w:spacing w:before="0" w:after="40" w:line="240" w:lineRule="auto"/>'
                f'<w:ind w:left="{indent_twips}"/>'
                f'<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="{width_twips}"/></w:tabs>'
                f'</w:pPr>'
            )
            rpr_el = existing.find(qn('w:rPr'))
            if rpr_el is not None:
                existing.insert(list(existing).index(rpr_el), ppr)
            else:
                existing.append(ppr)
        else:
            style_xml = (
                f'<w:style {nsdecls("w")} w:type="paragraph" w:styleId="{style_id}">'
                f'<w:name w:val="{builtin_name}"/>'
                f'<w:basedOn w:val="Normal"/>'
                f'<w:uiPriority w:val="39"/>'
                f'<w:unhideWhenUsed/>'
                f'<w:pPr>'
                f'<w:spacing w:before="0" w:after="40" w:line="240" w:lineRule="auto"/>'
                f'<w:ind w:left="{indent_twips}"/>'
                f'<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="{width_twips}"/></w:tabs>'
                f'</w:pPr>'
                f'<w:rPr>'
                f'<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="宋体"/>'
                f'<w:sz w:val="21"/><w:szCs w:val="21"/>'
                f'</w:rPr>'
                f'</w:style>'
            )
            existing = parse_xml(style_xml)
            doc.styles.element.append(existing)
        style_obj = doc.styles.get_by_id(style_id, 1) if hasattr(doc.styles, 'get_by_id') else None
        if style_obj is None:
            # python-docx resolves styles by styleId through styles element lookup.
            from docx.styles.style import ParagraphStyle
            style_obj = ParagraphStyle(existing, doc.styles)
        result[level] = style_obj
    return result


def _append_simple_field_run(paragraph: Any, kind: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    run = paragraph.add_run()
    fld = OxmlElement('w:fldChar')
    fld.set(qn('w:fldCharType'), kind)
    run._r.append(fld)


def _append_instr_run(paragraph: Any, code: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    run = paragraph.add_run()
    instr = OxmlElement('w:instrText')
    instr.set(qn('xml:space'), 'preserve')
    instr.text = code
    run._r.append(instr)


def _finalize_toc(doc: Any, toc_anchor: Any) -> None:
    r"""Populate the real TOC field with cached level 1-2 entries and bookmarks.

    Word updates ``TOC \o "1-2"`` on field refresh into the exact same number of
    ``TOC 1``/``TOC 2`` paragraphs (heading text + tab + PAGEREF page field), so
    body pagination no longer shifts by 11-15 pages after TOC expansion.
    """
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    toc_anchor_p = toc_anchor._p
    if toc_anchor_p.getparent() is None:
        return

    all_paras = list(doc.paragraphs)
    # Collect explicit page-break paragraph indexes to estimate cached pages.
    page_break_indices: list[int] = []
    for idx, para in enumerate(all_paras):
        if para._p.findall('.//' + qn('w:br')):
            has_page = any(
                br.get(qn('w:type')) in (None, 'page')
                for br in para._p.findall('.//' + qn('w:br'))
            )
            if has_page:
                page_break_indices.append(idx)

    entries: list[tuple[int, Any, str]] = []
    counters = [0] * 6
    for para in all_paras:
        style = getattr(para, 'style', None)
        name = str(getattr(style, 'name', '') or '')
        match = re.match(r'^Heading\s+([1-6])$', name, re.IGNORECASE)
        if not match:
            continue
        level = int(match.group(1))
        counters[level - 1] += 1
        for deeper in range(level, 6):
            counters[deeper] = 0
        if level > 2:
            continue
        text = (para.text or '').strip()
        if text:
            # Match Word's refreshed TOC text which prepends the heading's
            # automatic number plus space (w:suff="space"), so cached line
            # wrapping matches refreshed line wrapping character-for-character.
            num_prefix = '.'.join(str(counters[j]) for j in range(level))
            entries.append((level, para, f'{num_prefix} {text}'))

    toc_pages = max(1, (len(entries) + 39) // 40)
    body_start_page = 2 + toc_pages

    existing_ids = [
        int(el.get(qn('w:id')))
        for el in doc.element.body.findall('.//' + qn('w:bookmarkStart'))
        if (el.get(qn('w:id')) or '').isdigit()
    ]
    base_bid = max(existing_ids, default=100) + 1

    first_body_idx = page_break_indices[1] + 1 if len(page_break_indices) >= 2 else 0
    prepared: list[tuple[str, int, str, str, int]] = []
    for seq, (level, para, text) in enumerate(entries):
        bookmark_id = str(base_bid + seq)
        bookmark_name = f'BidSecBookmark{base_bid + seq}'
        p = para._p
        b_start = OxmlElement('w:bookmarkStart')
        b_start.set(qn('w:id'), bookmark_id)
        b_start.set(qn('w:name'), bookmark_name)
        ppr = p.find(qn('w:pPr'))
        if ppr is not None:
            ppr.addnext(b_start)
        else:
            p.insert(0, b_start)
        b_end = OxmlElement('w:bookmarkEnd')
        b_end.set(qn('w:id'), bookmark_id)
        p.append(b_end)

        # Estimate page: explicit page breaks since body start + char budget.
        body_breaks = sum(1 for b in page_break_indices if first_body_idx <= b < all_paras.index(para))
        chars_before = sum(len(all_paras[j].text or '') for j in range(first_body_idx, all_paras.index(para)))
        est_page = body_start_page + body_breaks + (chars_before // 850)
        prepared.append((text, level, bookmark_name, str(max(body_start_page, est_page)), seq))

    section0 = doc.sections[0]
    content_width_emu = int(section0.page_width) - int(section0.left_margin) - int(section0.right_margin)
    toc_styles = _ensure_toc_styles(doc, content_width_emu)

    last_idx = len(prepared) - 1
    for idx, (text, level, bname, page_text, _seq) in enumerate(prepared):
        p = doc.add_paragraph()
        p.style = toc_styles[level]
        if idx == 0:
            _append_simple_field_run(p, 'begin')
            _append_instr_run(p, ' TOC \\o "1-2" \\h \\z \\u ')
            _append_simple_field_run(p, 'separate')
        p.add_run(text)
        r_tab = p.add_run()
        from docx.oxml import OxmlElement as _OE
        r_tab._r.append(_OE('w:tab'))
        _append_simple_field_run(p, 'begin')
        _append_instr_run(p, f' PAGEREF {bname} \\h ')
        _append_simple_field_run(p, 'separate')
        p.add_run(page_text)
        _append_simple_field_run(p, 'end')
        if idx == last_idx:
            _append_simple_field_run(p, 'end')
        # Move paragraph element right before the anchor (preserving order).
        toc_anchor_p.addprevious(p._p)

    parent = toc_anchor_p.getparent()
    if parent is not None:
        parent.remove(toc_anchor_p)

    try:
        settings = doc.settings.element
        update = settings.find(qn('w:updateFields'))
        if update is None:
            update = OxmlElement('w:updateFields')
            settings.append(update)
        update.set(qn('w:val'), 'true')
    except Exception:
        pass


def _add_tree(
    doc: Any,
    chapters: list[dict],
    written_keys: set[str],
    level: int = 1,
    redact_terms: list[str] | None = None,
) -> None:
    terms = redact_terms or []
    for chapter in chapters or []:
        title = inline_plain_text(_export_heading_text(_redact_identity(
            _clean_export_text(chapter.get('title') or '章节', label='章节标题'),
            terms,
        )))
        chapter_level = min(level, 3)
        doc.add_heading(title, level=chapter_level)
        key = str(chapter.get('id') or title)
        written_keys.add(key)
        body = clean_internal_markup_strict(chapter.get('body_markdown')).strip()
        if terms:
            body = _redact_identity(body, terms)
        rendered = (
            render_markdown_body(
                doc, body, section_title=title, base_heading_level=chapter_level,
            )
            if body else 0
        )
        if rendered == 0:
            doc.add_paragraph('【待补充】')
        children = chapter.get('children') or []
        if children:
            _add_tree(doc, children, written_keys, level=level + 1, redact_terms=terms)


def _append_missing_materials(
    doc: Any,
    missing_materials: list[dict],
    redact_terms: list[str] | None = None,
) -> None:
    terms = redact_terms or []
    doc.add_page_break()
    doc.add_heading('缺失材料与待办清单', level=1)
    doc.add_paragraph('以下条目来自响应矩阵，导出时仍未闭环；定稿前请逐项处理。')
    for index, item in enumerate(missing_materials, start=1):
        title = inline_plain_text(_clean_export_text(
            _redact_identity(
                item.get('requirement_title') or item.get('title') or f'条目 {index}',
                terms,
            ),
            label='缺失材料标题',
        ))
        status = item.get('response_status') or ''
        mandatory = '强制' if item.get('is_mandatory') else '普通'
        item_para = doc.add_paragraph()
        item_run = item_para.add_run(f'[{mandatory}] {_export_heading_text(title)}')
        item_run.bold = True
        if status:
            doc.add_paragraph(f'状态：{status}')
        if item.get('section_title'):
            doc.add_paragraph(
                '关联章节：' + inline_plain_text(_clean_export_text(
                    _redact_identity(item['section_title'], terms),
                    label='缺失材料关联章节',
                ))
            )
        materials = item.get('materials') or item.get('missing_materials') or []
        if materials:
            doc.add_paragraph('待补：')
            for material in materials:
                doc.add_paragraph(
                    _clean_export_text(
                        _redact_identity(str(material), terms), label='缺失材料条目',
                    ),
                    style='List Bullet',
                )
        else:
            doc.add_paragraph('待补：请核对要求与章节响应。')


def _add_page_number(footer) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    paragraph = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = paragraph.add_run('第 ')
    _add_field(run, 'PAGE')
    paragraph.add_run(' 页')


def _add_field(run, field_code: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    fld_char_begin = OxmlElement('w:fldChar')
    fld_char_begin.set(qn('w:fldCharType'), 'begin')
    instr = OxmlElement('w:instrText')
    instr.set(qn('xml:space'), 'preserve')
    instr.text = field_code
    fld_char_end = OxmlElement('w:fldChar')
    fld_char_end.set(qn('w:fldCharType'), 'end')
    run._r.append(fld_char_begin)
    run._r.append(instr)
    run._r.append(fld_char_end)