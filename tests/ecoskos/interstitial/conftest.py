"""The interstitial workflow's fixtures (tests/interstitial), shared with these
tests."""

from tests.interstitial.conftest import (  # noqa: F401  (shared fixtures)
    _workstation_paths_out_of_the_way,
)
from tests.interstitial.test_loom_workflow import (  # noqa: F401  (shared fixtures)
    assignment,
    document,
    people,
    project,
    warp_engine,
)
from tests.warp.conftest import warp_release  # noqa: F401  (shared fixtures)
