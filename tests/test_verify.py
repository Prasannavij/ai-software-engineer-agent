import sys
import tempfile
import unittest
from pathlib import Path

from agent.engine.project_info import ProjectInfo
from agent.engine.verify import failure_report, verify
from agent.engine.workspace import Workspace

CLI = '''import argparse

parser = argparse.ArgumentParser()
parser.add_argument("path")
args = parser.parse_args()
print(open(args.path).read())
'''


class RunCheckTests(unittest.TestCase):
    def run_check(self, source: str) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "proj"
            target.mkdir()
            (target / "main.py").write_text(source, encoding="utf-8")
            ws = Workspace.create(target, Path(tmp) / "staging")
            result = verify(ws, ProjectInfo(languages=["python"], run_command=[sys.executable, "main.py"]))
            return next(check for check in result["checks"] if check["name"] == "run")

    def test_cli_that_needs_arguments_counts_as_started(self) -> None:
        check = self.run_check(CLI)
        self.assertTrue(check["ok"], check["output"])
        self.assertIn("needs command-line arguments", check["output"])

    def test_missing_package_gets_a_standard_library_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "proj"
            target.mkdir()
            (target / "main.py").write_text("import jsonpickle_not_installed\n", encoding="utf-8")
            ws = Workspace.create(target, Path(tmp) / "staging")
            result = verify(ws, ProjectInfo(languages=["python"], run_command=[sys.executable, "main.py"]))
            report = failure_report(ws, result)
            self.assertIn("MISSING PACKAGE(S): jsonpickle_not_installed", report)
            self.assertIn("standard library", report)

    def test_crash_still_fails(self) -> None:
        check = self.run_check("raise ValueError('boom')\n")
        self.assertFalse(check["ok"])


if __name__ == "__main__":
    unittest.main()
