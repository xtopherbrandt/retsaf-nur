"""The documents of the steady-stretch response signals (F037 AC13, the documents half): the
feature's CHANGELOG section with its migration part, and the dated as-built notes in spec/03
section 3.6 and spec/04 section 4.2.4.

The values are stored and shown, and nothing reads them for a decision (the economy determinant
reads the weekly EF and serves it only), so what the athlete knows of them comes from
these documents: which band, which minutes count, which runs are computed, where the values start
and what to run once for the runs already stored. Each test below reads one of those claims.

**How a document is read.** Every search is made on text with its whitespace flattened, so a
sentence wrapped over two lines is still found. The CHANGELOG tests find the feature's section by
its own ``### `` heading under whichever ``## `` heading holds it, so they still pass when the
release dates the entry; the section runs to the next ``## `` heading, so it holds the entry's
``### Migration required``. A spec note is the text from ``Dated note <date> (F037):`` to the end
of its line, in the named section only, and it must close a line that was there before it: the
notes are appended so that no line of either spec file moves and no citation row is re-pointed.

**Words held against the code.** Where a test reads a number the CHANGELOG states (the band's
edges, the steady rule's thresholds, the week's and the run's minute floors) it also reads the
constant from ``metrics/steady_response.py`` or ``metrics/response_weeks.py``, and the lines the
fill prints are looked for in the CLI's source, so a changed rule fails here until the CHANGELOG
follows it.

**What this file does not show.** It pins words, not their truth on the athlete's runs. The
store figures (the first 1 Hz run's date, the session counts, the fill's time) are those measured
on a copy of the store at planning; whether the fill gives them is the release demo's to show.
"""

from __future__ import annotations

import re
from pathlib import Path

from runcoach_api.metrics import response_weeks, steady_response
from runcoach_cli.commands.response import WEEK_HEADER, reason_note

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
CHANGELOG = REPO / "CHANGELOG.md"
SPEC03 = REPO / "specification" / "spec" / "03-derived-metric-formulas.md"
SPEC04 = REPO / "specification" / "spec" / "04-physiological-state-model.md"
CLI_RESPONSE = REPO / "runcoach-cli" / "src" / "runcoach_cli" / "commands" / "response.py"

HEADING = "### Steady-stretch response signals"
#: The later section that gives an empty week's row its note (the week's ``reason``).
NOTES_HEADING = "### Empty response weeks say why"
MIGRATION = "### Migration required"
NOTE = re.compile(r"Dated note \d{4}-\d{2}-\d{2} \(F037\): ")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _section(heading: str = HEADING) -> str:
    """A feature's CHANGELOG section (this feature's by default), from its heading to the next
    ``## `` heading."""
    text = CHANGELOG.read_text(encoding="utf-8")
    start = text.index(heading)
    end = text.find("\n## ", start)
    return text[start : end if end != -1 else len(text)]


def _migration() -> str:
    section = _section()
    return section[section.index(MIGRATION) :]


def _spec_section(path: Path, heading: str, next_heading: str) -> str:
    text = path.read_text(encoding="utf-8")
    start = text.index(heading)
    return text[start : text.index(next_heading, start)]


def _notes(section: str) -> list[tuple[str, str]]:
    """Each F037 note in ``section`` as (the text of its line before it, the note to line end)."""
    out = []
    for line in section.splitlines():
        match = NOTE.search(line)
        if match:
            out.append((line[: match.start()], line[match.start() :]))
    return out


def test_the_changelog_states_the_band():
    section = _flat(_section())
    assert steady_response.BAND_FROM_S_KM == 285.0 and steady_response.BAND_TO_S_KM == 315.0
    assert "4:45-5:15/km hill-adjusted" in section
    # The edges as the code holds them: from inclusive, to exclusive.
    assert "a minute at 4:45/km counts, a minute at 5:15/km does not" in section


def test_the_changelog_states_the_steady_rule_in_plain_words():
    section = _flat(_section())
    assert steady_response.MIN_MINUTE == 10.0
    assert steady_response.PACE_TOL == 0.05
    assert steady_response.GRADE_MAX == 0.03
    assert steady_response.UNGRADED_MAX == 0.20
    assert "starts at least 10 minutes into the run" in section
    assert "the minute before it and the minute after it each have a hill-adjusted pace within 5 % of its own" in section
    assert "no steeper than 3 %" in section
    assert "no more than a fifth of it is ungraded" in section
    # What breaks the run of minutes, and what does not.
    assert "A pause or a GPS gap inside a minute, or a stretch with no heart rate, drops that minute" in section
    assert "A pause that falls exactly between two minutes drops nothing" in section


def test_the_changelog_states_the_1hz_and_strap_requirement():
    section = _flat(_section())
    assert "1 Hz recording and a chest strap are required" in section
    for status in (
        steady_response.STATUS_NOT_1HZ,
        steady_response.STATUS_NOT_CHEST_STRAP,
        steady_response.STATUS_NO_SEGMENTS,
    ):
        assert f"`{status}`" in section, status
    # Decoupling's floor and the week's floor, as the code holds them.
    assert steady_response.DECOUPLING_MIN_BAND_MINUTES == 20
    assert "Decoupling needs 20 band minutes in one run" in section
    assert response_weeks.MIN_WEEK_BAND_MINUTES == 10
    assert "A week with at least 10 band minutes" in section


def test_the_changelog_says_where_values_start():
    section = _flat(_section())
    assert "Values therefore start where 1 Hz recording starts: 2023-01-27 on the athlete's store" in section
    assert "This is by recording, not by date" in section


def test_the_changelog_names_the_fill_once():
    migration = _flat(_migration())
    assert "run `runcoach response fill` once" in migration
    assert "one request per running session" in migration
    cli = CLI_RESPONSE.read_text(encoding="utf-8")
    assert 'f"Progress: {tried} of {total}"' in cli
    assert "PROGRESS_STEP = 100" in cli
    for label in ("Computed", "Not 1 Hz", "Not chest strap", "No segments"):
        assert f'"{label}")' in cli, label
        assert f"`{label}:`" in migration, label
    assert 'f"Failed: {len(failed)}"' in cli
    assert "`Failed:`" in migration
    # The listing's hint names the fill, as the CLI holds it.
    assert "run `runcoach response fill` to save them." in cli
    assert "a last line names `runcoach response fill`" in _flat(_section())
    # A run whose summary cannot be saved is stored anyway and counted, unless the store itself
    # broke (the athlete's ruling of 2026-11-18): that fails the upload, as it does for any upload.
    assert "stored anyway" in _flat(_section()) and "`not_saved`" in _flat(_section())
    assert (
        "A fault of the store itself (a locked, corrupt or full database) fails the upload, as it does for any upload."
        in _flat(_section())
    )


def test_the_changelog_names_the_console_window_and_the_lasting_count():
    # Nothing in runcoach_api configures logging and `runcoach-api serve` calls plain uvicorn.run,
    # so the not-saved line reaches only the server's console (logging.lastResort, stderr).
    section = _flat(_section())
    assert "API log" not in section
    assert (
        "the API's console window (where `runcoach-api serve` runs) names it; nothing writes that line to a file, "
        "so the lasting signal is the `not_saved` count in `runcoach response`"
    ) in section
    for path in (REPO / "runcoach-api" / "src" / "runcoach_api").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for name in ("basicConfig", "dictConfig", "log_config", "addHandler", "FileHandler"):
            assert name not in text, f"{path.name} configures logging ({name}): reword the CHANGELOG"


def test_the_changelog_lists_every_422_of_the_get_route():
    section = _flat(_section())
    assert (
        "`to` before `from`, a `from` after this week, a range that runs off the calendar, a range over 260 weeks "
        "or a malformed date is a 422."
    ) in section


def test_the_migration_says_to_restart_the_api_and_how_to_roll_back():
    migration = _flat(_migration())
    assert (
        "Restart `runcoach-api` after updating: a server that is already running keeps the old code until it "
        "restarts."
    ) in migration
    # Proved at review with 608a1b2's db.py: its delete_session raises IntegrityError FOREIGN KEY
    # constraint failed on a session with a session_response row, and succeeds after the drop.
    assert (
        "Rolling back to a release before this one needs the `session_response` table dropped first "
        "(`DROP TABLE session_response;`), or deleting a run fails on its foreign key."
    ) in migration


def test_the_changelog_quotes_the_listing_header_as_printed():
    assert WEEK_HEADER == "Week of     Band min  HR at 4:45-5:15     EF  Runs"
    lines = _section().splitlines()
    assert "    " + WEEK_HEADER in lines


def test_the_changelog_says_what_runs_counts():
    section = _flat(_section())
    assert "`Runs` counts the week's computed runs with at least one band minute" in section
    # The empty week's sentence is read in the section that adds the note: the row shows 0 runs and
    # names why, so it no longer looks like a week with no running.
    notes = _flat(_section(NOTES_HEADING))
    print(f"  {notes}")
    assert "a week whose runs were all wrist HR or not 1 Hz shows 0 runs" in notes
    assert "`4 runs, none with a chest strap at 1 s`" in notes
    assert "like a week with no running" not in notes


def test_the_changelog_names_the_empty_week_notes():
    """Each note as the command prints it, the ``N`` forms included, held against the command's own
    ``reason_note``."""
    notes = _flat(_section(NOTES_HEADING))
    expected = {
        "no_running": "no running",
        "no_strap_1hz": "N runs, none with a chest strap at 1 s",
        "not_saved": "N runs not saved; run runcoach response fill",
        "too_few_minutes": "too few minutes",
    }
    for kind, words in expected.items():
        assert reason_note(kind, 7).replace("7", "N") == words, kind
        assert f"`{words}`" in notes, words
    # One run is singular, and the section says so.
    assert reason_note("no_strap_1hz", 1) == "1 run, none with a chest strap at 1 s"
    assert "`1 run, none with a chest strap at 1 s`" in notes


def test_the_changelog_states_the_measured_fill_time():
    migration = _flat(_migration())
    assert "about 3 minutes on a store of about 1,750 runs" in migration
    assert "4 to 6 minutes" not in migration


def test_spec03_section_3_6_carries_the_dated_note():
    notes = _notes(_spec_section(SPEC03, "## 3.6 Training-response signals", "## 3.7 "))
    assert len(notes) == 1, notes
    before, note = notes[0]
    assert before.strip(), "the note must close a line that was there before it"
    assert "4:45-5:15/km" in note and "`GET /metrics/response`" in note
    # The values are read now, by the economy determinant, and still by nothing that decides.
    flat = " ".join(note.split())
    assert "nothing reads them, so neither the corroboration rule" not in flat
    assert "the weekly EF is read by the economy determinant of spec/04 section 4.2.4" in flat
    assert "nothing reads any of them for a decision" in flat
    # A GPS gap or missing HR between two minutes breaks both neighbour conditions; only a pause
    # there does not (steady_response.minute_blocks).
    assert "no GPS gap or missing HR between it and either neighbour (a pause there breaks nothing)" in note


def test_spec04_section_4_2_4_carries_the_dated_note():
    notes = _notes(_spec_section(SPEC04, "### 4.2.4 Running-economy", "### 4.2.5 "))
    assert len(notes) == 1, notes
    before, note = notes[0]
    assert before.strip(), "the note must close a line that was there before it"
    flat = " ".join(note.split())
    assert "the economy determinant is not built" not in flat and "nothing reads the weekly values" not in flat
    # The F037 note now points at the determinant built on the weekly EF (its own F039 note).
    assert "the economy determinant built on it is the next dated note" in flat
