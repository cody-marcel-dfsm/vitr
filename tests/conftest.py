import sys
from pathlib import Path

# The candidate's own code comes first, ahead of any installed copy of Vitr, so a test run
# in a copy of a commit imports that commit's code.
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).parent))

import pytest  # noqa: E402

import fakegit  # noqa: E402


@pytest.fixture(autouse=True, scope="session")
def _git_in_process():
    """Every test project's commits live in process; no test creates a Git repository."""
    with fakegit.install():
        yield
