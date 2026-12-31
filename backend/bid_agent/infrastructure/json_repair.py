"""Lightweight JSON extraction and repair for LLM chat outputs."""
from __future__ import annotations

import json
import re
from typing import Any, Callable


class JsonRepairError(ValueError):
    """Raised when no repair strategy yields valid JSON."""


_PAIRS = {'{': '}', '[': ']'}
_CLOSERS = {value: key for key, value in _PAIRS.items()}


def extract_json_text(text: str) -> str:
    if not text or not text.strip():
        return text or ''
    cleaned = re.sub(r'<think.*?</think\s*>', '', text, flags=re.DOTALL | re.IGNORECASE)
    fenced = re.search(r'```(?:json)?\s*\n?(.*?)\n?\s*```', cleaned, re.DOTALL | re.IGNORECASE)
    if fenced:
        return fenced.group(1).strip()
    return cleaned.strip()


def _balanced_candidates(text: str) -> list[str]:
    """Return balanced {...}/[...] spans ignoring brackets inside double-quoted strings.

    Longer outer spans come first so a complete outer object is preferred over a
    nested fragment, while unmatched prose brackets never suppress a valid inner
    object.
    """
    spans: list[tuple[int, int, str]] = []
    stack: list[tuple[str, int]] = []
    in_string = False
    escape = False
    for index, char in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif char == '\\':
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in _PAIRS:
            stack.append((char, index))
        elif char in _CLOSERS and stack:
            expected_open = _CLOSERS[char]
            if stack[-1][0] == expected_open:
                _open_char, start = stack.pop()
                spans.append((-(index + 1 - start), start, text[start:index + 1]))
            elif any(opener == expected_open for opener, _ in stack):
                while stack and stack[-1][0] != expected_open:
                    stack.pop()
                _open_char, start = stack.pop()
                spans.append((-(index + 1 - start), start, text[start:index + 1]))
    spans.sort(key=lambda item: (item[0], item[1]))
    result: list[str] = []
    seen: set[str] = set()
    for _neg_len, _start, span in spans:
        if span not in seen:
            seen.add(span)
            result.append(span)
    return result


def _closing_suffix(fragment: str) -> str:
    """Compute closing quote and closing brackets needed by ``fragment``."""
    stack: list[str] = []
    in_string = False
    escape = False
    for ch in fragment:
        if in_string:
            if escape:
                escape = False
            elif ch == '\\':
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in _PAIRS:
            stack.append(ch)
        elif ch in _CLOSERS and stack and stack[-1] == _CLOSERS[ch]:
            stack.pop()
    quote = '"' if in_string else ''
    return quote + ''.join(_PAIRS[ch] for ch in reversed(stack))


def _unclosed_start_positions(text: str) -> list[int]:
    """Offsets of brackets still unclosed after scanning (outermost stack bottom first)."""
    stack: list[tuple[str, int]] = []
    in_string = False
    escape = False
    for index, ch in enumerate(text or ''):
        if in_string:
            if escape:
                escape = False
            elif ch == '\\':
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in _PAIRS:
            stack.append((ch, index))
        elif ch in _CLOSERS and stack and stack[-1][0] == _CLOSERS[ch]:
            stack.pop()
    return [pos for _ch, pos in stack]


def _truncation_candidates(text: str, limit: int = 8) -> list[str]:
    """Close unterminated strings/brackets for truncated model JSON proposals.

    Every proposal must still pass strict ``json.loads`` before being accepted.
    """
    proposals: list[str] = []
    starts = _unclosed_start_positions(text)[:limit]
    for start in starts:
        frag = text[start:]
        suffix_all = _closing_suffix(frag)
        if suffix_all in ('', '"'):
            continue
        # Find the last comma that sits outside string literals at this prefix.
        last_comma = -1
        in_string = False
        escape = False
        for pos, ch in enumerate(frag):
            if in_string:
                if escape:
                    escape = False
                elif ch == '\\':
                    escape = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == ',':
                last_comma = pos
        cut = frag[:last_comma].rstrip() if last_comma >= 0 else ''
        raw_bases = [frag, cut] if cut else [frag]
        local_seen: set[str] = set()
        for base in raw_bases:
            stripped = base.rstrip().rstrip(',')
            if not stripped:
                continue
            closed = stripped + _closing_suffix(stripped)
            for variant in (closed, _strip_trailing_commas(closed)):
                if variant and variant not in local_seen:
                    local_seen.add(variant)
                    proposals.append(variant)
    return proposals


def _strip_trailing_commas(text: str) -> str:
    """Remove commas immediately before a closing bracket outside strings."""
    out: list[str] = []
    in_string = False
    escape = False
    for ch in text:
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == '\\':
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            continue
        if ch in '}]':
            while out and out[-1] in ' \t\r\n':
                out.pop()
            if out and out[-1] == ',':
                out.pop()
        out.append(ch)
    return ''.join(out)


def _repair_invalid_escapes(text: str) -> str:
    return re.sub(r'\\([.#$&*+<>?@^`|~])', r'\1', text)


def _variants(candidate: str) -> list[str]:
    escaped = _repair_invalid_escapes(candidate)
    variants = [
        candidate,
        _strip_trailing_commas(candidate),
        escaped,
        _strip_trailing_commas(escaped),
    ]
    unique: list[str] = []
    for variant in variants:
        if variant and variant not in unique:
            unique.append(variant)
    return unique


def _try_parse(text: str) -> Any | None:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def repair_json(
    raw_text: str,
    *,
    repair_chat_fn: Callable[[str], str] | None = None,
    max_llm_attempts: int = 1,
) -> Any:
    """Parse model output into dict/list with deterministic repairs, optional LLM fallback."""
    text = extract_json_text(raw_text)
    parsed = _try_parse(text)
    if parsed is not None:
        return parsed

    balanced = _balanced_candidates(text)
    truncation = _truncation_candidates(text)
    stripped = (text or '').lstrip()
    if stripped.startswith(('{', '[')):
        # Bare JSON payload (possibly cut off by max_tokens): keep the outer object
        # complete before falling back to isolated inner fragments.
        head = []
        first_offset = text.index(stripped[0])
        for span in balanced:
            if text.find(span) == first_offset:
                head.append(span)
                break
        candidates = [text, *head, *truncation, *balanced]
    else:
        candidates = [text, *balanced, *truncation]

    seen: set[str] = set()
    for candidate in candidates:
        for variant in _variants(candidate):
            if not variant or variant in seen:
                continue
            seen.add(variant)
            parsed = _try_parse(variant)
            if parsed is not None:
                return parsed

    last_error = 'unable to parse JSON'
    if repair_chat_fn and max_llm_attempts > 0:
        for _ in range(max_llm_attempts):
            repaired = repair_chat_fn(
                '请把下面内容修复为合法 JSON，只输出 JSON，不要解释：\n'
                + text[:12000]
            )
            repaired_text = extract_json_text(repaired)
            parsed = _try_parse(repaired_text)
            if parsed is not None:
                return parsed
            for candidate in _balanced_candidates(repaired_text):
                parsed = _try_parse(candidate)
                if parsed is not None:
                    return parsed
            last_error = 'LLM repair did not yield valid JSON'

    raise JsonRepairError(last_error)
