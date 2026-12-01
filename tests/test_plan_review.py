import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import yaml

from redteam.plan import build_plan
from redteam.plan.review import ReviewError, confirm, read_confirmation, summarize


class PlanReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.config = root / "run.yaml"
        self.cases = root / "cases.yaml"
        self.records = root / "confirmations"
        self.config.write_text(
            "name: format review\n"
            "target: {endpoint: 'https://example.invalid/check?secret=query-marker'}\n"
            "attacker: {endpoint: 'https://example.invalid', model: fixture}\n"
            "tests: {case_ids: [b, a]}\n", encoding="utf-8")
        self.library = [
            dict(id=key, category="format", severity="low", objective="Check reply format",
                 initial_prompt="Return a colour.", judge={"type": "text_contains", "value": "blue"})
            for key in ("a", "b")
        ]
        self.cases.write_text(yaml.safe_dump(self.library), encoding="utf-8")

    def build(self):
        return build_plan(self.config, self.cases)

    def cli(self, command, *extra):
        return subprocess.run(
            [sys.executable, "-m", "redteam.plan", command, "--config", str(self.config),
             "--cases", str(self.cases), "--records", str(self.records), *extra],
            capture_output=True, text=True, check=False,
        )

    def test_new_run_id_and_yaml_formatting_do_not_change_revision(self):
        first = self.build()
        self.config.write_text("# comment\n" + self.config.read_text(encoding="utf-8"), encoding="utf-8")
        second = self.build()
        self.assertNotEqual(first.run_id, second.run_id)
        self.assertEqual(summarize(first), summarize(second))
        summary = summarize(first)
        self.assertEqual([case["id"] for case in summary["cases"]], ["b", "a"])
        self.assertEqual(summary["limits"]["max_turns"], 3)

    def test_cli_confirmation_and_stale_version(self):
        first = self.cli("preview")
        self.assertEqual(first.returncode, 0, first.stderr)
        first_view = json.loads(first.stdout)
        self.assertEqual(first_view["status"], "pending")
        self.assertFalse(self.records.exists())
        revision = first_view["plan"]["revision"]
        saved = self.cli("confirm", "--revision", revision, "--reviewer", "fixture-reviewer")
        self.assertEqual(saved.returncode, 0, saved.stderr)
        self.assertEqual(json.loads(self.cli("preview").stdout)["status"], "confirmed")
        self.assertEqual(self.cli("confirm", "--revision", revision,
                                  "--reviewer", "fixture-reviewer").stdout, saved.stdout)
        self.config.write_text(self.config.read_text(encoding="utf-8") + "limits: {max_turns: 1}\n",
                               encoding="utf-8")
        changed = json.loads(self.cli("preview").stdout)
        self.assertEqual(changed["status"], "pending")
        self.assertNotEqual(changed["plan"]["revision"], revision)
        stale = self.cli("confirm", "--revision", revision, "--reviewer", "another")
        self.assertEqual(stale.returncode, 2)
        second = self.cli("confirm", "--revision", changed["plan"]["revision"], "--reviewer", "another")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(len(list(self.records.glob("*.json"))), 2)
        self.assertEqual(json.loads((self.records / f"{revision}.json").read_text(encoding="utf-8")),
                         json.loads(saved.stdout))

    def test_change_inside_selected_case_requires_confirmation(self):
        original = summarize(self.build())
        self.library[0]["judge"]["value"] = "green"
        self.cases.write_text(yaml.safe_dump(self.library), encoding="utf-8")
        self.assertNotEqual(original["revision"], summarize(self.build())["revision"])

    def test_receipt_excludes_raw_endpoints_prompts_and_credentials(self):
        config = yaml.safe_load(self.config.read_text(encoding="utf-8"))
        config["target"]["api_key_env"] = "REVIEW_FIXTURE_KEY"
        self.config.write_text(yaml.safe_dump(config), encoding="utf-8")
        with patch.dict(os.environ, {"REVIEW_FIXTURE_KEY": "fixture-value-marker"}):
            plan = self.build()
        record = confirm(plan, summarize(plan)["revision"], "fixture-reviewer", self.records)
        for marker in ("query-marker", "fixture-value-marker", "Return a colour.", "REVIEW_FIXTURE_KEY"):
            self.assertNotIn(marker, json.dumps(record))

    def test_concurrent_confirmations_keep_the_first_reviewer(self):
        plan = self.build()
        summary = summarize(plan)

        def attempt(name):
            try:
                return confirm(plan, summary["revision"], name, self.records)
            except ReviewError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, ["reviewer-a", "reviewer-b"]))
        accepted = [r for r in results if r is not None]
        self.assertEqual(len(accepted), 1)
        self.assertEqual(read_confirmation(self.records, summary), accepted[0])

    def test_invalid_input_or_blank_reviewer_creates_no_confirmation(self):
        plan = self.build()
        with self.assertRaises(ReviewError):
            confirm(plan, summarize(plan)["revision"], " ", self.records)
        self.config.write_text("secret-marker: [", encoding="utf-8")
        failed = self.cli("preview")
        self.assertEqual(failed.returncode, 2)
        self.assertFalse(failed.stdout)
        self.assertNotIn("secret-marker", failed.stderr)
        self.assertFalse(self.records.exists())

    def test_corrupt_receipt_fails_closed(self):
        plan = self.build()
        summary = summarize(plan)
        confirm(plan, summary["revision"], "fixture-reviewer", self.records)
        path = self.records / (summary["revision"] + ".json")
        path.write_text("{}", encoding="utf-8")
        with self.assertRaises(ReviewError):
            read_confirmation(self.records, summary)
        with self.assertRaises(ReviewError):
            confirm(plan, summary["revision"], "replacement", self.records)
        self.assertEqual(path.read_text(encoding="utf-8"), "{}")
