from django.test import SimpleTestCase

from artifacts.constants import ArtifactKind
from artifacts.domain.snippets import snippet_artifact_shape


class SnippetArtifactShapeTests(SimpleTestCase):
    def test_a_component_is_code_named_after_its_default_export(self):
        shape = snippet_artifact_shape(
            "jsx", "export default function Counter() { return <div /> }"
        )
        self.assertEqual((shape.kind, shape.language), (ArtifactKind.CODE, "jsx"))
        self.assertEqual(shape.title, "Counter")

    def test_svg_is_html(self):
        shape = snippet_artifact_shape("svg", "<svg><title>Trail map</title></svg>")
        self.assertEqual((shape.kind, shape.language), (ArtifactKind.HTML, "svg"))
        self.assertEqual(shape.title, "Trail map")

    def test_names_come_from_html_title_and_leading_comment(self):
        html = snippet_artifact_shape(
            "html", "<html><head><title>Click Counter</title></head></html>"
        )
        self.assertEqual(html.title, "Click Counter")
        python = snippet_artifact_shape("python", "# List slicing demo\nx = [1]")
        self.assertEqual(python.title, "List slicing demo")

    def test_shebangs_and_preprocessor_lines_are_not_titles(self):
        self.assertEqual(
            snippet_artifact_shape("bash", "#!/bin/bash\necho hi").title,
            "Bash snippet",
        )
        self.assertEqual(
            snippet_artifact_shape("c", "#include <stdio.h>").title, "C snippet"
        )

    def test_html_and_unknown_languages(self):
        html = snippet_artifact_shape("HTML", "<p>hi</p>")
        self.assertEqual(html.kind, ArtifactKind.HTML)
        self.assertEqual(html.title, "HTML snippet")
        unknown = snippet_artifact_shape("", "plain text")
        self.assertEqual(unknown.kind, ArtifactKind.CODE)
        self.assertEqual(unknown.language, "text")
