"""Shared test safety net: no test may change the real computer it runs on.

Vanilla can start Docker, install software and start a Librarian server. Each of those honours an
environment flag, and the flags are set here for every test, so a test that forgets to stub one
of them still cannot launch or install anything. Tests that check the flags themselves set or
clear them explicitly.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _never_touch_the_real_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VANILLA_SKIP_DOCKER", "1")
    monkeypatch.setenv("VANILLA_SKIP_INSTALL", "1")
    monkeypatch.setenv("VANILLA_SKIP_EXTERNAL_LIBRARIAN", "1")
    monkeypatch.setenv("VANILLA_SKIP_CLOUD_NOTES", "1")
