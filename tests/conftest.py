import pytest

from perflab.bench.stack import Stack, VersionSpec
from perflab.config import SCENARIOS


@pytest.fixture(scope="session")
def all_versions_stack():
    """Baseline plus one service per regression scenario, all on one mock LLM."""
    versions = [VersionSpec.from_regressions("baseline")]
    versions += [VersionSpec.from_regressions(name, name) for name in SCENARIOS]
    with Stack(versions) as stack:
        yield stack
