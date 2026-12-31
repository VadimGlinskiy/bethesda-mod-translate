"""Regression tests for CORE-03 (verify_output validation) and CORE-04 (sync_approved_decisions empty project)."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import types
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from translator.glossary_review_batch import sync_approved_decisions
from translator.work_maintenance import verify_output


def _make_xml(path: Path, entries: list[tuple[str, str]]) -> Path:
    root = ET.Element('SSTXMLRessources')
    content = ET.SubElement(root, 'Content')
    for idx, (orig, trad) in enumerate(entries):
        s = ET.SubElement(content, 'String')
        ET.SubElement(s, 'GRUP').text = 'MISC'
        ET.SubElement(s, 'CHAMP').text = 'FULL'
        ET.SubElement(s, 'ID').text = f'00000{idx}'
        ET.SubElement(s, 'EDID').text = f'Test_{idx}'
        ET.SubElement(s, 'INDEX').text = '0'
        ET.SubElement(s, 'ORIGINAL').text = orig
        ET.SubElement(s, 'TRADUIT').text = trad
    path.write_bytes(ET.tostring(root, encoding='utf-8', xml_declaration=True))
    return path


def _fake_tool() -> types.SimpleNamespace:
    def _parse_eet_xml(p: Path):
        tree = ET.parse(p)
        return tree.getroot().findall('.//String')

    return types.SimpleNamespace(_parse_eet_xml=_parse_eet_xml)


def _setup_verify_case(tmp: Path, out_json_name: str, out_json_content: str) -> tuple[Path, Path, Path]:
    src = _make_xml(tmp / 'src.xml', [('Hello', 'Hello')])
    dst = _make_xml(tmp / 'dst.xml', [('Hello', 'Привет')])
    work = tmp / 'work'
    out_dir = work / 'out'
    out_dir.mkdir(parents=True)
    (out_dir / out_json_name).write_text(out_json_content, encoding='utf-8')
    manifest = {
        'source_xml_sha256': hashlib.sha256(src.read_bytes()).hexdigest(),
        'mod_xml': str(src),
        'output_xml': str(dst),
        'output_xml_sha256': hashlib.sha256(dst.read_bytes()).hexdigest(),
        'total_esps': 1,
    }
    (work / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    return work, src, dst


class TestCore03VerifyOutput(unittest.TestCase):
    def test_valid_translation_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work, src, dst = _setup_verify_case(Path(td), 'chunk_01.json', '{"0": "Привет"}')
            res = verify_output(_fake_tool(), work, src, dst)
            self.assertTrue(res['ok'], res)
            self.assertEqual(res['checked_translations'], 1)
            self.assertEqual(res['errors'], [])
            self.assertEqual(res['leftover_latin_count'], 0)

    def test_leftover_latin_warning_non_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            orig = 'Details: ::CORRUPTED:: Password123 [[T0]]<font color="#fff">text</font>'
            trad = 'Подробности: ::CORRUPTED:: Password123 [[T0]]<font color="#fff">текст</font>'
            src = _make_xml(tmp / 'src.xml', [(orig, orig)])
            dst = _make_xml(tmp / 'dst.xml', [(orig, trad)])
            work = tmp / 'work'
            out_dir = work / 'out'
            out_dir.mkdir(parents=True)
            (out_dir / 'chunk_01.json').write_text(json.dumps({'0': trad}, ensure_ascii=False), encoding='utf-8')
            manifest = {
                'source_xml_sha256': hashlib.sha256(src.read_bytes()).hexdigest(),
                'mod_xml': str(src),
                'output_xml': str(dst),
                'output_xml_sha256': hashlib.sha256(dst.read_bytes()).hexdigest(),
                'total_esps': 1,
            }
            (work / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            res = verify_output(_fake_tool(), work, src, dst)
            self.assertTrue(res['ok'], res)
            self.assertEqual(res['errors'], [])
            self.assertEqual(res['leftover_latin_count'], 1)
            self.assertEqual(res['leftover_latin_samples'][0]['words'], ['CORRUPTED'])

    def test_rejects_out_of_range_key(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work, src, dst = _setup_verify_case(Path(td), 'bad_range.json', '{"999": "bad"}')
            res = verify_output(_fake_tool(), work, src, dst)
            self.assertFalse(res['ok'])
            self.assertEqual(res['checked_translations'], 0)
            joined = ' | '.join(res['errors'])
            self.assertIn('bad_range.json', joined)
            self.assertIn('999', joined)

    def test_rejects_empty_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work, src, dst = _setup_verify_case(Path(td), 'empty.json', '   \n')
            res = verify_output(_fake_tool(), work, src, dst)
            self.assertFalse(res['ok'])
            self.assertEqual(res['checked_translations'], 0)
            self.assertTrue(any('empty.json' in e for e in res['errors']), res['errors'])

    def test_rejects_malformed_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work, src, dst = _setup_verify_case(Path(td), 'broken.json', '{not valid')
            res = verify_output(_fake_tool(), work, src, dst)
            self.assertFalse(res['ok'])
            self.assertEqual(res['checked_translations'], 0)
            self.assertTrue(any('broken.json' in e for e in res['errors']), res['errors'])

    def test_rejects_array_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work, src, dst = _setup_verify_case(Path(td), 'array.json', '["Привет"]')
            res = verify_output(_fake_tool(), work, src, dst)
            self.assertFalse(res['ok'])
            self.assertEqual(res['checked_translations'], 0)
            self.assertTrue(any('array.json' in e for e in res['errors']), res['errors'])

    def test_rejects_wrong_value_type(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work, src, dst = _setup_verify_case(Path(td), 'bad_type.json', '{"0": 123}')
            res = verify_output(_fake_tool(), work, src, dst)
            self.assertFalse(res['ok'])
            self.assertEqual(res['checked_translations'], 0)
            joined = ' | '.join(res['errors'])
            self.assertIn('bad_type.json', joined)
            self.assertIn('0', joined)

    def test_rejects_non_integer_key(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work, src, dst = _setup_verify_case(Path(td), 'bad_key.json', '{"abc": "Привет"}')
            res = verify_output(_fake_tool(), work, src, dst)
            self.assertFalse(res['ok'])
            self.assertEqual(res['checked_translations'], 0)
            joined = ' | '.join(res['errors'])
            self.assertIn('bad_key.json', joined)
            self.assertIn('abc', joined)


class TestCore04SyncApprovedDecisions(unittest.TestCase):
    def test_empty_work_dir_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            res = sync_approved_decisions(work, dry_run=True)
            self.assertTrue(res['ok'], res)
            self.assertEqual(res['applied'], 0)
            self.assertEqual(res['planned'], 0)
            self.assertEqual(res['updated'], 0)

    def test_work_dir_with_out_no_conflicts_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            (work / 'out').mkdir()
            res = sync_approved_decisions(work, dry_run=False)
            self.assertTrue(res['ok'], res)
            self.assertEqual(res['applied'], 0)

    def test_missing_conflicts_with_decisions_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            state_dir = work / 'state'
            state_dir.mkdir()
            (state_dir / 'glossary_decisions.json').write_text(
                json.dumps({'decisions': {'iss_1': {'action': 'approve', 'translation': 'Меч'}}}),
                encoding='utf-8',
            )
            res = sync_approved_decisions(work, dry_run=True)
            self.assertFalse(res['ok'], res)

    def test_missing_out_with_conflicts_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            (work / 'glossary_conflicts.json').write_text('[]', encoding='utf-8')
            res = sync_approved_decisions(work, dry_run=True)
            self.assertFalse(res['ok'], res)


if __name__ == '__main__':
    unittest.main()
