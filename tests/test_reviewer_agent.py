"""Live-model evaluation of the reviewer. Skipped unless SAE_LIVE_LLM=1."""

import os
import unittest

from agent.agents.reviewer_agent import ReviewerAgent

EXISTING = """
from pathlib import Path

def load_documents(sources):
    if isinstance(sources, (str, Path)):
        paths = [Path(sources)]
    else:
        paths = [Path(source) for source in sources]
    return paths
"""

PROPOSAL = """
from pathlib import Path

def load_documents(sources):
    paths = [Path(source) for source in sources]
    return paths
"""


@unittest.skipUnless(os.environ.get("SAE_LIVE_LLM") == "1", "set SAE_LIVE_LLM=1 to run live-model evals")
class ReviewerLiveEval(unittest.TestCase):
    def test_reviewer_detects_incorrect_path_handling(self) -> None:
        review = ReviewerAgent().review_solution(
            task="Preserve support for single string and Path inputs.",
            existing_code=EXISTING,
            research_findings="The function accepts a single string or Path.",
            proposed_solution=PROPOSAL,
        ).lower()
        self.assertTrue(any(word in review for word in ["string", "path", "single", "iterable"]))


if __name__ == "__main__":
    unittest.main()
