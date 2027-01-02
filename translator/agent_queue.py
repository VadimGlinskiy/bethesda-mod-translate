"""File-based agent task queue: next-task, submit-task, and progress --json (A1-A3, FR-03a)."""
from __future__ import annotations

from translator.eet_xml import parse_file as _parse_eet_xml
from translator.profanity import contains_explicit_profanity

import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from translator.book_split import (
    detect_unsplitable_literary_form,
    extract_book_metadata,
    head_sentences,
    split_book_prose,
    tail_sentences,
)
from translator.state import LeaseConflictError, ProjectState, TaskConflictError
from translator.transport import (
    detect_transport_corruption,
    loads_strict_json,
    normalize_prose_outside_markers,
    protect_text,
    restore_text,
)

BASE_1C_RULES = (
    'EN->RU (Skyrim RU, 1C-SoftClub, UTF-8). Переведи только targets; context только для чтения. '
    'Сохрани смысл, числа, отрицания и все маркеры ([[T0]], [[P1]]) в том же порядке. '
    'Без ё/Ё/—/–/… и пробелов перед !/?. '
    'Ответ: JSON {"task_id":"<id>","translations":{"1":"..."}}.'
)


def build_base_rules(tool) -> str:
    game_label = getattr(tool, 'GAME_LABEL', 'Skyrim RU (1C-SoftClub)')
    enc = 'cp1251' if getattr(tool, 'CP1251', False) else 'UTF-8'
    forb = getattr(tool, 'FORBIDDEN_GLYPHS', set('ёЁ—–…'))
    forb_str = ''.join(sorted(forb)) if forb else ''
    glyph_clause = f'Без {forb_str} и пробелов перед !/?. ' if forb_str else 'Без пробелов перед !/?. '
    return (
        f'EN->RU ({game_label}, {enc}). Переведи только targets; context только для чтения. '
        f'Сохрани смысл, числа, отрицания и все маркеры ([[T0]], [[P1]]) в том же порядке. '
        f'{glyph_clause}'
        'Не используй русскую обсценную лексику. Если оригинал грубый, передай силу разговорно, без мата. '
        'Ответ: JSON {"task_id":"<id>","dispatch_id":"<dispatch_id>","project_id":"<project_id>","translations":{"1":"..."}}.'
    )

KIND_RULES = {
    'status_review': 'Проверь старый перевод (STATUS=80/98) и верни исправленный 1C-вариант.',
    'entity': 'Названия сущностей, локаций, предметов и имен в стиле 1С.',
    'script': 'Только текст сообщений/кнопок скрипта; формат и маркеры без изменений.',
    'quest': 'Журнал квеста: строго нейтральный род игрока, стиль 1С.',
    'book': 'Книга: литературный русский 1С, маркеры HTML-тегов 1-в-1.',
    'dialogue': 'Диалог: на «ты» (если не группа), нейтральный род игрока, учитывай говорящего.',
    'manual': 'Особое поле: сохрани маркеры и формат.',
}

_GLOSSARY_LOOKUP_CACHE: dict[
    tuple,
    tuple[
        list[dict[str, Any]],
        dict[str, list[dict[str, Any]]],
        dict[str, list[dict[str, Any]]],
        dict[str, set[str]],
    ],
] = {}
_GLOSSARY_LOOKUP_INDEX_SCHEMA = 1


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _glossary_lookup_source_fingerprint(paths: list[Path | None]) -> str:
    digest = hashlib.sha256()
    for path in paths:
        if path is None or not path.is_file():
            digest.update(b'missing\0')
            if path is not None:
                digest.update(str(path.resolve()).encode('utf-8'))
            digest.update(b'\0')
            continue
        digest.update(str(path.resolve()).encode('utf-8'))
        digest.update(b'\0')
        with path.open('rb') as stream:
            while True:
                block = stream.read(1024 * 1024)
                if not block:
                    break
                digest.update(block)
        digest.update(b'\0')
    return digest.hexdigest()


def _save_glossary_lookup_index(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + '\n',
            encoding='utf-8',
        )
        temporary.replace(path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _extract_chunk_expected_indices(work_dir: Path, chunk_name: str) -> list[int]:
    chunks_dir = work_dir / 'chunks'
    for candidate in (
        chunks_dir / f'{chunk_name}.keys.json',
        chunks_dir / f'{chunk_name}.meta.json',
        chunks_dir / f'{chunk_name}.json',
    ):
        if not candidate.is_file():
            continue
        try:
            raw = json.loads(candidate.read_text(encoding='utf-8'))
            if isinstance(raw, list):
                out = []
                for item in raw:
                    if isinstance(item, dict) and str(item.get('idx', '')).isdecimal():
                        out.append(int(item['idx']))
                    elif str(item).isdecimal():
                        out.append(int(item))
                if out:
                    return sorted(set(out))
            elif isinstance(raw, dict):
                out = [int(k) for k in raw.keys() if str(k).isdecimal()]
                if out:
                    return sorted(set(out))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, ValueError):
            pass
    txt_path = chunks_dir / f'{chunk_name}.txt'
    if txt_path.is_file():
        try:
            indices: list[int] = []
            for line in txt_path.read_text(encoding='utf-8').splitlines():
                m = re.match(r'^\[(\d+)\](?:\s|:)', line)
                if m:
                    indices.append(int(m.group(1)))
            if indices:
                return sorted(set(indices))
        except (OSError, UnicodeDecodeError, ValueError):
            pass
    return []


def _auto_migrate_legacy_work(tool, work_dir: Path, manifest: dict, esps: list) -> tuple[dict, dict]:
    """Upgrade a legacy work/ directory (missing output_registry.json / state/) without losing any out/*.json work."""
    backup = work_dir / 'orig_backup.xml'
    source_sha = str(manifest.get('source_xml_sha256') or '').strip()
    if not source_sha:
        source_sha = hashlib.sha256(backup.read_bytes()).hexdigest()
        manifest['source_xml_sha256'] = source_sha

    def _keys_from_out_json(rel: str) -> list[int]:
        p = work_dir / Path(rel)
        if not p.is_file():
            return []
        try:
            data = json.loads(p.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                return sorted(int(k) for k in data.keys() if str(k).isdecimal())
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, ValueError):
            pass
        return []

    status_indices: list[int] = []
    si_path = work_dir / 'status_issues.json'
    if si_path.is_file():
        try:
            rows = json.loads(si_path.read_text(encoding='utf-8'))
            if isinstance(rows, list):
                status_indices = sorted(
                    int(r['idx']) for r in rows
                    if isinstance(r, dict) and str(r.get('idx', '')).isdecimal()
                )
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, ValueError):
            status_indices = []

    bdd_indices = _keys_from_out_json('out/_bdd_auto.json')
    tm_indices = _keys_from_out_json('out/_tm_auto.json')
    update_indices = _keys_from_out_json('out/_update_auto.json')

    outputs: dict[str, dict[str, Any]] = {
        'out/_bdd_auto.json': {'kind': 'bdd_auto', 'expected_indices': bdd_indices, 'required': True, 'allow_partial': True},
        'out/_tm_auto.json': {'kind': 'tm_auto', 'expected_indices': tm_indices, 'required': True, 'allow_partial': True},
        'out/status_fixes.json': {'kind': 'status_fixes', 'expected_indices': status_indices, 'required': False, 'allow_partial': True},
        'out/manual.json': {'kind': 'manual', 'expected_indices': [], 'required': False, 'allow_partial': True},
    }
    if update_indices or (work_dir / 'out' / '_update_auto.json').is_file():
        outputs['out/_update_auto.json'] = {'kind': 'update_auto', 'expected_indices': update_indices, 'required': True, 'allow_partial': True}

    all_required: set[int] = set(bdd_indices) | set(tm_indices) | set(update_indices) | set(status_indices)
    for chunk_name, chunk_info in manifest.get('chunks', {}).items():
        if not isinstance(chunk_info, dict):
            continue
        expected = _extract_chunk_expected_indices(work_dir, chunk_name)
        rel = f'out/{chunk_name}.json'
        outputs[rel] = {
            'kind': str(chunk_info.get('type') or 'entity'),
            'expected_indices': expected,
            'required': True,
            'allow_partial': False,
        }
        all_required.update(expected)

    if not isinstance(manifest.get('translation_plan'), dict):
        manifest['translation_plan'] = {
            'required_indices': sorted(all_required),
            'uncovered_fields': [],
        }

    mod_xml_str = str(manifest.get('mod_xml') or '')
    registry = {
        'schema_version': 1,
        'project': {
            'mod_xml': mod_xml_str,
            'source_xml_sha256': source_sha,
            'total_esps': len(esps),
        },
        'outputs': outputs,
    }

    reg_path = work_dir / 'output_registry.json'
    tool._write_json_atomic(reg_path, registry)
    manifest['output_registry'] = {
        'path': reg_path.name,
        'sha256': hashlib.sha256(reg_path.read_bytes()).hexdigest(),
    }
    tool._write_json_atomic(work_dir / 'manifest.json', manifest)

    # Seed state/project.sqlite with any already-valid translations from existing out/*.json (never overwrites out/)
    state = ProjectState(work_dir)
    state.init_schema(source_xml_sha256=source_sha, mod_xml=mod_xml_str, total_esps=len(esps))
    seeded: dict[int, dict[str, Any]] = {}
    for rel, spec in outputs.items():
        if rel in ('out/_bdd_auto.json', 'out/_tm_auto.json', 'out/_update_auto.json'):
            continue
        p = work_dir / Path(rel)
        if not p.is_file():
            continue
        try:
            raw = json.loads(p.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        chunk_label = Path(rel).stem
        expected_set = set(spec.get('expected_indices') or [])
        for k, val in raw.items():
            if not str(k).isdecimal() or not isinstance(val, str) or not val.strip():
                continue
            idx = int(k)
            if idx < 0 or idx >= len(esps):
                continue
            if expected_set and idx not in expected_set:
                continue
            rec_errors, rec_warnings = tool._validate_record_translation(esps[idx], val)
            if rec_errors:
                continue
            orig_text = esps[idx].findtext('ORIGINAL') or ''
            seeded[idx] = {
                'chunk': chunk_label,
                'output_rel': rel,
                'orig_sha256': _sha256_text(orig_text),
                'translation': val,
                'warnings': rec_warnings,
            }
    if seeded:
        state.record_task_submission(
            task_id='legacy_migration_seed',
            accepted=seeded,
            rejected={},
            close_task=True,
            response_sha256=_sha256_text(f'legacy:{len(seeded)}'),
        )
    print(
        f'[auto-migrated legacy work {work_dir.name}: created output_registry.json + state/project.sqlite, preserved {len(seeded)} translations]',
        file=sys.stderr,
    )
    return manifest, registry


_ESPS_CACHE_SCHEMA = 1


def _serialize_esp_element(elem: ET.Element) -> dict[str, Any]:
    if elem.attrib:
        return {'xml': ET.tostring(elem, encoding='unicode')}
    children: list[list[str | None]] = []
    for child in elem:
        if len(child) or child.attrib:
            return {'xml': ET.tostring(elem, encoding='unicode')}
        children.append([child.tag, child.text])
    return {'c': children}


def _deserialize_esp_element(row: Any) -> ET.Element:
    if not isinstance(row, dict):
        raise ValueError('invalid esp cache entry')
    if 'xml' in row:
        return ET.fromstring(row['xml'])
    children = row.get('c')
    if not isinstance(children, list):
        raise ValueError('invalid esp cache children')
    elem = ET.Element('ESP')
    for item in children:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError('invalid esp cache child')
        tag, text = item
        child = ET.SubElement(elem, tag)
        child.text = text
    return elem


def _load_esps_cached(work_dir: Path, backup: Path, source_sha: str) -> list[ET.Element]:
    cache_path = work_dir / 'state' / 'esps_cache.json'
    st = backup.stat()
    size = int(st.st_size)
    mtime_ns = int(st.st_mtime_ns)

    if cache_path.is_file():
        try:
            payload = json.loads(cache_path.read_text(encoding='utf-8'))
            if (
                isinstance(payload, dict)
                and payload.get('schema_version') == _ESPS_CACHE_SCHEMA
                and payload.get('source_xml_sha256') == source_sha
                and payload.get('size') == size
                and payload.get('mtime_ns') == mtime_ns
                and isinstance(payload.get('esps'), list)
            ):
                return [_deserialize_esp_element(row) for row in payload['esps']]
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ET.ParseError, ValueError):
            pass

    esps = _parse_eet_xml(backup).findall('ESP')
    try:
        cache_payload = {
            'schema_version': _ESPS_CACHE_SCHEMA,
            'source_xml_sha256': source_sha,
            'size': size,
            'mtime_ns': mtime_ns,
            'esps': [_serialize_esp_element(elem) for elem in esps],
        }
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = cache_path.with_name(f'{cache_path.name}.{uuid.uuid4().hex}.tmp')
        try:
            tmp_path.write_text(
                json.dumps(cache_payload, ensure_ascii=False, separators=(',', ':')),
                encoding='utf-8',
            )
            tmp_path.replace(cache_path)
        finally:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass
    except OSError:
        pass
    return esps


def _load_project_context(tool, work_dir: Path) -> tuple[dict, dict, list]:
    manifest_path = work_dir / 'manifest.json'
    if not manifest_path.is_file():
        tool._modern_fail(6, f'INCOMPATIBLE WORK: project manifest is missing: {manifest_path}')
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as ex:
        tool._modern_fail(6, f'INCOMPATIBLE WORK: cannot read manifest {manifest_path}: {ex}')
    if not isinstance(manifest, dict) or not isinstance(manifest.get('chunks'), dict):
        tool._modern_fail(6, f'INCOMPATIBLE WORK: manifest has no valid chunk plan: {manifest_path}')
    backup = work_dir / 'orig_backup.xml'
    source_sha = str(manifest.get('source_xml_sha256') or '')
    try:
        esps = _load_esps_cached(work_dir, backup, source_sha)
    except (OSError, ET.ParseError) as ex:
        tool._modern_fail(6, f'INCOMPATIBLE WORK: cannot read source backup {backup}: {ex}')
    if not (work_dir / 'output_registry.json').is_file() and (work_dir / 'chunks').is_dir():
        manifest, registry = _auto_migrate_legacy_work(tool, work_dir, manifest, esps)
    else:
        try:
            registry = tool._read_output_registry(work_dir)
        except SystemExit as ex:
            tool._modern_fail(6, str(ex))
        if registry is None:
            tool._modern_fail(6, f'INCOMPATIBLE WORK: output registry is missing from {work_dir}')
    return manifest, registry, esps


def _ordered_work_units(manifest: dict, registry: dict) -> list[dict[str, Any]]:
    """Return ordered units according to FR-02 stage order."""
    outputs = registry['outputs']
    units: list[dict[str, Any]] = []

    if 'out/status_fixes.json' in outputs and outputs['out/status_fixes.json']['expected_indices']:
        units.append({
            'kind': 'status_review',
            'chunk': 'status_fixes',
            'output_rel': 'out/status_fixes.json',
            'expected_indices': list(outputs['out/status_fixes.json']['expected_indices']),
        })

    stage_order = ('entity', 'script', 'quest', 'book', 'dialogue')
    chunks = manifest.get('chunks', {})
    for stage in stage_order:
        for chunk_name, info in chunks.items():
            if info.get('type') != stage:
                continue
            rel = f'out/{chunk_name}.json'
            if rel in outputs and outputs[rel]['expected_indices']:
                units.append({
                    'kind': stage,
                    'chunk': chunk_name,
                    'output_rel': rel,
                    'expected_indices': list(outputs[rel]['expected_indices']),
                })

    if 'out/manual.json' in outputs and outputs['out/manual.json']['expected_indices']:
        units.append({
            'kind': 'manual',
            'chunk': 'manual',
            'output_rel': 'out/manual.json',
            'expected_indices': list(outputs['out/manual.json']['expected_indices']),
        })
    return units


def _select_relevant_terms(
    tool,
    work_dir: Path,
    haystack: str,
    db_path: Path | None = None,
    *,
    target_contexts: list[dict[str, Any]] | None = None,
    with_target_terms: bool = False,
):
    """Select context-compatible longest glossary phrases and retain legacy `terms`."""
    from translator.glossary_state import normalize_glossary_text

    targets = target_contexts or [{'key': 'all', 'text': haystack}]
    glossary_path = work_dir / 'glossary.json'
    extra_path = work_dir / 'extra_glossary.json'
    conflicts_path = work_dir / 'glossary_conflicts.json'
    decisions_path = work_dir / 'state' / 'glossary_decisions.json'
    lookup_index_path = work_dir / 'state' / 'glossary_lookup.json'
    db_path = Path(db_path) if db_path is not None else None

    def file_signature(path: Path | None) -> tuple | None:
        if path is None or not path.is_file():
            return None
        stat = path.stat()
        return (
            str(path.resolve()), int(stat.st_size), int(stat.st_mtime_ns),
            int(getattr(stat, 'st_ctime_ns', 0)), int(getattr(stat, 'st_ino', 0)),
        )

    cache_key = (
        str(work_dir.resolve()),
        file_signature(glossary_path),
        file_signature(extra_path),
        file_signature(conflicts_path),
        file_signature(decisions_path),
        file_signature(db_path),
    )
    cached = _GLOSSARY_LOOKUP_CACHE.get(cache_key)
    if cached is not None:
        candidates, open_contexts, candidates_by_first_token, translations_by_normalized = cached
    else:
        source_paths = [glossary_path, extra_path, conflicts_path, decisions_path, db_path]
        source_fingerprint = _glossary_lookup_source_fingerprint(source_paths)
        candidates: list[dict[str, Any]] = []
        open_contexts: dict[str, list[dict[str, Any]]] = {}

        cached_candidates = None
        try:
            payload = json.loads(lookup_index_path.read_text(encoding='utf-8'))
            if (
                isinstance(payload, dict)
                and payload.get('schema_version') == _GLOSSARY_LOOKUP_INDEX_SCHEMA
                and payload.get('source_fingerprint') == source_fingerprint
                and isinstance(payload.get('candidates'), list)
                and isinstance(payload.get('open_contexts'), dict)
            ):
                rows = payload['candidates']
                if all(isinstance(row, dict) and row.get('orig') and row.get('ru') for row in rows):
                    cached_candidates = rows
                    open_contexts = payload['open_contexts']
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass

        def load_map(path: Path, label: str) -> dict:
            if not path.is_file():
                return {}
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError) as ex:
                raise ValueError(f'Cannot read {label} {path}: {ex}') from ex
            if not isinstance(data, dict):
                raise ValueError(f'Invalid {label} {path}: expected an object')
            return data

        if cached_candidates is not None:
            candidates = [dict(row) for row in cached_candidates]
        else:
            if conflicts_path.is_file():
                try:
                    conflicts = json.loads(conflicts_path.read_text(encoding='utf-8'))
                except (OSError, json.JSONDecodeError, UnicodeDecodeError) as ex:
                    raise ValueError(f'Cannot read glossary conflict state {conflicts_path}: {ex}') from ex
                if not isinstance(conflicts, list):
                    raise ValueError(f'Invalid glossary conflict state {conflicts_path}: expected a list')
                for item in conflicts:
                    if not isinstance(item, dict) or item.get('open') is not True:
                        continue
                    normalized = normalize_glossary_text(str(item.get('normalized') or item.get('term') or ''))
                    open_contexts.setdefault(normalized, []).append(item.get('context') or {'grup': '*', 'champ': '*'})

            for path, source in ((glossary_path, 'master'), (extra_path, 'external')):
                for key, info in load_map(path, 'glossary').items():
                    if not isinstance(info, dict) or not info.get('orig') or not info.get('ru'):
                        continue
                    normalized = normalize_glossary_text(str(info.get('normalized') or info['orig']))
                    if source == 'external' and normalized in open_contexts:
                        continue
                    candidates.append({
                        'orig': str(info['orig']), 'ru': str(info['ru']), 'normalized': normalized,
                        'source': source, 'context': info.get('context') or {},
                        'contexts': info.get('contexts') or [],
                        'grup': str(info.get('grup') or ''), 'champ': str(info.get('champ') or ''),
                        'sex': str(info.get('sex') or ''),
                    })

            if db_path is not None and db_path.is_file():
                _, _, bdd_terms = tool._load_bdd_dicts(db_path, need=('terms',), readonly=True, allow_create=False)
                for normalized_key, (orig, translation, grup) in bdd_terms.items():
                    normalized = normalize_glossary_text(str(orig or normalized_key))
                    if normalized in open_contexts or not orig or not translation:
                        continue
                    candidates.append({
                        'orig': str(orig), 'ru': str(translation), 'normalized': normalized,
                        'source': 'bdd', 'context': {}, 'contexts': [], 'grup': str(grup or ''),
                        'champ': '', 'sex': '',
                    })

            try:
                _save_glossary_lookup_index(lookup_index_path, {
                    'schema_version': _GLOSSARY_LOOKUP_INDEX_SCHEMA,
                    'source_fingerprint': source_fingerprint,
                    'candidates': candidates,
                    'open_contexts': open_contexts,
                })
            except OSError:
                # The persistent index only accelerates lookup. A read-only work
                # folder must still produce the same result from source files.
                pass

        # Keep source evidence untouched, but never offer an obscene translation as a hint.
        candidates = [
            candidate for candidate in candidates
            if not contains_explicit_profanity(str(candidate.get('ru') or ''))
        ]
        candidates_by_first_token: dict[str, list[dict[str, Any]]] = {}
        translations_by_normalized: dict[str, set[str]] = {}
        for order, candidate in enumerate(candidates):
            candidate['_order'] = order
            first_word = re.search(r'\w+', candidate['orig'], flags=re.UNICODE)
            if first_word:
                candidates_by_first_token.setdefault(
                    normalize_glossary_text(first_word.group(0)), []
                ).append(candidate)
            translations_by_normalized.setdefault(candidate['normalized'], set()).add(candidate['ru'])
        if len(_GLOSSARY_LOOKUP_CACHE) >= 16:
            _GLOSSARY_LOOKUP_CACHE.clear()
        _GLOSSARY_LOOKUP_CACHE[cache_key] = (
            candidates, open_contexts, candidates_by_first_token, translations_by_normalized,
        )

    def matches_context(candidate: dict, target: dict) -> bool:
        target_grup = str(target.get('grup') or '').upper()
        target_champ = str(target.get('champ') or '').upper()
        target_sex = str(target.get('sex') or '').upper()
        candidate_contexts = candidate.get('contexts') or [candidate.get('context') or {
            'grup': candidate.get('grup'), 'champ': candidate.get('champ'), 'sex': candidate.get('sex')
        }]
        if not target_grup and not target_champ and not target_sex:
            translations = translations_by_normalized.get(candidate['normalized'], set())
            return len(translations) == 1
        for context in candidate_contexts:
            group = str(context.get('grup') or '').upper()
            champ = str(context.get('champ') or '').upper()
            sex = str(context.get('sex') or '').upper()
            if group and group != '*' and target_grup and group != target_grup:
                continue
            if champ and champ != '*' and target_champ and champ != target_champ:
                continue
            if sex and target_sex and sex != target_sex:
                continue
            return True
        # BDD/external legacy entries have no target context and remain eligible
        # only when no open dispute shadows their term.
        return not any(candidate_contexts)

    def is_shadowed_by_open_issue(candidate: dict, target: dict) -> bool:
        disputes = open_contexts.get(candidate['normalized'], [])
        if not disputes:
            return False
        if candidate.get('source') in {'external', 'bdd'}:
            return True
        if not any(target.get(key) for key in ('grup', 'champ', 'sex')):
            return True
        for context in disputes:
            overlaps = True
            for key in ('grup', 'champ', 'sex'):
                issue_value = str(context.get(key) or '').upper()
                target_value = str(target.get(key) or '').upper()
                if issue_value and issue_value != '*' and target_value and issue_value != target_value:
                    overlaps = False
                    break
            if overlaps:
                return True
        return False

    by_target: dict[str, dict[str, str]] = {}
    all_translations: dict[str, set[str]] = {}
    for target in targets:
        target_key = str(target.get('key') or len(by_target) + 1)
        target_text = str(target.get('text') or '')
        matches: list[tuple[int, int, dict]] = []
        target_tokens = {
            normalize_glossary_text(token)
            for token in re.findall(r'\w+', target_text, flags=re.UNICODE)
        }
        possible_by_id = {
            id(candidate): candidate
            for token in target_tokens
            for candidate in candidates_by_first_token.get(token, [])
        }
        possible = sorted(possible_by_id.values(), key=lambda candidate: candidate['_order'])
        for candidate in possible:
            if (
                len(candidate['orig'].strip()) < 2
                or not matches_context(candidate, target)
                or is_shadowed_by_open_issue(candidate, target)
            ):
                continue
            pattern = candidate.get('_pattern')
            if pattern is None:
                parts = re.split(r'\s+', candidate['orig'].strip())
                pattern = re.compile(
                    r'(?<!\w)' + r'\s+'.join(re.escape(part) for part in parts) + r'(?!\w)',
                    flags=re.IGNORECASE,
                )
                candidate['_pattern'] = pattern
            for match in pattern.finditer(target_text):
                start, end = match.start(), match.end()
                matches.append((start, end, candidate))
        # Prefer the longest phrase over overlapping component terms.
        chosen: list[tuple[int, int, dict]] = []
        for item in sorted(matches, key=lambda row: (-(row[1] - row[0]), row[0], row[2]['normalized'])):
            if any(item[0] < prior[1] and prior[0] < item[1] for prior in chosen):
                continue
            chosen.append(item)
        current: dict[str, str] = {}
        for _, _, candidate in sorted(chosen, key=lambda row: row[0]):
            current[candidate['orig']] = candidate['ru']
            all_translations.setdefault(candidate['normalized'], set()).add(candidate['ru'])
        by_target[target_key] = current

    # Legacy consumers receive only terms that have a single safe translation
    # across the targets. Context-specific forms are attached per target below.
    terms: dict[str, str] = {}
    by_orig: dict[str, set[str]] = {}
    for current in by_target.values():
        for original, translation in current.items():
            by_orig.setdefault(original, set()).add(translation)
    for original, translations in by_orig.items():
        if len(translations) == 1:
            terms[original] = next(iter(translations))
    if with_target_terms:
        return terms, {key: value for key, value in by_target.items() if value}
    return terms


def _build_dialogue_scene_lookup(esps: list, expected_set: set[int]) -> dict[int, dict[str, Any]]:
    """Map each dialogue target idx to its isolated DIAL scene (header + ordered rows)."""
    scenes = []
    current = None
    for idx, esp in enumerate(esps):
        g = esp.findtext('GRUP') or ''
        c = esp.findtext('CHAMP') or ''
        if g == 'DIAL' and c == 'FULL':
            if current is not None:
                scenes.append(current)
            current = {'scene_idx': idx, 'rows': [idx]}
        elif g == 'INFO' and c in ('NAM1', 'NAME', 'RNAM', 'FULL', 'SCTX') and current is not None:
            current['rows'].append(idx)
    if current is not None:
        scenes.append(current)

    by_idx: dict[int, dict[str, Any]] = {}
    for scene in scenes:
        if any(i in expected_set for i in scene['rows']):
            for i in scene['rows']:
                if i in expected_set:
                    by_idx[i] = scene
    return by_idx


def _is_output_copy_current(tool, work_dir: Path, manifest: dict) -> bool:
    output_xml = manifest.get('output_xml')
    output_sha = manifest.get('output_xml_sha256')
    output_inputs = manifest.get('output_inputs_sha256')
    if not output_xml or not output_sha or not output_inputs:
        return False
    out_path = Path(output_xml)
    if not out_path.is_file():
        return False
    return (
        tool._sha256_file(out_path) == output_sha
        and tool._outputs_sha256(work_dir) == output_inputs
    )


def _get_validated_map(tool, work_dir: Path, esps: list, registry: dict, state: ProjectState) -> tuple[dict[int, str], dict, str]:
    """Merge validated translations from out/*.json and state/project.sqlite."""
    try:
        valid_from_files, invalid_by_file, _ = tool._load_validated_outputs(work_dir, esps, registry=registry)
        output_error = ''
    except SystemExit as ex:
        valid_from_files, invalid_by_file = {}, {}
        output_error = str(ex)
    merged = dict(valid_from_files)
    for idx, text in state.get_validated_records().items():
        merged.setdefault(idx, text)
    # Also resolve duplicates on top of combined validated records when no output error
    if not output_error:
        owners = {idx: 'validated' for idx in merged}
        try:
            merged = tool._resolve_duplicate_outputs(work_dir, merged, owners, registry['project']['total_esps'])
        except SystemExit as ex:
            output_error = str(ex)
    return merged, invalid_by_file, output_error


def _enrich_task_context(
    tool,
    work_dir: Path,
    unit: dict[str, Any],
    selected: list[int],
    esps: list,
    valid_merged: dict[int, str],
    base_context: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach stage-specific read-only context without leaking unrelated scenes or future stages."""
    ctx = list(base_context)
    kind = unit['kind']

    if kind == 'quest':
        q_titles = {
            (e.findtext('ID') or ''): (valid_merged.get(i) or e.findtext('TRADUIT') or e.findtext('ORIGINAL') or '')
            for i, e in enumerate(esps)
            if e.findtext('GRUP') == 'QUST' and e.findtext('CHAMP') == 'FULL'
        }
        seen_edids: set[str] = set()
        for idx in selected:
            esp = esps[idx]
            edid = esp.findtext('EDID') or ''
            if not edid or edid in seen_edids:
                continue
            seen_edids.add(edid)
            title = q_titles.get(esp.findtext('ID') or '', '')
            # Up to 2 preceding verified stages of this same quest (never future stages)
            prev_stages = []
            for p_idx in range(idx):
                pe = esps[p_idx]
                if pe.findtext('GRUP') == 'QUST' and pe.findtext('CHAMP') == 'CNAM' and (pe.findtext('EDID') or '') == edid:
                    ru = valid_merged.get(p_idx) or (pe.findtext('TRADUIT') or '').strip()
                    if ru:
                        prev_stages.append(ru)
            if title or prev_stages:
                ctx.append({
                    'role': 'quest_context',
                    'edid': edid,
                    'quest_title': title,
                    'previous_stages': prev_stages[-2:],
                })

    elif kind == 'book':
        refs_path = work_dir / 'chunks' / f"{unit['chunk']}_1c_refs.json"
        if refs_path.is_file():
            try:
                refs = json.loads(refs_path.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                refs = {}
            if isinstance(refs, dict):
                for pos, idx in enumerate(selected, 1):
                    ref = refs.get(str(idx))
                    if isinstance(ref, dict) and ref.get('ru'):
                        ctx.append({
                            'role': '1c_book_ref',
                            'for_target': str(pos),
                            'match': ref.get('match', ''),
                            'edid': ref.get('edid', ''),
                            'ru_1c': ref['ru'],
                        })

    elif kind == 'dialogue':
        notes_path = work_dir / 'state' / 'plot_notes.json'
        if notes_path.is_file():
            try:
                notes = json.loads(notes_path.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                notes = {}
            quests_map = notes.get('quests') if isinstance(notes, dict) else None
            if isinstance(quests_map, dict) and quests_map:
                # Match only quests referenced in COMMENTAIRE of the selected lines
                mentioned = set()
                for idx in selected:
                    comm = tool.strip_noisy_comm(esps[idx].findtext('COMMENTAIRE') or '')
                    mq = re.search(r'Quest\s*:\s*([^|]+)', comm)
                    if mq:
                        q_raw = tool._short_quest(mq.group(1)).lower()
                        for q_edid, stages in quests_map.items():
                            q_title = (stages[0].get('title') or '').lower() if stages else ''
                            if q_edid.lower() in q_raw or (q_title and q_title in q_raw):
                                mentioned.add(q_edid)
                for q_edid in sorted(mentioned):
                    stages = quests_map[q_edid]
                    ctx.append({
                        'role': 'quest_plot_summary',
                        'quest_edid': q_edid,
                        'quest_title': stages[0].get('title', '') if stages else '',
                        'stages': [st.get('text', '') for st in stages[:5]],
                    })

    return ctx


def _adjacent_sctx(tool, esps: list, idx: int) -> str:
    """Return compact meaningful SCTX immediately following an INFO.NAM1 record, if any."""
    if idx + 1 < len(esps):
        nxt = esps[idx + 1]
        if nxt.findtext('GRUP') == 'INFO' and nxt.findtext('CHAMP') == 'SCTX':
            return tool._meaningful_sctx(nxt.findtext('ORIGINAL') or '')
    return ''


DEFAULT_MAX_ROWS_BY_KIND: dict[str, int] = {
    'entity': 100,
    'script': 30,
    'quest': 24,
    'dialogue': 45,
    'book': 4,
    'status_review': 32,
    'manual': 32,
}


def _queue_settings_path(work_dir: Path) -> Path:
    return work_dir / 'state' / 'queue_settings.json'


def _load_queue_settings(work_dir: Path) -> dict[str, Any]:
    path = _queue_settings_path(work_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}


def _resolve_queue_settings(tool, work_dir: Path, args, kind: str) -> dict[str, Any]:
    saved = _load_queue_settings(work_dir)
    changed = False

    arg_pack = getattr(args, 'pack_scenes', None)
    if arg_pack is not None:
        pack_scenes = bool(arg_pack)
        if saved.get('pack_scenes') != pack_scenes:
            saved['pack_scenes'] = pack_scenes
            changed = True
    else:
        pack_scenes = bool(saved.get('pack_scenes', False))

    arg_ctx = getattr(args, 'context_tokens', None)
    if arg_ctx is not None:
        context_tokens = max(2048, int(arg_ctx))
        if saved.get('context_tokens') != context_tokens:
            saved['context_tokens'] = context_tokens
            changed = True
    else:
        context_tokens = int(saved.get('context_tokens', 8192) or 8192)

    arg_rows = getattr(args, 'max_rows', None)
    if arg_rows is not None:
        max_rows = max(1, int(arg_rows))
        if saved.get('max_rows') != max_rows:
            saved['max_rows'] = max_rows
            changed = True
    elif isinstance(saved.get('max_rows'), int) and saved['max_rows'] > 0:
        max_rows = int(saved['max_rows'])
    else:
        max_rows = DEFAULT_MAX_ROWS_BY_KIND.get(kind, 32)

    if changed:
        _queue_settings_path(work_dir).parent.mkdir(parents=True, exist_ok=True)
        tool._write_json_atomic(_queue_settings_path(work_dir), saved)

    return {
        'pack_scenes': pack_scenes,
        'context_tokens': context_tokens,
        'max_rows': max_rows,
    }


def _pack_next_batch(
    tool,
    unit: dict[str, Any],
    remaining: list[int],
    esps: list,
    *,
    context_tokens: int,
    max_rows: int,
    pack_scenes: bool = False,
    valid_merged: dict[int, str] | None = None,
) -> tuple[list[int], list[dict[str, Any]]]:
    """Select the next batch of target indices and read-only scene context within window budget."""
    cfg = tool._estimate_config(None)
    cfg['context_tokens'] = context_tokens
    eff_out = min(cfg['max_output_tokens'], (context_tokens * 1600) // 4096) if 4096 <= context_tokens < 8192 else cfg['max_output_tokens']
    capacity = max(256, context_tokens - eff_out - cfg['reserve_tokens'] - cfg['prompt_tokens'])
    limit_rows = max(1, max_rows)
    merged = valid_merged or {}

    def dialogue_context_line(idx: int, role: str, scene_edid: str = '') -> dict[str, Any]:
        esp = esps[idx]
        entry: dict[str, Any] = {
            'role': role,
            'speaker': tool._compact_meta(
                tool.strip_noisy_comm(esp.findtext('COMMENTAIRE') or ''),
            ),
            'orig': esp.findtext('ORIGINAL') or '',
        }
        icon = tool._compact_icon_context(esp.findtext('ICON') or '')
        if icon:
            entry['icon'] = icon
        if scene_edid:
            entry['edid'] = scene_edid
        if idx in merged:
            entry['trad'] = merged[idx]
        sctx = _adjacent_sctx(tool, esps, idx)
        if sctx:
            entry['sctx'] = sctx
        return entry

    def dialogue_neighbors(scene: dict[str, Any], selected_rows: list[int]) -> list[dict[str, Any]]:
        if not selected_rows:
            return []
        rows = scene['rows']
        row_pos = {idx: pos for pos, idx in enumerate(rows)}
        selected_set = set(selected_rows)
        positions = [row_pos[idx] for idx in selected_rows if idx in row_pos]
        if not positions:
            return []
        first_pos, last_pos = min(positions), max(positions)
        text_rows = [
            idx for idx in rows
            if idx not in selected_set
            and idx != scene['scene_idx']
            and (esps[idx].findtext('CHAMP') or '') in ('NAM1', 'NAME', 'RNAM', 'FULL')
        ]
        prior = [idx for idx in text_rows if row_pos[idx] < first_pos][-2:]
        following = [idx for idx in text_rows if row_pos[idx] > last_pos][:2]
        internal = [
            idx for idx in text_rows
            if first_pos < row_pos[idx] < last_pos and idx in merged
        ]
        if len(internal) > 2:
            internal = sorted(
                internal,
                key=lambda idx: min(abs(row_pos[idx] - pos) for pos in positions),
            )[:2]
        internal_set = set(internal)
        selected_neighbors = set(prior) | internal_set | set(following)
        ordered = [idx for idx in rows if idx in selected_neighbors]
        scene_edid = esps[scene['scene_idx']].findtext('EDID') or ''
        result: list[dict[str, Any]] = []
        for idx in ordered:
            pos = row_pos[idx]
            role = 'previous_line' if pos < first_pos else ('following_line' if pos > last_pos else 'neighbor_line')
            result.append(dialogue_context_line(idx, role, scene_edid))
        return result

    if unit['kind'] == 'dialogue':
        scene_lookup = _build_dialogue_scene_lookup(esps, set(unit['expected_indices']))
        if pack_scenes:
            # Group remaining indices into ordered scene groups so small scenes are never split.
            scene_groups: list[tuple[dict[str, Any] | None, list[int]]] = []
            group_pos: dict[int, int] = {}
            for idx in remaining:
                sc = scene_lookup.get(idx)
                sc_key = sc['scene_idx'] if sc is not None else -idx - 1
                if sc_key in group_pos:
                    scene_groups[group_pos[sc_key]][1].append(idx)
                else:
                    group_pos[sc_key] = len(scene_groups)
                    scene_groups.append((sc, [idx]))

            selected: list[int] = []
            used_in = used_out = 0
            for sc, rows in scene_groups:
                sc_in = 0
                sc_out = 0
                for idx in rows:
                    text = esps[idx].findtext('ORIGINAL') or ''
                    _, high_in = tool._token_bounds(text)
                    sc_in += high_in + 12
                    sc_out += tool._output_token_estimate(text, upper=True)
                fits_current = (
                    len(selected) + len(rows) <= limit_rows
                    and used_in + sc_in <= capacity
                    and used_out + sc_out <= eff_out
                )
                if fits_current:
                    selected.extend(rows)
                    used_in += sc_in
                    used_out += sc_out
                    continue
                if selected:
                    # Defer this whole scene to the next batch (0 split!).
                    break
                # Single scene larger than one batch: take as many rows as fit (at least 1).
                for idx in rows:
                    text = esps[idx].findtext('ORIGINAL') or ''
                    _, high_in = tool._token_bounds(text)
                    row_in = high_in + 12
                    row_out = tool._output_token_estimate(text, upper=True)
                    if selected and (len(selected) >= limit_rows or used_in + row_in > capacity or used_out + row_out > eff_out):
                        break
                    selected.append(idx)
                    used_in += row_in
                    used_out += row_out
                break

            context_rows: list[dict[str, Any]] = []
            selected_set = set(selected)
            seen_headers: set[int] = set()
            # Preserve nearby read-only dialogue context when a scene is split across tasks.
            first_scene = scene_lookup.get(selected[0]) if selected else None
            if first_scene is not None and selected[0] in first_scene['rows']:
                first_scene_rows = [
                    idx for idx in selected
                    if (scene_lookup.get(idx) or {}).get('scene_idx') == first_scene['scene_idx']
                ]
                context_rows.extend(dialogue_neighbors(first_scene, first_scene_rows))
            for idx in selected:
                sc = scene_lookup.get(idx)
                if sc is None:
                    continue
                header_idx = sc['scene_idx']
                if header_idx not in selected_set and header_idx not in seen_headers:
                    seen_headers.add(header_idx)
                    orig_h = (esps[header_idx].findtext('ORIGINAL') or '').strip()
                    if orig_h:
                        context_rows.append({
                            'role': 'scene_header',
                            'edid': esps[header_idx].findtext('EDID') or '',
                            'orig': orig_h,
                            'trad': merged.get(header_idx) or esps[header_idx].findtext('TRADUIT') or '',
                        })
            return selected, context_rows
        first_idx = remaining[0]
        scene = scene_lookup.get(first_idx)
        if scene is not None:
            # Restrict batch strictly to this single DIAL scene (no cross-scene leakage!)
            scene_remaining = [i for i in scene['rows'] if i in set(remaining)]
            selected: list[int] = []
            used_in = used_out = 0
            for idx in scene_remaining:
                text = esps[idx].findtext('ORIGINAL') or ''
                _, high_in = tool._token_bounds(text)
                row_in = high_in + 12
                row_out = tool._output_token_estimate(text, upper=True)
                if selected and (len(selected) >= limit_rows or used_in + row_in > capacity or used_out + row_out > eff_out):
                    break
                selected.append(idx)
                used_in += row_in
                used_out += row_out

            # Build read-only context from THIS scene only, including lines immediately after the batch.
            context_rows: list[dict[str, Any]] = []
            first_pos = scene['rows'].index(selected[0])
            header_idx = scene['scene_idx']
            if header_idx not in selected and (esps[header_idx].findtext('ORIGINAL') or '').strip():
                context_rows.append({
                    'role': 'scene_header',
                    'grup': 'DIAL',
                    'orig': esps[header_idx].findtext('ORIGINAL') or '',
                    'trad': merged.get(header_idx) or esps[header_idx].findtext('TRADUIT') or '',
                })
            context_rows.extend(dialogue_neighbors(scene, selected))
            return selected, context_rows

    # Flat stage packing (entity, script, quest, book, status_review, manual)
    # Short TERM/NOTE/book snippets (<= 400 chars) pack up to 50 per batch instead of stalling at book=4.
    short_book_limit = 50 if (unit['kind'] == 'book' and limit_rows == DEFAULT_MAX_ROWS_BY_KIND['book']) else limit_rows
    selected = []
    used_in = used_out = 0
    for idx in remaining:
        text = esps[idx].findtext('ORIGINAL') or ''
        is_short_entry = len(text) <= 400
        eff_limit = short_book_limit if (unit['kind'] == 'book' and is_short_entry and all(len(esps[s].findtext('ORIGINAL') or '') <= 400 for s in selected)) else limit_rows
        _, high_in = tool._token_bounds(text)
        row_in = high_in + 12
        row_out = tool._output_token_estimate(text, upper=True)
        if selected and (len(selected) >= eff_limit or used_in + row_in > capacity or used_out + row_out > eff_out):
            break
        selected.append(idx)
        used_in += row_in
        used_out += row_out
    return selected, []


def build_progress_snapshot(
    tool,
    work_dir: Path,
    *,
    chunk_name: str | None = None,
    loaded: tuple[dict[str, Any], dict[str, Any], list, ProjectState] | None = None,
    only_scope: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    if loaded is not None:
        manifest, registry, esps, state = loaded
    else:
        manifest, registry, esps = _load_project_context(tool, work_dir)
        state = ProjectState(work_dir)
    valid_merged, invalid_by_file, output_error = _get_validated_map(tool, work_dir, esps, registry, state)

    chunk_statuses = {
        name: tool._chunk_completion(work_dir, name, esps=esps, registry=registry)
        for name in manifest['chunks']
    }
    plan = manifest.get('translation_plan') if isinstance(manifest.get('translation_plan'), dict) else {}
    required_indices = plan.get('required_indices', [])
    uncovered = plan.get('uncovered_fields', [])
    if not isinstance(required_indices, list) or any(isinstance(i, bool) or not str(i).isdecimal() for i in required_indices):
        tool._modern_fail(6, 'INCOMPATIBLE WORK: required index list is invalid in project manifest.')

    status_indices = set()
    status_issues_path = work_dir / 'status_issues.json'
    if status_issues_path.is_file():
        status_rows = json.loads(status_issues_path.read_text(encoding='utf-8'))
        status_indices = {row['idx'] for row in status_rows if isinstance(row, dict) and isinstance(row.get('idx'), int)}

    pending_status = sorted(idx for idx in status_indices if idx not in valid_merged)
    pending_uncovered = [
        row for row in uncovered
        if isinstance(row, dict) and str(row.get('idx', '')).isdecimal() and int(row['idx']) not in valid_merged
    ]
    pending_required = sorted({
        *(int(idx) for idx in required_indices if int(idx) not in valid_merged),
        *(int(row['idx']) for row in pending_uncovered),
    })

    try:
        pending_reviews = tool._read_pending_review_entries(work_dir)
        review_error = ''
    except ValueError as ex:
        pending_reviews = []
        review_error = str(ex)

    units = _ordered_work_units(manifest, registry)
    if only_scope is not None:
        kind_by_idx = {
            idx: unit["kind"]
            for unit in units
            for idx in unit["expected_indices"]
        }
        scoped_invalid_by_file = {}
        for rel_f, bad_map in invalid_by_file.items():
            scoped_bad = {
                idx: errors
                for idx, errors in bad_map.items()
                if kind_by_idx.get(int(idx)) in only_scope
            }
            if scoped_bad:
                scoped_invalid_by_file[rel_f] = scoped_bad
        invalid_by_file = scoped_invalid_by_file
    ready_units = [
        u for u in units
        if any(idx not in valid_merged for idx in u['expected_indices'])
    ]
    open_task = state.get_open_task()

    reconciled = reconcile_completed_outputs(tool, work_dir, manifest, registry, esps, state)
    output_conflicts = reconciled['conflicts']

    glossary_issues: list[dict[str, Any]] = []
    glossary_info_count = 0
    glossary_open_total = 0
    glossary_breakdown: dict[str, int] = {}
    glossary_error = ''
    glossary_conflicts_path = work_dir / 'glossary_conflicts.json'
    if glossary_conflicts_path.is_file():
        try:
            loaded_conflicts = json.loads(glossary_conflicts_path.read_text(encoding='utf-8'))
            if not isinstance(loaded_conflicts, list):
                raise ValueError('conflict file must contain a list')
            from translator.glossary_review_batch import classify_conflict
            for item in loaded_conflicts:
                if not isinstance(item, dict) or item.get('open') is not True:
                    continue
                glossary_open_total += 1
                cat, is_blocking = classify_conflict(item)
                glossary_breakdown[cat] = glossary_breakdown.get(cat, 0) + 1
                if is_blocking:
                    glossary_issues.append(item)
                else:
                    glossary_info_count += 1
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as ex:
            glossary_error = f'glossary_conflicts_invalid:{ex}'

    blocked_reasons = []
    if output_error:
        blocked_reasons.append(output_error)
    if review_error:
        blocked_reasons.append(review_error)
    if glossary_error:
        blocked_reasons.append(glossary_error)
    for conf in output_conflicts:
        blocked_reasons.append(f"output_conflict:{conf['output_rel']}")
    blocked_count = len(blocked_reasons) + sum(len(v) for v in invalid_by_file.values())
    review_count = len(pending_reviews)
    pending_count = len(pending_required)
    ready_count = len(ready_units)

    blocked_details: list[dict[str, Any]] = []
    for rel_f, bad_map in sorted(invalid_by_file.items()):
        for bad_idx, bad_errs in sorted(bad_map.items())[:15]:
            blocked_details.append({'file': rel_f, 'idx': bad_idx, 'errors': bad_errs})
            if len(blocked_details) >= 15:
                break
        if len(blocked_details) >= 15:
            break

    if blocked_count > 0:
        stage = 'blocked'
        stop_reason = 'output_conflict' if output_conflicts else (blocked_reasons[0] if blocked_reasons else 'invalid_records_in_outputs')
        next_action = {'action': 'resolve-conflict' if output_conflicts else 'fix-work', 'work': str(work_dir)}
        if output_conflicts:
            next_action['conflicts'] = output_conflicts
    elif review_count > 0 and pending_count == 0:
        stage = 'review'
        stop_reason = 'mandatory_review_pending'
        next_action = {'action': 'review', 'work': str(work_dir), 'review_file': str(work_dir / 'reports' / 'review.jsonl')}
    elif open_task is not None and Path(open_task['task_file']).is_file():
        stage = open_task['kind']
        stop_reason = None
        next_action = {
            'action': 'submit-task',
            'work': str(work_dir),
            'task_id': open_task['task_id'],
            'task_file': open_task['task_file'],
        }
    elif pending_count > 0:
        stage = 'status review' if pending_status else (ready_units[0]['kind'] if ready_units else 'translation')
        stop_reason = None
        next_action = {'action': 'next-task', 'work': str(work_dir)}
    elif glossary_issues:
        stage = 'review'
        stop_reason = 'glossary_review_pending'
        next_issue = glossary_issues[0]
        next_action = {
            'action': 'glossary-review',
            'work': str(work_dir),
            'issue_id': next_issue.get('issue_id'),
            'command': f"python eet_tool.py glossary-review --work \"{work_dir}\" --issue-id {next_issue.get('issue_id')} --action approve --translation <перевод> --author <имя> --reason <обоснование>",
        }
    else:
        if _is_output_copy_current(tool, work_dir, manifest):
            only_kinds = manifest.get('only_kinds') or []
            all_kinds = ('entity', 'script', 'quest', 'book', 'dialogue')
            remaining_kinds = [k for k in all_kinds if k not in set(only_kinds)] if only_kinds else []
            if only_kinds and remaining_kinds:
                stage = 'complete_partial'
                stop_reason = None
                next_action = {
                    'action': 'done_partial',
                    'output_xml': manifest['output_xml'],
                    'only_kinds': list(only_kinds),
                    'remaining_kinds': remaining_kinds,
                }
            else:
                stage = 'complete'
                stop_reason = None
                next_action = {'action': 'done', 'output_xml': manifest['output_xml']}
        else:
            stage = 'audit and safe assembly'
            stop_reason = None
            next_action = {
                'action': 'apply-output',
                'work': str(work_dir),
                'mod_xml': manifest.get('mod_xml', ''),
            }

    report_candidates = (
        work_dir / 'reports' / 'estimate.json',
        work_dir / 'audit_report.json',
        work_dir / 'reports' / 'summary.json',
        work_dir / 'reports' / 'summary.md',
        work_dir / 'reports' / 'usage.jsonl',
        work_dir / 'reports' / 'review.jsonl',
    )
    reports = [str(p) for p in report_candidates if p.exists()]
    usage_raw = tool._read_usage_summary(work_dir)
    usage_json = {
        'requests': usage_raw['requests'],
        'input_tokens': usage_raw['input_tokens'],
        'cached_tokens': usage_raw['cached_tokens'],
        'output_tokens': usage_raw['output_tokens'],
        'cost_usd': format(usage_raw['cost_usd'], 'f') if usage_raw['cost_known'] and usage_raw['cost_usd'] is not None else None,
        'cost_known': usage_raw['cost_known'] and not usage_raw['corrupt'],
        'corrupt': usage_raw['corrupt'],
    }

    snapshot: dict[str, Any] = {
        'schema_version': 1,
        'mod_xml': manifest.get('mod_xml', ''),
        'source_xml_sha256': manifest.get('source_xml_sha256', ''),
        'stage': stage,
        'ready_count': ready_count,
        'pending_count': pending_count,
        'review_count': review_count,
        'glossary_issue_count': len(glossary_issues),
        **({'glossary_issues': glossary_issues[:25]} if glossary_issues else {}),
        'blocked_count': blocked_count,
        'blocked_detail_count': sum(len(v) for v in invalid_by_file.values()),
        'blocked_details_truncated': sum(len(v) for v in invalid_by_file.values()) > len(blocked_details),
        'stop_reason': stop_reason,
        **({'blocked_details': blocked_details} if blocked_details else {}),
        'next_action': next_action,
        'usage': usage_json,
        'reports': reports,
        'task_stats': state.count_tasks(),
        'chunks_summary': {
            'total': len(chunk_statuses),
            'done': sum(item['status'] == 'DONE' for item in chunk_statuses.values()),
            'remaining': sum(item['status'] != 'DONE' for item in chunk_statuses.values()),
        },
    }
    if chunk_name is not None:
        if chunk_name not in chunk_statuses:
            tool._modern_fail(2, f'ARGUMENT ERROR: unknown chunk {chunk_name!r} in {work_dir}')
        snapshot['chunk'] = {'name': chunk_name, **chunk_statuses[chunk_name]}
    return snapshot


def _write_compact_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Write task/result JSON compactly (no indent/extra spaces) to save agent read tokens (E01/T02)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    try:
        with tmp.open('w', encoding='utf-8') as f:
            f.write(json.dumps(payload, ensure_ascii=False, separators=(',', ':')))
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise


def _serialize_stdout_with_inline_limit(
    tool,
    resp: dict[str, Any],
    *,
    payload_container: dict[str, Any] | None,
    payload: dict[str, Any] | None,
    inline_mode: str,
    inline_max_bytes: int,
    work_dir: Path,
    task_id: str,
) -> str:
    """Serialize final CLI stdout measuring ENTIRE UTF-8 bytes including trailing newline (P1.1)."""
    if inline_mode == 'always':
        if payload_container is not None and payload is not None:
            payload_container['task_payload'] = payload
        return json.dumps(resp, ensure_ascii=False, separators=(',', ':'))

    if inline_mode == 'auto':
        if payload_container is not None and payload is not None:
            payload_container['task_payload'] = payload
            payload_container.pop('inline_omitted', None)
            cand = json.dumps(resp, ensure_ascii=False, separators=(',', ':'))
            if len((cand + '\n').encode('utf-8')) <= inline_max_bytes:
                return cand
            payload_container.pop('task_payload', None)
            payload_container['inline_omitted'] = True

        cand2 = json.dumps(resp, ensure_ascii=False, separators=(',', ':'))
        if len((cand2 + '\n').encode('utf-8')) <= inline_max_bytes:
            return cand2

        # Even without task_payload, details/warnings exceed inline_max_bytes -> spill full result to file
        results_dir = work_dir / 'state' / 'results'
        results_dir.mkdir(parents=True, exist_ok=True)
        details_file = results_dir / f'{task_id}_result.json'
        _write_compact_json_atomic(details_file, resp)
        compact: dict[str, Any] = {
            'schema_version': resp.get('schema_version', 2),
            'details_file': str(details_file),
            'inline_omitted': True,
        }
        for k in ('state', 'task_id', 'dispatch_id', 'project_id', 'status', 'accepted', 'rejected', 'task_file'):
            if k in resp:
                compact[k] = resp[k]
        if isinstance(resp.get('next_task'), dict):
            nt = resp['next_task']
            compact['next_task'] = {
                k: nt[k]
                for k in ('state', 'task_id', 'dispatch_id', 'project_id', 'task_file', 'inline_omitted')
                if k in nt
            }
        return json.dumps(compact, ensure_ascii=False, separators=(',', ':'))

    return json.dumps(resp, ensure_ascii=False, indent=2)


def _append_review_jsonl(work_dir: Path, idx: int, esp, chunk: str, reason: str) -> None:
    review_path = work_dir / 'reports' / 'review.jsonl'
    review_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        'idx': idx,
        'chunk': chunk,
        'grup': esp.findtext('GRUP') or '',
        'champ': esp.findtext('CHAMP') or '',
        'edid': esp.findtext('EDID') or '',
        'status': 'review',
        'reason': reason,
    }
    with review_path.open('a', encoding='utf-8') as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + '\n')


def _book_title_for_idx(esps: list, idx: int) -> str:
    target_id = esps[idx].findtext('ID') or ''
    if not target_id:
        return ''
    for e in esps:
        if (e.findtext('GRUP') or '') in ('BOOK', 'NOTE', 'TERM') and (e.findtext('CHAMP') or '') in ('FULL', 'FNAM') and (e.findtext('ID') or '') == target_id:
            return (e.findtext('ORIGINAL') or '').strip()
    return ''


def _issue_next_task(
    tool,
    work_dir: Path,
    args,
    *,
    loaded: tuple[dict[str, Any], dict[str, Any], list, ProjectState] | None = None,
) -> dict[str, Any]:
    if loaded is not None:
        manifest, registry, esps, state = loaded
    else:
        manifest, registry, esps = _load_project_context(tool, work_dir)
        state = ProjectState(work_dir)
        loaded = (manifest, registry, esps, state)
    try:
        state.init_schema(
            source_xml_sha256=manifest['source_xml_sha256'],
            mod_xml=str(Path(manifest['mod_xml']).resolve()),
            total_esps=len(esps),
        )
    except ValueError as ex:
        tool._modern_fail(6, f'INCOMPATIBLE WORK: {ex}')

    inline_mode = str(getattr(args, 'inline', 'off') or 'off')
    inline_max_bytes = max(1024, int(getattr(args, 'inline_max_bytes', 8192) or 8192))

    # Temporary category filter (BMT-13): validate before returning open task or reserving anything.
    from translator.scope_filter import ScopeError, normalize_only_scope, validate_scope_prepared
    raw_only = getattr(args, 'only', None)
    only_scope: tuple[str, ...] | None = None
    if raw_only is not None:
        try:
            only_scope = normalize_only_scope(raw_only, present=True)
            validate_scope_prepared(manifest, only_scope)
        except ScopeError as ex:
            return {
                'schema_version': 2,
                'state': 'error',
                'error_code': ex.code,
                'stop_reason': ex.code,
                'message': ex.message,
                **ex.details,
            }

    # Check blockers / reviews first (reusing already-loaded project context!)
    snapshot = build_progress_snapshot(tool, work_dir, loaded=loaded, only_scope=only_scope)
    if snapshot['blocked_count'] > 0:
        blk_resp: dict[str, Any] = {
            'schema_version': 1,
            'state': 'blocked',
            'blocked_count': snapshot['blocked_count'],
            'stop_reason': snapshot['stop_reason'],
            'next_action': snapshot['next_action'],
        }
        if snapshot.get('blocked_details'):
            blk_resp['blocked_details'] = snapshot['blocked_details']
        return blk_resp

    # Idempotency: return existing open task for this worker if still valid
    worker_id = str(getattr(args, 'worker', None) or 'default').strip() or 'default'
    only_chunk = str(getattr(args, 'chunk', None) or '').strip() or None
    lease_seconds = max(30, int(getattr(args, 'lease_seconds', 1800) or 1800))
    project_id = state.get_meta().get('project_id', manifest['source_xml_sha256'][:16])
    open_task = state.get_open_task(worker_id=worker_id)
    if open_task is not None:
        if only_scope is not None and str(open_task.get('kind') or '') not in only_scope:
            return {
                'schema_version': 2,
                'state': 'conflict',
                'error_code': 'active_task_scope_conflict',
                'stop_reason': 'active_task_scope_conflict',
                'active_task_id': open_task['task_id'],
                'active_kind': str(open_task.get('kind') or ''),
                'requested_only': list(only_scope),
                'next_action': {'action': 'finish_or_resolve_active_task', 'work': str(work_dir), 'task_id': open_task['task_id']},
            }
        task_path = Path(open_task['task_file'])
        if open_task['source_xml_sha256'] == manifest['source_xml_sha256'] and task_path.is_file():
            key_map = json.loads(open_task['key_map_json'])
            resp: dict[str, Any] = {
                'schema_version': 2,
                'state': 'ready',
                'task_id': open_task['task_id'],
                'project_id': project_id,
                'source_xml_sha256': manifest['source_xml_sha256'],
                'kind': open_task['kind'],
                'chunk': open_task['chunk'],
                'task_file': str(task_path),
                'target_count': len(key_map),
                'next_action': {
                    'action': 'submit-task',
                    'work': str(work_dir),
                    'task_id': open_task['task_id'],
                },
            }
            if worker_id != 'default':
                resp['worker_id'] = worker_id
            if open_task.get('dispatch_id'):
                resp['dispatch_id'] = open_task['dispatch_id']
            first_meta = next(iter(key_map.values()), {}) if isinstance(key_map, dict) else {}
            if isinstance(first_meta, dict) and isinstance(first_meta.get('book_part'), dict):
                resp['part_index'] = int(first_meta['book_part']['part_idx'])
            if inline_mode in ('auto', 'always'):
                try:
                    resp['_inline_payload'] = json.loads(task_path.read_text(encoding='utf-8'))
                except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                    resp['inline_omitted'] = True
            return resp

    valid_merged, _, _ = _get_validated_map(tool, work_dir, esps, registry, state)
    review_records = state.get_review_records()
    locked_indices = state.get_locked_indices(exclude_worker=worker_id)
    units = _ordered_work_units(manifest, registry)

    # Stage barrier: never start dependent stages (quest/book/dialogue) while entity chunks still have unvalidated rows
    entity_pending = any(
        idx not in valid_merged and idx not in review_records
        for u in units if u['kind'] == 'entity'
        for idx in u['expected_indices']
    )
    if only_chunk is not None:
        candidate_units = [u for u in units if u['chunk'] == only_chunk]
        if not candidate_units:
            tool._modern_fail(2, f'ARGUMENT ERROR: unknown chunk {only_chunk!r} in {work_dir}')
        if only_scope is not None and any(u['kind'] not in only_scope for u in candidate_units):
            return {
                'schema_version': 2,
                'state': 'error',
                'error_code': 'scope_mismatch',
                'stop_reason': 'chunk_outside_requested_scope',
                'requested_chunk': only_chunk,
                'requested_only': list(only_scope),
                'next_action': {'action': 'choose_matching_chunk_or_remove_only', 'work': str(work_dir)},
            }
        if entity_pending and all(u['kind'] not in ('status_review', 'entity') for u in candidate_units):
            return {
                'schema_version': 2,
                'state': 'waiting',
                'worker_id': worker_id,
                'stop_reason': 'entity_stage_pending',
                'requested_chunk': only_chunk,
                'next_action': {'action': 'wait', 'work': str(work_dir)},
            }
    elif only_scope is not None:
        if entity_pending and 'entity' not in only_scope:
            ent_rem = sum(
                1
                for u in units if u['kind'] == 'entity'
                for idx in u['expected_indices']
                if idx not in valid_merged and idx not in review_records
            )
            return {
                'schema_version': 2,
                'state': 'blocked',
                'worker_id': worker_id,
                'stop_reason': 'entity_stage_pending',
                'entity_remaining': ent_rem,
                'requested_only': list(only_scope),
                'next_action': {'action': 'complete_entities_first', 'work': str(work_dir)},
            }
        candidate_units = [
            u for u in units
            if u['kind'] in only_scope and (not entity_pending or u['kind'] == 'entity')
        ]
    else:
        candidate_units = [u for u in units if (not entity_pending or u['kind'] in ('status_review', 'entity'))]

    while True:
        next_unit = None
        remaining: list[int] = []
        any_locked_in_scope = False
        for unit in candidate_units:
            unsolved = [idx for idx in unit['expected_indices'] if idx not in valid_merged and idx not in review_records]
            if not unsolved:
                continue
            free = [idx for idx in unsolved if idx not in locked_indices]
            if free:
                next_unit = unit
                remaining = free
                break
            any_locked_in_scope = True

        if next_unit is None:
            if any_locked_in_scope:
                return {
                    'schema_version': 2,
                    'state': 'waiting',
                    'worker_id': worker_id,
                    'stop_reason': 'all_current_stage_tasks_leased',
                    'active_workers': state.get_active_worker_tasks(),
                    'next_action': {'action': 'wait', 'work': str(work_dir)},
                }
            cur_reviews = len(review_records) + snapshot['review_count']
            if cur_reviews > 0 and only_chunk is None:
                return {
                    'schema_version': 2,
                    'state': 'review',
                    'review_count': max(len(review_records), snapshot['review_count']),
                    'stop_reason': 'mandatory_review_pending',
                    'next_action': {
                        'action': 'review',
                        'work': str(work_dir),
                        'review_file': str(work_dir / 'reports' / 'review.jsonl'),
                    },
                }
            # G02.20b: use the exact same classify_conflict / summarize_glossary_issues barrier as progress
            from translator.glossary_review_batch import summarize_glossary_issues
            _live_gsum = summarize_glossary_issues(work_dir)
            _blocking_g = int(_live_gsum.get('blocking_count', 0))
            if _blocking_g > 0 and only_chunk is None:
                return {
                    'schema_version': 2,
                    'state': 'review',
                    'review_count': snapshot.get('review_count', 0),
                    'glossary_issue_count': _blocking_g,
                    'stop_reason': 'glossary_review_pending',
                    'next_action': snapshot['next_action'],
                }
            if only_scope is not None:
                outside_remaining = any(
                    idx not in valid_merged and idx not in review_records
                    for u in units if u['kind'] not in only_scope
                    for idx in u['expected_indices']
                )
                if outside_remaining:
                    return {
                        'schema_version': 2,
                        'state': 'complete_partial',
                        'stop_reason': 'requested_scope_complete',
                        'effective_only': list(only_scope),
                        'next_action': {'action': 'reopen_without_only_to_continue', 'work': str(work_dir)},
                    }
            return {
                'schema_version': 2,
                'state': 'complete',
                **({'chunk': only_chunk} if only_chunk else {}),
                **({'effective_only': list(only_scope)} if only_scope is not None else {}),
                'next_action': snapshot['next_action'],
            }

        q_settings = _resolve_queue_settings(tool, work_dir, args, next_unit['kind'])
        context_tokens = q_settings['context_tokens']
        max_rows = q_settings['max_rows']
        pack_scenes = q_settings['pack_scenes']

        if next_unit.get('kind') == 'entity':
            from translator.glossary_live import entity_priority_key
            from translator.glossary_profile import GLOSSARY_PROFILE
            remaining = sorted(remaining, key=lambda idx: (entity_priority_key(esps[idx], GLOSSARY_PROFILE['entity_priority']), idx))
        selected, base_context = _pack_next_batch(
            tool,
            next_unit,
            remaining,
            esps,
            context_tokens=context_tokens,
            max_rows=max_rows,
            pack_scenes=pack_scenes,
            valid_merged=valid_merged,
        )
        break

    cfg = tool._estimate_config(None)
    cfg['context_tokens'] = context_tokens
    eff_out = min(cfg['max_output_tokens'], (context_tokens * 1600) // 4096) if 4096 <= context_tokens < 8192 else cfg['max_output_tokens']
    final_in_budget = max(512, context_tokens - eff_out - cfg['reserve_tokens'])
    db_arg = getattr(args, 'db', None)
    db_path = Path(db_arg).resolve() if db_arg else None
    task_counts = state.count_tasks()
    seq = sum(task_counts.values()) + 1
    w_tag = f'_{re.sub(r"[^A-Za-z0-9_-]", "", worker_id)[:12]}' if worker_id != 'default' else ''
    task_id = f"{next_unit['chunk']}_t{seq:04d}{w_tag}"

    def _assemble_payload(sel: list[int], base_ctx: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        s_ctx = _enrich_task_context(tool, work_dir, next_unit, sel, esps, valid_merged, base_ctx)
        r_fb = state.get_retry_feedback(sel)
        t_map: dict[str, str] = {}
        raw_meta: dict[str, dict[str, Any]] = {}
        k_map: dict[str, dict[str, Any]] = {}
        h_parts: list[str] = []
        fb_by_key: dict[str, dict[str, Any]] = {}
        speakers_rev: dict[str, str] = {}
        speakers_dict: dict[str, str] = {}
        scene_groups_out: list[dict[str, Any]] = []
        last_scene_edid: str | None = None

        from collections import Counter as _Counter
        grup_counts = _Counter(esps[i].findtext('GRUP') or '' for i in sel)
        champ_counts = _Counter(esps[i].findtext('CHAMP') or '' for i in sel)
        edid_counts = _Counter(esps[i].findtext('EDID') or '' for i in sel)
        default_meta: dict[str, str] = {}
        if grup_counts:
            top_g, top_gc = grup_counts.most_common(1)[0]
            if len(grup_counts) == 1 or top_gc >= 2:
                default_meta['grup'] = top_g
        if champ_counts:
            top_c, top_cc = champ_counts.most_common(1)[0]
            if len(champ_counts) == 1 or top_cc >= 2:
                default_meta['champ'] = top_c
        if (next_unit['kind'] != 'dialogue' or not pack_scenes) and edid_counts:
            top_e, top_ec = edid_counts.most_common(1)[0]
            if top_e and (len(edid_counts) == 1 or top_ec >= 2):
                default_meta['edid'] = top_e

        for pos, idx in enumerate(sel, 1):
            sk = str(pos)
            esp = esps[idx]
            orig = esp.findtext('ORIGINAL') or ''
            masked, markers = protect_text(orig)
            t_map[sk] = masked
            h_parts.append(orig)
            grup = esp.findtext('GRUP') or ''
            champ = esp.findtext('CHAMP') or ''
            edid = esp.findtext('EDID') or ''
            comm = tool._compact_meta(
                tool.strip_noisy_comm(esp.findtext('COMMENTAIRE') or ''),
            )

            me: dict[str, Any] = {}
            if grup != default_meta.get('grup'):
                me['grup'] = grup
            if champ != default_meta.get('champ'):
                me['champ'] = champ
            if (next_unit['kind'] != 'dialogue' or not pack_scenes) and edid != default_meta.get('edid'):
                me['edid'] = edid
            if comm:
                sp_id = speakers_rev.get(comm)
                if sp_id is None:
                    sp_id = f'S{len(speakers_dict) + 1}'
                    speakers_rev[comm] = sp_id
                    speakers_dict[sp_id] = comm
                me['sp'] = sp_id
            icon = tool._compact_icon_context(esp.findtext('ICON') or '')
            if icon:
                me['icon'] = icon
            if next_unit['kind'] == 'dialogue':
                sctx = _adjacent_sctx(tool, esps, idx)
                if sctx:
                    me['sctx'] = sctx
                if pack_scenes:
                    if last_scene_edid != edid or not scene_groups_out:
                        scene_groups_out.append({'edid': edid, 'keys': [sk]})
                        last_scene_edid = edid
                    else:
                        scene_groups_out[-1]['keys'].append(sk)
            if next_unit['kind'] == 'status_review':
                me['existing_translation'] = esp.findtext('TRADUIT') or ''
            if me:
                raw_meta[sk] = me

            k_map[sk] = {
                'idx': idx,
                'orig_sha256': _sha256_text(orig),
                'markers': markers,
                'chunk': next_unit['chunk'],
                'output_rel': next_unit['output_rel'],
            }
            if idx in r_fb:
                fb_by_key[sk] = r_fb[idx]
        for crow in s_ctx:
            h_parts.append(crow.get('orig', ''))
        glossary_targets = []
        for sk, masked_text in t_map.items():
            target_idx = int(k_map[sk]['idx'])
            esp = esps[target_idx]
            comment = esp.findtext('COMMENTAIRE') or ''
            glossary_targets.append({
                'key': sk,
                'text': esp.findtext('ORIGINAL') or masked_text,
                'grup': esp.findtext('GRUP') or '',
                'champ': esp.findtext('CHAMP') or '',
                'sex': 'М' if 'Sex : Мужчина' in comment else ('Ж' if 'Sex : Женщина' in comment else ''),
            })
        t_terms, target_terms = _select_relevant_terms(
            tool, work_dir, '\n'.join(h_parts), db_path=db_path,
            target_contexts=glossary_targets, with_target_terms=True,
        )
        # G02.15: merge live SQLite glossary hints into target_terms (+ required_terms for approved entries)
        required_terms: dict[str, list[str]] = {}
        try:
            from translator.glossary_live import get_live_hints, make_context_key, norm_term_key
            if state.db_path.is_file():
                _lconn = state._connect()
                try:
                    by_ctx: dict[str, list[dict[str, Any]]] = {}
                    for gt in glossary_targets:
                        ck = make_context_key(gt['grup'], gt['champ'], gt.get('sex', ''))
                        by_ctx.setdefault(ck, []).append(gt)
                    for ck, gts in by_ctx.items():
                        hints = get_live_hints(_lconn, [gt['text'] for gt in gts], ck)
                        for gt in gts:
                            tk = norm_term_key(gt['text'])
                            translation_hint = str(hints[tk].get('translation') or '') if tk in hints else ''
                            if translation_hint and not contains_explicit_profanity(translation_hint):
                                sk = gt['key']
                                h_info = hints[tk]
                                bucket = target_terms.setdefault(sk, {})
                                if gt['text'] not in bucket:
                                    bucket[gt['text']] = h_info['translation']
                                if h_info['strength'] == 'required' and bucket.get(gt['text']) == h_info['translation']:
                                    required_terms.setdefault(sk, []).append(gt['text'])
                finally:
                    _lconn.close()
        except sqlite3.Error as ex:
            tool._modern_fail(6, f'SQLITE GLOSSARY HINTS ERROR: {ex}')
        pl: dict[str, Any] = {
            'schema_version': 1,
            'task_id': task_id,
            'kind': next_unit['kind'],
            'chunk': next_unit['chunk'],
            'rules': build_base_rules(tool) + ' ' + KIND_RULES.get(next_unit['kind'], ''),
        }
        if default_meta:
            pl['default_meta'] = default_meta
        if t_terms:
            pl['terms'] = t_terms
        if target_terms:
            pl['target_terms'] = target_terms
        if required_terms:
            pl['required_terms'] = required_terms
        component_selector = getattr(tool, 'select_glossary_components', None)
        target_components = component_selector(work_dir, glossary_targets) if callable(component_selector) else {}
        if target_components:
            pl['components'] = target_components
        if speakers_dict:
            pl['speakers'] = speakers_dict
        if scene_groups_out:
            pl['scenes'] = scene_groups_out
        if s_ctx:
            pl['context'] = s_ctx
        if raw_meta:
            pl['target_meta'] = raw_meta
        pl['targets'] = t_map
        if fb_by_key:
            pl['repair_feedback'] = fb_by_key
        return pl, k_map

    # Final serialized JSON budget check: shrink batch if rendered payload exceeds token budget.
    scene_lookup_for_shrink = (
        _build_dialogue_scene_lookup(esps, set(next_unit['expected_indices']))
        if next_unit['kind'] == 'dialogue' and pack_scenes
        else {}
    )
    def _fits_budget(cand_sel: list[int]) -> tuple[bool, dict[str, Any], dict[str, Any]]:
        sel_edids = {esps[i].findtext('EDID') or '' for i in cand_sel}
        cand_ctx = [
            c for c in base_context
            if c.get('role') != 'scene_header' or not c.get('edid') or c.get('edid') in sel_edids
        ]
        cand_pl, cand_km = _assemble_payload(cand_sel, cand_ctx)
        _env_probe = {
            **cand_pl,
            'schema_version': 2,
            'project_id': project_id,
            'source_xml_sha256': manifest['source_xml_sha256'],
            'dispatch_id': f"{project_id[:12]}_{manifest['source_xml_sha256'][:8]}_0000000000",
        }
        serialized = json.dumps(_env_probe, ensure_ascii=False, separators=(',', ':'))
        _, actual_in = tool._token_bounds(serialized)
        actual_out = sum(tool._output_token_estimate(esps[i].findtext('ORIGINAL') or '', upper=True) for i in cand_sel)
        return (actual_in <= final_in_budget and actual_out <= eff_out), cand_pl, cand_km

    fits, payload, key_map = _fits_budget(selected)
    if not fits and len(selected) > 1:
        if scene_lookup_for_shrink:
            while len(selected) > 1:
                last_sc = scene_lookup_for_shrink.get(selected[-1])
                last_sc_id = last_sc['scene_idx'] if last_sc is not None else None
                trimmed = [
                    i for i in selected
                    if (scene_lookup_for_shrink.get(i) or {}).get('scene_idx') != last_sc_id
                ]
                selected = trimmed if trimmed else selected[:max(1, (len(selected) * 3) // 4)]
                fits, payload, key_map = _fits_budget(selected)
                if fits:
                    break
        else:
            # G04.18: binary search for the maximum fitting prefix of selected targets
            lo, hi = 1, len(selected) - 1
            best_sel, best_pl, best_km = selected[:1], payload, key_map
            while lo <= hi:
                mid = (lo + hi) // 2
                cand = selected[:mid]
                ok_mid, pl_mid, km_mid = _fits_budget(cand)
                if ok_mid:
                    best_sel, best_pl, best_km = cand, pl_mid, km_mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            selected, payload, key_map = best_sel, best_pl, best_km

    # P0.1: Check single-record book against full window budget (4096 / 8192); split safely if oversized.
    if next_unit['kind'] == 'book' and len(selected) == 1:
        b_idx = selected[0]
        b_orig = esps[b_idx].findtext('ORIGINAL') or ''
        b_sha = _sha256_text(b_orig)
        saved_parts = state.get_book_parts(b_idx, b_sha)
        serialized_single = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        _, single_in = tool._token_bounds(serialized_single)
        single_out = tool._output_token_estimate(b_orig, upper=True)
        needs_split = bool(saved_parts) or single_in > final_in_budget or single_out > eff_out

        if needs_split:
            def _send_book_to_review(reason: str) -> dict[str, Any]:
                state.mark_record_review(
                    idx=b_idx,
                    chunk=next_unit['chunk'],
                    output_rel=next_unit['output_rel'],
                    orig_sha256=b_sha,
                    reason=reason,
                )
                _append_review_jsonl(work_dir, b_idx, esps[b_idx], next_unit['chunk'], reason)
                # Try next unit/record instead of looping; if none left, return review state.
                return _issue_next_task(tool, work_dir, args, loaded=loaded)

            if not saved_parts:
                verse_reason = detect_unsplitable_literary_form(b_orig)
                if verse_reason is not None:
                    return _send_book_to_review(verse_reason)

                b_masked, b_markers = protect_text(b_orig)
                b_title = _book_title_for_idx(esps, b_idx)
                b_meta = extract_book_metadata(b_orig, title=b_title)
                # Estimate safe char budget per part accounting for rules, terms, continuity context, and output reserve
                base_overhead = max(350, single_in - tool._token_bounds(b_masked)[1] + 220)
                avail_in_tok = max(180, final_in_budget - base_overhead)
                avail_out_tok = max(180, int(eff_out * 0.72))
                # Conservative ~2.6 chars per token for English input / Russian output expansion
                part_max_chars = max(240, min(int(avail_in_tok * 2.6), int(avail_out_tok * 2.2)))

                parts = split_book_prose(b_masked, b_markers, max_chars=part_max_chars)
                if parts is None or len(parts) < 2:
                    return _send_book_to_review('book_no_safe_boundary' if parts is None else 'book_context_overflow')
                state.save_book_parts(
                    idx=b_idx,
                    orig_sha256=b_sha,
                    all_markers=b_markers,
                    book_meta=b_meta,
                    parts=parts,
                )
                saved_parts = state.get_book_parts(b_idx, b_sha)

            # B03: Pick first unaccepted part (pending or stale). Never silently restart part 0.
            cur_part = next((p for p in saved_parts if p['status'] != 'accepted'), None)
            if cur_part is None:
                return _send_book_to_review('book_assembly_failed_unlocalized')
            p_idx = int(cur_part['part_idx'])
            total_parts = int(cur_part['total_parts'])
            b_meta = cur_part['book_meta']

            def _build_part_payload(tail_chars: int, head_chars: int) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
                part_ctx: list[dict[str, Any]] = []
                # B02: Reuse existing plot_notes / 1c_book_ref bound to this book within budget
                for crow in payload.get('context', []):
                    if crow.get('role') == 'plot_notes':
                        part_ctx.append(crow)
                    elif crow.get('role') in ('1c_book_ref', 'book_1c_ref'):
                        if crow.get('for_target') in (None, '1'):
                            ref_copy = dict(crow)
                            ref_copy['role'] = '1c_book_ref'
                            ru_1c = str(ref_copy.get('ru_1c') or '')
                            max_ref_chars = max(200, min(800, int(final_in_budget * 0.45)))
                            if len(ru_1c) > max_ref_chars:
                                ref_copy['ru_1c'] = ru_1c[:max_ref_chars]
                                ref_copy['truncated'] = True
                            part_ctx.append(ref_copy)
                if p_idx > 0 and tail_chars > 0:
                    prev_p = saved_parts[p_idx - 1]
                    prev_orig_tail = tail_sentences(prev_p['masked'], count=2, max_chars=tail_chars)
                    prev_tr_tail = tail_sentences(prev_p.get('translation') or '', count=2, max_chars=tail_chars)
                    if prev_orig_tail or prev_tr_tail:
                        part_ctx.append({
                            'role': 'previous_part_tail',
                            'read_only': True,
                            'part_number': p_idx,
                            'orig': prev_orig_tail,
                            'translation': prev_tr_tail,
                        })
                if p_idx + 1 < total_parts and head_chars > 0:
                    nxt_p = saved_parts[p_idx + 1]
                    nxt_head = head_sentences(nxt_p['masked'], count=2, max_chars=head_chars)
                    if nxt_head:
                        part_ctx.append({
                            'role': 'next_part_head',
                            'read_only': True,
                            'part_number': p_idx + 2,
                            'orig': nxt_head,
                        })

                part_esp = esps[b_idx]
                part_comment = part_esp.findtext('COMMENTAIRE') or ''
                p_terms, p_target_terms = _select_relevant_terms(
                    tool, work_dir, cur_part['masked'], db_path=db_path,
                    target_contexts=[{
                        'key': '1', 'text': cur_part['masked'],
                        'grup': part_esp.findtext('GRUP') or 'BOOK',
                        'champ': part_esp.findtext('CHAMP') or 'DESC',
                        'sex': 'М' if 'Sex : Мужчина' in part_comment else ('Ж' if 'Sex : Женщина' in part_comment else ''),
                    }],
                    with_target_terms=True,
                )
                bp_info: dict[str, Any] = {
                    'part_index': p_idx,
                    'part_number': p_idx + 1,
                    'total_parts': total_parts,
                    'open_tags': cur_part['open_tags'],
                    **b_meta,
                }
                if cur_part.get('boundary_note'):
                    bp_info['boundary_note'] = cur_part['boundary_note']
                if cur_part['status'] == 'stale':
                    bp_info['recheck_after_earlier_edit'] = True

                pl_part: dict[str, Any] = {
                    'schema_version': 1,
                    'task_id': task_id,
                    'kind': 'book',
                    'chunk': next_unit['chunk'],
                    'book_part': bp_info,
                    'rules': (
                        build_base_rules(tool) + ' ' + KIND_RULES.get('book', '')
                        + ' Переведи только targets (часть книги); previous_part_tail и next_part_head только для чтения и не дублируются.'
                    ),
                    'default_meta': {'grup': esps[b_idx].findtext('GRUP') or 'BOOK', 'champ': esps[b_idx].findtext('CHAMP') or 'DESC'},
                }
                if p_terms:
                    pl_part['terms'] = p_terms
                if p_target_terms:
                    pl_part['target_terms'] = p_target_terms
                component_selector = getattr(tool, 'select_glossary_components', None)
                part_components = component_selector(work_dir, [{
                    'key': '1', 'text': cur_part['masked'],
                    'grup': part_esp.findtext('GRUP') or 'BOOK',
                    'champ': part_esp.findtext('CHAMP') or 'DESC',
                    'sex': 'М' if 'Sex : Мужчина' in part_comment else ('Ж' if 'Sex : Женщина' in part_comment else ''),
                }]) if callable(component_selector) else {}
                if part_components:
                    pl_part['components'] = part_components
                if part_ctx:
                    pl_part['context'] = part_ctx
                pl_part['targets'] = {'1': cur_part['masked']}
                km_part = {
                    '1': {
                        'idx': b_idx,
                        'orig_sha256': b_sha,
                        'markers': cur_part['part_markers'],
                        'chunk': next_unit['chunk'],
                        'output_rel': next_unit['output_rel'],
                        'book_part': {
                            'part_idx': p_idx,
                            'total_parts': total_parts,
                            'part_markers': cur_part['part_markers'],
                        },
                    }
                }
                return pl_part, km_part

            fitted = False
            for t_c, h_c in ((320, 260), (180, 140), (0, 0)):
                cand_pl, cand_km = _build_part_payload(t_c, h_c)
                ser_cand = json.dumps(cand_pl, ensure_ascii=False, separators=(',', ':'))
                _, c_in = tool._token_bounds(ser_cand)
                c_out = tool._output_token_estimate(cur_part['masked'], upper=True)
                if c_in <= final_in_budget and c_out <= eff_out:
                    payload, key_map = cand_pl, cand_km
                    fitted = True
                    break
            if not fitted:
                return _send_book_to_review('book_context_overflow')

    targets = payload['targets']
    part_index_for_dispatch: int | None = None
    if isinstance(payload.get('book_part'), dict):
        part_index_for_dispatch = int(payload['book_part']['part_index'])
    part_suffix = f'_p{part_index_for_dispatch}' if part_index_for_dispatch is not None else ''
    dispatch_id = f"{project_id[:12]}_{manifest['source_xml_sha256'][:8]}_{uuid.uuid4().hex[:10]}{part_suffix}"
    payload['schema_version'] = 2
    payload['project_id'] = project_id
    payload['source_xml_sha256'] = manifest['source_xml_sha256']
    payload['dispatch_id'] = dispatch_id
    if part_index_for_dispatch is not None:
        payload['part_index'] = part_index_for_dispatch

    state.tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = state.tasks_dir / f'{task_id}.json'

    # G04.6: build non-generic term leases for entity tasks so parallel workers do not duplicate terms
    term_leases: list[tuple[str, str]] = []
    if next_unit['kind'] == 'entity':
        from translator.glossary_live import make_context_key as _mk_ctx
        for _km in key_map.values():
            if isinstance(_km, dict) and 'idx' in _km:
                _li = int(_km['idx'])
                if 0 <= _li < len(esps):
                    _le = esps[_li]
                    _lt = (_le.findtext('ORIGINAL') or '').strip()
                    _lcomm = _le.findtext('COMMENTAIRE') or ''
                    _lsex = 'М' if 'Sex : Мужчина' in _lcomm else ('Ж' if 'Sex : Женщина' in _lcomm else '')
                    _lc = _mk_ctx(_le.findtext('GRUP') or '', _le.findtext('CHAMP') or '', _lsex)
                    if _lt:
                        term_leases.append((_lt, _lc))

    _write_compact_json_atomic(task_file, payload)
    try:
        state.create_task(
            task_id=task_id,
            kind=next_unit['kind'],
            chunk=next_unit['chunk'],
            output_rel=next_unit['output_rel'],
            task_file=str(task_file),
            source_xml_sha256=manifest['source_xml_sha256'],
            key_map=key_map,
            dispatch_id=dispatch_id,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            term_leases=term_leases,
        )
    except TaskConflictError:
        try:
            task_file.unlink(missing_ok=True)
        except OSError:
            pass
        return {
            'schema_version': 2,
            'state': 'busy',
            'worker_id': worker_id,
            'stop_reason': 'all_current_stage_tasks_leased',
            'active_workers': state.get_active_worker_tasks(),
            'next_action': {
                'action': 'wait',
                'reason': 'all_current_stage_tasks_leased',
            },
        }
    resp = {
        'schema_version': 2,
        'state': 'ready',
        'task_id': task_id,
        'dispatch_id': dispatch_id,
        'project_id': project_id,
        'source_xml_sha256': manifest['source_xml_sha256'],
        'kind': next_unit['kind'],
        'chunk': next_unit['chunk'],
        'task_file': str(task_file),
        'target_count': len(targets),
        'next_action': {
            'action': 'submit-task',
            'work': str(work_dir),
            'task_id': task_id,
        },
    }
    if worker_id != 'default':
        resp['worker_id'] = worker_id
    if part_index_for_dispatch is not None:
        resp['part_index'] = part_index_for_dispatch
    if inline_mode in ('auto', 'always'):
        resp['_inline_payload'] = payload
    return resp


def cmd_next_task(tool, args) -> None:
    work_dir = Path(args.work).resolve()
    inline_mode = str(getattr(args, 'inline', 'off') or 'off')
    inline_max_bytes = max(128, int(getattr(args, 'inline_max_bytes', 8192) or 8192))
    resp = _issue_next_task(tool, work_dir, args)
    payload = resp.pop('_inline_payload', None)
    out = _serialize_stdout_with_inline_limit(
        tool,
        resp,
        payload_container=resp,
        payload=payload,
        inline_mode=inline_mode,
        inline_max_bytes=inline_max_bytes,
        work_dir=work_dir,
        task_id=str(resp.get('task_id') or 'next_task'),
    )
    print(out)


def _ensure_derived_outputs(
    tool,
    work_dir: Path,
    manifest: dict[str, Any],
    registry: dict[str, Any],
    esps: list,
    state: ProjectState,
    output_rel: str,
) -> tuple[bool, dict[str, Any] | None]:
    """Publish out/<file>.json from SQLite if missing; skip identical; on divergence keep manual out/ edit and save DB copy outside out/."""
    expected_indices = list(registry['outputs'][output_rel]['expected_indices'])
    validated_for_output = state.get_validated_records(output_rel)
    published = False
    conflict: dict[str, Any] | None = None
    if expected_indices and all(idx in validated_for_output for idx in expected_indices):
        out_path = work_dir / Path(output_rel)
        out_payload = {str(idx): validated_for_output[idx] for idx in expected_indices}
        need_write = True
        if out_path.is_file():
            try:
                existing = json.loads(out_path.read_text(encoding='utf-8'))
                if existing == out_payload:
                    need_write = False
                elif (
                    isinstance(existing, dict)
                    and existing.keys() < out_payload.keys()
                    and all(out_payload[k] == v for k, v in existing.items())
                ):
                    # Safe growth (e.g. after --extend-scope): existing file is a strict subset with identical values.
                    need_write = True
                else:
                    # P0.2: Divergence between manual out/<file>.json and SQLite!
                    # Keep manual edit in out/ untouched, save DB version outside out/, and report conflict.
                    need_write = False
                    conflicts_dir = work_dir / 'state' / 'conflicts'
                    conflicts_dir.mkdir(parents=True, exist_ok=True)
                    db_copy = conflicts_dir / f'{Path(output_rel).stem}.db.json'
                    tool._write_json_atomic(db_copy, out_payload)
                    conflict = {
                        'output_rel': output_rel,
                        'out_file': str(out_path),
                        'db_copy': str(db_copy),
                        'reason': 'manual_edit_diverges_from_sqlite',
                    }
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                # Corrupt/unparseable file on disk -> also treat as conflict without overwriting manual file
                need_write = False
                conflicts_dir = work_dir / 'state' / 'conflicts'
                conflicts_dir.mkdir(parents=True, exist_ok=True)
                db_copy = conflicts_dir / f'{Path(output_rel).stem}.db.json'
                tool._write_json_atomic(db_copy, out_payload)
                conflict = {
                    'output_rel': output_rel,
                    'out_file': str(out_path),
                    'db_copy': str(db_copy),
                    'reason': 'unreadable_out_file_diverges_from_sqlite',
                }
        if need_write:
            tool._write_json_atomic(out_path, out_payload)
        published = conflict is None

        if conflict is None:
            # Create the master glossary once, then merge terms from newly published entity rows.
            ent_rels = [
                f'out/{name}.json'
                for name, info in manifest.get('chunks', {}).items()
                if info.get('type') == 'entity'
            ]
            if output_rel in ent_rels and all((work_dir / Path(rel)).is_file() for rel in ent_rels):
                glossary_missing = False
                if not need_write:
                    glossary_check = getattr(tool, '_glossary_outputs_need_rebuild', None)
                    glossary_missing = (
                        bool(glossary_check(work_dir))
                        if callable(glossary_check)
                        else (
                            not (work_dir / 'glossary.json').is_file()
                            or not (work_dir / 'GLOSSARY.md').is_file()
                            or not (work_dir / 'glossary_conflicts.json').is_file()
                            or not (work_dir / 'glossary_components.json').is_file()
                        )
                    )
                if need_write or glossary_missing:
                    import argparse, contextlib, io, os, time
                    lock_path = work_dir / 'state' / '.glossary_rebuild.lock'
                    lock_path.parent.mkdir(parents=True, exist_ok=True)
                    acquired = False
                    for _attempt in range(240):
                        try:
                            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                            os.write(fd, str(os.getpid()).encode('ascii'))
                            os.close(fd)
                            acquired = True
                            break
                        except FileExistsError:
                            try:
                                if time.time() - lock_path.stat().st_mtime > 120.0:
                                    lock_path.unlink(missing_ok=True)
                                    continue
                            except OSError:
                                continue
                            time.sleep(0.25)
                    try:
                        # Re-check inside lock: another worker may have just finished rebuilding.
                        if need_write or not callable(glossary_check) or bool(glossary_check(work_dir)):
                            with contextlib.redirect_stdout(io.StringIO()):
                                changed_indices = expected_indices if need_write else []
                                tool.cmd_update_glossary(
                                    argparse.Namespace(work=str(work_dir), indices=changed_indices)
                                )
                    finally:
                        if acquired:
                            lock_path.unlink(missing_ok=True)

            # Rebuild plot_notes.json once all quest chunks are published.
            quest_rels = [
                f'out/{name}.json'
                for name, info in manifest.get('chunks', {}).items()
                if info.get('type') == 'quest'
            ]
            if output_rel in quest_rels and all((work_dir / Path(rel)).is_file() for rel in quest_rels):
                if need_write or not (work_dir / 'state' / 'plot_notes.json').is_file():
                    from translator import pipeline
                    all_valid, _, _ = _get_validated_map(tool, work_dir, esps, registry, state)
                    pipeline.build_plot_summary_python(work_dir, esps, all_valid)

    return published, conflict


def reconcile_completed_outputs(
    tool,
    work_dir: Path,
    manifest: dict[str, Any],
    registry: dict[str, Any],
    esps: list,
    state: ProjectState,
) -> dict[str, Any]:
    """Recover missing completed out/*.json files from SQLite; skip matching; flag conflicts without overwriting."""
    recovered: list[str] = []
    conflicts: list[dict[str, Any]] = []
    if not state.db_path.is_file():
        return {'recovered': recovered, 'conflicts': conflicts}
    for output_rel in sorted(registry.get('outputs', {})):
        out_path = work_dir / Path(output_rel)
        existed_before = out_path.is_file()
        published, conflict = _ensure_derived_outputs(tool, work_dir, manifest, registry, esps, state, output_rel)
        if conflict is not None:
            conflicts.append(conflict)
        elif published and not existed_before:
            recovered.append(output_rel)
    conflicts_file = work_dir / 'state' / 'conflicts' / 'conflicts.json'
    if conflicts:
        conflicts_file.parent.mkdir(parents=True, exist_ok=True)
        tool._write_json_atomic(conflicts_file, {'conflicts': conflicts})
    elif conflicts_file.is_file():
        try:
            conflicts_file.unlink()
        except OSError:
            pass
    return {'recovered': recovered, 'conflicts': conflicts}


def _validate_envelope_binding(
    tool,
    raw_response: dict[str, Any],
    expected_task_id: str,
    *,
    expected_dispatch_id: str | None = None,
    expected_project_id: str | None = None,
    expected_source_sha: str | None = None,
    expected_part_index: int | None = None,
) -> None:
    declared_id = raw_response.get('task_id') or raw_response.get('task')
    if declared_id is not None and str(declared_id) != expected_task_id:
        tool._modern_fail(
            3,
            f'TASK MISMATCH: response declares task_id {declared_id!r}, expected {expected_task_id!r}',
        )
    declared_project = raw_response.get('project_id')
    if declared_project is not None and expected_project_id and str(declared_project) != expected_project_id:
        tool._modern_fail(
            3,
            f'PROJECT MISMATCH: response declares project_id {declared_project!r}, expected {expected_project_id!r}',
        )
    declared_sha = raw_response.get('source_xml_sha256')
    if declared_sha is not None and expected_source_sha and str(declared_sha) != expected_source_sha:
        tool._modern_fail(
            3,
            f'SOURCE MISMATCH: response declares source_xml_sha256 {declared_sha!r}, expected {expected_source_sha!r}',
        )
    if expected_dispatch_id is not None:
        declared_dispatch = raw_response.get('dispatch_id')
        if declared_id is None and declared_dispatch is None:
            tool._modern_fail(
                3,
                'TASK MISMATCH: response must declare task_id and dispatch_id for newly issued tasks',
            )
        if declared_dispatch is not None and str(declared_dispatch) != expected_dispatch_id:
            tool._modern_fail(
                3,
                f'TASK MISMATCH: response declares dispatch_id {declared_dispatch!r}, expected {expected_dispatch_id!r}',
            )
        if declared_dispatch is None:
            tool._modern_fail(
                3,
                f'TASK MISMATCH: response missing required dispatch_id (expected {expected_dispatch_id!r})',
            )
        if expected_part_index is not None:
            declared_part = raw_response.get('part_index')
            if declared_part is not None and int(declared_part) != expected_part_index:
                tool._modern_fail(
                    3,
                    f'BOOK PART MISMATCH: response declares part_index {declared_part!r}, expected {expected_part_index!r}',
                )


def _extract_response_translations(
    tool,
    raw_response: Any,
    expected_task_id: str,
    *,
    expected_dispatch_id: str | None = None,
    expected_project_id: str | None = None,
    expected_source_sha: str | None = None,
    expected_part_index: int | None = None,
) -> dict[str, Any]:
    """Validate response envelope binding (P0.3) while keeping legacy format for pre-P0.3 tasks (dispatch_id=None)."""
    if not isinstance(raw_response, dict):
        tool._modern_fail(3, 'INVALID RESPONSE: response must be a JSON object mapping target keys to strings')

    is_envelope = 'translations' in raw_response and isinstance(raw_response.get('translations'), dict)
    allowed_env_keys = {'task_id', 'task', 'dispatch_id', 'project_id', 'source_xml_sha256', 'part_index', 'translations'}

    if is_envelope:
        extra_env = set(raw_response.keys()) - allowed_env_keys
        if extra_env:
            tool._modern_fail(3, f'INVALID RESPONSE: unexpected envelope key(s): {", ".join(sorted(extra_env))}')
        _validate_envelope_binding(
            tool,
            raw_response,
            expected_task_id,
            expected_dispatch_id=expected_dispatch_id,
            expected_project_id=expected_project_id,
            expected_source_sha=expected_source_sha,
            expected_part_index=expected_part_index,
        )
        return raw_response['translations']

    # Non-envelope (flat) format: allowed ONLY for legacy tasks issued before P0.3 (dispatch_id is None)
    if expected_dispatch_id is not None:
        tool._modern_fail(
            3,
            f'TASK MISMATCH: newly issued task {expected_task_id!r} requires JSON envelope with task_id and dispatch_id',
        )
    if 'task_id' in raw_response and str(raw_response['task_id']) != expected_task_id:
        tool._modern_fail(
            3,
            f'TASK MISMATCH: response declares task_id {raw_response["task_id"]!r}, expected {expected_task_id!r}',
        )
    return raw_response


def _summarize_warnings(warnings_list: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for w in warnings_list:
        key = w.split(':', 1)[0] if ':' in w else w
        counts[key] = counts.get(key, 0) + 1
    return counts


def cmd_submit_task(tool, args) -> None:
    work_dir = Path(args.work).resolve()
    raw_resp_arg = str(args.response)
    stdin_text: str | None = None
    canonical_answer_path: Path | None = None
    response_path: Path | None = None
    if raw_resp_arg == '-':
        # G04.14 / CORE-05: keep stdin in memory and only publish state/answers/<task_id>.json once accepted.
        try:
            stdin_text = sys.stdin.buffer.read().decode('utf-8-sig')
        except UnicodeDecodeError as ex:
            tool._modern_fail(3, f'INVALID RESPONSE: {ex}')
        canonical_answer_path = (work_dir / 'state' / 'answers' / f'{args.task_id}.json').resolve()
    else:
        response_path = Path(raw_resp_arg).resolve()
        out_dir = (work_dir / 'out').resolve()
        if response_path == out_dir or out_dir in response_path.parents:
            tool._modern_fail(2, f'ARGUMENT ERROR: --response must be stored outside {out_dir}')
        if not response_path.is_file():
            tool._modern_fail(2, f'ARGUMENT ERROR: response file not found: {response_path}')

    def _publish_stdin_answer() -> None:
        if stdin_text is None or canonical_answer_path is None:
            return
        canonical_answer_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_ans = canonical_answer_path.with_name(f'.{canonical_answer_path.name}.{uuid.uuid4().hex}.tmp')
        try:
            tmp_ans.write_text(stdin_text, encoding='utf-8')
            tmp_ans.replace(canonical_answer_path)
        except Exception:
            try:
                if tmp_ans.exists():
                    tmp_ans.unlink()
            except OSError:
                pass
            raise

    manifest, registry, esps = _load_project_context(tool, work_dir)
    state = ProjectState(work_dir)
    loaded = (manifest, registry, esps, state)
    want_next = bool(getattr(args, 'next', False))
    task = state.get_task(args.task_id)
    if task is None:
        tool._modern_fail(3, f'TASK ERROR: unknown task_id {args.task_id!r} for project {work_dir}')
    if task['source_xml_sha256'] != manifest['source_xml_sha256']:
        tool._modern_fail(6, f'INCOMPATIBLE WORK: task {args.task_id!r} belongs to a different source fingerprint')

    try:
        raw_text = stdin_text if stdin_text is not None else response_path.read_text(encoding='utf-8-sig')
        raw_source = '<stdin>' if stdin_text is not None else str(response_path)
        raw_obj = loads_strict_json(raw_text, raw_source)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as ex:
        tool._modern_fail(3, f'INVALID RESPONSE: {ex}')
    def _emit_submit_result(res: dict[str, Any]) -> None:
        inline_mode = str(getattr(args, 'inline', 'off') or 'off')
        inline_max_bytes = max(128, int(getattr(args, 'inline_max_bytes', 8192) or 8192))
        nt_payload = None
        nt_container = None
        if want_next:
            nt_res = _issue_next_task(tool, work_dir, args, loaded=loaded)
            nt_payload = nt_res.pop('_inline_payload', None)
            nt_container = nt_res
            res['next_task'] = nt_res
            res['next_action'] = nt_res.get('next_action', res.get('next_action'))
        out = _serialize_stdout_with_inline_limit(
            tool,
            res,
            payload_container=nt_container,
            payload=nt_payload,
            inline_mode=inline_mode if want_next else 'off',
            inline_max_bytes=inline_max_bytes,
            work_dir=work_dir,
            task_id=str(args.task_id),
        )
        print(out)

    km_for_check: dict[str, dict[str, Any]] = json.loads(task['key_map_json'])
    first_km = next(iter(km_for_check.values()), {}) if isinstance(km_for_check, dict) else {}
    expected_part_idx = (
        int(first_km['book_part']['part_idx'])
        if isinstance(first_km, dict) and isinstance(first_km.get('book_part'), dict)
        else None
    )
    expected_project_id = state.get_meta().get('project_id', manifest['source_xml_sha256'][:16])

    # P0.1d / CORE-01: Allow agent to explicitly request human review for unsplitable / whole-text-dependent books
    if isinstance(raw_obj, dict) and raw_obj.get('request_review') is True:
        _validate_envelope_binding(
            tool,
            raw_obj,
            args.task_id,
            expected_dispatch_id=task.get('dispatch_id'),
            expected_project_id=expected_project_id,
            expected_source_sha=manifest['source_xml_sha256'],
            expected_part_index=expected_part_idx,
        )
        worker_arg = getattr(args, 'worker', None)
        expected_worker_id = (
            str(worker_arg).strip()
            if worker_arg is not None and str(worker_arg).strip()
            else (task.get('worker_id') or 'default')
        )
        expected_dispatch_id = task.get('dispatch_id')
        if task['status'] != 'open':
            tool._modern_fail(
                3,
                f"STALE RESPONSE: task {args.task_id!r} has status {task['status']!r}; request a fresh task via next-task.",
            )
        reason = str(raw_obj.get('reason') or 'agent_requested_review').strip()[:200]
        rev_sha = hashlib.sha256(
            json.dumps({'request_review': True, 'reason': reason}, ensure_ascii=False, sort_keys=True).encode('utf-8')
        ).hexdigest()
        rev_indices: list[int] = []
        journal_entries: list[tuple[int, str]] = []
        for meta in km_for_check.values():
            r_idx = int(meta['idx'])
            if not (0 <= r_idx < len(esps)):
                tool._modern_fail(6, f'INCOMPATIBLE WORK: out-of-range record index {r_idx}')
            orig_now = esps[r_idx].findtext('ORIGINAL') or ''
            if _sha256_text(orig_now) != meta['orig_sha256']:
                tool._modern_fail(6, f'INCOMPATIBLE WORK: source text changed for index {r_idx}')
            if r_idx not in rev_indices:
                rev_indices.append(r_idx)
                journal_entries.append((r_idx, meta['chunk']))

        now_iso = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        now_ts = time.time()
        conn = state._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            task_row = conn.execute(
                'SELECT status, response_sha256, worker_id, dispatch_id, lease_until FROM tasks WHERE task_id = ?',
                (args.task_id,),
            ).fetchone()
            if task_row is None:
                raise LeaseConflictError(f'Unknown task_id {args.task_id!r}')
            t_status = str(task_row['status'] or '')
            if t_status == 'expired':
                raise LeaseConflictError(f'Lease expired for task {args.task_id!r}')
            if t_status != 'open':
                raise LeaseConflictError(
                    f'Task {args.task_id!r} has status {t_status!r}; request a fresh task via next-task.'
                )
            if task_row['lease_until'] is not None and float(task_row['lease_until']) < now_ts:
                raise LeaseConflictError(f'Lease expired for task {args.task_id!r}')
            if (task_row['worker_id'] or 'default') != expected_worker_id:
                raise LeaseConflictError(
                    f'Owner mismatch for task {args.task_id!r}: expected {task_row["worker_id"]!r}, got {expected_worker_id!r}'
                )
            if (
                expected_dispatch_id is not None
                and task_row['dispatch_id'] is not None
                and task_row['dispatch_id'] != expected_dispatch_id
            ):
                raise LeaseConflictError(
                    f'Dispatch mismatch for task {args.task_id!r}: expected {task_row["dispatch_id"]!r}, got {expected_dispatch_id!r}'
                )
            seen_rev: set[int] = set()
            for meta in km_for_check.values():
                r_idx = int(meta['idx'])
                if r_idx in seen_rev:
                    continue
                seen_rev.add(r_idx)
                conn.execute(
                    '''
                    INSERT INTO records (
                        idx, chunk, output_rel, status, translation, orig_sha256,
                        attempts, last_error, warnings_json, updated_at
                    ) VALUES (?, ?, ?, 'review', '', ?, 1, ?, '[]', ?)
                    ON CONFLICT(idx) DO UPDATE SET
                        status = CASE WHEN records.status = 'validated' THEN 'validated' ELSE 'review' END,
                        last_error = CASE WHEN records.status = 'validated' THEN records.last_error ELSE excluded.last_error END,
                        updated_at = excluded.updated_at
                    ''',
                    (r_idx, meta['chunk'], meta['output_rel'], meta['orig_sha256'], reason, now_iso),
                )
                conn.execute('DELETE FROM book_parts WHERE idx = ?', (r_idx,))
            conn.execute(
                "UPDATE tasks SET status = 'closed', response_sha256 = ?, closed_at = ? WHERE task_id = ?",
                (rev_sha, now_iso, args.task_id),
            )
            from translator.glossary_live import release_dispatch_terms
            release_dispatch_terms(
                conn,
                task_id=args.task_id,
                dispatch_id=expected_dispatch_id or '',
            )
            conn.commit()
        except LeaseConflictError as ex:
            conn.rollback()
            tool._modern_fail(3, f'STALE RESPONSE: {ex}')
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        _publish_stdin_answer()
        for r_idx, chunk_name in journal_entries:
            _append_review_jsonl(work_dir, r_idx, esps[r_idx], chunk_name, reason)

        snapshot = build_progress_snapshot(tool, work_dir, loaded=loaded)
        _emit_submit_result({
            'schema_version': 1,
            'task_id': args.task_id,
            'status': 'review_requested',
            'review_indices': rev_indices,
            'reason': reason,
            'accepted': 0,
            'rejected': 0,
            'output_published': False,
            'next_action': snapshot['next_action'],
        })
        return

    raw_response = _extract_response_translations(
        tool,
        raw_obj,
        args.task_id,
        expected_dispatch_id=task.get('dispatch_id'),
        expected_project_id=expected_project_id,
        expected_source_sha=manifest['source_xml_sha256'],
        expected_part_index=expected_part_idx,
    )

    canonical_sha = hashlib.sha256(
        json.dumps(raw_response, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    ).hexdigest()

    key_map: dict[str, dict[str, Any]] = json.loads(task['key_map_json'])
    output_rel = task['output_rel']
    if task['status'] == 'closed':
        if task['response_sha256'] == canonical_sha:
            published, conflict = _ensure_derived_outputs(tool, work_dir, manifest, registry, esps, state, output_rel)
            snapshot = build_progress_snapshot(tool, work_dir, loaded=loaded)
            res_closed: dict[str, Any] = {
                'schema_version': 1,
                'task_id': args.task_id,
                'status': 'already_closed',
                'accepted': 0,
                'already_accepted': len(key_map),
                'rejected': 0,
                'output_published': published,
                'next_action': snapshot['next_action'],
            }
            if conflict is not None:
                res_closed['conflict'] = conflict
            _emit_submit_result(res_closed)
            return
        tool._modern_fail(
            3,
            f'STALE RESPONSE: task {args.task_id!r} is already closed with a different response; '
            'explicit review edit is required to change accepted translations.',
        )
    if task['status'] == 'partial' and task['response_sha256'] == canonical_sha:
        published, conflict = _ensure_derived_outputs(tool, work_dir, manifest, registry, esps, state, output_rel)
        snapshot = build_progress_snapshot(tool, work_dir, loaded=loaded)
        res_partial: dict[str, Any] = {
            'schema_version': 1,
            'task_id': args.task_id,
            'status': 'already_partial',
            'accepted': 0,
            'rejected': 0,
            'output_published': published,
            'next_action': snapshot['next_action'],
        }
        if conflict is not None:
            res_partial['conflict'] = conflict
        _emit_submit_result(res_partial)
        return
    if task['status'] != 'open':
        tool._modern_fail(
            3,
            f"STALE RESPONSE: task {args.task_id!r} has status {task['status']!r}; request a fresh task via next-task.",
        )

    extra_keys = sorted(k for k in raw_response if k not in key_map)
    if extra_keys:
        tool._modern_fail(3, f'INVALID RESPONSE: unexpected key(s) not in targets: {", ".join(extra_keys[:10])}')

    accepted: dict[int, dict[str, Any]] = {}
    rejected: dict[int, dict[str, Any]] = {}
    rejected_details: dict[str, list[str]] = {}
    all_warnings: list[str] = []
    normalized_count = 0
    part_accepted_count = 0
    book_part_progress: dict[str, Any] | None = None
    book_part_accepts: list[dict[str, Any]] = []
    clear_book_indices: list[int] = []

    for short_key, value in raw_response.items():
        meta = key_map[short_key]
        idx = int(meta['idx'])
        orig_now = esps[idx].findtext('ORIGINAL') or ''
        if _sha256_text(orig_now) != meta['orig_sha256']:
            tool._modern_fail(6, f'INCOMPATIBLE WORK: source text changed for index {idx}')
        if not isinstance(value, str) or not value.strip():
            rejected[idx] = {
                'chunk': meta['chunk'],
                'output_rel': meta['output_rel'],
                'orig_sha256': meta['orig_sha256'],
                'translation': '' if not isinstance(value, str) else value,
                'error': 'empty_or_non_string_translation',
            }
            rejected_details[short_key] = ['empty_or_non_string_translation']
            continue

        # P0.1e: Book part submission & deterministic reassembly
        if 'book_part' in meta:
            bp_meta = meta['book_part']
            p_idx = int(bp_meta['part_idx'])
            p_markers = list(bp_meta['part_markers'])
            part_rows = state.get_book_parts(idx, meta['orig_sha256'])
            if not part_rows or p_idx >= len(part_rows):
                tool._modern_fail(3, f'TASK ERROR: missing book_parts state for idx={idx}, part={p_idx}')
            part_orig_masked = part_rows[p_idx]['masked']
            norm_val, was_norm = normalize_prose_outside_markers(
                value,
                p_markers,
                grup=esps[idx].findtext('GRUP') or '',
                champ=esps[idx].findtext('CHAMP') or '',
                forbidden_glyphs=getattr(tool, 'FORBIDDEN_GLYPHS', None),
            )
            restored_part, marker_errors = restore_text(norm_val, p_markers, original_text=part_orig_masked)
            if marker_errors or restored_part is None:
                rejected[idx] = {
                    'chunk': meta['chunk'],
                    'output_rel': meta['output_rel'],
                    'orig_sha256': meta['orig_sha256'],
                    'translation': value,
                    'error': ','.join(marker_errors),
                }
                rejected_details[short_key] = marker_errors
                continue
            corruption = detect_transport_corruption(part_orig_masked, restored_part)
            if corruption:
                rejected[idx] = {
                    'chunk': meta['chunk'],
                    'output_rel': meta['output_rel'],
                    'orig_sha256': meta['orig_sha256'],
                    'translation': restored_part,
                    'error': corruption,
                }
                rejected_details[short_key] = [corruption]
                continue

            # B01/W02: Simulate acceptance in memory; commit book_parts + final record + task close atomically!
            existing_parts = state.get_book_parts(idx, meta['orig_sha256'])
            part_map = {int(p['part_idx']): dict(p) for p in existing_parts}
            if p_idx in part_map:
                part_map[p_idx]['status'] = 'accepted'
                part_map[p_idx]['translation'] = norm_val
            ordered_parts = [part_map[k] for k in sorted(part_map)]
            total_p = len(ordered_parts)
            done_p = sum(1 for p in ordered_parts if p['status'] == 'accepted' and p['translation'] is not None)
            all_acc = total_p > 0 and done_p == total_p
            part_prog = {'done': done_p, 'total': total_p, 'all_accepted': all_acc, 'stale_marked': 0}

            if was_norm:
                normalized_count += 1
            book_part_accepts.append({'idx': idx, 'part_idx': p_idx, 'translation': norm_val})
            if not all_acc:
                # Part accepted; book not complete yet — close this part task and issue next part.
                part_accepted_count += 1
                book_part_progress = part_prog
                continue

            # All parts accepted -> reassemble full book and run full-record validation!
            full_masked = ''.join((p['translation'] or '') + p['sep'] for p in ordered_parts)
            all_markers = ordered_parts[0]['all_markers']
            restored_full, full_marker_errors = restore_text(full_masked, all_markers, original_text=orig_now)
            if full_marker_errors or restored_full is None:
                # B03: preserve accepted parts and route unlocalized assembly error to review
                state.mark_record_review(
                    idx=idx,
                    chunk=meta['chunk'],
                    output_rel=meta['output_rel'],
                    orig_sha256=meta['orig_sha256'],
                    reason=f"book_assembly_marker_error:{','.join(full_marker_errors)[:120]}",
                )
                _append_review_jsonl(work_dir, idx, esps[idx], meta['chunk'], 'book_assembly_marker_error')
                rejected[idx] = {
                    'chunk': meta['chunk'],
                    'output_rel': meta['output_rel'],
                    'orig_sha256': meta['orig_sha256'],
                    'translation': full_masked,
                    'error': ','.join(full_marker_errors),
                }
                rejected_details[short_key] = full_marker_errors
                continue
            rec_errors, rec_warnings = tool._validate_record_translation(esps[idx], restored_full)
            if rec_errors:
                # B03: preserve accepted parts and route unlocalized validation error to review
                state.mark_record_review(
                    idx=idx,
                    chunk=meta['chunk'],
                    output_rel=meta['output_rel'],
                    orig_sha256=meta['orig_sha256'],
                    reason=f"book_assembly_validation_error:{','.join(rec_errors)[:120]}",
                )
                _append_review_jsonl(work_dir, idx, esps[idx], meta['chunk'], 'book_assembly_validation_error')
                rejected[idx] = {
                    'chunk': meta['chunk'],
                    'output_rel': meta['output_rel'],
                    'orig_sha256': meta['orig_sha256'],
                    'translation': restored_full,
                    'error': ','.join(rec_errors),
                }
                rejected_details[short_key] = rec_errors
                continue
            clear_book_indices.append(idx)
            book_part_progress = part_prog
            accepted[idx] = {
                'chunk': meta['chunk'],
                'output_rel': meta['output_rel'],
                'orig_sha256': meta['orig_sha256'],
                'translation': restored_full,
                'warnings': rec_warnings,
            }
            all_warnings.extend(rec_warnings)
            continue

        # Safe prose normalization strictly outside protected markers (skipped for SCPT/SCTX)
        norm_val, was_norm = normalize_prose_outside_markers(
            value,
            meta['markers'],
            grup=esps[idx].findtext('GRUP') or '',
            champ=esps[idx].findtext('CHAMP') or '',
            forbidden_glyphs=getattr(tool, 'FORBIDDEN_GLYPHS', None),
        )
        restored, marker_errors = restore_text(norm_val, meta['markers'], original_text=orig_now)
        if marker_errors or restored is None:
            rejected[idx] = {
                'chunk': meta['chunk'],
                'output_rel': meta['output_rel'],
                'orig_sha256': meta['orig_sha256'],
                'translation': value,
                'error': ','.join(marker_errors),
            }
            rejected_details[short_key] = marker_errors
            continue

        corruption = detect_transport_corruption(orig_now, restored)
        if corruption:
            rejected[idx] = {
                'chunk': meta['chunk'],
                'output_rel': meta['output_rel'],
                'orig_sha256': meta['orig_sha256'],
                'translation': restored,
                'error': corruption,
            }
            rejected_details[short_key] = [corruption]
            continue

        rec_errors, rec_warnings = tool._validate_record_translation(esps[idx], restored)
        if rec_errors:
            rejected[idx] = {
                'chunk': meta['chunk'],
                'output_rel': meta['output_rel'],
                'orig_sha256': meta['orig_sha256'],
                'translation': restored,
                'error': ','.join(rec_errors),
            }
            rejected_details[short_key] = rec_errors
            continue

        if was_norm:
            normalized_count += 1
        accepted[idx] = {
            'chunk': meta['chunk'],
            'output_rel': meta['output_rel'],
            'orig_sha256': meta['orig_sha256'],
            'translation': restored,
            'warnings': rec_warnings,
        }
        all_warnings.extend(rec_warnings)

    component_warning_fn = getattr(tool, 'glossary_component_warnings', None)
    if callable(component_warning_fn):
        for idx, item in accepted.items():
            component_warnings = component_warning_fn(work_dir, esps[idx], str(item.get('translation') or ''))
            if component_warnings:
                item['warnings'] = [*item.get('warnings', []), *component_warnings]
                all_warnings.extend(component_warnings)

    # G02.16: soft-reject first mismatch with approved glossary_live term; warn on repeat to avoid infinite retry
    if task.get('kind') == 'entity' and accepted and state.db_path.is_file():
        try:
            from translator.glossary_live import get_live_hints, make_context_key, norm_term_key
            _gconn = state._connect()
            try:
                _move_to_reject: list[tuple[int, str, str]] = []
                for _gidx, _gitem in list(accepted.items()):
                    if not (0 <= int(_gidx) < len(esps)):
                        continue
                    _gesp = esps[int(_gidx)]
                    _gorig = _gesp.findtext('ORIGINAL') or ''
                    _gcomm = _gesp.findtext('COMMENTAIRE') or ''
                    _gsex = 'М' if 'Sex : Мужчина' in _gcomm else ('Ж' if 'Sex : Женщина' in _gcomm else '')
                    _gck = make_context_key(_gesp.findtext('GRUP') or '', _gesp.findtext('CHAMP') or '', _gsex)
                    _gh = get_live_hints(_gconn, [_gorig], _gck).get(norm_term_key(_gorig))
                    if _gh and _gh.get('strength') == 'required' and _gitem['translation'].strip() != _gh['translation'].strip():
                        _arow = _gconn.execute('SELECT attempts FROM records WHERE idx=?', (int(_gidx),)).fetchone()
                        _attempts = int(_arow[0]) if _arow else 0
                        if _attempts < 2:
                            _move_to_reject.append((int(_gidx), _gh['translation'], _gitem['translation']))
                        else:
                            _ritem = accepted.pop(int(_gidx))
                            _gconn.execute(
                                "UPDATE records SET status='review', last_error=? WHERE idx=?",
                                (f"glossary_approved_mismatch_review: expected '{_gh['translation']}', got '{_ritem['translation']}'", int(_gidx)),
                            )
                            _gconn.commit()
                            _w = f"glossary_approved_mismatch_review:{_gh['translation']}"
                            all_warnings.append(_w)
                for _ridx, _exp, _got in _move_to_reject:
                    _ritem = accepted.pop(_ridx)
                    rejected[_ridx] = {
                        'chunk': _ritem['chunk'],
                        'output_rel': _ritem['output_rel'],
                        'translation': _got,
                        'orig_sha256': _ritem['orig_sha256'],
                        'error': f"glossary_approved_mismatch: expected '{_exp}', got '{_got}'",
                    }
            finally:
                _gconn.close()
        except sqlite3.Error as ex:
            tool._modern_fail(6, f'SQLITE GLOSSARY CHECK ERROR: {ex}')

    # G02.18b: detect intra-batch duplicate ORIGINALs in same context given different translations
    if task.get('kind') == 'entity' and accepted:
        from translator.glossary_live import make_context_key as _mk_ctx, norm_term_key as _ntk
        _batch_seen: dict[tuple[str, str], dict[str, list[int]]] = {}
        for _didx, _ditem in accepted.items():
            if 0 <= int(_didx) < len(esps):
                _de = esps[int(_didx)]
                _dorig = (_de.findtext('ORIGINAL') or '').strip()
                if not _dorig:
                    continue
                _dcomm = _de.findtext('COMMENTAIRE') or ''
                _dsex = 'М' if 'Sex : Мужчина' in _dcomm else ('Ж' if 'Sex : Женщина' in _dcomm else '')
                _dkey = (_ntk(_dorig), _mk_ctx(_de.findtext('GRUP') or '', _de.findtext('CHAMP') or '', _dsex))
                _batch_seen.setdefault(_dkey, {}).setdefault(str(_ditem['translation']).strip(), []).append(int(_didx))
        for (_bt, _bc), _tr_map in _batch_seen.items():
            if len(_tr_map) >= 2:
                all_warnings.append(f'intra_batch_duplicate_mismatch:{_bt}')

    missing_keys = [k for k in key_map if k not in raw_response]
    close_task = ((len(accepted) + part_accepted_count) == len(key_map)) and not rejected and not missing_keys
    try:
        # G02.14: record accepted entity translations into glossary_live in the same SQLite transaction
        live_rows: list[dict[str, Any]] = []
        if task.get('kind') == 'entity' and accepted:
            for _lidx, _litem in accepted.items():
                if 0 <= int(_lidx) < len(esps):
                    _lesp = esps[int(_lidx)]
                    _lcomm = _lesp.findtext('COMMENTAIRE') or ''
                    _lsex = 'М' if 'Sex : Мужчина' in _lcomm else ('Ж' if 'Sex : Женщина' in _lcomm else '')
                    live_rows.append({
                        'idx': int(_lidx),
                        'term': _lesp.findtext('ORIGINAL') or '',
                        'grup': _lesp.findtext('GRUP') or '',
                        'champ': _lesp.findtext('CHAMP') or '',
                        'sex': _lsex,
                        'translation': _litem['translation'],
                        'chunk': _litem.get('chunk', ''),
                        'source': 'entity_output',
                        'status': 'provisional',
                    })
        # G03.2: map optional glossary_corrections through key_map so agents can only correct dispatched keys
        mapped_corrections: dict[str, dict[str, Any]] | None = None
        if isinstance(raw_obj, dict) and isinstance(raw_obj.get('glossary_corrections'), dict):
            mapped_corrections = {}
            for _ck, _cv in raw_obj['glossary_corrections'].items():
                if _ck in key_map and isinstance(_cv, dict):
                    mapped_corrections[str(key_map[_ck]['idx'])] = _cv
        sub_status = state.record_task_submission(
            task_id=args.task_id,
            accepted=accepted,
            rejected=rejected,
            close_task=close_task,
            response_sha256=canonical_sha,
            expected_worker_id=task.get('worker_id') or 'default',
            expected_dispatch_id=task.get('dispatch_id'),
            book_part_accepts=book_part_accepts,
            clear_book_indices=clear_book_indices,
            live_rows=live_rows or None,
            glossary_corrections=mapped_corrections,
            source_xml_sha256=manifest['source_xml_sha256'],
        )
    except LeaseConflictError as ex:
        tool._modern_fail(3, f'STALE RESPONSE: {ex}')

    if sub_status == 'replay_closed':
        published, conflict = _ensure_derived_outputs(tool, work_dir, manifest, registry, esps, state, output_rel)
        snapshot = build_progress_snapshot(tool, work_dir, loaded=loaded)
        res_closed: dict[str, Any] = {
            'schema_version': 1,
            'task_id': args.task_id,
            'status': 'already_closed',
            'accepted': 0,
            'already_accepted': len(key_map),
            'rejected': 0,
            'output_published': published,
            'next_action': snapshot['next_action'],
        }
        if conflict is not None:
            res_closed['conflict'] = conflict
        _emit_submit_result(res_closed)
        return

    _publish_stdin_answer()
    published, conflict = _ensure_derived_outputs(tool, work_dir, manifest, registry, esps, state, output_rel)

    snapshot = build_progress_snapshot(tool, work_dir, loaded=loaded)
    result: dict[str, Any] = {
        'schema_version': 1,
        'task_id': args.task_id,
        'status': 'closed' if close_task else 'partial',
        'accepted': len(accepted) + part_accepted_count,
        'rejected': len(rejected),
        'missing_keys': len(missing_keys),
        'output_published': published,
        'next_action': snapshot['next_action'],
    }
    if conflict is not None:
        result['conflict'] = conflict
    if book_part_progress is not None:
        result['book_part_progress'] = book_part_progress
    if normalized_count:
        result['normalized'] = normalized_count
    if all_warnings:
        result['warnings'] = _summarize_warnings(all_warnings)
    if rejected_details:
        result['rejected_keys'] = rejected_details
        profanity_rejected = [
            key for key, errors in rejected_details.items() if 'explicit_profanity' in errors
        ]
        if profanity_rejected:
            result['repair_feedback'] = {
                key: (
                    'Переформулируйте реплику без обсценной лексики, сохранив её '
                    'эмоциональную силу.'
                )
                for key in profanity_rejected
            }
    # G04.24: lightweight append-only workflow metric (no full translation texts)
    from translator.workflow_metrics import append_workflow_metric
    append_workflow_metric(work_dir, 'submit_task', {
        'task_id': args.task_id,
        'status': result['status'],
        'accepted': result['accepted'],
        'rejected': result['rejected'],
        'missing_keys': result['missing_keys'],
    })
    # G04.13: advance workflow automatically when --next is requested and glossary conflicts block next stage
    if want_next:
        adv = advance_workflow(work_dir)
        if adv is not None:
            result['workflow_advance'] = adv
    _emit_submit_result(result)


def advance_workflow(work_dir: Path) -> dict[str, Any] | None:
    """Safely run glossary auto-resolve and prepare next review batch when blocking conflicts exist (G04.13)."""
    conflicts_path = work_dir / 'glossary_conflicts.json'
    if not conflicts_path.is_file():
        return None
    from translator.glossary_auto_resolve import auto_resolve_conflicts
    from translator.glossary_review_batch import build_review_batch, summarize_glossary_issues
    summary = summarize_glossary_issues(work_dir)
    if summary.get('blocking_count', 0) <= 0:
        return None
    auto_res = auto_resolve_conflicts(work_dir, dry_run=False)
    out: dict[str, Any] = {
        'auto_resolved': int(auto_res.get('resolved_count', 0)),
        'blocking_before': int(summary.get('blocking_count', 0)),
    }
    batch = build_review_batch(work_dir, limit=30)
    if batch.get('ok') and batch.get('state') == 'ready':
        out['next_review_batch_id'] = batch.get('batch_id')
        out['next_review_count'] = batch.get('count')
    return out
