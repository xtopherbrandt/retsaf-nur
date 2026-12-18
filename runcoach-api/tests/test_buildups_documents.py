"""The documents of the build-up report (F041): the feature's CHANGELOG section, the dated as-built
notes in spec/03 section 3.5 and spec/04 section 4.5, and the sweep of the claim that nothing reads
the stored resting heart rate.

The report is shown and nothing reads it, so what the athlete knows of it comes from these
documents: what a build-up is, what each block shows and under which names the route serves it,
what it cannot see, and that upgrading needs a restart and no fill. Each test below reads one of
those claims.

**How a document is read.** Every search is made on text with its whitespace flattened, so a
sentence wrapped over two lines is still found. The CHANGELOG tests find the feature's section by
its own ``### `` heading under whichever ``## `` heading holds it, so they still pass when the
release dates the entry; the section runs to the next ``### `` or ``## `` heading. A spec note is
the text from ``Dated note 2026-11-25 (F041):`` to the end of its line, in the named section only,
and it closes a line that was there before it (the line still opens with its old first words): the
notes are appended so that no line of either spec file moves and no citation row is re-pointed.

**Words held against the code.** Where the CHANGELOG states a rule's number (the 10.0 rise, the
5.0 fall, the 21-day regain, the 28-day window, the 4 weeks at each end, the 7 resting days) the
test also reads the constant from the module that applies it, and the lines the CLI prints are read
from its module, so a changed rule or a reworded line fails here until the CHANGELOG follows it.
The served field names are read from the response models.

**The resting heart rate claim.** Before the build-up report, the daily resting heart rate rows were
"stored and shown only" and "fed no metric". The report reads them (allowed by statement in
``test_resting_hr_feeds_nothing.py``), and nothing reads the report; the morning readiness check
(F047) reads them too, for its resting HR signal, so the live documents now say that the readiness
check and, besides it, only the build-up report read them. The sweep test fails when a live document says again that
no metric reads them; the dated CHANGELOG sections are records and are not read.

**What this file does not show.** It pins words, not their truth on the athlete's store. The
dates the CHANGELOG gives for the athlete's build-ups are those the release demo printed from a copy
of the store; whether the route gives them is the demo's to show.
"""

from __future__ import annotations

import re
from pathlib import Path

from runcoach_api import schemas
from runcoach_api.metrics import buildup_events, buildup_rows, buildups
from runcoach_cli.commands import buildups as buildups_cli

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
CHANGELOG = REPO / "CHANGELOG.md"
SPEC = REPO / "specification" / "spec"
SPEC02 = SPEC / "02-canonical-data-schema-ingestion.md"
SPEC03 = SPEC / "03-derived-metric-formulas.md"
SPEC04 = SPEC / "04-physiological-state-model.md"
CONTRACT = REPO / "contracts" / "openapi.yaml"
API_SRC = REPO / "runcoach-api" / "src" / "runcoach_api"
CLI_SRC = REPO / "runcoach-cli" / "src" / "runcoach_cli"

HEADING = "### Build-up report: `runcoach buildups` and `GET /metrics/buildups`"
NOTE = "Dated note 2026-11-25 (F041): "

#: Phrases that said no metric reads the stored resting heart rate; the build-up report now does.
RETIRED_RESTING_HR_CLAIMS = re.compile(
    r"(?i)(feeds? no metric|read by no metric|no metric reads (it|them)|(stored|written) and shown only"
    r"|nothing reads (the )?(stored )?(daily )?resting)"
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _section() -> str:
    """The feature's CHANGELOG section, from its heading to the next ``### `` or ``## `` heading."""
    text = CHANGELOG.read_text(encoding="utf-8")
    start = text.index(HEADING)
    ends = [i for i in (text.find("\n### ", start + 1), text.find("\n## ", start + 1)) if i != -1]
    return text[start : min(ends) if ends else len(text)]


#: The ``## `` heading a release entry may sit under: Unreleased, or the dated heading the release
#: gives it ("## 2026-11-26 through 2026-11-27 — Sprint 031: ...").
RELEASE_HEADING = re.compile(r"## (Unreleased|\d{4}-\d{2}-\d{2}( through \d{4}-\d{2}-\d{2})? — Sprint \d{3}: .+)")


def _release_heading() -> str:
    """The ``## `` heading that holds the feature's section: the last one before its ``### ``."""
    text = CHANGELOG.read_text(encoding="utf-8")
    before = text[: text.index(HEADING)]
    return before[before.rindex("\n## ") + 1 :].splitlines()[0]


def _unreleased() -> str:
    text = CHANGELOG.read_text(encoding="utf-8")
    start = text.index("## Unreleased")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else len(text)]


def _spec_section(path: Path, heading: str, next_heading: str) -> str:
    text = path.read_text(encoding="utf-8")
    start = text.index(heading)
    return text[start : text.index(next_heading, start)]


def _note_line(path: Path, heading: str, next_heading: str) -> tuple[str, str]:
    """(the text of the line before the note, the note to the end of its line); exactly one note."""
    found = [line for line in _spec_section(path, heading, next_heading).splitlines() if NOTE in line]
    assert len(found) == 1, f"{path.name} {heading}: {len(found)} F041 notes"
    line = found[0]
    return line[: line.index(NOTE)], line[line.index(NOTE) :]


def test_the_changelog_names_the_route_and_the_command():
    heading = _release_heading()
    print(f"  under: {heading}")
    assert RELEASE_HEADING.fullmatch(heading), heading
    section = _flat(_section())
    print(f"  section: {len(section)} characters")
    assert "`runcoach buildups` prints each training build-up since 2019, oldest first" in section
    assert "`GET /metrics/buildups` serves the same rows" in section
    assert "nothing reads it, so no state, chart, estimate, goal or saved value changes" in section
    assert buildups_cli.RUNNING_ONLY_LINE == (
        "Load counts running only: rides, swims and other sports are not in these numbers"
    )
    assert f"`{buildups_cli.RUNNING_ONLY_LINE}`" in section
    assert f"`{buildups_cli.NO_EPISODES_LINE}`" in section
    assert f"`{buildups_cli.NO_RESTING_HR_LINE}`" in section
    assert f"`{buildups_cli.PROVISIONAL_LINE}`" in section


def test_the_changelog_states_the_build_up_rules_as_the_code_holds_them():
    section = _flat(_section())
    assert buildups.RISE_TO_QUALIFY == 10.0 and buildups.FALL_TO_CONFIRM == 5.0
    assert buildups.REGAIN_DAYS == 21
    assert "counts once CTL is 10.0 or more above it" in section
    assert "The low point never resets before the climb, so a dip before it stays inside the build-up" in section
    assert "A fall of 5.0 below the peak ends the build-up at its peak" in section
    assert "unless CTL is back at the peak's value within 21 days of the peak" in section
    assert "is ongoing, and at most one is" in section
    assert "The load chart's first 42 days are provisional and are not read" in section
    assert "moves the start to that day (`cut at episode N`)" in section
    assert "a build-up lying wholly inside a rebuild is not listed" in section


def test_the_changelog_names_the_served_fields_and_the_printed_reasons():
    section = _flat(_section())
    # Cost of work: the end values' names and the reasons as the CLI prints them.
    assert set(schemas.BuildUpCostValue.model_fields) >= {"hr_bpm", "ef", "weeks", "first_monday", "last_monday"}
    assert "served as `hr_bpm` and `ef` with the weeks counted and their first and last Monday" in section
    assert buildup_rows.MAX_END_WEEKS == 4 and buildup_rows.MIN_VALUED_WEEKS == 2
    assert "the median of the first 4 weeks that have a value with the median of the last 4" in section
    assert "With fewer than 2 such weeks it reads `unavailable`" in section
    for words in buildups_cli.COST_REASONS.values():
        assert f"`{words}`" in section, words
    # The weeks: exact on the route, one decimal on the CLI.
    assert "with the weeks to one decimal (the route serves `weeks` unrounded)" in section
    # Resting heart rate.
    assert buildup_rows.RESTING_WINDOW_DAYS == 14 and buildup_rows.MIN_RESTING_DAYS == 7
    assert "each end needing 7 days or more (`too few days (N days)` otherwise)" in section
    # Races: the window, the served names and the effort rule.
    assert buildup_events.WINDOW_AFTER_PEAK_DAYS == 28
    assert set(schemas.BuildUpRace.model_fields) == {
        "date", "name", "distance_m", "duration_s", "avg_heart_rate", "effort"
    }
    assert (
        "each served with `date`, `name`, `distance_m`, `duration_s`, `avg_heart_rate` and `effort`"
    ) in section
    assert "from the start to 28 days after the peak" in section
    assert "`real` when the run's heart rate came from a chest strap and its average is at least 90 %" in section
    for effort in buildups_cli.EFFORTS:
        assert f"`{effort}`" in section, effort
    # The top-level names.
    assert set(schemas.BuildUps.model_fields) == {
        "buildups", "history_provisional", "episodes_recorded", "resting_hr_rows"
    }
    assert (
        "beside `buildups` the route serves `history_provisional`, `episodes_recorded` and `resting_hr_rows`"
    ) in section


def test_the_changelog_says_when_the_history_is_provisional():
    section = _flat(_section())
    assert "(a store whose first run was 30 days ago, say), no build-up is listed, `history_provisional` is true" in section
    assert "A store with no running at all is not provisional: it serves an empty list with `history_provisional` false" in section


def test_the_changelog_says_what_upgrading_takes():
    section = _flat(_section())
    assert "**Upgrading.** No migration and no new fill" in section
    assert "Restart `runcoach-api serve` to get the route" in section
    assert f"the command prints `Error: {buildups_cli.NO_ROUTE}` and exits 1" in section
    profile_cli = (CLI_SRC / "commands" / "profile.py").read_text(encoding="utf-8")
    assert 'typer.echo(f"Error: {message}", err=True)' in profile_cli
    assert "return typer.Exit(code=1)" in profile_cli
    assert "### Migration required" not in _section()


def test_the_changelog_gives_the_build_ups_the_demo_printed():
    section = _flat(_section())
    assert "the report lists 12 build-ups, from 2018-10-04 to a peak on 2019-01-27" in section
    assert "to the ongoing one from 2026-03-19, peak 2026-10-25" in section
    assert "Three start at a back-to-normal day: 2022-01-01, 2024-02-20 and 2025-07-09" in section
    assert "has the 2023-07-11 episode `during` it and no ending" in section
    assert "the 2025 one is `ended by` the 2025-10-10 episode" in section


def test_the_dated_notes_are_present():
    before, note = _note_line(SPEC03, "## 3.5 Fitness, fatigue", "### 3.5.1 The three quantities")
    print(f"  spec/03 3.5: {note[:120]}")
    assert before.startswith("From the unified daily load series the system maintains")
    flat = _flat(note)
    assert "the build-up report (`GET /metrics/buildups`, `runcoach buildups`) reads this chart's daily CTL" in flat
    assert "counts once CTL is 10.0 or more above it" in flat
    assert "falls 5.0 below the peak and is not back at it within 21 days" in flat
    assert "Load counts running only" in flat
    assert "nothing reads it for a decision, and the chart and its 42/7 constants are unchanged" in flat

    before, note = _note_line(SPEC04, "## 4.5 The individualization governing rule", "## 4.6 ")
    print(f"  spec/04 4.5: {note[:120]}")
    assert before.startswith("- **Held fixed long-term.**")
    flat = _flat(note)
    assert "describes each build-up on the 42/7 chart and fits nothing" in flat
    assert "no build-up ended in a load injury, so no ramp limit can be fitted" in flat
    assert "were not identifiable (F041 reference section 7)" in flat
    assert "the constants stay at 42/7" in flat


def _live_documents() -> list[tuple[str, str]]:
    """(name, flattened text) of every live document the resting heart rate claim could sit in: the
    spec, the contract, the API and CLI sources, and the CHANGELOG's unreleased part (its dated
    sections are records)."""
    paths = sorted(SPEC.glob("*.md")) + [CONTRACT]
    paths += sorted(API_SRC.rglob("*.py")) + sorted(CLI_SRC.rglob("*.py"))
    docs = [(str(path.relative_to(REPO)), _read(path)) for path in paths]
    return docs + [("CHANGELOG.md (Unreleased)", _flat(_unreleased()))]


def _read(path: Path) -> str:
    """A file's text flattened, with each line's leading ``#`` marks dropped, so a claim wrapped over
    two comment lines is still found."""
    return _flat(re.sub(r"(?m)^\s*#+", " ", path.read_text(encoding="utf-8")))


def test_no_claim_says_nothing_reads_resting_hr():
    docs = _live_documents()
    print(f"  documents read: {len(docs)}")
    hits = [
        f"{name}: ...{text[max(0, m.start() - 80) : m.end() + 40]}..."
        for name, text in docs
        for m in RETIRED_RESTING_HR_CLAIMS.finditer(text)
    ]
    for hit in hits:
        print(f"  {hit}")
    assert not hits
    # Each live statement of who reads the rows names the readiness check and the build-up report.
    spec02 = _flat(SPEC02.read_text(encoding="utf-8"))
    assert (
        "they feed one decision, the readiness check (`GET /readiness`, F047, `research/00` REG-40), and "
        "besides it only the build-up report (`GET /metrics/buildups`, dated note 2026-11-25 in spec/03 "
        "section 3.5) reads them; nothing reads the report, and a test fails when anything else starts to "
        "read them"
    ) in spec02
    assert (
        "feed one decision, the readiness check (`GET /readiness`, F047); besides it only the build-up report "
        "reads them (section 2.3.6)"
    ) in spec02
    contract = _read(CONTRACT)
    # The tag, and the listRestingHr operation as the contract and the route's docstring both word it.
    assert (
        "stored and shown; read only by getReadiness, for its resting HR signal, and by getBuildups, which "
        "nothing reads."
    ) in contract
    assert "stored as written and shown; only GET /readiness and GET /metrics/buildups read them." in contract
    sentence = (
        "stored and shown, and read only by GET /readiness, for its resting HR signal, and by "
        "GET /metrics/buildups, which nothing reads."
    )
    main = _read(API_SRC / "main.py")
    assert sentence in contract and sentence in main
    assert (
        "The rows are stored and shown; one decision reads them, the readiness check (F047), and besides it "
        "only the build-up report (F041)."
    ) in main
    schemas_source = _read(API_SRC / "schemas.py")
    assert (
        "stored as written and shown; one decision reads them, the readiness check (F047), and besides it "
        "only the build-up report (F041)."
    ) in schemas_source
    # The report itself: nothing reads it, in the route, the model and the contract.
    assert "Computed on read; nothing is written, and nothing reads the report." in main
    assert "Computed on read; nothing is written, and nothing reads the report." in contract
    assert "nothing reads it" in _flat(schemas.BuildUps.__doc__ or "")
