"""Lossless parsing of EET exports containing XML 1.0-invalid character references."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

# Reserved internal token; its payload is the exact ASCII spelling of the reference.
REF_TOKEN_PATTERN = r'\[\[EETREF_([0-9a-f]+)\]\]'
REF_TOKEN_RE = re.compile(REF_TOKEN_PATTERN)
_PREFIX = '[[EETREF_'
_NUM_REF = re.compile(rb'&#(?:x[0-9a-fA-F]+|[0-9]+);')
_PROTECTED = re.compile(rb'<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>', re.S)


def _invalid(match: re.Match[bytes]) -> bool:
    value = match.group()[2:-1]
    number = int(value[1:], 16) if value.startswith(b'x') else int(value)
    return not (number in (9, 10, 13) or 0x20 <= number <= 0xD7FF
                or 0xE000 <= number <= 0xFFFD or 0x10000 <= number <= 0x10FFFF)


def _transform(raw: bytes, replacement) -> bytes:
    parts, pos = [], 0
    for part in _PROTECTED.finditer(raw):
        parts.append(_NUM_REF.sub(replacement, raw[pos:part.start()]))
        parts.append(part.group())
        pos = part.end()
    parts.append(_NUM_REF.sub(replacement, raw[pos:]))
    return b''.join(parts)


def parse_bytes(raw: bytes) -> ET.Element:
    try:
        root = ET.fromstring(raw)
        for element in root.iter():
            if any(_PREFIX in v for v in [element.text, element.tail, *element.attrib.values()] if v is not None):
                raise ET.ParseError('Input contains reserved EET reference marker')
        return root
    except ET.ParseError as original:
        refs = [m for m in _NUM_REF.finditer(raw) if _invalid(m)]
        if not refs:
            raise original
        # DTDs can define entities and change lexical contexts. Fail closed.
        if re.search(rb'<!DOCTYPE\b', raw, re.I):
            raise ET.ParseError('EET control references in documents with a DTD are unsupported') from original
        baseline = _transform(raw, lambda m: b'&amp;' + m.group()[1:] if _invalid(m) else m.group())
        root = ET.fromstring(baseline)
        for element in root.iter():
            values = [element.text, element.tail, *element.attrib.values()]
            if any(_PREFIX in v for v in values if v is not None):
                raise ET.ParseError('Input contains reserved EET reference marker')
        transformed = _transform(raw, lambda m: (b'[[EETREF_' + m.group().hex().encode('ascii') + b']]') if _invalid(m) else m.group())
        return ET.fromstring(transformed)


def parse_file(path: Path) -> ET.Element:
    return parse_bytes(Path(path).read_bytes())


def escape_translation(text: str) -> str:
    """Escape ordinary text while restoring only validated internal reference tokens."""
    parts, pos = [], 0
    for match in REF_TOKEN_RE.finditer(text):
        parts.append(escape(text[pos:match.start()]))
        try:
            ref = bytes.fromhex(match.group(1))
        except ValueError as exc:
            raise ValueError('Malformed EET reference marker') from exc
        found = _NUM_REF.fullmatch(ref)
        if found is None or not _invalid(found):
            raise ValueError('Invalid EET reference marker')
        parts.append(ref.decode('ascii'))
        pos = match.end()
    parts.append(escape(text[pos:]))
    if _PREFIX in ''.join(parts):
        raise ValueError('Malformed EET reference marker')
    return ''.join(parts)


def has_invalid_references(raw: bytes) -> bool:
    return any(_invalid(m) for m in _NUM_REF.finditer(raw))
