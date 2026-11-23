from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from agent.agents.file_editor import ALLOWED_FILE_TYPES, WorkspaceFileEditor


@dataclass
class ProjectSpec:
    name: str
    language: str = "python"
    description: str = ""
    features: list[str] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)
    acceptance_criteria: list[str] = field(default_factory=list)
    required_files: list[str] = field(default_factory=list)
    gui_framework: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class RequestAnalyzer:
    def analyze(self, request: str) -> ProjectSpec:
        task = (request or "").strip()
        if not task:
            raise ValueError("Project request cannot be empty.")

        lowered = task.lower()
        project_name = self._extract_name(task) or self._infer_name(lowered)
        language = "python" if "python" in lowered or "py" in lowered or "opencv" in lowered else "python"

        if "tkinter" in lowered:
            spec = self._tkinter_project(project_name, task)
        elif "opencv" in lowered or "computer vision" in lowered:
            spec = self._cv_project(project_name, task)
        elif "calculator" in lowered:
            spec = self._calculator_project(project_name, task)
        else:
            spec = self._generic_project(project_name, task)

        spec.acceptance_criteria = list(
            dict.fromkeys(
                [
                    *spec.acceptance_criteria,
                    *self._extract_acceptance_criteria(task),
                ]
            )
        )
        if not spec.required_files:
            spec.required_files = sorted(spec.files)
        return spec

    @classmethod
    def _tkinter_project(cls, project_name: str, request: str) -> ProjectSpec:
        domain = cls._infer_domain(project_name, request)
        required_files = [
            "main.py",
            f"{domain}_ui.py",
            f"{domain}_logic.py",
            f"tests/test_{domain}_logic.py",
            "README.md",
            "requirements.txt",
        ]
        criteria = [
            "Use Tkinter to provide a desktop graphical user interface.",
            "Initialize a Tk window, create interactive widgets, and run the main event loop.",
            "Connect interactive buttons to working callbacks.",
            "Separate interface and application logic into distinct modules.",
            "Keep the primary user interaction in the GUI, not terminal print output.",
        ]
        lowered = request.lower()
        if "dark" in lowered:
            criteria.append("Apply a visibly dark interface theme.")
        if "keyboard" in lowered or "key binding" in lowered:
            criteria.append("Support the requested keyboard shortcuts using GUI key bindings.")
        return ProjectSpec(
            name=project_name,
            language="python",
            description=request,
            features=cls._extract_feature_list(request),
            dependencies=[],
            files={},
            acceptance_criteria=criteria,
            required_files=required_files,
            gui_framework="tkinter",
        )

    @staticmethod
    def _infer_domain(project_name: str, request: str) -> str:
        ignored = {
            "a", "an", "the", "simple", "basic", "modern", "dark", "themed", "desktop",
            "gui", "graphical", "user", "interface", "app", "application",
            "project", "python", "tkinter", "create", "build", "make", "using",
        }
        name_parts = [
            part for part in re.split(r"[^a-z0-9]+", project_name.lower())
            if part and part not in ignored
        ]
        if name_parts:
            return "_".join(name_parts)

        description = re.split(
            r"\b(?:using|with|including|include|that|for)\b",
            request.lower(),
            maxsplit=1,
        )[0]
        request_parts = [
            part for part in re.findall(r"[a-z0-9]+", description)
            if part not in ignored
        ]
        return "_".join(request_parts[-2:]) or "application"

    @staticmethod
    def _extract_feature_list(request: str) -> list[str]:
        match = re.search(
            r"\b(?:with|including|include|features?:|support for)\s+(.+)",
            request,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not match:
            return []
        feature_text = re.split(r"[.\n]", match.group(1), maxsplit=1)[0]
        return [
            feature.strip(" \t,;:")
            for feature in re.split(r",|\band\b", feature_text, flags=re.IGNORECASE)
            if feature.strip(" \t,;:")
        ]

    @classmethod
    def _extract_acceptance_criteria(cls, request: str) -> list[str]:
        criteria = [
            line.strip(" \t-•")
            for line in re.split(r"[\r\n;]+", request)
            if line.strip(" \t-•")
        ]
        criteria.extend(
            f"Support {feature}."
            for feature in cls._extract_feature_list(request)
        )
        unique: dict[str, str] = {}
        for criterion in criteria:
            unique.setdefault(criterion.casefold(), criterion)
        return list(unique.values())

    @staticmethod
    def _extract_name(request: str) -> str | None:
        patterns = [
            r"(?:create|make|build|generate)\s+(?:a|an|the)?\s*([A-Za-z0-9_-]+)\s+(?:project|app|application)",
            r"(?:for|named|called)\s+([A-Za-z0-9_-]+)\s*$",
        ]
        for pattern in patterns:
            match = re.search(pattern, request, flags=re.IGNORECASE)
            if match:
                return match.group(1).strip().lower().replace(" ", "_")
        return None

    @staticmethod
    def _infer_name(lowered: str) -> str:
        for keyword in ("calculator", "opencv", "vision", "scanner", "webapp", "api"):
            if keyword in lowered:
                return f"simple_{keyword}_project"
        return "simple_python_project"

    def _calculator_project(self, project_name: str, request: str) -> ProjectSpec:
        name = project_name if project_name else "simple_calculator_project"
        files = {
            "README.md": self._readme("A small calculator project using Python standard library. It includes arithmetic helpers and unit tests.", name),
            "requirements.txt": "# No third-party dependencies are required.\n",
            "main.py": "from calculator import add, divide, multiply, subtract\n\n\nif __name__ == '__main__':\n    print(f'add: {add(3, 4)}')\n    print(f'subtract: {subtract(9, 4)}')\n    print(f'multiply: {multiply(2, 6)}')\n    print(f'divide: {divide(10, 2)}')\n",
            "calculator.py": "def add(a, b):\n    return a + b\n\n\ndef subtract(a, b):\n    return a - b\n\n\ndef multiply(a, b):\n    return a * b\n\n\ndef divide(a, b):\n    if b == 0:\n        raise ValueError('Cannot divide by zero')\n    return a / b\n",
            "tests/test_calculator.py": "import unittest\n\nfrom calculator import add, divide, multiply, subtract\n\n\nclass CalculatorTests(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n    def test_subtract(self):\n        self.assertEqual(subtract(9, 4), 5)\n\n    def test_multiply(self):\n        self.assertEqual(multiply(3, 4), 12)\n\n    def test_divide(self):\n        self.assertEqual(divide(10, 2), 5)\n\n    def test_divide_by_zero(self):\n        with self.assertRaises(ValueError):\n            divide(10, 0)\n\n\nif __name__ == '__main__':\n    unittest.main()\n",
        }
        return ProjectSpec(
            name=name,
            language="python",
            description="A Python calculator project with arithmetic helpers and tests.",
            features=["basic arithmetic", "unit tests", "CLI demo"],
            dependencies=[],
            files=files,
        )

    def _cv_project(self, project_name: str, request: str) -> ProjectSpec:
        name = project_name if project_name else "simple_cv_project"
        files = {
            "README.md": self._readme(
                "A small OpenCV computer vision project that captures webcam frames and runs a simple object detection loop.",
                name,
            ),
            "requirements.txt": "opencv-python\nnumpy\n",
            "main.py": "import cv2\n\nfrom detector import detect_objects\n\n\ndef main():\n    capture = cv2.VideoCapture(0)\n    if not capture.isOpened():\n        raise RuntimeError('Could not open webcam')\n\n    while True:\n        ok, frame = capture.read()\n        if not ok:\n            break\n\n        processed = detect_objects(frame)\n        cv2.imshow('Webcam Object Detection', processed)\n        if cv2.waitKey(1) & 0xFF == ord('q'):\n            break\n\n    capture.release()\n    cv2.destroyAllWindows()\n\n\nif __name__ == '__main__':\n    main()\n",
            "detector.py": "import cv2\n\n\ndef detect_objects(frame):\n    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)\n    _, threshold = cv2.threshold(gray, 127, 255, cv2.THRESH_BINARY)\n    return cv2.cvtColor(threshold, cv2.COLOR_GRAY2BGR)\n",
            "tests/test_detector.py": "import unittest\n\nimport numpy\nimport cv2\n\nfrom detector import detect_objects\n\n\nclass DetectorTests(unittest.TestCase):\n    def test_detect_objects_returns_image(self):\n        frame = 255 * numpy.ones((10, 10, 3), dtype='uint8')\n        output = detect_objects(frame)\n        self.assertIsInstance(output, type(frame))\n        self.assertEqual(output.shape, frame.shape)\n\n\nif __name__ == '__main__':\n    unittest.main()\n",
        }
        return ProjectSpec(
            name=name,
            language="python",
            description="A simple OpenCV-based computer-vision project with webcam detection support.",
            features=["webcam input", "object detection", "unit tests"],
            dependencies=["opencv-python", "numpy"],
            files=files,
        )

    def _generic_project(self, project_name: str, request: str) -> ProjectSpec:
        name = project_name if project_name else "simple_python_project"
        files = {
            "README.md": self._readme(f"A generated Python project for: {request}", name),
            "requirements.txt": "# No third-party dependencies are required.\n",
            "main.py": "def main():\n    print('Project created successfully.')\n\n\nif __name__ == '__main__':\n    main()\n",
            "tests/test_main.py": "import unittest\n\n\nclass MainProjectTests(unittest.TestCase):\n    def test_placeholder(self):\n        self.assertTrue(True)\n\n\nif __name__ == '__main__':\n    unittest.main()\n",
        }
        return ProjectSpec(
            name=name,
            language="python",
            description=request,
            features=["generated project scaffold"],
            dependencies=[],
            files=files,
        )

    @staticmethod
    def _readme(description: str, project_name: str) -> str:
        return (
            f"# {project_name}\n\n"
            f"{description}\n\n"
            "## Setup\n\n"
            "```bash\n"
            "python -m venv .venv\n"
            "source .venv/bin/activate\n"
            "pip install -r requirements.txt\n"
            "python main.py\n"
            "```\n\n"
            "## Notes\n\n"
            "This project was generated by the AI Software Engineer Agent.\n"
        )


def validate_generated_project(
    task: str,
    project_spec: ProjectSpec | dict[str, Any],
    files: dict[str, str],
) -> dict[str, Any]:
    spec = (
        project_spec
        if isinstance(project_spec, ProjectSpec)
        else ProjectSpec(**project_spec)
    )
    required_files = spec.required_files or sorted(spec.files)
    missing_files = [
        path for path in required_files
        if path not in files or not isinstance(files.get(path), str) or not files[path].strip()
    ]
    findings = [f"Required file is missing or empty: {path}" for path in missing_files]
    trees: dict[str, ast.Module] = {}
    for path, content in files.items():
        if (
            not isinstance(path, str)
            or Path(path).is_absolute()
            or ".." in Path(path).parts
            or Path(path).suffix.lower() not in ALLOWED_FILE_TYPES
        ):
            findings.append(f"Generated file path is unsafe or unsupported: {path}")
            continue
        if not path.lower().endswith(".py") or not isinstance(content, str):
            continue
        try:
            trees[path] = ast.parse(content, filename=path)
        except SyntaxError as error:
            findings.append(f"{path} has a syntax error on line {error.lineno}: {error.msg}")

    if spec.gui_framework.lower() == "tkinter":
        source_paths = [
            path for path in files
            if path.lower().endswith(".py") and not path.lower().startswith("tests/")
        ]
        python_source = "\n".join(files[path] for path in source_paths if isinstance(files[path], str))
        nodes = [
            node
            for path, tree in trees.items()
            if path in source_paths
            for node in ast.walk(tree)
        ]
        imports_tkinter = any(
            (isinstance(node, ast.Import) and any(alias.name == "tkinter" for alias in node.names))
            or (isinstance(node, ast.ImportFrom) and (node.module or "").startswith("tkinter"))
            for node in nodes
        )
        calls = [
            node for node in nodes
            if isinstance(node, ast.Call)
        ]
        call_names = [
            node.func.id if isinstance(node.func, ast.Name) else
            node.func.attr if isinstance(node.func, ast.Attribute) else ""
            for node in calls
        ]
        if not imports_tkinter:
            findings.append("Tkinter GUI requirement is missing: no tkinter import was found.")
        if "Tk" not in call_names:
            findings.append("Tkinter GUI requirement is missing: no Tk window is initialized.")
        if not any(name in {"Button", "Label", "Entry", "Frame", "Text"} for name in call_names):
            findings.append("Tkinter GUI requirement is missing: no GUI widgets were created.")
        button_calls = [
            node for node in calls
            if (
                isinstance(node.func, ast.Attribute) and node.func.attr == "Button"
            ) or (
                isinstance(node.func, ast.Name) and node.func.id == "Button"
            )
        ]
        if not button_calls:
            findings.append("Tkinter GUI requirement is missing: no button was created.")
        if not any(
            keyword.arg == "command"
            and not (isinstance(keyword.value, ast.Constant) and keyword.value.value is None)
            for call in button_calls
            for keyword in call.keywords
        ):
            findings.append("Tkinter GUI requirement is missing: buttons are not connected to callbacks.")
        if "mainloop" not in call_names:
            findings.append("Tkinter GUI requirement is missing: the application event loop is not started.")

        primary_gui_paths = [
            path for path in source_paths
            if path.lower() == "main.py" or path.lower().endswith("_ui.py")
        ]
        if any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "print"
            for path in primary_gui_paths
            if path in trees
            for node in ast.walk(trees[path])
        ):
            findings.append("The primary GUI interface must not rely on terminal print statements.")

        lowered_task = task.lower()
        if "dark" in lowered_task and not re.search(
            r"#[0-3][0-9a-f]{5}\b|\b(?:black|gray[0-5]?\d?|grey[0-5]?\d?)\b",
            python_source,
            flags=re.IGNORECASE,
        ):
            findings.append("The requested dark theme is not evident in the GUI source.")
        if any(word in lowered_task for word in ("keyboard", "shortcut", "key binding")):
            if not any(name in {"bind", "bind_all"} for name in call_names):
                findings.append("The requested keyboard support has no Tkinter key binding.")

    return {
        "passed": not findings,
        "missing_files": missing_files,
        "missing_requirements": findings,
        "findings": findings,
        "acceptance_criteria": spec.acceptance_criteria,
        "required_files": required_files,
    }


class ProjectGenerator:
    def __init__(self, workspace_root: str | Path | None = None):
        self.workspace_root = Path(workspace_root).resolve() if workspace_root else Path.cwd().resolve()

    def generate(self, request: str, project_name: str | None = None, *, overwrite: bool = False) -> dict[str, Any]:
        spec = RequestAnalyzer().analyze(request)
        if project_name:
            spec.name = project_name.strip()
        result = self.write_files(spec.name, spec.files, overwrite=overwrite)
        return {**result, "spec": spec.to_dict()}

    def write_files(
        self,
        project_name: str,
        files: dict[str, str],
        *,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        if not project_name.strip():
            raise ValueError("Project name cannot be empty.")
        if not files:
            raise ValueError("No generated files were provided.")

        self.workspace_root.mkdir(parents=True, exist_ok=True)
        project_root = (self.workspace_root / project_name).resolve()
        if not project_root.is_relative_to(self.workspace_root):
            raise PermissionError("Project path is outside the configured workspace.")

        editor = WorkspaceFileEditor(project_root)
        prepared: list[tuple[str, Path, str]] = []
        seen: set[Path] = set()
        for relative_path, content in files.items():
            if not isinstance(relative_path, str) or Path(relative_path).is_absolute():
                raise ValueError(f"Unsupported absolute path: {relative_path}")
            full_target = editor.resolve_path(relative_path)
            if full_target in seen:
                raise ValueError(f"Duplicate generated file path: {relative_path}")
            seen.add(full_target)
            if full_target.suffix.lower() not in ALLOWED_FILE_TYPES:
                raise ValueError(f"Unsupported generated file type: {relative_path}")
            if not isinstance(content, str):
                raise TypeError(f"Generated file content must be text: {relative_path}")
            if full_target.exists() and not overwrite:
                raise FileExistsError(f"Refusing to overwrite existing file: {relative_path}")
            prepared.append((relative_path, full_target, content))

        backups: dict[Path, Path | None] = {}
        backup_paths: dict[str, str | None] = {}
        written: list[Path] = []
        try:
            for relative_path, target, content in prepared:
                backup = editor.backup_file(target) if target.exists() and overwrite else None
                backups[target] = backup
                backup_paths[relative_path] = str(backup) if backup else None
                written.append(target)
                editor.write_file(
                    relative_path,
                    content,
                    overwrite=overwrite,
                    create_backup=False,
                )
        except Exception:
            for target in reversed(written):
                backup = backups[target]
                if backup is not None:
                    shutil.copy2(backup, target)
                else:
                    target.unlink(missing_ok=True)
            raise

        return {
            "status": "generated",
            "workspace_root": str(self.workspace_root),
            "project_root": str(project_root),
            "files": [relative_path for relative_path, _, _ in prepared],
            "backups": backup_paths,
        }

    def run_tests(self, project_root: str | Path) -> dict[str, Any]:
        root = Path(project_root).resolve()
        try:
            result = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=120,
                shell=False,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            return {
                "exit_code": None,
                "stdout": error.stdout or "",
                "stderr": (error.stderr or "") + "\nTest suite timed out after 120 seconds.",
                "passed": False,
                "status": "timed_out",
            }
        return {
            "exit_code": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "passed": result.returncode == 0,
            "status": "passed" if result.returncode == 0 else "failed",
        }

    def verify_tkinter_application(self, project_root: str | Path) -> dict[str, Any]:
        root = Path(project_root).resolve()
        entry_point = root / "main.py"
        if not entry_point.is_file():
            return {
                "verified": False,
                "exit_code": None,
                "stdout": "",
                "stderr": "Tkinter launch verification requires main.py.",
                "status": "missing_entry_point",
            }

        smoke_hook = """
import tkinter

_original_mainloop = tkinter.Misc.mainloop

def _smoke_mainloop(self, n=0):
    self.update_idletasks()
    self.update()
    if not self.winfo_viewable():
        raise RuntimeError("Tkinter window did not become visible.")
    print("TKINTER_WINDOW_VERIFIED", flush=True)
    self.after(250, self.quit)
    return _original_mainloop(self, n)

tkinter.Misc.mainloop = _smoke_mainloop
"""
        try:
            with tempfile.TemporaryDirectory(prefix="sae-tk-smoke-") as hook_dir:
                Path(hook_dir, "sitecustomize.py").write_text(smoke_hook, encoding="utf-8")
                environment = os.environ.copy()
                existing_pythonpath = environment.get("PYTHONPATH", "")
                environment["PYTHONPATH"] = (
                    hook_dir + os.pathsep + existing_pythonpath
                    if existing_pythonpath
                    else hook_dir
                )
                result = subprocess.run(
                    [sys.executable, str(entry_point)],
                    cwd=str(root),
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    shell=False,
                    check=False,
                )
        except subprocess.TimeoutExpired as error:
            return {
                "verified": False,
                "exit_code": None,
                "stdout": error.stdout or "",
                "stderr": (error.stderr or "") + "\nTkinter launch smoke test timed out.",
                "status": "timed_out",
            }

        verified = (
            result.returncode == 0
            and "TKINTER_WINDOW_VERIFIED" in result.stdout
        )
        return {
            "verified": verified,
            "exit_code": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "status": "verified" if verified else "failed",
        }

    @staticmethod
    def rollback_files(
        project_root: str | Path,
        files: list[str],
        backups: dict[str, str | None],
    ) -> list[str]:
        root = Path(project_root).resolve()
        editor = WorkspaceFileEditor(root)
        restored: list[str] = []
        for relative_path in reversed(files):
            target = editor.resolve_path(relative_path)
            backup_path = backups.get(relative_path)
            if backup_path:
                backup = Path(backup_path).resolve(strict=True)
                if not backup.is_relative_to(root):
                    raise PermissionError("Backup file is outside the project directory.")
                shutil.copy2(backup, target)
            else:
                target.unlink(missing_ok=True)
            restored.append(relative_path)
        return restored


class DebugAgent:
    def __init__(self, max_attempts: int = 3):
        self.max_attempts = max_attempts

    def repair(self, project_root: str | Path, failure_output: str, *, attempt: int = 1) -> dict[str, Any]:
        root = Path(project_root).resolve()
        output = (failure_output or "").lower()
        fixes: list[str] = []
        changes: dict[str, str] = {}

        if "modulenotfounderror: no module named 'cv2'" in output or "no module named 'cv2'" in output:
            requirements = root / "requirements.txt"
            if requirements.exists():
                current = requirements.read_text(encoding="utf-8")
                if "opencv-python" not in current:
                    changes["requirements.txt"] = current.rstrip() + "\nopencv-python\n"
                    fixes.append("Added opencv-python to requirements.txt")

        if "assertionerror" in output and (root / "calculator.py").exists():
            calculator = root / "calculator.py"
            code = calculator.read_text(encoding="utf-8")
            if "return a + b" not in code and "return a - b" in code:
                changes["calculator.py"] = code.replace("return a - b", "return a + b")
                fixes.append("Corrected arithmetic logic in calculator.py")

        return {
            "attempt": attempt,
            "max_attempts": self.max_attempts,
            "status": "proposal_ready" if fixes else "no_safe_fix_found",
            "fixes": fixes,
            "changes": changes,
            "retry_allowed": attempt < self.max_attempts and bool(fixes),
        }

    @staticmethod
    def apply_repair(project_root: str | Path, changes: dict[str, str]) -> list[str]:
        editor = WorkspaceFileEditor(project_root)
        written = []
        for relative_path, content in changes.items():
            editor.write_file(relative_path, content, overwrite=True, create_backup=True)
            written.append(relative_path)
        return written


class FinalReport:
    @staticmethod
    def render(
        project_root: str | Path,
        spec: ProjectSpec,
        test_result: dict[str, Any],
        *,
        code_generated: bool = True,
        review_passed: bool = True,
        files_written: bool = True,
    ) -> str:
        root = Path(project_root).resolve()
        gui_verified = test_result.get("application_verified")
        complete = (
            code_generated
            and review_passed
            and files_written
            and test_result.get("passed") is True
            and (spec.gui_framework.lower() != "tkinter" or gui_verified is True)
        )
        lines = [
            f"Project status: {'COMPLETE' if complete else 'INCOMPLETE'}",
            f"Project location: {root}",
            f"Project type: {spec.name}",
            f"Features: {', '.join(spec.features) if spec.features else 'None'}",
            "Files:",
        ]
        lines.extend(f"  - {relative}" for relative in sorted(spec.files))
        lines.extend([
            "",
            f"Code generated: {'YES' if code_generated else 'NO'}",
            f"Review status: {'PASS' if review_passed else 'FAIL'}",
            f"Files written: {'YES' if files_written else 'NO'}",
            f"Unit tests: {'PASS' if test_result.get('passed') else 'FAIL'}",
            f"Exit code: {test_result.get('exit_code', 'unknown')}",
        ])
        if spec.gui_framework.lower() == "tkinter":
            lines.append(
                "Tkinter window launch: "
                + ("VERIFIED" if gui_verified else "NOT VERIFIED")
            )
            launch_error = test_result.get("application_stderr", "").strip()
            if launch_error:
                lines.append(f"Launch details: {launch_error}")
        if files_written:
            lines.extend([
                "",
                "Run it with:",
                f"  cd {root}",
                "  python main.py",
            ])
        return "\n".join(lines)


def generate_project(request: str, workspace_root: str | Path | None = None, *, project_name: str | None = None, overwrite: bool = False) -> dict[str, Any]:
    return ProjectGenerator(workspace_root=workspace_root).generate(request, project_name=project_name, overwrite=overwrite)


def parse_project_request(request: str) -> ProjectSpec:
    return RequestAnalyzer().analyze(request)
