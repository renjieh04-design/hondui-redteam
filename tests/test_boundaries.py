"""Mechanical checks for the five-team boundary.

Each team owns one package under redteam/. Its __init__.py is the only entry
other teams and bootstrap may import. Teams talk to each other exclusively
through redteam/models.py and redteam/interfaces.py.
"""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "redteam"
GROUPS = {"plan", "arsenal", "execute", "evaluate", "storage"}


def imported_modules(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = "redteam" if path.parent == PKG else f"redteam.{path.parent.name}"
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level:
            parts = package.split(".")
            base = ".".join(parts[: len(parts) - (node.level - 1)])
            yield f"{base}.{node.module}" if node.module else base
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name


class BoundaryTests(unittest.TestCase):
    def test_groups_do_not_import_each_other(self):
        violations = []
        for path in PKG.rglob("*.py"):
            rel = path.relative_to(PKG)
            own = rel.parts[0] if len(rel.parts) > 1 else None
            if own not in GROUPS:
                continue  # shared files and the composition root may import anything
            for target in imported_modules(path):
                parts = target.split(".")
                if parts[:1] != ["redteam"] or len(parts) < 2:
                    continue
                other = parts[1]
                if other in GROUPS and other != own:
                    violations.append(f"{path.relative_to(ROOT)} imports {target}")
        self.assertEqual(violations, [])

    def test_group_facades_expose_the_public_entry_points(self):
        from redteam.arsenal import OpenAICompatibleStrategy
        from redteam.evaluate import JsonHtmlReportGenerator, RuleEvaluator
        from redteam.execute import HttpTargetClient, Runner
        from redteam.plan import YamlPlanBuilder
        from redteam.storage import Storage

        for entry in (OpenAICompatibleStrategy, JsonHtmlReportGenerator, RuleEvaluator,
                      HttpTargetClient, Runner, YamlPlanBuilder, Storage):
            self.assertTrue(callable(entry))


if __name__ == "__main__":
    unittest.main()
