"""Configuration fixture for pytest."""

import sys
from pathlib import Path

import pytest

# Align the path to the Home Assistant core directory for testing purposes
smart_thermostat_dir = Path(__file__).resolve().parent.parent
target_dir = smart_thermostat_dir.parent.parent
if not (target_dir / "custom_components").exists():
    target_dir = Path("/home/adrien/HomeAssistant/core/config")

if str(target_dir) not in sys.path:
    sys.path.insert(0, str(target_dir))


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Allow lingering timers for background keep_alive tasks in tests."""
    return True


@pytest.fixture(autouse=True, scope="session")
def mock_bluetooth_adapters():
    yield
