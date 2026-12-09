import asyncio
import unittest
from pathlib import Path

import httpx
from pydantic import ValidationError

from redteam.bootstrap import make_runner
from redteam.execute import HttpTargetClient, OpenAIChatTargetClient
from redteam.models import Target
from redteam.plan import build_plan

ROOT = Path(__file__).resolve().parents[1]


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

    def test_bootstrap_selects_the_target_adapter_by_protocol(self):
        plan = build_plan(ROOT / "examples/demo.yaml", ROOT / "examples/cases.yaml")

        async def check():
            async with httpx.AsyncClient() as client:
                runner = make_runner(plan, client, storage=None)
                self.assertIsInstance(runner.target, HttpTargetClient)

                plan.config.target.protocol = "openai_chat"
                plan.config.target.model = "test-model"
                runner = make_runner(plan, client, storage=None)
                self.assertIsInstance(runner.target, OpenAIChatTargetClient)

        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
