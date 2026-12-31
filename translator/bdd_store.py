"""Low-level EET4 binary / BDD XML readers, SQLite indexer, TM loader, and book reference matcher."""

from __future__ import annotations

import gzip
import os
import re
import sqlite3
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

from translator.text_utils import TAG_PAT, _xml_text, norm_text

_EET_MAGIC = b'EET_'


def _read_exact(fh, n: int) -> bytes:
    data = fh.read(n)
    if len(data) != n:
        raise ValueError('unexpected end of file')
    return data


def _read_u32(fh) -> int:
    return struct.unpack('<I', _read_exact(fh, 4))[0]


def _read_u16(fh) -> int:
    return struct.unpack('<H', _read_exact(fh, 2))[0]


def _body_string(body: bytes, pos: int):
    if pos + 4 > len(body):
        raise ValueError('truncated string length')
    n = struct.unpack_from('<I', body, pos)[0]
    pos += 4
    if pos + n > len(body):
        raise ValueError('truncated string data')
    return body[pos:pos + n].decode('utf-8'), pos + n


def _iter_eet_entries(path: Path):
    """Yield (GRUP, FORMID, EDID, CHAMP, ORIGINAL, TRADUIT) from an EET4 binary database."""
    with open(path, 'rb') as fh:
        if _read_exact(fh, 4) != _EET_MAGIC:
            raise ValueError(f'not an EET4 file: {path}')
        _read_u32(fh)  # format version
        _read_u32(fh)  # format sub-version
        if _read_exact(fh, 4) != b'GAME':
            raise ValueError('EET4: missing GAME section')
        _read_u16(fh)  # game id
        if _read_exact(fh, 4) != b'LINE':
            raise ValueError('EET4: missing LINE section')
        count = _read_u32(fh)
        for _ in range(count):
            size = _read_u32(fh)
            body = _read_exact(fh, size)
            pos = 0
            vals = []
            for _ in range(6):
                value, pos = _body_string(body, pos)
                vals.append(value)
            grup, formid, edid, champ, original, traduit = vals
            yield grup, formid, edid, champ, original, traduit


def _iter_bdd_xml(path: Path):
    opener = gzip.open if path.suffix.lower() in ('.gz', '.gzip') else open
    with opener(str(path), 'rb') as fh:
        for _, elem in ET.iterparse(fh, events=('end',)):
            if elem.tag == 'BDD':
                yield (
                    elem.findtext('GRUP') or '',
                    elem.findtext('ID') or '',
                    elem.findtext('EDID') or '',
                    elem.findtext('CHAMP') or '',
                    elem.findtext('ORIGINAL') or '',
                    elem.findtext('TRADUIT') or '',
                )
                elem.clear()


def _iter_bdd_entries(path: Path):
    if path.suffix.lower() == '.eet':
        yield from _iter_eet_entries(path)
    else:
        yield from _iter_bdd_xml(path)


def _dump_bdd_xml_gz(src: Path, dst: Path) -> int:
    """Normalize any supported BDD into the EET BDD XML schema, gzip-compressed."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + '.tmp')
    total = 0
    try:
        with gzip.open(tmp, 'wt', encoding='utf-8', newline='\n', compresslevel=9) as fh:
            fh.write('<?xml version="1.0" standalone="yes"?>\n<DocumentElement>\n')
            for idx, (grup, formid, edid, champ, original, traduit) in enumerate(_iter_bdd_entries(src), 1):
                if not original.strip() or not traduit.strip() or original.strip() == traduit.strip():
                    continue
                total += 1
                fh.write('  <BDD>\n')
                for tag, value in (
                    ('GRUP', grup), ('ID', formid), ('EDID', edid), ('CHAMP', champ),
                    ('ORIGINAL', original), ('TRADUIT', traduit),
                ):
                    if value:
                        fh.write(f'    <{tag}>{_xml_text(value)}</{tag}>\n')
                    else:
                        fh.write(f'    <{tag} />\n')
                fh.write('    <PERSO />\n')
                fh.write(f'    <INDEX>{idx}</INDEX>\n')
                fh.write('  </BDD>\n')
            fh.write('</DocumentElement>\n')
        from .glossary_state import _replace_with_retry
        _replace_with_retry(tmp, dst)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    return total


def _index_bdd_file(bdd_path: Path, db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute('''
        CREATE TABLE bdd (
            grup TEXT,
            champ TEXT,
            edid TEXT,
            orig TEXT,
            orig_norm TEXT,
            orig_lower TEXT,
            trad TEXT
        )
    ''')

    batch = []
    total = 0
    for grup, _formid, edid, champ, original, traduit in _iter_bdd_entries(bdd_path):
        on = norm_text(original)
        if on and traduit.strip() and original.strip() != traduit.strip():
            batch.append((grup, champ, edid, original, on, on.lower(), traduit))
            total += 1
            if len(batch) >= 5000:
                cur.executemany('INSERT INTO bdd VALUES (?,?,?,?,?,?,?)', batch)
                batch.clear()
    if batch:
        cur.executemany('INSERT INTO bdd VALUES (?,?,?,?,?,?,?)', batch)

    cur.execute('CREATE INDEX idx_exact ON bdd(grup, champ, edid, orig_norm)')
    cur.execute('CREATE INDEX idx_gcn ON bdd(grup, champ, orig_norm)')
    cur.execute('CREATE INDEX idx_lower ON bdd(orig_lower)')
    conn.commit()
    conn.close()
    print(f'Indexed {total:,} BDD entries -> {db_path} ({db_path.stat().st_size:,} bytes)')


def _sqlite_readonly_connection(db_path: Path):
    return sqlite3.connect(f'{db_path.resolve().as_uri()}?mode=ro', uri=True)


def _escape_like_literal(value: str) -> str:
    """Escape SQL LIKE wildcards so user-supplied % and _ match literally (TOK-03)."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _bdd_row_dict(row: tuple) -> dict[str, str]:
    return {
        "grup": str(row[0] or ""),
        "champ": str(row[1] or ""),
        "edid": str(row[2] or ""),
        "orig": str(row[3] or ""),
        "trad": str(row[4] or ""),
    }


def search_bdd_rows(
    db_path: str | Path,
    query: str,
    *,
    limit: int = 10,
    grup: str = "",
    champ: str = "",
    mode: str = "full",
    fuzzy_scan_cap: int = 1000,
) -> dict:
    """Priority-ordered, bounded BDD lookup (TOK-03).

    Modes:
      - ``auto`` (default): stop after exact/normalized query if exact hits exist (skips LIKE scan).
      - ``exact``: only exact ``orig_lower = ?`` matches (no normalized/phrase/substring).
      - ``examples``: exact + bounded phrase/substring usage examples.
      - ``full``: all tiers up to ``fuzzy_scan_cap``.
    """
    q = (query or "").strip()
    eff_mode = (mode or "full").strip().lower()
    if eff_mode not in ("auto", "exact", "examples", "full"):
        raise ValueError(f"invalid search mode '{mode}'; expected auto, exact, examples, or full")
    try:
        limit = max(1, min(50, int(limit)))
    except (TypeError, ValueError):
        limit = 10

    context: dict[str, str] | None = None
    cg = (grup or "").strip().upper()
    cc = (champ or "").strip().upper()
    if cg or cc:
        context = {"grup": cg, "champ": cc}

    empty_tiers = {"context_exact": 0, "exact": 0, "normalized": 0, "phrase": 0, "substring": 0}
    if not q:
        return {
            "status": "empty_query", "mode": eff_mode, "query": "", "matches": [], "total": 0,
            "candidate_total": 0, "truncated": False, "scan_capped": False, "limit": limit,
            "tiers": dict(empty_tiers), "context": context,
        }

    ql = q.lower()
    qn = norm_text(q).lower()
    path = Path(db_path)
    if not path.is_file():
        return {
            "status": "missing", "mode": eff_mode, "query": ql, "matches": [], "total": 0,
            "candidate_total": 0, "truncated": False, "scan_capped": False, "limit": limit,
            "tiers": dict(empty_tiers), "context": context, "db_path": str(path),
        }

    scan_limit = max(100, min(5000, int(fuzzy_scan_cap)))
    exact_rows: list[tuple] = []
    normalized_rows: list[tuple] = []
    fuzzy_rows: list[tuple] = []
    fuzzy_executed = False
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
        try:
            exact_rows = conn.execute(
                "SELECT grup, champ, edid, orig, trad FROM bdd WHERE orig_lower = ?",
                (ql,),
            ).fetchall()
            if eff_mode != "exact":
                normalized_rows = conn.execute(
                    "SELECT grup, champ, edid, orig, trad FROM bdd "
                    "WHERE lower(orig_norm) = ? AND orig_lower <> ?",
                    (qn, ql),
                ).fetchall()
                need_fuzzy = (
                    eff_mode in ("examples", "full")
                    or (eff_mode == "auto" and not exact_rows and not normalized_rows)
                )
                if need_fuzzy:
                    fuzzy_executed = True
                    like_pattern = f"%{_escape_like_literal(ql)}%"
                    fuzzy_rows = conn.execute(
                        "SELECT grup, champ, edid, orig, trad FROM bdd "
                        "WHERE orig_lower LIKE ? ESCAPE '\\' LIMIT ?",
                        (like_pattern, scan_limit),
                    ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {
            "status": "error", "mode": eff_mode, "query": ql, "matches": [], "total": 0,
            "candidate_total": 0, "truncated": False, "scan_capped": False, "limit": limit,
            "tiers": dict(empty_tiers), "context": context,
            "error": f"{type(exc).__name__}: {exc}",
        }

    scan_capped = fuzzy_executed and len(fuzzy_rows) >= scan_limit

    def row_key(r: tuple) -> tuple:
        return (str(r[0] or ""), str(r[1] or ""), str(r[3] or ""), str(r[4] or ""))

    exact_keys = {row_key(r) for r in exact_rows} | {row_key(r) for r in normalized_rows}
    phrase_re = re.compile(r"(?<![a-z0-9])" + re.escape(ql) + r"(?![a-z0-9])")

    phrase_rows: list[tuple] = []
    substring_rows: list[tuple] = []
    for r in fuzzy_rows:
        if row_key(r) in exact_keys:
            continue
        orig_lower = str(r[3] or "").lower()
        if phrase_re.search(orig_lower):
            phrase_rows.append(r)
        else:
            substring_rows.append(r)

    def context_rank(r: tuple) -> int:
        g = str(r[0] or "").upper()
        c = str(r[1] or "").upper()
        if cg and cc:
            return 0 if g == cg and c == cc else 1
        if cg:
            return 0 if g == cg else 1
        return 1

    def sort_tier(rows: list[tuple]) -> list[tuple]:
        # Compatible context first, then shortest source (name/term rows before
        # long book descriptions), stable on grup/champ.
        return sorted(
            rows,
            key=lambda r: (context_rank(r), len(str(r[3] or "")), str(r[0] or ""), str(r[1] or "")),
        )

    labeled: list[tuple[str, tuple]] = []
    for r in sort_tier(exact_rows):
        tier = "context_exact" if (cg or cc) and context_rank(r) == 0 else "exact"
        labeled.append((tier, r))
    for r in sort_tier(normalized_rows):
        labeled.append(("normalized", r))
    for r in sort_tier(phrase_rows):
        labeled.append(("phrase", r))
    for r in sort_tier(substring_rows):
        labeled.append(("substring", r))

    seen: set[tuple] = set()
    ordered: list[tuple[str, tuple]] = []
    tier_counts = dict(empty_tiers)
    for tier, r in labeled:
        key = row_key(r)
        if key in seen:
            continue
        seen.add(key)
        ordered.append((tier, r))
        tier_counts[tier] += 1

    candidate_total = len(ordered)
    matches: list[dict] = []
    for tier, r in ordered[:limit]:
        item = _bdd_row_dict(r)
        item["match_tier"] = tier
        matches.append(item)

    return {
        "status": "ready",
        "mode": eff_mode,
        "query": ql,
        "matches": matches,
        "total": len(matches),
        "candidate_total": candidate_total,
        "truncated": candidate_total > limit or scan_capped,
        "scan_capped": scan_capped,
        "fuzzy_executed": fuzzy_executed,
        "limit": limit,
        "tiers": tier_counts,
        "context": context,
    }


def _load_tm(db_path: Path, *, readonly=False) -> dict:
    if not db_path.exists():
        return {}
    conn = _sqlite_readonly_connection(db_path) if readonly else sqlite3.connect(str(db_path))
    try:
        rows = conn.execute('SELECT grup, champ, orig_norm, trad FROM tm').fetchall()
    except sqlite3.OperationalError as ex:
        if 'no such table' in str(ex).lower():
            rows = []
        else:
            raise
    finally:
        conn.close()
    return {(g, c, o): t for g, c, o, t in rows}


def _match_bdd_book_ref(edid: str, orig: str, by_edid: dict, by_plain: dict, anchors=()):
    plain = norm_text(TAG_PAT.sub(' ', orig)).lower()
    if len(plain) >= 40 and plain in by_plain:
        bed, trad = by_plain[plain]
        return {'match': 'text', 'edid': bed, 'ru': trad}
    el = (edid or '').lower()
    if el in by_edid:
        bed, trad = by_edid[el]
        return {'match': 'edid', 'edid': bed, 'ru': trad}
    base = re.sub(r'\d+$', '', el)
    if len(base) >= 6 and base in by_edid:
        bed, trad = by_edid[base]
        return {'match': 'edid', 'edid': bed, 'ru': trad}
    if len(plain) >= 300 and anchors:
        plen = len(plain)
        for bed, trad, blen, snips in anchors:
            if 0.5 <= plen / blen <= 2.0 and any(s in plain for s in snips):
                return {'match': 'partial', 'edid': bed, 'ru': trad}
    return None
