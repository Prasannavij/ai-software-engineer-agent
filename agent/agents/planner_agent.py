import json

from agent.llm_client import MODEL_NAME
from agent.llm_gateway import LLMGateway


class PlannerAgent:
    def __init__(self) -> None:
        self.model = MODEL_NAME
        self.gateway = LLMGateway(self.model)

    def create_plan(self, task: str) -> list[str]:
        if not task.strip():
            raise ValueError("Task cannot be empty.")

        system_prompt = """You are a senior software engineering planning agent.
Your responsibility is to break a software engineering task into clear, logical and actionable steps.
Rules:
- Understand the task before creating the plan.
- Arrange steps in the correct execution order.
- Keep each step specific and actionable.
- Do not execute code or modify files.
- Do not invent project details.
- Return only valid JSON.
Required JSON structure:
{
    "plan": [
        "Step 1",
        "Step 2",
        "Step 3"
    ]
}"""
        try:
            response = self.gateway.chat(
                format="json",
                messages=[
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": f"Create an implementation plan for: {task}",
                    },
                ],
            )
            content = response.message.content
        except Exception:
            return self._fallback_plan(task)

        try:
            result = json.loads(content)
        except json.JSONDecodeError as error:
            raise ValueError("Planner returned invalid JSON.") from error

        if not isinstance(result, dict):
            raise ValueError("Planner response must be a JSON object.")

        plan = result.get("plan")
        if (
            not isinstance(plan, list)
            or not plan
            or any(not isinstance(step, str) or not step.strip() for step in plan)
        ):
            raise ValueError("Planner response must contain a non-empty list of steps.")

        return [step.strip() for step in plan]

    def create_project_plan(
        self,
        task: str,
        required_files: list[str],
        acceptance_criteria: list[str],
    ) -> list[str]:
        planning_request = (
            f"{task.strip()}\n\n"
            "Mandatory acceptance criteria:\n"
            + "\n".join(f"- {criterion}" for criterion in acceptance_criteria)
            + "\n\nRequired files (include an implementation step for every path):\n"
            + "\n".join(f"- {path}" for path in required_files)
        )
        plan = self.create_plan(planning_request)
        planned = "\n".join(plan).casefold()
        for path in required_files:
            if path.casefold() not in planned:
                plan.append(
                    f"Implement the required file {path} and verify it against the acceptance criteria."
                )
        return plan

    def _fallback_plan(self, task: str) -> list[str]:
        task_lower = (task or "").lower()
        if "calculator" in task_lower:
            return [
                "Analyze the calculator requirements and API surface.",
                "Create arithmetic modules and a CLI entry point.",
                "Add unit tests covering arithmetic operations and error handling.",
                "Run the test suite and confirm the project passes.",
            ]
        if "opencv" in task_lower or "vision" in task_lower:
            return [
                "Define the webcam-based computer vision workflow.",
                "Create image processing and detection modules.",
                "Add documentation, dependencies, and a test harness.",
                "Run validation and summarize setup instructions.",
            ]
        return [
            "Inspect the project goal and required files.",
            "Generate the project scaffold and implementation files.",
            "Add tests and documentation for the new project.",
            "Validate the generated project and report the results.",
        ]


if __name__ == "__main__":
    planner = PlannerAgent()
    task = input("Enter a software engineering task: ").strip()
    try:
        plan = planner.create_plan(task)
        print("\nImplementation Plan:\n")
        for index, step in enumerate(plan, start=1):
            print(f"{index}. {step}")
    except Exception as exc:
        print(f"Planner error: {exc}")
