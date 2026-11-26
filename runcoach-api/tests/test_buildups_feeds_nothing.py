"""The build-up report feeds nothing (F041 AC11, reference section 8; rule
project-domain-and-spec-fidelity, the last guardrail).

``GET /metrics/buildups`` computes each training build-up on read and serves it; nothing else may
read it for a decision. This file is the test that goes red when something starts to. It is
modelled on ``test_response_feeds_nothing.py`` (its second half, the scan) and judges the API's
source with ``ast``.

**What is counted.** A unit references the build-ups when it holds:

- an import of ``metrics/buildups.py``, ``metrics/buildup_rows.py`` or ``metrics/buildup_events.py``
  (the module itself or any name from it), or of ``effort`` from ``metrics/real_effort.py``, whose
  only reader is the build-up route's race rows; relative imports are resolved;
- a later use of a name such an import bound (``_buildups`` in ``_buildups.find(...)``, or a
  function imported under another name), anywhere in the file that holds the import (an import
  inside a function binds its name for the whole file, so a same-named local elsewhere is a
  finding too: the scan errs toward naming a unit), or a dotted path through the full module name
  (``runcoach_api.metrics.buildups.find``);
- a reference to ``read_buildup_inputs`` (the store's snapshot reader) or ``get_buildups`` (the
  route handler), as a bare name, an attribute or an import; a ``def`` of the name is not one;
- a string constant (not a docstring) holding the route path ``/metrics/buildups``.

The first three are the name rule, the last the string rule. A unit is an outermost function or
method (a nested function or lambda belongs to the function it is written in, with its decorators
and defaults); the code of a file outside any function is judged one top-level statement at a
time, an import statement labelled by its own normalised text.

**What is allowed.** ``ALLOWED`` lists every unit that may be marked, with the rules that mark it
today: the route handler ``main.get_buildups`` whole (its decorator holds the path), ``main.py``'s
three imports of the build-up modules, and ``metrics/buildup_events.py``'s import and one use of
``effort`` (the race rows). The three build-up modules define the rules and reference one another
only through these. ``runcoach-cli`` reaches the report only through the route
(``runcoach buildups``) and opens no store; it is not scanned. Any other marked unit fails
``test_the_build_up_names_are_read_only_where_allowed``, and an allowance that the tree no longer
marks with exactly its rules fails ``test_every_allowance_is_used``.

**The plant.** ``test_a_reader_planted_in_the_state_builder_is_red`` copies the source tree into
``tmp_path`` and writes one reader as the first statement of ``main.get_state`` (the ``GET /state``
builder): a call through the module alias, the store reader, an import of a row builder under
another name, and the route handler called directly. Each is a finding at ``get_state``; the copy
with nothing planted has none.

**What the scan does not see.** A caller one step out: the scan names the unit that references a
counted name, not that unit's callers. A module reached through ``importlib`` or ``getattr`` by a
built name. A read of the route over HTTP from inside the API with the path assembled from parts.
The fixed-band weeks the route reads and the resting heart rate rows it reads have scans of their
own (``test_response_feeds_nothing.py``, ``test_resting_hr_feeds_nothing.py``).

**What a failing run prints.** File names, unit names, rule names and line numbers.
"""

from __future__ import annotations

import ast
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

TESTS = Path(__file__).resolve().parent
SRC = TESTS.parent / "src"

PACKAGE = "runcoach_api"
#: The modules whose every name is counted.
COUNTED_MODULES = (
    "runcoach_api.metrics.buildups",
    "runcoach_api.metrics.buildup_rows",
    "runcoach_api.metrics.buildup_events",
)
#: Single functions of other modules that are counted, as (module, name).
COUNTED_FUNCTIONS = (("runcoach_api.metrics.real_effort", "effort"),)
#: Names distinctive enough to be counted wherever they are referenced.
COUNTED_NAMES = ("read_buildup_inputs", "get_buildups")
#: The route path the string rule looks for, in lower case.
ROUTE_PATH = "/metrics/buildups"

STRING, NAME = "string", "name"
MODULE = "<module>"

MAIN = "runcoach_api/main.py"
DB = "runcoach_api/db.py"
BUILDUPS = "runcoach_api/metrics/buildups.py"
BUILDUP_ROWS = "runcoach_api/metrics/buildup_rows.py"
BUILDUP_EVENTS = "runcoach_api/metrics/buildup_events.py"
REAL_EFFORT = "runcoach_api/metrics/real_effort.py"

#: Every unit that may be marked, as (file, unit, statement) -> the rules that mark it today.
#: ``statement`` is the label of a module statement and empty for a function.
ALLOWED: dict[tuple[str, str, str], frozenset[str]] = {
    # The route: its decorator names the path; its body reads the snapshot and the three modules.
    (MAIN, "get_buildups", ""): frozenset({STRING, NAME}),
    (MAIN, MODULE, "from runcoach_api.metrics import buildup_events as _buildup_events"): frozenset({NAME}),
    (MAIN, MODULE, "from runcoach_api.metrics import buildup_rows as _buildup_rows"): frozenset({NAME}),
    (MAIN, MODULE, "from runcoach_api.metrics import buildups as _buildups"): frozenset({NAME}),
    # The race rows of a build-up carry each race's effort.
    (BUILDUP_EVENTS, MODULE, "from runcoach_api.metrics.real_effort import effort"): frozenset({NAME}),
    (BUILDUP_EVENTS, "races", ""): frozenset({NAME}),
}

_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


class Finding(NamedTuple):
    file: str
    unit: str
    statement: str
    how: str
    line: int

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.file, self.unit, self.statement)

    @property
    def place(self) -> tuple[str, str, str, str]:
        return (self.file, self.unit, self.statement, self.how)


def _docstring_of(node: ast.AST) -> ast.stmt | None:
    """The docstring statement of a module, class or function, when it has one."""
    if not isinstance(node, (ast.Module, ast.ClassDef, *_DEFS)) or not node.body:
        return None
    first = node.body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
        return first
    return None


def _all_code(node: ast.AST) -> Iterator[ast.AST]:
    """``node`` and every node under it, nested functions included, docstrings left out."""
    yield node
    docstring = _docstring_of(node)
    for child in ast.iter_child_nodes(node):
        if child is not docstring:
            yield from _all_code(child)


def _module_of(file: str) -> str:
    """The dotted module name of a source file relative to ``SRC``."""
    parts = file.removesuffix(".py").split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _resolve(file: str, node: ast.ImportFrom) -> str:
    """The absolute module an ``ImportFrom`` reads from, relative imports resolved."""
    if not node.level:
        return node.module or ""
    package = _module_of(file).split(".")
    if not file.endswith("__init__.py"):
        package = package[:-1]
    base = package[: len(package) - (node.level - 1)]
    return ".".join([*base, *([node.module] if node.module else [])])


def _counted_import(full: str) -> bool:
    """Whether an imported dotted name (a module, or module.name) is counted."""
    if any(full == module or full.startswith(module + ".") for module in COUNTED_MODULES):
        return True
    if any(full == f"{module}.{name}" for module, name in COUNTED_FUNCTIONS):
        return True
    return full.rpartition(".")[2] in COUNTED_NAMES


def _bound_names(file: str, tree: ast.Module) -> tuple[set[str], set[ast.alias]]:
    """The names this file binds to a counted module or function by import, and the counted
    import aliases themselves."""
    bound: set[str] = set()
    aliases: set[ast.alias] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _counted_import(alias.name):
                    aliases.add(alias)
                    if alias.asname:
                        bound.add(alias.asname)
        elif isinstance(node, ast.ImportFrom):
            source = _resolve(file, node)
            for alias in node.names:
                if _counted_import(f"{source}.{alias.name}"):
                    aliases.add(alias)
                    bound.add(alias.asname or alias.name)
    return bound, aliases


def _dotted(node: ast.AST) -> str | None:
    """``a.b.c`` for an attribute chain over a name, else None."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id, *reversed(parts)])


def _marks(nodes: Iterator[ast.AST] | list[ast.AST], bound: set[str], aliases: set[ast.alias]) -> dict[str, int]:
    """The rules that mark these nodes: rule -> the first line it fired on."""
    marks: dict[str, int] = {}

    def mark(how: str, node: ast.AST) -> None:
        line = getattr(node, "lineno", 0)
        marks[how] = min(marks.get(how, line), line)

    for node in nodes:
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            text = node.value if isinstance(node.value, str) else node.value.decode("latin-1")
            if ROUTE_PATH in text.lower():
                mark(STRING, node)
        elif isinstance(node, ast.alias) and node in aliases:
            mark(NAME, node)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Store):
            if node.id in bound or node.id in COUNTED_NAMES:
                mark(NAME, node)
        elif isinstance(node, ast.Attribute):
            dotted = _dotted(node)
            if node.attr in COUNTED_NAMES or (dotted is not None and _counted_import(dotted)):
                mark(NAME, node)
    return marks


def _statement_label(statement: ast.stmt) -> str:
    """A top-level statement's label: an import by its normalised text, an assignment by its target,
    a class by its name, anything else by its kind."""
    if isinstance(statement, (ast.Import, ast.ImportFrom)):
        return ast.unparse(statement)
    if isinstance(statement, ast.Assign) and len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name):
        return statement.targets[0].id
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
        return statement.target.id
    if isinstance(statement, ast.ClassDef):
        return f"class {statement.name}"
    return f"<{type(statement).__name__}>"


def _split(tree: ast.Module) -> tuple[list[tuple[str, ast.AST]], list[tuple[str, list[ast.AST]]]]:
    """A file's outermost functions as (qualified name, node), and its module statements as (label,
    the nodes of that statement outside any function)."""
    functions: list[tuple[str, ast.AST]] = []
    module: list[tuple[str, list[ast.AST]]] = []

    def outside(node: ast.AST, prefix: str, sink: list[ast.AST]) -> None:
        if isinstance(node, _DEFS):
            functions.append((prefix + node.name, node))
            return
        sink.append(node)
        docstring = _docstring_of(node)
        inner = f"{prefix}{node.name}." if isinstance(node, ast.ClassDef) else prefix
        for child in ast.iter_child_nodes(node):
            if child is not docstring:
                outside(child, inner, sink)

    module_docstring = _docstring_of(tree)
    for statement in tree.body:
        if statement is module_docstring:
            continue
        sink: list[ast.AST] = []
        outside(statement, "", sink)
        if sink:
            module.append((_statement_label(statement), sink))
    return functions, module


def scan(src: Path) -> tuple[dict[str, int], list[Finding]]:
    """Every ``.py`` file under ``src`` as file -> unit count, and every finding in them."""
    report: dict[str, int] = {}
    findings: list[Finding] = []
    for path in sorted(src.rglob("*.py")):
        file = path.relative_to(src).as_posix()
        tree = ast.parse(path.read_bytes(), filename=file)
        bound, aliases = _bound_names(file, tree)
        functions, module = _split(tree)
        report[file] = len(functions) + (1 if tree.body else 0)
        for statement, nodes in module:
            for how, line in sorted(_marks(nodes, bound, aliases).items()):
                findings.append(Finding(file, MODULE, statement, how, line))
        for name, node in functions:
            for how, line in sorted(_marks(_all_code(node), bound, aliases).items()):
                findings.append(Finding(file, name, "", how, line))
    return report, findings


def not_allowed(findings: list[Finding]) -> list[Finding]:
    """The findings ``ALLOWED`` does not cover."""
    return [finding for finding in findings if finding.how not in ALLOWED.get(finding.key, frozenset())]


def stale(findings: list[Finding]) -> dict[tuple[str, str, str], tuple[list[str], list[str]]]:
    """The allowances the tree no longer bears out: key -> (rules allowed, rules found)."""
    found: dict[tuple[str, str, str], set[str]] = {}
    for finding in findings:
        found.setdefault(finding.key, set()).add(finding.how)
    return {
        key: (sorted(hows), sorted(found.get(key, set())))
        for key, hows in ALLOWED.items()
        if frozenset(found.get(key, set())) != hows
    }


def _show(findings: list[Finding]) -> None:
    for finding in findings:
        statement = f" {finding.statement}" if finding.statement else ""
        print(f"  {finding.file}:{finding.line} {finding.unit}{statement}: {finding.how} rule")


def test_the_build_up_names_are_read_only_where_allowed() -> None:
    report, findings = scan(SRC)
    _show(findings)
    assert {MAIN, DB, BUILDUPS, BUILDUP_ROWS, BUILDUP_EVENTS, REAL_EFFORT} <= set(report)
    # The counted names exist, so the scan is not counting names nothing defines.
    for file, names in (
        (DB, {"read_buildup_inputs"}),
        (MAIN, {"get_buildups"}),
        (REAL_EFFORT, {"effort"}),
    ):
        defined = {n.name for n in ast.parse((SRC / file).read_bytes()).body if isinstance(n, _DEFS)}
        assert names <= defined, (file, names - defined)
    assert [finding.place for finding in not_allowed(findings)] == []


def test_every_allowance_is_used() -> None:
    _report, findings = scan(SRC)
    for key, hows in ALLOWED.items():
        print(f"  {key}: allowed {sorted(hows)}")
    assert stale(findings) == {}


# --- planted readers, on a copy of the source ------------------------------


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    """A copy of ``runcoach-api/src`` under ``tmp_path``; the planted tests edit this and nothing else."""
    target = tmp_path / "planted_src"
    shutil.copytree(SRC, target, ignore=shutil.ignore_patterns("__pycache__"))
    return target


def _write_planted(path: Path, text: str) -> None:
    resolved = path.resolve()
    assert SRC.resolve() not in resolved.parents, f"refusing to write under the real source: {resolved}"
    resolved.write_text(text, encoding="utf-8")


def _plant_in_function(copy: Path, file: str, function: str, statement: str) -> None:
    """Write ``statement`` as the first statement after the docstring of the top-level
    ``function`` of ``file`` in the copy."""
    path = copy / file
    text = path.read_text(encoding="utf-8")
    [node] = [n for n in ast.parse(text).body if isinstance(n, _DEFS) and n.name == function]
    docstring = _docstring_of(node)
    first = next(s for s in node.body if s is not docstring)
    lines = text.split("\n")
    lines.insert(first.lineno - 1, " " * first.col_offset + statement)
    _write_planted(path, "\n".join(lines))


def _caught(copy: Path) -> list[tuple[str, str, str, str]]:
    _report, findings = scan(copy)
    caught = not_allowed(findings)
    _show(caught)
    return [finding.place for finding in caught]


@pytest.mark.parametrize(
    ("statement", "how"),
    [
        (None, None),
        ("found = _buildups.find([], datetime.date(2026, 1, 1), [])", NAME),
        ("snapshot = db.read_buildup_inputs(db.get_connection())", NAME),
        ("from runcoach_api.metrics.buildup_rows import cost_of_work as _cost", NAME),
        ("from .metrics.buildup_events import races as _races", NAME),
        ("import runcoach_api.metrics.buildups", NAME),
        ("from runcoach_api.metrics.real_effort import effort as _effort", NAME),
        ("served = get_buildups()", NAME),
        ('served = TestClient(app).get("/metrics/buildups")', STRING),
    ],
    ids=[
        "nothing-planted",
        "module-alias",
        "store-reader",
        "row-builder-under-another-name",
        "relative-import",
        "full-module-path",
        "real-effort",
        "route-handler",
        "route-path",
    ],
)
def test_a_reader_planted_in_the_state_builder_is_red(copy: Path, statement: str | None, how: str | None) -> None:
    """``main.get_state`` builds ``GET /state``; a reader of the build-ups written into it is a
    finding there, and the copy with nothing planted has none."""
    assert stale(scan(copy)[1]) == {}
    if statement is None:
        assert _caught(copy) == []
        return
    _plant_in_function(copy, MAIN, "get_state", statement)
    assert _caught(copy) == [(MAIN, "get_state", "", how)]


def test_a_docstring_naming_the_route_or_reader_is_not_a_finding(copy: Path) -> None:
    path = copy / BUILDUP_ROWS
    _write_planted(
        path,
        path.read_text(encoding="utf-8")
        + '\n\ndef _note():\n    """Nothing here calls read_buildup_inputs or GET /metrics/buildups."""\n    return None\n',
    )
    assert _caught(copy) == []
