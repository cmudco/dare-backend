from django.test import SimpleTestCase

from artifacts.constants import ArtifactKind
from artifacts.domain.kinds import KINDS, file_name


class KindsTests(SimpleTestCase):
    def test_every_kind_has_a_row(self):
        self.assertEqual(list(KINDS), list(ArtifactKind))

    def test_a_file_is_named_after_the_title(self):
        for title, kind, name in (
            ("Park Visits: 2019 vs. 2024", "pptx", "park_visits_2019_vs._2024.pptx"),
            ("KSE-100 _ été", "docx", "kse-100_été.docx"),
            ("हिन्दी की किताब", "slides", "हिन्दी_की_किताब.pptx"),
            ('C:\\a/b*"?"<c>|\r\n\x00d', "pdf", "c_a_b_c_d.pdf"),
            ("...?", "pdf", "artifact.pdf"),
            ("公园" * 250, "pdf", "公园" * 40 + ".pdf"),
        ):
            with self.subTest(title=title):
                self.assertEqual(file_name(title, kind), name)
