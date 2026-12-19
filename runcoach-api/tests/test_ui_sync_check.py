"""contracts/ui_sync_check.py: three-way class counts and refusals (S005 @AC-9, @unit table).

why not e2e: a broken merge never ships, so the journey cannot stage the refusal.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "contracts" / "ui_sync_check.py"
DATA = Path(__file__).resolve().parent / "data" / "ui_sync"

OK_LINE = (
    "ui-04 sync OK: 1 ops / 1 schemas added, 1 ops / 1 schemas taken, "
    "1 ops / 1 schemas kept as served, 0 missing"
)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """A throwaway repo: commit 'base' then 'head' as contracts/openapi.yaml."""
    _git(tmp_path, "init", "-q")
    (tmp_path / "contracts").mkdir()
    target = tmp_path / "contracts" / "openapi.yaml"
    shutil.copy(DATA / "base.yaml", target)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "tag", "fork")
    shutil.copy(DATA / "head.yaml", target)
    _git(tmp_path, "commit", "-qam", "head")
    shutil.copy(DATA / "ui.yaml", tmp_path / "ui.yaml")
    return tmp_path


def _drop_new_op(d):
    del d["paths"]["/new"]


def _change_served(d):
    d["components"]["schemas"]["OursOnly"]["properties"]["z"]["type"] = "integer"


def _required_ui_prop(d):
    d["components"]["schemas"]["Both"]["required"].append("u")


def _new_op_not_planned(d):
    d["paths"]["/new"]["get"]["x-readiness"] = "implemented"


def _ui_edit_not_taken(d):
    del d["components"]["schemas"]["UiEdit"]["properties"]["b"]


def _both_lost_head_response(d):
    del d["paths"]["/both"]["post"]["responses"]["409"]


def _both_gains_ui_prop(d):  # AC-3: a served schema gains no UI-only property
    d["components"]["schemas"]["Both"]["properties"]["u"] = {"type": "boolean"}


def _both_lost_request_body(d):
    del d["paths"]["/both"]["post"]["requestBody"]


def _both_type_changed(d):
    d["components"]["schemas"]["Both"]["type"] = "array"


# (case id, merged mutation or None, extra argv, expected exit, text expected in output)
CASES = [
    ("ok", None, [], 0, OK_LINE),
    ("ui-new op missing", _drop_new_op, [], 1, "GET /new"),
    ("served schema changed", _change_served, [], 1, "OursOnly"),
    ("both-changed ui prop made required", _required_ui_prop, [], 1, "Both"),
    ("ui-new op not planned", _new_op_not_planned, [], 1, "GET /new"),
    ("ui-only edit not taken", _ui_edit_not_taken, [], 1, "UiEdit"),
    ("both-changed lost head response", _both_lost_head_response, [], 1, "POST /both"),
    ("both-changed schema gains ui prop", _both_gains_ui_prop, [], 1, "Both"),
    ("both-changed op lost request body", _both_lost_request_body, [], 1, "POST /both"),
    ("both-changed schema type changed", _both_type_changed, [], 1, "Both"),
    ("bad base ref", None, ["--base", "no-such-ref"], 2, "no-such-ref"),
    ("unreadable ui file", None, ["--ui", "missing-ui.yaml"], 2, "missing-ui.yaml"),
]


@pytest.mark.parametrize(
    "mutate,extra,code,text", [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_ui_sync_check_table(repo: Path, mutate, extra, code, text):  # @AC-9
    merged = yaml.safe_load((DATA / "merged.yaml").read_text())
    if mutate:
        mutate(merged)
    (repo / "contracts" / "openapi.yaml").write_text(yaml.safe_dump(merged, sort_keys=False))
    argv = ["--base", "fork", "--ui", "ui.yaml"]
    for i in range(0, len(extra), 2):
        argv[argv.index(extra[i]) + 1] = extra[i + 1]
    r = subprocess.run(
        [sys.executable, str(SCRIPT), *argv], cwd=repo, capture_output=True, text=True
    )
    out = r.stdout + r.stderr
    assert r.returncode == code, out
    if code == 0:
        assert r.stdout.strip() == text
    else:
        assert text in out, out


def _run(repo: Path, *argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--base", "fork", "--ui", "ui.yaml", *argv],
        cwd=repo, capture_output=True, text=True,
    )


def test_ui_sync_check_after_the_merge_commit(repo: Path):  # @AC-9
    """With the merge committed and no --head-ref, ours is the last commit before the merge."""
    shutil.copy(DATA / "merged.yaml", repo / "contracts" / "openapi.yaml")
    _git(repo, "commit", "-qam", "merge")
    r = _run(repo)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip() == OK_LINE


@pytest.mark.parametrize("keep,code,text", [
    ("head", 0, "ui-04 sync OK: 1 ops / 1 schemas added, 0 ops / 1 schemas taken, "
                "2 ops / 1 schemas kept as served, 0 missing"),
    ("ui", 1, "GET /uiedit"),
], ids=["ours x-note kept", "ours x-note lost to the ui edit"])
def test_ours_side_x_note_makes_both_changed(repo: Path, keep, code, text):  # @AC-4
    """An x-* note only ours added still counts as an ours-side change."""
    target = repo / "contracts" / "openapi.yaml"
    head = yaml.safe_load(target.read_text())
    head["paths"]["/uiedit"]["get"]["x-notes"] = "ours"
    target.write_text(yaml.safe_dump(head, sort_keys=False))
    _git(repo, "commit", "-qam", "ours note")
    merged = yaml.safe_load((DATA / "merged.yaml").read_text())
    if keep == "head":
        merged["paths"]["/uiedit"]["get"] = head["paths"]["/uiedit"]["get"]
    target.write_text(yaml.safe_dump(merged, sort_keys=False))
    r = _run(repo)
    out = r.stdout + r.stderr
    assert r.returncode == code, out
    if code == 0:
        assert r.stdout.strip() == text
    else:
        assert text in out, out
