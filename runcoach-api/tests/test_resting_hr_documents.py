"""The documents of the daily resting heart rate (F036 AC15; reference section 9): the two dated
notes in spec/02 and the feature's CHANGELOG section with its migration part.

The watch's daily resting heart rate is stored and shown and feeds one decision, the morning
readiness check (F047), so what the athlete
and a later reader know of it comes from these documents: which number is which, when a row is
final, which clock dates it, what to run to load the days already on disk and what that should
count. A sentence dropped from them is a fact nobody is told. Each test below names the sentence
it holds.

**How a document is read.** Every search is made on text with its whitespace flattened, so a
sentence wrapped over two lines is still found. The CHANGELOG tests find the feature's section by
its own ``### `` heading under whichever ``## `` heading holds it, so they still pass when the
release dates the entry; a part of the section is the text from its bold lead-in to the next
paragraph that opens bold. The migration part is the one ``### Migration required`` of the same
entry. A spec/02 note is the text from ``Dated note <date> (F036):`` to the end of its line, in
the named section only, and it must close a paragraph that was there before it: the notes are
appended to a line so that no line of spec/02 moves.

**Lines quoted from the code.** Where the CHANGELOG quotes a line the CLI prints from a literal
(an option's help, an error message) the test also looks for that literal in the CLI's source, and
the route's two parameter descriptions are read from ``contracts/openapi.yaml``. The reason in the
one API reply the section quotes is looked for in the API's source. A reworded message therefore
fails here until the CHANGELOG follows it.

**What the public documents must not carry.** The repository is public. The tests assert that the
section, the migration part and the notes hold no heart-rate figure, no reading time, no long run
of digits (a serial or an account's number) and no export folder name, and that the part on
another profile's files is written without a single digit.

**What this file does not show.** It pins words, not their truth. The expected counts are those
measured on the athlete's export at planning (reference section 6), written here as the CHANGELOG
writes them; whether an import gives them is the release demo's to show, on a copy of the store.
The same holds for every sentence that tells the reader to run a command.
"""

from __future__ import annotations

import re
import textwrap
from pathlib import Path

import yaml

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
CHANGELOG = REPO / "CHANGELOG.md"
SPEC02 = REPO / "specification" / "spec" / "02-canonical-data-schema-ingestion.md"
CONTRACT = REPO / "contracts" / "openapi.yaml"
CLI_COMMANDS = REPO / "runcoach-cli" / "src" / "runcoach_cli" / "commands"
API_MAPPING = REPO / "runcoach-api" / "src" / "runcoach_api" / "ingestion" / "mapping.py"

HEADING = "### Daily resting heart rate from the watch's all-day files"
MIGRATION = "### Migration required"
NOTE = re.compile(r"Dated note \d{4}-\d{2}-\d{2} \(F036\): ")
A_DAY = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")

#: The two limits a later reader needs, as both notes state them.
CLOCK_LIMIT = (
    "the rows are dated by the watch's own clock while runs are dated by `athlete_timezone`, "
    "so on any day the watch's clock is in another zone (the row's `utc_offset_s` differs from that "
    "zone's offset), the whole of a trip and not only the day of travel, the two calendars can differ by a day"
)
WATCH_LIMIT = "the level steps across a watch change, so compare within one `watch_serial`"

#: What a sync's ``Failed:`` line says of a file it will not go back for, as ``sync.py`` holds it.
NOT_REVISITED = "later runs do not return for it: it would fail the same way again"
#: The one line of ``runcoach ingest`` for an all-day file with a reading, as ``ingest.py`` holds it.
INGEST_LINE = "Resting HR: {days} days (stored {stored}, updated {updated}, unchanged {unchanged})"
#: The reason in the API's 400 for a file with no session, as the API's mapping holds it.
NO_SESSION = "no session or sport message found -- cannot determine sport"

#: The withdrawn claim of the backfill import: the export's nights read ``Already stored`` with no
#: condition. First its words, then the sentence that carried it, wrapped as the CHANGELOG had it.
WITHDRAWN_NIGHTS_CLAIM = "its runs, captures and nights read `Already stored`"
WITHDRAWN_NIGHTS_SENTENCE_AS_WRAPPED = (
    "**Loading the days already on disk.** With the updated API and CLI running, import the whole\n"
    "account export again, as Garmin delivered it (its runs, captures and nights read `Already\n"
    "stored`), then sync the days since the export was made:\n"
)
#: The condition under which the export's nights read ``Already stored`` at the backfill import.
NIGHTS_CONDITION = "when the export has been imported since the release that added nights to the import"

#: The days of the athlete's export whose row stays not final, and the day the backfill settles.
STAY_NOT_FINAL = {
    "2019-06-07",
    "2020-01-05",
    "2020-07-22",
    "2020-08-15",
    "2020-12-25",
    "2022-11-13",
    "2023-01-02",
    "2023-04-03",
}
EXPORT_LAST_DAY = "2026-10-10"
#: The settled days that differ from Garmin's own daily table.
DIFFER_FROM_THE_TABLE = {"2019-03-07", "2021-12-30", "2022-11-08", "2022-11-18"}


def _flat(text: str) -> str:
    """Whitespace flattened: a sentence wrapped over two lines hides from a search."""
    return " ".join(text.split())


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _entry() -> str:
    """The one ``## `` entry of the CHANGELOG that holds the feature's section."""
    holding = [entry for entry in re.split(r"(?m)^## ", _read(CHANGELOG))[1:] if f"\n{HEADING}\n" in entry]
    assert len(holding) == 1, len(holding)
    return holding[0]


def _section_text() -> str:
    """The feature's section as written: from its heading to the next ``### `` heading."""
    return re.split(r"(?m)^### ", _entry().split(f"\n{HEADING}\n", 1)[1])[0]


def _section() -> str:
    return _flat(_section_text())


def _part(lead: str) -> str:
    """The part of the section that opens with the bold lead-in ``lead``, flattened: from that
    paragraph to the next paragraph that opens bold."""
    blocks = re.split(r"\n[ \t]*\n", _section_text())
    opening = [i for i, block in enumerate(blocks) if block.startswith(f"**{lead}")]
    assert len(opening) == 1, (lead, len(opening))
    first = opening[0]
    end = next((i for i in range(first + 1, len(blocks)) if blocks[i].startswith("**")), len(blocks))
    return _flat("\n\n".join(blocks[first:end]))


def _migration() -> str:
    """The migration part of the entry that holds the feature's section: there is exactly one."""
    parts = re.split(rf"(?m)^{MIGRATION}[ \t]*$", _entry())
    assert len(parts) == 2, len(parts) - 1
    return _flat(re.split(r"(?m)^### ", parts[1])[0])


def _note(number: str, paragraph_opens: str) -> str:
    """The F036 dated note of spec/02 section ``number``, flattened. It is the only one in the
    section and closes the paragraph that opens with ``paragraph_opens``."""
    lines = _read(SPEC02).split("\n")
    headings = [i for i, line in enumerate(lines) if line.startswith(f"### {number} ")]
    assert len(headings) == 1, (number, len(headings))
    first = headings[0] + 1
    end = next(
        (i for i in range(first, len(lines)) if lines[i].startswith("#") or lines[i].strip() == "---"),
        len(lines),
    )
    carrying = [line for line in lines[first:end] if NOTE.search(line)]
    assert len(carrying) == 1, (number, len(carrying))
    line = carrying[0]
    assert line.startswith(paragraph_opens), line[:60]
    assert len(NOTE.findall(line)) == 1
    return _flat(line[NOTE.search(line).start() :])


def _notes() -> list[str]:
    return [
        _note("2.3.6", "Note the boundary with the athlete profile"),
        _note("2.7.2", "Independent of any API"),
    ]


def _nights_release_heading() -> str:
    """The ``## `` heading of the release that added nights to the import, as the CHANGELOG writes
    it: the one entry with a part on loading the nights already on disk. It opens with its dates."""
    holding = [
        entry
        for entry in re.split(r"(?m)^## ", _read(CHANGELOG))[1:]
        if "\n**Loading the nights already on disk.**" in entry
    ]
    assert len(holding) == 1, len(holding)
    heading = holding[0].split("\n", 1)[0].strip()
    assert A_DAY.match(heading), heading
    return heading


def _says_the_nights_read_already_stored_without_a_condition(text: str) -> bool:
    """True when a sentence of ``text`` (flattened here) says the nights read ``Already stored``
    and does not carry the condition, an import of the export since the nights release. A
    sentence ends at a full stop or a colon followed by a space."""
    for sentence in re.split(r"(?<=[.:]) ", _flat(text)):
        if re.search(r"\bnights\b[^.]*\bread `Already stored`", sentence) and (
            NIGHTS_CONDITION not in sentence
        ):
            return True
    return False


def _cli_source(name: str) -> str:
    return _read(CLI_COMMANDS / name)


def _no_reading(text: str) -> None:
    """``text`` holds nothing of a reading: no figure in bpm, no row line with figures in it, no
    time of day, no run of seven digits or more, no export folder name and no named time zone."""
    assert not re.search(r"\d\s*bpm\b", text), "a figure in bpm"
    assert not re.search(r"\bday +\d+ +7-day\b", text), "a row line with figures"
    assert not re.search(r"\d:\d\d", text), "a time of day"
    assert not re.search(r"\d{7,}", text), "a long run of digits"
    assert not re.search(r"DI[-_]C(onnect|ONNECT)|Uploaded-?Files", text), "an export folder name"
    assert not re.search(r"\b(America|Europe|Asia|Africa|Australia|Pacific|Atlantic)/", text), "a named zone"


# ---------------------------------------------------------------------------
# spec/02: the two dated notes
# ---------------------------------------------------------------------------


def test_section_2_3_6_carries_the_dated_note() -> None:
    """Section 2.3.6 (vendor-derived metrics) says where the two numbers come from: the watch's
    ``monitoring_b`` files, their FIT message and its two fields, by the two routes."""
    note = _note("2.3.6", "Note the boundary with the athlete profile")
    assert "the watch's daily resting heart rate and Garmin's 7-day average" in note
    assert "`monitoring_b`" in note
    assert "`monitoring_hr_data`" in note
    assert "`current_day_resting_heart_rate` and `resting_heart_rate`" in note
    assert "through the account export and the Connect day zip" in note


def test_section_2_7_2_carries_the_dated_note() -> None:
    """Section 2.7.2 (direct FIT file access) says the same two routes carry the all-day files and
    which command reads which."""
    note = _note("2.7.2", "Independent of any API")
    assert "the watch's daily resting heart rate and Garmin's 7-day average" in note
    assert "`monitoring_b`" in note
    assert "`monitoring_hr_data`" in note
    assert "`runcoach import` reads them from the account export's uploaded-files archives" in note
    assert "`runcoach sync` from the Connect day zip" in note


def test_the_notes_say_stored_as_garmin_computed_and_feeding_no_metric() -> None:
    """Both notes: the numbers are Garmin's, stored as computed, and feed one decision, the readiness
    check (F047); besides it only the build-up report reads them (F041). Neither note writes a
    reading."""
    for note in _notes():
        assert "stored as Garmin computed them" in note
        assert "feed one decision, the readiness check (`GET /readiness`, F047" in note
        assert "besides it only the build-up report" in note
        _no_reading(note)


def test_the_notes_state_the_two_limits() -> None:
    """Both notes carry the two limits word for word: the watch's clock against
    ``athlete_timezone``, and the step across a watch change."""
    for note in _notes():
        assert "Two limits for a later reader" in note
        assert CLOCK_LIMIT in note
        assert WATCH_LIMIT in note


# ---------------------------------------------------------------------------
# The CHANGELOG section
# ---------------------------------------------------------------------------


def test_the_changelog_says_which_number_is_which() -> None:
    """The day's own figure and Garmin's 7-day average, each by its served name and its FIT field,
    and that both are Garmin's output. No figure is written anywhere in the section."""
    part = _part("Which number is which.")
    assert "`garmin_day_bpm` is the day's own resting heart rate" in part
    assert "(the FIT field `current_day_resting_heart_rate`)" in part
    assert "`garmin_7day_avg_bpm` is Garmin's average of the last 7 day figures, that day included" in part
    assert "(the FIT field `resting_heart_rate`)" in part
    assert "it is null on a row whose reading does not carry it" in part
    assert "both the output of Garmin's own algorithm and not a measurement the app can recompute" in part
    assert "they feed no metric" in _section()
    _no_reading(_section())


def test_the_changelog_explains_settled_and_not_final() -> None:
    """The two states by their served names, what closes a day, and what replaces a not-final row."""
    part = _part("Settled and not final.")
    assert "closes the day with a reading stamped at its own next midnight" in part
    assert "A row whose reading is that closing one has `state` `settled`" in part
    assert "A row from an earlier reading has `state` `not_final`" in part
    assert "A not-final row is replaced when the closing reading arrives" in part
    assert "when a later sync downloads that day's zip again" in part


def test_the_changelog_states_the_watch_clock_and_the_other_zone_limit() -> None:
    """A row is dated by the watch's own clock and a run by ``athlete_timezone``, on every day the
    two zones differ and not only a day of travel; no zone and no time of day is written."""
    part = _part("The watch's clock and other time zones.")
    assert "A row's `day` is the local day by the watch's own clock" in part
    assert "No configured time zone is read" in part
    assert (
        "Runs are dated by `athlete_timezone`, so on any day the watch's clock is in another zone (the "
        "row's `utc_offset_s` differs from that zone's offset), the whole of a trip and not only the day of "
        "travel, the two calendars can differ by a day" in part
    )
    _no_reading(part)


def test_the_changelog_says_one_row_per_watch_and_values_as_written() -> None:
    """Two watches on one day keep two rows; rows are compared within one ``watch_serial``, as a
    replacement watch of the same model has the same ``watch`` name; no figure is judged or changed."""
    part = _part("One row per watch, values as written.")
    assert "has two rows, one per watch, and both are kept" in part
    assert "The level steps across a watch change, so compare rows within one `watch_serial`" in part
    assert "a replacement watch of the same model has the same `watch` name" in part
    assert "The figures are stored as the watch wrote them" in part
    assert "no plausibility range is applied and no figure is changed" in part


def test_the_changelog_names_the_command_and_the_route() -> None:
    """``runcoach resting-hr`` with its options as its help prints them and the lines it prints,
    and ``GET /resting-hr`` with its parameters as the contract writes them."""
    command = _part("`runcoach resting-hr`.")
    source = _cli_source("resting_hr.py")
    assert "runcoach resting-hr [--since DATE] [--until DATE]" in command
    for name, text in (
        ("--since", "YYYY-MM-DD: only the rows of that day and later."),
        ("--until", "YYYY-MM-DD: only the rows of that day and earlier."),
    ):
        assert f'`{name}` as "{text}"' in command
        assert f'"{name}", metavar="DATE", help="{text}"' in source
    assert "<day> <watch> day <day figure> 7-day <7-day average>" in command
    assert "Showing the newest 30 of N days" in command
    assert "Rows: N (S settled, F not final)" in command
    assert "Not final: <day>, <day>" in command
    no_rows = "No daily resting HR rows: they come from `runcoach import` of the Garmin export and from `runcoach sync`."
    assert no_rows in command
    assert no_rows in source

    route = _part("`GET /resting-hr`.")
    operation = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["paths"]["/resting-hr"]["get"]
    described = {parameter["name"]: parameter["description"] for parameter in operation["parameters"]}
    assert set(described) == {"since", "until"}
    for name, text in described.items():
        assert f'`{name}`, "{text}"' in route
    assert "ordered by day and then by `watch_serial`" in route
    row = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["components"]["schemas"]["RestingHrRow"]
    for field in row["required"]:
        assert f"`{field}`" in route, field
    assert '422 on `["query", "since"]` or `["query", "until"]`' in route


def test_the_changelog_gives_the_backfill_commands_and_the_expected_counts() -> None:
    """The two commands, each on a line of its own, and the counts measured on the export at
    planning, by the names the import report serves and as the command prints them."""
    text = _section_text()
    assert re.search(r"(?m)^    runcoach import <the export>$", text)
    assert re.search(r"(?m)^    runcoach sync --since 2026-10-10$", text)
    part = _part("Loading the days already on disk.")
    for served in (
        "`progress.monitoring_files_total` 32,234",
        "`counts.resting_hr.files` 18,499",
        "`counts.resting_hr.days_stored` 2,847",
        "`counts.resting_hr.days_updated` plus `counts.resting_hr.days_unchanged` 15,654",
        "`counts.non_activity.monitoring_b` 15,628",
    ):
        assert served in part, served
    assert "`Resting HR files: 32234 of 32234`" in part
    assert "`Resting HR: 18499 files (days stored 2847, updated U, unchanged C)`" in part
    assert "U and C adding up to 15654" in part
    assert "no all-day file under `Failed:`" in part
    assert "`(days stored 0, updated 0, unchanged 18501)`" in part
    assert "These counts are what this export gave when measured" in part
    assert "the release demo records the import's own numbers" in part
    # The two lines the import prints for the all-day files, in their own part.
    lines = _part("`runcoach import` and `runcoach import-status`.")
    assert "Resting HR files: X of N" in lines
    assert "Resting HR: N files (days stored S, updated U, unchanged C)" in lines
    assert "directly before `Non-activity files: N`" in lines


def test_the_changelog_says_when_the_exports_nights_read_already_stored() -> None:
    """The backfill import of the part "Loading the days already on disk.": the export's runs and
    resting captures read ``Already stored`` whatever the store's history, and its nights only
    when the export has been imported since the release that added nights to the import;
    otherwise the import stores them. That release is named by its own dated heading, read here
    from the CHANGELOG, so the pointer must resolve. The import's ``ingest_night`` bears the two
    cases out: a night whose id the store holds is ``already_stored``, any other is written.

    The withdrawn sentence said the nights read ``Already stored`` with no condition. It is
    looked for three ways, each on flattened text: by its words, by what the import sentence's
    parenthesis lists, and by any sentence that says so of the nights without the condition. The
    first is shown to need the flattening: as the CHANGELOG wrapped the sentence a plain search
    misses it, and under any other wrap the flattened search still finds it.
    """
    part = _part("Loading the days already on disk.")
    assert WITHDRAWN_NIGHTS_CLAIM not in part
    assert WITHDRAWN_NIGHTS_CLAIM not in WITHDRAWN_NIGHTS_SENTENCE_AS_WRAPPED
    assert _says_the_nights_read_already_stored_without_a_condition(WITHDRAWN_NIGHTS_SENTENCE_AS_WRAPPED)
    for width in range(20, 121):
        again = textwrap.fill(_flat(WITHDRAWN_NIGHTS_SENTENCE_AS_WRAPPED), width)
        assert WITHDRAWN_NIGHTS_CLAIM in _flat(again), width
        assert _says_the_nights_read_already_stored_without_a_condition(again), width
    assert not _says_the_nights_read_already_stored_without_a_condition(part)

    # What reads `Already stored` whatever the store's history: the runs and the captures only.
    listed = re.findall(r"as Garmin delivered it \((.*?)\), then sync", part)
    assert listed == ["its runs and resting captures read `Already stored`"], listed

    # The nights: the condition, the release it names, and what the import does otherwise.
    release = _nights_release_heading()
    assert (
        "The export's nights read `Already stored` too when the export has been imported since "
        f'the release that added nights to the import: the section "{release}" below.'
    ) in part
    assert (
        "Otherwise this import stores each night the store does not hold yet, "
        "and that section says what the stored nights change."
    ) in part
    assert "The daily resting heart rate rows cause none of that change: no metric reads them." in part

    # The paragraph on the nights writes no number of its own: its only digits are the heading's.
    paragraphs = [
        _flat(block)
        for block in re.split(r"\n[ \t]*\n", _section_text())
        if block.startswith("The export's nights read ")
    ]
    assert len(paragraphs) == 1, len(paragraphs)
    assert not re.search(r"\d", paragraphs[0].replace(release, "")), "a number in the paragraph on the nights"


def test_the_changelog_limits_the_import_report_line_to_a_garmin_export() -> None:
    """The report line belongs to a Garmin export's report: a Strava import's report never prints
    it, though the API serves the four zeros for every job. The CLI's source returns the Strava
    report before it reads the resting heart rate counts."""
    part = _part("`runcoach import` and `runcoach import-status`.")
    assert (
        "The report of a Garmin export's import prints the line whenever the API serves "
        "`counts.resting_hr`, four zeros included"
    ) in part
    assert "The report of a Strava import never prints it" in part
    assert "the API serves the four zeros for that job too" in part
    assert "The line is printed whenever" not in part
    report = _cli_source("imports.py").split("\ndef _report_lines(", 1)[1].split("\ndef ", 1)[0]
    assert 0 < report.index("return _strava_lines(") < report.index("_resting_hr_lines(counts)")


def test_the_changelog_says_where_a_sync_with_no_since_starts() -> None:
    """The start of a sync with no ``--since``, each case of the rule: a completed sync on record,
    no usable record of one, and a store with nothing to start from. The older CLI's
    ``Starting at`` line is quoted with the condition it is printed under."""
    part = _part("Settled and not final.")
    assert "starts no later than the day before the last completed sync ended" in part
    assert (
        "When the sync state file is missing, cannot be read or holds no completed sync, the sync "
        "starts no later than the day before the newest stored run, capture or night"
    ) in part
    assert "in a store that holds none of them, no later than 29 days before today" in part
    source = _cli_source("sync.py")
    assert "EMPTY_STORE_DAYS = 30\n" in source
    assert "start = end - timedelta(days=EMPTY_STORE_DAYS - 1)" in source
    migration = _migration()
    assert (
        'It prints "Starting at <day>: a failed item on that day" only when that day is earlier than '
        "the start the store alone gives and the day before the last completed sync ended is not earlier still"
    ) in migration
    assert '("Starting at <day>: a failed item on that day")' not in migration
    assert ': a failed item on that day"' in source


def test_the_changelog_says_what_runcoach_ingest_prints_for_an_all_day_file() -> None:
    """``runcoach ingest`` of one all-day file: the one line, as the CLI's source holds it, and
    exit 0; the API's reply for a file with no usable reading, its reason as the API's source
    holds it; ``--resting-capture`` refused; and the older CLI's traceback in the migration part.
    The part writes no reading."""
    part = _part("`runcoach ingest`.")
    printed = INGEST_LINE.format(days="N", stored="S", updated="U", unchanged="C")
    assert f'"{INGEST_LINE}"' in _cli_source("ingest.py")
    assert re.search(rf"(?m)^    {re.escape(printed)}$", _section_text())
    assert "Given one all-day file with a usable reading, the command prints one line and exits 0" in part
    assert "The line prints no day and no figure" in part
    assert "The same file given again reads every day unchanged" in part
    # No usable reading: the reply of before this release, printed by the command's error line.
    assert "An all-day file with no usable reading is answered as before this release" in part
    refused = f'Error: API returned 400: {{"detail":"sport could not be determined: {NO_SESSION}"}}'
    assert re.search(rf"(?m)^    {re.escape(refused)}$", _section_text())
    assert f'"{NO_SESSION}"' in _read(API_MAPPING)
    assert 'f"Error: API returned {resp.status_code}: ' in _cli_source("ingest.py")
    assert "the command prints the reply and exits 1" in part
    assert (
        "`--resting-capture` given with an all-day file that holds a usable reading is refused with a 422 "
        "and nothing is stored"
    ) in part
    assert "the reply is the same 400 as without the option" in part
    _no_reading(part)
    migration = _migration()
    assert (
        "Its `runcoach ingest` of an all-day file with a reading ends in a `KeyError: 'session_id'` traceback; "
        "the API has stored the file's rows all the same"
    ) in migration


def test_the_changelog_names_the_eight_days_that_stay_not_final() -> None:
    """The eight days by date and no other, beside the export's last day, which the backfill sync
    settles."""
    part = _part("Eight days stay not final.")
    assert set(A_DAY.findall(part)) == STAY_NOT_FINAL | {EXPORT_LAST_DAY}
    assert "their rows stay `not_final` for good" in part
    assert "2023-01-02 (the `fr235` row" in part
    assert f"{EXPORT_LAST_DAY}, the export's last day" in part
    _no_reading(part)


def test_the_changelog_names_the_four_settled_days_that_differ_from_garmins_table() -> None:
    """The four days by date and no other, what happened on each, and why no row is marked."""
    part = _part("Four settled days differ from Garmin's own daily table.")
    assert set(A_DAY.findall(part)) == DIFFER_FROM_THE_TABLE
    assert "The app never reads that table" in part
    assert "carry no mark" in part
    assert "2019-03-07: the watch's clock was about 10.9 hours off UTC that day" in part
    assert "2021-12-30: one file written just before midnight carries a clock a few minutes from UTC" in part
    assert "2022-11-08 and 2022-11-18: the watch's time zone moved just after the closing reading" in part
    _no_reading(part)


def test_the_changelog_says_another_profiles_archive_is_not_read() -> None:
    """The rule in general words: counted, never read, zipped or loose, at any depth; the folder is
    the only mark, so the whole export is imported. The part is written without a digit, and
    neither it nor the migration part names a folder of the export."""
    part = _part("Another profile's files are not read.")
    assert "An all-day file in or below a folder named for another profile is counted" in part
    assert "never read for a reading, zipped or loose, at any depth below the folder" in part
    assert "The folder in the export is the only thing that tells those files from yours" in part
    assert "So import the whole export, never a zip taken out of it" in part
    assert not re.search(r"\d", part), "the rule is stated in general words"
    _no_reading(part)
    _no_reading(_migration())


def test_the_changelog_says_a_damaged_monitoring_file_is_reported_failed() -> None:
    """A file the decoder cannot read to its end is shown, not passed over: where the import and
    the sync show it."""
    part = _part("A damaged all-day file is reported failed.")
    assert (
        "An all-day file the decoder cannot read to its end is no longer passed over as a non-activity file"
        in part
    )
    assert "`runcoach import` lists it under `Failed: N`" in part
    assert "with the decoder's reason" in part
    assert "`counts.failed`" in part
    assert "`runcoach sync` prints a `Failed:` line for it and exits 1" in part
    # What the line says, as the CLI's source holds it, and how far that reaches: no run's start
    # is moved back for the file, and a run whose range still covers its day meets it again.
    assert f"The line says `{NOT_REVISITED}`" in part
    assert f'"{NOT_REVISITED}"' in _cli_source("sync.py")
    assert "no later sync moves its start back to reach the file" in part
    assert (
        "A later sync whose range still covers the file's day downloads it again and fails on it the same way"
        in part
    )
    assert "does not return for it" not in part
    migration = _migration()
    assert "a sync counts it failed and exits 1" in migration
    assert "No later sync moves its start back to reach the file" in migration
    assert (
        "one whose range still covers the file's day downloads it again and fails on it the same way"
        in migration
    )
    assert "does not return for it" not in migration
    assert "A damaged all-day file is now refused, not skipped" in migration
    assert (
        "It is now a 400 (or a 413 when it exceeds a decode ceiling) with the decoder's reason" in migration
    )
    assert "the API answers it with a 500" in migration
    assert "A `monitoring_b` file that decodes and holds no usable reading is skipped as before" in migration


def test_the_migration_section_names_the_version_the_joint_update_and_the_old_cli_symptom() -> None:
    """One migration part: the contract version, the joint update, what an older CLI shows (as the
    sync's restart rule bears out, no wider) and what the updated CLI says to an older API."""
    migration = _migration()
    assert "Update the API and the CLI together" in migration
    assert "`info.version` is now `0.7.0-draft`" in migration
    assert "a 200 `IngestRestingHr` body" in migration
    # The older CLI.
    assert '"API returned 200 with an unknown skip reason None"' in migration
    assert "goes on with the sync and exits 1" in migration
    assert "a later sync without `--since` starts from that day or earlier" in migration
    assert "A sync given a `--since` starts where it is told" in migration
    assert (
        "each sync whose range holds an all-day file with a reading exits 1 until the CLI is updated"
        in migration
    )
    assert "at every sync" not in migration
    # The updated CLI against an older API: each message as the CLI's source holds it.
    for name, message in (
        ("sync.py", "the API does not store daily resting HR: update it and restart the API"),
        ("resting_hr.py", "the API does not serve daily resting HR: update it and restart the API"),
    ):
        assert f"Error: {message}" in migration
        assert f'"{message}"' in _cli_source(name)
