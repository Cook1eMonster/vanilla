"""Tests for deterministic Clock and safe AST Calculator tools."""

from __future__ import annotations

import pytest

from vanilla.tools.calculator import calculate
from vanilla.tools.clock import (
    clock_diff,
    clock_now,
    render_clock_hook_bash,
    render_clock_hook_powershell,
)


def test_calculator_arithmetic_and_stats() -> None:
    assert calculate("2 + 3 * 4")["result"] == 14
    assert calculate("pct(190000, 1000000)")["result"] == pytest.approx(19.0)
    assert calculate("median([10, 50, 20])")["result"] == 20
    assert calculate("mean([10, 20, 30])")["result"] == 20
    assert calculate("round(sqrt(2), 4)")["result"] == 1.4142


@pytest.mark.parametrize(
    "bad_expr",
    [
        "__import__('os').system('echo pwn')",
        "open('/etc/passwd').read()",
        "(1).__class__.__mro__",
        "2 ** 99999",
        "pct(1, 0)",
        "",
    ],
)
def test_calculator_blocks_unsafe_or_invalid(bad_expr: str) -> None:
    with pytest.raises((ValueError, ZeroDivisionError)):
        calculate(bad_expr)


def test_clock_now_and_diff() -> None:
    now = clock_now("UTC")
    assert now["timezone"] == "UTC"
    assert isinstance(now["unix_epoch"], int)

    diff = clock_diff("2026-11-29T07:00:00+00:00", "2026-11-29T08:30:15+00:00")
    assert diff["seconds"] == 5415.0
    assert diff["minutes"] == 90.25
    assert diff["human"] == "1h 30m 15s"


def test_clock_invalid_timezone() -> None:
    with pytest.raises(ValueError):
        clock_now("Mars/Olympus_Mons")


def test_clock_hooks_render() -> None:
    assert "date" in render_clock_hook_bash()
    assert "Get-Date" in render_clock_hook_powershell()
