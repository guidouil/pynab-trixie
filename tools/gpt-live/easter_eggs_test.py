from unittest import IsolatedAsyncioTestCase

import easter_eggs


class MatrixVoiceCodeTest(IsolatedAsyncioTestCase):
    async def test_declared_codes_have_distinct_spoken_replies(self):
        expected = {
            "white_rabbit": (
                "pilule rouge",
                "pilule bleue",
                "appelle l’opérateur",
            ),
            "red_pill": ("services du Terrier",),
            "blue_pill": ("décaféiné",),
            "operator": ("lecteur de badges", "service météo"),
            "no_spoon": ("couverts quantiques",),
        }
        schema = easter_eggs.TOOL["parameters"]
        codes = schema["properties"]["code"]["enum"]
        self.assertEqual(set(codes), set(expected))
        for code, fragments in expected.items():
            with self.subTest(code=code):
                reply = (await easter_eggs.call_tool({"code": code}))["text"]
                for fragment in fragments:
                    self.assertIn(fragment, reply)
                self.assertIn(code, easter_eggs.INSTRUCTIONS)

    async def test_rejects_unknown_codes_and_invalid_arguments(self):
        for arguments in (
            None,
            [],
            {},
            {"code": ["white_rabbit"]},
            {"code": "WHITE_RABBIT"},
            {"code": "white_rabbit", "extra": True},
        ):
            with self.subTest(arguments=arguments):
                self.assertEqual(
                    await easter_eggs.call_tool(arguments),
                    {"error": "Ce code Matrix est inconnu."},
                )
