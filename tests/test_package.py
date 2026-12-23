from importlib.metadata import version

import sipx


def test_version_matches_the_distribution() -> None:
    assert sipx.__version__ == version("sipx")
