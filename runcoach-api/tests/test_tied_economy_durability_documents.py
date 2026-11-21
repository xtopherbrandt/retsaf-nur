"""The documents of the threshold-tied response band, the running economy determinant and the
durability determinant (F038, F039 AC11, F040 AC11), and of the packaged time-zone data: the
release's CHANGELOG section with its migration part, and the dated as-built notes in spec/03
sections 3.6 and 3.8, spec/04 sections 4.2.4 and 4.2.5, and spec/05's qualifying long run.

Nothing reads the tied values or the two ``GET /state`` entries for a decision, so what the
athlete knows of them comes from these documents. Each test below reads one claim as a property.

**How a document is read.** Every search is made on text with its whitespace flattened, so a
sentence wrapped over two lines is still found. The CHANGELOG tests find the section by its own
``### `` heading, under whichever ``## `` heading holds it, so they still pass when the release
dates the entry; the section runs to the next ``## `` heading, so it holds the release's
``### Migration required``, which is found inside it by that heading. A spec note is the text from
``Dated note <date> (F0NN):`` to the end of its line, in the named section only, and it must close
a line that was there before it, so that no line of the spec files moves and no citation row is
re-pointed.

**Words held against the code.** Where a test reads a number or a printed line the CHANGELOG
states, it also reads the constant from the module that holds the rule (``steady_response``,
``running_economy``, ``long_run_fade``, ``durability``, ``pace_target``) or prints the line through
the CLI's own function, so a changed rule fails here until the CHANGELOG follows it.

**What this file does not show.** It pins words, not their truth on the athlete's runs. The fill
time and the read time are those measured on a copy of the athlete's store at the release demo; a
later store gives other figures.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from runcoach_api.metrics import durability, long_run_fade, pace_target, response_weeks, running_economy, steady_response
from runcoach_cli.commands import state as state_cli
from runcoach_cli.commands.response import TIED_HEADER, TIED_NOT_SERVED_LINE, TIED_PHRASES, WEEK_HEADER

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
CHANGELOG = REPO / "CHANGELOG.md"
SPEC = REPO / "specification" / "spec"
SPEC03 = SPEC / "03-derived-metric-formulas.md"
SPEC04 = SPEC / "04-physiological-state-model.md"
SPEC05 = SPEC / "05-training-plan-generation.md"

HEADING = "### Threshold-tied response band, running economy and durability"
MIGRATION = "### Migration required"


def _flat(text: str) -> str:
    return " ".join(text.split())


def _section() -> str:
    """This release's CHANGELOG section, from its heading to the next ``## `` heading."""
    text = CHANGELOG.read_text(encoding="utf-8")
    start = text.index(HEADING)
    end = text.find("\n## ", start)
    return text[start : end if end != -1 else len(text)]


def _migration() -> str:
    section = _section()
    return section[section.index(MIGRATION) :]


def _spec_section(path: Path, heading: str, next_heading: str) -> str:
    text = path.read_text(encoding="utf-8")
    start = text.index(heading)
    return text[start : text.index(next_heading, start)]


def _notes(section: str, feature: str) -> list[tuple[str, str]]:
    """Each ``feature`` note in ``section`` as (the text of its line before it, the note to line end)."""
    marker = re.compile(r"Dated note \d{4}-\d{2}-\d{2} \(" + feature + r"\): ")
    out = []
    for line in section.splitlines():
        match = marker.search(line)
        if match:
            out.append((line[: match.start()], line[match.start() :]))
    return out


def _one_note(section: str, feature: str) -> str:
    notes = _notes(section, feature)
    assert len(notes) == 1, notes
    before, note = notes[0]
    assert before.strip(), "the note must close a line that was there before it"
    print(f"  {_flat(note)}")
    return _flat(note)


# ---------------------------------------------------------------------------------------------
# The CHANGELOG: the migration part
# ---------------------------------------------------------------------------------------------


def test_the_migration_says_to_restart_the_api_then_fill_once():
    migration = _flat(_migration())
    lower = migration.lower()
    fill = lower.index("run `runcoach response fill` once")
    # The restart comes first: the athlete's server runs the editable install and keeps the old
    # code (no tied band, no fade) until it restarts, so a fill against it saves the old rules.
    assert -1 < lower.index("`runcoach-api serve`") < fill
    assert -1 < lower.index("restart") < fill
    assert "editable install" in migration
    # What the fill does, held against the rules version the code saves.
    assert steady_response.RULES_VERSION == 2
    assert "rules version 2" in migration
    assert "adding the steady minutes and, on long runs, the fade" in migration
    # The fill saves a summary for each run that has none, not only the older ones.
    assert "writing one for each run that has none and rewriting each older one" in migration
    # Until the fill: the tied columns and the durability line, as the CLI prints them, on a store
    # with older-rules summaries and on one whose runs have no summary at all.
    assert TIED_PHRASES["run_fill"] == "run fill"
    assert TIED_PHRASES["no_runs"] == ""
    assert (
        "a week with a 1 Hz chest-strap run saved under the older rules prints `run fill` in the tied "
        "columns, or its value with `(N not filled)` once 10 tied minutes are filled; a week whose saved "
        "summaries are all from runs without a chest strap or not at 1 Hz prints blank tied columns"
    ) in migration
    assert response_weeks.MIN_WEEK_BAND_MINUTES == 10
    assert "a week holding a summary saved under the older rules" not in migration
    assert "a week whose runs have no saved summary prints blank tied columns" in migration
    assert "`N runs not saved; run runcoach response fill`" in migration
    line = state_cli.DURABILITY_UNAVAILABLE_LINES["run_fill"].format(runs="3 long runs")
    assert f"`{line}`" in migration
    assert "a long run with no saved summary is not counted at all" in migration
    line = state_cli.DURABILITY_UNAVAILABLE_LINES["too_few_runs"].format(counted=0)
    assert f"`{line}`" in migration
    assert "Economy counts only the weeks whose runs have a saved summary" in migration
    line = state_cli.ECONOMY_UNAVAILABLE_LINES["too_few_weeks"].format(valued=0)
    assert f"`{line}`" in migration
    # The fill is needed for economy too on a store whose runs have no summary.
    assert "Economy needs no fill" not in migration


def test_the_migration_says_why_to_restart_first_not_to_read_during_the_fill_and_to_rerun_a_stopped_one():
    migration = _flat(_migration())
    # A fill against the old server saves the old rules, and the CLI's line against it says so.
    assert (
        "Restart the server first: a fill against the old server saves the rows under the old rules "
        f"again, and `runcoach response` then still says `{TIED_NOT_SERVED_LINE}`."
    ) in migration
    # The store keeps SQLite's default journal (db.py sets no journal mode) and waits 5 s on a lock.
    db_source = (REPO / "runcoach-api" / "src" / "runcoach_api" / "db.py").read_text(encoding="utf-8")
    assert "journal_mode" not in db_source.lower()
    assert "timeout: float = 5.0" in db_source
    assert (
        "Do not run `runcoach state` or `runcoach response` while the fill runs: the store uses SQLite's "
        "default rollback journal, a long read blocks the fill's writes, and a blocked run is listed as "
        "failed."
    ) in migration
    assert (
        "If the fill stops partway, run it again: until every run is filled, Economy is computed from the "
        "runs with a saved summary and Durability from the long runs filled so far."
    ) in migration


def test_the_changelog_says_a_band_minute_no_float_holds_is_served_null_not_a_server_error():
    section = _flat(_section())
    assert response_weeks.FIXED_MEDIANS == ("hr_at_reference_bpm", "ef")
    assert (
        "A week whose band minutes hold a saved heart rate or efficiency that is not a finite number (only "
        "a write from outside the API stores one) serves that median null in `GET /metrics/response`, and "
        "`GET /state` reads such an efficiency as `estimate_not_finite` for Economy"
    ) in section


def test_the_changelog_says_economy_needs_no_fill_only_once_every_run_has_a_summary():
    section = _flat(_section())
    assert "so it needs no fill once every run has a summary" in section
    assert "a run with no saved summary adds nothing to it until `runcoach response fill` saves one" in section
    assert "Economy reads the weekly values already saved, so it needs no fill." not in section


def test_the_migration_states_the_fill_time_beside_the_store_size():
    migration = _flat(_migration())
    # The release demo's measure on a copy of the athlete's store, and the second run's.
    assert "At the release demo it took 163 s on a copy of the athlete's store (1,758 runs)" in migration
    assert "a second run took 127 s and saved the same rows" in migration
    assert "the release demo confirms" not in migration


def test_the_changelog_states_the_read_time_per_response_read_as_it_grows():
    section = _flat(_section())
    assert "threshold rows once per request" in section
    # The cost is not a fixed figure: it grows with the threshold workouts and in-band races.
    assert (
        "recomputes the session features of every threshold workout and every 20-60 minute race on each request"
        in section
    )
    assert "so the cost grows with their number" in section
    assert "At the release demo `GET /metrics/response` took 2.6-2.7 s per read on a copy of the athlete's store" in section
    assert "0.8 s" not in section and "0.82-0.84 s" not in section


# ---------------------------------------------------------------------------------------------
# The CHANGELOG: the three features
# ---------------------------------------------------------------------------------------------


def test_the_changelog_states_the_tied_band_and_its_threshold_rule():
    section = _flat(_section())
    assert steady_response.TIED_FROM_FRACTION == 0.80 and steady_response.TIED_TO_FRACTION == 0.88
    assert "80-88 % of threshold speed" in section
    # The worked band, from the code's own edges: T = 264 s/km gives 5:00 inclusive to 5:30 exclusive.
    assert steady_response.in_tied_band(264 / 0.88, 264.0) and not steady_response.in_tied_band(264 / 0.80, 264.0)
    assert "at a threshold of 4:24/km the band is 5:00-5:30/km" in section
    assert "a minute at 5:00/km counts, a minute at 5:30/km does not" in section
    # The threshold known just before the run, so a race never moves its own band.
    assert "the threshold known just before it started, so a race never moves its own band" in section
    assert response_weeks.TIED_CONFIDENCES == ("medium", "high")
    assert "only when that threshold is `medium` or `high`" in section
    assert "the week's lowest confidence" in section
    assert response_weeks.MIN_WEEK_BAND_MINUTES == 10
    assert "A week with at least 10 tied minutes" in section
    assert "decoupling stays on the fixed band" in section
    # Every phrase the tied columns print, as the CLI holds it.
    for kind in ("run_fill", "no_threshold", "threshold_low", "threshold_unreadable", "too_few_minutes"):
        assert f"`{TIED_PHRASES[kind]}`" in section, kind
    assert "`(N not filled)`" in section
    assert TIED_NOT_SERVED_LINE == "Tied band: not served by this API; update it and restart"
    assert f"`{TIED_NOT_SERVED_LINE}`" in section


def test_the_changelog_quotes_the_new_listing_header_as_printed():
    header = WEEK_HEADER + "  " + TIED_HEADER
    assert header == (
        "Week of     Band min  HR at 4:45-5:15     EF  Runs  Tied band  Tied min  Tied HR  Tied EF         Threshold"
    )
    assert "    " + header in _section().splitlines()


def test_the_changelog_states_the_economy_rule_and_quotes_its_line():
    section = _flat(_section())
    assert running_economy.WINDOW_WEEKS == 6 and running_economy.MIN_VALUED_WEEKS == 3
    assert running_economy.TREND_STEP == 0.02 and running_economy.TREND_CHECKS == 3
    assert running_economy.MEDIUM_MIN_WEEKS == 5
    assert (
        "The level is the median weekly EF at 4:45-5:15/km (the fixed band of `runcoach response`) over the "
        "last 6 weeks, served when at least 3 of them have a value" in section
    )
    assert "only when the change is 0.02 or more at three weekly checks in a row" in section
    assert "`medium` with 5 or 6 valued weeks and `low` with 3 or 4, never `high`" in section
    # The line as the CLI prints it (F039 AC9's entry), and the short-weeks line.
    entry = {
        "trend": {"direction": "stable", "change": 0.024, "checks": [0.024, -0.013, 0.037]},
        "estimate": {"value": 1.364, "unit": "ef", "confidence": "low"},
        "unavailable": None,
        "weeks_valued": 3,
        "band": {"from_s_km": 285, "to_s_km": 315},
    }
    line = state_cli._economy_line(entry)
    assert line == "Economy 1.36 EF at 4:45-5:15/km (low, 3 of 6 weeks), trend stable (+0.024, -0.013, +0.037)"
    assert "    " + line in _section().splitlines()
    short = state_cli.ECONOMY_UNAVAILABLE_LINES["too_few_weeks"].format(valued=2)
    assert f"`{short}`" in section
    assert f"`{state_cli.ECONOMY_NOT_SERVED_LINE}`" in section
    assert "after critical speed" in section


def test_the_changelog_states_the_durability_rule_races_out_and_quotes_its_line():
    section = _flat(_section())
    assert long_run_fade.LONG_RUN_S == 5400 and long_run_fade.EQUAL_PACE_TOL == 0.05
    assert long_run_fade.MIN_THIRD_MINUTES == 5
    assert "each run of 90 minutes or more of timer time recorded at 1 Hz with a chest strap" in section
    # long_run_fade.long_enough falls back to the summary duration when the timer is not a number.
    assert long_run_fade.long_enough(None, 5400.0) and not long_run_fade.long_enough(None, 5399.0)
    assert "(the run's summary duration stands in when its timer time is missing)" in section
    assert "steady minutes within 5 % of the run's median steady hill-adjusted pace" in section
    assert "each third needs at least 5 of them" in section
    assert "The thirds are cut on the run's elapsed time" in section
    # Ruling R2: a workout inside a long run counts through its equal-pace minutes.
    assert "a workout inside a long run" in section and "counts through its equal-pace minutes" in section
    assert durability.WINDOW_WEEKS == 12 and durability.MIN_RUNS == 3
    assert durability.TREND_STEP == 1.0 and durability.TREND_CHECKS == 3 and durability.CONFIDENCE == "low"
    assert "the median fade of the last 12 weeks' long runs, served with 3 runs or more" in section
    assert "only on a move of 1 point held at three weekly checks" in section
    assert "always `low` and flagged emerging" in section
    # Races out, read live from the tag: untagging moves a run in with no refill.
    assert "Races are left out" in section
    assert "the race tag is read live" in section
    assert "untagging a race in Garmin Connect and running `runcoach sync tags` moves it in" in section
    assert "with no refill" in section
    assert "Heat reads as fade" in section
    # The line as the CLI prints it, and the short-runs line.
    entry = {
        "trend": {"direction": "improving", "change": -1.0, "checks": [-1.0, -1.4, -2.0]},
        "emerging": True,
        "estimate": {"value": 2.0, "unit": "percent", "confidence": "low"},
        "unavailable": None,
        "runs_counted": 3,
        "not_filled": 0,
    }
    line = state_cli._durability_line(entry)
    assert line == (
        "Durability 2.0 % late-run fade (low, emerging, 3 long runs in 12 weeks), trend improving (-1.00, -1.40, -2.00)"
    )
    assert "    " + line in _section().splitlines()
    short = state_cli.DURABILITY_UNAVAILABLE_LINES["too_few_runs"].format(counted=2)
    assert f"`{short}`" in section
    assert f"`{state_cli.DURABILITY_NOT_SERVED_LINE}`" in section
    assert "After the Economy line, `runcoach state` prints a Durability line" in section


def test_the_changelog_says_nothing_reads_the_two_entries_yet():
    section = _flat(_section())
    assert "nothing reads the two entries yet" in section
    # The tied band and the two entries are computed on read; only the per-run minutes are saved.
    assert "They are computed on read and shown only" in section
    assert "They are stored and shown only" not in section
    for assumption in ("no_economy_adjustment", "no_durability_adjustment"):
        assert assumption in pace_target.ASSUMPTIONS, assumption
        assert f"`{assumption}`" in section, assumption
    assert "the pace target's economy and durability adjustments stay off" in section
    assert "`info.version` stays `0.7.0-draft`" in section


def test_the_changelog_names_the_packaged_time_zone_data():
    section = _flat(_section())
    assert "the time-zone data packaged with them (the `tzdata` package, 2026.3 or later)" in section
    assert "America/Vancouver after 2026-11-01 reads UTC-7 on Windows and Linux alike" in section
    # Held against the code: both packages depend on it and empty the zone search path at import.
    for package in ("runcoach-api", "runcoach-cli"):
        project = tomllib.loads((REPO / package / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        assert "tzdata>=2026.3" in project["dependencies"], package
        init = REPO / package / "src" / package.replace("-", "_") / "__init__.py"
        assert "zoneinfo.reset_tzpath(to=[])" in init.read_text(encoding="utf-8"), package


# ---------------------------------------------------------------------------------------------
# The dated notes
# ---------------------------------------------------------------------------------------------


def test_spec03_section_3_6_carries_the_tied_band_note():
    note = _one_note(_spec_section(SPEC03, "## 3.6 Training-response signals", "## 3.7 "), "F038")
    assert "80-88 % of the threshold speed known just before each run" in note
    assert "so a race never sets its own band" in note
    assert "`medium` or `high`" in note and "at least 10 tied minutes" in note
    assert "decoupling stays on the fixed band" in note
    assert "nothing reads the tied values" in note


def test_spec03_section_3_8_carries_the_durability_note():
    note = _one_note(_spec_section(SPEC03, "## 3.8 Durability", "## 3.9 "), "F040")
    assert "REG-06" in note and "ruling R2" in note
    assert "90 minutes or more of timer time" in note
    assert "within 5 % of the run's median steady GAP pace" in note
    assert "the thirds are cut on elapsed record time" in note
    assert "each third needs at least 5 equal-pace minutes" in note
    assert "counts through its equal-pace minutes" in note


def test_spec04_section_4_2_4_carries_the_economy_note_citing_arch_02():
    note = _one_note(_spec_section(SPEC04, "### 4.2.4 Running-economy", "### 4.2.5 "), "F039")
    assert "ARCH-02" in note
    assert "the economy determinant is built" in note
    assert "median weekly EF at 4:45-5:15/km GAP over the last 6 local weeks" in note
    assert "0.02 held at three weekly checks" in note
    assert "`no_economy_adjustment`" in note


def test_spec04_section_4_2_5_carries_the_durability_note_citing_reg_06():
    note = _one_note(_spec_section(SPEC04, "### 4.2.5 Durability", "### 4.2.6 "), "F040")
    assert "REG-06" in note
    assert "the durability determinant is built" in note
    assert "last 12 local weeks" in note and "always `low` and flagged emerging" in note
    assert "`no_durability_adjustment`" in note


def test_spec05_qualifying_long_run_carries_the_equal_pace_note():
    text = SPEC05.read_text(encoding="utf-8")
    start = text.index("**Qualifying long run (for the durability metric).**")
    paragraph = text[start : text.index("\n", start)]
    note = _one_note(paragraph + "\n", "F040")
    assert "ruling R2 counts a workout inside a long run through its equal-pace minutes" in note
    assert "instead of excluding the deliberately-hard segment by type" in note
    assert "the 90-minute default is timer time" in note
