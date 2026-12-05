import tempfile
import unittest
from pathlib import Path

from agent.engine.agent_loop import AgentLoop
from agent.engine.builder import validate_file_plan
from agent.engine.runs import RunManager
from agent.engine.workspace import Workspace
from tests.fakes import FakeGateway
from tests.test_engine import wait_for

MATHX = "def double(x):\n    return x * 2\n"
MATHX_TEST = (
    "import unittest\n\nfrom mathx import double\n\n\n"
    "class DoubleTests(unittest.TestCase):\n    def test_double(self):\n        self.assertEqual(double(3), 6)\n\n\n"
    "if __name__ == '__main__':\n    unittest.main()\n"
)


class FilePlanTests(unittest.TestCase):
    def test_orders_code_before_tests_and_adds_readme(self) -> None:
        plan = validate_file_plan(
            {"files": [
                {"path": "./tests/test_store.py", "purpose": "tests"},
                {"path": "cli.py", "purpose": "entry point"},
                {"path": "store.py", "purpose": "storage"},
            ]}
        )
        self.assertEqual([item["path"] for item in plan], ["store.py", "cli.py", "tests/test_store.py", "README.md"])

    def test_adds_tests_for_python_projects(self) -> None:
        plan = validate_file_plan({"files": [{"path": "app.py", "purpose": "the app"}]})
        self.assertIn("tests/test_app.py", [item["path"] for item in plan])

    def test_drops_invented_dependencies_and_data_files(self) -> None:
        files = {"files": [
            {"path": "requirements.txt", "purpose": "deps"},
            {"path": "tasks.json", "purpose": "data"},
            {"path": "app.py", "purpose": "the app"},
        ]}
        plain = [i["path"] for i in validate_file_plan(files, "A to-do app that saves tasks to a JSON file")]
        self.assertNotIn("requirements.txt", plain)
        self.assertNotIn("tasks.json", plain)
        asked = [i["path"] for i in validate_file_plan(files, "A to-do app using the rich library")]
        self.assertIn("requirements.txt", asked)

    def test_rejects_paths_outside_the_project(self) -> None:
        for bad in ("../evil.py", "C:/x.py", "/etc/passwd"):
            with self.assertRaises(ValueError):
                validate_file_plan({"files": [{"path": bad, "purpose": "x"}]})


class CreateRunTests(unittest.TestCase):
    def test_create_writes_each_file_once_and_passes_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gateway = FakeGateway(
                plans=[{"files": [
                    {"path": "tests/test_mathx.py", "purpose": "Tests for double."},
                    {"path": "mathx.py", "purpose": "double(x) returns x * 2."},
                ]}],
                code=[MATHX, MATHX_TEST, "# mathx\n\nRun the tests: python -m unittest discover -s tests -t .\n"],
            )
            manager = RunManager(Path(tmp) / "data", gateway_factory=lambda model: gateway)
            run = manager.start(mode="create", instruction="A tiny math helper", workspace=tmp, project_name="mathx")
            self.assertEqual(wait_for(manager, run.id, {"waiting_approval", "failed"}), "waiting_approval")
            events = manager.get(run.id).events
            written = [e["path"] for e in events if e["type"] == "file_changed"]
            self.assertEqual(written, ["mathx.py", "tests/test_mathx.py", "README.md"])
            verification = [e for e in events if e["type"] == "verification"][-1]
            self.assertTrue(verification["passed"], verification)
            self.assertIn("tests/__init__.py", [c["path"] for c in manager.changes(run.id)])


class IdenticalRewriteTests(unittest.TestCase):
    def test_loop_finishes_when_regenerating_gives_the_same_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "proj"
            target.mkdir()
            (target / "mathx.py").write_text(MATHX, encoding="utf-8")
            ws = Workspace.create(target, Path(tmp) / "staging")
            rewrite = {"thought": "again", "tool": "write_file", "path": "mathx.py", "instruction": "double it"}
            gateway = FakeGateway(
                actions=[{"thought": "look", "tool": "read_file", "path": "mathx.py"}, rewrite, dict(rewrite), dict(rewrite)],
                code=[MATHX, MATHX, MATHX],
            )
            result = AgentLoop(ws, gateway, emit=lambda *a, **k: None, goal="g", context="").run("make double work")
            self.assertTrue(result.finished)
            self.assertEqual(result.steps, 3)


if __name__ == "__main__":
    unittest.main()
