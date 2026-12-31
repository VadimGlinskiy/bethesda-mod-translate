import unittest
import xml.etree.ElementTree as ET

from translator import eet_tool_impl as eet_tool


class ScriptCodeIntegrityTests(unittest.TestCase):
    def _script_element(self):
        element = ET.Element('ESP')
        for tag, value in (
            ('GRUP', 'SCPT'),
            ('CHAMP', 'SCTX'),
            ('ORIGINAL', 'ScriptName QuestScript\nEvent OnActivate(ObjectReference akActionRef)\n    SetStage(QuestA, 1)\nEndEvent\n'),
        ):
            child = ET.SubElement(element, tag)
            child.text = value
        return element

    def test_script_code_change_is_rejected(self):
        element = self._script_element()
        changed = 'ScriptName QuestScript\nEvent OnActivate(ObjectReference akActionRef)\n    SetStage(QuestA, 2)\nEndEvent\n'

        errors, _ = eet_tool._validate_record_translation(element, changed)

        self.assertIn('script_code_changed', errors)

    def test_unchanged_script_code_is_accepted(self):
        element = self._script_element()

        errors, _ = eet_tool._validate_record_translation(
            element,
            element.findtext('ORIGINAL'),
        )

        self.assertNotIn('script_code_changed', errors)

    def test_script_field_is_excluded_from_translation(self):
        for grup in ('INFO', 'PERK', 'QUST', 'REFR', 'SCPT', 'TERM'):
            self.assertIn((grup, 'SCTX'), eet_tool.SKIP_FIELDS)

    def test_scda_is_translatable_and_sctx_is_ignored(self):
        from translator.game_profiles import SKIP_FIELDS_BY_GAME

        for game, skip_fields in SKIP_FIELDS_BY_GAME.items():
            self.assertIn(('SCPT', 'SCTX'), skip_fields, game)
            self.assertNotIn(('SCPT', 'SCDA'), skip_fields, game)

        self.assertIn(('SCPT', 'SCDA'), eet_tool.SCRIPT_FIELDS)
        element = ET.Element('ESP')
        for tag, value in (
            ('GRUP', 'SCPT'),
            ('CHAMP', 'SCDA'),
            ('ORIGINAL', 'MessageBox "Hello"'),
        ):
            child = ET.SubElement(element, tag)
            child.text = value
        errors, _ = eet_tool._validate_record_translation(element, 'MessageBox "Привет"')
        self.assertNotIn('script_code_changed', errors)

    def test_script_literal_quotes_and_placeholders(self):
        from translator.qa_checks import validate_script_literals

        orig = 'Debug.MessageBox("Gold: %.0f for %s")'
        self.assertEqual(validate_script_literals('SCTX', orig, 'Debug.MessageBox("Золото: %.0f для %s")'), [])
        self.assertIn('script_unbalanced_quotes', validate_script_literals('SCTX', orig, 'Debug.MessageBox("Золото: %.0f для %s)'))
        self.assertIn('script_placeholder_mismatch', validate_script_literals('SCTX', orig, 'Debug.MessageBox("Золото: %d")'))
        self.assertIn('script_placeholder_mismatch', validate_script_literals('SCDA', 'You gained %.0f gold.', 'Вы получили золото.'))
        self.assertEqual(validate_script_literals('SCDA', 'You gained %.0f gold.', 'Вы получили %.0f золота.'), [])


if __name__ == '__main__':
    unittest.main()
