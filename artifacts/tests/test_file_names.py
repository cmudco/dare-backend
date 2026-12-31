from django.test import SimpleTestCase

from artifacts.domain.file_names import pdf_file_name


class PdfFileNameTests(SimpleTestCase):
    def test_a_file_is_named_after_the_title(self):
        for title, name in (
            ("Park Visits: 2019 vs. 2024", "park_visits_2019_vs._2024.pdf"),
            ("KSE-100 _ été", "kse-100_été.pdf"),
            ("हिन्दी की किताब", "हिन्दी_की_किताब.pdf"),
            ('C:\\a/b*"?"<c>|\r\n\x00d', "c_a_b_c_d.pdf"),
            ("...?", "artifact.pdf"),
            ("公园" * 250, "公园" * 40 + ".pdf"),
        ):
            with self.subTest(title=title):
                self.assertEqual(pdf_file_name(title), name)
