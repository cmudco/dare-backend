"""Small changes to a source, written by a model as pairs of old and new text."""

from django.test import SimpleTestCase
from pydantic import ValidationError

from artifacts.domain.edits import Edit, EditError, apply_edits

SOURCE = "bars({ title: 'Visitors', rows: [['Zion', 4], ['Arches', 1]] })"


class ApplyEditsTests(SimpleTestCase):
    def assert_refused(self, problem: str, *edits: Edit) -> None:
        with self.assertRaisesRegex(EditError, problem):
            apply_edits(SOURCE, list(edits))

    def test_replaces_the_one_place_and_keeps_the_rest(self):
        edits = [Edit(old="['Zion', 4]", new="['Zion', 5]")]

        self.assertEqual(apply_edits(SOURCE, edits), SOURCE.replace("4", "5"))

    def test_a_later_edit_sees_what_an_earlier_one_wrote(self):
        edits = [
            Edit(old="['Arches', 1]", new="['Arches', 1], ['Acadia', 3]"),
            Edit(old="['Acadia', 3]", new="['Acadia', 4]"),
        ]

        self.assertIn("['Arches', 1], ['Acadia', 4]", apply_edits(SOURCE, edits))

    def test_says_which_edit_does_not_fit_and_how_often_it_was_found(self):
        good = Edit(old="Zion", new="Yosemite")

        self.assert_refused(r"edits\.1:.* 0 times.*'Zion'", good, good)
        self.assert_refused(r"edits\.0:.* 3 times.*'\['", Edit(old="[", new="("), good)

    def test_places_that_overlap_count_as_several(self):
        page = "  </div>\n" * 3

        with self.assertRaisesRegex(EditError, "2 times"):
            apply_edits(page, [Edit(old="  </div>\n" * 2, new="  </div>\n")])

    def test_shows_only_the_start_of_a_long_text(self):
        with self.assertRaises(EditError) as caught:
            apply_edits(SOURCE, [Edit(old="Yellowstone " * 100, new="")])

        self.assertIn("'Yellowstone Yellowstone", str(caught.exception))
        self.assertLess(len(str(caught.exception)), 250)

    def test_empty_text_to_replace_is_refused(self):
        with self.assertRaises(ValidationError):
            Edit(old="", new="Zion")
