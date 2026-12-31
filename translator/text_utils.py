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
    r'(?i)\b(setstage|setobjective\w*|setav|set|addtopic|addnote|additem|removeitem|'
    r'moddisposition|forcegreet|messagebox|say|disposition|reward|gold|journal|'
    r'getstage\w*|enable|disable|activate|killactor|startquest|stopquest|completequest)\b'
)
_ICON_CONTEXT = {
    '1': 'Male', '2': 'Female',
    '10': 'Dialogue', '11': 'Script', '12': 'Key', '13': 'Flower', '14': 'Potion',
    '15': 'Tree', '16': 'Book', '17': 'Scroll', '18': 'Scroll', '19': 'Terminal',
    '20': 'Position', '21': 'Explosion', '22': 'Door', '23': 'Torch', '24': 'Chest',
    '25': 'Ingredients', '26': 'Lockpick', '27': 'Mortar', '28': 'Hammer',
    '29': 'Robe', '30': 'Belt', '31': 'Skirt', '32': 'Pants', '33': 'Shoes',
    '34': 'Right glove', '35': 'Left glove', '36': 'Shirt', '37': 'Joker',
    '38': 'Trophy', '39': 'Water', '40': 'Magazine', '100': 'Ring', '101': 'Amulet',
    '102': 'Circlet', '201': 'Light greaves', '202': 'Heavy greaves',
    '300': 'Unarmored armor', '301': 'Light armor', '302': 'Heavy armor',
    '401': 'Light shield', '402': 'Heavy shield', '500': 'Unarmored helmet',
    '501': 'Light helmet', '502': 'Heavy helmet', '600': 'Unarmored boots',
    '601': 'Light boots', '602': 'Heavy boots', '700': 'Unarmored hands',
    '701': 'Light hands', '702': 'Heavy hands', '1000': 'Bow', '1001': 'Dagger',
    '1002': 'Mace', '1003': 'Sword', '1004': 'Great sword', '1005': 'Staff',
    '1006': 'Battle axe', '1007': 'War axe', '1008': 'War hammer',
    '1009': 'One-handed blade', '1010': 'Two-handed blade', '1011': 'One-handed blunt',
    '1012': 'Two-handed blunt', '2000': 'Big gun', '2001': 'Energy gun',
    '2002': 'Melee weapon', '2003': 'Mine', '2004': 'Small gun', '2005': 'Thrown weapon',
    '2006': 'Unarmed', '2500': 'Power armor', '3000': 'Short blade',
    '3001': 'Long blade, one hand', '3002': 'Long blade, two hands',
    '3003': 'Blunt weapon, one hand', '3004': 'Blunt weapon, two hands close',
    '3005': 'Blunt weapon, two hands wide', '3006': 'Spear, two hands',
    '3007': 'Axe, one hand', '3008': 'Axe, two hands', '3009': 'Bow',
    '3010': 'Crossbow', '3011': 'Thrown marksman weapon', '3012': 'Arrow', '3013': 'Bolt',
}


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
    """Drop file-path noise while retaining semantic COMMENTAIRE fields."""
    if not comm:
        return ''
    kept = []
    for line in comm.splitlines():
        l = line.strip()
        if not l:
            continue
        key = re.split(r'\s*:\s*', l, maxsplit=1)[0].strip().casefold()
        if key.startswith('audio') or 'mesh' in key:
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
    for part in re.split(r'\s*(?:\||\r?\n)\s*', comm or ''):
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


def _compact_icon_context(icon: str) -> str:
    """Map EET's numeric row icon to a short semantic label when it adds context."""
    raw = re.sub(r'\s+', ' ', str(icon or '')).strip()
    if not raw or raw in ('-1', '0'):
        return ''
    if raw.isdecimal():
        label = _ICON_CONTEXT.get(raw, '')
    else:
        label = raw
    if label.casefold() in ('unknow', 'unknown', 'empty', 'dialog', 'dialogue', 'script'):
        return ''
    return label[:80]


def _compact_meta(comm: str, header_quest: str = '') -> str:
    """Pass labelled EET metadata while bounding each target's context size."""
    d = _parse_comm(comm)
    bits = []
    max_chars = 640

    def add(label: str, raw: str, *, value_limit: int = 180) -> None:
        label = re.sub(r'\s+', ' ', label or '').strip()[:36]
        value = re.sub(r'\s+', ' ', raw or '').strip()
        if not label or not value:
            return
        separator = ' | ' if bits else ''
        available = max_chars - sum(len(bit) + 3 for bit in bits) - len(separator) - len(label) - 1
        if available < 4:
            return
        limit = min(value_limit, available)
        if len(value) > limit:
            value = value[:max(1, limit - 3)].rstrip() + '...'
        candidate = label + '=' + value
        if sum(len(bit) + 3 for bit in bits) + len(separator) + len(candidate) <= max_chars:
            bits.append(candidate)

    by_key: dict[str, list[str]] = {}
    key_labels: dict[str, str] = {}
    for key, raw_values in d.items():
        folded = key.casefold()
        by_key.setdefault(folded, []).extend(raw_values)
        key_labels.setdefault(folded, key)
    consumed: set[str] = set()

    def values(keys: tuple[str, ...], *, clean: bool = False, limit: int = 160) -> list[str]:
        found: list[str] = []
        for key in keys:
            folded = key.casefold()
            consumed.add(folded)
            for raw in by_key.get(folded, []):
                value = _clean_comm_value(raw) if clean else re.sub(r'\s+', ' ', raw).strip()
                if value and value not in found:
                    found.append(value[:limit])
        return found

    def add_values(
        label: str,
        keys: tuple[str, ...],
        *,
        clean: bool = False,
        limit: int = 120,
        max_items: int = 3,
    ) -> None:
        found = values(keys, clean=clean, limit=limit)
        if not found:
            return
        if len(found) > max_items:
            shown = found[:max_items]
            shown.append('(+%d more)' % (len(found) - max_items))
        else:
            shown = found
        add(label, ', '.join(shown), value_limit=limit + 40)

    # Morrowind exports the dialogue speaker under Speaker. TES4/TES5 exports use NPC.
    add_values('Speaker', ('Speaker',), clean=True, limit=100, max_items=4)
    npcs = values(('NPC',), clean=True, limit=100)
    if npcs:
        shown_npcs = npcs[:4]
        if len(npcs) > 4:
            shown_npcs.append('(+%d more)' % (len(npcs) - 4))
        add('NPCs' if len(npcs) > 1 else 'NPC', ', '.join(shown_npcs), value_limit=140)
    sex_values = values(('Sex',), limit=50)
    if sex_values:
        sex = sex_values[0]
        sx = {
            'мужчина': 'M', 'мужской': 'M', 'male': 'M', 'man': 'M', 'masculine': 'M',
            'женщина': 'F', 'женский': 'F', 'female': 'F', 'woman': 'F', 'feminine': 'F',
        }.get(sex.casefold(), sex)
        add('Sex', sx, value_limit=50)
    add_values('Race', ('Race',), limit=100, max_items=2)
    add_values('Class', ('Class', 'Clas'), clean=True, limit=100, max_items=2)
    add_values('Faction', ('Faction',), clean=True, limit=100, max_items=3)
    add_values('Emotion', ('EmotionType',), limit=40, max_items=1)
    quests = values(('Quest',), limit=200)
    q = _short_quest(quests[0]) if quests else ''
    if q and q != _short_quest(header_quest):
        add('Quest', q, value_limit=180)
    add_values('Stage', ('Quest Stage',), limit=40, max_items=1)
    add_values('Note', ('Comment (NAM2)',), limit=180, max_items=2)
    add_values('Keywords', ('KeyWords',), limit=220, max_items=2)

    for key, raw_values in by_key.items():
        if key in consumed or key.startswith('audio') or 'mesh' in key:
            continue
        label = {'comment (nam2)': 'Note', 'keywords': 'Keywords'}.get(key, key_labels.get(key, key))
        for raw in raw_values:
            add(label, raw, value_limit=180)

    # EET may append short descriptive lines without a `Key : Value` prefix.
    parts = re.split(r'\s*(?:\||\r?\n)\s*', comm or '')
    for part in parts:
        if ':' in part:
            continue
        value = re.sub(r'\s+', ' ', part).strip()
        if value and not value.casefold().startswith(('audio ', 'meshes ')):
            add('Detail', value, value_limit=160)
    return ' | '.join(bits)


def _meaningful_sctx(sctx: str) -> str:
    if not sctx:
        return ''
    lines = [line.strip() for line in re.split(r'\s*(?:\r?\n|;)\s*', sctx) if line.strip()]
    keep = [line for line in lines if _SCTX_KEEP.search(line)][:4]
    return ' ; '.join(keep)[:240]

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
