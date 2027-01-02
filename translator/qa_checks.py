"""Pure translation QA checks: player-gender heuristics, TM safety, tag tokenizing, and record validation."""

from __future__ import annotations

import re
from collections import Counter

from translator.eet_xml import REF_TOKEN_PATTERN
from translator.profanity import contains_explicit_profanity
from translator.text_utils import TAG_TOKEN, _ANY_DROPCAP_PAT, _parse_comm, has_forbidden

_SECOND_SUBJECT = re.compile(r'\bты\b', re.I)
_FIRST = re.compile(r'\bя\b', re.I)
_THIRD = re.compile(r'\b(?:он|она|они|его|ее|ей|ему|их|им)\b', re.I)
_GENDERED_PAST = re.compile(r'\b[а-яА-ЯёЁ]+(?:л|ла|лся|лась|ел|ела|ил|ила|ал|ала|ул|ула|ыл|ыла|нул|нула)\b')
_MASC_SHORT = re.compile(r'\b(?:готов|должен|рад|уверен|обязан|способен|вынужден|виноват|прав|доволен|нужен)\b', re.I)
_FEM_SHORT = re.compile(r'\b(?:готова|должна|рада|уверена|обязана|способна|вынуждена|виновата|права|довольна|нужна)\b', re.I)
_GENDERED_SHORT = re.compile(
    r'\b(?:готов|готова|должен|должна|рад|рада|уверен|уверена|обязан|обязана|способен|способна|вынужден|вынуждена|виноват|виновата|прав|права|доволен|довольна|нужен|нужна)\b',
    re.I,
)
_TAG_QUOTES = str.maketrans('“”‘’', '""\'\'')


def _form_gender(word: str) -> str:
    w = (word or '').lower()
    if _FEM_SHORT.fullmatch(w) or w.endswith(('лась', 'ла')):
        return 'F'
    if _MASC_SHORT.fullmatch(w) or w.endswith(('лся', 'л')):
        return 'M'
    return ''


def _speaker_sex(comm: str) -> str:
    d = _parse_comm(comm)
    npcs = [x for x in d.get('NPC', []) if x]
    sexes = [x for x in d.get('Sex', []) if x]
    if len(npcs) > 1 or len(sexes) > 1:
        return 'MULTI'
    s = ' '.join(sexes).lower()
    if 'женщина' in s or 'female' in s:
        return 'F'
    if 'мужчина' in s or 'male' in s:
        return 'M'
    return 'U'


def _gender_issues(text: str, grup: str, comm: str = '') -> list:
    """Heuristically flag gendered forms that may refer to the player character."""
    hits = []

    def scan(rx, kind, sex=None):
        for m in rx.finditer(text):
            window = text[m.end():m.end() + 70]
            cut = re.split(r'[.!?;]', window, maxsplit=1)[0]
            cand = _GENDERED_PAST.search(cut) or _GENDERED_SHORT.search(cut)
            if not cand:
                continue
            before = cut[:cand.start()]
            if _THIRD.search(before):
                continue
            if rx is _SECOND_SUBJECT and _FIRST.search(before):
                continue
            if rx is _FIRST and _SECOND_SUBJECT.search(before):
                continue
            if sex in ('M', 'F') and _form_gender(cand.group(0)) == sex:
                continue
            hits.append((kind, text[max(0, m.start() - 20):m.end() + cand.end() + 10].replace('\n', ' ')))

    if grup == 'INFO':
        scan(_SECOND_SUBJECT, '2nd-PC')
        sx = _speaker_sex(comm)
        if sx == 'MULTI':
            scan(_FIRST, '1st-MULTI')
        elif sx in ('M', 'F'):
            scan(_FIRST, '1st-SPK', sex=sx)
    elif grup in ('QUST', 'DIAL'):
        scan(_FIRST, '1st-PC')
    return hits


def _tm_unsafe(text: str) -> bool:
    return bool(_gender_issues(text, 'INFO', '') or _gender_issues(text, 'QUST', ''))


def _tag_tokens(text: str) -> Counter:
    return Counter(
        '<DROPCAP>' if _ANY_DROPCAP_PAT.fullmatch(tok) else tok.translate(_TAG_QUOTES)
        for tok in TAG_TOKEN.findall(text or '')
    )


_SCRIPT_LITERAL_RE = re.compile(r'"(?:\\.|[^"\\])*"')
_SCRIPT_COMMENT_RE = re.compile(r';[^\n]*')
_SCRIPT_PLACEHOLDER_RE = re.compile(r'%(?:\[\d+\])?[-+0 #]*\d*(?:\.\d+)?[bcdeEfFgGiosuxX]|%[A-Za-z0-9_]+')


def _count_unescaped_quotes(line: str) -> int:
    count = 0
    escaped = False
    for ch in line:
        if escaped:
            escaped = False
        elif ch == '\\':
            escaped = True
        elif ch == '"':
            count += 1
    return count


def validate_script_literals(champ: str, original: str, text: str) -> list[str]:
    """Check quote balance and printf/engine placeholders in SCTX/SCDA script fields."""
    if champ not in ('SCTX', 'SCDA') or not original.strip() or not text.strip():
        return []
    errs: list[str] = []
    if champ == 'SCTX':
        orig_lines = original.replace('\r\n', '\n').replace('\r', '\n').split('\n')
        trad_lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
        if all(_count_unescaped_quotes(_SCRIPT_COMMENT_RE.sub('', ln)) % 2 == 0 for ln in orig_lines):
            if any(_count_unescaped_quotes(_SCRIPT_COMMENT_RE.sub('', ln)) % 2 != 0 for ln in trad_lines):
                errs.append('script_unbalanced_quotes')
        orig_ph = Counter(ph for lit in _SCRIPT_LITERAL_RE.findall(original) for ph in _SCRIPT_PLACEHOLDER_RE.findall(lit))
        trad_ph = Counter(ph for lit in _SCRIPT_LITERAL_RE.findall(text) for ph in _SCRIPT_PLACEHOLDER_RE.findall(lit))
    else:
        orig_ph = Counter(_SCRIPT_PLACEHOLDER_RE.findall(original))
        trad_ph = Counter(_SCRIPT_PLACEHOLDER_RE.findall(text))
    if orig_ph != trad_ph:
        errs.append('script_placeholder_mismatch')
    return errs


def validate_record_translation(
    element,
    text: str,
    *,
    book_text_fields,
    tag_check_all: bool,
    check_cp1251: bool,
    script_code_unchanged,
    forbidden_glyphs=None,
) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    vy_pat = re.compile(r'\b(вы|вас|вам|вами|ваш\w*)\b', re.I)
    grup = element.findtext('GRUP') or ''
    champ = element.findtext('CHAMP') or ''
    original = element.findtext('ORIGINAL') or ''
    if not script_code_unchanged(grup, champ, original, text):
        errors.append('script_code_changed')
    errors.extend(validate_script_literals(champ, original, text))
    original_refs = re.findall(REF_TOKEN_PATTERN, original)
    if original_refs != re.findall(REF_TOKEN_PATTERN, text):
        errors.append('eet_reference_mismatch')
    if not text.strip():
        errors.append('empty_translation')
    elif contains_explicit_profanity(text):
        errors.append('explicit_profanity')
    if has_forbidden(text, forbidden_glyphs):
        errors.append('forbidden_glyph')
    if check_cp1251:
        try:
            text.encode('cp1251')
        except UnicodeEncodeError:
            errors.append('cp1251_encoding')
    if (
        champ != 'SCTX'
        and (grup, champ) not in book_text_fields
        and ((' !' in text and ' !' not in original) or (' ?' in text and ' ?' not in original))
    ):
        errors.append('space_before_punctuation')
    if (grup, champ) in book_text_fields or tag_check_all:
        if _tag_tokens(original) != _tag_tokens(text):
            errors.append('tag_format_mismatch')
    if grup in ('DIAL', 'INFO') and vy_pat.search(text):
        warnings.append('dialogue_vy')
    if grup in ('INFO', 'QUST', 'DIAL'):
        eff_g = 'DIAL' if (grup == 'INFO' and champ == 'RNAM') else grup
        warnings.extend(kind for kind, _ in _gender_issues(text, eff_g, element.findtext('COMMENTAIRE') or ''))
    return errors, warnings
