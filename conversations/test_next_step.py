from django.test import SimpleTestCase

from conversations.services.next_step import shown_while_streaming, take_next_step


class NextStepTests(SimpleTestCase):
    def test_reads_the_step_and_loses_no_text(self):
        for text, shown, step in (
            (
                "Found 3.\n\n<dare-next-step>Get posts</dare-next-step>",
                "Found 3.",
                "Get posts",
            ),
            ("Found 3, a < b", "Found 3, a < b", None),
            ("if x <", "if x <", None),
            # Only the next step, so there is no text to show.
            ("<dare-next-step>Get posts</dare-next-step>", "", "Get posts"),
            (
                "Done.\n<dare-next-step>\nGet posts\n</dare-next-step>",
                "Done.",
                "Get posts",
            ),
            # Misspelt closing tag.
            ("Done.\n<dare-next-step>Get posts</dare-next>", "Done.", "Get posts"),
            # Set in bold or as code.
            ("Done.\n**<dare-next-step>Go</dare-next-step>**", "Done.", "Go"),
            ("Done.\n`<dare-next-step>Go</dare-next-step>`", "Done.", "Go"),
            (
                "Done.\n<dare-next-step>Swap </div> for </p></dare-next-step>",
                "Done.",
                "Swap </div> for </p>",
            ),
            # Cut off by the token limit: half a step is no step.
            ("Done.\n<dare-next-step>Get po", "Done.", None),
            # Written before a tool round: that step has been taken since.
            (
                "One.\n<dare-next-step>Look</dare-next-step>\n\nTwo.",
                "One.\n\nTwo.",
                None,
            ),
            (
                "One.\n<dare-next-step>A</dare-next-step>\n\nTwo.\n"
                "<dare-next-step>B</dare-next-step>",
                "One.\n\nTwo.",
                "B",
            ),
        ):
            with self.subTest(text=text):
                self.assertEqual(take_next_step(text), (shown, step))

    def test_a_note_of_dares_own_never_reaches_the_reader(self):
        note = '<dare-note>\nArtifact 12, "Visits", visual, version 1.\n</dare-note>'
        for text, shown in (
            (f"Two parks grew.\n\n{note}", "Two parks grew."),
            (f"{note}\n\nTwo parks grew.", "Two parks grew."),
            (f"One.\n\n{note}\n\nTwo.", "One.\n\nTwo."),
            ("Two parks grew.\n\n<dare-note>\nArtifact 12", "Two parks grew."),
            (note, ""),
        ):
            with self.subTest(text=text):
                self.assertEqual(take_next_step(text), (shown, None))
                parts = [shown_while_streaming(text[:end]) for end in range(len(text))]
                self.assertFalse([part for part in parts if "dare" in part])
                self.assertFalse([part for part in parts if "Artifact" in part])

    def test_text_about_the_note_is_no_note(self):
        for text in (
            "Write `<dare-note>` before it. Then go on.",
            "It ends in <dare-note>",
            "So:\n\n```html\n<dare-note>\nBread\n</dare-note>\n```\n\nThat is all.",
            "So:\n\n~~~\n<dare-note>\nBread",
        ):
            with self.subTest(text=text):
                self.assertEqual(take_next_step(text), (text, None))
                self.assertEqual(shown_while_streaming(text), text)

    def test_no_part_of_the_marker_shows_while_it_streams(self):
        reply = "Found 3. a < b\n\n<dare-next-step>\nGet posts\n</dare-next-step>"
        seen = {shown_while_streaming(reply[:end]) for end in range(len(reply) + 1)}
        self.assertFalse([text for text in seen if "dare" in text or "Get" in text])
        self.assertIn("Found 3. a < b", seen)
