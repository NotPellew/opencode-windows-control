"""Shared helpers for the companion tests (all offline)."""

import time
from collections.abc import Callable

import pytest


def _wait_until(condition: Callable[[], object], timeout: float = 2.0, what: str = "condition"):
    """Poll until `condition()` is truthy and return its value; fail after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while True:
        value = condition()
        if value:
            return value
        if time.monotonic() >= deadline:
            pytest.fail(f"timed out after {timeout}s waiting for {what}")
        time.sleep(0.005)


@pytest.fixture
def wait_until():
    return _wait_until
