import tempfile
import unittest
from pathlib import Path

from agent.engine.workspace import Workspace, WorkspaceError


class WorkspaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.target = base / "project"
        (self.target / "pkg").mkdir(parents=True)
        (self.target / "pkg" / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")
        (self.target / "venv").mkdir()
        (self.target / "venv" / "junk.py").write_text("x = 1\n", encoding="utf-8")
        self.ws = Workspace.create(self.target, base / "staging")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_copy_skips_ignored_folders(self) -> None:
        self.assertEqual(self.ws.files(), ["pkg/mod.py"])

    def test_paths_cannot_escape(self) -> None:
        with self.assertRaises(WorkspaceError):
            self.ws.resolve("../outside.txt")
        with self.assertRaises(WorkspaceError):
            self.ws.resolve("venv/junk.py")

    def test_read_file_numbers_lines(self) -> None:
        self.assertIn("   2|     return 1", self.ws.read_file("pkg/mod.py"))

    def test_edit_and_diff_and_apply_leave_original_until_approved(self) -> None:
        self.ws.replace_lines("pkg/mod.py", 2, 2, "    return 2")
        self.ws.write_file("new.txt", "hello")
        changes = {c["path"]: c for c in self.ws.changes()}
        self.assertEqual(changes["pkg/mod.py"]["status"], "modified")
        self.assertIn("+    return 2", changes["pkg/mod.py"]["diff"])
        self.assertEqual(changes["new.txt"]["status"], "added")
        self.assertIn("return 1", (self.target / "pkg" / "mod.py").read_text(encoding="utf-8"))

        result = self.ws.apply(["pkg/mod.py"], Path(self.tmp.name) / "backups")
        self.assertEqual(result["applied"], ["pkg/mod.py"])
        self.assertIn("return 2", (self.target / "pkg" / "mod.py").read_text(encoding="utf-8"))
        self.assertFalse((self.target / "new.txt").exists())
        self.assertTrue((Path(self.tmp.name) / "backups" / "pkg" / "mod.py").is_file())

    def test_apply_never_overwrites_files_changed_after_the_copy(self) -> None:
        self.ws.replace_lines("pkg/mod.py", 2, 2, "    return 2")
        (self.target / "pkg" / "mod.py").write_text("def f():\n    return 'edited by user'\n", encoding="utf-8")
        result = self.ws.apply(None, Path(self.tmp.name) / "backups")
        self.assertEqual(result["conflicts"], ["pkg/mod.py"])
        self.assertIn("edited by user", (self.target / "pkg" / "mod.py").read_text(encoding="utf-8"))

    def test_commands_are_allowlisted(self) -> None:
        with self.assertRaises(WorkspaceError):
            self.ws.run("rm -rf /")
        with self.assertRaises(WorkspaceError):
            self.ws.run("python -c print(1)")
        with self.assertRaises(WorkspaceError):
            self.ws.run("python -m pip install requests")
        with self.assertRaises(WorkspaceError):
            self.ws.run("npm install left-pad")
        with self.assertRaises(WorkspaceError):
            self.ws.run("python a.py && python b.py")

    def test_run_python_script(self) -> None:
        self.ws.write_file("hello.py", "print('hi')")
        result = self.ws.run("python hello.py", timeout=60)
        self.assertTrue(result.ok, result.output)
        self.assertIn("hi", result.output)

    def test_search(self) -> None:
        self.assertIn("pkg/mod.py:1:", self.ws.search("def f"))


if __name__ == "__main__":
    unittest.main()
