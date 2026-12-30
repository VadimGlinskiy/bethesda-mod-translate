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


if __name__ == '__main__':
    unittest.main()
