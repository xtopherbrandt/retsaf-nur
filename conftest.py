"""Workspace-root conftest.

`uv run --package <member> pytest` (re)syncs the shared workspace .venv to
that member's own dependencies, but pytest invoked with no path argument
still collects every test file under the repo root, including sibling
workspace members whose dependencies aren't installed in the currently
synced environment. Skip a member's test suite from collection when its
runtime dependencies aren't importable, rather than hard-failing collection.
"""

import importlib.util
import os

# Typer forces Rich's terminal mode (colour and bold escapes) when GITHUB_ACTIONS, FORCE_COLOR or
# PY_COLORS is set, which splits `--since` into styled pieces and reds every test that reads help or
# error text on CI. Tests read plain text everywhere; set before any test module imports typer, and
# inherited by the subprocesses tests start.
os.environ["_TYPER_FORCE_DISABLE_TERMINAL"] = "1"

collect_ignore: list[str] = []

if importlib.util.find_spec("fastapi") is None:
    collect_ignore.append("runcoach-api")

if importlib.util.find_spec("typer") is None:
    collect_ignore.append("runcoach-cli")
