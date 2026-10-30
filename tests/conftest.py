"""Every test sees the machine profiles and tool libraries as shipped: no local settings from private/settings/."""
import os

import pytest


@pytest.fixture(autouse=True, scope="session")
def _no_local_settings(tmp_path_factory):
    os.environ["GCODILE_SETTINGS"] = str(tmp_path_factory.mktemp("settings"))
    yield
