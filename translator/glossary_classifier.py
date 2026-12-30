"""Unified term classifier and 4-bucket splitter (A01.3, A01.4).

Separates 4 distinct logical buckets inside one SQLite store:
  - glossary  : canonical proper names, factions, locations, items, terms
  - tm        : full sentences / descriptions (e.g. OMOD.DESC 'Better damage. ...')
  - component : reusable compound modifiers / parts
  - pattern   : declarative templates with placeholders like '{caliber} Receiver'

Also provides a single authoritative classification function for conflicts,
distinguishing real unresolved contradictions from informational repeats and
valid context/gender variants.
"""
from __future__ import annotations

import re
from typing import Any

_PLACEHOLDER_RE = re.compile(r'\{[a-z_]+\}')
_MULTI_SENT_RE = re.compile(r'[.!?]\s+[A-ZА-ЯЁ]')

GRUP_LABELS_RU: dict[str, str] = {
    'NPC_': 'Персонаж',
    'FACT': 'Фракция',
    'CLAS': 'Класс / профессия',
    'WEAP': 'Оружие',
    'ARMO': 'Броня и одежда',
    'AMMO': 'Боеприпасы',
    'OMOD': 'Модификация',
    'HDPT': 'Внешность',
    'CELL': 'Локация',
    'LCTN': 'Локация',
    'WRLD': 'Мир',
    'QUST': 'Задание',
    'BOOK': 'Книга',
    'NOTE': 'Записка',
    'TERM': 'Терминал',
    'FLOR': 'Растение',
    'MSTT': 'Объект окружения',
    'STAT': 'Статический объект',
    'ACTI': 'Интерактивный объект',
    'MISC': 'Предмет',
    'ALCH': 'Расходник',
    'CONT': 'Контейнер',
    'DOOR': 'Дверь',
    'REFR': 'Ссылка на объект',
    'MESG': 'Сообщение',
    'PERK': 'Способность',
}

_BLOCKING_CLASSES = frozenset({'translation_conflict', 'manual_conflict', 'unclassified'})


def grup_label_ru(grup: str) -> str:
    return GRUP_LABELS_RU.get((grup or '').strip().upper(), (grup or '').strip().upper() or 'Прочее')


def classify_bucket(
    term: str,
    grup: str = '',
    champ: str = '',
    *,
    is_component: bool = False,
    is_pattern: bool = False,
) -> str:
    """Route a record into one of 4 logical buckets: glossary, tm, component, pattern (A01.3)."""
    text = (term or '').strip()
    g = (grup or '').strip().upper()
    c = (champ or '').strip().upper()
    if is_pattern or _PLACEHOLDER_RE.search(text):
        return 'pattern'
    if is_component:
        return 'component'
    if c in ('DESC', 'NAM1', 'RNAM', 'CNAM', 'NNAM', 'ITXT', 'BTXT'):
        return 'tm'
    if g in ('DIAL', 'INFO', 'MESG', 'BOOK', 'NOTE'):
        return 'tm'
    if _MULTI_SENT_RE.search(text):
        return 'tm'
    words = text.split()
    if len(words) > 6 and text.endswith('.'):
        return 'tm'
    return 'glossary'


def classify_conflict_record(conflict: dict[str, Any]) -> dict[str, Any]:
    """Single authoritative classifier returning category, blocking, occurrences, and open state (A01.4)."""
    variants = [v for v in conflict.get('variants', []) if isinstance(v, dict)]
    sources: set[str] = set()
    grups: set[str] = set()
    sexes: set[str] = set()
    by_grup: dict[str, set[str]] = {}
    by_grup_sex: dict[tuple[str, str], set[str]] = {}
    unique_indices: set[int] = set()
    unique_rus: set[str] = set()

    for v in variants:
        ru = str(v.get('ru') or '').strip()
        if ru:
            unique_rus.add(ru)
        for r in v.get('records', []):
            if not isinstance(r, dict):
                continue
            if str(r.get('idx', '')).isdecimal():
                unique_indices.add(int(r['idx']))
            if r.get('source'):
                sources.add(str(r['source']).strip().lower())
            g = str(r.get('grup') or '').strip().upper()
            sx = str(r.get('sex') or '').strip().upper()
            if g:
                grups.add(g)
                if ru:
                    by_grup.setdefault(g, set()).add(ru)
            if sx:
                sexes.add(sx)
            if (g or sx) and ru:
                by_grup_sex.setdefault((g, sx), set()).add(ru)

    kind = str(conflict.get('kind') or '').strip().lower()
    is_open = bool(conflict.get('open', True))

    if kind == 'repeat' or (len(unique_rus) <= 1 and len(unique_indices) >= 2):
        cls = 'canonical'
        blocking = False
        is_repeat = True
    elif ('manual' in sources or 'manual_review' in sources) and len(unique_rus) >= 2:
        cls = 'manual_conflict'
        blocking = is_open
        is_repeat = False
    elif sources == {'bdd'}:
        cls = 'bdd_ambiguity'
        blocking = False
        is_repeat = False
    elif any(len(trs) >= 2 for trs in by_grup_sex.values()):
        cls = 'translation_conflict'
        blocking = is_open
        is_repeat = False
    elif len(sexes) >= 2 and grups <= {'NPC_'}:
        cls = 'gender_variant'
        blocking = False
        is_repeat = False
    elif kind == 'context_conflict' and len(grups) >= 2 and all(len(trs) == 1 for trs in by_grup.values()):
        cls = 'context_variant'
        blocking = False
        is_repeat = False
    elif kind == 'translation_conflict' and len(unique_rus) >= 2:
        cls = 'translation_conflict'
        blocking = is_open
        is_repeat = False
    else:
        cls = 'unclassified'
        blocking = is_open and len(unique_rus) >= 2
        is_repeat = False

    return {
        'classification': cls,
        'blocking': blocking,
        'open': is_open,
        'occurrences': len(unique_indices),
        'is_repeat': is_repeat,
    }


def is_real_conflict(conflict: dict[str, Any]) -> bool:
    """True strictly for unresolved blocking contradictions (A01.6)."""
    info = classify_conflict_record(conflict)
    return bool(info['open'] and info['blocking'] and info['classification'] in _BLOCKING_CLASSES)
