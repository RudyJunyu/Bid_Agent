# 这个脚本负责调用 MinerU 把 PDF 等文件解析成可分析的文本。
''' MinerU PDF Parse Tool '''

import json
import os
import re
import time
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, List, Optional

import requests
from bid_agent.core import settings  # Load the project environment once.




BASE_URL = "https://mineru.net/api/v4"
DEFAULT_MODEL_VERSION = "vlm"
DONE_STATE = "done"
FAILED_STATE = "failed"
SUPPORTED_DOCUMENT_SUFFIXES = {
    ".pdf",
    ".doc",
    ".docx",
    ".ppt",
    ".pptx",
    ".xls",
    ".xlsx",
    ".png",
    ".jpg",
    ".jpeg",
    ".jp2",
    ".webp",
    ".gif",
    ".bmp",
    ".html",
}


def mineru_parse_document(
    document: str,
    output_dir: Optional[str] = None,
    model_version: str = DEFAULT_MODEL_VERSION,
    language: str = "ch",
    is_ocr: bool = False,
    enable_formula: bool = True,
    enable_table: bool = True,
    page_ranges: Optional[str] = None,
    poll_interval: int = 5,
    timeout: int = 600,
    page_number_offset: int = 0,
) -> str:
    """Parse a local document path or remote document URL with MinerU."""
    document = document.strip()
    if document.startswith(("http://", "https://")):
        return mineru_parse_document_url(
            document_url=document,
            output_dir=output_dir,
            model_version=model_version,
            language=language,
            is_ocr=is_ocr,
            enable_formula=enable_formula,
            enable_table=enable_table,
            page_ranges=page_ranges,
            poll_interval=poll_interval,
            timeout=timeout,
            page_number_offset=page_number_offset,
        )

    return mineru_parse_document_file(
        file_path=document,
        output_dir=output_dir,
        model_version=model_version,
        language=language,
        is_ocr=is_ocr,
        enable_formula=enable_formula,
        enable_table=enable_table,
        page_ranges=page_ranges,
        poll_interval=poll_interval,
        timeout=timeout,
        page_number_offset=page_number_offset,
    )


def mineru_parse_pdf(
    pdf: str,
    output_dir: Optional[str] = None,
    model_version: str = DEFAULT_MODEL_VERSION,
    language: str = "ch",
    is_ocr: bool = False,
    enable_formula: bool = True,
    enable_table: bool = True,
    page_ranges: Optional[str] = None,
    poll_interval: int = 5,
    timeout: int = 600,
    page_number_offset: int = 0,
) -> str:
    """Parse a local PDF path or remote PDF URL with MinerU and return Markdown."""
    return mineru_parse_document(
        document=pdf,
        output_dir=output_dir,
        model_version=model_version,
        language=language,
        is_ocr=is_ocr,
        enable_formula=enable_formula,
        enable_table=enable_table,
        page_ranges=page_ranges,
        poll_interval=poll_interval,
        timeout=timeout,
        page_number_offset=page_number_offset,
    )


def mineru_parse_document_url(
    document_url: str,
    output_dir: Optional[str] = None,
    model_version: str = DEFAULT_MODEL_VERSION,
    language: str = "ch",
    is_ocr: bool = False,
    enable_formula: bool = True,
    enable_table: bool = True,
    page_ranges: Optional[str] = None,
    poll_interval: int = 5,
    timeout: int = 600,
    page_number_offset: int = 0,
) -> str:
    """Submit a remote document URL to MinerU and return parsed Markdown."""
    payload: Dict[str, Any] = {
        "url": document_url,
        "model_version": model_version,
        "language": language,
        "is_ocr": is_ocr,
        "enable_formula": enable_formula,
        "enable_table": enable_table,
    }
    if page_ranges:
        payload["page_ranges"] = page_ranges

    response = requests.post(
        f"{BASE_URL}/extract/task",
        headers=_auth_headers(),
        json=payload,
        timeout=_request_timeout(),
    )
    result = _json_response(response)
    task_id = result["data"]["task_id"]
    task_result = _poll_task(task_id, poll_interval=poll_interval, timeout=timeout)
    return _download_markdown_from_zip(
        task_result["full_zip_url"],
        output_dir=output_dir,
        page_number_offset=page_number_offset,
    )


def mineru_parse_pdf_url(pdf_url: str, **kwargs: Any) -> str:
    """Backward-compatible alias for URL parsing."""
    return mineru_parse_document_url(document_url=pdf_url, **kwargs)


def mineru_parse_document_file(
    file_path: str,
    output_dir: Optional[str] = None,
    model_version: str = DEFAULT_MODEL_VERSION,
    language: str = "ch",
    is_ocr: bool = False,
    enable_formula: bool = True,
    enable_table: bool = True,
    page_ranges: Optional[str] = None,
    poll_interval: int = 5,
    timeout: int = 600,
    page_number_offset: int = 0,
) -> str:
    """Upload a local document to MinerU by signed URL and return parsed Markdown."""
    path = Path(file_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Document file not found: {path}")
    if path.suffix.lower() not in SUPPORTED_DOCUMENT_SUFFIXES:
        supported = ", ".join(sorted(SUPPORTED_DOCUMENT_SUFFIXES))
        raise ValueError(f"Unsupported document type: {path.suffix}. Supported: {supported}")

    file_item: Dict[str, Any] = {
        "name": path.name,
        "is_ocr": is_ocr,
    }
    if page_ranges:
        file_item["page_ranges"] = page_ranges

    payload = {
        "files": [file_item],
        "model_version": model_version,
        "language": language,
        "enable_formula": enable_formula,
        "enable_table": enable_table,
    }
    response = requests.post(
        f"{BASE_URL}/file-urls/batch",
        headers=_auth_headers(),
        json=payload,
        timeout=_request_timeout(),
    )
    result = _json_response(response)
    batch_id = result["data"]["batch_id"]
    upload_url = result["data"]["file_urls"][0]

    with path.open("rb") as file_obj:
        upload_response = requests.put(upload_url, data=file_obj, timeout=_request_timeout())
    if upload_response.status_code not in (200, 201, 204):
        raise RuntimeError(
            f"MinerU upload failed: status={upload_response.status_code}, "
            f"body={upload_response.text[:500]}"
        )

    batch_result = _poll_batch(batch_id, poll_interval=poll_interval, timeout=timeout)
    return _download_markdown_from_zip(
        batch_result["full_zip_url"],
        output_dir=output_dir,
        page_number_offset=page_number_offset,
    )


def mineru_parse_pdf_file(file_path: str, **kwargs: Any) -> str:
    """Backward-compatible alias for local file parsing."""
    return mineru_parse_document_file(file_path=file_path, **kwargs)


def _poll_task(task_id: str, poll_interval: int, timeout: int) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = requests.get(
            f"{BASE_URL}/extract/task/{task_id}",
            headers=_auth_headers(),
            timeout=_request_timeout(),
        )
        result = _json_response(response)
        data = result["data"]
        state = data.get("state")
        if state == DONE_STATE:
            return data
        if state == FAILED_STATE:
            raise RuntimeError(f"MinerU parse failed: {data.get('err_msg') or data}")
        time.sleep(poll_interval)

    raise TimeoutError(f"MinerU parse timed out after {timeout}s, task_id={task_id}")


def _poll_batch(batch_id: str, poll_interval: int, timeout: int) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = requests.get(
            f"{BASE_URL}/extract-results/batch/{batch_id}",
            headers=_auth_headers(),
            timeout=_request_timeout(),
        )
        result = _json_response(response)
        extract_result = result["data"].get("extract_result", [])
        if not extract_result:
            time.sleep(poll_interval)
            continue

        data = extract_result[0]
        state = data.get("state")
        if state == DONE_STATE:
            return data
        if state == FAILED_STATE:
            raise RuntimeError(f"MinerU parse failed: {data.get('err_msg') or data}")
        time.sleep(poll_interval)

    raise TimeoutError(f"MinerU parse timed out after {timeout}s, batch_id={batch_id}")


DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_BACKOFF_SECONDS = 1.0
DOWNLOAD_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class ArchiveSafetyError(ValueError):
    """Raised when a MinerU result archive violates size or path safety limits (never retried)."""


def _archive_limit_bytes(env_name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(env_name, '').strip() or default))
    except ValueError:
        return default


def _max_zip_download_bytes() -> int:
    return _archive_limit_bytes('BID_MINERU_MAX_ZIP_BYTES', 200 * 1024 * 1024)


def _download_bytes(full_zip_url: str) -> bytes:
    """Download the MinerU result archive, retrying transient network and 5xx errors."""
    last_error: Optional[Exception] = None
    max_bytes = _max_zip_download_bytes()
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            response = requests.get(full_zip_url, timeout=_request_timeout())
            if response.status_code == 200:
                data = response.content
                if len(data) > max_bytes:
                    raise ArchiveSafetyError(
                        f"MinerU 结果压缩包超过下载大小限制（{len(data)} > {max_bytes} 字节）"
                    )
                return data
            if response.status_code not in DOWNLOAD_RETRYABLE_STATUS:
                raise RuntimeError(
                    f"MinerU result download failed: status={response.status_code}, "
                    f"body={response.text[:500]}"
                )
            last_error = RuntimeError(
                f"MinerU result download failed: status={response.status_code}, "
                f"body={response.text[:500]}"
            )
        except requests.RequestException as exc:
            last_error = exc
        if attempt < DOWNLOAD_ATTEMPTS:
            time.sleep(DOWNLOAD_BACKOFF_SECONDS * (2 ** (attempt - 1)))
    raise RuntimeError(
        f"MinerU result download failed after {DOWNLOAD_ATTEMPTS} attempts: {last_error}"
    ) from last_error


def _safe_zip_relative_path(info: zipfile.ZipInfo) -> Path | None:
    import stat

    raw = str(info.filename or '')
    if '\x00' in raw:
        raise ArchiveSafetyError('MinerU 压缩包包含含空字符的异常文件名')
    name = raw.replace('\\', '/')
    if name.startswith('/') or re.match(r'^[A-Za-z]:', name):
        raise ArchiveSafetyError(f'MinerU 压缩包包含绝对路径条目：{raw}')
    parts = [part for part in name.split('/') if part]
    if any(part in ('..', '.') for part in parts):
        raise ArchiveSafetyError(f'MinerU 压缩包包含路径穿越条目：{raw}')
    if info.flag_bits & 0x1:
        raise ArchiveSafetyError('MinerU 压缩包包含加密条目，已拒绝解压')
    mode = (info.external_attr >> 16) & 0xFFFF
    if stat.S_ISLNK(mode):
        raise ArchiveSafetyError(f'MinerU 压缩包包含符号链接条目：{raw}')
    if info.is_dir() or raw.endswith('/'):
        return None
    if not parts:
        raise ArchiveSafetyError(f'MinerU 压缩包包含非法文件路径：{raw}')
    return Path(*parts)


def _extract_zip_safely(archive: zipfile.ZipFile, target_dir: Path, zip_path: Path) -> None:
    """Validate every member first, then stream-extract under target_dir with byte caps."""
    members_limit = _archive_limit_bytes('BID_MINERU_MAX_ZIP_MEMBERS', 20000)
    expanded_limit = _archive_limit_bytes('BID_MINERU_MAX_ZIP_EXPANDED_BYTES', 2 * 1024 ** 3)
    member_limit = min(expanded_limit, _archive_limit_bytes('BID_MINERU_MAX_ZIP_MEMBER_BYTES', 512 * 1024 ** 2))
    infos = archive.infolist()
    if len(infos) > members_limit:
        raise ArchiveSafetyError(f'MinerU 压缩包条目数超过限制（{len(infos)} > {members_limit}）')
    targets: list[tuple[zipfile.ZipInfo, Path]] = []
    declared_total = 0
    zip_real = zip_path.resolve()
    root_real = target_dir.resolve()
    for info in infos:
        rel_path = _safe_zip_relative_path(info)
        if rel_path is None:
            continue
        declared_total += int(info.file_size or 0)
        if info.file_size > member_limit or declared_total > expanded_limit:
            raise ArchiveSafetyError('MinerU 压缩包声明解压体积超过安全上限（疑似压缩炸弹）')
        dest = (root_real / rel_path).resolve()
        if not dest.is_relative_to(root_real):
            raise ArchiveSafetyError(f'MinerU 压缩包条目解压后越界：{info.filename}')
        if dest == zip_real:
            # Never overwrite the archive we are currently reading on Windows.
            continue
        targets.append((info, dest))

    import shutil

    written_total = 0
    preexisting = {dest for _, dest in targets if dest.exists()}
    written_dests: list[Path] = []
    try:
        for info, dest in targets:
            dest.parent.mkdir(parents=True, exist_ok=True)
            member_written = 0
            with archive.open(info) as source, dest.open('wb') as output:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    member_written += len(chunk)
                    written_total += len(chunk)
                    if member_written > member_limit or written_total > expanded_limit:
                        raise ArchiveSafetyError('MinerU 压缩包实际解压体积超过安全上限（疑似压缩炸弹）')
                    output.write(chunk)
            if dest not in preexisting:
                written_dests.append(dest)
    except BaseException:
        for created_path in written_dests:
            created_path.unlink(missing_ok=True)
        raise


def _extract_archive_and_read(
    content: bytes,
    target_dir: Path,
    page_number_offset: int,
) -> str:
    target_dir.mkdir(parents=True, exist_ok=True)
    zip_path = target_dir / 'mineru_result.zip'
    zip_path.write_bytes(content)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            _extract_zip_safely(archive, target_dir, zip_path)
            return _read_markdown_with_page_markers(
                archive,
                target_dir,
                page_number_offset=page_number_offset,
            )
    except zipfile.BadZipFile as exc:
        raise ArchiveSafetyError('MinerU 结果压缩包不是有效的 ZIP 文件') from exc


def _download_markdown_from_zip(
    full_zip_url: str,
    output_dir: Optional[str],
    page_number_offset: int = 0,
) -> str:
    content = _download_bytes(full_zip_url)
    if len(content) > _max_zip_download_bytes():
        raise ArchiveSafetyError('MinerU 结果压缩包超过下载大小限制')
    if output_dir:
        target_dir = Path(output_dir).expanduser().resolve()
        return _extract_archive_and_read(content, target_dir, page_number_offset)
    with TemporaryDirectory() as temp_dir:
        return _extract_archive_and_read(
            content, Path(temp_dir).resolve(), page_number_offset,
        )


_MARKDOWN_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+\S")
_PAGE_MARKER_PRESENT_RE = re.compile(r"<!--\s*page:\d+\s*-->", re.IGNORECASE)
_UNKNOWN_PAGE_MARKER = "<!-- page:unknown -->"
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SKIPPABLE_MARKDOWN_LINE_RE = re.compile(
    r"^\s*(?:!\[[^\]]*\]\([^)]*\)|<!--.*-->|<[^>]+>|[-*_]{3,}|\|(?:\s*:?-+:?\s*\|)+)\s*$"
)


def _read_markdown_with_page_markers(
    archive: zipfile.ZipFile,
    root: Path,
    *,
    page_number_offset: int = 0,
) -> str:
    markdown_name = _find_markdown_name(archive)
    markdown = (root / markdown_name).read_text(encoding="utf-8")
    page_texts = _read_page_texts_from_archive(archive)
    return _inject_mineru_page_markers(
        markdown,
        page_texts,
        page_number_offset=page_number_offset,
    )


def _read_page_texts_from_archive(archive: zipfile.ZipFile) -> Dict[int, List[str]]:
    """Read page-indexed text snippets from MinerU content_list JSON files."""
    names = archive.namelist()
    content_names: List[str] = []
    for name in names:
        basename = name.rsplit("/", 1)[-1].lower()
        if basename.endswith("_content_list.json") or basename == "content_list.json":
            content_names.append(name)
    for name in names:
        basename = name.rsplit("/", 1)[-1].lower()
        if basename.endswith("_content_list_v2.json") or basename == "content_list_v2.json":
            content_names.append(name)

    for content_name in content_names:
        try:
            data = json.loads(archive.read(content_name).decode("utf-8"))
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        page_texts = _parse_page_texts(data)
        if page_texts:
            return page_texts
    return {}


def _parse_page_texts(data: Any) -> Dict[int, List[str]]:
    if not isinstance(data, list):
        return {}
    page_texts: Dict[int, List[str]] = {}
    has_flat_page_idx = any(
        isinstance(item, dict) and isinstance(item.get("page_idx"), int)
        for item in data[:20]
    )
    if has_flat_page_idx:
        for item in data:
            if not isinstance(item, dict) or not isinstance(item.get("page_idx"), int):
                continue
            text = _content_item_text(item)
            if text:
                page_texts.setdefault(item["page_idx"], []).append(text)
        return page_texts

    # MinerU content_list_v2.json stores one list of layout blocks per page.
    for page_idx, page in enumerate(data):
        texts = _collect_v2_texts(page)
        if texts:
            page_texts[page_idx] = texts
    return page_texts


def _flatten_content_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts: List[str] = []
        for entry in value:
            part = _flatten_content_text(entry)
            if part:
                parts.append(part)
        return " ".join(parts).strip()
    if isinstance(value, dict):
        for key in ("content", "text", "caption"):
            part = _flatten_content_text(value.get(key))
            if part:
                return part
    return ""


def _content_item_text(item: Dict[str, Any]) -> str:
    for key in ("text", "table_caption", "image_caption", "code_body", "equation"):
        text = _flatten_content_text(item.get(key))
        if text:
            return text
    table_body = item.get("table_body")
    if isinstance(table_body, str):
        return re.sub(r"\s+", " ", _HTML_TAG_RE.sub(" ", table_body)).strip()
    return ""


def _collect_v2_texts(value: Any) -> List[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        texts: List[str] = []
        for entry in value:
            texts.extend(_collect_v2_texts(entry))
        return texts
    if not isinstance(value, dict):
        return []
    texts = []
    text_keys = {
        "content",
        "text",
        "title_content",
        "paragraph_content",
        "table_caption",
        "image_caption",
        "table_body",
        "code_body",
        "equation",
    }
    for key, entry in value.items():
        if key in {"type", "bbox", "page_idx", "level", "sub_type"}:
            continue
        if key in text_keys and isinstance(entry, str):
            text = _HTML_TAG_RE.sub(" ", entry) if key == "table_body" else entry
            text = re.sub(r"\s+", " ", text).strip()
            if text:
                texts.append(text)
        elif key in text_keys or isinstance(entry, (dict, list)):
            texts.extend(_collect_v2_texts(entry))
    return [text for text in texts if text]


def _normalize_page_match(text: str) -> str:
    text = _HTML_TAG_RE.sub("", str(text or ""))
    text = re.sub(r"^\s*#{1,6}\s+", "", text)
    text = re.sub(r"^\s*[>*+\-\u2022]\s+", "", text)
    return re.sub(r"\s+", "", text)


def _probe_matches_line(line_norm: str, probe: str, *, loose: bool = False) -> bool:
    if not line_norm or not probe:
        return False
    if line_norm == probe or line_norm.startswith(probe):
        return True
    if len(line_norm) >= 4 and probe.startswith(line_norm):
        return True
    if not loose:
        return False
    needle = probe[:32]
    return bool(needle) and (
        needle in line_norm or (len(line_norm) >= 4 and line_norm[:32] in probe)
    )


def _is_skippable_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    return bool(_SKIPPABLE_MARKDOWN_LINE_RE.match(stripped))


def _next_matchable_line(lines: List[str], start: int) -> Optional[int]:
    for index in range(start, len(lines)):
        if not _is_skippable_line(lines[index]):
            return index
    return None


def _page_probes(page_texts: List[str]) -> List[str]:
    probes: List[str] = []
    seen = set()
    for raw_text in page_texts or []:
        probe = _normalize_page_match(raw_text)
        if len(probe) >= 2 and probe not in seen:
            seen.add(probe)
            probes.append(probe)
    return probes


def _match_probe_sequence(
    lines: List[str],
    norm_lines: List[str],
    start: int,
    probes: List[str],
    probe_index: int,
    *,
    loose: bool,
) -> tuple[int, int]:
    """Count consecutive page blocks aligned from ``start`` and return the last line index."""
    matched = 1
    last = start
    position = start + 1
    for probe in probes[probe_index + 1:]:
        next_index = _next_matchable_line(lines, position)
        if next_index is None or not _probe_matches_line(
            norm_lines[next_index], probe, loose=loose,
        ):
            break
        matched += 1
        last = next_index
        position = next_index + 1
    return matched, last


def _select_page_anchor(
    lines: List[str],
    norm_lines: List[str],
    cursor: int,
    probes: List[str],
) -> Optional[tuple[int, int, int]]:
    """Locate a page's first line using consecutive text blocks.

    Returns ``(start_index, last_matched_index, first_matched_probe_index)`` or
    ``None`` when the page is ambiguous or matched too weakly. A non-zero probe
    index means the page's leading blocks were not matched; callers must treat
    the preceding region as an unknown-page gap instead of inheriting the
    previous physical page.
    """
    if not probes:
        return None
    strict_had_candidates = False
    for loose in (False, True):
        best_by_start: Dict[int, tuple[int, int, int]] = {}
        for index in range(cursor, len(lines)):
            if _is_skippable_line(lines[index]):
                continue
            line_norm = norm_lines[index]
            if not line_norm:
                continue
            for probe_index, probe in enumerate(probes):
                if not _probe_matches_line(line_norm, probe, loose=loose):
                    continue
                matched, last = _match_probe_sequence(
                    lines, norm_lines, index, probes, probe_index, loose=loose,
                )
                current = best_by_start.get(index)
                if current is None or (
                    matched > current[0]
                    or (matched == current[0] and probe_index < current[2])
                ):
                    best_by_start[index] = (matched, last, probe_index)
        if best_by_start:
            if not loose:
                strict_had_candidates = True
            max_score = max(score for score, _last, _probe_index in best_by_start.values())
            # Multi-block pages need at least two consecutive blocks so a
            # repeated table-of-contents title cannot capture the marker.
            if len(probes) >= 2 and max_score < 2:
                break
            best_starts = [
                start for start, (score, _last, _probe_index) in best_by_start.items()
                if score == max_score
            ]
            if len(best_starts) == 1:
                start = best_starts[0]
                _score, last, first_probe_index = best_by_start[start]
                return start, last, first_probe_index
            # Ambiguous tie: never guess between two candidate positions.
            break
        if strict_had_candidates:
            break
    return None


def _inject_mineru_page_markers(
    markdown: str,
    page_texts: Dict[int, List[str]],
    *,
    page_number_offset: int = 0,
) -> str:
    """Inject physical page comments into MinerU Markdown using content_list page_idx."""
    if not markdown or not page_texts:
        return markdown
    if _PAGE_MARKER_PRESENT_RE.search(markdown):
        return markdown
    lines = markdown.splitlines()
    if not lines:
        return markdown

    norm_lines = [_normalize_page_match(line) for line in lines]
    insert_before: Dict[int, str] = {}
    insert_after: Dict[int, str] = {}
    anchored_starts: set[int] = set()
    unknown_positions: set[int] = set()
    cursor = 0

    def add_marker(index: int, page_number: int) -> None:
        marker = f"<!-- page:{page_number} -->"
        anchored_starts.add(index)
        if _MARKDOWN_HEADING_RE.match(lines[index]):
            insert_after.setdefault(index, marker)
        else:
            insert_before.setdefault(index, marker)

    def mark_unknown_gap(next_anchor: Optional[int]) -> None:
        target = next((i for i in range(cursor, len(lines)) if lines[i].strip()), None)
        if target is None:
            return
        if next_anchor is not None and target >= next_anchor:
            return
        unknown_positions.add(target)

    pending_unknown = False
    for page_idx in sorted(page_texts):
        page_number = page_idx + 1 + int(page_number_offset)
        probes = _page_probes(page_texts[page_idx])
        if page_idx == 0:
            first_index = next((i for i, line in enumerate(lines) if line.strip()), 0)
            add_marker(first_index, page_number)
            anchor = _select_page_anchor(lines, norm_lines, first_index, probes)
            end = anchor[1] if anchor else first_index
            cursor = max(cursor, end + 1)
            continue
        anchor = _select_page_anchor(lines, norm_lines, cursor, probes)
        if anchor is None:
            pending_unknown = True
            continue
        start_index, last_index, first_probe_index = anchor
        if pending_unknown or first_probe_index > 0:
            mark_unknown_gap(start_index)
            pending_unknown = False
        add_marker(start_index, page_number)
        cursor = max(cursor, last_index + 1)
    if pending_unknown:
        mark_unknown_gap(None)

    for index in sorted(unknown_positions):
        if index in anchored_starts:
            continue
        if _MARKDOWN_HEADING_RE.match(lines[index]):
            insert_after.setdefault(index, _UNKNOWN_PAGE_MARKER)
        else:
            insert_before.setdefault(index, _UNKNOWN_PAGE_MARKER)

    if not insert_before and not insert_after:
        return markdown
    output: List[str] = []
    for index, line in enumerate(lines):
        before = insert_before.get(index)
        if before:
            output.extend([before, ""])
        output.append(line)
        after = insert_after.get(index)
        if after:
            output.extend(["", after])
    result = "\n".join(output)
    if markdown.endswith("\n") and not result.endswith("\n"):
        result += "\n"
    return result


def _find_markdown_name(archive: zipfile.ZipFile) -> str:
    names = archive.namelist()
    for name in names:
        if name.endswith("full.md"):
            return name
    for name in names:
        if name.lower().endswith(".md"):
            return name
    raise RuntimeError("MinerU result zip does not contain a Markdown file.")


def _auth_headers() -> Dict[str, str]:
    from bid_agent.services.mineru_config import _token
    token = _token() or os.getenv("MINERU_TOKEN")
    if not token:
        raise ValueError("Please set MINERU_API_TOKEN in .env before calling MinerU.")
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }


def _json_response(response: requests.Response) -> Dict[str, Any]:
    try:
        result = response.json()
    except ValueError as exc:
        raise RuntimeError(
            f"MinerU returned non-JSON response: status={response.status_code}, "
            f"body={response.text[:500]}"
        ) from exc

    if response.status_code != 200 or result.get("code") != 0:
        raise RuntimeError(
            f"MinerU API error: status={response.status_code}, "
            f"code={result.get('code')}, msg={result.get('msg')}"
        )
    return result


def _request_timeout() -> int:
    from bid_agent.services.mineru_config import _timeout
    return _timeout()
