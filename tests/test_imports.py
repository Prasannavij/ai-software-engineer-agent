import tempfile
import unittest
from pathlib import Path

from agent.engine.builder import build_project, file_problems
from agent.engine.imports import import_problems, project_import_problems
from agent.engine.workspace import Workspace
from tests.fakes import FakeGateway

# What the small model actually wrote for tasks.py in a live run.
SELF_IMPORTING = "import json\nfrom tasks import Task, save_tasks_to_json\n\n\ndef add_task(tasks, text):\n    tasks.append(Task(text))\n"
GOOD_TASKS = (
    "import json\n\n\nclass Task:\n    def __init__(self, text):\n        self.text = text\n\n\n"
    "def save_tasks_to_json(tasks, path):\n    json.dump([t.text for t in tasks], open(path, 'w'))\n"
)


def workspace(tmp: str, files: dict[str, str]) -> Workspace:
    target = Path(tmp) / "proj"
    target.mkdir()
    for name, text in files.items():
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        (target / name).write_text(text, encoding="utf-8")
    return Workspace.create(target, Path(tmp) / "staging")


class ImportCheckTests(unittest.TestCase):
    def test_self_import(self) -> None:
        problems = import_problems("tasks.py", SELF_IMPORTING, {"tasks": SELF_IMPORTING})
        self.assertTrue(any("imports from itself" in p for p in problems), problems)

    def test_name_missing_in_other_module(self) -> None:
        problems = import_problems("app.py", "from tasks import Task, load_tasks\n", {"tasks": GOOD_TASKS})
        self.assertEqual(len(problems), 1)
        self.assertIn("load_tasks", problems[0])
        self.assertIn("save_tasks_to_json", problems[0])  # it says what does exist

    def test_whole_project_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = workspace(tmp, {"tasks.py": SELF_IMPORTING, "app.py": "from tasks import add_task\n"})
            problems = project_import_problems(ws)
            self.assertTrue(any("itself" in p for p in problems))


class BuilderFitTests(unittest.TestCase):
    def test_flags_missing_purpose_names_and_redefinitions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = workspace(tmp, {"tasks.py": GOOD_TASKS})
            store = "def add_task(tasks, text):\n    tasks.append(text)\n"
            problems = file_problems(ws, "store.py", store, "Defines the Store class and save_store.", [])
            self.assertTrue(any("does not define" in p for p in problems), problems)
            app = "from tasks import Task\n\n\nclass Task:\n    pass\n"
            problems = file_problems(ws, "app.py", app, "The command-line entry point.", ["tasks.py"])
            self.assertTrue(any("also defines" in p for p in problems), problems)

    def test_builder_rewrites_a_file_that_does_not_fit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = workspace(tmp, {})
            gateway = FakeGateway(code=[SELF_IMPORTING, GOOD_TASKS])
            plan = [{"path": "tasks.py", "purpose": "Defines the Task class and the save_tasks_to_json function."}]
            results = build_project(ws, gateway, instruction="todo", plan=plan, emit=lambda *a, **k: None)
            self.assertTrue(results[0]["finished"])
            self.assertIn("class Task", ws.read_text("tasks.py"))


if __name__ == "__main__":
    unittest.main()
