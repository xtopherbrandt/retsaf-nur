"""``runcoach ingest`` of one all-day file, against the served app (F036).

The command runs through Typer's ``CliRunner`` on the harness in ``tests/support/against_app.py``:
``runcoach_cli.api_client.client`` is a ``TestClient(app)``, so the upload and the
``GET /resting-hr`` read that follows are answered by the real routes on the isolated store (the
autouse ``isolated_data_dir``). No server is started and nothing but that in-process client is
called.

The file, by its row in ``fixtures/README.md``: ``monitoring/rhr_fr235_settled`` is a trimmed copy
of a real all-day file. It is evidence about all-day files, not about a run. No value of it is
written here: the number of days the line must count is the number of rows the store serves after
the first run, and only the printed counts are compared.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("runcoach_cli")

FIXTURES = Path(__file__).parent / "fixtures"
SUPPORT = Path(__file__).parent / "support"


def _load_support(name: str):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


against_app = _load_support("against_app")

# The harness; cli_against_app is a fixture pytest finds here.
cli_against_app = against_app.cli_against_app
_run = against_app._run

LINE = re.compile(r"Resting HR: (\d+) days \(stored (\d+), updated (\d+), unchanged (\d+)\)\n")


def _ingest(path: Path) -> tuple[int, ...]:
    """Run the command on ``path``: the one line's (days, stored, updated, unchanged)."""
    result = _run("ingest", str(path))
    assert result.exit_code == 0, result.exit_code
    match = LINE.fullmatch(result.output)
    assert match, "the output is not the one Resting HR line"
    return tuple(int(n) for n in match.groups())


def _rows(client: TestClient) -> int:
    response = client.get("/resting-hr")
    assert response.status_code == 200, response.status_code
    return len(response.json()["rows"])


def test_the_first_run_stores_the_files_days_and_the_second_changes_none(cli_against_app: TestClient) -> None:
    """The command reads the app's own 200 for the file: every day stored at the first run, every
    day unchanged at the second, and no row added by the second."""
    client = cli_against_app
    path = FIXTURES / "monitoring" / "rhr_fr235_settled.fit"
    assert _rows(client) == 0

    first = _ingest(path)

    days = _rows(client)
    assert days >= 1
    assert first == (days, days, 0, 0)

    second = _ingest(path)

    assert second == (days, 0, 0, days)
    assert _rows(client) == days
