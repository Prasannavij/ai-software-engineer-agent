import json
import re

from agent.agents.file_editor import write_file
from agent.llm_client import MODEL_NAME
from agent.llm_gateway import LLMGateway


class ProjectCodeGenerationError(ValueError):
    """Raised when the model does not return the required project file map."""


class CodingAgent:

    def __init__(self):
        self.model = MODEL_NAME
        self.gateway = LLMGateway(self.model, timeout=300)
        self.project_client = self.gateway.client()

    def generate_solution(
        self,
        task: str,
        existing_code: str,
        research_findings: str,
    ) -> str:

        system_prompt = """
You are an autonomous senior Python software engineer.

Your task is to modify existing source code according to the user's request.

Rules:
1. Understand the requested change.
2. Preserve existing functionality.
3. Do not invent project APIs or dependencies.
4. Return the COMPLETE updated source file.
5. Do not include Markdown code fences.
6. Return only valid Python source code.
"""

        user_prompt = f"""
USER TASK:
{task}

EXISTING SOURCE CODE:
{existing_code}

RESEARCH FINDINGS:
{research_findings}

Generate the complete updated Python source file.
"""

        response = self.gateway.chat(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        )
        content = response["message"]["content"]

        if "```" in content:
            match = re.search(r"```(?:python)?\s*(.*?)```", content, re.DOTALL | re.IGNORECASE)
            if match:
                content = match.group(1).strip()
            else:
                content = content.replace("```python", "").replace("```", "").strip()
        return content.strip()

    def generate_project_files(
        self,
        task: str,
        project_spec: dict,
        implementation_plan: list[str],
        research_findings: str,
        *,
        existing_files: dict[str, str] | None = None,
        review_feedback: dict | None = None,
    ) -> dict[str, str]:
        required_files = project_spec.get("required_files", [])
        acceptance_criteria = project_spec.get("acceptance_criteria", [])
        system_prompt = """
You are a senior software engineer implementing a complete software project.
Return a JSON object with exactly one top-level key, "files". Its value must be
an object mapping relative file paths to complete text file contents.

Rules:
- Implement the user's request, every acceptance criterion, and every required file.
- Return complete code and documentation, not suggestions, summaries, or pseudocode.
- Include all required files, even when updating existing generated content.
- Keep files consistent with each other and use only declared or standard dependencies.
- Do not use absolute paths or Markdown fences around file contents.
- Tests must be runnable without opening a GUI or requiring a physical display.
- For Tkinter projects, put business logic in the specified logic module and keep
  the graphical interface in the specified UI module.
"""
        user_prompt = json.dumps(
            {
                "task": task,
                "project_spec": project_spec,
                "implementation_plan": implementation_plan,
                "research_findings": research_findings,
                "existing_files": existing_files or {},
                "review_feedback": review_feedback or {},
                "required_output": {
                    "files": required_files,
                    "acceptance_criteria": acceptance_criteria,
                },
            },
            ensure_ascii=False,
            indent=2,
        )
        file_properties = {path: {"type": "string"} for path in required_files}
        output_schema = {
            "type": "object",
            "properties": {
                "files": {
                    "type": "object",
                    "properties": file_properties,
                    "required": required_files,
                    "additionalProperties": {"type": "string"},
                }
            },
            "required": ["files"],
            "additionalProperties": False,
        }
        response = self.gateway.chat(
            format=output_schema,
            options={"num_ctx": 8192, "num_predict": 4096},
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        )
        content = response.message.content
        try:
            result = json.loads(content)
        except json.JSONDecodeError as error:
            raise ProjectCodeGenerationError(
                "Coding agent returned invalid project JSON."
            ) from error
        files = result.get("files") if isinstance(result, dict) else None
        if (
            not isinstance(files, dict)
            or not files
            or any(
                not isinstance(path, str)
                or not isinstance(source, str)
                or not source.strip()
                for path, source in files.items()
            )
        ):
            raise ProjectCodeGenerationError(
                "Coding agent must return a non-empty path-to-source files object."
            )
        return files

    def apply_solution(
        self,
        filename: str,
        updated_code: str,
        project_root: str | None = None,
    ) -> str:
        return write_file(filename, updated_code, project_root=project_root)