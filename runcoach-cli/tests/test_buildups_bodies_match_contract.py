"""The bodies ``test_buildups_command.py`` serves the CLI are the contract's ``BuildUps`` shape.

The CLI tests serve hand-made bodies, and the API tests assert the served names by hand, so a
served field renamed in the schema, the contract and the API tests together would leave every CLI
test green while ``runcoach buildups`` could no longer read the real reply. Validating the CLI's
bodies against ``contracts/openapi.yaml`` ties the two halves to the one shape both are held to.
The validator is the API tests' own ``support/contract_validate.py``; ``yaml`` comes from the
workspace's dev groups, which CI syncs whole (``uv sync --all-packages --all-groups``).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
SCHEMA = {"$ref": "#/components/schemas/BuildUps"}


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


contract_validate = _load(
    "contract_validate_for_cli", REPO / "runcoach-api" / "tests" / "support" / "contract_validate.py"
)
cli_tests = _load("buildups_command_bodies", TESTS / "test_buildups_command.py")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(lambda: cli_tests._body([cli_tests._first(), cli_tests._second()]), id="two-build-ups"),
        pytest.param(lambda: cli_tests._body([]), id="empty"),
        pytest.param(
            lambda: cli_tests._body([cli_tests._buildup(cost_of_work=cli_tests._cost(1, "too_few_weeks"))]),
            id="unavailable",
        ),
        pytest.param(
            lambda: cli_tests._body(
                [cli_tests._buildup(ongoing=True, through="2031-03-10", ctl_today=40.0, ended_by=[cli_tests._episode(9, "2031-03-01")])]
            ),
            id="ongoing",
        ),
    ],
)
def test_the_cli_test_bodies_are_the_contracts_shape(body) -> None:
    contract = yaml.safe_load((REPO / "contracts" / "openapi.yaml").read_text(encoding="utf-8"))
    errors = contract_validate.validate(contract, SCHEMA, body())
    print(f"  {errors}")
    assert errors == []
