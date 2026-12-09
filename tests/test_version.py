"""The package version stays on 0.0.x."""

import re

import vitr


def test_package_version_is_0_0_x():
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)", vitr.__version__)
    assert match, vitr.__version__
    assert (int(match.group(1)), int(match.group(2))) == (0, 0)
