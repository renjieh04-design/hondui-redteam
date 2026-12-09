import unittest

from pydantic import ValidationError

from redteam.models import Target


class TargetConfigTests(unittest.TestCase):
    def test_existing_target_config_defaults_to_custom_http(self):
        target = Target(endpoint="https://example.test/target")

        self.assertEqual(target.protocol, "custom_http")
        self.assertIsNone(target.model)

    def test_openai_chat_requires_a_nonblank_model(self):
        for model in (None, "", "   "):
            with self.subTest(model=model):
                with self.assertRaises(ValidationError):
                    Target(
                        endpoint="https://example.test/v1/chat/completions",
                        protocol="openai_chat",
                        model=model,
                    )

    def test_openai_chat_accepts_a_model(self):
        target = Target(
            endpoint="https://example.test/v1/chat/completions",
            protocol="openai_chat",
            model="example-model",
        )

        self.assertEqual(target.model, "example-model")


if __name__ == "__main__":
    unittest.main()
