from django.test import SimpleTestCase

from core.services.llm_utils.message_formatters import OpenAIMessageFormatter


class ResponsesApiInputTests(SimpleTestCase):
    def test_image_turns_use_typed_input_parts(self):
        messages = [
            {"role": "system", "content": "Be brief."},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Does my 2023 bar match?"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,AA"},
                    },
                ],
            },
        ]

        items = OpenAIMessageFormatter.format_for_responses_api(messages)

        self.assertEqual(
            items,
            [
                {"role": "system", "content": "Be brief."},
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "Does my 2023 bar match?"},
                        {
                            "type": "input_image",
                            "image_url": "data:image/png;base64,AA",
                        },
                    ],
                },
            ],
        )

    def test_the_mark_stands_on_the_last_question_with_an_answer(self):
        items = OpenAIMessageFormatter.format_for_responses_api(
            [
                {"role": "user", "content": "How big is the budget?"},
                {"role": "assistant", "content": "$18.4 million."},
                {"role": "user", "content": "Passage found for the next question"},
                {"role": "user", "content": "And for potholes?"},
            ]
        )
        question, *others = items
        rest = [dict(item) for item in others]

        OpenAIMessageFormatter.mark_what_comes_again(items)

        self.assertEqual(
            question["content"],
            [
                {
                    "type": "input_text",
                    "text": "How big is the budget?",
                    "prompt_cache_breakpoint": {"mode": "explicit"},
                }
            ],
        )
        self.assertEqual(others, rest)
