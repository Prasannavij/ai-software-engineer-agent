import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ALLOWED_FILE_TYPES = {
    ".py",
    ".txt",
    ".md",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".sql",
    ".ini",
    ".cfg",
    ".csv",
}


class WorkspaceFileEditor:
    def __init__(self, workspace_root: str | Path):
        self.workspace_root = Path(workspace_root).resolve()
        self.workspace_root.mkdir(parents=True, exist_ok=True)

    def resolve_path(self, relative_path: str | Path) -> Path:
        target = (self.workspace_root / str(relative_path)).resolve()
        if not target.is_relative_to(self.workspace_root):
            raise PermissionError("Access outside project directory is not allowed.")
        return target

    def ensure_parent(self, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)

    def backup_file(self, target: Path) -> Path | None:
        if not target.exists():
            return None

        backup = target.with_suffix(target.suffix + ".bak")
        counter = 1
        while backup.exists():
            backup = target.with_name(f"{target.stem}.bak{counter}{target.suffix}")
            counter += 1

        shutil.copy2(target, backup)
        return backup

    def write_file(
        self,
        filename: str | Path,
        content: str,
        *,
        overwrite: bool = True,
        create_backup: bool = True,
    ) -> str:
        target = self.resolve_path(filename)
        if target.suffix.lower() not in ALLOWED_FILE_TYPES:
            raise ValueError("Unsupported file type.")

        self.ensure_parent(target)

        if target.exists() and not overwrite:
            raise FileExistsError(f"Refusing to overwrite existing file: {target}")

        backup_path = None
        if target.exists() and create_backup:
            backup_path = self.backup_file(target)

        temp_path = target.with_suffix(target.suffix + ".tmp")
        temp_path.write_text(content, encoding="utf-8")
        temp_path.replace(target)

        return (
            f"Successfully saved: {target.relative_to(self.workspace_root)}"
            if backup_path is None
            else f"Successfully saved: {target.relative_to(self.workspace_root)} (backup: {backup_path.name})"
        )

    def create_directory(self, relative_path: str | Path) -> Path:
        directory = self.resolve_path(relative_path)
        directory.mkdir(parents=True, exist_ok=True)
        return directory


def write_file(
    filename: str,
    content: str,
    project_root: str | Path | None = None,
    *,
    overwrite: bool = True,
    create_backup: bool = True,
) -> str:
    """Create or update a project file safely."""

    root = Path(project_root).resolve() if project_root is not None else PROJECT_ROOT.resolve()
    editor = WorkspaceFileEditor(root)
    return editor.write_file(filename, content, overwrite=overwrite, create_backup=create_backup)