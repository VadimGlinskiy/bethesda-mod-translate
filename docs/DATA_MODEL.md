# Data Model (`project.sqlite` Single Source of Truth)

Schema version: **`4`** (`translator/migrations/v001_initial.py` .. `v004_glossary_decisions.py`).

## Data Layers (`translator/domain_model.py`)
| Layer | Policy | Examples |
|---|---|---|
| `FACT` | immutable | `ORIGINAL`, `EDID`, `FormID`, `sex` |
| `TRANSLATION` | versioned | `records`, `translation_revisions` |
| `EVIDENCE` | preserved | `glossary_evidence` (`idx`, `edid`, `form_id`, `source`, `chunk`) |
| `DECISION` | audited | `glossary_decisions`, `glossary_decision_history` |
| `DERIVED` | recomputable | `glossary_conflicts` (real open blocking only), scores, indexes |
| `VIEW` | recoverable | `GLOSSARY.md` (`<!-- glossary-view:2; complete-export:false -->`), `reports/GLOSSARY_CONFLICTS.md` |

## Four Logical Term Buckets (`translator/glossary_classifier.py`)
- `glossary` — canonical names, factions, locations, quests, items
- `tm` — full descriptions / multi-sentence strings (`OMOD.DESC`, etc.)
- `component` — reusable compound parts (`## Утверждённые компоненты`)
- `pattern` — declarative templates (`{caliber} Receiver`)
