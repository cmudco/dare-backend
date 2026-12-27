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

    def test_no_part_of_the_marker_shows_while_it_streams(self):
        reply = "Found 3. a < b\n\n<dare-next-step>\nGet posts\n</dare-next-step>"
        seen = {shown_while_streaming(reply[:end]) for end in range(len(reply) + 1)}
        self.assertFalse([text for text in seen if "dare" in text or "Get" in text])
        self.assertIn("Found 3. a < b", seen)
