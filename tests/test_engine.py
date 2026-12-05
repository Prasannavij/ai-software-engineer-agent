import tempfile
import time
import unittest
from pathlib import Path

from agent.engine.agent_loop import AgentLoop
from agent.engine.runs import RunManager
from agent.engine.workspace import Workspace
from tests.fakes import FakeGateway

BUGGY = "def add(a, b):\n    return a - b\n"
TEST = (
    "import unittest\nfrom calc import add\n\n\nclass T(unittest.TestCase):\n"
    "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
)


def make_project(root: Path) -> Path:
    project = root / "proj"
    (project / "tests").mkdir(parents=True)
    (project / "calc.py").write_text(BUGGY, encoding="utf-8")
    (project / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (project / "tests" / "test_calc.py").write_text(TEST, encoding="utf-8")
    return project


def wait_for(manager: RunManager, run_id: str, statuses: set[str], timeout: float = 60) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = manager.get(run_id).status
        if status in statuses:
            return status
        time.sleep(0.05)
    raise AssertionError(f"run stuck in {manager.get(run_id).status}: {manager.get(run_id).events[-3:]}")


class AgentLoopTests(unittest.TestCase):
    def test_edit_range_and_finish(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(Path(tmp))
            ws = Workspace.create(project, Path(tmp) / "stage")
            events = []
            gateway = FakeGateway(
                actions=[
                    {"thought": "look", "tool": "read_file", "path": "calc.py"},
                    {"thought": "fix", "tool": "edit_file", "path": "calc.py", "start_line": 2, "end_line": 2,
                     "instruction": "return the sum"},
                    {"thought": "done", "tool": "finish", "summary": "fixed add"},
                ],
                code=["```python\ndef add(a, b):\n    return a + b\n```"],
            )
            loop = AgentLoop(ws, gateway, emit=lambda t, **d: events.append((t, d)), goal="fix add", context="")
            result = loop.run("fix the add function")
            self.assertTrue(result.finished)
            self.assertEqual(result.changed_files, ["calc.py"])
            self.assertEqual(ws.read_text("calc.py"), "def add(a, b):\n    return a + b\n")
            self.assertTrue(any(t == "file_changed" for t, _ in events))

    def test_invalid_action_is_retried_by_validation_feedback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(Path(tmp))
            ws = Workspace.create(project, Path(tmp) / "stage")
            gateway = FakeGateway(actions=[{"thought": "x", "tool": "read_file"}])
            loop = AgentLoop(ws, gateway, emit=lambda *a, **k: None, goal="g", context="")
            with self.assertRaises(ValueError):
                loop._validate({"thought": "x", "tool": "read_file"})
            with self.assertRaises(ValueError):
                loop._validate({"thought": "x", "tool": "rm_rf"})


class GuardrailTests(unittest.TestCase):
    def run_loop(self, actions, code, **kwargs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        project = make_project(Path(tmp.name))
        ws = Workspace.create(project, Path(tmp.name) / "stage")
        observations = []
        loop = AgentLoop(
            ws,
            FakeGateway(actions=actions, code=code),
            emit=lambda t, **d: observations.append(d.get("text")) if t == "observation" else None,
            goal="g",
            context="",
            **kwargs,
        )
        loop.run("task")
        return ws, observations

    def test_edit_without_reading_is_refused(self) -> None:
        ws, obs = self.run_loop(
            [{"thought": "x", "tool": "edit_file", "path": "calc.py", "instruction": "sum"},
             {"thought": "d", "tool": "finish", "summary": "s"}],
            ["def add(a, b):\n    return a + b\n"],
        )
        self.assertIn("Read calc.py first", obs[0])
        self.assertEqual(ws.read_text("calc.py"), BUGGY)

    def test_syntax_error_is_not_written(self) -> None:
        bad = "def add(a, b): if a: return a + b\n"
        ws, obs = self.run_loop(
            [{"thought": "r", "tool": "read_file", "path": "calc.py"},
             {"thought": "x", "tool": "edit_file", "path": "calc.py", "instruction": "sum"},
             {"thought": "d", "tool": "finish", "summary": "s"}],
            [bad, bad, bad],
        )
        self.assertIn("NOT applied", obs[1])
        self.assertEqual(ws.read_text("calc.py"), BUGGY)

    def test_dropping_functions_is_refused(self) -> None:
        ws, obs = self.run_loop(
            [{"thought": "r", "tool": "read_file", "path": "calc.py"},
             {"thought": "x", "tool": "write_file", "path": "calc.py", "instruction": "add a mul function"},
             {"thought": "d", "tool": "finish", "summary": "s"}],
            ["def mul(a, b):\n    return a * b\n"],
        )
        self.assertIn("would remove add", obs[1])

    def test_protected_tests_cannot_be_edited(self) -> None:
        ws, obs = self.run_loop(
            [{"thought": "r", "tool": "read_file", "path": "tests/test_calc.py"},
             {"thought": "x", "tool": "edit_file", "path": "tests/test_calc.py", "instruction": "expect -1"},
             {"thought": "d", "tool": "finish", "summary": "s"}],
            ["whatever\n"],
            protected_paths={"tests/test_calc.py"},
        )
        self.assertIn("protected test file", obs[1])

    def test_stops_when_tests_pass(self) -> None:
        ws, obs = self.run_loop(
            [{"thought": "r", "tool": "read_file", "path": "calc.py"},
             {"thought": "x", "tool": "edit_file", "path": "calc.py", "instruction": "sum"}],
            ["def add(a, b):\n    return a + b\n"],
            test_command=["python", "-m", "unittest", "discover", "-s", "tests", "-t", "."],
            check_after_edit=True,
        )
        self.assertIn("ALL TESTS PASS", obs[1])


class PipelineTests(unittest.TestCase):
    def test_modify_run_fixes_bug_and_waits_for_approval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(Path(tmp))
            gateway = FakeGateway(
                plans=[{"steps": ["Fix add in calc.py"]}],
                actions=[
                    {"thought": "look", "tool": "read_file", "path": "calc.py"},
                    {"thought": "rewrite", "tool": "edit_file", "path": "calc.py", "instruction": "add the numbers"},
                    {"thought": "check", "tool": "run_tests"},
                    {"thought": "done", "tool": "finish", "summary": "add now sums"},
                ],
                code=["def add(a, b):\n    return a + b\n"],
            )
            manager = RunManager(Path(tmp) / "data", gateway_factory=lambda model: gateway)
            run = manager.start(mode="modify", instruction="Fix the add function", workspace=str(project))
            self.assertEqual(wait_for(manager, run.id, {"waiting_approval", "failed"}), "waiting_approval")
            self.assertIn("return a - b", (project / "calc.py").read_text(encoding="utf-8"))
            changes = manager.changes(run.id)
            self.assertEqual([c["path"] for c in changes], ["calc.py"])
            verification = [e for e in manager.get(run.id).events if e["type"] == "verification"][-1]
            self.assertTrue(verification["passed"], verification)

            manager.decide(run.id, True)
            self.assertEqual(wait_for(manager, run.id, {"completed", "failed", "completed_with_failures"}), "completed")
            self.assertIn("return a + b", (project / "calc.py").read_text(encoding="utf-8"))

    def test_run_mode_fixes_failing_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(Path(tmp))
            gateway = FakeGateway(
                actions=[
                    {"thought": "look", "tool": "read_file", "path": "calc.py"},
                    {"thought": "fix", "tool": "edit_file", "path": "calc.py", "start_line": 2, "end_line": 2,
                     "instruction": "sum"},
                ],
                code=["def add(a, b):\n    return a + b\n"],
            )
            manager = RunManager(Path(tmp) / "data", gateway_factory=lambda model: gateway)
            run = manager.start(mode="run", instruction="Run it and fix failures", workspace=str(project))
            self.assertEqual(wait_for(manager, run.id, {"waiting_approval", "failed"}), "waiting_approval")
            types = [e["type"] for e in manager.get(run.id).events]
            self.assertEqual(types.count("verification"), 2)
            manager.decide(run.id, False)
            self.assertEqual(wait_for(manager, run.id, {"rejected", "failed"}), "rejected")
            self.assertIn("return a - b", (project / "calc.py").read_text(encoding="utf-8"))

    def test_model_failure_is_reported_not_faked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(Path(tmp))
            gateway = FakeGateway()  # every model call fails
            manager = RunManager(Path(tmp) / "data", gateway_factory=lambda model: gateway)
            run = manager.start(mode="run", instruction="Run it", workspace=str(project), max_fix_rounds=1)
            status = wait_for(manager, run.id, {"failed", "completed", "waiting_approval"})
            self.assertEqual(status, "failed")
            self.assertTrue(any(e["type"] == "error" for e in manager.get(run.id).events))

    def test_create_requires_empty_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(Path(tmp))
            manager = RunManager(Path(tmp) / "data", gateway_factory=lambda model: FakeGateway())
            with self.assertRaises(ValueError):
                manager.start(mode="create", instruction="x", workspace=str(project))


if __name__ == "__main__":
    unittest.main()
