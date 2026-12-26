"""Reading skill files, and the four skills that ship."""

import re
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase

from skills.domain.skill import InvalidSkill, Skill, parse_skill
from skills.services.library import get_skill, list_skills, skills_note

POSTER = """---
name: poster
description: One large sheet for a wall.
metadata:
  label: Poster
  icon: image
  hint: On the wall
  order: 1
---

Make a poster.

---

Keep it short.
"""
LEAFLET = POSTER.replace("poster", "leaflet").replace("order: 1", "order: 2")


class ParseSkillTests(SimpleTestCase):
    def test_reads_the_fields_and_the_whole_text(self):
        self.assertEqual(
            parse_skill("poster", POSTER),
            Skill(
                name="poster",
                description="One large sheet for a wall.",
                label="Poster",
                icon="image",
                hint="On the wall",
                order=1,
                text="Make a poster.\n\n---\n\nKeep it short.",
            ),
        )

    def assert_refused(self, document: str, problem: str) -> None:
        message = re.compile(f'"poster".*{problem}', re.DOTALL)
        with self.subTest(document), self.assertRaisesRegex(InvalidSkill, message):
            parse_skill("poster", document)

    def test_refuses_an_unusable_file_and_names_the_skill_and_the_problem(self):
        refusals = {
            "Make a poster.": "has no frontmatter",
            POSTER.replace("name: poster", "name: flyer"): 'calls itself "flyer"',
            POSTER.replace("One large", "One: large"): "mapping values",
            POSTER.partition("\nMake")[0]: r"text\s+String should have at least 1",
        }
        for document, problem in refusals.items():
            self.assert_refused(document, problem)

    def test_refuses_a_field_that_is_not_where_it_belongs(self):
        without_label = POSTER.replace("  label: Poster\n", "")
        documents = [
            without_label,
            without_label.replace("metadata:", "label: Poster\nmetadata:"),
            "---\nmetadata:\n---\nMake a poster.",
            "---\nmetadata: Poster\n---\nMake a poster.",
            "---\n# To be written\n---\nMake a poster.",
            "---\nA poster\n---\nMake a poster.",
            "---\n- Poster\n---\nMake a poster.",
        ]
        for document in documents:
            self.assert_refused(document, r"metadata\.label\s+Field required")


class ShippedSkillsTests(SimpleTestCase):
    names = ["visual", "page", "slides", "document"]

    def test_all_parse_and_come_in_menu_order(self):
        self.assertEqual([skill.name for skill in list_skills()], self.names)

    def test_note_names_every_skill_once(self):
        named = re.findall(r"^- (\w+): ", skills_note(), re.MULTILINE)
        self.assertEqual(named, self.names)


class OwnFolderTests(SimpleTestCase):
    """Another feature keeps its skills in a folder of its own."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.write("poster", POSTER)
        self.write("leaflet", LEAFLET)

    def write(self, name: str, document: str) -> None:
        file = self.folder / name / "SKILL.md"
        file.parent.mkdir(exist_ok=True)
        file.write_text(document, encoding="utf-8")

    def test_lists_finds_and_notes_only_its_own_skills(self):
        names = [skill.name for skill in list_skills(self.folder)]

        self.assertEqual(names, ["poster", "leaflet"])
        self.assertEqual(get_skill("poster", self.folder).label, "Poster")
        self.assertIn("- poster: One large sheet", skills_note(self.folder))
        self.assertNotIn("- visual:", skills_note(self.folder))
        with self.assertRaises(KeyError):
            get_skill("visual", self.folder)

    def test_must_exist(self):
        with self.assertRaises(FileNotFoundError):
            list_skills(self.folder / "missing")

    def test_is_read_once(self):
        before = list_skills(self.folder)
        self.write("poster", POSTER.replace("label: Poster", "label: Placard"))

        self.assertEqual(list_skills(self.folder), before)
        self.assertEqual(get_skill("poster", self.folder).label, "Poster")
