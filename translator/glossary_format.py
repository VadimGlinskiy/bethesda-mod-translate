# -*- coding: utf-8 -*-
"""Pure glossary entry merging, markdown serialization/parsing, and admission helpers."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict

from translator.text_utils import norm_text

_GLOSSARY_EET_REF = re.compile(r'\[\[EETREF_[0-9A-Fa-f]+\]\]')
_AUTO_GLOSSARY_SOURCES = {'entity_output', 'existing_translation', 'tm', 'bdd'}


def _has_technical_glossary_text(value: object) -> bool:
    text = str(value or '')
    return '\ufffd' in text or bool(_GLOSSARY_EET_REF.search(text))


def _is_automatic_glossary_entry(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    sources = item.get('sources', [])
    if not isinstance(sources, list) or not sources:
        return False
    source_set = {str(source) for source in sources}
    return bool(source_set & _AUTO_GLOSSARY_SOURCES) and source_set <= _AUTO_GLOSSARY_SOURCES


def _is_automatic_technical_entry(item: object) -> bool:
    if not _is_automatic_glossary_entry(item):
        return False
    return any(
        _has_technical_glossary_text(item.get(field)) for field in ('orig', 'ru')
    )


def _merge_glossary_entries(
    existing: dict,
    generated: dict,
    changed_indices: set[int] | None = None,
) -> tuple[dict, set[str]]:
    """Reconcile automatic terms while preserving manually added glossary entries."""
    merged = dict(existing)
    updated_keys: set[str] = set()
    for key, previous in list(merged.items()):
        if _is_automatic_technical_entry(previous) or (
            _is_automatic_glossary_entry(previous)
            and key not in generated
        ):
            del merged[key]
            updated_keys.add(key)
    for key, candidate in generated.items():
        if _has_technical_glossary_text(candidate.get('orig')) or _has_technical_glossary_text(candidate.get('ru')):
            continue
        candidate_indices = {int(idx) for idx in candidate.get('indices', [])}
        is_selected = changed_indices is None or bool(candidate_indices & changed_indices)
        previous = merged.get(key)
        if previous is None:
            if is_selected:
                merged[key] = candidate
                updated_keys.add(key)
            continue
        if not isinstance(previous, dict) or not is_selected:
            continue
        if 'entity_output' not in candidate.get('sources', []):
            continue
        updated = {**previous, **candidate}
        if updated != previous:
            merged[key] = updated
            updated_keys.add(key)
    return merged, updated_keys


def _glossary_markdown_entry(item: dict) -> str:
    sex = f" [{item.get('sex')}]" if item.get('sex') else ''
    source = ', '.join(item.get('sources', []))
    orig = _escape_glossary_markdown_text(item.get('orig', ''))
    translation = _escape_glossary_markdown_text(item.get('ru', ''))
    return f"- [{item.get('grup', '')}] {orig}{sex} -> {translation} ({source})"


def _escape_glossary_markdown_text(value: object) -> str:
    return str(value or '').replace('\\', '\\\\').replace('\r', '\\r').replace('\n', '\\n')


def _unescape_glossary_markdown_text(value: str) -> str:
    result: list[str] = []
    index = 0
    while index < len(value):
        if value[index] == '\\' and index + 1 < len(value):
            escaped = value[index + 1]
            if escaped == 'n':
                result.append('\n')
            elif escaped == 'r':
                result.append('\r')
            elif escaped == '\\':
                result.append('\\')
            else:
                result.extend(('\\', escaped))
            index += 2
        else:
            result.append(value[index])
            index += 1
    return ''.join(result)


def _glossary_markdown_entry_ranges(lines: list[str]) -> list[tuple[int, int, str]]:
    ranges: list[tuple[int, int, str]] = []
    index = 0
    while index < len(lines):
        if not lines[index].startswith('- ['):
            index += 1
            continue
        end = index
        while end + 1 < len(lines) and lines[end + 1].strip() and not lines[end + 1].startswith(('- [', '## ')):
            block = '\n'.join(lines[index:end + 1])
            complete = ' -> ' in block and re.search(r'\s\([^()\n]*\)$', lines[end]) is not None
            if complete:
                break
            end += 1
        ranges.append((index, end, '\n'.join(lines[index:end + 1])))
        index = end + 1
    return ranges


def _glossary_markdown_key(line: str) -> str | None:
    if not line.startswith('- [') or '] ' not in line or ' -> ' not in line:
        return None
    _, term_and_translation = line[3:].split('] ', 1)
    term = term_and_translation.split(' -> ', 1)[0].strip()
    term = _unescape_glossary_markdown_text(term)
    term = re.sub(r'\s+\[[МЖ]\]$', '', term)
    if not term:
        return None
    return norm_text(term).casefold()


def _glossary_entries_from_markdown(markdown: str) -> dict:
    entries = {}
    lines = markdown.splitlines()
    for _, _, line in _glossary_markdown_entry_ranges(lines):
        if '] ' not in line or ' -> ' not in line:
            continue
        group, term_and_translation = line[3:].split('] ', 1)
        term, translation_and_source = term_and_translation.split(' -> ', 1)
        translation, source_text = translation_and_source.rsplit(' (', 1) if ' (' in translation_and_source else (translation_and_source, '')
        if source_text.endswith(')'):
            source_text = source_text[:-1]
        term = _unescape_glossary_markdown_text(term.strip())
        translation = _unescape_glossary_markdown_text(translation.strip())
        sex_match = re.search(r'\s+\[([МЖ])\]$', term)
        sex = sex_match.group(1) if sex_match else ''
        orig = re.sub(r'\s+\[[МЖ]\]$', '', term).strip()
        if not orig:
            continue
        key = norm_text(orig).casefold()
        entries[key] = {
            'orig': orig,
            'ru': translation.strip(),
            'grup': group,
            'sex': sex,
            'indices': [],
            'sources': [source.strip() for source in source_text.split(',') if source.strip()],
        }
    return entries


def _render_glossary_conflicts(conflicts: list[dict]) -> list[str]:
    if not conflicts:
        return []
    lines = [
        '## Conflicts and homonyms',
        '',
        'These terms are excluded from the locked glossary when translations disagree.',
    ]
    for conflict in conflicts:
        if conflict['kind'] == 'translation_conflict':
            variants = '; '.join(
                f"{item['ru']} at idx {','.join(str(row['idx']) for row in item['records'])}"
                for item in conflict['variants']
            )
            lines.append(f"- {conflict['term']}: translation conflict — {variants}")
        else:
            places = ', '.join(
                f"idx {row['idx']} {row['grup']}.{row['edid']}"
                for item in conflict['variants'] for row in item['records']
            )
            lines.append(f"- {conflict['term']}: homonym — {places}")
    return lines


def _refresh_glossary_conflict_section(markdown: str, conflicts: list[dict] | None) -> str:
    if conflicts is None:
        return markdown
    lines = markdown.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith('## Conflicts and homonyms')), None)
    end = None
    if start is not None:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith('## ')), len(lines))
    rendered = _render_glossary_conflicts(conflicts)
    if start is not None:
        replacement = rendered + ([''] if rendered and end is not None and end < len(lines) else [])
        lines[start:end] = replacement
    elif rendered:
        insertion = next((i for i, line in enumerate(lines) if line.startswith('## ')), len(lines))
        prefix = [''] if insertion > 0 and lines[insertion - 1].strip() else []
        suffix = [''] if insertion < len(lines) else []
        lines[insertion:insertion] = prefix + rendered + suffix
    return '\n'.join(lines).rstrip() + '\n'


def _merge_glossary_markdown(
    existing_markdown: str | None,
    glossary: dict,
    changed_keys: set[str],
    conflicts: list[dict] | None = None,
) -> str:
    if existing_markdown is None:
        lines = ['# Mod Master Glossary', '']
        lines.extend(
            _glossary_markdown_entry(item)
            for item in sorted(glossary.values(), key=lambda row: (row.get('grup', ''), row.get('orig', '')))
        )
        if conflicts:
            lines.extend([''] + _render_glossary_conflicts(conflicts))
        return '\n'.join(lines) + '\n'

    lines = existing_markdown.splitlines()
    entry_ranges = _glossary_markdown_entry_ranges(lines)
    replacements: dict[int, tuple[int, list[str]]] = {}
    new_entries: list[str] = []
    for start, end, block in entry_ranges:
        if end > start:
            parsed = _glossary_entries_from_markdown(block)
            if parsed:
                key = next(iter(parsed))
                item = glossary.get(key)
                if item is not None:
                    replacements[start] = (end, [_glossary_markdown_entry(item)])
    for key in sorted(changed_keys):
        item = glossary.get(key)
        matching_range = next((row for row in entry_ranges if _glossary_markdown_key(row[2]) == key), None)
        if matching_range is None:
            if item is not None:
                new_entries.append(_glossary_markdown_entry(item))
        else:
            start, end, _ = matching_range
            replacements[start] = (end, [_glossary_markdown_entry(item)] if item is not None else [])
    merged_lines: list[str] = []
    index = 0
    while index < len(lines):
        replacement = replacements.get(index)
        if replacement is not None:
            end, replacement_lines = replacement
            merged_lines.extend(replacement_lines)
            index = end + 1
        else:
            merged_lines.append(lines[index])
            index += 1
    lines = merged_lines
    if new_entries:
        insertion = next((i for i, line in enumerate(lines) if line.startswith('## Conflicts and homonyms')), len(lines))
        if insertion > 0 and lines[insertion - 1].strip():
            lines.insert(insertion, '')
            insertion += 1
        lines[insertion:insertion] = new_entries
    return _refresh_glossary_conflict_section('\n'.join(lines), conflicts)


def _glossary_context(grup: str, champ: str, sex: str = '', scope: str = '') -> dict:
    return {
        'grup': str(grup or '').strip().upper(),
        'champ': str(champ or '').strip().upper(),
        'sex': str(sex or '').strip().upper(),
        'scope': str(scope or '').strip(),
    }


def _glossary_context_key(context: dict) -> tuple[str, str, str, str]:
    return tuple(str(context.get(key) or '') for key in ('grup', 'champ', 'sex', 'scope'))


def _glossary_context_has_decision(decision: dict, context: dict) -> bool:
    decided = decision.get('context') or {}
    return all(
        not decided.get(key) or decided.get(key) == '*' or decided.get(key) == context.get(key)
        for key in ('grup', 'champ', 'sex', 'scope')
    )


def _glossary_variants(records: list[dict]) -> list[dict]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for record in records:
        grouped[' '.join(norm_text(str(record.get('ru') or '')).casefold().split())].append(record)
    variants = []
    for normalized, rows in sorted(grouped.items()):
        variants.append({
            'ru': rows[0].get('ru', ''),
            'records': [
                {key: row.get(key) for key in (
                    'idx', 'grup', 'champ', 'edid', 'index', 'sex', 'status', 'source', 'source_file', 'source_evidence',
                    'object_clue'
                )}
                for row in rows
            ],
        })
    return variants


def _glossary_output_key(normalized: str, context: dict, multiple: bool) -> str:
    if not multiple:
        return normalized
    payload = json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    suffix = hashlib.sha256(payload.encode('utf-8')).hexdigest()[:10]
    return f'{normalized}::context:{suffix}'


def _glossary_safe_pair(original: str, translation: str) -> bool:
    if not original.strip() or not translation.strip():
        return False
    if _has_technical_glossary_text(original) or _has_technical_glossary_text(translation):
        return False
    normalized_original = ' '.join(norm_text(original).casefold().split())
    normalized_translation = ' '.join(norm_text(translation).casefold().split())
    if normalized_original == normalized_translation:
        # A short code can legitimately survive translation. Plain Latin words and
        # phrases copied unchanged from the source remain unverified identities.
        code_like = bool(re.fullmatch(r'[A-Za-z]{1,4}\d{1,5}', original.strip()))
        if not code_like and (len(original.strip()) > 3 or ' ' in original.strip()):
            return False
    return True


def _glossary_source_admitted(source_kind: str, status: str) -> bool:
    status = str(status or '').strip()
    if source_kind in {'entity_output', 'validated_output', 'status_fix_output', 'manual_output', 'manual_review', 'validated_state'}:
        return True
    if source_kind == 'duplicate_reference':
        return True
    if source_kind in {'bdd', 'tm'}:
        # Auto matches can be candidates for fresh untranslated records. They do
        # not validate legacy imported/draft translations by themselves.
        return status not in {'50', '52', '80', '98', '99', '-1'}
    # Existing TRADUIT text without an accepted output is trusted only for the
    # final human-validation status. STATUS 52 has an explicit fail-closed rule.
    return status == '99'
