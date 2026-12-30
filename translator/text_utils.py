"""Pure text normalization, Skyrim dropcap localization, and COMMENTAIRE helpers."""

from __future__ import annotations

import re
from collections import Counter
from xml.sax.saxutils import escape

# Glyph evidence from bdd.sqlite: «=1, »=1, ”=3; ё=0, Ё=0, —=0, –=0, …=0, “=0, ‘=0, ’=0.
# Paired glyphs are enabled as a family (ё/Ё, «/», dash, curly quotes).
FORBIDDEN_GLYPHS = set('ёЁ—–…')

TAG_PAT = re.compile(r'<[^>]+>')
TAG_TOKEN = re.compile(r'<(?![=\-*\s])[^<>]+>|(?i:\[pagebreak\])|%[A-Za-z0-9_.]+%|(?<!\d)%[0-9.]*[a-zA-Z]')
_DROPCAP_IMG_PAT = re.compile(
    r"(?i:<img\s+src=['\"](?:img://Textures/Interface/Books/Illuminated_Letters/|Book/fancy_font/)[^'\"]+['\"][^>]*>)([А-ЯЁ])"
)
_ANY_DROPCAP_PAT = re.compile(
    r"<img\s+src=['\"](?:img://Textures/Interface/Books/Illuminated_Letters/|Book(?:_rus)?/fancy_font/)[^'\"]+['\"][^>]*>",
    re.I,
)
_SKYRIM_DROPCAPS = {
    'А': 'a_letter.png', 'В': 'b_letter.png', 'С': 'c_letter.png', 'Д': 'd_letter.png',
    'Е': 'e_letter.png', 'Ё': 'e_letter.png', 'Н': 'h_letter.png', 'К': 'k_letter.png',
    'М': 'm_letter.png', 'О': 'o_letter.png', 'Р': 'p_letter.png', 'Я': 'r_letter.png',
    'Т': 't_letter.png', 'И': 'u_letter.png', 'Ш': 'w_letter.png', 'Х': 'x_letter.png',
    'У': 'y_letter.png',
}

_XML_BAD = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')
_FORMID_BRACKET = re.compile(r'\s*\[[0-9A-Fa-f]{8}\]')
_FORMID_PAREN = re.compile(r'\(\[[0-9A-Fa-f]{8}\]')
_COMM_SUFFIX = re.compile(r'\s*\((?:mod|file)\)\s*', re.I)
_SCTX_KEEP = re.compile(
    r'(?i)(setstage|addtopic|additem|removeitem|moddisposition|setav|forcegreet|messagebox|\bsay\b|disposition|reward|gold)'
)


def _localize_book_dropcaps(text: str) -> str:
    """Replace Skyrim Illuminated_Letters + uppercase Russian letter with matching Russian letter PNG."""
    def _sub(m):
        ch = m.group(1)
        fn = _SKYRIM_DROPCAPS.get(ch)
        if fn:
            return f"<img src='img://Textures/Interface/Books/Illuminated_Letters/{fn}'>"
        return ch
    return _DROPCAP_IMG_PAT.sub(_sub, text)


def norm_text(s: str) -> str:
    return re.sub(r'\s+', ' ', (s or '').strip())


def has_forbidden(s: str, forbidden_glyphs=None) -> list:
    glyphs = FORBIDDEN_GLYPHS if forbidden_glyphs is None else forbidden_glyphs
    return [ch for ch in s if ch in glyphs]


def _xml_text(value: str) -> str:
    return escape(_XML_BAD.sub('', value or ''))


def strip_noisy_comm(comm: str) -> str:
    """Drop noisy Audio/Meshes lines from COMMENTAIRE, keep Sex/Race/Quest/Emotion/NPC."""
    if not comm:
        return ''
    kept = []
    for line in comm.splitlines():
        l = line.strip()
        if not l:
            continue
        if l.startswith(('Audio :', 'Meshes :')):
            continue
        kept.append(l)
    return ' | '.join(kept)


def _clean_comm_value(v: str) -> str:
    v = _FORMID_BRACKET.sub('', v or '')
    v = _FORMID_PAREN.sub('(', v)
    v = _COMM_SUFFIX.sub('', v)
    return re.sub(r'\s+', ' ', v).strip(' ()')


def _parse_comm(comm: str) -> dict:
    d = {}
    for part in (comm or '').split(' | '):
        if ' : ' in part:
            k, v = part.split(' : ', 1)
        elif ':' in part:
            k, v = part.split(':', 1)
        else:
            continue
        d.setdefault(k.strip(), []).append(v.strip())
    return d


def _short_quest(q: str) -> str:
    q = q or ''
    q = re.sub(r'\(\[[0-9A-Fa-f]{8}\]\s*([^)]*)\)', r'\1', q)
    q = _FORMID_BRACKET.sub('', q)
    return re.sub(r'\s+', ' ', q).strip(' ()')


def _dominant_quest(quests: list[str]) -> str:
    """Return the most common quest, using a stable lexical tie-break."""
    counts = Counter(quests)
    if not counts:
        return '(General)'
    return min(counts, key=lambda quest: (-counts[quest], quest))


def _compact_meta(comm: str, header_quest: str = '') -> str:
    """Compress COMMENTAIRE to `Name | F | Race | Anger` (FormID and Quest dropped)."""
    d = _parse_comm(comm)
    bits = []
    npcs = [_clean_comm_value(x) for x in d.get('NPC', [])]
    npcs = [x for x in npcs if x]
    if len(npcs) == 1:
        bits.append(npcs[0])
    elif len(npcs) > 1:
        bits.append('MULTI (%d NPC)' % len(npcs))
    sex = (d.get('Sex') or [''])[0]
    sx = {'Мужчина': 'M', 'Женщина': 'F', 'Male': 'M', 'Female': 'F'}.get(sex)
    if sx:
        bits.append(sx)
    race = (d.get('Race') or [''])[0]
    if race:
        bits.append(race)
    emo = (d.get('EmotionType') or [''])[0]
    if emo:
        bits.append(emo)
    q = _short_quest((d.get('Quest') or [''])[0])
    if q and q != _short_quest(header_quest):
        bits.append('Q:' + q)
    return ' | '.join(bits)


def _meaningful_sctx(sctx: str) -> str:
    if not sctx:
        return ''
    lines = [l.strip() for l in re.split(r'\s*;\s*', sctx) if l.strip()]
    keep = [l for l in lines if _SCTX_KEEP.search(l)]
    return ' ; '.join(keep)[:120]

def is_technical_identifier(text: str) -> bool:
    """Return True for EditorID-like technical tokens (no spaces, underscores or internal CamelCase/digits) (T16)."""
    import re
    s = (text or '').strip()
    if not s or ' ' in s or len(s) < 3:
        return False
    # Underscore-separated identifiers (e.g. KYWD_Armor, MQ01_Stage10)
    if '_' in s and re.fullmatch(r'[A-Za-z0-9_]+', s):
        return True
    # Pure digits or leading-digit internal codes (e.g. 1BBGoblinCave, 000F1A2)
    if re.fullmatch(r'[0-9][A-Za-z0-9]+', s):
        return True
    # Internal CamelCase with >=2 transitions (e.g. sRSMNeckColor, LondonQuestStage)
    if re.fullmatch(r'[A-Za-z0-9]+', s):
        has_upper = any(c.isupper() for c in s[1:])
        has_lower = any(c.islower() for c in s)
        has_digit = any(c.isdigit() for c in s)
        if (has_upper and has_lower and (s[0].islower() or len(re.findall(r'[A-Z][a-z]+', s)) >= 2)):
            return True
        if has_digit and (has_upper or has_lower) and len(s) >= 4:
            return True
    return False
