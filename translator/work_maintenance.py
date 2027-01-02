"""Work directory cleanup (T18) and post-assembly output verification (T20)."""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

from translator.profanity import contains_explicit_profanity


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def work_clean(work_dir: Path, *, dry_run: bool = True) -> dict[str, Any]:
    """Identify (and optionally archive/remove) reclaimable temporary/closed files inside work_dir."""
    work_dir = Path(work_dir)
    if not work_dir.is_dir():
        return {'ok': False, 'error': f'work directory not found: {work_dir}', 'dry_run': dry_run}

    tmp_files = sorted(p for p in work_dir.rglob('*.tmp') if p.is_file())
    task_files = sorted((work_dir / 'state' / 'tasks').glob('*.json')) if (work_dir / 'state' / 'tasks').is_dir() else []
    answer_files = sorted((work_dir / 'state' / 'answers').glob('*.json')) if (work_dir / 'state' / 'answers').is_dir() else []

    candidates = tmp_files + task_files + answer_files
    bytes_total = sum(p.stat().st_size for p in candidates)

    warnings: list[str] = []
    manifest_path = work_dir / 'manifest.json'
    if not manifest_path.is_file():
        warnings.append('missing manifest.json (possible legacy or incomplete work directory)')
    if not (work_dir / 'state' / 'project.sqlite').is_file():
        warnings.append('missing state/project.sqlite (legacy work directory)')

    archived_count = 0
    removed_tmp = 0
    archive_path = work_dir / 'state' / 'archive.zip'
    if not dry_run:
        to_archive = task_files + answer_files
        if to_archive:
            archive_path.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(archive_path, 'a', compression=zipfile.ZIP_DEFLATED) as zf:
                existing = set(zf.namelist())
                for f in to_archive:
                    base_arc = f.relative_to(work_dir).as_posix()
                    data = f.read_bytes()
                    new_sha = hashlib.sha256(data).hexdigest()
                    if base_arc in existing:
                        old_sha = hashlib.sha256(zf.read(base_arc)).hexdigest()
                        if old_sha == new_sha:
                            continue  # identical bytes already safely archived
                        # G04.10: never drop a newer version — store under a unique versioned name!
                        ver = 2
                        while f'{base_arc}.v{ver}' in existing:
                            ver += 1
                        arcname = f'{base_arc}.v{ver}'
                    else:
                        arcname = base_arc
                    zf.writestr(arcname, data)
                    existing.add(arcname)
                    archived_count += 1
            for f in to_archive:
                f.unlink(missing_ok=True)
        for f in tmp_files:
            f.unlink(missing_ok=True)
            removed_tmp += 1

    return {
        'ok': True,
        'work': str(work_dir),
        'dry_run': dry_run,
        'tmp_files': len(tmp_files),
        'task_files': len(task_files),
        'answer_files': len(answer_files),
        'bytes_reclaimable': bytes_total,
        'archived_count': archived_count,
        'removed_tmp': removed_tmp,
        'warnings': warnings,
    }


def verify_output(
    tool,
    work_dir: Path,
    mod_xml: Path,
    output_xml: Path | None = None,
) -> dict[str, Any]:
    """Verify assembled output XML against source XML, out/*.json, and manifest.json (T20)."""
    work_dir = Path(work_dir)
    mod_xml = Path(mod_xml)
    manifest_path = work_dir / 'manifest.json'
    manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))

    if output_xml is None:
        out_str = manifest.get('output_xml') or ''
        if not out_str:
            return {'ok': False, 'errors': ['no output_xml specified and none recorded in manifest.json']}
        output_xml = Path(out_str)
    else:
        output_xml = Path(output_xml)

    errors: list[str] = []
    if not mod_xml.is_file():
        errors.append(f'source mod_xml not found: {mod_xml}')
    if not output_xml.is_file():
        errors.append(f'output_xml not found: {output_xml}')
    if errors:
        return {'ok': False, 'errors': errors}

    src_esps = list(tool._parse_eet_xml(mod_xml))
    out_esps = list(tool._parse_eet_xml(output_xml))

    if len(src_esps) != len(out_esps):
        errors.append(f'ESP count mismatch: source={len(src_esps)}, output={len(out_esps)}')

    # G04.8-vo: full per-ESP structural identity check
    struct_mismatches = 0
    struct_samples: list[dict[str, Any]] = []
    for idx, (se, oe) in enumerate(zip(src_esps, out_esps)):
        for tag in ('GRUP', 'CHAMP', 'ID', 'EDID', 'INDEX', 'ORIGINAL'):
            sv = se.findtext(tag) or ''
            ov = oe.findtext(tag) or ''
            if sv != ov:
                struct_mismatches += 1
                if len(struct_samples) < 10:
                    struct_samples.append({'idx': idx, 'tag': tag})
                break
    if struct_mismatches:
        errors.append(f'{struct_mismatches} ESP structural identity mismatch(es)')

    # G04.8-vo: manifest completeness check
    if manifest_path.is_file():
        missing_mf = [k for k in ('source_xml_sha256', 'mod_xml', 'total_esps') if k not in manifest]
        if missing_mf:
            errors.append(f'manifest.json missing required fields: {missing_mf}')

    # Check manifest sha256 if present
    recorded_sha = manifest.get('output_xml_sha256')
    actual_sha = _sha256_file(output_xml)
    if recorded_sha and recorded_sha != actual_sha:
        errors.append('output_xml_sha256 does not match manifest.json')

    # G04.8-vo: validate script_messages.json if present
    script_msg_path = work_dir / 'out' / 'script_messages.json'
    script_messages_ok = True
    if script_msg_path.is_file():
        try:
            sm_data = json.loads(script_msg_path.read_text(encoding='utf-8'))
            if not isinstance(sm_data, dict):
                script_messages_ok = False
                errors.append('script_messages.json must be a JSON object')
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            script_messages_ok = False
            errors.append('invalid JSON or UTF-8 in out/script_messages.json')

    # Verify out/*.json translations are present in output_xml
    out_dir = work_dir / 'out'
    missing_in_xml = 0
    whitespace_edges = 0
    checked_translations = 0
    if out_dir.is_dir():
        for jf in sorted(out_dir.glob('*.json')):
            if jf.name == 'script_messages.json':
                continue
            try:
                raw_text = jf.read_text(encoding='utf-8')
            except (OSError, UnicodeDecodeError):
                errors.append(f'unreadable or invalid UTF-8 in {jf.name}')
                continue
            if not raw_text.strip():
                errors.append(f'empty JSON file: {jf.name}')
                continue
            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                errors.append(f'invalid JSON in {jf.name}: {exc.msg}')
                continue
            if not isinstance(data, dict):
                errors.append(f'{jf.name}: expected JSON object (dict), got {type(data).__name__}')
                continue
            for k, v in data.items():
                if not isinstance(k, str) or not k.isascii() or not k.isdigit():
                    errors.append(f'{jf.name}: invalid record index key {k!r}')
                    continue
                idx = int(k)
                if idx < 0 or idx >= len(out_esps):
                    errors.append(f'{jf.name}: record index out of range: {k} (total records: {len(out_esps)})')
                    continue
                if not isinstance(v, str):
                    errors.append(f'{jf.name}[{k}]: expected string value, got {type(v).__name__}')
                    continue
                checked_translations += 1
                if v != v.strip():
                    whitespace_edges += 1
                actual = out_esps[idx].findtext('TRADUIT') or ''
                if actual != v:
                    missing_in_xml += 1

    if missing_in_xml:
        errors.append(f'{missing_in_xml} translations from out/*.json do not match output_xml')

    leftover_latin_count = 0
    leftover_latin_samples: list[dict[str, Any]] = []
    explicit_profanity_count = 0
    explicit_profanity_samples: list[dict[str, Any]] = []
    for idx, (se, oe) in enumerate(zip(src_esps, out_esps)):
        orig_txt = se.findtext('ORIGINAL') or ''
        trad_txt = oe.findtext('TRADUIT') or ''
        if trad_txt and contains_explicit_profanity(trad_txt):
            explicit_profanity_count += 1
            if len(explicit_profanity_samples) < 20:
                explicit_profanity_samples.append({
                    'idx': idx,
                    'edid': oe.findtext('EDID') or '',
                })
        leftover = _find_leftover_latin(orig_txt, trad_txt)
        if leftover:
            leftover_latin_count += 1
            if len(leftover_latin_samples) < 20:
                leftover_latin_samples.append({
                    'idx': idx,
                    'edid': oe.findtext('EDID') or '',
                    'words': leftover[:8],
                })

    if explicit_profanity_count:
        errors.append(f'{explicit_profanity_count} translation(s) contain explicit profanity')

    return {
        'ok': len(errors) == 0,
        'source_xml': str(mod_xml),
        'output_xml': str(output_xml),
        'output_xml_sha256': actual_sha,
        'source_esps': len(src_esps),
        'output_esps': len(out_esps),
        'struct_mismatches': struct_mismatches,
        'struct_samples': struct_samples,
        'script_messages_ok': script_messages_ok,
        'checked_translations': checked_translations,
        'missing_in_xml': missing_in_xml,
        'whitespace_edges': whitespace_edges,
        'leftover_latin_count': leftover_latin_count,
        'leftover_latin_samples': leftover_latin_samples,
        'explicit_profanity_count': explicit_profanity_count,
        'explicit_profanity_samples': explicit_profanity_samples,
        'errors': errors,
    }


def _find_leftover_latin(original: str, translation: str, *, min_len: int = 5) -> list[str]:
    """Return standalone ASCII words (>= min_len) kept verbatim inside a Cyrillic translation."""
    import re
    if not original or not translation:
        return []
    if not re.search(r'[А-Яа-яЁё]', translation):
        return []
    marker_re = re.compile(r'\[\[[A-Z]+\d+\]\]|<[^>]+>|\[pagebreak\]|%[A-Za-z0-9_]+|\{[0-9]+\}')
    word_re = re.compile(rf'(?<![A-Za-zА-Яа-яЁё0-9_/\\])([A-Za-z]{{{min_len},}})(?![A-Za-zА-Яа-яЁё0-9_/\\])')
    orig_clean = marker_re.sub(' ', original)
    trad_clean = marker_re.sub(' ', translation)
    orig_words = {m.group(1).casefold() for m in word_re.finditer(orig_clean)}
    if not orig_words:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for m in word_re.finditer(trad_clean):
        w = m.group(1)
        wl = w.casefold()
        if wl in orig_words and wl not in seen:
            seen.add(wl)
            found.append(w)
    return found

def check_entity_qa(original: str, translation: str) -> list[str]:
    """Return lightweight entity QA issue codes without blocking valid batches (T21)."""
    import re
    issues: list[str] = []
    if not translation:
        return issues
    if translation != translation.strip():
        issues.append('edge_whitespace')
    # Mixed Cyrillic and Latin letters inside a single word token
    for tok in re.findall(r'[A-Za-zА-Яа-яЁё]+', translation):
        if re.search(r'[A-Za-z]', tok) and re.search(r'[А-Яа-яЁё]', tok):
            issues.append(f'mixed_alphabet:{tok}')
            break
    # Unexpected trailing period when original has none
    orig_s = original.strip()
    trans_s = translation.strip()
    if orig_s and trans_s and trans_s.endswith('.') and not orig_s.endswith('.') and not trans_s.endswith('...'):
        issues.append('extra_trailing_period')
    return issues
