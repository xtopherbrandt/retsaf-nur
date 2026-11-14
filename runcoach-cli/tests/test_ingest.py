"""Tests for the ``runcoach ingest`` command.

Only the CLI's own responsibilities are covered here: uploading whatever
path it is given via api_client.upload_fit and rendering the API's
response. No FIT-parsing logic exists on the CLI side -- the API owns
that contract (POST /sessions multipart -> 201 {session_id, quality_flags}).
"""

from typing import Any

import httpx
import pytest
import typer
from typer.testing import CliRunner

from runcoach_cli.main import app

runner = CliRunner()

# Every command exercised here calls ``load_config()`` first, so it needs real
# config content on disk -- the bare autouse ``isolated_config_path`` only
# redirects the path. ``prewritten_config`` (see conftest.py) layers the
# content on; applied module-wide because every test below needs it.
pytestmark = pytest.mark.usefixtures("prewritten_config")


@pytest.fixture
def fit_file(tmp_path):
    """A dummy file on disk to pass as the ingest path -- contents are never inspected."""
    path = tmp_path / "activity.fit"
    path.write_bytes(b"not-a-real-fit-file")
    return path


def test_ingest_happy_path_renders_session_id_and_quality_flags(install_mock_client, fit_file) -> None:
    def created_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/sessions"
        assert request.method == "POST"
        return httpx.Response(
            201,
            json={"session_id": "abc-123", "quality_flags": ["low_gps_accuracy"]},
        )

    install_mock_client(created_handler)

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0
    assert "abc-123" in result.output
    assert "low_gps_accuracy" in result.output


def test_ingest_happy_path_with_no_quality_flags(install_mock_client, fit_file) -> None:
    def created_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"session_id": "xyz-789", "quality_flags": []})

    install_mock_client(created_handler)

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0
    assert "xyz-789" in result.output
    assert "none" in result.output


def test_ingest_unreachable_api_exits_cleanly(install_mock_client, fit_file) -> None:
    def refusing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    install_mock_client(refusing_handler)

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code != 0
    assert "could not reach API" in result.output
    assert "http://example.test" in result.output


def test_ingest_non2xx_response_exits_cleanly(install_mock_client, fit_file) -> None:
    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="invalid FIT file")

    install_mock_client(error_handler)

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code != 0
    assert "400" in result.output
    assert "invalid FIT file" in result.output


def test_ingest_missing_path_exits_nonzero(tmp_path) -> None:
    missing_path = tmp_path / "does-not-exist.fit"

    result = runner.invoke(app, ["ingest", str(missing_path)])

    assert result.exit_code != 0


# ---------------------------------------------------------------------------
# T063 -- --resting-capture, the upload-time declaration
# ---------------------------------------------------------------------------


def _capture_request_content(install_mock_client) -> list[bytes]:
    captured: list[bytes] = []

    def created_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.content)
        return httpx.Response(201, json={"session_id": "abc-123", "quality_flags": []})

    install_mock_client(created_handler)
    return captured


def test_resting_capture_flag_reaches_the_upload(install_mock_client, fit_file) -> None:
    # The one-off and historical-file path: a capture recorded on an activity
    # profile that is not in ``resting_hrv_profile_names`` cannot be rescued by
    # editing config, because config reclassifies nothing already stored.
    captured = _capture_request_content(install_mock_client)

    result = runner.invoke(app, ["ingest", str(fit_file), "--resting-capture"])

    assert result.exit_code == 0
    assert b'name="resting_capture"' in captured[0]
    assert b"true" in captured[0]


def test_the_flag_is_off_unless_asked_for(install_mock_client, fit_file) -> None:
    captured = _capture_request_content(install_mock_client)

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0
    assert b"false" in captured[0]


def test_resting_capture_help_names_the_hrv_status_refusal() -> None:
    """The option's help says the API refuses an HRV_STATUS file sent with it, with a 422 (the
    ``create_session`` rule), read from the declared option and from ``--help``'s flattened text."""
    command = typer.main.get_command(app).commands["ingest"]  # type: ignore[attr-defined]
    (option,) = [p for p in command.params if p.name == "resting_capture"]
    help_text = " ".join(option.help.split())
    assert "an HRV_STATUS file sent with it is refused (422)" in help_text, help_text

    result = runner.invoke(app, ["ingest", "--help"], terminal_width=400)

    assert result.exit_code == 0, result.output
    assert "HRV_STATUS" in result.output and "(422)" in result.output, result.output


def test_a_non_2xx_ingest_body_is_printed_safely(install_mock_client, fit_file) -> None:
    """A refused upload's body is printed with each control character as ``?``: an ANSI escape and
    a bell cannot reach the terminal, and a newline cannot forge a second line."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom\x1b[2J\x07\nForged: line")

    install_mock_client(handler)

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 1, result.output
    assert "\x1b" not in result.output
    assert "\x07" not in result.output
    assert result.output == "Error: API returned 500: boom?[2J??Forged: line\n", repr(result.output)


# ---------------------------------------------------------------------------
# A 200 skip and a 201 replacement: the two replies beside the plain 201
# ---------------------------------------------------------------------------


def _replying(install_mock_client, status: int, body: dict) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=body)

    install_mock_client(handler)


def test_a_skipped_upload_prints_the_reason_and_exits_zero(install_mock_client, fit_file) -> None:
    # An HRV_STATUS file that holds no night stores nothing; the API says so with a 200.
    _replying(
        install_mock_client,
        200,
        {"skipped": True, "reason": "no_night", "file_type": "hrv_status", "filter_applied": False},
    )

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert "Skipped: no_night" in result.output
    assert "Ingested" not in result.output


def test_a_skip_reason_the_cli_does_not_name_still_prints(install_mock_client, fit_file) -> None:
    # A reason the CLI does not name still prints (control characters become ?), so a reason
    # added later prints too.
    _replying(
        install_mock_client,
        200,
        {"skipped": True, "reason": "something_new", "filter_applied": True},
    )

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert "Skipped: something_new" in result.output


def test_a_replaced_night_names_the_replaced_session(install_mock_client, fit_file) -> None:
    _replying(
        install_mock_client,
        201,
        {"session_id": "later-night", "quality_flags": [], "replaced_session_id": "earlier-night"},
    )

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert "later-night" in result.output
    assert "replaces earlier-night" in result.output


def test_a_new_session_names_no_replacement(install_mock_client, fit_file) -> None:
    _replying(install_mock_client, 201, {"session_id": "abc-123", "quality_flags": [], "filter_applied": True})

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert "abc-123" in result.output
    assert "replaces" not in result.output


HOSTILE = "\x1b]0;x\x07\nForged: line"


def test_a_skip_reason_cannot_write_an_escape_or_a_second_line(install_mock_client, fit_file) -> None:
    _replying(
        install_mock_client,
        200,
        {"skipped": True, "reason": "no_night" + HOSTILE, "filter_applied": False},
    )

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output
    assert "\x07" not in result.output
    assert result.output.count("\n") == 1, repr(result.output)
    assert result.output.startswith("Skipped: no_night?]0;x??Forged: line")


def test_a_replaced_session_id_cannot_write_an_escape_or_a_second_line(install_mock_client, fit_file) -> None:
    _replying(
        install_mock_client,
        201,
        {"session_id": "later-night", "quality_flags": [], "replaced_session_id": "earlier" + HOSTILE},
    )

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output
    assert "\x07" not in result.output
    assert result.output.count("\n") == 1, repr(result.output)
    assert "replaces earlier?]0;x??Forged: line" in result.output


def test_a_session_id_cannot_write_an_escape_or_a_second_line(install_mock_client, fit_file) -> None:
    _replying(install_mock_client, 201, {"session_id": "night" + HOSTILE, "quality_flags": []})

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output
    assert "\x07" not in result.output
    assert result.output.count("\n") == 1, repr(result.output)
    assert result.output.startswith("Ingested as session night?]0;x??Forged: line (quality flags: none)")


def test_a_quality_flag_cannot_write_an_escape_or_a_second_line(install_mock_client, fit_file) -> None:
    _replying(
        install_mock_client,
        201,
        {"session_id": "abc-123", "quality_flags": ["low_hr_coverage", "flag" + HOSTILE]},
    )

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output
    assert "\x07" not in result.output
    assert result.output.count("\n") == 1, repr(result.output)
    assert "(quality flags: low_hr_coverage, flag?]0;x??Forged: line)" in result.output


# ---------------------------------------------------------------------------
# A 200 for a watch's all-day file with a daily resting heart rate: no session, one line
# ---------------------------------------------------------------------------
#
# Every reply below is made up: a watch that does not exist, days in 2034 and figures no watch
# would write. The expected lines are typed here from the command's documented wording, not read
# from the module under test.


def _resting_days(*changes: Any) -> list[dict[str, Any]]:
    """One made-up ``days`` entry per change, shaped as the API's ``IngestRestingHr`` lists them."""
    return [
        {
            "day": f"2034-03-{n:02d}",
            "watch": "made-up watch",
            "state": "settled",
            "garmin_day_bpm": 20 + n,
            "garmin_7day_avg_bpm": None,
            "change": change,
        }
        for n, change in enumerate(changes, start=1)
    ]


def _resting_body(*changes: Any, **fields: Any) -> dict[str, Any]:
    body = {
        "resting_hr": True,
        "file_type": "monitoring_b",
        "filter_applied": False,
        "days": _resting_days(*changes),
    }
    return {**body, **fields}


def _resting_body_without_days() -> dict[str, Any]:
    body = _resting_body()
    del body["days"]
    return body


def test_an_all_day_file_with_one_day_prints_the_resting_hr_line(install_mock_client, fit_file) -> None:
    _replying(install_mock_client, 200, _resting_body("stored"))

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert result.output == "Resting HR: 1 days (stored 1, updated 0, unchanged 0)\n", repr(result.output)
    assert "Traceback" not in result.output
    assert "Ingested as session" not in result.output
    assert result.exception is None, repr(result.exception)


def test_an_all_day_file_with_two_days_counts_each_outcome(install_mock_client, fit_file) -> None:
    _replying(install_mock_client, 200, _resting_body("updated", "unchanged"))

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert result.output == "Resting HR: 2 days (stored 0, updated 1, unchanged 1)\n", repr(result.output)
    assert "Traceback" not in result.output
    assert "Ingested as session" not in result.output
    assert result.exception is None, repr(result.exception)


def test_the_resting_hr_line_counts_days_and_the_three_outcomes_apart(install_mock_client, fit_file) -> None:
    # Each of the four numbers differs, so none can stand in for another.
    changes = ("unchanged", "stored", "unchanged", "updated", "unchanged", "updated")
    _replying(install_mock_client, 200, _resting_body(*changes))

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert result.output == "Resting HR: 6 days (stored 1, updated 2, unchanged 3)\n", repr(result.output)


def test_the_resting_hr_line_prints_no_day_and_no_figure(install_mock_client, fit_file) -> None:
    # ``runcoach resting-hr`` shows the rows; this line only counts what the store did.
    _replying(install_mock_client, 200, _resting_body("stored", "updated"))

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    for served in ("2034", "made-up watch", "settled", "monitoring_b", "21", "22", "bpm"):
        assert served not in result.output, served


def test_an_empty_list_of_days_is_counted_as_no_days(install_mock_client, fit_file) -> None:
    # As ``runcoach sync`` reads the same reply: a list with no entry is readable and counts nothing.
    _replying(install_mock_client, 200, _resting_body())

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert result.output == "Resting HR: 0 days (stored 0, updated 0, unchanged 0)\n", repr(result.output)


WITHOUT_DAYS = "Error: API returned 200 for daily resting HR without a list of days\n"
NOT_AN_OBJECT = "Error: API returned 200 for daily resting HR with a day that is not an object\n"
UNKNOWN_CHANGE = "Error: API returned 200 for daily resting HR with an unknown change"


@pytest.mark.parametrize(
    ("body", "line"),
    [
        (_resting_body_without_days(), WITHOUT_DAYS),
        (_resting_body(days=None), WITHOUT_DAYS),
        (_resting_body(days={"change": "stored"}), WITHOUT_DAYS),
        (_resting_body(days="stored"), WITHOUT_DAYS),
        (_resting_body(days=1), WITHOUT_DAYS),
        (_resting_body(days=["stored"]), NOT_AN_OBJECT),
        (_resting_body(days=[None]), NOT_AN_OBJECT),
        (_resting_body(days=[["stored"]]), NOT_AN_OBJECT),
        (_resting_body(days=[{"change": "merged"}]), f"{UNKNOWN_CHANGE} 'merged'\n"),
        (_resting_body(days=[{"day": "2034-03-01"}]), f"{UNKNOWN_CHANGE} None\n"),
        (_resting_body(days=[{"change": None}]), f"{UNKNOWN_CHANGE} None\n"),
        (_resting_body(days=[{"change": "Stored"}]), f"{UNKNOWN_CHANGE} 'Stored'\n"),
        (_resting_body(days=[{"change": ["stored"]}]), f"{UNKNOWN_CHANGE} ['stored']\n"),
        (_resting_body(days=[{"change": True}]), f"{UNKNOWN_CHANGE} True\n"),
        # A good entry before a bad one does not make the reply readable.
        (_resting_body("stored", "merged", "updated"), f"{UNKNOWN_CHANGE} 'merged'\n"),
    ],
    ids=[
        "no days",
        "days null",
        "days an object",
        "days a string",
        "days a number",
        "an entry a string",
        "an entry null",
        "an entry a list",
        "change merged",
        "no change",
        "change null",
        "change in another case",
        "change a list",
        "change a boolean",
        "a good entry then a bad one",
    ],
)
def test_a_resting_hr_reply_with_unreadable_days_is_an_error_not_a_traceback(
    install_mock_client, fit_file, body: dict[str, Any], line: str
) -> None:
    """A reply whose ``days`` is not a list of objects each with one of the three outcomes is not
    counted, in whole or in part: one error line naming what was wrong, exit 1, no traceback."""
    _replying(install_mock_client, 200, body)

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 1, result.output
    assert result.output == line, repr(result.output)
    # The error line goes to stderr: ``output`` holds both streams, so it alone cannot tell.
    assert result.stderr == line, repr(result.stderr)
    assert result.stdout == "", repr(result.stdout)
    assert "Traceback" not in result.output
    assert "Resting HR:" not in result.output
    assert "Ingested as session" not in result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)


@pytest.mark.parametrize("not_true", [False, None, 1, "true", [True]], ids=repr)
def test_only_the_json_value_true_names_a_resting_hr_reply(
    install_mock_client, fit_file, not_true: Any
) -> None:
    # As ``runcoach sync`` reads it: anything but true is the reply it otherwise is, here a skip.
    body = _resting_body("stored", resting_hr=not_true, skipped=True, reason="non_activity")
    _replying(install_mock_client, 200, body)

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert result.output == "Skipped: non_activity\n", repr(result.output)


def test_a_201_is_a_session_whatever_else_its_body_says(install_mock_client, fit_file) -> None:
    # As ``runcoach sync`` reads it: only a 200 can be the resting heart rate reply.
    body = _resting_body("stored", session_id="abc-123", quality_flags=[])
    _replying(install_mock_client, 201, body)

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert result.output == "Ingested as session abc-123 (quality flags: none)\n", repr(result.output)


def test_a_resting_hr_reply_cannot_write_an_escape_or_a_second_line(install_mock_client, fit_file) -> None:
    # No value of a readable reply is printed, so none can reach the terminal.
    days = _resting_days("stored")
    days[0].update(day="2034-03-01" + HOSTILE, watch="watch" + HOSTILE, state="settled" + HOSTILE)
    _replying(install_mock_client, 200, _resting_body(days=days, file_type="monitoring_b" + HOSTILE))

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 0, result.output
    assert result.output == "Resting HR: 1 days (stored 1, updated 0, unchanged 0)\n", repr(result.output)


def test_an_unknown_change_cannot_write_an_escape_or_a_second_line(install_mock_client, fit_file) -> None:
    _replying(install_mock_client, 200, _resting_body("stored" + HOSTILE))

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 1, result.output
    assert "\x1b" not in result.output
    assert "\x07" not in result.output
    assert result.output.count("\n") == 1, repr(result.output)
    assert result.output.startswith(f"{UNKNOWN_CHANGE} "), repr(result.output)
    assert "Traceback" not in result.output


def test_a_long_unknown_change_is_cut_in_the_error_line(install_mock_client, fit_file) -> None:
    _replying(install_mock_client, 200, _resting_body("x" * 5000))

    result = runner.invoke(app, ["ingest", str(fit_file)])

    assert result.exit_code == 1, result.output
    assert result.output.count("\n") == 1, repr(result.output)
    assert len(result.output) < 400, len(result.output)
