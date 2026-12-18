"""Programmatic DOCX export for bid outlines and section bodies."""
from __future__ import annotations

import io
import re
from typing import Any
from xml.etree import ElementTree

from bid_agent.infrastructure.docx_markdown import (
    clean_internal_markup,
    find_internal_markup_residue,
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
_XML_PARAGRAPH_TAGS = {f'{_W_NS}p', f'{_A_NS}p'}
_XML_TEXT_LOCAL_NAMES = {'t', 'instrText', 'delText'}
_XML_ALT_TEXT_ATTRS = {'descr', 'title', 'alt'}
_EMBEDDED_PACKAGE_SUFFIXES = ('.docx', '.xlsx', '.pptx')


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


def _xml_part_identity_texts(part: Any, partname: str = 'XML') -> list[str]:
    """Extract visible text and alt-text attributes from any OOXML part.

    Word stores image alternative text in un-namespaced ``descr`` / ``title``
    attributes (and occasionally ``alt``); namespaced forms are matched by
    local attribute name too. Parse failures raise so dark-bid scans fail
    closed instead of silently skipping a part.
    """
    blob = getattr(part, 'blob', b'') or b''
    if not blob:
        return []
    try:
        root = ElementTree.fromstring(blob)
    except ElementTree.ParseError as exc:
        raise ValueError(f'无法解析 DOCX XML 部件 {partname}，暗标扫描已阻断') from exc
    texts: list[str] = []
    _collect_xml_paragraph_texts(root, texts, [])
    for node in root.iter():
        for key, value in node.attrib.items():
            if (
                _xml_local_name(str(key)).lower() in _XML_ALT_TEXT_ATTRS
                and value
                and value.strip()
            ):
                texts.append(value.strip())
    return texts


def _docx_identity_texts(doc: Any) -> list[str]:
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
    scanned_document = False
    for part in doc.part.package.iter_parts():
        partname = str(part.partname)
        if partname.startswith('/docProps/') and partname.endswith('.xml'):
            if partname.endswith('/core.xml'):
                continue
            blob = getattr(part, 'blob', b'') or b''
            if blob:
                raw = re.sub(r'<[^>]+>', ' ', blob.decode('utf-8', 'ignore'))
                if raw.strip():
                    texts.append(raw)
        elif partname.startswith('/word/') and partname.endswith('.xml'):
            if partname == '/word/document.xml':
                scanned_document = True
            texts.extend(_xml_part_identity_texts(part, partname))
        elif partname.endswith(_EMBEDDED_PACKAGE_SUFFIXES):
            blob = getattr(part, 'blob', b'') or b''
            if blob:
                raise ValueError(
                    f'DOCX 包含未扫描的嵌入对象 {partname}，暗标扫描已阻断'
                )
    if not scanned_document:
        # Fallback for unusual packages lacking a standard document part.
        texts.extend(p.text for p in doc.paragraphs if p.text and p.text.strip())
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    if cell.text and cell.text.strip():
                        texts.append(cell.text)
    return texts


def _docx_identity_leaks(doc: Any, terms: list[str]) -> dict[str, int]:
    texts = _docx_identity_texts(doc)
    leaks: dict[str, int] = {}
    for term in terms:
        pattern = _identity_pattern(term)
        if pattern is None:
            continue
        count = sum(len(pattern.findall(text)) for text in texts)
        if count:
            leaks[term] = count
    return leaks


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
) -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    template = get_template(template_id)
    source_key = template.get('source_key')
    if source_key:
        from bid_agent.infrastructure.object_store import object_store
        doc = Document(str(object_store.path(source_key)))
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

    for level in range(1, 4):
        style_name = f'Heading {level}'
        if style_name in doc.styles:
            style = doc.styles[style_name]
            style.font.bold = True
            style.font.color.rgb = RGBColor(0, 0, 0)
            style.font.size = Pt(16 - level)
            style.font.name = '黑体'
            if style.element.rPr is not None and style.element.rPr.rFonts is not None:
                style.element.rPr.rFonts.set(qn('w:eastAsia'), '黑体')

    cover_data = cover or {}
    dark_terms = _dark_identity_terms(cover_data, identity_terms) if template.get('dark_bid') else []
    title = cover_data.get('title') or project_name or '投标文件'
    if dark_terms:
        title = _redact_identity(title, dark_terms)
    if template.get('dark_bid'):
        bidder = '（暗标：不填写投标人名称）'
        subtitle = f'{template.get("label") or "技术标"}（暗标）'
    else:
        bidder = cover_data.get('bidder_name') or '（填写投标人名称）'
        subtitle = template.get('label') or '投 标 文 件'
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
    doc.add_page_break()

    selected = filter_sections(sections or [], template)
    if template.get('include_toc'):
        _append_toc(doc, selected, outline_tree if not selected else None)
        doc.add_page_break()

    written_keys: set[str] = set()
    if selected:
        for section in sorted(selected, key=lambda item: int(item.get('sort_order') or 0)):
            level = min(max(int(section.get('level') or 1), 1), 3)
            section_title = _redact_identity(section.get('title') or '章节', dark_terms)
            doc.add_heading(inline_plain_text(section_title), level=level)
            body = clean_internal_markup(section.get('body_markdown')).strip()
            if dark_terms:
                body = _redact_identity(body, dark_terms)
            rendered = render_markdown_body(doc, body, section_title=section_title) if body else 0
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

    core = doc.core_properties
    core.title = title
    core.subject = f'Bid Agent export ({template["id"]})'
    core.comments = f'template={template["id"]};version={template["template_version"]}'
    if template.get('dark_bid'):
        core.author = ''
        core.last_modified_by = ''
        core.keywords = ''
        core.category = ''
        core.content_status = ''
        core.identifier = ''
        core.language = ''

    buffer = io.BytesIO()
    doc.save(buffer)
    content = buffer.getvalue()
    if dark_terms:
        from docx import Document
        saved_doc = Document(io.BytesIO(content))
        leaks = _docx_identity_leaks(saved_doc, dark_terms)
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
    identity_leaks = _docx_identity_leaks(doc, terms)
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


def _append_toc(doc: Any, sections: list[dict], outline_tree: dict | list | None) -> None:
    # Only the real Word TOC field is emitted; a static copy after the field
    # duplicated the table of contents once Word refreshed it.
    doc.add_heading('目录', level=1)
    _add_toc_field(doc)
    doc.add_paragraph('（打开 Word 后如目录未自动刷新，请右键选择「更新域」生成目录与页码。）')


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
    text = clean_internal_markup(str(value or ''))
    residue = find_internal_markup_residue(text)
    if residue:
        raise ValueError(
            f'表格单元格包含未清理的内部标记（{", ".join(sorted(set(residue)))}），已阻断导出'
        )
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


def _add_toc_field(doc: Any) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    paragraph = doc.add_paragraph()
    run = paragraph.add_run()
    r = run._r
    begin = OxmlElement('w:fldChar')
    begin.set(qn('w:fldCharType'), 'begin')
    instr = OxmlElement('w:instrText')
    instr.set(qn('xml:space'), 'preserve')
    instr.text = ' TOC \\o "1-3" \\h \\z \\u '
    separate = OxmlElement('w:fldChar')
    separate.set(qn('w:fldCharType'), 'separate')
    placeholder = OxmlElement('w:t')
    placeholder.text = '目录将在 Word 中更新域后生成。'
    end = OxmlElement('w:fldChar')
    end.set(qn('w:fldCharType'), 'end')
    for node in (begin, instr, separate, placeholder, end):
        r.append(node)
    # Ask Word to refresh fields (including the TOC) when the document opens.
    try:
        settings = doc.settings.element
        update = OxmlElement('w:updateFields')
        update.set(qn('w:val'), 'true')
        settings.append(update)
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
        title = inline_plain_text(_redact_identity(chapter.get('title') or '章节', terms))
        doc.add_heading(title, level=min(level, 3))
        key = str(chapter.get('id') or title)
        written_keys.add(key)
        body = clean_internal_markup(chapter.get('body_markdown')).strip()
        if terms:
            body = _redact_identity(body, terms)
        rendered = render_markdown_body(doc, body, section_title=title) if body else 0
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
        title = inline_plain_text(clean_internal_markup(_redact_identity(
            item.get('requirement_title') or item.get('title') or f'条目 {index}',
            terms,
        )))
        status = item.get('response_status') or ''
        mandatory = '强制' if item.get('is_mandatory') else '普通'
        doc.add_heading(f'{index}. [{mandatory}] {title}', level=2)
        if status:
            doc.add_paragraph(f'状态：{status}')
        if item.get('section_title'):
            doc.add_paragraph(
                '关联章节：' + inline_plain_text(clean_internal_markup(
                    _redact_identity(item["section_title"], terms)
                ))
            )
        materials = item.get('materials') or item.get('missing_materials') or []
        if materials:
            doc.add_paragraph('待补：')
            for material in materials:
                doc.add_paragraph(
                    clean_internal_markup(_redact_identity(str(material), terms)),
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