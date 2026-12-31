"""Tests for running watchmedo as ``python -m watchdog``.

``src/watchdog/__main__.py`` currently has no test coverage (0% in the
coverage overview on issue #19), even though it is the entry point users
hit when they run the package as a module.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from watchdog.version import VERSION_STRING


def run_watchdog_module(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "watchdog", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_module_version() -> None:
    result = run_watchdog_module("--version")
    assert result.returncode == 0
    assert result.stdout.strip() == VERSION_STRING


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_module_help_lists_subcommands(flag: str) -> None:
    result = run_watchdog_module(flag)
    assert result.returncode == 0
    for subcommand in ("log", "shell-command", "auto-restart", "tricks-from"):
        assert subcommand in result.stdout


def test_module_rejects_unknown_subcommand() -> None:
    result = run_watchdog_module("not-a-command")
    assert result.returncode == 2
    assert "invalid choice" in result.stderr
