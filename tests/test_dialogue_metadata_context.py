"""Coverage for EET COMMENTAIRE metadata passed to translation tasks."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from translator.text_utils import _compact_icon_context, _compact_meta, _meaningful_sctx, strip_noisy_comm

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'bethesda_translate.py'


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), '--game', 'morrowind', *args],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        check=False,
    )


class DialogueMetadataContextTests(unittest.TestCase):
    def test_morrowind_speaker_race_class_and_faction_are_kept(self) -> None:
        comment = "\n".join((
            "Speaker : Socucius Ergalla",
            "Race : Imperial",
            "Class : Scout",
            "Faction : Blades",
        ))

        compact = _compact_meta(strip_noisy_comm(comment))

        self.assertIn("Speaker=Socucius Ergalla", compact)
        self.assertIn("Race=Imperial", compact)
        self.assertIn("Class=Scout", compact)
        self.assertIn("Faction=Blades", compact)

    def test_tes4_tes5_dialogue_metadata_is_kept(self) -> None:
        comment = "\n".join((
            "NPC : Nick Valentine",
            "Faction : Railroad",
            "Quest : ([00123456]QST_Test) Find the contact",
            "EmotionType : Anger",
            "Comment (NAM2) : Keep the response restrained",
        ))

        compact = _compact_meta(strip_noisy_comm(comment))

        self.assertIn("NPC=Nick Valentine", compact)
        self.assertIn("Faction=Railroad", compact)
        self.assertIn("Emotion=Anger", compact)
        self.assertIn("Quest=", compact)
        self.assertIn("Note=Keep the response restrained", compact)

    def test_legacy_class_label_and_stage_are_supported(self) -> None:
        compact = _compact_meta(strip_noisy_comm("Clas : Battlemage\nQuest Stage : 20"))

        self.assertEqual(compact, "Class=Battlemage | Stage=20")

    def test_multiple_npcs_remain_gender_ambiguous_and_values_are_bounded(self) -> None:
        long_note = "x" * 400
        compact = _compact_meta(strip_noisy_comm(
            "NPC : A\nNPC : B\nNPC : C\nNPC : D\nComment (NAM2) : " + long_note
        ))

        self.assertIn("NPCs=A, B, C, D", compact)
        note = next(bit for bit in compact.split(" | ") if bit.startswith("Note="))
        self.assertLessEqual(len(note.removeprefix("Note=")), 180)

    def test_keywords_unknown_labels_and_unlabelled_details_are_kept(self) -> None:
        compact = _compact_meta(strip_noisy_comm(
            "KeyWords : Food, Ingredient\nScript : FOLON_QuestScript\n"
            "Property : DisplayName\nBook is a Scroll"
        ))

        self.assertIn("Keywords=Food, Ingredient", compact)
        self.assertIn("Script=FOLON_QuestScript", compact)
        self.assertIn("Property=DisplayName", compact)
        self.assertIn("Detail=Book is a Scroll", compact)

    def test_all_metadata_is_bounded_per_record(self) -> None:
        comment = strip_noisy_comm("\n".join(f"Field{idx} : " + "x" * 180 for idx in range(12)))
        compact = _compact_meta(comment)

        self.assertLessEqual(len(compact), 640)
        self.assertIn("Field0=", compact)

    def test_icon_context_is_decoded_and_redundant_icons_are_omitted(self) -> None:
        self.assertEqual(_compact_icon_context('301'), 'Light armor')
        self.assertEqual(_compact_icon_context('1'), 'Male')
        self.assertEqual(_compact_icon_context('10'), '')

    def test_sctx_keeps_relevant_script_lines_with_a_bounded_window(self) -> None:
        sctx = "Begin GameMode\nSet QuestStage to 3\nJournal TestQuest 30\n"
        sctx += "Player.AddItem Gold001 100\nMessageBox this line is shown to the player\n"
        sctx += "UnrelatedVariable = 9"

        compact = _meaningful_sctx(sctx)

        self.assertIn('Set QuestStage to 3', compact)
        self.assertIn('Journal TestQuest 30', compact)
        self.assertIn('Player.AddItem Gold001 100', compact)
        self.assertIn('MessageBox this line is shown to the player', compact)
        self.assertNotIn('UnrelatedVariable', compact)
        self.assertLessEqual(len(compact), 240)

    def test_audio_and_mesh_paths_remain_excluded(self) -> None:
        compact = _compact_meta(strip_noisy_comm(
            "Speaker : Nerevarine\nAudio : Sound\\voice.wav\nMeshes : Meshes\\actor.nif"
        ))

        self.assertEqual(compact, "Speaker=Nerevarine")

    def test_morrowind_speaker_metadata_reaches_the_dialogue_task(self) -> None:
        xml = '''<?xml version="1.0" encoding="utf-8"?>
<DocumentElement>
  <ESP><EDID>TestDialogue</EDID><ID>00000001</ID><GRUP>DIAL</GRUP><CHAMP>FULL</CHAMP><ORIGINAL>Greeting</ORIGINAL><TRADUIT></TRADUIT><STATUS>0</STATUS><INDEX>0</INDEX></ESP>
  <ESP><EDID>TestDialogue</EDID><ID>00000002</ID><GRUP>INFO</GRUP><CHAMP>NAM1</CHAMP><ORIGINAL>Welcome, traveler.</ORIGINAL><TRADUIT></TRADUIT><STATUS>0</STATUS><INDEX>0</INDEX><COMMENTAIRE>Speaker : Nerevarine
Race : Dark Elf
Class : Scout
Faction : Fighters Guild</COMMENTAIRE></ESP>
  <ESP><EDID>TestDialogue</EDID><ID>00000003</ID><GRUP>INFO</GRUP><CHAMP>NAM1</CHAMP><ORIGINAL>Did you bring the letter?</ORIGINAL><TRADUIT></TRADUIT><STATUS>0</STATUS><INDEX>0</INDEX><COMMENTAIRE>Speaker : Guard</COMMENTAIRE></ESP>
  <ESP><EDID>TestDialogue</EDID><ID>00000004</ID><GRUP>INFO</GRUP><CHAMP>NAM1</CHAMP><ORIGINAL>I have it here.</ORIGINAL><TRADUIT></TRADUIT><STATUS>0</STATUS><INDEX>0</INDEX><COMMENTAIRE>Speaker : Nerevarine</COMMENTAIRE></ESP>
</DocumentElement>
'''
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            xml_path = temp / 'mod.xml'
            work_dir = temp / 'work'
            xml_path.write_text(xml, encoding='utf-8')

            start = _run_cli('start', str(xml_path), '--work', str(work_dir))
            self.assertEqual(start.returncode, 0, start.stderr)
            next_task = _run_cli('next-task', '--work', str(work_dir), '--pack-scenes', '--max-rows', '2', '--inline')
            self.assertEqual(next_task.returncode, 0, next_task.stderr)
            response = json.loads(next_task.stdout)
            task_path = Path(response['task_file'])
            payload = json.loads(task_path.read_text(encoding='utf-8'))

        speaker_id = payload['target_meta']['2']['sp']
        speaker = payload['speakers'][speaker_id]
        self.assertIn('Speaker=Nerevarine', speaker)
        self.assertIn('Race=Dark Elf', speaker)
        self.assertIn('Class=Scout', speaker)
        self.assertIn('Faction=Fighters Guild', speaker)
        following = [row for row in payload.get('context', []) if row.get('role') == 'following_line']
        self.assertTrue(following)
        self.assertIn('Did you bring the letter?', following[0]['orig'])

    def test_record_icon_reaches_an_entity_task(self) -> None:
        xml = '''<?xml version="1.0" encoding="utf-8"?>
<DocumentElement>
  <ESP><EDID>TestArmor</EDID><ID>00000001</ID><GRUP>ARMO</GRUP><CHAMP>FULL</CHAMP><ICON>301</ICON><ORIGINAL>Light cuirass</ORIGINAL><TRADUIT></TRADUIT><STATUS>0</STATUS><INDEX>0</INDEX></ESP>
</DocumentElement>
'''
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            xml_path = temp / 'mod.xml'
            work_dir = temp / 'work'
            xml_path.write_text(xml, encoding='utf-8')

            start = _run_cli('start', str(xml_path), '--work', str(work_dir))
            self.assertEqual(start.returncode, 0, start.stderr)
            next_task = _run_cli('next-task', '--work', str(work_dir), '--inline')
            self.assertEqual(next_task.returncode, 0, next_task.stderr)
            response = json.loads(next_task.stdout)
            payload = json.loads(Path(response['task_file']).read_text(encoding='utf-8'))

        self.assertEqual(payload['target_meta']['1']['icon'], 'Light armor')
        self.assertNotIn('speakers', payload)


if __name__ == "__main__":
    unittest.main()
