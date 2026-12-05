import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import server.app as api
from agent.engine.runs import RunManager
from tests.fakes import FakeGateway
from tests.test_engine import make_project


class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.project = make_project(Path(self.tmp.name))
        self.gateway = FakeGateway(
            actions=[
                {"thought": "look", "tool": "read_file", "path": "calc.py"},
                {"thought": "fix", "tool": "edit_file", "path": "calc.py", "start_line": 2, "end_line": 2,
                 "instruction": "sum"},
                {"thought": "done", "tool": "finish", "summary": "fixed"},
            ],
            code=["def add(a, b):\n    return a + b\n"],
        )
        api.app.state.manager = RunManager(Path(self.tmp.name) / "data", gateway_factory=lambda model: self.gateway)
        self.client = TestClient(api.app)

    def tearDown(self) -> None:
        api.app.state.manager = None
        self.tmp.cleanup()

    def wait(self, run_id: str, statuses: set[str]) -> dict:
        for _ in range(400):
            run = self.client.get(f"/api/runs/{run_id}").json()
            if run["status"] in statuses:
                return run
            time.sleep(0.05)
        self.fail(f"run stuck: {run['status']}")

    def test_full_run_through_the_api(self) -> None:
        response = self.client.post(
            "/api/runs", json={"mode": "run", "instruction": "make tests pass", "workspace": str(self.project)}
        )
        self.assertEqual(response.status_code, 201, response.text)
        run_id = response.json()["id"]
        self.wait(run_id, {"waiting_approval"})

        changes = self.client.get(f"/api/runs/{run_id}/changes").json()
        self.assertEqual(changes[0]["path"], "calc.py")
        self.assertIn("+    return a + b", changes[0]["diff"])

        with self.client.stream("GET", f"/api/runs/{run_id}/events?after=0") as stream:
            first = next(stream.iter_lines())
            self.assertTrue(first.startswith("id: 0"))

        self.assertEqual(
            self.client.post(f"/api/runs/{run_id}/decision", json={"approved": True}).status_code, 200
        )
        run = self.wait(run_id, {"completed", "failed", "completed_with_failures"})
        self.assertEqual(run["status"], "completed")
        self.assertIn("return a + b", (self.project / "calc.py").read_text(encoding="utf-8"))

    def test_rejects_cross_origin_posts(self) -> None:
        response = self.client.post(
            "/api/runs",
            json={"mode": "run", "instruction": "x", "workspace": str(self.project)},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(response.status_code, 403)

    def test_bad_requests(self) -> None:
        self.assertEqual(
            self.client.post("/api/runs", json={"mode": "nope", "instruction": "x", "workspace": "."}).status_code, 422
        )
        missing = self.client.post(
            "/api/runs", json={"mode": "modify", "instruction": "x", "workspace": str(Path(self.tmp.name) / "missing")}
        )
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(self.client.get("/api/runs/nope").status_code, 404)

    def test_fs_list(self) -> None:
        listing = self.client.get("/api/fs/list", params={"path": str(self.project)}).json()
        self.assertIn("calc.py", [entry["name"] for entry in listing["entries"]])


if __name__ == "__main__":
    unittest.main()
