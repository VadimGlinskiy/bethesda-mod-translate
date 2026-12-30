"""Game-specific glossary profile for skyrim (G02.26)."""
from __future__ import annotations

GLOSSARY_PROFILE = {
    "game": 'skyrim',
    "entity_priority": {'FACT': 1, 'NPC_': 1, 'CLAS': 1, 'LCTN': 2, 'CELL': 2, 'WRLD': 2, 'WEAP': 3, 'ARMO': 3, 'ENCH': 4, 'MGEF': 4, 'HDPT': 5, 'QUST': 6},
    "series_rules": {'hdpt_separator': True, 'omod_receiver': False},
}
